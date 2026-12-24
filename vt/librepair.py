"""Rearmar library.json con lo que hay en la carpeta de la biblioteca (cuando library.json y su .bak están dañados).

Fuentes, de la más completa a la menos:
  youtube/<id>.json        lo que guardó yt-dlp: título, canal, categorías, duración, miniatura, video y audio
  library/lk_<huella>.json un enlace compartido (vt/links.py): título, enlace, duración, video, audio, miniatura
  library/<video>.<ext>    un archivo importado del equipo o una grabación: su copia y su miniatura (<video>.jpg)
  transcripts/<video>.json idioma, modo, si tiene resumen, el título (name) y la duración (lo ya revisado);
                           un video con transcripción pero sin archivo vuelve igual (sin `media`, como uno liberado)
  audio/<video>/fondo.m4a  el fondo sin la voz original (vt/separation.py)

No se recupera (solo estaba en library.json): las colecciones propias y las playlists importadas, el nombre puesto a
mano, el título de un archivo importado (queda el de la transcripción o su id), el punto de reproducción y la
descripción corta (el agente la vuelve a escribir al abrir el video). Las categorías elegidas a mano tampoco.
"""

import re
from pathlib import Path

from . import jsonio

_SAFE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")  # como vt/store.py
_MEDIA = ("mp4", "m4v", "webm", "mkv", "mov", "avi", "ts", "flv", "wmv", "3gp", "mpg", "mpeg",  # video primero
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


_ODD = (ValueError, TypeError, KeyError, AttributeError, OSError)  # datos raros en un archivo (JSON válido)


def _num(x, default: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _str(x) -> str:
    return x if isinstance(x, str) else ""


def rebuild(root: Path) -> dict:
    """{"videos": {...}, "collections": []} con cada video que se encuentra en la carpeta. Un archivo con datos
    raros se salta (ese video), nunca impide rearmar el resto ni arrancar."""
    root = Path(root)
    videos: dict[str, dict] = {}

    def entry(vid: str, source: str, when: float) -> dict:
        return videos.setdefault(vid, {"id": vid, "source": source, "added": when, "opened": when, "position": 0})

    yt, lib, tr = root / "youtube", root / "library", root / "transcripts"
    for m in sorted(yt.glob("*.json")) if yt.is_dir() else ():  # YouTube: lo descargado
        try:
            _youtube(entry, yt, m)
        except _ODD:
            continue
    if lib.is_dir():  # library/: enlaces compartidos y archivos del equipo (también grabaciones)
        by_stem: dict[str, list[Path]] = {}
        for f in lib.iterdir():
            if f.is_file():
                by_stem.setdefault(f.stem, []).append(f)
        for stem, files in sorted(by_stem.items()):
            try:
                _local(entry, stem, files)
            except _ODD:
                continue
    for f in sorted(tr.glob("*.json")) if tr.is_dir() else ():  # idioma y modo de todos; videos sin archivo
        try:
            _transcript(entry, videos, f)
        except _ODD:
            continue
    for vid, v in videos.items():  # fondo sin la voz original
        if (root / "audio" / vid / "fondo.m4a").exists():
            v["bg"] = f"/audio/{vid}/fondo.m4a"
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
