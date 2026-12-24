"""Biblioteca: videos traducidos y colecciones.

data/library.json guarda:
  videos       id → {title, duration, source (file|youtube|link), media, audio, thumb,
                     channel, categories, added, opened, position,
                     url (el enlace compartido, si es link), lang (idioma en que se habla; "en" si falta),
                     mode (translate o transcribe, ver vt/store.py), summarized (ya tiene resumen),
                     renamed (la persona le puso nombre: el título ya no se toma de YouTube ni del archivo)}
  collections  [{id, name, items: [ids], created}]   (las que crea la persona)
               + {kind: "playlist", playlist, url, channel}  (playlists importadas de YouTube)

Los videos de una playlist se registran antes de descargarlos (sin `media`): la
cola los descarga en orden. Hasta tenerlos, solo aparecen en su playlist.

Las colecciones automáticas no se guardan: se calculan al pedir la biblioteca.
  recientes    los videos ya en el equipo, del último abierto al primero
  todos        todos los videos de la biblioteca, del último agregado al primero
  canal        una por canal de YouTube
  categoría    una por categoría de YouTube (nombres en español)
"""

import re
import time
import uuid
from pathlib import Path

from . import i18n
from . import clean, jsonio
from .jsonio import write_json

CATEGORIES_ES = {
    "Film & Animation": "Cine y animación", "Autos & Vehicles": "Autos y vehículos",
    "Music": "Música", "Pets & Animals": "Mascotas y animales", "Sports": "Deportes",
    "Travel & Events": "Viajes y eventos", "Gaming": "Videojuegos", "People & Blogs": "Personas y blogs",
    "Comedy": "Comedia", "Entertainment": "Entretenimiento", "News & Politics": "Noticias y política",
    "Howto & Style": "Tutoriales y estilo", "Education": "Educación",
    "Science & Technology": "Ciencia y tecnología", "Nonprofits & Activism": "ONG y activismo",
}

def category_names() -> dict[str, str]:
    """Nombre en español de cada categoría de YouTube → su nombre en el idioma de la app (el id sale del español)."""
    return {
        "Cine y animación": i18n.t("Cine y animación"), "Autos y vehículos": i18n.t("Autos y vehículos"),
        "Música": i18n.t("Música"), "Mascotas y animales": i18n.t("Mascotas y animales"),
        "Deportes": i18n.t("Deportes"), "Viajes y eventos": i18n.t("Viajes y eventos"),
        "Videojuegos": i18n.t("Videojuegos"), "Personas y blogs": i18n.t("Personas y blogs"),
        "Comedia": i18n.t("Comedia"), "Entretenimiento": i18n.t("Entretenimiento"),
        "Noticias y política": i18n.t("Noticias y política"), "Tutoriales y estilo": i18n.t("Tutoriales y estilo"),
        "Educación": i18n.t("Educación"), "Ciencia y tecnología": i18n.t("Ciencia y tecnología"),
        "ONG y activismo": i18n.t("ONG y activismo")}


_FIELDS = ("title", "duration", "source", "media", "audio", "thumb", "channel", "categories", "url", "lang", "mode")


def _keep_name(v: dict, kw: dict) -> dict:
    """Lo que llega de YouTube, de un enlace o del archivo no pisa un nombre puesto a mano."""
    return {k: x for k, x in kw.items() if k != "title"} if v.get("renamed") else kw


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "x"


