"""Sentence editor: fix the translation of a sentence of the open video, redo its voice and choose between takes.

  seg_edit {video, seg, translation, takes}  the translation by hand; the sentence is marked (`manual`) so the glossary
                                        does not overwrite it when retranslating. With takes=n, n takes of the new text
                                        are generated and the first starts playing; without takes, its voice is redone
                                        first in the tab's queue
  seg_takes {video, seg, n}            n takes of the sentence's voice (2 to 4; the voice engine gives a different one
                                        each time), saved as <sentence>.<language>.t<k>.wav; replies "takes" with each
  seg_take {video, seg, k}             take k becomes the sentence's voice; replies "dub" like any sentence

Owner only (like comments, people and glossary). Part of Session (vt/session.py)."""

import asyncio

from . import diag, i18n, jsonio

MAX_TEXT = 600


class EditMixin:
    def _drop_takes(self, tr, seg):
        """The sentence's previous takes stop existing (their files too), except the one playing."""
        root = self._vault_of(tr.data["id"]).root / "audio"
        playing = (seg.get("dub") or {}).get("file")
        for t in seg.pop("takes", None) or []:
            f = jsonio.inside(root, t.get("file"))
            if f and t["file"] != playing:
                f.unlink(missing_ok=True)

    def _edit_target(self, m: dict):
        """The open transcript and the requested sentence, if they belong to the video this tab has open."""
        self._reopen_moved()
        tr = self.tr
        if tr is None or tr.ephemeral or str(m.get("video", "")) != tr.data["id"]:  # live there is no voice to edit
            return None, None
        try:
            sid = int(m.get("seg"))
        except (TypeError, ValueError):
            return tr, None
        return tr, next((s for s in tr.segments if s["id"] == sid), None)

    def _dub_msg(self, tr, seg, info) -> dict:
        self._dub_seq = getattr(self, "_dub_seq", 0) + 1
        return {"type": "dub", "id": seg["id"], "speaker": seg.get("speaker"),
                "url": self._vault_of(tr.data["id"]).url("/audio/" + info["file"]) + f"?v={self._dub_seq}",
                "dur": info["dur"], "live": False}

    async def _seg_edit(self, m: dict):
        tr, seg = self._edit_target(m)
        if seg is None or tr.transcribe_only:
            return await self._edit_lost(m)
        text = " ".join(str(m.get("translation", "")).split())[:MAX_TEXT]
        if not text:
            return
        if text == seg.get("translation"):  # same text: only the takes, if requested (the first starts playing)
            if m.get("takes"):
                await self._takes_and_play(tr, seg, m)
            return
        if not await asyncio.to_thread(tr.set_translation, seg["id"], text, "manual"):
            return await self._edit_lost(m)
        self._drop_takes(tr, seg)  # the takes were of the previous text
        if not await asyncio.to_thread(tr.save):  # the fsync, outside the loop (vt/jsonio.py)
            return await self._edit_lost(m)
        items = [{"id": seg["id"], "translation": text}]
        await self.ws.send_json({"type": "translations", "items": items})
        self.notify({"type": "bg", "video": tr.data["id"], "msg": {"type": "translations", "items": items}})
        if m.get("takes") and self.dubber:  # "Redo voice": three takes of the new text; the first starts playing
            await self._takes_and_play(tr, seg, m)
        elif self.dubber:
            self._queue_dub(0, tr, seg, seg.get("orig_db"))  # first in this tab's voice queue
        elif self.processor:
            self.processor.add(tr.data["id"])

    async def _edit_lost(self, m: dict):
        """The sentence no longer exists (it was redone while you were fixing it): notify, and the editor does not stay on "Generating takes…"."""
        await self.ws.send_json({"type": "takes", "id": m.get("seg"), "items": []})
        away = self.tr is not None and self.tr.deleted
        await self.ws.send_json({"type": "edit_lost", "error": i18n.t("It wasn’t saved: that video is being moved "
                                                                      "or deleted. Try again in a moment.") if away else i18n.t(
            "Your correction wasn’t saved: that sentence was redone while you were writing it. Correct it again.")})

    async def _takes_and_play(self, tr, seg, m: dict):
        await self._seg_takes({**m, "n": m.get("takes")})
        takes = seg.get("takes") or []
        if takes and takes[0].get("text") == seg.get("translation"):
            seg["dub"] = dict(takes[0])
            if not await asyncio.to_thread(tr.save):  # the fsync, outside the loop (vt/jsonio.py)
                return await self._edit_lost(m)
            await self.ws.send_json(self._dub_msg(tr, seg, seg["dub"]))

    async def _seg_takes(self, m: dict):
        tr, seg = self._edit_target(m)
        try:
            n = max(2, min(4, int(float(m.get("n") or 3))))
        except (TypeError, ValueError, OverflowError):
            n = 3
        if seg is None or tr.transcribe_only or not self.dubber or not seg.get("translation"):
            # there is always a reply: the editor does not stay on "Generating takes…"
            return await self.ws.send_json({"type": "takes", "id": (seg or {}).get("id", m.get("seg")), "items": []})
        self._drop_takes(tr, seg)
        loop = asyncio.get_running_loop()
        takes = []
        for k in range(1, n + 1):
            try:
                info = await loop.run_in_executor(self.tts_exec, self.res.run, ("tts",), self.dubber.synthesize, tr, seg,
                                                  seg.get("orig_db"), None, None, f".t{k}")
            except Exception:  # noqa: BLE001  one failing take does not cut off the others
                diag.exception("editor.take")
                continue
            if info:
                takes.append(info)
        seg["takes"] = takes
        if not await asyncio.to_thread(tr.save):  # the fsync, outside the loop (vt/jsonio.py)
            return await self._edit_lost(m)
        vault = self._vault_of(tr.data["id"])
        await self.ws.send_json({"type": "takes", "id": seg["id"],
                                 "items": [{"url": vault.url("/audio/" + t["file"]), "dur": t["dur"]} for t in takes]})

    async def _seg_take(self, m: dict):
        tr, seg = self._edit_target(m)
        takes = (seg or {}).get("takes") or []
        try:
            k = int(float(m.get("k")))
        except (TypeError, ValueError, OverflowError):
            return
        if not 0 <= k < len(takes) or takes[k].get("text") != seg.get("translation"):
            return
        seg["dub"] = dict(takes[k])
        if not await asyncio.to_thread(tr.save):  # the fsync, outside the loop (vt/jsonio.py)
            return await self._edit_lost(m)
        await self.ws.send_json(self._dub_msg(tr, seg, seg["dub"]))
