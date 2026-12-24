"""When each model was last used (Settings → Storage).

Recognition, translation, voice and speaker separation call mark(repo) every time they work;
it is saved in data/models.json as {"since": <start of the record>, "used": {repo: time}}, at most
once every SAVE_EVERY seconds per model (mark is called per sentence). Without configure() (tests,
tools) it does nothing.
"""

import threading
import time
from pathlib import Path

from .jsonio import read_json, write_json

SAVE_EVERY = 600
VOICE_REPOS = {"omnivoice": "k2-fsa/OmniVoice", "voxcpm": "openbmb/VoxCPM2", "chatterbox": "ResembleAI/chatterbox"}

_path: Path | None = None
_data: dict = {"since": 0, "used": {}}
_lock = threading.Lock()


def configure(path: Path):
    global _path, _data
    _path = path
    _data = read_json(path, None) or {}
    _data.setdefault("used", {})
    if not _data.get("since"):
        _data["since"] = time.time()
        try:
            write_json(path, _data)
        except OSError:  # held by another program: nothing is written over what could not be read (vt/jsonio.py)
            pass


def mark(repo: str):
    if _path is None or not repo:
        return
    now = time.time()
    with _lock:
        if now - _data["used"].get(repo, 0) < SAVE_EVERY:
            return
        _data["used"][repo] = now
        try:
            write_json(_path, _data)
        except OSError:
            pass


def snapshot() -> dict:
    with _lock:
        return {"since": _data.get("since", 0), "used": dict(_data["used"])}