class Library:
    def __init__(self, path: Path):
        self.path = path
        self.repaired = None  # {videos, aside}: se rearmó al abrirla (vt/librepair.py)
        # tomado por otro programa (se reintenta unos segundos): mejor no arrancar que guardarla vacía encima.
        # Dañado: los archivos quedan donde están hasta tener la biblioteca rearmada y guardada (abajo)
        data, how = jsonio.load_or_fail(path, None, report=False, aside_broken=False,
                                        check=lambda d: isinstance(d, dict) and isinstance(d.get("videos"), dict))
        if how == "bak":
            jsonio.note(path, "bak", jsonio.aside.get(str(path)))
        self.data = data or {"videos": {}, "collections": []}
        self.data = clean.library(self.data)  # la carpeta puede ser de otra persona
        # miniaturas remotas de versiones anteriores → la copia local (se baja una sola vez)
        for vid, v in self.data["videos"].items():
            if "position" in v:  # una versión anterior pudo guardar un tiempo imposible
                v["position"] = jsonio.seconds(v["position"]) or 0
            t = v.get("thumb") or ""
            if t.startswith("https://i.ytimg.com/vi/"):
                v["thumb"] = f"/thumb/yt/{vid[3:]}.jpg"
        self._dirty_at = 0.0
        if how == "broken":  # library.json y su copia dañados (un apagón): se rearma con lo que hay en la carpeta
            from .librepair import rebuild

            bak = path.with_name(path.name + ".bak")
            # primero una copia de lo dañado; recién con la rearmada guardada se reemplaza. Si guardar falla (disco
            # lleno, tomado), los dañados siguen ahí y el próximo arranque lo vuelve a intentar
            aside = jsonio.set_aside([f for f in (path, bak) if f.exists()], copy=True)
            self.data = clean.library(rebuild(path.parent))
            self.save()
            bak.unlink(missing_ok=True)  # el dañado (su copia quedó aparte)
            n = len(self.data["videos"])
            self.repaired = {"videos": n, "aside": aside}
            jsonio.note(path, "broken", aside, kind="library", videos=n,
                        detail=f"se rearmó con {n} videos de su carpeta; las colecciones no se recuperan")

    def save(self):
        write_json(self.path, self.data)

    # ---------------------------------------------------------------- videos
    def twins(self, vids) -> set[str]:
        """De esos ids nuevos, los que solo cambian en mayúsculas con uno que ya está: en Windows sus archivos serían los
        mismos, y uno pisaría al otro."""
        have = {k.lower() for k in self.data["videos"]}
        return {v for v in vids if v not in self.data["videos"] and v.lower() in have}

    def register(self, vid: str, **info) -> dict:
        """Alta o actualización de un video (al abrirlo)."""
        if self.twins([vid]):
            raise ValueError("id de video inválido")
        v = self.data["videos"].setdefault(vid, {"id": vid, "added": time.time(), "position": 0})
        for k in _FIELDS:
            if k == "title" and v.get("renamed"):
                continue
            if info.get(k) not in (None, "", []):
                v[k] = info[k]
        v["opened"] = time.time()
        self.save()
        return v

    def set_field(self, vid: str, **kw):
        v = self.data["videos"].get(vid)
        if v:
            v.update(_keep_name(v, kw))
            self.save()

    def set_fields(self, changes: dict[str, dict]):
        """Varios videos de una vez (un solo guardado)."""
        for vid, kw in changes.items():
            if vid in self.data["videos"]:
                self.data["videos"][vid].update(_keep_name(self.data["videos"][vid], kw))
        if changes:
            self.save()

    def rename_video(self, vid: str, title: str) -> bool:
        """Nombre que le pone la persona (p. ej. a «21_10»): queda aunque se vuelva a descargar."""
        v = self.data["videos"].get(vid)
        title = " ".join(title.split())[:300]
        if not v or not title:
            return False
        v.update(title=title, renamed=True)
        self.save()
        return True

    def position(self, vid: str, t: float):
        """Punto de reproducción (para continuar); se guarda como máximo cada 5 s."""
        v, t = self.data["videos"].get(vid), jsonio.seconds(t)
        if not v or t is None:
            return
        v["position"] = round(min(t, jsonio.seconds(v.get("duration")) or t), 1)
        if time.time() - self._dirty_at > 5:
            self._dirty_at = time.time()
            self.save()

    def remove(self, vid: str):
        self.remove_many([vid])

    def remove_many(self, vids):
        vids = set(vids)
        for vid in vids:
            self.data["videos"].pop(vid, None)
        for c in self.data["collections"]:
            c["items"] = [i for i in c["items"] if i not in vids]
        self.save()

    def clear(self) -> list[str]:
        """Vacía la biblioteca: todos los videos y colecciones. Devuelve los ids borrados."""
        vids = list(self.data["videos"])
        self.data = {"videos": {}, "collections": []}
        self.save()
        return vids

    # ----------------------------------------------------------- colecciones
    def create(self, name: str) -> dict:
        c = {"id": uuid.uuid4().hex[:10], "name": name.strip()[:80] or i18n.t("Sin nombre"), "items": [],
             "created": time.time()}
        self.data["collections"].append(c)
        self.save()
        return c

    def rename(self, cid: str, name: str):
        for c in self.data["collections"]:
            if c["id"] == cid and name.strip():
                c["name"] = name.strip()[:80]
        self.save()

    def delete(self, cid: str) -> list[str]:
        """Borra la colección. Devuelve los videos que quedan huérfanos sin descargar
        (de una playlist): se quitan también de la biblioteca."""
        self.data["collections"] = [c for c in self.data["collections"] if c["id"] != cid]
        used = {i for c in self.data["collections"] for i in c["items"]}
        orphans = [vid for vid, v in self.data["videos"].items()
                   if v.get("source") == "youtube" and not v.get("media") and vid not in used]
        for vid in orphans:
            self.data["videos"].pop(vid, None)
        self.save()
        return orphans

    def add_pending(self, entries: list[dict]) -> list[str]:
        """Videos de YouTube aún sin descargar (enlaces sueltos): la cola los baja en orden."""
        now, out = time.time(), []
        twins = self.twins("yt_" + e["id"] for e in entries)
        for n, e in enumerate(entries):
            vid = "yt_" + e["id"]
            if vid in twins:
                continue
            if vid not in self.data["videos"]:
                self.data["videos"][vid] = {"id": vid, "source": "youtube", "title": e.get("title") or e["id"],
                                            "duration": e.get("duration") or 0, "channel": e.get("channel", ""),
                                            "thumb": f"/thumb/yt/{e['id']}.jpg",  # se guarda al mostrarla
                                            "added": now - n * 1e-3, "position": 0}
            out.append(vid)
        self.save()
        return out

    def import_playlist(self, info: dict, exclude: set | None = None) -> dict:
        """Playlist de YouTube como colección (si ya existe, se actualiza con su orden actual)."""
        c = next((x for x in self.data["collections"] if x.get("playlist") == info["id"]), None)
        if c is None:
            c = {"id": uuid.uuid4().hex[:10], "kind": "playlist", "playlist": info["id"], "items": [],
                 "created": time.time()}
            self.data["collections"].append(c)
        c.update(name=info["title"][:120], url=info["url"], channel=info.get("channel", ""))
        now = time.time()
        exclude = set(exclude or ()) | self.twins("yt_" + e["id"] for e in info["entries"])
        for n, e in enumerate(info["entries"]):
            vid = "yt_" + e["id"]
            if vid not in self.data["videos"] and vid not in exclude:  # exclude: ya en otra biblioteca
                self.data["videos"][vid] = {"id": vid, "source": "youtube", "title": e["title"],
                                            "duration": e["duration"], "channel": e["channel"],
                                            "thumb": e["thumb"], "added": now - n * 1e-3, "position": 0}
        c["items"] = ["yt_" + e["id"] for e in info["entries"]]
        self.save()
        return c

    def toggle(self, cid: str, vid: str, on: bool):
        if cid.startswith("cat-"):  # categoría elegida a mano (al importar en ella)
            names = set(CATEGORIES_ES.values()) | {n for v in self.data["videos"].values() for n in v.get("cats_extra") or []}
            name = next((n for n in names if "cat-" + _slug(n) == cid), None)
            v = self.data["videos"].get(vid)
            if name and v is not None:
                extra = [n for n in v.get("cats_extra") or [] if n != name]
                v["cats_extra"] = extra + [name] if on else extra
                self.save()
            return
        for c in self.data["collections"]:
            if c["id"] == cid:
                if on and vid not in c["items"]:
                    c["items"].insert(0, vid)
                elif not on:
                    c["items"] = [i for i in c["items"] if i != vid]
        self.save()

    # ----------------------------------------------------------------- vista
    def public(self) -> dict:
        videos = self.data["videos"]
        # recientes: lo que está en el equipo y lo recién importado (aún descargándose);
        # lo pendiente de una playlist queda solo en ella
        in_lists = {i for c in self.data["collections"] if c.get("kind") == "playlist" for i in c["items"]}
        recent = sorted((i for i in videos if videos[i].get("media") or i not in in_lists),
                        key=lambda i: -(videos[i].get("opened") or videos[i].get("added", 0)))
        # todos: cada video de la biblioteca (también lo pendiente de descargar), del último agregado al primero
        every = sorted(videos, key=lambda i: -videos[i].get("added", 0))
        auto = [{"id": "recent", "name": i18n.t("Recientes"), "kind": "auto", "items": recent},
                {"id": "all", "name": i18n.t("Todos"), "kind": "auto", "items": every}]
        cat_names = category_names()
        channels, cats = {}, {}
        for vid in recent:
            v = videos[vid]
            if v.get("channel"):
                channels.setdefault(v["channel"], []).append(vid)
            for cat in dict.fromkeys([CATEGORIES_ES.get(c, c) for c in v.get("categories") or []] + (v.get("cats_extra") or [])):
                cats.setdefault(cat, []).append(vid)
        auto += [{"id": "ch-" + _slug(n), "name": n, "kind": "canal", "items": i} for n, i in sorted(channels.items())]
        auto += [{"id": "cat-" + _slug(n), "name": cat_names.get(n, n), "kind": "categoría", "items": i} for n, i in sorted(cats.items())]
        own = [{**c, "kind": c.get("kind", "propia"), "items": [i for i in c["items"] if i in videos]}
               for c in self.data["collections"]]
        return {"videos": videos, "collections": auto[:2] + own + auto[2:]}

    def import_youtube(self, root: Path):
        """Registra los videos de YouTube ya descargados (de antes de la biblioteca)."""
        changed = False
        for meta in root.glob("*.json"):
            try:
                info = jsonio.parse(meta.read_text(encoding="utf-8"))
                vid = "yt_" + info["id"]
                if not clean.SAFE_ID.fullmatch(vid):
                    continue
                info = clean.video(vid, {**info, "id": vid, "media": info.get("video")})
            except (OSError, ValueError, TypeError, KeyError):  # dañado (un apagón): ese video vuelve al bajarlo de nuevo
                continue
            if vid not in self.data["videos"]:
                self.data["videos"][vid] = {"id": vid, "source": "youtube", "added": meta.stat().st_mtime,
                                            "opened": meta.stat().st_mtime, "position": 0,
                                            **{k: info.get(k) for k in _FIELDS if info.get(k) is not None},
                                            "media": info.get("media")}
                changed = True
        if changed:
            self.save()
