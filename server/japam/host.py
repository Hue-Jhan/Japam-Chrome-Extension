"""Chrome native-messaging helper: Chrome starts this only while the Japam extension holds a
connection to it. It launches the server (localhost, fresh secret token) and stops it as soon as the
extension disconnects (extension idle, disabled, or Chrome closed). Nothing runs or listens otherwise.

Protocol (Chrome native messaging): 4-byte little-endian length + UTF-8 JSON, on stdin/stdout.
"""
from __future__ import annotations

import ctypes
import json
import os
import secrets
import signal
import socket
import struct
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent      # server/
LOG = HERE / "data" / "server.log"


def send(msg: dict) -> None:
    data = json.dumps(msg).encode()
    sys.stdout.buffer.write(struct.pack("<I", len(data)) + data)
    sys.stdout.buffer.flush()


def read() -> dict | None:
    head = sys.stdin.buffer.read(4)
    if len(head) < 4:
        return None                                  # Chrome closed the pipe
    (n,) = struct.unpack("<I", head)
    return json.loads(sys.stdin.buffer.read(n) or b"{}")


def free_port(preferred: int = 8765) -> int:
    for port in (preferred, 0):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return s.getsockname()[1]
            except OSError:
                continue
    raise RuntimeError("no free port")


def die_with_parent() -> None:
    # Linux: if this helper is killed (even with SIGKILL), the kernel sends the server SIGTERM.
    ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG


def main() -> None:
    token = secrets.token_urlsafe(32)
    # Chrome passes the caller as the first argument (chrome-extension://<id>/): the server will only
    # talk to that extension, not to any other extension that finds the port.
    caller = next((a.rstrip("/") for a in sys.argv[1:] if a.startswith("chrome-extension://")), "")
    port = free_port()
    LOG.parent.mkdir(parents=True, exist_ok=True)
    from japam.storage import trim_log
    trim_log()
    log = open(LOG, "ab", buffering=0)
    log.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} started by the extension (port {port}) =====\n".encode())
    server = subprocess.Popen(
        [sys.executable, "-m", "japam.server", "--port", str(port)],
        cwd=HERE, env={**os.environ, "JAPAM_TOKEN": token, "JAPAM_ORIGIN": caller, "PYTHONUNBUFFERED": "1"},
        stdin=subprocess.DEVNULL, stdout=log, stderr=log, preexec_fn=die_with_parent,
    )

    def stop(*_):
        if server.poll() is None:
            server.terminate()
            try:
                server.wait(5)
            except subprocess.TimeoutExpired:
                server.kill()
        sys.exit(0)

    signal.signal(signal.SIGTERM, stop)
    # Wait for the server (first run may download models: allow a while).
    deadline = time.time() + 600
    while time.time() < deadline:
        if server.poll() is not None:
            send({"type": "error", "message": f"server exited ({server.returncode}); see {LOG}"})
            return
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{port}/health", headers={"X-Japam-Token": token})
            with urllib.request.urlopen(req, timeout=2) as r:
                if r.status == 200:
                    break
        except Exception:
            time.sleep(0.4)
    else:
        send({"type": "error", "message": "server did not start in time"})
        stop()
    send({"type": "ready", "port": port, "token": token})
    while True:
        msg = read()
        if msg is None or msg.get("type") == "stop":
            stop()


if __name__ == "__main__":
    main()
