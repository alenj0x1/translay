"""API HTTP (JSON) para integrar el traductor con otras apps, inicio de sesión y red local.

Autenticación: Authorization: Bearer vt_…  (Ajustes → Acceso y API → Claves).
Una clave sirve para todas las bibliotecas o para una; "lectura" o "escritura".
Desde este mismo equipo, sin clave, la API responde como al dueño.

  GET    /api/v1                                  esta lista
  GET    /api/v1/events                           eventos de los webhooks
  GET    /api/v1/libraries                        bibliotecas
  GET    /api/v1/libraries/{lib}                  una biblioteca
  GET    /api/v1/libraries/{lib}/videos           ?collection=&limit=&offset=
  GET    /api/v1/libraries/{lib}/collections
  GET    /api/v1/libraries/{lib}/search?q=        en las transcripciones
  POST   /api/v1/libraries/{lib}/import           {"urls": [...], "mode": "traducir|descargar", "priority": false,
                                                   "lang": "auto|en|pt|it|ja|ko|es", "task": "translate|transcribe"}
                                                   YouTube o Dropbox; lang "auto" (por defecto): se detecta;
                                                   task: traducir y doblar, o solo transcribir (si falta, lo
                                                   que está en el idioma propio de Ajustes solo se transcribe)
  GET    /api/v1/libraries/{lib}/glossary         ·  PUT {"entries": [{"src", "dst"}]}
  GET    /api/v1/videos/{id}                      datos (idioma y modo incluidos), avance y estado en la cola
  PATCH  /api/v1/videos/{id}                      {"title": "…"}  le cambia el nombre
  GET    /api/v1/videos/{id}/transcript           frases en su idioma (text) y traducidas (translation)
  GET    /api/v1/videos/{id}/screen-text          texto escrito en el video: items [{start, end, box (x, y, w, h en
                                           fracción del cuadro), kind (text, comment, code, command, link, email, handle, ui),
                                           text, translation, bg, fg}], done
  GET    /api/v1/videos/{id}/context?position=    todo el video en Markdown para un agente: datos, resumen,
                                           transcripción con hora y persona, traducción y lo escrito en
                                           pantalla; position (segundos) dice hasta dónde se vio
  GET    /api/v1/videos/{id}/subtitles?lang=es  SRT: es (traducción) | orig o el código del idioma del video
  GET    /api/v1/videos/{id}/summary              resumen: overview (de qué se trató), points [{t, text}], model,
                                                   y state si se está haciendo (en cola, descargando, resumiendo)
  POST   /api/v1/videos/{id}/summary              {"force": false}  lo pide (a la cola del resumen); force lo rehace
  DELETE /api/v1/videos/{id}                      lo borra con sus archivos
  GET    /api/v1/queue?library=                   cola
  POST   /api/v1/queue                            {"video": id, "priority": false}
  DELETE /api/v1/queue/{id}
  POST   /api/v1/queue/pause  ·  /queue/resume    detiene o reanuda procesamiento y descargas (clave para todas las bibliotecas)
  POST   /api/v1/exports                          {"videos": [...], "kinds": ["es_video", "srt_es", …],
                                                   (también txt_es, txt_orig y summary: texto y resumen)
                                                   "audio": "m4a|mp3|opus", "quality": "alta|media|liviana",
                                                   "video": "original|480p|360p",
                                                   "layout": "flat|channel|collection|playlist|folder",
                                                   "folder": "nombre", "dest": "D:/Exportado"}  formato y calidad del
                                                   audio, altura del video, carpetas del .zip («folder»: todo en
                                                   una con ese nombre) y, solo el dueño desde este equipo, una carpeta
                                                   donde dejar el resultado (sin «dest», se descarga)
  GET    /api/v1/exports/{id}                     estado y enlace de descarga

Inicio de sesión (la vista): POST /api/auth/login {password, vault?} · POST /api/auth/logout · GET /api/auth/me
"""

import asyncio
import json
import re
import socket
import time

from . import events, jsonio, langs
from .auth import is_local
from .exporter import KINDS, srt

COOKIE = "vt_s"


