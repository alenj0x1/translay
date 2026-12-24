"""The video's agent from the tab: questions, microphone dictation and the context for
another agent.

Part of Session (vt/session.py): its methods use the session state (self)."""

import asyncio
import numpy as np
from functools import partial
from pathlib import Path
from . import i18n, jsonio, langs
from .store import _SAFE_ID as _SAFE_VID

DICTATE_BYTES = 4 * 1024 * 1024  # ~1 min of opus with room to spare (arrives as base64 over the WebSocket)
DICTATE_S = 60                  # dictation in the agent chat: up to one minute at a time


class AgentMixin:
    @property
    def _agent(self):
        return getattr(self.processor, "agent", None) if self.processor else None

    async def _agent_msg(self, m: dict):
        """The video's agent (vt/agentsvc.py): open the conversation, ask, stop or delete it."""
        vid = str(m.get("video", ""))
        v = self.vaults.of(vid) if _SAFE_VID.fullmatch(vid) else None
        if not v or not self.access.can_view(v.id):
            return
        ag, t = self._agent, m["type"]
        pos = jsonio.seconds(m.get("position"))
        loop = asyncio.get_running_loop()
        if t == "agent_open":
            out = await loop.run_in_executor(None, ag.public, vid, pos)
            await self.ws.send_json({"type": "agent_chat", "video": vid, **out})
        elif t == "agent_ask" and str(m.get("q", "")).strip():
            ag.ask(vid, str(m["q"]), pos, str(m.get("id", ""))[:40])
        elif t == "agent_continue":
            ag.ask(vid, "", pos, str(m.get("id", ""))[:40], cont=True)
        elif t == "agent_stop":
            ag.stop()
        elif t == "agent_power":
            await loop.run_in_executor(None, ag.power, bool(m.get("on")), vid, pos)
        elif t == "agent_dictate":
            await self._dictate(vid, m)
        elif t == "agent_clear":
            await loop.run_in_executor(None, ag.clear, vid)
            out = await loop.run_in_executor(None, ag.public, vid, pos)
            await self.ws.send_json({"type": "agent_chat", "video": vid, **out})

    async def _dictate(self, vid: str, m: dict):
        """Dictation in the agent chat: the audio recorded in the browser (base64, up to DICTATE_S) is
        transcribed with Translay's own Whisper, in the GPU queue, in the target language."""
        import base64
        import tempfile

        from .processor import SR, decode_audio

        qid = str(m.get("id", ""))[:40]

        async def reply(text="", error=""):
            await self.ws.send_json({"type": "agent_dictated", "video": vid, "id": qid, "text": text, "error": error})

        asr = self.st.asr
        if asr.name.endswith(".en"):
            return await reply(error=i18n.t(
                "Dictation needs a recognition model for {language}. Pick another profile in Settings › Performance.",
                language=langs.name(langs.target(), langs.ui())))
        try:
            raw = base64.b64decode(str(m.get("audio", "")), validate=True)
        except ValueError:
            return await reply(error=i18n.t("Couldn’t read the recording."))
        if not raw or len(raw) > DICTATE_BYTES:
            return await reply(error=i18n.t("The recording is over a minute long. Dictate in shorter parts."))
        loop = asyncio.get_running_loop()

        def decode() -> np.ndarray:
            with tempfile.TemporaryDirectory() as d:
                f = Path(d) / "dictation.webm"
                f.write_bytes(raw)
                return decode_audio(f)[: DICTATE_S * SR]

        try:
            audio = await loop.run_in_executor(None, decode)
        except Exception:
            return await reply(error=i18n.t("Couldn’t read the recording."))
        if audio.size < SR // 4:
            return await reply()
        words = await loop.run_in_executor(self.gpu, self.res.run, ("asr",),
                                           partial(asr.transcribe, audio, None, langs.target()))
        await reply(text="".join(w.text for w in words).strip())

    async def _agent_context(self, m: dict):
        """«Copy for an agent»: the whole video in Markdown (vt/videocontext.py), with how far it was watched."""
        vid = str(m.get("video", ""))
        v = self.vaults.of(vid) if _SAFE_VID.fullmatch(vid) else None
        if not v or not self.access.can_view(v.id):
            return
        pos = jsonio.seconds(m.get("position"))

        def build():
            from .videocontext import markdown

            screen = self.processor.screen.load(vid) if self.processor and self.processor.screen else None
            return markdown(v.library.data["videos"].get(vid) or {}, v.store.open(vid), screen,
                            pos)
        text = await asyncio.get_running_loop().run_in_executor(None, build)
        await self.ws.send_json({"type": "agent_context", "video": vid, "text": text})
