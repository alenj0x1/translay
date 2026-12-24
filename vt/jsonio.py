"""JSON on disk that survives a power cut: it is written aside, flushed to disk and replaced in one step.

write_atomic first saves to a unique temporary file (two threads do not step on each other), flushes it to disk
(flush + fsync) and only then replaces the file. Without the fsync, Windows leaves the data in its cache and records
the replacement on disk: a power cut right after left the new file with the right size but full of zeros (it happened
to library.json and its .bak on 2026-12-12, after the computer froze).

write_json also leaves the previous version as <file>.bak, but only if that version can be read: a damaged
file never replaces a good backup.

load (and read_json) uses the backup if the file is damaged. If both are (zeros, truncated, garbage), it sets
them aside as <file>.broken-<date> (nothing is deleted), writes a line in app.log (vt/diag.py) and returns the
default value: the caller decides how to rebuild it (vt/library.py rebuilds the library from what is in its
folder). What was repaired is left in `repairs` to tell the owner (vt/session.py).
"""

import json
import math
import os
import shutil
import threading
import time
import uuid
from pathlib import Path

_locks: dict[str, threading.Lock] = {}
_guard = threading.Lock()
# file → (size, date) of the last thing written or read in full: no need to read it again to know
# that it can be used as a backup (a 1 MB transcript takes ~10 ms to read)
_good: dict[str, tuple[int, int]] = {}
# what has been repaired since the app started: {file, how ("bak" | "broken"), aside, at, …}; vt/session.py shows
# it to the owner once
repairs: list[dict] = []
aside: dict[str, list[str]] = {}  # file → what load set aside the last time (for callers with report=False)
# files load could not open (another program holds them): nothing is written over them until they are read properly,
# because what is in memory are the default values, not their contents
_unread: set[str] = set()
LOCK_WAIT_S = 3.0  # how long opening a held file is retried before giving up


class Unreadable(OSError):
    """A data file that another program holds. The message is the line the person sees (also on the
    startup screen of the desktop app)."""

    def __init__(self, path):
        from . import i18n

        self.path = Path(path)
        super().__init__(i18n.t("Couldn't open {name} in {folder}: another program has it open (an antivirus, a "
                                "cloud sync, an editor). Close it and open Translay again.",
                                name=self.path.name, folder=self.path.parent))


def _lock(path: Path) -> threading.Lock:
    with _guard:
        return _locks.setdefault(str(path), threading.Lock())


def finite(data):
    """The data without NaN or infinities (they become None): JSON has neither and the browser rejects the whole message."""
    if isinstance(data, float):
        return data if math.isfinite(data) else None
    if isinstance(data, dict):
        return {k: finite(v) for k, v in data.items()}
    if isinstance(data, (list, tuple)):
        return [finite(v) for v in data]
    return data


def encode(data, indent=None) -> str:
    """JSON that anyone can read: with a NaN or an infinity in the data, it is written without it."""
    try:
        return json.dumps(data, ensure_ascii=False, indent=indent, allow_nan=False)
    except ValueError:
        return json.dumps(finite(data), ensure_ascii=False, indent=indent, allow_nan=False)


def seconds(value) -> float | None:
    """A moment of the video that comes from outside, in seconds (never negative), or None if it is not a possible time."""
    try:
        t = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return max(0.0, t) if math.isfinite(t) and t < 1e6 else None


def parse(text):
    """json.loads, with a single error type: thousands of lists nested in one another are also a damaged file."""
    try:
        return json.loads(text)
    except RecursionError:
        raise ValueError("JSON nested too deeply") from None


def plain(name) -> bool:
    """Is it an ordinary relative path ("a/b.wav")? Checked before touching the disk: with "\\\\computer\\folder", merely
    asking whether it exists already makes Windows connect to that computer with the person's account."""
    return (isinstance(name, str) and bool(name) and not any(c in name for c in "\\:\0") and not name.startswith("/")
            and ".." not in name.split("/"))


