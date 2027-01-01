"""Open a video's audio as 16 kHz mono float32 PCM, starting at (or just before) a media time.

HLS (.m3u8) is downloaded by Python, segment by segment (with the browser's headers, AES-128
decryption, odd segment extensions like .jpg/.html that ffmpeg would refuse), and piped into ffmpeg,
which only decodes. Plain files (mp4/webm) are given to ffmpeg directly.
"""
from __future__ import annotations

import ipaddress
import re
import socket
import subprocess
import threading
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

SAMPLE_RATE = 16000
PCM_ARGS = ["-vn", "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "f32le", "-"]
# ffmpeg may only open web URLs (a site-controlled file could otherwise point it at local files).
NET_ONLY = ["-protocol_whitelist", "http,https,tcp,tls,crypto"]


def _private_host(host: str | None) -> bool:
    """True if the host is this computer or the local network (router, NAS, other PCs...)."""
    if not host:
        return True
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False  # doesn't resolve: the download fails anyway
    return any(not ipaddress.ip_address(i[4][0].split("%")[0]).is_global for i in infos)


def lan_allowed(headers: dict[str, str]) -> bool:
    """Links into the local network are only OK when the page itself is local (a home media server,
    the test pages). A public site must never make the server download from 192.168.x.x / localhost.
    The browser sets Referer/Origin, so a website can't fake a local one."""
    for k, v in headers.items():
        if k.lower() in ("referer", "origin") and v and "://" in v:
            return _private_host(urlsplit(v).hostname)
    return False


def _check_url(url: str, lan: bool = False) -> None:
    # Playlists come from websites: a segment/key URI like file:///home/... or ftp:// must never be
    # read (urllib would). Only web URLs are allowed, and no local-network ones unless `lan`.
    if not url.lower().startswith(("http://", "https://")):
        raise RuntimeError(f"refusing non-http(s) URL in playlist: {url.split(':', 1)[0]}:")
    if not lan and _private_host(urlsplit(url).hostname):
        raise RuntimeError(f"refusing link to this computer / local network: {urlsplit(url).hostname}")


class _Guard(urllib.request.HTTPRedirectHandler):
    """Re-checks every redirect, so a public link can't bounce the server to a local address."""

    def __init__(self, lan: bool):
        super().__init__()
        self.lan = lan

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_url(newurl, self.lan)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url: str, headers: dict[str, str], timeout: float = 20, tries: int = 3, lan: bool = False) -> bytes:
    _check_url(url, lan)
    opener = urllib.request.build_opener(_Guard(lan))
    last = None
    for _ in range(tries):
        try:
            req = urllib.request.Request(url, headers={k: v for k, v in headers.items() if v})
            with opener.open(req, timeout=timeout) as r:
                return r.read()
        except RuntimeError:
            raise  # refused by the guard: don't retry
        except Exception as e:  # network hiccup: retry
            last = e
    raise RuntimeError(f"download failed from {urlsplit(url).hostname}: {last}")


_ATTR = re.compile(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)')


def _attrs(line: str) -> dict[str, str]:
    return {k: v.strip('"') for k, v in _ATTR.findall(line.split(":", 1)[1] if ":" in line else "")}


@dataclass
class Segment:
    uri: str
    start: float
    dur: float
    seq: int
    key: dict | None = None
    init: str | None = None


@dataclass
class MediaPlaylist:
    segments: list[Segment] = field(default_factory=list)

    def index_at(self, t: float) -> int:
        for i, s in enumerate(self.segments):
            if s.start + s.dur > t:
                return i
        return max(0, len(self.segments) - 1)


def pick_media_playlist(text: str, base: str) -> str | None:
    """For a master playlist, return the URL of the audio (or lowest-bandwidth) playlist."""
    if "#EXT-X-STREAM-INF" not in text:
        return None
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    audio: dict[str, list[dict]] = {}
    variants = []
    for i, ln in enumerate(lines):
        if ln.startswith("#EXT-X-MEDIA:"):
            a = _attrs(ln)
            if a.get("TYPE") == "AUDIO" and a.get("URI"):
                audio.setdefault(a.get("GROUP-ID", ""), []).append(a)
        elif ln.startswith("#EXT-X-STREAM-INF:") and i + 1 < len(lines):
            a = _attrs(ln)
            variants.append((int(a.get("BANDWIDTH", "0") or 0), a.get("AUDIO"), lines[i + 1]))
    if not variants:
        return None
    variants.sort()
    bw, group, uri = variants[0]
    if group and audio.get(group):
        opts = audio[group]
        pick = next((a for a in opts if a.get("LANGUAGE", "").lower().startswith("ja")), None) \
            or next((a for a in opts if a.get("DEFAULT") == "YES"), opts[0])
        return urljoin(base, pick["URI"])
    return urljoin(base, uri)