class CollectorWS:
    """WebSocket de mentira: la API reutiliza la lógica de la sesión y junta sus respuestas."""

    def __init__(self):
        self.msgs: list[dict] = []
        self.request = None

    async def send_json(self, obj):
        self.msgs.append(obj)

    def last(self, kind: str) -> dict | None:
        return next((m for m in reversed(self.msgs) if m.get("type") == kind), None)


class Admin:
    """Acceso, claves, webhooks y red local (lo que el dueño maneja en Ajustes)."""

    def __init__(self, auth, hooks, port: int):
        self.auth, self.hooks, self.port = auth, hooks, port
        self.server = None
        self._lan: list = []

    @staticmethod
    def lan_ips() -> list[str]:
        ips = set()
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                ips.add(info[4][0])
        except OSError:
            pass
        try:  # la que sale a la red (sin enviar nada)
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("10.255.255.255", 1))
            ips.add(s.getsockname()[0])
            s.close()
        except OSError:
            pass
        return sorted(ip for ip in ips if not ip.startswith(("127.", "169.254.")))

    @property
    def network(self) -> bool:
        return bool(self.auth.data.get("network"))

    async def set_network(self, on: bool):
        """Escuchar también en la red local (otros equipos y celulares de la misma red)."""
        for srv in self._lan:
            srv.close()
        self._lan = []
        if on and self.server:
            for ip in self.lan_ips():
                try:
                    self._lan.append(await self.server.listen(ip, self.port))
                except OSError as e:
                    print(f"[red] {ip}:{self.port}: {e}", flush=True)
        if self.auth.data.get("network") != on:
            self.auth.data["network"] = on
            self.auth._save()

    def public(self) -> dict:
        urls = [f"http://{ip}:{self.port}" for ip in self.lan_ips()] if self.network else []
        return {**self.hooks.public(), "type": "admin", "owner_set": self.auth.owner_set,
                "keys": self.auth.keys_public(), "network": self.network, "urls": urls, "port": self.port}


