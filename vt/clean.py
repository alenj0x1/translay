"""Lo que trae la carpeta de una biblioteca, revisado al abrirlo: la pudo hacer otra persona.

Un solo lugar decide qué forma tiene cada dato, y el resto de la app ya no tiene que desconfiar: lo que termina siendo el
nombre de un archivo (ids, idiomas), una dirección (miniaturas, playlists) o una cuenta (tiempos) llega bien o no llega.
Un dato raro se quita; el video y lo demás quedan. Lo que escribe la propia app pasa sin cambios.
"""

import hashlib
import math
import re

SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{8,128}$")  # id de un video: también es el nombre de sus archivos
LANG = re.compile(r"^[a-z]{2,3}$")
PERSON = re.compile(r"^[0-9a-f]{8}$")
YT_LIST = re.compile(r"^https://(www\.|m\.|music\.)?youtube\.com/")
# lo que ffmpeg puede abrir: video y audio. Una lista de reproducción (HLS, DASH, concat) nombra otros archivos del equipo o
# de la red, y ffmpeg los abriría
FORMATS = ("mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mpegts,mpeg,mpegvideo,flv,asf,mp3,aac,wav,w64,ogg,flac,"
           "h264,hevc,m4v,ac3,eac3,aiff,caf,amr,rm,dv,image2,jpeg_pipe,png_pipe,webp_pipe,image2pipe")
FF_IN = ["-format_whitelist", FORMATS]  # antes de cada -i de un archivo
FF_SRT = ["-format_whitelist", "srt"]  # solo para los subtítulos que acaba de escribir la app
AV_OPTIONS = {"format_whitelist": FORMATS}  # lo mismo para av.open


