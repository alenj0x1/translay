"""HTTP API (JSON) to integrate the translator with other apps, sign-in and local network.

Authentication: Authorization: Bearer vt_…  (Settings → Access and API → Keys).
A key works for all libraries or for one; read or write.
From this same computer, without a key, the API answers as it would to the owner.

The routes are in ROUTES: `GET /api/v1`, web/api.html and the documentation table come from there.

Sign-in (the interface): POST /api/auth/login {password, vault?} · POST /api/auth/logout · GET /api/auth/me
"""

import asyncio
import json
import re
import socket
import time

from . import events, i18n, jsonio, langs, values
from .auth import is_local
from .exporter import KINDS, srt

# method, path and what it does; the description goes through the language catalog (vt/i18n.py)
ROUTES = [
    ("GET", "/api/v1", "This list"),
    ("GET", "/api/v1/events", "Webhook events"),
    ("GET", "/api/v1/libraries", "Libraries the key can see"),
    ("GET", "/api/v1/libraries/{lib}", "One library"),
    ("GET", "/api/v1/libraries/{lib}/videos", "Its videos. `?collection=`, `limit` and `offset`"),
    ("GET", "/api/v1/libraries/{lib}/collections", "Collections, playlists, channels and categories"),
    ("GET", "/api/v1/libraries/{lib}/search?q=", "Searches transcripts, translations and comments"),
    ("POST", "/api/v1/libraries/{lib}/import",
     "Adds YouTube videos and playlists or Dropbox videos. `{\"urls\": […], \"mode\": \"translate|download\", "
     "\"lang\": \"auto|en|pt|it|ja|ko|es\", \"task\": \"translate|transcribe\", \"priority\": false}`"),
    ("GET", "/api/v1/libraries/{lib}/glossary", "The glossary entries"),
    ("PUT", "/api/v1/libraries/{lib}/glossary", "Replaces the glossary. `{\"entries\": [{\"src\": \"…\", \"dst\": "
                                                "\"…\"}]}`"),
    ("GET", "/api/v1/videos/{id}", "Details (including language and mode), progress and state in the queue"),
    ("PATCH", "/api/v1/videos/{id}", "Renames it. `{\"title\": \"…\"}`"),
    ("DELETE", "/api/v1/videos/{id}", "Deletes the video with its files"),
    ("GET", "/api/v1/videos/{id}/transcript",
     "Sentences in their language (`text`) and translated (`translation`), with speaker and comments"),
    ("GET", "/api/v1/videos/{id}/screen-text",
     "Text written in the video, with its place in the frame, kind, translation and colors"),
    ("GET", "/api/v1/videos/{id}/context?position=",
     "The whole video in Markdown for an agent: details, summary, transcript, translation and on-screen text. "
     "`position` (seconds) says how far it was watched"),
    ("GET", "/api/v1/videos/{id}/subtitles?lang=",
     "SRT subtitles: the target language code for the translation, or `orig`"),
    ("GET", "/api/v1/videos/{id}/summary",
     "The summary (`overview`, `points`, `model`) and its state while it is being made"),
    ("POST", "/api/v1/videos/{id}/summary", "Requests it. `{\"force\": true}` makes it again"),
    ("GET", "/api/v1/queue?library=", "The queue"),
    ("POST", "/api/v1/queue", "Adds a video to the queue. `{\"video\": \"…\", \"priority\": false}`"),
    ("DELETE", "/api/v1/queue/{id}", "Removes it from the queue"),
    ("POST", "/api/v1/queue/pause",
     "Stops processing and downloads (write key for all libraries)"),
    ("POST", "/api/v1/queue/resume", "Resumes them"),
    ("POST", "/api/v1/exports",
     "Exports. `{\"videos\": […], \"kinds\": […], \"name\": \"…\", \"audio\": \"m4a|mp3|opus\", \"quality\": "
     "\"high|medium|low\", \"video\": \"original|480p|360p\", \"layout\": "
     "\"flat|channel|collection|playlist|folder\", \"folder\": \"…\"}`. The owner, from this computer, can leave it "
     "in a folder with `dest`"),
    ("GET", "/api/v1/exports/{id}", "State and, when finished, `url` to download"),
]
COOKIE = "vt_s"


