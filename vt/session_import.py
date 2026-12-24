"""Adding videos: a YouTube link, a list of links, a playlist, and the language and
mode (translate or only transcribe) of each.

Part of Session (vt/session.py): its methods use the session's state (self)."""

import asyncio
from . import events, i18n, langs
from .store import _SAFE_ID as _SAFE_VID


class ImportMixin:
    # ---------------------------------------------------------------- YouTube
    async def _youtube(self, url: str, queue: bool = False, vault=None):
        """vault: the library it is added to (the one open when asked: here we wait for YouTube and it may change)."""
        vault = vault or self.vault
        loop = asyncio.get_running_loop()
        if not self.youtube:
            await self.ws.send_json({"type": "yt_error", "error": i18n.t("YouTube is not enabled")})
            return
        from .youtube import video_id

        vid = video_id(url) or ""
        last = {"stage": None, "frac": 0.0, "title": ""}

        def progress(stage, frac, title=None, stats=None):
            last["title"] = title or last["title"]
            # without flooding the WebSocket: each stage change and every 2 %
            if stage == last["stage"] and frac - last["frac"] < 0.02 and frac < 1.0:
                return
            last.update(stage=stage, frac=frac)
            loop.call_soon_threadsafe(asyncio.ensure_future, self.ws.send_json(
                {"type": "yt_progress", "id": vid, "title": last["title"], "stage": stage,
                 "pct": round(frac * 100)}))

        try:
            session = self.prefs.values.get("yt_session", "none") if self.prefs else "none"
            vault = self.vaults.of("yt_" + vid) or vault  # if it is already in another library, it stays in that one
            if not self.access.can_import(vault.id):  # and the same permission is needed there
                return await self.ws.send_json({"type": "yt_error", "id": vid, "error": i18n.t(
                    "This video is already in another library, where you can’t add videos")})
            if vault.library.twins(["yt_" + vid]):  # only the case differs: its files would be the other one's
                raise ValueError("invalid video id")
            info = await loop.run_in_executor(None, vault.youtube.fetch, url, progress, session)
            vault.library.register("yt_" + info["id"], source="youtube", media=info["video"],
                                   **{k: info.get(k) for k in ("title", "duration", "audio", "thumb",
                                                                 "channel", "categories")})
            info = {**info, **{k: vault.url(info[k]) for k in ("video", "audio", "thumb") if info.get(k)}}
            if queue and self.processor:  # only to the queue: it is not opened for viewing
                self.processor.add("yt_" + info["id"])
                await self.ws.send_json({"type": "yt_queued", **info})
                await self._library({"type": "library"})
                return
            await self.ws.send_json({"type": "yt_ready", **info})
        except Exception as e:
            from .youtube import friendly_error

            print(f"[youtube] {e}", flush=True)
            sess = self.prefs.values.get("yt_session", "none") if self.prefs else "none"
            await self.ws.send_json({"type": "yt_error", "id": vid, "error": friendly_error(e, sess)})

    def _audio_only(self, vault) -> bool:
        return bool(self.prefs) and self._pref("download_what", vault) == "audio"

    def _download_only(self, vault) -> bool:
        return bool(self.prefs) and self._pref("import_mode", vault) == "download"

    async def _batch(self, urls: list[str], coll: str, quiet: bool = False, front: bool = False, mode: str = "",
                     lang: str = "auto", tmode: str = "", vault=None):
        """Several links at once: the videos go into the queue without downloading (they are downloaded in
        order) and each playlist is imported as a collection. lang: the language spoken in them
        ("auto": detected); tmode: "translate", "transcribe" or "" (depending on the language)."""
        from . import links
        from .youtube import playlist_id, video_id

        vids, lists, shared, errors = [], [], {}, []
        for u in urls:
            u = str(u)
            try:
                lk = links.parse(u)
            except ValueError as e:
                errors.append(str(e))
                continue
            v = video_id(u) if not lk else None
            if lk:
                shared[lk["id"]] = lk
            elif v:
                vids.append(v)
            elif playlist_id(u):
                lists.append(u)
        vids = list(dict.fromkeys(vids))
        vault = vault or self.vault  # the library open when importing (even if it is changed afterwards)
        lib = vault.library
        # a video lives in a single library: the ones already in another stay there
        elsewhere: dict[str, int] = {}

        def away(o):  # a guest does not learn the name of a library they cannot see
            name = o.name if self.access.can_view(o.id) else i18n.t("another library")
            elsewhere[name] = elsewhere.get(name, 0) + 1
        for v in list(vids):
            o = self.vaults.of("yt_" + v)
            if o is not None and o is not vault:
                away(o)
                vids.remove(v)
        for v in list(shared):
            o = self.vaults.of(v)
            if o is not None and o is not vault:
                away(o)
                shared.pop(v)
        # they appear instantly; titles arrive gradually (thousands of requests together
        # are exactly the burst that YouTube flags)
        known = set(lib.data["videos"])
        ids = lib.add_pending([{"id": v} for v in vids])
        for vid, lk in shared.items():  # Dropbox: the title comes from the file name
            if vid not in known:
                lib.register(vid, source="link", url=lk["url"], title=lk["name"])
            ids.append(vid)
        self._import_lang(ids, known, lang, tmode)
        if self.processor:  # titles are filled in gradually (Processor._titles_loop)
            self.processor.kick_titles()
        if coll and self.access.owner:  # collections are built by the owner
            for vid in ids:
                lib.toggle(coll, vid, True)
        if self.processor and ids:
            # "open it": downloaded first; "Download only" (Settings): without translating
            dl_only = (mode == "download") if mode else self._download_only(vault)  # mode: from the API
            self.processor.add_many(ids, front=front, download_only=dl_only and not front,
                                    audio_only=self._audio_only(vault))
        if ids:
            events.emit("video.added", vault.id, videos=ids, count=len(ids))
        await self.ws.send_json({"type": "batch_added", "videos": len(ids), "playlists": len(lists), "ids": ids,
                                 "quiet": bool(quiet), "elsewhere": elsewhere, "errors": errors})
        self.notify({"type": "library_changed"})
        for u in lists:
            await self._playlist(u, lang, tmode, vault)

    def _import_lang(self, ids: list[str], known: set, lang: str, tmode: str = ""):
        """Language and mode chosen when importing: for what is new; what was already there keeps what
        was changed by hand, unless a specific language or mode is requested."""
        if not tmode and self.prefs and not self.prefs.translating:
            tmode = "transcribe"  # only transcribe (Settings › Usage): new ones don't start translating on return
        for vid in ids:
            if vid not in known or langs.is_source(lang) or tmode:
                self._set_lang(vid, lang, tmode)

    def _set_lang(self, vid: str, lang: str, mode: str = "") -> bool:
        """Language and mode of the video, in its transcript (processing uses it) and in the
        library. lang "auto" or empty: detected, if not yet known. True if it changed."""
        from .store import MODES

        if not _SAFE_VID.fullmatch(vid) or (lang not in ("auto", "") and not langs.is_source(lang)):
            return False
        vault = self._vault_of(vid)
        tr = vault.store.open(vid)
        had = bool(tr.covered)
        lang_changed = langs.is_source(lang) and tr.set_lang(lang)
        if mode not in MODES and lang_changed and lang == self._own_lang() and "mode" not in tr.data:
            mode = "transcribe"  # in your own language: only transcribed
        mode_changed = tr.set_mode(mode)
        if lang_changed or mode_changed:
            tr.save()
        if vid in vault.library.data["videos"]:
            vault.library.set_field(vid, lang=tr.lang, mode=tr.mode)
        if (lang_changed or mode_changed) and had and self.processor:
            self.processor.add(vid)  # what was recognized in another language is redone; another mode completes it
        return lang_changed or mode_changed

    async def _video_lang(self, vid: str, lang: str, mode: str = ""):
        if not self._set_lang(vid, lang, mode):
            return
        self._reload(vid)

    async def _retranscribe(self, vid: str):
        """"Transcribe again" on an already processed video (e.g. with a version that lost punctuation). First we check
        that its audio is still on the computer: without it, what was done would be lost with no way to redo it."""
        vault = self.vaults.of(vid) if _SAFE_VID.fullmatch(vid) else None
        if not vault or vid not in vault.library.data["videos"]:
            return
        tr = vault.store.open(vid)
        if not tr.covered:
            return
        try:
            there = self.processor._media(vid).exists()
        except FileNotFoundError:
            there = False
        if not there:
            await self.ws.send_json({"type": "retranscribing", "video": vid, "ok": False})
            return
        fit = getattr(self.processor, "fitter", None)
        if fit:
            fit.drop(vid)
        tr.restart()
        await asyncio.to_thread(tr.save)  # the fsync, outside the loop (vt/jsonio.py)
        self.processor.add(vid)
        self._reload(vid)
        await self.ws.send_json({"type": "retranscribing", "video": vid, "ok": True})

    def _reload(self, vid: str):
        """What was recognized changed all at once (another language, transcribe again): every tab that has it open
        reloads its transcript, and this one drops what it was processing live."""
        vault = self._vault_of(vid)
        tr = vault.store.open(vid)
        if self.tr is not None and self.tr.data["id"] == vid:  # this tab was processing it live
            self.q.put_nowait(("seek", {}))
            self.st.language = tr.lang
            if tr.translates:  # it switched to translating: what is already recognized gets translated
                if self._backfill:
                    self._backfill.cancel()
                self._backfill = asyncio.create_task(self._translate_stale(tr))
        self.notify({"type": "bg", "video": vid, "msg": {"type": "transcript", **tr.public(),
                                                         "voice_refs": self._voice_refs(vid),
                                                         "prefix": vault.prefix, "vault": vault.id}})
        self.notify({"type": "library_changed"})

    async def _playlist(self, url: str, lang: str = "auto", tmode: str = "", vault=None):
        vault = vault or self.vault  # before waiting for YouTube: meanwhile the tab may open another
        loop = asyncio.get_running_loop()
        sess = self.prefs.values.get("yt_session", "none") if self.prefs else "none"
        try:
            info = await loop.run_in_executor(None, vault.youtube.playlist, url, sess)
        except Exception as e:
            from .youtube import friendly_error

            print(f"[playlist] {e}", flush=True)
            await self.ws.send_json({"type": "yt_error", "error": friendly_error(e, sess)})
            return
        lib = vault.library
        other = {"yt_" + e["id"] for e in info["entries"]
                 if (o := self.vaults.of("yt_" + e["id"])) is not None and o is not vault}
        known = set(lib.data["videos"])
        c = lib.import_playlist(info, exclude=other)  # the ones already in another library stay there
        self._import_lang([i for i in c["items"] if i in lib.data["videos"]], known, lang, tmode)
        if self.processor:  # in order: the queue downloads and processes one after another
            self.processor.add_many([i for i in c["items"] if i in lib.data["videos"]],
                                    download_only=self._download_only(vault), audio_only=self._audio_only(vault))
        events.emit("collection.created", vault.id, collection=c["id"], name=c["name"], kind="playlist",
                    count=len(c["items"]))
        await self.ws.send_json({"type": "playlist_added", "coll": c["id"], "name": c["name"],
                                 "count": len(c["items"])})
        self.notify({"type": "library_changed"})