def _num(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and -1e12 < x < 1e12 and math.isfinite(x)


def _int(x) -> bool:
    return isinstance(x, int) and not isinstance(x, bool) and 0 <= x < 1e12


def _texts(x) -> bool:
    return isinstance(x, list) and all(isinstance(i, str) for i in x)


def _route(x) -> bool:
    """Una ruta de la app («/media/lib/x.mp4»), nunca otro sitio."""
    return isinstance(x, str) and (not x or (x.startswith("/") and not x.startswith("//") and "\\" not in x))


_VIDEO = {
    **dict.fromkeys(("title", "source", "channel", "mode"), lambda x: isinstance(x, str)),
    **dict.fromkeys(("duration", "added", "opened"), _num),
    **dict.fromkeys(("categories", "cats_extra"), _texts),
    **dict.fromkeys(("media", "audio", "bg"), _route),
    "thumb": lambda x: _route(x) or (isinstance(x, str) and x.startswith("https://i.ytimg.com/")),
    "url": lambda x: isinstance(x, str) and x.startswith(("https://", "http://")),
    "lang": lambda x: isinstance(x, str) and (not x or bool(LANG.fullmatch(x))),
}


def video(vid: str, v: dict) -> dict:
    out = {k: x for k, x in v.items() if k not in _VIDEO or (k not in ("added", "opened") if x is None else _VIDEO[k](x))}
    return {**out, "id": vid} if out.get("id", vid) != vid else out


def fetched(d, vid: str) -> dict:
    """youtube/<id>.json y library/lk_<id>.json: lo que se guardó de un video al bajarlo. Siempre trae video y audio."""
    if not isinstance(d, dict):
        raise ValueError("datos inválidos")
    out = video(vid, d)
    return {**out, "video": out["video"] if _route(out.get("video")) else "", "audio": out.get("audio") or "", "id": vid}


def library(data: dict) -> dict:
    """library.json: los videos con un id que puede ser nombre de archivo, y las colecciones con su forma."""
    videos = {k: video(k, v) for k, v in data["videos"].items() if SAFE_ID.fullmatch(k) and isinstance(v, dict)}
    colls = []
    for c in data.get("collections") if isinstance(data.get("collections"), list) else []:
        if isinstance(c, dict) and isinstance(c.get("id"), str) and isinstance(c.get("name"), str):
            c = {**c, "items": [i for i in c["items"] if isinstance(i, str)] if isinstance(c.get("items"), list) else []}
            if "url" in c and not (isinstance(c["url"], str) and YT_LIST.match(c["url"])):
                c.pop("url")
            colls.append(c)
    return {**data, "videos": videos, "collections": colls}


def _speakers(d: dict) -> dict:
    """Las huellas de voz de cada persona (vt/speakers.py). Una persona unida a otra apunta siempre a un número menor: así
    la búsqueda de con quién quedó nunca da vueltas."""
    out = []
    for s in d.get("speakers") if isinstance(d.get("speakers"), list) else []:
        if (isinstance(s, dict) and _int(s.get("id")) and _int(s.get("n")) and _int(s.get("long", 1))
                and isinstance(s.get("sum"), list) and len(s["sum"]) == 256 and all(map(_num, s["sum"]))):
            out.append(s)
    alias = d.get("alias") if isinstance(d.get("alias"), dict) else {}
    alias = {k: v for k, v in alias.items() if _digits(k) and _int(v) and v < int(k)}
    top = max((s["id"] + 1 for s in out), default=0)
    return {**d, "speakers": out, "alias": alias, "next": max(top, d["next"]) if _int(d.get("next")) else top}


def _digits(k) -> bool:
    return isinstance(k, str) and k.isascii() and k.isdigit() and len(k) < 12


def voices(d) -> dict:
    """voices.json: el archivo con la voz de cada persona de un video."""
    return {k: {**v, "text": v["text"] if isinstance(v.get("text"), str) else "",
                "score": v["score"] if _num(v.get("score")) else 3.0, "version": v["version"] if _int(v.get("version")) else 0}
            for k, v in (d.items() if isinstance(d, dict) else ())
            if _digits(k) and isinstance(v, dict) and isinstance(v.get("file"), str)}


def _sentences(items) -> list[dict]:
    out, seen = [], set()
    for s in items if isinstance(items, list) else []:
        if not (isinstance(s, dict) and _num(s.get("start")) and _num(s.get("end")) and isinstance(s.get("text"), str)):
            continue
        s = dict(s)
        if not _int(s.get("id")) or s["id"] in seen:
            s["id"] = None  # su número va en el nombre de su voz: uno que no lo es se cambia
        seen.add(s["id"])
        for k, ok in (("speaker", _int), ("dub", lambda x: isinstance(x, dict)), ("alt", lambda x: isinstance(x, dict)),
                      ("takes", lambda x: isinstance(x, list) and all(isinstance(t, dict) for t in x)),
                      ("translation", lambda x: isinstance(x, str))):
            if s.get(k) is not None and not ok(s[k]):
                s.pop(k)
        if "alt" in s and s["alt"]:
            s["alt"] = {k: x for k, x in s["alt"].items() if LANG.fullmatch(k) and isinstance(x, dict)}
        out.append(s)
    last = max((s["id"] for s in out if s["id"] is not None), default=0)
    for s in out:
        if s["id"] is None:
            last += 1
            s["id"] = last
    return out


def transcript(data, vid: str) -> dict:
    """La transcripción de un video: su id es siempre el del archivo que se abrió, diga lo que diga adentro."""
    if not isinstance(data, dict):
        raise ValueError("transcripción inválida")
    data = {**data, "id": vid, "segments": _sentences(data.get("segments"))}
    data["covered"] = [[a, b] for a, b in (r for r in data.get("covered") or [] if isinstance(r, list) and len(r) == 2)
                       if _num(a) and _num(b)] if isinstance(data.get("covered"), list) else []
    top = max((s["id"] for s in data["segments"]), default=0)  # next_id es el último número usado
    data["next_id"] = max(top, data["next_id"]) if _int(data.get("next_id")) else top
    for k in ("lang", "target"):
        if data.get(k) and not (isinstance(data[k], str) and LANG.fullmatch(data[k])):
            data.pop(k)
    for k, kind in (("comments", dict), ("speaker_names", dict), ("voice_map", dict), ("speakers", dict), ("summary", dict),
                    ("carry", list), ("name", str), ("mode", str)):
        if data.get(k) is not None and not isinstance(data[k], kind):
            data.pop(k)
    if data.get("speakers"):
        data["speakers"] = _speakers(data["speakers"])
    if data.get("comments"):
        data["comments"] = {k: [c for c in notes if isinstance(c, dict) and isinstance(c.get("text"), str)]
                            for k, notes in data["comments"].items() if isinstance(notes, list)}
    return data


def people(items) -> list[dict]:
    """Personas guardadas. Un id que no es de la app se cambia siempre por el mismo, para que siga siendo la misma persona."""
    out = []
    for p in items if isinstance(items, list) else []:
        if isinstance(p, dict) and isinstance(p.get("name"), str):
            pid = str(p.get("id") or "")
            if not PERSON.fullmatch(pid):
                pid = hashlib.sha256(pid.encode("utf-8", "replace")).hexdigest()[:8]
            out.append({**p, "id": pid, "text": p["text"] if isinstance(p.get("text"), str) else ""})
    return out


def access(acc) -> dict:
    """Quién entra a una biblioteca. Lo que no se entiende queda en privada."""
    if not isinstance(acc, dict) or acc.get("mode") not in ("privada", "clave", "publica") or acc.get("perm") not in ("ver", "importar"):
        pv = acc.get("pv") if isinstance(acc, dict) else 0
        return {"mode": "privada", "perm": "ver", "pv": pv + 1 if _int(pv) else 1}
    return acc if _int(acc.get("pv", 0)) else {**acc, "pv": 0}


def meta(d: dict, colors, icons, pattern) -> dict:
    """vault.json: nombre, color, ícono, dibujo, preferencias y acceso."""
    out = dict(d)
    for k, ok in (("name", lambda x: isinstance(x, str) and x.strip()), ("color", lambda x: x in colors),
                  ("icon", lambda x: x in icons), ("prefs", lambda x: isinstance(x, dict)),
                  ("pattern", lambda x: isinstance(x, str) and pattern.fullmatch(x))):
        if k in out and not ok(out[k]):
            out.pop(k)
    if out.get("access"):
        out["access"] = access(out["access"])
    return out
