"""What Japam keeps on disk, how big it is, and cleaning it up (for the extension's Storage settings)."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from .models import DATA, DICT_DB, FAV_DB, REAZON_DIR, VAD_PATH

LOG_PATH = DATA / "server.log"
LOG_MAX_BYTES = 2 << 20   # the helper trims the log past this size at each start


def _files(p: Path) -> set[Path]:
    """Real files making up p. Hugging Face caches link model files to shared blobs (even outside the
    repo folder), so links are followed; each real file counts once."""
    if p.is_file():
        return {p.resolve()}
    if p.is_dir():
        return {f.resolve() for f in p.rglob("*") if f.is_file()}
    return set()


def _size(p: Path) -> int:
    return sum(f.stat().st_size for f in _files(p))


def hf_cache_dir(repo: str) -> Path:
    """Where huggingface_hub keeps a downloaded model repo."""
    try:
        from huggingface_hub.constants import HF_HUB_CACHE
        root = Path(HF_HUB_CACHE)
    except Exception:
        root = Path(os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface")) / "hub"
    return root / ("models--" + repo.replace("/", "--"))


def model_path(engine_id: str) -> Path:
    from .asr import ENGINES
    repo = ENGINES[engine_id]["repo"]
    return REAZON_DIR if repo is None else hf_cache_dir(repo)


def report() -> dict:
    from .asr import ENGINES
    files = [
        {"id": "favorites", "label": "Favourite words", "path": str(FAV_DB), "bytes": _size(FAV_DB)},
        {"id": "log", "label": "Server log", "path": str(LOG_PATH), "bytes": _size(LOG_PATH)},
        {"id": "dictionary", "label": "Dictionary (JMdict)", "path": str(DICT_DB), "bytes": _size(DICT_DB)},
        {"id": "vad", "label": "Voice detector", "path": str(VAD_PATH), "bytes": _size(VAD_PATH)},
    ]
    models = []
    for eid, e in ENGINES.items():
        p = model_path(eid)
        models.append({"id": eid, "label": e["label"], "path": str(p), "bytes": _size(p), "deletable": e["repo"] is not None})
    return {"data_dir": str(DATA), "files": files, "models": models}


def clear_log() -> None:
    if LOG_PATH.exists():
        with open(LOG_PATH, "r+b") as f:
            f.truncate(0)


def trim_log() -> None:
    """Keep only the newest part of the log (it would otherwise grow forever)."""
    try:
        if LOG_PATH.stat().st_size > LOG_MAX_BYTES:
            with open(LOG_PATH, "rb") as f:
                f.seek(-LOG_MAX_BYTES // 2, os.SEEK_END)
                tail = f.read()
            LOG_PATH.write_bytes(b"[older log lines trimmed]\n" + tail)
    except OSError:
        pass


def delete_model(engine_id: str) -> int:
    """Remove a downloaded Whisper model from the Hugging Face cache. Returns bytes freed."""
    from .asr import ENGINES
    if engine_id not in ENGINES or ENGINES[engine_id]["repo"] is None:
        raise ValueError("this model can't be deleted (it is Japam's built-in fallback)")
    p = model_path(engine_id)
    hub = p.parent.resolve()
    mine = _files(p)
    # Blobs outside the repo folder may be shared with another downloaded model: keep those.
    others = set()
    for d in hub.glob("models--*"):
        if d.resolve() != p.resolve():
            others |= _files(d)
    outside = {f for f in mine - others if hub in f.parents and p.resolve() not in f.parents}
    freed = sum(f.stat().st_size for f in mine - others)
    if p.exists():
        shutil.rmtree(p)
    for f in outside:
        f.unlink(missing_ok=True)
    return freed


def reveal(which: str) -> None:
    """Open a Japam folder in the desktop's file manager. Only fixed folders, never a path from a request."""
    from .asr import ENGINES
    target = {"data": DATA}.get(which)
    if target is None and which in ENGINES:
        target = model_path(which)
        target = target if target.exists() else target.parent
    if target is None or not target.exists():
        raise ValueError("unknown folder")
    opener = {"darwin": ["open"], "win32": ["explorer"]}.get(sys.platform, ["xdg-open"])
    subprocess.Popen([*opener, str(target)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
