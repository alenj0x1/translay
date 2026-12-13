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

import json
import re
from pathlib import Path

_SAFE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")  # como vt/store.py
_MEDIA = ("mp4", "m4v", "webm", "mkv", "mov", "avi", "ts", "flv", "wmv", "3gp", "mpg", "mpeg",  # video primero
          "mp3", "m4a", "wav", "ogg", "opus", "flac", "aac")
_AUDIO = {"mp3", "m4a", "wav", "ogg", "opus", "flac", "aac"}


def _read(p: Path) -> dict | None:
    try:
        d = json.loads(p.read_bytes().decode("utf-8-sig"))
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


def rebuild(root: Path) -> dict:
    """{"videos": {...}, "collections": []} con cada video que se encuentra en la carpeta."""
    root = Path(root)
    videos: dict[str, dict] = {}

    def entry(vid: str, source: str, when: float) -> dict:
        return videos.setdefault(vid, {"id": vid, "source": source, "added": when, "opened": when, "position": 0})

    # YouTube: lo descargado
    yt = root / "youtube"
    for m in sorted(yt.glob("*.json")) if yt.is_dir() else ():
        info = _read(m)
        yid = str((info or {}).get("id") or "")
        if not info or not _SAFE.match("yt_" + yid) or m.stem != yid:
            continue
        v = entry("yt_" + yid, "youtube", _mtime(m))
        media = info.get("video") or ("" if info.get("audio_only") else f"/media/yt/{yid}.mp4")
        if media and not (yt / f"{yid}.mp4").exists():
            media = ""
        audio = info.get("audio") or f"/media/yt/{yid}.m4a"
        has_audio = (yt / f"{yid}.m4a").exists()
        _put(v, title=info.get("title"), duration=info.get("duration"), channel=info.get("channel"),
             categories=info.get("categories"), thumb=info.get("thumb") or f"/thumb/yt/{yid}.jpg",
             media=media or (audio if has_audio else ""), audio=audio if has_audio else "")
        if v.get("media"):
            v["audio_only"] = not media

    # library/: enlaces compartidos y archivos del equipo (también grabaciones)
    lib = root / "library"
    if lib.is_dir():
        by_stem: dict[str, list[Path]] = {}
        for f in lib.iterdir():
            if f.is_file():
                by_stem.setdefault(f.stem, []).append(f)
        for stem, files in sorted(by_stem.items()):
            if not _SAFE.match(stem):
                continue
            exts = {f.suffix.lower().lstrip("."): f for f in files}
            meta = _read(exts["json"]) if stem.startswith("lk_") and "json" in exts else None
            media = next((exts[e] for e in _MEDIA if e in exts), None)
            if meta is None and media is None:
                continue
            v = entry(stem, "link" if stem.startswith("lk_") else "file", _mtime(media or exts["json"]))
            if meta:
                _put(v, title=meta.get("title"), duration=meta.get("duration"), url=meta.get("source_url"),
                     media=meta.get("video") or meta.get("audio"), audio=meta.get("audio"), thumb=meta.get("thumb"))
                if meta.get("audio_only") or not meta.get("video"):
                    v["audio_only"] = True
            else:
                _put(v, media=f"/media/lib/{media.name}", thumb=f"/media/lib/{stem}.jpg" if "jpg" in exts else "")
                if media.suffix.lower().lstrip(".") in _AUDIO:
                    v.update(audio=f"/media/lib/{media.name}", audio_only=True)

    # transcripciones: idioma y modo de todos, y los videos que no tienen archivo
    tr = root / "transcripts"
    for f in sorted(tr.glob("*.json")) if tr.is_dir() else ():
        vid = f.stem
        if "." in vid or not _SAFE.match(vid):  # <video>.screen.json, <video>.agent.json
            continue
        d = _read(f)
        if d is None:
            continue
        when = float(d.get("created") or _mtime(f))
        source = "youtube" if vid.startswith("yt_") else "link" if vid.startswith("lk_") else "file"
        known = vid in videos
        v = entry(vid, source, when)
        covered = [r for r in d.get("covered") or [] if isinstance(r, list) and len(r) == 2]
        if not v.get("title"):
            _put(v, title=d.get("name") or (vid[3:] if source == "youtube" else vid))
        if not v.get("duration") and covered:
            v["duration"] = round(max(b for _, b in covered), 3)
        if source == "youtube" and not v.get("thumb"):
            v["thumb"] = f"/thumb/yt/{vid[3:]}.jpg"
        _put(v, lang=d.get("lang"), mode=d.get("mode"))
        if d.get("summary"):
            v["summarized"] = True
        if known:
            v["added"] = min(v["added"], when)
        v["opened"] = max(v.get("opened") or 0, float(d.get("updated") or 0))

    # fondo sin la voz original
    for vid, v in videos.items():
        if (root / "audio" / vid / "fondo.m4a").exists():
            v["bg"] = f"/audio/{vid}/fondo.m4a"
    return {"videos": videos, "collections": []}
