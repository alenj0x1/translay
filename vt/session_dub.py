"""What's said live, its translation and the tab's voice queue: the detected language,
live translation, redoing what was translated with another glossary and dubbing first what will be heard.

Part of Session (vt/session.py): its methods use the session's state (self)."""

import asyncio
from functools import partial
from . import i18n, langs
from .store import Transcript
from .streaming import Detected
from . import diag


class DubMixin:
    async def _detected(self, tr: Transcript, ev: Detected):
        """Language detected while recognizing live: it's saved, decides the mode and notifies."""
        print(f"[live] {tr.data['id']}: detected language {ev.lang} ({ev.prob:.2f})", flush=True)
        tr.set_detected(ev.lang, self._own_lang(), live=True, prob=ev.prob)  # if the queue detected it first, keep that
        if self.tr is tr:
            self.st.language = tr.lang
        if self.processor and not tr.ephemeral:  # live subtitles aren't in the library
            self.processor.lang_changed(tr.data["id"], tr)
        if tr.translates:  # prepares that language's translator and translates whatever is left pending
            if self._backfill:
                self._backfill.cancel()
            self._backfill = asyncio.create_task(self._translate_stale(tr))

    def _own_lang(self) -> str | None:
        """Own language (Settings): what's spoken in it is only transcribed."""
        return self.prefs.own_lang if self.prefs else None

    async def _live_translation(self, src: str) -> str:
        """Translates the open sentence for the live subtitle (only if it changed)."""
        if not src:
            self._live_src = self._live_es = ""
        elif self.tr is not None and self.tr.transcribe_only:
            self._live_src = self._live_es = src
        elif self.tr is not None and not self.translator.ready(self.tr.lang):
            self._live_src = self._live_es = ""  # translator downloading: never on the GPU thread
        elif src != self._live_src:
            loop = asyncio.get_running_loop()
            self._live_es = await loop.run_in_executor(
                self.gpu, self.res.run, ("mt",), partial(self.translator.translate, glossary=self._gl(self.tr),
                                                         src=self.tr.lang), src) or ""
            self._live_src = src
        return self._live_es

    async def _translate_stale(self, tr: Transcript):
        """Translates saved sentences without a translation (or with another model), in batches."""
        name = self.translator.name_for(tr.lang)
        if name == "none" or tr.transcribe_only:
            return
        loop = asyncio.get_running_loop()
        try:
            await loop.run_in_executor(None, self.translator.prepare, tr.lang)  # off the GPU thread
        except Exception as e:  # no connection, for example: it's reported (the queue retries when processing)
            print(f"[translator] {tr.lang}: {e}", flush=True)
            await self.ws.send_json({"type": "yt_error", "error": i18n.t(
                "Couldn’t set up the {language} translator. Check your connection. It will retry when the video is "
                "processed.",
                language=langs.name(tr.lang, langs.ui()))})
            return
        tx = partial(self.translator.translate_many, glossary=self._gl(tr), src=tr.lang)
        while self.tr is tr and (todo := tr.stale(name)[:16]):
            target = tr.target
            outs = await loop.run_in_executor(self.gpu, self.res.run, ("mt",), tx, [s["text"] for s in todo])
            # the ones you corrected while the batch was being translated stay as you left them
            done = [(s, es) for s, es in zip(todo, outs) if tr.set_translation(s["id"], es, name, target)]
            await asyncio.to_thread(tr.save)  # the fsync, off the loop (vt/jsonio.py)
            await self.ws.send_json({"type": "translations",
                                     "items": [{"id": s["id"], "translation": es}
                                               for s, es in done]})

    # ---------------------------------------------------------------- dubbing
    def _queue_dub(self, prio: int, tr: Transcript, seg: dict, orig_db: float | None):
        """prio 0: live sentence (interpreter mode, goes first); 1: ahead / saved."""
        if not self.dubber or not seg.get("translation") or tr.transcribe_only:
            return
        old = self.dub_pending.get(seg["id"])
        self.dub_pending[seg["id"]] = (min(prio, old[0]) if old else prio, tr, orig_db)
        self.dub_event.set()

    def _next_dub(self):
        """The pending sentence that will be heard soonest."""
        best, best_key = None, None
        for sid, (prio, tr, _) in self.dub_pending.items():
            seg = next((x for x in tr.segments if x["id"] == sid), None)
            if seg is None:
                continue
            ahead = seg["end"] >= self.playhead - 0.5
            key = (prio, not ahead, seg["start"] if ahead else -seg["start"])
            if best_key is None or key < best_key:
                best, best_key = sid, key
        if best is None:
            self.dub_pending.clear()
            return None
        prio, tr, orig_db = self.dub_pending.pop(best)
        return prio, tr, best, orig_db

    def _finish_voices(self):
        """Tab closed with a hand-corrected sentence still playing in the previous voice: the queue finishes it."""
        tr = self.tr
        if tr is None or tr.ephemeral or not self.dubber or not self.processor or tr.transcribe_only:
            return
        vid = tr.data["id"]
        v = self.vaults.of(vid)
        if v and (v.library.data["videos"].get(vid) or {}).get("media") and any(
                s.get("manual") and s.get("dub") and s["dub"].get("text") != s.get("translation") for s in tr.segments):
            self.processor.add(vid)

    def _queue_stale_dubs(self, tr: Transcript):
        for seg in tr.segments:
            d = seg.get("dub")
            if seg.get("translation") and (not d or d.get("text") != seg["translation"]
                                           or d.get("engine") != self.dubber.tts.engine):
                self._queue_dub(1, tr, seg, seg.get("orig_db"))

    async def _dub_worker(self):
        loop = asyncio.get_running_loop()
        while True:
            if not self.dub_pending:
                self.dub_event.clear()
                await self.dub_event.wait()
                continue
            item = self._next_dub()
            if item is None:
                continue
            prio, tr, seg_id, orig_db = item
            seg = next((s for s in tr.segments if s["id"] == seg_id), None)
            if seg is None or tr is not self.tr:
                continue
            d = seg.get("dub")
            if (d and d.get("text") == seg.get("translation") and d.get("engine") == self.dubber.tts.engine
                    and d.get("voice") == seg.get("speaker")):
                continue
            if orig_db is not None:
                seg["orig_db"] = round(orig_db, 1)
            try:
                info = await loop.run_in_executor(self.tts_exec, self.res.run, ("tts",), self.dubber.synthesize, tr, seg,
                                                  seg.get("orig_db"))
            except Exception:  # a failed sentence doesn't stop the dubbing
                diag.exception("session.voice")
                continue
            if not info:
                continue
            seg["dub"] = info  # with the text it said: if you corrected it in the meantime, it stays pending
            tr.save()
            await self.ws.send_json({"type": "dub", "id": seg_id, "speaker": seg.get("speaker"),
                                     "url": self._vault_of(tr.data["id"]).url("/audio/" + info["file"])
                                     + f"?v={self._dub_seq}",
                                     "dur": info["dur"], "live": prio == 0})
