"""Rebuild library.json with what's in the library's folder (when library.json and its .bak are damaged).

Sources, from most complete to least:
  youtube/<id>.json        what yt-dlp saved: title, channel, categories, duration, thumbnail, video and audio
  library/lk_<hash>.json a shared link (vt/links.py): title, link, duration, video, audio, thumbnail
  library/<video>.<ext>    a file imported from the computer or a recording: its copy and thumbnail (<video>.jpg)
  transcripts/<video>.json language, mode, whether it has a summary, the title (name) and the duration (what was
                           already reviewed); a video with a transcript but no file comes back anyway (without
                           `media`, like a freed one)
  audio/<video>/fondo.m4a  the background without the original voice (vt/separation.py)

Not recovered (it was only in library.json): your own collections and imported playlists, the name set by hand,
the title of an imported file (the transcript's or its id stays), the playback point and the short description
(the agent writes it again when the video is opened). Nor the categories chosen by hand.
"""

import re
from pathlib import Path

from . import jsonio
from .separation import FILE

_SAFE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")  # like vt/store.py
_MEDIA = ("mp4", "m4v", "webm", "mkv", "mov", "avi", "ts", "flv", "wmv", "3gp", "mpg", "mpeg",  # video first
          "mp3", "m4a", "wav", "ogg", "opus", "flac", "aac")
_AUDIO = {"mp3", "m4a", "wav", "ogg", "opus", "flac", "aac"}


def _read(p: Path) -> dict | None:
    try:
        d = jsonio.parse(p.read_bytes().decode("utf-8-sig"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def _mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


def _put(v: dict, **kw):
    for k, x in kw.items():
        if x not in (None, "", []):
            v[k] = x


_ODD = (ValueError, TypeError, KeyError, AttributeError, OSError)  # odd data in a file (valid JSON)


def _num(x, default: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _str(x) -> str:
    return x if isinstance(x, str) else ""


def rebuild(root: Path) -> dict:
    """{"videos": {...}, "collections": []} with every video found in the folder. A file with odd
    data is skipped (that video); it never prevents rebuilding the rest or starting up."""
    root = Path(root)
    videos: dict[str, dict] = {}

    def entry(vid: str, source: str, when: float) -> dict:
        return videos.setdefault(vid, {"id": vid, "source": source, "added": when, "opened": when, "position": 0})

    yt, lib, tr = root / "youtube", root / "library", root / "transcripts"
    for m in sorted(yt.glob("*.json")) if yt.is_dir() else ():  # YouTube: what was downloaded
        try:
            _youtube(entry, yt, m)
        except _ODD:
            continue
    if lib.is_dir():  # library/: shared links and files from the computer (also recordings)
        by_stem: dict[str, list[Path]] = {}
        for f in lib.iterdir():
            if f.is_file():
                by_stem.setdefault(f.stem, []).append(f)
        for stem, files in sorted(by_stem.items()):
            try:
                _local(entry, stem, files)
            except _ODD:
                continue
    for f in sorted(tr.glob("*.json")) if tr.is_dir() else ():  # all: language and mode; videos without a file
        try:
            _transcript(entry, videos, f)
        except _ODD:
            continue
    for vid, v in videos.items():  # background without the original voice
        if (root / "audio" / vid / FILE).exists():
            v["bg"] = f"/audio/{vid}/{FILE}"
    return {"videos": videos, "collections": []}


def _youtube(entry, yt: Path, m: Path):
    info = _read(m)
    yid = _str((info or {}).get("id"))
    if not info or not _SAFE.match("yt_" + yid) or m.stem != yid:
        return
    media = _str(info.get("video")) or ("" if info.get("audio_only") else f"/media/yt/{yid}.mp4")
    if media and not (yt / f"{yid}.mp4").exists():
        media = ""
    audio = _str(info.get("audio")) or f"/media/yt/{yid}.m4a"
    has_audio = (yt / f"{yid}.m4a").exists()
    cats = info.get("categories")
    v = entry("yt_" + yid, "youtube", _mtime(m))
    _put(v, title=_str(info.get("title")), duration=_num(info.get("duration")) or None, channel=_str(info.get("channel")),
         categories=[c for c in cats if isinstance(c, str)] if isinstance(cats, list) else None,
         thumb=_str(info.get("thumb")) or f"/thumb/yt/{yid}.jpg",
         media=media or (audio if has_audio else ""), audio=audio if has_audio else "")
    if v.get("media"):
        v["audio_only"] = not media


def _local(entry, stem: str, files: list[Path]):
    if not _SAFE.match(stem):
        return
    exts = {f.suffix.lower().lstrip("."): f for f in files}
    meta = _read(exts["json"]) if stem.startswith("lk_") and "json" in exts else None
    media = next((exts[e] for e in _MEDIA if e in exts), None)
    if meta is None and media is None:
        return
    v = entry(stem, "link" if stem.startswith("lk_") else "file", _mtime(media or exts["json"]))
    if meta:
        _put(v, title=_str(meta.get("title")), duration=_num(meta.get("duration")) or None, url=_str(meta.get("source_url")),
             media=_str(meta.get("video")) or _str(meta.get("audio")), audio=_str(meta.get("audio")),
             thumb=_str(meta.get("thumb")))
        if meta.get("audio_only") or not meta.get("video"):
            v["audio_only"] = True
    else:
        _put(v, media=f"/media/lib/{media.name}", thumb=f"/media/lib/{stem}.jpg" if "jpg" in exts else "")
        if media.suffix.lower().lstrip(".") in _AUDIO:
            v.update(audio=f"/media/lib/{media.name}", audio_only=True)


def _transcript(entry, videos: dict, f: Path):
    vid = f.stem
    if "." in vid or not _SAFE.match(vid):  # <video>.screen.json, <video>.agent.json
        return
    d = _read(f)
    if d is None:
        return
    when = _num(d.get("created")) or _mtime(f)
    ends = [_num(r[1]) for r in d.get("covered") or [] if isinstance(r, list) and len(r) == 2]
    source = "youtube" if vid.startswith("yt_") else "link" if vid.startswith("lk_") else "file"
    known = vid in videos
    v = entry(vid, source, when)
    if not v.get("title"):
        _put(v, title=_str(d.get("name")) or (vid[3:] if source == "youtube" else vid))
    if not v.get("duration") and ends and max(ends) > 0:
        v["duration"] = round(max(ends), 3)
    if source == "youtube" and not v.get("thumb"):
        v["thumb"] = f"/thumb/yt/{vid[3:]}.jpg"
    _put(v, lang=_str(d.get("lang")), mode=_str(d.get("mode")))
    if d.get("summary"):
        v["summarized"] = True
    if known:
        v["added"] = min(v["added"], when)
    v["opened"] = max(v.get("opened") or 0, _num(d.get("updated")))