class Api:
    def __init__(self, vaults, auth, processor, exporter, make_session):
        self.vaults, self.auth, self.processor, self.exporter = vaults, auth, processor, exporter
        self._fails: dict[str, list[float]] = {}  # intentos fallidos por equipo (últimos 10 min)
        self._login_sem = asyncio.Semaphore(2)  # scrypt pesa: como mucho dos a la vez
        self.make_session = make_session  # (biblioteca, acceso) → Session con CollectorWS

    # ------------------------------------------------------------ sesión de la vista
    async def auth_route(self, req):
        sub = req.path[len("/api/auth/"):]
        if sub == "login" and req.method == "POST":
            body = req.json() or {}
            ip = req.peer or ""
            now = time.time()
            fails = self._fails[ip] = [t for t in self._fails.get(ip, []) if now - t < 600]
            if len(fails) >= 10:  # diez fallos en diez minutos: ese equipo espera
                return 429, {"error": "demasiados intentos; espera unos minutos"}, {}
            await asyncio.sleep(0.4)  # frena los intentos en ráfaga
            async with self._login_sem:  # el hash corre aparte: el servidor sigue respondiendo
                vault = str(body.get("vault", "") or "")
                grant = await asyncio.get_running_loop().run_in_executor(
                    None, self.auth.verify, str(body.get("password", "")), vault)
            token = None if grant is False else self.auth.login("", vault, req.cookies.get(COOKIE, ""), grant)
            if not token:
                fails.append(now)
                return 401, {"error": "contraseña incorrecta"}, {}
            self._fails.pop(ip, None)
            return 200, {"ok": True}, {"Set-Cookie": f"{COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; "
                                                     f"Max-Age={30 * 86400}"}
        if sub == "logout" and req.method == "POST":
            self.auth.logout(req.cookies.get(COOKIE, ""))
            return 200, {"ok": True}, {"Set-Cookie": f"{COOKIE}=; Path=/; Max-Age=0"}
        if sub == "me":
            return 200, self.auth.access(req).public(), {}
        return 404, {"error": "no existe"}, {}

    # ------------------------------------------------------------------- API v1
    async def route(self, req):
        acc = self.auth.access(req)
        if not acc.any:
            return 401, {"error": "falta una clave de API válida (Authorization: Bearer vt_…)"}, {}
        parts = [p for p in req.path[len("/api/v1"):].split("/") if p]
        m = req.method
        try:
            return await self._dispatch(req, acc, parts, m)
        except PermissionError as e:
            return 403, {"error": str(e) or "sin permiso"}, {}
        except (KeyError, LookupError) as e:
            return 404, {"error": str(e).strip("'") or "no existe"}, {}
        except ValueError as e:
            return 400, {"error": str(e)}, {}

    def _vault(self, acc, lib: str, write: bool = False):
        v = self.vaults.get(lib)
        if v is None or not acc.can_view(lib):
            raise LookupError("biblioteca no encontrada")
        if write and not self._can_write(acc, lib):
            raise PermissionError("esta clave es de solo lectura")
        return v

    @staticmethod
    def _can_write(acc, lib) -> bool:
        return acc.owner or acc.perm(lib) == "escritura"

    def _video(self, acc, vid: str, write: bool = False):
        v = self.vaults.of(vid)
        if v is None or not acc.can_view(v.id):
            raise LookupError("video no encontrado")
        if write and not self._can_write(acc, v.id):
            raise PermissionError("esta clave es de solo lectura")
        return v

    def _video_public(self, v, vid: str) -> dict:
        e = v.library.data["videos"][vid]
        out = {"id": vid, "library": v.id, **{k: e.get(k) for k in ("title", "duration", "source", "channel",
                                                                     "categories", "added", "url")},
               "lang": e.get("lang") or langs.DEFAULT_SOURCE,
               "mode": e.get("mode") or ("transcribe" if e.get("lang") == langs.target() else "translate")}
        out.update({k: v.url(e[k]) for k in ("media", "audio", "thumb") if e.get(k)})
        try:
            out["progress"] = self.processor.progress(vid)
        except Exception:
            out["progress"] = {"asr": 0, "dub": 0}
        j = self.processor._job(vid)
        out["queue"] = {k: j.get(k) for k in ("state", "prio", "error", "dl")} if j else None
        return out

    async def _session(self, vault, acc):
        sess = self.make_session(vault, acc)
        sess.vault = vault
        return sess

    async def _dispatch(self, req, acc, p, m):
        if not p:
            return 200, {"version": 1, "doc": __doc__.split("Inicio de sesión")[0].strip()}, {}
        head = p[0]
        if head == "events":
            return 200, events.CATALOG, {}
        # ---------------------------------------------------------- bibliotecas
        if head == "libraries":
            if len(p) == 1:
                items = [i for i in self.vaults.public() if acc.can_view(i["id"])]
                if not acc.owner:
                    items = [{k: v for k, v in i.items() if k not in ("path", "access")} for i in items]
                return 200, items, {}
            v = self._vault(acc, p[1])
            if len(p) == 2:
                info = v.info()
                if not acc.owner:
                    info = {k: x for k, x in info.items() if k not in ("path", "access")}
                return 200, info, {}
            what = p[2]
            if what == "videos":
                data = v.library.public()
                coll = req.query.get("collection", "all")
                c = next((x for x in data["collections"] if x["id"] == coll), None)
                if c is None:
                    raise LookupError("colección no encontrada")
                off, lim = int(req.query.get("offset", 0)), min(500, int(req.query.get("limit", 100)))
                ids = c["items"][off:off + lim]
                return 200, {"total": len(c["items"]), "offset": off,
                             "videos": [self._video_public(v, i) for i in ids if i in v.library.data["videos"]]}, {}
            if what == "collections":
                return 200, [{k: c.get(k) for k in ("id", "name", "kind", "url", "channel")} | {"count": len(c["items"])}
                             for c in v.library.public()["collections"]], {}
            if what == "search":
                sess = await self._session(v, acc)
                await sess._search(req.query.get("q", ""))
                r = sess.ws.last("search_results") or {}
                return 200, {"q": r.get("q"), "total": r.get("total", 0), "results": r.get("results", [])}, {}
            if what == "import" and m == "POST":
                v = self._vault(acc, p[1], write=True)
                body = req.json() or {}
                urls = [str(u) for u in body.get("urls") or ([body["url"]] if body.get("url") else [])]
                if not urls:
                    raise ValueError("faltan los enlaces (urls)")
                mode = str(body.get("mode", ""))
                if mode not in ("", "traducir", "descargar"):
                    raise ValueError("mode: traducir o descargar")
                lang = str(body.get("lang") or "auto")
                if lang != "auto" and not langs.is_source(lang):
                    raise ValueError("lang: auto o " + ", ".join(langs.SOURCES))
                task = str(body.get("task") or "")
                if task not in ("", "translate", "transcribe"):
                    raise ValueError("task: translate o transcribe")
                sess = await self._session(v, acc)
                await sess._batch(urls, "", True, bool(body.get("priority")), mode, lang=lang, tmode=task)
                r = sess.ws.last("batch_added") or {}
                return 202, {"videos": r.get("videos", 0), "playlists": r.get("playlists", 0),
                             "elsewhere": r.get("elsewhere", {})}, {}
            if what == "glossary":
                if m == "PUT":
                    v = self._vault(acc, p[1], write=True)
                    body = req.json() or {}
                    sess = await self._session(v, acc)
                    await sess._glossary({"type": "glossary_set", "entries": body.get("entries") or []})
                return 200, {"entries": v.glossary.entries}, {}
            raise LookupError("no existe")
        # ---------------------------------------------------------------- videos
        if head == "videos" and len(p) >= 2:
            vid = p[1]
            if len(p) == 2 and m == "DELETE":
                v = self._video(acc, vid, write=True)
                sess = await self._session(v, acc)
                await sess._delete({"type": "lib_delete", "videos": [vid]})
                return 200, {"deleted": vid}, {}
            if len(p) == 2 and m == "PATCH":
                v = self._video(acc, vid, write=True)
                title = str((req.json() or {}).get("title") or "").strip()
                if not title:
                    raise ValueError("falta el nombre (title)")
                sess = await self._session(v, acc)
                await sess._library({"type": "lib_rename", "video": vid, "title": title})
                return 200, self._video_public(v, vid), {}
            v = self._video(acc, vid)
            if len(p) == 2:
                return 200, self._video_public(v, vid), {}
            tr = v.store.open(vid)
            if p[2] == "transcript":
                return 200, {"id": vid, "segments": [{k: s.get(k) for k in ("id", "start", "end", "text", "translation",
                                                                             "speaker")} for s in tr.segments],
                             "speaker_names": tr.data.get("speaker_names") or {}, "comments": tr.comments,
                             "lang": tr.lang, "mode": tr.mode}, {}
            if p[2] == "summary":
                sums = self.exporter.summaries
                if m == "POST":
                    if not self._can_write(acc, v.id):
                        raise PermissionError("resumir requiere una clave de escritura")
                    queued = sums is not None and sums.request(vid, bool((req.json() or {}).get("force")))
                    if not queued and not tr.data.get("summary"):
                        raise ValueError("este video aún no tiene transcripción")
                    return 202, {"id": vid, "state": sums.state(vid) if sums else None}, {}
                return 200, {"id": vid, **(tr.data.get("summary") or {}),
                             "state": sums.state(vid) if sums else None}, {}
            if p[2] == "screen-text":
                st = self.processor.screen.public(vid) if self.processor.screen else None
                if st is None:
                    raise LookupError("este video aún no tiene texto en pantalla")
                return 200, {"id": vid, **st}, {}
            if p[2] == "context":
                from .videocontext import markdown

                pos = req.query.get("position")
                screen = self.processor.screen.load(vid) if self.processor.screen else None
                text = markdown(v.library.data["videos"].get(vid) or {}, tr, screen,
                                jsonio.seconds(pos))
                return 200, text, {"Content-Type": "text/markdown; charset=utf-8"}
            if p[2] == "subtitles":
                lang = req.query.get("lang", langs.target())
                if lang == langs.target() and tr.lang != langs.target() and not tr.translates:
                    raise LookupError("este video solo se transcribe: pide lang=orig")
                field = "translation" if lang == langs.target() and tr.lang != langs.target() else "text"
                return 200, srt(tr.segments, field), {
                    "Content-Type": "application/x-subrip; charset=utf-8"}
            raise LookupError("no existe")
        # ------------------------------------------------------------------ cola
        if head == "queue":
            if len(p) == 1 and m == "GET":
                lib = req.query.get("library")
                jobs = [j for j in self.processor.public()["jobs"] if acc.can_view(j.get("lib") or "principal")
                        and (not lib or (j.get("lib") or "principal") == lib)]
                q = self.processor.public()
                return 200, {"paused": q["paused"], "current": q["current"] if acc.owner else None,
                             "blocked_until": q["blocked_until"], "jobs": jobs}, {}
            if len(p) == 1 and m == "POST":
                body = req.json() or {}
                vid = str(body.get("video", ""))
                self._video(acc, vid, write=True)
                self.processor.add(vid, front=bool(body.get("priority")))
                return 202, {"queued": vid}, {}
            if len(p) == 2 and p[1] in ("pause", "resume") and m == "POST":
                if not (acc.owner or all(self._can_write(acc, v.id) for v in self.vaults.all())):
                    raise PermissionError("pausar la cola requiere una clave de escritura para todas las bibliotecas")
                self.processor.set_paused(p[1] == "pause")
                return 200, {"paused": p[1] == "pause"}, {}
            if len(p) == 2 and m == "DELETE":
                self._video(acc, p[1], write=True)
                self.processor.remove(p[1])
                return 200, {"removed": p[1]}, {}
        # ------------------------------------------------------------ exportar
        if head == "exports":
            if len(p) == 1 and m == "POST":
                body = req.json() or {}
                vids = [str(x) for x in body.get("videos", [])]
                for vid in vids:
                    self._video(acc, vid)
                kinds = [k for k in body.get("kinds", []) if k in KINDS]
                if not kinds:
                    raise ValueError("kinds: " + ", ".join(KINDS))
                if body.get("dest") and not (acc.owner and acc.local):
                    raise PermissionError("solo el dueño, desde este equipo, exporta a una carpeta del equipo")
                job = self.exporter.add(vids, kinds, str(body.get("name", ""))[:120], str(body.get("audio") or "m4a"),
                                        str(body.get("layout") or "flat"), str(body.get("folder", ""))[:120],
                                        str(body.get("quality") or "alta"), str(body.get("video") or "original"),
                                        str(body.get("dest") or ""))
                return 202, {"id": job["id"], "state": job["state"]}, {}
            if len(p) == 2 and m == "GET":
                j = next((x for x in self.exporter.public()["jobs"] if x["id"] == p[1]), None)
                if j is not None and not acc.owner:  # solo exportaciones de videos que se pueden ver
                    vs = [self.vaults.of(v) for v in j.get("videos") or []]
                    if not vs or not all(v is not None and acc.can_view(v.id) for v in vs):
                        j = None
                if j is None:
                    raise LookupError("exportación no encontrada")
                return 200, j, {}
        raise LookupError("no existe")