def inside(root, name) -> Path | None:
    """The file `name` of folder `root`, or None if it points outside it: the name comes from a data file,
    and a library folder may belong to someone else."""
    if not plain(name):
        return None
    try:
        root = Path(root).resolve()
        f = (root / name).resolve()
    except (OSError, ValueError):
        return None
    return f if f != root and f.is_relative_to(root) else None


def _dumps(data, indent):
    for i in range(3):  # another thread may be changing the data while it is serialized
        try:
            return encode(data, indent)
        except RuntimeError:
            if i == 2:
                raise


dumps = _dumps  # for callers that write with write_atomic (vt/store.py): retries if another thread changes the data


def replace(tmp: Path, path: Path, tries: int = 20):
    """os.replace with retries: on Windows you cannot replace a file that another program has open at that
    moment (an antivirus, the indexer, someone reading it), and the queue lost the video with "Access is denied"."""
    for i in range(tries):
        try:
            return os.replace(tmp, path)
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(0.1)


def _remember(path: Path):
    try:
        st = os.stat(path)
        _good[str(path)] = (st.st_size, st.st_mtime_ns)
    except OSError:
        _good.pop(str(path), None)


def write_atomic(path: Path, text: str):
    """Writes the whole file or does not touch it, even if the power goes out: temporary → disk (fsync) → replace.
    A file load could not open is not overwritten (Unreadable) until it is read properly."""
    path = Path(path)
    if str(path) in _unread:
        raise Unreadable(path)
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(text.encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
        replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    _remember(path)


def _parses(path: Path) -> bool:
    """Is the file complete JSON? (what this app has just written is not read again)."""
    try:
        st = os.stat(path)
        if _good.get(str(path)) == (st.st_size, st.st_mtime_ns):
            return True
        parse(path.read_bytes().decode("utf-8-sig"))
    except (OSError, ValueError):
        return False
    _remember(path)
    return True


def write_json(path: Path, data, indent: int | None = 1, backup: bool = True):
    path = Path(path)
    with _lock(path):
        text = _dumps(data, indent)
        # the previous version stays as backup (the file is never missing), if it can be read
        if backup and path.exists() and _parses(path):
            bak = path.with_name(path.name + ".bak")
            try:
                bak.unlink(missing_ok=True)
                os.link(path, bak)  # same contents without copying: the replace below leaves .bak with the previous one
            except OSError:
                try:
                    shutil.copyfile(path, bak)
                except OSError:
                    pass
        write_atomic(path, text)


def set_aside(files, copy: bool = False) -> list[str]:
    """Damaged files are set aside (<name>.broken-<date>), never deleted. Returns the new names.
    copy: they are copied and the original stays (the caller replaces it once it has something to replace it with)."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = []
    for f in files:
        f = Path(f)
        dst = f.with_name(f"{f.name}.broken-{stamp}")
        n = 2
        while dst.exists():
            dst, n = f.with_name(f"{f.name}.broken-{stamp}-{n}"), n + 1
        try:
            shutil.copy2(f, dst) if copy else os.replace(f, dst)
            out.append(dst.name)
        except OSError:
            pass
    return out


def note(path: Path, how: str, aside: list[str] | None = None, **extra):
    """A repair: a line in app.log and the list used to tell the owner."""
    from . import diag

    path = Path(path)
    item = {"file": str(path), "name": path.name, "how": how, "aside": aside or [], "at": time.time(), **extra}
    repairs.append(item)
    if how == "bak":
        msg = f"{path} was damaged: its copy {path.name}.bak was used" + (f" (the damaged file was kept as {aside[0]})" if aside else "")
    else:
        both = any(a.startswith(path.name + ".bak.") for a in aside or [])
        msg = (f"{path} and its copy were damaged" if both else f"{path} was damaged") + \
            f" (set aside as: {', '.join(aside or []) or '-'})"
    if extra.get("detail"):
        msg += "; " + str(extra["detail"])
    diag.error("data.repaired", msg)
    return item


_LOCKED, _BAD = object(), object()  # held by another program · not the expected JSON


def _read(f: Path, wait: float):
    """The file's bytes, None if it does not exist, or _LOCKED if another program holds it (retried for `wait` s)."""
    end = time.monotonic() + wait
    while True:
        try:
            return f.read_bytes()
        except FileNotFoundError:
            return None
        except OSError:
            if time.monotonic() >= end:
                return _LOCKED
            time.sleep(0.25)


def _parse(raw, check):
    try:
        data = parse(raw.decode("utf-8-sig"))
    except ValueError:  # zeros, cut off halfway, another encoding
        return _BAD
    return data if check is None or check(data) else _BAD


def load(path: Path, default=None, check=None, report: bool = True, use_bak: bool = True,
         aside_broken: bool = True, wait: float | None = None, fix=None) -> tuple[object, str]:
    """Reads a JSON file saved with write_json. Returns (data, how):
      ok          it was read
      bak         the file was damaged: it is set aside and the .bak becomes the file again (and stays as .bak too)
      missing     neither of the two exists: data = default
      unreadable  it could not be opened (another program holds it) even with retries: data = default, nothing is
                  touched and write_json/write_atomic do not overwrite it (Unreadable) until a load reads it properly. A
                  held file never falls back to the .bak: that is the previous version, and the next save would push the
                  good one out
      broken      both damaged (or the only one there is): they are set aside (aside_broken=False: they stay where they
                  are, for callers that replace them only once they have something to do it with) and data = default
    check(data) → bool: besides being JSON, it must have the expected shape (e.g. a dict with "videos").
    fix(data) → data: what comes out of the backup should look like this before it becomes the file again
    (vt/vaults.py closes its access): the uncorrected previous version never reaches disk, not even if the app is cut
    off right after.
    use_bak=False: whatever grants permissions (auth.json, webhooks.json, libraries.json) never goes back to a previous
    version: a revoked key, a changed password or a removed webhook must not come back to life from the backup."""
    path = Path(path)
    key = str(path)
    wait = LOCK_WAIT_S if wait is None else wait
    aside.pop(key, None)
    raw = _read(path, wait)
    if raw is _LOCKED:
        _unread.add(key)
        return default, "unreadable"
    if raw is not None:
        data = _parse(raw, check)
        if data is not _BAD:
            _unread.discard(key)
            _remember(path)
            return data, "ok"
    bad = [path] if raw is not None else []
    bak = path.with_name(path.name + ".bak")
    braw = _read(bak, wait) if use_bak else None
    if braw is _LOCKED:  # the file is unusable and the backup is held: nothing is touched
        _unread.add(key)
        return default, "unreadable"
    _unread.discard(key)
    if braw is not None:
        data = _parse(braw, check)
        if data is not _BAD:
            text = braw.decode("utf-8-sig")
            if fix:
                data = fix(data)
                text = dumps(data, 1)
            moved = []
            if bad or fix:  # the damaged one is set aside and the backup becomes the file again (and stays as .bak too)
                with _lock(path):
                    moved = aside[key] = set_aside(bad)
                    try:
                        write_atomic(path, text)
                    except OSError:
                        pass
            if report:
                note(path, "bak", moved)
            return data, "bak"
        bad.append(bak)
    if not bad:
        return default, "missing"
    if not aside_broken:
        return default, "broken"
    moved = aside[key] = set_aside(bad)
    if report:
        note(path, "broken", moved)
    return default, "broken"


def load_or_fail(path: Path, default=None, check=None, **kw) -> tuple[object, str]:
    """load for what the app needs in order to start: if held by another program, it does not start (Unreadable, with a
    message the person understands) instead of going on with the default values and saving them on top."""
    data, how = load(path, default, check, **kw)
    if how == "unreadable":
        raise Unreadable(path)
    return data, how


def read_json(path: Path, default=None):
    return load(path, default)[0]
