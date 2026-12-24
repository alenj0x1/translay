"""Lo que llega de la página por HTTP (PUT): la copia de un archivo local, su miniatura y una grabación por partes.

El guardián (vt/api.py, make_guard) decide de qué biblioteca es cada subida y si quien la manda puede; aquí se escribe en
esa misma (`req.vault`), sin volver a buscarla. Una subida puede tardar horas: al terminar se comprueba que siga valiendo.
"""

import re
import time
import uuid
from pathlib import Path

from . import capture
from .capture import Captures

MEDIA_EXTS = {"mp4", "m4v", "webm", "mkv", "mov", "avi", "ts", "flv", "wmv", "3gp", "mpg", "mpeg", "mp3", "m4a", "wav", "ogg", "opus", "flac", "aac"}


class Uploads:
    def __init__(self, vaults, prefs, notify, backup=None):
        self.vaults, self.prefs, self.notify = vaults, prefs, notify
        self.processor = None  # la cola (vt/app.py la conecta cuando existe)
        self.captures = Captures(lambda cid, lib: (vaults.get(lib) or vaults.main).root / "library", backup=backup)
        vaults.in_use = self.captures.busy

    def routes(self) -> dict:
        return {"/api/upload/": self.media, "/api/thumb/": self.thumb, "/api/capture/": self.capture}

    def _still(self, vid: str, req, what: str) -> bool:
        """Al terminar de llegar una subida: ¿sigue valiendo lo que se autorizó al empezar? Mientras tanto el video pudo
        quedar en otra biblioteca, o recibir su archivo."""
        return self.vaults.home(vid, req.vault.id) is req.vault and (req.owner or not req.vault.taken(vid, what))

    async def media(self, rest, req, body):
        """Copia de un archivo local, para volver a verlo desde la biblioteca."""
        vid = rest  # la misma dirección que revisó el permiso (vt/api.py, make_guard)
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", vid):
            return 400, "id invalido"
        ext = re.sub(r"[^a-z0-9]", "", Path(req.query.get("name", "video.mp4")).suffix.lower())[:5] or "mp4"
        if ext not in MEDIA_EXTS:  # solo video o audio: nada que el navegador abra como página
            return 400, "formato no admitido"
        out = req.vault.root / "library" / f"{vid}.{ext}"
        out.parent.mkdir(parents=True, exist_ok=True)
        videos = req.vault.library.data["videos"]
        known = vid in videos
        tmp = out.with_name(f"{vid}.{uuid.uuid4().hex[:8]}.part")  # propio: dos subidas a la vez no se mezclan
        for old in out.parent.glob(f"{vid}.*.part"):  # las que un corte de luz dejó a medias
            try:
                if time.time() - old.stat().st_mtime > 86400:
                    old.unlink()
            except OSError:
                pass
        try:
            with tmp.open("wb") as f:
                async for chunk in body:
                    f.write(chunk)
            if known and vid not in videos:  # se borró mientras llegaba
                return 409, "el video se elimino"
            if not self._still(vid, req, "media"):
                return 409, "el video ya tiene su archivo"
            tmp.replace(out)
        finally:
            tmp.unlink(missing_ok=True)  # subida cortada: no queda el archivo a medias
        if vid not in videos:  # el archivo llegó antes que el aviso de la página: sin esto quedaría suelto
            req.vault.library.register(vid, title=Path(req.query.get("name", "")).stem[:300] or vid, source="file")
        req.vault.library.set_field(vid, media=f"/media/lib/{out.name}")
        return 200, "OK"

    async def capture(self, rest, req, body):
        """Grabación de pantalla por partes, reanudable (vt/capture.py)."""
        cid, _, seq = rest.partition("/")
        if not capture.ID_RE.fullmatch(cid):
            return 400, "id invalido"
        lib = req.vault.id  # la que se autorizó
        query = {**req.query, "lib": lib}

        def ours():
            return self.vaults.home(cid, lib) is req.vault
        if seq != "end":
            if not seq.isdigit():
                return 400, "parte invalida"
            return await self.captures.part(cid, int(seq), body, lib, query, owner=req.owner, ours=ours)
        async for _ in body:
            pass
        opts = capture.parse_opts(query)
        parts = int(query.get("parts", "0") or 0)
        return await self.captures.finish(cid, parts, opts, lib, self.register(cid, lib, query.get("title"), opts["quality"]),
                                          owner=req.owner)

    def register(self, cid, lib, title, quality, auto=False):
        """La función que agrega la grabación terminada a su biblioteca. auto: la terminó el servidor (la
        página no volvió), así que también la pone en la cola como haría la página y avisa a las pestañas."""
        title = (title or "Grabación de pantalla")[:200]

        def register(out, thumb, duration, replaced=()):
            # donde quedó el archivo: la biblioteca de cuando empezó ya puede ser otra
            v = next((v for v in self.vaults.all() if v.root / "library" == out.parent), None)
            if v is None or self.vaults.home(cid, v.id) is not v:  # ese video es ahora de otra biblioteca: no se toca
                return
            if replaced:  # tramos con el sonido del respaldo: en vivo llegaron mudos, la cola los transcribe
                tr = v.store.open(cid)
                for a, b in replaced:
                    tr.uncover(a, b)
                tr.save()
            v.library.register(cid, title=title, duration=duration, source="file", media=f"/media/lib/{out.name}",
                               thumb=f"/media/lib/{thumb.name}" if thumb else "")
            if quality == "audio":
                v.library.set_field(cid, audio=f"/media/lib/{out.name}", audio_only=True)
            if auto:
                own = v.meta.get("prefs") or {}  # «Al agregar» propio de la biblioteca, o el general
                if own.get("import_mode", self.prefs.values.get("import_mode")) != "descargar":
                    self.processor.add_many([cid])
                self.notify({"type": "library_changed"})
        return register

    async def thumb(self, rest, req, body):
        vid = rest
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", vid):
            return 400, "id invalido"
        out = req.vault.root / "library" / f"{vid}.jpg"
        out.parent.mkdir(parents=True, exist_ok=True)
        data = b""
        async for c in body:  # como mucho 2 MB: lo demás no se guarda en memoria
            data += c[: (2 << 20) - len(data)]
        if not data.startswith(b"\xff\xd8"):
            return 400, "no es una imagen JPEG"
        if not self._still(vid, req, "thumb"):
            return 409, "el video ya tiene su miniatura"
        out.write_bytes(data)
        req.vault.library.set_field(vid, thumb=f"/media/lib/{out.name}")
        return 200, "OK"