_UPLOAD = re.compile(r"/api/(?:upload|thumb|capture)/([A-Za-z0-9_-]{8,128})(?:/(?:end|[0-9]{1,9}))?")


def make_guard(auth, vaults):
    """Quién puede pedir cada archivo: los de una biblioteca, quien puede verla."""

    def guard(req):
        p = req.path
        if p.startswith("/v/"):
            vid = p[3:].split("/", 1)[0]
            ok = auth.access(req).can_view(vid)
        elif p.startswith(("/media/", "/audio/", "/voices/", "/people/")):
            ok = auth.access(req).can_view("principal")
        elif p.startswith(("/thumb/", "/exports/", "/chan/")):
            ok = auth.access(req).any
        elif p.startswith(("/api/upload/", "/api/thumb/", "/api/capture/")):
            m = _UPLOAD.fullmatch(p)  # tal cual la usa la subida: ni una barra de más, que cambiaría de qué video se habla
            if not m:
                return 400, "id invalido"
            acc, v = auth.access(req), vaults.home(m[1], req.query.get("lib"))
            if v.library.twins([m[1]]):
                return 400, "id invalido"
            # reemplazar el archivo de un video que ya lo tiene es borrarlo: solo el dueño. Una grabación (capture) lo
            # revisa con su estado (vt/capture.py)
            what = {"upload": "media", "thumb": "thumb"}.get(p.split("/")[2])
            ok = acc.can_import(v.id) and (acc.owner or not what or not v.taken(m[1], what))
            req.vault, req.owner = v, acc.owner  # la subida escribe ahí: no vuelve a preguntar cuál es
        elif p.startswith("/api/"):
            ok = auth.access(req).owner
        else:
            return None  # la página (html, css, js) es pública: muestra el inicio de sesión si hace falta
        return None if ok else (403, "Sin acceso")

    return guard