def parse_media_playlist(text: str, base: str) -> MediaPlaylist:
    pl = MediaPlaylist()
    seq, t, dur, key, init = 0, 0.0, None, None, None
    for ln in (x.strip() for x in text.splitlines()):
        if not ln:
            continue
        if ln.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            seq = int(ln.split(":", 1)[1])
        elif ln.startswith("#EXTINF:"):
            dur = float(ln.split(":", 1)[1].split(",")[0])
        elif ln.startswith("#EXT-X-KEY:"):
            a = _attrs(ln)
            key = None if a.get("METHOD", "NONE") == "NONE" else {
                "method": a["METHOD"], "uri": urljoin(base, a.get("URI", "")), "iv": a.get("IV")}
        elif ln.startswith("#EXT-X-MAP:"):
            init = urljoin(base, _attrs(ln)["URI"])
        elif not ln.startswith("#") and dur is not None:
            pl.segments.append(Segment(urljoin(base, ln), t, dur, seq, key, init))
            t += dur
            seq += 1
            dur = None
    return pl


def load_hls(url: str, headers: dict, lan: bool = False) -> MediaPlaylist:
    text = fetch(url, headers, lan=lan).decode("utf-8", errors="replace")
    if not text.lstrip().startswith("#EXTM3U"):
        raise RuntimeError("not an HLS playlist")
    sub = pick_media_playlist(text, url)
    if sub:
        text = fetch(sub, headers, lan=lan).decode("utf-8", errors="replace")
        url = sub
    pl = parse_media_playlist(text, url)
    if not pl.segments:
        raise RuntimeError("HLS playlist has no segments")
    return pl


def _decrypt(data: bytes, key: bytes, iv: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    d = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    out = d.update(data) + d.finalize()
    pad = out[-1] if out else 0
    return out[:-pad] if 0 < pad <= 16 and out.endswith(bytes([pad]) * pad) else out


class PcmStream:
    """ffmpeg process whose stdout is PCM starting at media time `self.start`."""

    def __init__(self, url: str, headers: dict, pos: float):
        self.url, self.headers = url, headers
        self.lan = lan_allowed(headers)
        self.error: str | None = None
        self.feeder: threading.Thread | None = None
        self.duration: float | None = None  # known for HLS (sum of segment durations)
        if re.search(r"\.m3u8(\?|#|$)", url, re.I) or self._looks_hls():
            pl = load_hls(url, headers, self.lan)
            self.duration = pl.segments[-1].start + pl.segments[-1].dur
            i = pl.index_at(pos)
            self.start = pl.segments[i].start
            self.proc = subprocess.Popen(["ffmpeg", "-nostdin", "-loglevel", "error", "-protocol_whitelist", "pipe",
                                          "-i", "pipe:0", *PCM_ARGS],
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.feeder = threading.Thread(target=self._feed, args=(pl.segments[i:],), daemon=True)
            self.feeder.start()
        else:
            self.start = pos
            local = "://" not in url            # a file path: only the server's own tests/CLI pass these
            if not local:
                _check_url(url, self.lan)
            cmd = ["ffmpeg", "-nostdin", "-loglevel", "error"] + ([] if local else NET_ONLY)
            hdr = {k: v for k, v in headers.items() if k.lower() != "user-agent"}
            if hdr:
                cmd += ["-headers", "".join(f"{k}: {v}\r\n" for k, v in hdr.items())]
            ua = next((v for k, v in headers.items() if k.lower() == "user-agent"), None)
            if ua:
                cmd += ["-user_agent", ua]
            if pos > 0:
                cmd += ["-ss", f"{pos:.2f}"]
            self.proc = subprocess.Popen(cmd + ["-i", url, *PCM_ARGS], stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def _looks_hls(self) -> bool:
        if re.search(r"\.(mp4|webm|mkv|mov|m4v|mp3|m4a|aac|ogg)(\?|#|$)", self.url, re.I):
            return False
        try:
            _check_url(self.url, self.lan)
            req = urllib.request.Request(self.url, headers={**self.headers, "Range": "bytes=0-15"})
            with urllib.request.build_opener(_Guard(self.lan)).open(req, timeout=10) as r:
                return r.read(16).startswith(b"#EXTM3U")
        except Exception:
            return False

    def _feed(self, segments: list[Segment]) -> None:
        keys: dict[str, bytes] = {}
        sent_init = None
        try:
            for s in segments:
                if s.init and s.init != sent_init:
                    self.proc.stdin.write(fetch(s.init, self.headers, lan=self.lan))
                    sent_init = s.init
                data = fetch(s.uri, self.headers, lan=self.lan)
                if s.key and s.key["method"] == "AES-128":
                    if s.key["uri"] not in keys:
                        keys[s.key["uri"]] = fetch(s.key["uri"], self.headers, lan=self.lan)
                    iv = bytes.fromhex(s.key["iv"][2:]) if s.key.get("iv") else s.seq.to_bytes(16, "big")
                    data = _decrypt(data, keys[s.key["uri"]], iv)
                elif s.key:
                    raise RuntimeError(f"unsupported HLS encryption {s.key['method']} (DRM)")
                self.proc.stdin.write(data)
        except (BrokenPipeError, ValueError, OSError):
            return  # ffmpeg was stopped (seek / stop)
        except Exception as e:
            self.error = str(e)[:300]
        finally:
            try:
                self.proc.stdin.close()
            except Exception:
                pass

    def read(self, n: int) -> bytes:
        return self.proc.stdout.read(n)

    def kill(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()

    def wait(self) -> tuple[int, str]:
        rc = self.proc.wait()
        if self.feeder:
            self.feeder.join(timeout=5)
        err = self.error or self.proc.stderr.read().decode(errors="replace").strip().splitlines()[-1:] or ""
        return rc, err if isinstance(err, str) else (err[0] if err else "")
