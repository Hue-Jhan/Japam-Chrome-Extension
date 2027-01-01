"""Download model files and the JMdict dictionary into server/data/ (first run only)."""
from __future__ import annotations

import os
import shutil
import sys
import tarfile
import urllib.request
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"

REAZON_NAME = "sherpa-onnx-zipformer-ja-reazonspeech-2024-08-01"
REAZON_URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/{REAZON_NAME}.tar.bz2"
VAD_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx"
JMDICT_URL = "https://www.edrdg.org/pub/Nihongo/JMdict_e.gz"

REAZON_DIR = DATA / "reazonspeech"
VAD_PATH = DATA / "silero_vad.onnx"
JMDICT_GZ = DATA / "JMdict_e.gz"
DICT_DB = DATA / "jmdict.sqlite"
FAV_DB = Path(os.environ.get("JAPAM_FAVORITES") or DATA / "favorites.sqlite")  # env: tests use a scratch copy


def _download(url: str, dest: Path) -> None:
    tmp = dest.with_suffix(dest.suffix + ".part")
    print(f"[japam] downloading {url}", flush=True)
    with urllib.request.urlopen(url) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("content-length", 0))
        done = 0
        while chunk := r.read(1 << 20):
            f.write(chunk)
            done += len(chunk)
            if total:
                print(f"\r[japam]   {done >> 20}/{total >> 20} MB", end="", flush=True)
    print(flush=True)
    tmp.rename(dest)


def reazon_files() -> dict[str, Path]:
    d = REAZON_DIR
    return {
        "encoder": d / "encoder-epoch-99-avg-1.int8.onnx",
        "decoder": d / "decoder-epoch-99-avg-1.int8.onnx",
        "joiner": d / "joiner-epoch-99-avg-1.int8.onnx",
        "tokens": d / "tokens.txt",
    }


def ensure_reazonspeech() -> None:
    files = reazon_files()
    if all(p.exists() for p in files.values()):
        return
    archive = DATA / f"{REAZON_NAME}.tar.bz2"
    if not archive.exists():
        _download(REAZON_URL, archive)
    print("[japam] extracting ReazonSpeech (int8 only)", flush=True)
    REAZON_DIR.mkdir(parents=True, exist_ok=True)
    wanted = {p.name for p in files.values()}
    with tarfile.open(archive, "r:bz2") as tar:
        for m in tar.getmembers():
            name = Path(m.name).name
            if m.isfile() and name in wanted:
                src = tar.extractfile(m)
                assert src is not None
                with open(REAZON_DIR / name, "wb") as out:
                    shutil.copyfileobj(src, out)
    archive.unlink()


def ensure_all() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    if not VAD_PATH.exists():
        _download(VAD_URL, VAD_PATH)
    ensure_reazonspeech()
    if not DICT_DB.exists():
        if not JMDICT_GZ.exists():
            _download(JMDICT_URL, JMDICT_GZ)
        from .dictionary import build_dictionary

        print("[japam] building dictionary database (one time, ~1 min)", flush=True)
        build_dictionary(JMDICT_GZ, DICT_DB)
        JMDICT_GZ.unlink()


if __name__ == "__main__":
    ensure_all()
    sys.exit(0)