def _library(info: dict, acc) -> dict:
    """A library: its owner also sees where it is and who gets in (`visibility`; `access` keeps the words from before)."""
    if not acc.owner:
        return {k: v for k, v in info.items() if k not in ("path", "access")}
    a = info["access"]
    return {**info, "visibility": a["mode"], "access": {**a, "mode": values.old(a["mode"]), "perm": values.old(a["perm"])}}


def _status(j: dict | None, old=values.old) -> dict | None:
    """The same job with its state in `status`; `state` keeps the word it had before 1.20 (vt/values.py)."""
    return j and {**j, "status": j.get("state"), "state": old(j.get("state"))}


class CollectorWS:
    """Fake WebSocket: the API reuses the session logic and collects its replies."""

    def __init__(self):
        self.msgs: list[dict] = []
        self.request = None

    async def send_json(self, obj):
        self.msgs.append(obj)

    def last(self, kind: str) -> dict | None:
        return next((m for m in reversed(self.msgs) if m.get("type") == kind), None)


class Admin:
    """Access, keys, webhooks and local network (what the owner manages in Settings)."""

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
        try:  # the one that goes out to the network (without sending anything)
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
        """Also listen on the local network (other computers and phones on the same network)."""
        for srv in self._lan:
            srv.close()
        self._lan = []
        if on and self.server:
            for ip in self.lan_ips():
                try:
                    self._lan.append(await self.server.listen(ip, self.port))
                except OSError as e:
                    print(f"[network] {ip}:{self.port}: {e}", flush=True)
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
        self._fails: dict[str, list[float]] = {}  # failed attempts per device (last 10 min)
        self._login_sem = asyncio.Semaphore(2)  # scrypt is heavy: at most two at once
        self.make_session = make_session  # (library, access) → Session with CollectorWS

    # ------------------------------------------------------------- interface session
    async def auth_route(self, req):
        sub = req.path[len("/api/auth/"):]
        if sub == "login" and req.method == "POST":
            body = req.json() or {}
            ip = req.peer or ""
            now = time.time()
            fails = self._fails[ip] = [t for t in self._fails.get(ip, []) if now - t < 600]
            if len(fails) >= 10:  # ten failures in ten minutes: that device waits
                return 429, {"error": i18n.t("too many attempts; wait a few minutes")}, {}
            await asyncio.sleep(0.4)  # slows down bursts of attempts
            async with self._login_sem:  # the hash runs apart: the server keeps responding
                vault = str(body.get("vault", "") or "")
                grant = await asyncio.get_running_loop().run_in_executor(
                    None, self.auth.verify, str(body.get("password", "")), vault)
            token = None if grant is False else self.auth.login("", vault, req.cookies.get(COOKIE, ""), grant)
            if not token:
                fails.append(now)
                return 401, {"error": i18n.t("wrong password")}, {}
            self._fails.pop(ip, None)
            return 200, {"ok": True}, {"Set-Cookie": f"{COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; "
                                                     f"Max-Age={30 * 86400}"}
        if sub == "logout" and req.method == "POST":
            self.auth.logout(req.cookies.get(COOKIE, ""))
            return 200, {"ok": True}, {"Set-Cookie": f"{COOKIE}=; Path=/; Max-Age=0"}
        if sub == "me":
            return 200, self.auth.access(req).public(), {}
        return 404, {"error": i18n.t("not found")}, {}

    # ------------------------------------------------------------------- API v1
    async def route(self, req):
        acc = self.auth.access(req)
        if not acc.any:
            return 401, {"error": i18n.t("a valid API key is missing (Authorization: Bearer vt_…)")}, {}
        parts = [p for p in req.path[len("/api/v1"):].split("/") if p]
        m = req.method
        try:
            return await self._dispatch(req, acc, parts, m)
        except PermissionError as e:
            return 403, {"error": str(e) or i18n.t("not allowed")}, {}
        except (KeyError, LookupError) as e:
            return 404, {"error": str(e).strip("'") or i18n.t("not found")}, {}
        except ValueError as e:
            return 400, {"error": str(e)}, {}

    def _vault(self, acc, lib: str, write: bool = False):
        v = self.vaults.get(lib)
        if v is None or not acc.can_view(lib):
            raise LookupError(i18n.t("library not found"))
        if write and not self._can_write(acc, lib):
            raise PermissionError(i18n.t("this key is read-only"))
        return v

    @staticmethod
    def _can_write(acc, lib) -> bool:
        return acc.owner or acc.perm(lib) == "write"

    def _video(self, acc, vid: str, write: bool = False):
        v = self.vaults.of(vid)
        if v is None or not acc.can_view(v.id):
            raise LookupError(i18n.t("video not found"))
        if write and not self._can_write(acc, v.id):
            raise PermissionError(i18n.t("this key is read-only"))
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
        out["queue"] = _status({k: j.get(k) for k in ("state", "prio", "error", "dl")}) if j else None
        return out

    async def _session(self, vault, acc):
        sess = self.make_session(vault, acc)
        sess.vault = vault
        return sess

    async def _dispatch(self, req, acc, p, m):
        if not p:
            routes = [{"method": m, "path": path, "description": i18n.t(what)} for m, path, what in ROUTES]
            return 200, {"version": 1, "routes": routes}, {}
        head = p[0]
        if head == "events":
            return 200, events.catalog(), {}
        # ------------------------------------------------------------ libraries
        if head == "libraries":
            if len(p) == 1:
                return 200, [_library(i, acc) for i in self.vaults.public() if acc.can_view(i["id"])], {}
            v = self._vault(acc, p[1])
            if len(p) == 2:
                return 200, _library(v.info(), acc), {}
            what = p[2]
            if what == "videos":
                data = v.library.public()
                coll = values.of(values.CATEGORIES, req.query.get("collection", "all"))
                c = next((x for x in data["collections"] if x["id"] == coll), None)
                if c is None:
                    raise LookupError(i18n.t("collection not found"))
                off, lim = int(req.query.get("offset", 0)), min(500, int(req.query.get("limit", 100)))
                ids = c["items"][off:off + lim]
                return 200, {"total": len(c["items"]), "offset": off,
                             "videos": [self._video_public(v, i) for i in ids if i in v.library.data["videos"]]}, {}
            if what == "collections":
                return 200, [{k: c.get(k) for k in ("id", "name", "url", "channel")}
                             | {"type": c.get("kind"), "kind": values.old(c.get("kind")), "count": len(c["items"])}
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
                    raise ValueError(i18n.t("the links are missing (urls)"))
                mode = values.of(values.IMPORT, str(body.get("mode", "")))
                if mode not in ("", "translate", "download"):
                    raise ValueError("mode: translate or download")
                lang = str(body.get("lang") or "auto")
                if lang != "auto" and not langs.is_source(lang):
                    raise ValueError("lang: auto or " + ", ".join(langs.SOURCES))
                task = str(body.get("task") or "")
                if task not in ("", "translate", "transcribe"):
                    raise ValueError("task: translate or transcribe")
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
            raise LookupError(i18n.t("not found"))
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
                    raise ValueError(i18n.t("the name is missing (title)"))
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
                        raise PermissionError(i18n.t("summarizing needs a write key"))
                    queued = sums is not None and sums.request(vid, bool((req.json() or {}).get("force")))
                    if not queued and not tr.data.get("summary"):
                        raise ValueError(i18n.t("this video has no transcript yet"))
                    return 202, {"id": vid, "state": _status(sums.state(vid)) if sums else None}, {}
                return 200, {"id": vid, **(tr.data.get("summary") or {}),
                             "state": _status(sums.state(vid)) if sums else None}, {}
            if p[2] == "screen-text":
                st = self.processor.screen.public(vid) if self.processor.screen else None
                if st is None:
                    raise LookupError(i18n.t("this video has no on-screen text yet"))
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
                    raise LookupError(i18n.t("this video is only transcribed: ask for lang=orig"))
                field = "translation" if lang == langs.target() and tr.lang != langs.target() else "text"
                return 200, srt(tr.segments, field), {
                    "Content-Type": "application/x-subrip; charset=utf-8"}
            raise LookupError(i18n.t("not found"))
        # ----------------------------------------------------------------- queue
        if head == "queue":
            if len(p) == 1 and m == "GET":
                lib = req.query.get("library")
                jobs = [_status(j) for j in self.processor.public()["jobs"] if acc.can_view(j.get("lib") or "principal")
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
                    raise PermissionError(i18n.t("pausing the queue needs a write key for all libraries"))
                self.processor.set_paused(p[1] == "pause")
                return 200, {"paused": p[1] == "pause"}, {}
            if len(p) == 2 and m == "DELETE":
                self._video(acc, p[1], write=True)
                self.processor.remove(p[1])
                return 200, {"removed": p[1]}, {}
        # -------------------------------------------------------------- export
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
                    raise PermissionError(i18n.t("only the owner, from this computer, can export to a folder on it"))
                job = self.exporter.add(vids, kinds, str(body.get("name", ""))[:120], str(body.get("audio") or "m4a"),
                                        str(body.get("layout") or "flat"), str(body.get("folder", ""))[:120],
                                        values.of(values.QUALITY, str(body.get("quality") or "high")), str(body.get("video") or "original"),
                                        str(body.get("dest") or ""))
                return 202, _status({"id": job["id"], "state": job["state"]}, values.old_export), {}
            if len(p) == 2 and m == "GET":
                j = next((x for x in self.exporter.public()["jobs"] if x["id"] == p[1]), None)
                if j is not None and not acc.owner:  # only exports of videos that can be seen
                    vs = [self.vaults.of(v) for v in j.get("videos") or []]
                    if not vs or not all(v is not None and acc.can_view(v.id) for v in vs):
                        j = None
                if j is None:
                    raise LookupError(i18n.t("export not found"))
                return 200, _status(j, values.old_export), {}
        raise LookupError(i18n.t("not found"))


_UPLOAD = re.compile(r"/api/(?:upload|thumb|capture)/([A-Za-z0-9_-]{8,128})(?:/(?:end|[0-9]{1,9}))?")


def make_guard(auth, vaults):
    """Who can request each file: the ones of a library, whoever can see it."""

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
            m = _UPLOAD.fullmatch(p)  # exactly as the upload uses it: one extra slash would mean another video
            if not m:
                return 400, "invalid id"
            acc, v = auth.access(req), vaults.home(m[1], req.query.get("lib"))
            if v.library.twins([m[1]]):
                return 400, "invalid id"
            # replacing the file of a video that already has one is deleting it: owner only. A recording (capture)
            # checks it with its status (vt/capture.py)
            what = {"upload": "media", "thumb": "thumb"}.get(p.split("/")[2])
            ok = acc.can_import(v.id) and (acc.owner or not what or not v.taken(m[1], what))
            req.vault, req.owner = v, acc.owner  # the upload writes there: it doesn't ask again which one it is
        elif p.startswith("/api/"):
            ok = auth.access(req).owner
        else:
            return None  # the page (html, css, js) is public: it shows the sign-in if needed
        return None if ok else (403, i18n.t("No access"))

    return guard
