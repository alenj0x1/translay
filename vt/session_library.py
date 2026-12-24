"""The library from the tab: list and cover, search, glossary, people and voices,
comments, delete and export.

Part of Session (vt/session.py): its methods use the session's state (self)."""

import asyncio
from functools import partial
from pathlib import Path
from . import clean, diag, events, i18n, jsonio
from .store import _SAFE_ID as _SAFE_VID
from .dialogs import _dialog_available, pick_folder, pick_save, reveal


class LibraryMixin:
    # ------------------------------------------------------------ search
    async def _search(self, q: str):
        """Searches all transcripts (English, Spanish and comments), ignoring accents and case."""
        import unicodedata

        def norm(t: str) -> str:
            return "".join(c for c in unicodedata.normalize("NFD", (t or "").lower()) if unicodedata.category(c) != "Mn")

        needle = norm(q.strip())
        if len(needle) < 2:
            return await self.ws.send_json({"type": "search_results", "q": q, "results": [], "total": 0})

        def run():
            results, total = [], 0
            for f in sorted(self.store.root.glob("*.json")):
                vid = f.stem
                if vid not in self.library.data["videos"]:
                    continue
                tr = self.store._cache.get(vid)
                try:
                    data = tr.data if tr else clean.transcript(jsonio.parse(f.read_text(encoding="utf-8")), vid)
                except (OSError, ValueError):  # damaged: set aside when opening the video (vt/store.py)
                    continue
                comments = data.get("comments") or {}
                hits = []
                for s in data.get("segments", []):
                    notes = " ".join(c["text"] for c in comments.get(str(s["id"]), []))
                    field = ("en" if needle in norm(s.get("text")) else "es" if needle in norm(s.get("translation"))
                             else "note" if notes and needle in norm(notes) else None)
                    if field:
                        total += 1
                        if len(hits) < 20:
                            hits.append({"seg": s["id"], "t": s["start"], "field": field, "text": s.get("text", ""),
                                         "translation": s.get("translation") or "", "note": notes if field == "note" else ""})
                if hits:
                    results.append({"video": vid, "hits": hits})
            results.sort(key=lambda r: -len(r["hits"]))
            return results[:100], total

        results, total = await asyncio.get_running_loop().run_in_executor(None, run)
        await self.ws.send_json({"type": "search_results", "q": q, "results": results, "total": total})

    # ------------------------------------------------------------- glossary
    async def _glossary(self, m: dict):
        gl = getattr(self, "glossary", None)
        if gl is None:
            return
        if m["type"] == "glossary_set":
            old, new = gl.set(m.get("entries") or [])
            self.notify({"type": "glossary", "entries": gl.entries, "vault": self.vault.id})
            events.emit("glossary.changed", self.vault.id, entries=gl.entries)
            # sentences affected by what changed: they are translated again (and their voice redone in the queue)
            changed = [e for e in new if e not in old] + [e for e in old if e not in new]
            if changed:
                asyncio.create_task(self._retranslate(changed))
        else:
            await self.ws.send_json({"type": "glossary", "entries": gl.entries, "vault": self.vault.id})

    async def _retranslate(self, changed: list[dict]):
        loop = asyncio.get_running_loop()
        vault = self.vault
        gl = vault.glossary
        n_segs = n_vids = 0
        for f in sorted(vault.store.root.glob("*.json")):
            vid = f.stem
            if vid not in vault.library.data["videos"]:
                continue
            tr = vault.store.open(vid)
            if tr.transcribe_only:  # doesn't go through the translator
                continue
            await loop.run_in_executor(None, self.translator.prepare, tr.lang)  # off the GPU thread
            # what was corrected by hand in the sentence editor isn't overwritten
            todo = [s for s in tr.segments if gl.matches(s.get("text", ""), changed) and not s.get("manual")]
            if not todo:
                continue
            tx = partial(self.translator.translate_many, glossary=gl, src=tr.lang)
            target = tr.target
            outs = await loop.run_in_executor(self.gpu, self.res.run, ("mt",), tx, [s["text"] for s in todo])
            for s, es in zip(todo, outs):
                tr.set_translation(s["id"], es, self.translator.name_for(tr.lang), target)
            await asyncio.to_thread(tr.save)  # the fsync, off the loop (vt/jsonio.py)
            n_segs += len(todo)
            n_vids += 1
            if self.dubber and self.tr is tr:
                # the video open in this tab: its new voice right away, as in the editor (the queue, if it is processing
                # it further ahead, only goes back to those sentences when it finishes it)
                self._queue_stale_dubs(tr)
            elif self.processor and any(s.get("dub") for s in tr.segments):
                self.processor.add(vid)  # the voice of those sentences is redone
            self.notify({"type": "bg", "video": vid, "msg": {"type": "translations",
                         "items": [{"id": s["id"], "translation": s.get("translation")} for s in todo]}})
        self.notify({"type": "glossary_applied", "segments": n_segs, "videos": n_vids})

    # ------------------------------------------------------------- people
    async def _people(self, m: dict):
        """Name of a person in the video and the voice they use (their own or another person's)."""
        vid, spk = str(m.get("video", "")), str(m.get("spk", ""))
        tr = self.store.open(vid)
        names = tr.data.setdefault("speaker_names", {})
        vmap = tr.data.setdefault("voice_map", {})
        if "name" in m:
            name = str(m["name"]).strip()[:60]
            if name:
                names[spk] = name
            else:
                names.pop(spk, None)
        redub = 0
        if "voice" in m:
            voice = str(m["voice"] or "")
            if voice in ("", spk):
                changed = vmap.pop(spk, None) is not None
            else:
                changed = vmap.get(spk) != voice
                vmap[spk] = voice
            if changed:  # their voice is redone in the queue
                for s in tr.segments:
                    if str(s.get("speaker")) == spk and s.pop("dub", None) is not None:
                        redub += 1
                if redub and self.processor:
                    self.processor.add(vid)
        await asyncio.to_thread(tr.save)  # the fsync, off the loop (vt/jsonio.py)
        self.notify({"type": "bg", "video": vid, "msg": {"type": "people", "speaker_names": names,
                                                           "voice_map": vmap, "redub": redub}})

    def _voice_meta(self, vid: str) -> dict:
        meta = self._vault_of(vid).root / "voices" / vid / "voices.json"
        try:
            return jsonio.parse(meta.read_text(encoding="utf-8")) if meta.exists() else {}
        except ValueError:
            return {}

    def _voice_refs(self, vid: str) -> dict:
        vault = self._vault_of(vid)
        return {spk: vault.url(f"/voices/{vid}/{m['file']}") for spk, m in self._voice_meta(vid).items() if m.get("file")}

    def _people_saved(self, vault=None) -> list[dict]:
        vault = vault or self.vault
        return [{**p, "url": vault.url(f"/people/{p['file']}")} for p in vault.people()]

    async def _people_saved_op(self, m: dict):
        """Save a person from a video (name and voice) to their library, or forget them."""
        if m["type"] == "people_save":
            vid, spk = str(m.get("video", "")), str(m.get("spk", ""))
            vault = self._vault_of(vid)
            ref = self._voice_meta(vid).get(spk)
            wav = jsonio.inside(vault.root / "voices" / vid, ref.get("file")) if ref else None
            if not wav:
                return await self.ws.send_json({"type": "yt_error", "error": i18n.t("This person doesn’t have a reference "
                                                                                    "voice yet")})
            vault.save_person(str(m.get("name", "")), wav, ref.get("text", ""),
                              str(m.get("id") or "") or None)
        else:
            vault = self.vaults.get(str(m.get("vault", ""))) or self.vault
            vault.forget_person(str(m.get("id", "")))
        self.notify({"type": "people_saved", "vault": vault.id, "items": self._people_saved(vault)})

    # ------------------------------------------------------------ comments
    def _comment(self, m: dict):
        vid, seg, text = str(m.get("video", "")), int(m.get("seg", -1)), str(m.get("text", ""))
        if not self.vaults.of(vid):  # of a video that exists: opening another id would create its file
            return
        tr = self.store.open(vid)
        if tr.deleted:
            asyncio.ensure_future(self.ws.send_json({"type": "edit_lost", "error": i18n.t(
                "It wasn’t saved: that video is being moved or deleted. Try again in a moment.")}))
            return
        if m["type"] == "comment_add" and text.strip():
            tr.add_comment(seg, text)
        elif m["type"] == "comment_edit" and text.strip():
            tr.edit_comment(seg, str(m.get("id")), text)
        elif m["type"] == "comment_delete":
            tr.delete_comment(seg, str(m.get("id")))
        asyncio.get_running_loop().run_in_executor(None, tr.save)  # the fsync, off the loop
        self.notify({"type": "comments", "video": vid, "comments": tr.comments})  # all tabs
        events.emit("comment.changed", self._vault_of(vid).id, video=vid, segment=seg, action=m["type"][8:])

    # ------------------------------------------------------- delete videos
    async def _delete(self, m: dict):
        """Delete videos or empty the library: they go to the trash (30 days, they can be restored)."""
        from .trash import Trash

        vault = self.vaults.get(str(m.get("vault", ""))) or self.vault  # empty another library (from its card)
        cleared = m["type"] == "lib_clear"
        vids = (list(vault.library.data["videos"]) if cleared else
                [str(v) for v in m.get("videos", []) if str(v) in vault.library.data["videos"]])
        free = [v for v in vids if not vault.store.away(v) and not self.vaults.in_use(v)]
        queued = [v for v in free if self.processor and self.processor.pending(v)]
        if self.processor:
            self.processor.remove_many(free)
        try:
            entry = await asyncio.get_running_loop().run_in_executor(None, lambda: Trash(vault.root).videos(
                vault, vids, cleared, busy=self.vaults.in_use))
        except (ValueError, OSError) as e:  # it is moving, or the disk doesn't allow it: nothing was deleted
            if queued:
                self.processor.add_many(queued)
            return await self.ws.send_json({"type": "vault_error", "error": str(e) or i18n.t("it couldn’t be done")})
        vids = list(entry["videos"]) if entry else []  # only what went to the trash
        if cleared and entry:
            gone = {c["id"] for c in entry.get("collections", [])}
            vault.library.data["collections"] = [c for c in vault.library.data["collections"] if c["id"] not in gone]
            vault.library.save()
        self.notify({"type": "deleted", "videos": vids, "vault": vault.id})
        self.notify({"type": "library_changed"})
        if entry:
            await self.ws.send_json({"type": "trashed", "id": entry["id"], "vault": vault.id, "title": entry["title"],
                                     "count": entry["count"], "kind": entry["kind"]})
        if vids:
            events.emit("video.deleted", vault.id, videos=vids, count=len(vids))

    # ------------------------------------------------------------- library
    async def _library(self, m: dict):
        lib, kind = self.library, m.get("type")
        vid = str(m.get("video", ""))
        if kind == "lib_meta":  # title and thumbnail of videos from other libraries (for the queue)
            out = {}
            for i in [str(x) for x in m.get("ids", [])][:300]:
                v = self.vaults.of(i)
                e = v.library.data["videos"].get(i) if v and self.access.can_view(v.id) else None
                if e:
                    out[i] = {"id": i, "lib": v.id, "title": e.get("title", i), "source": e.get("source"),
                              **{f: v.url(e[f]) for f in ("thumb", "media") if e.get(f)}}
            return await self.ws.send_json({"type": "lib_meta", "videos": out})
        if kind == "lib_register":  # in its library (a file already imported in another one stays there)
            rid = str(m.get("id", ""))
            target = self._vault_of(rid)
            if not _SAFE_VID.fullmatch(rid) or target.library.twins([rid]):
                return
            if rid not in target.library.data["videos"]:
                events.emit("video.added", target.id, videos=[rid], count=1)
            # only descriptive data: the file paths (media, audio, thumbnail) are set by the server
            dur = m.get("duration")
            entry = target.library.data["videos"].get(rid)
            known = (entry or {}).get("source")  # the source doesn't change on opening
            target.library.register(  # nor the name, if a guest opens it (changing it is the owner's)
                rid, title=(str(m.get("title") or "")[:300] or None) if self.access.owner or not entry else None,
                duration=float(dur) if isinstance(dur, (int, float)) and 0 < dur < 1e6 else None,
                source=None if known else m.get("source") if m.get("source") in ("file", "youtube") else None)
        elif kind == "lib_remove":
            self._vault_of(vid).library.remove(vid)
        elif kind == "lib_rename":
            if not self._vault_of(vid).library.rename_video(vid, str(m.get("title") or "")):
                return
            self.notify({"type": "library_changed"})  # the other tabs
        elif kind == "coll_create":
            c = lib.create(m.get("name", ""))
            if vid:
                lib.toggle(c["id"], vid, True)
            events.emit("collection.created", self.vault.id, collection=c["id"], name=c["name"], kind="own")
        elif kind == "coll_toggle":
            lib.toggle(m["coll"], vid, bool(m.get("on")))
            events.emit("collection.changed", self.vault.id, collection=m["coll"], video=vid, added=bool(m.get("on")))
        elif kind == "coll_rename":
            lib.rename(m["coll"], m.get("name", ""))
            events.emit("collection.changed", self.vault.id, collection=m["coll"], name=m.get("name", ""))
        elif kind == "coll_delete":
            events.emit("collection.deleted", self.vault.id, collection=m["coll"])
            orphans = lib.delete(m["coll"])  # what is pending from a deleted playlist leaves the queue
            if orphans and self.processor:
                self.processor.remove_many(orphans)
        data = self.vault.public_library()
        data["vault"] = self.vault.id
        data["hero"] = self._hero(data["videos"])
        if self.processor:  # progress of each video (for «Process» and the bars)
            for vid, v in data["videos"].items():
                try:
                    v["progress"] = self.processor.progress(vid)
                except Exception:
                    v["progress"] = {"asr": 0, "dub": 0}
        fit = getattr(self.processor, "fitter", None) if self.access.owner else None
        if fit:  # «Improve dubbing»: those that need the final pass or are waiting for it (only the owner requests it)
            busy = fit.queue_ids()  # once per message: O(videos + queue), not the queue for each video
            for vid, v in data["videos"].items():
                try:
                    dub = (v.get("progress") or {}).get("dub")  # already computed above: not computed twice
                    if st := fit.state(vid, busy, dub):
                        v["final"] = st
                except Exception:  # noqa: BLE001
                    pass
        await self.ws.send_json({"type": "library", **data})

    async def _final_pass(self, m: dict):
        """«Improve dubbing»: the final pass (vt/fit.py) of the chosen videos that need it; the rest are skipped.
        Only ids from the open library, without repeats and up to MAX_OFFER (the owner: OWNER_ONLY in vt/session.py)."""
        from .fit import MAX_OFFER

        fit = getattr(self.processor, "fitter", None)
        raw = m.get("videos")
        if not isinstance(raw, list):
            return
        lib = self.vault.library.data["videos"]
        vids = list(dict.fromkeys(v for v in raw[:MAX_OFFER] if isinstance(v, str) and v in lib))
        if not fit or not fit.enabled():
            # off: without a voice engine there is nothing to dub again with; otherwise, «Timed dubbing» is off
            off = "voice" if not fit or fit.dubber is None else "pref"
            await self.ws.send_json({"type": "final_queued", "count": 0, "skipped": len(vids), "off": off})
            return
        def offer_all():
            busy = fit.queue_ids()  # once per request, not for each video
            queued, why = [], {}
            for vid in vids:
                try:
                    if fit.offer(vid, busy=busy):
                        queued.append(vid)
                        continue
                    r = fit.reason(vid, busy)
                except Exception:  # noqa: BLE001 — a locked file doesn't stop the others; it stays in app.log
                    diag.exception("fit.request")
                    r = "error"
                why[r] = why.get(r, 0) + 1
            return queued, why

        queued, why = await asyncio.get_running_loop().run_in_executor(None, offer_all)
        if queued:
            self.notify({"type": "final_state", "videos": {v: "queued" for v in queued}})
        # why: why each one was skipped (done · waiting · queue · unfinished · error), so the notice can say it
        await self.ws.send_json({"type": "final_queued", "count": len(queued), "skipped": len(vids) - len(queued),
                                 "why": why})

    def _hero(self, videos: dict) -> dict | None:
        """Cover: the last video being watched and the sentence (English and Spanish) where it stopped."""
        best = None
        for vid, v in videos.items():
            pos, dur = v.get("position") or 0, v.get("duration") or 0
            if v.get("media") and pos > 5 and dur and pos < dur - 10 and (best is None or (v.get("opened") or 0) > best[0]):
                best = ((v.get("opened") or 0), vid, pos)
        if best is None:  # nothing started: the last one opened or added (with its summary, if it has one)
            ready = [(v.get("opened") or v.get("added") or 0, vid) for vid, v in videos.items() if v.get("media")]
            if not ready:
                return None
            best = (0, max(ready)[1], 0)
        _, vid, pos = best
        try:
            tr = self.vault.store.open(vid)
        except (ValueError, OSError):
            return {"video": vid}
        seg = next((s for s in reversed(tr.segments) if s["start"] <= pos + 0.5 and s.get("translation")), None) if pos else None
        out = {"video": vid, "en": seg.get("text", "") if seg else "", "es": seg.get("translation", "") if seg else ""}
        # the part of the summary that helps to resume (home on a large screen): key ideas and the first chapters
        s = tr.data.get("summary") or {}
        if s.get("version") == 2:
            out["ideas"] = [x for x in s.get("takeaways") or []][:3]
            out["chapters"] = [{"t": c["t"], "title": c["title"]} for c in (s.get("chapters") or [])[:4] if c.get("title")]
        elif s.get("points"):
            out["ideas"] = [p["text"] for p in s["points"][:3]]
        return out

    async def _export(self, m: dict):
        if m["type"] == "export_remove":
            if self.access.owner or str(m.get("job", "")) in self._my_exports:
                self.exporter.remove(str(m.get("job", "")))
            return
        if m["type"] == "export_pick_folder":  # the native Windows dialog, on this computer
            if not self.access.local:
                return
            # the fixed folder from Settings › Export (from there or the export dialog)
            p = self.prefs.values
            path = await asyncio.get_running_loop().run_in_executor(
                None, pick_folder, i18n.t("Where to save the export"), p.get("export_dir") or p.get("export_last_dir") or "")
            if path:
                self.prefs.set("export_dir", str(Path(path)))
                self.prefs.set("export_ask", "folder")
                self.notify({"type": "prefs"})
            return await self.ws.send_json({"type": "export_folder", "path": path})
        if m["type"] == "export_reveal":  # the exported file, selected in Explorer
            if not self.access.local:
                return
            j = next((j for j in self.exporter.jobs if j["id"] == str(m.get("job", "")) and j.get("path")), None)
            if j and Path(j["path"]).exists():
                reveal(Path(j["path"]))
            return
        if m["type"] != "export":
            return
        try:
            vids = [str(v) for v in m.get("videos", [])
                    if (o := self.vaults.of(str(v))) is not None and self.access.can_view(o.id)]
            # from this same computer (the owner) it is saved to a folder: the one chosen in «Save as»
            # (starts at the last one used) or the fixed one from Settings › Export; from another computer, the
            # result is downloaded with the browser
            loop = asyncio.get_running_loop()
            kinds, name, audio = list(m.get("kinds", [])), str(m.get("name", ""))[:120], str(m.get("audio") or "m4a")
            dest, filename = "", ""
            if self.access.owner and self.access.local and self.prefs:
                p = self.prefs.values
                if p.get("export_ask") == "folder" and p.get("export_dir"):
                    dest = p["export_dir"]
                else:
                    single, planned = await loop.run_in_executor(None, self.exporter.plan, vids, kinds, name, audio)
                    last = p.get("export_last_dir") or ""
                    if single:
                        chosen = await loop.run_in_executor(None, pick_save, planned, last)
                        dest, filename = (str(Path(chosen).parent), Path(chosen).name) if chosen else ("", "")
                    else:
                        dest = await loop.run_in_executor(None, pick_folder, i18n.t("Where to save “{name}”", name=planned), last)
                    if not dest:
                        if _dialog_available():  # they canceled it; without a display (Docker), it is downloaded
                            return await self.ws.send_json({"type": "export_cancelled"})
                    else:
                        self.prefs.set("export_last_dir", str(Path(dest)))
            job = await loop.run_in_executor(None, lambda: self.exporter.add(
                vids, kinds, name, audio,
                str(m.get("layout") or "flat"), str(m.get("folder", ""))[:120], str(m.get("quality") or "high"),
                str(m.get("video") or "original"), dest, filename))
            self._my_exports.add(job["id"])
            await self.ws.send_json({"type": "export_started", "job": job["id"]})
        except ValueError as e:
            await self.ws.send_json({"type": "yt_error", "error": str(e)})
