"""WebSocket session: one per browser tab.

Protocol
--------
Client → server
  {"type":"open", "id":<fingerprint>, "name":<file>}   opens/creates the transcript
  {"type":"open", "id":"live_…", "ephemeral":true}   live subtitles (desktop app, web/live.html): the
                                                     audio is recognized and translated the same way, but nothing is
                                                     saved or added to the library (vt/store.py › LiveTranscript).
                                                     Only the owner on this computer
  binary: float64 LE (media time) + PCM int16 LE mono 16 kHz
  {"type":"seek"|"stop"|"end", "t":<s>}             closes or discards what is pending
  {"type":"pos", "t":<s>}                            playback position (dubbing order)
  {"type":"watch", "video":<id>, "t":<s>} / unwatch  saved video being watched: the queue
                                                     (vt/processor.py) processes it from that point
  {"type":"youtube", "url":<link>}                   downloads and replies yt_progress / yt_ready
  {"type":"playlist", "url":<link>, "lang", "mode"}  imports it as a collection and sends it to the queue
  {"type":"yt_batch", "urls":[…], "lang", "mode"}    YouTube or Dropbox links (vt/links.py) to the queue; batch_added.
                                                     lang: "auto" (detected) or one from vt/langs.py;
                                                     mode: "translate", "transcribe" or "" (depending on the language)
  {"type":"video_lang", "video", "lang"?, "mode"?}   spoken language (redoes what was recognized) and/or
                                                     translate or only transcribe (deletes nothing)
  {"type":"export", "videos":[ids], "kinds":[…], "name", "audio":"m4a"|"mp3"|"opus", "quality":"high"|"medium"|"low",
   "video":"original"|"480p"|"360p", "layout":"flat"|"channel"|"collection"|"playlist"|"folder", "folder"}
                                                     export (vt/exporter.py). From this computer, the owner chooses
                                                     where to save in the Windows dialog, or it goes to the fixed
                                                     folder in Settings; if cancelled, replies export_cancelled
                                                     export_remove {job} · export_pick_folder · export_reveal {job}
  summarize {video, force?} · summary_cancel {video}   video summary (vt/summaries.py); progress arrives
                                                     as summary_state and the result as summary
  storage_scan · storage_free {what, vault?, videos?, repo?}   Settings → Storage (vt/storage.py)
  perf_plan {profile}                                which models that profile is missing (vt/modelset.py) · server_restart {prune?}
  comment_add / comment_edit / comment_delete {video, seg, id?, text}   comments per sentence
  lib_delete {videos:[ids]} · lib_clear              videos or the whole library to the trash (30 days)
  trash_list · trash_restore {id, vault} · trash_purge {id | all, vault}   trash
  lib_rename {video, title}                          custom name for a video
  retranscribe {video}                              "Transcribe again": what was recognized is deleted and the video is
                                                    processed again from its audio, keeping comments and corrections
  final_pass {videos:[ids]}                          "Improve dubbing": the final pass (vt/fit.py) of the videos in the
                                                    open library that need it; replies final_queued and
                                                    reports final_state
  {"type":"library"} · lib_register · lib_remove · coll_create · coll_toggle · coll_rename · coll_delete
                                                     library and collections (replies "library")
  vault_open {id} · vault_create {name, folder, color, icon} · vault_open_folder {folder}
  vault_update {id, name, color, icon, pattern} · vault_remove {id, delete_files} · vault_pick_folder
  vault_move {videos, to}                            libraries (vt/vaults.py; replies "vaults")
  people_save {video, spk, name} · people_forget {id}  people saved in the library

Server → client
  ready · transcript · partial (+ "es" live) · segment · translations · dub · covered · stats
  lang {lang, mode, translates}                      detected (or changed) language of the open video
  final_queued {count, skipped, why, off?}           "Improve dubbing": how many went into the queue and why the
                                                     rest were skipped (why: {done|waiting|queue|unfinished|error: n}); off:
                                                     "voice" no voice engine, "pref" with "Timed dubbing" turned off
  final_state {videos: {id: "need"|"queued"|""}}     the final pass of those videos is pending or finished (to
                                                     the owner only)

Dubbing: each final sentence goes through a voice queue that serves first what
is going to be heard (the sentences from the playback position onwards, in
order). The voice runs in its own thread and process, so recognition does not
wait for synthesis.
"""

import asyncio
import os
import struct
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from pathlib import Path
from functools import partial

from .store import _SAFE_ID as _SAFE_VID, LiveTranscript, Store, Transcript
from .auth import Access
from .vaults import VAULT_PREFS, RoutedStore

# what only the owner does; what, besides viewing, someone with "import" can do
OWNER_ONLY = {"prefs_set", "cookies_browsers", "cookies_import", "yt_connect", "yt_disconnect", "queue_pause", "queue_resume", "queue_clear",
              "queue_unblock", "queue_remove", "queue_hold", "lib_delete", "lib_clear", "lib_remove", "glossary_set", "people_set",
              "people_save", "people_forget", "power_info", "coll_create", "coll_toggle", "coll_rename", "coll_delete", "lib_rename",
              "comment_add", "comment_edit", "comment_delete", "rec_mute", "rec_backup",
              "export_pick_folder", "export_reveal", "diag_report", "seg_edit", "seg_takes", "seg_take", "final_pass",
              "retranscribe"}
OWNER_PREFIXES = ("admin_", "trash_", "perf_", "storage_", "comment_")
IMPORT_ONLY = {"youtube", "playlist", "video_lang", "yt_batch", "lib_register", "queue_add", "queue_video", "watch",
               "summarize", "summary_cancel", "agent_ask", "agent_continue", "agent_stop", "agent_clear", "agent_power",
               "agent_dictate", "agent_model_download"}
# what anyone who gets in can ask for. A type that is on no list is denied to a guest
GUEST_OK = {"open", "vault_open", "pos", "seek", "stop", "end", "unwatch", "library", "lib_meta", "search", "glossary_get",
            "people_get", "agent_open", "agent_context", "agent_models", "export", "export_remove", "client_error",
            "update_check"}
# and the general notices that reach them (those of a video, if they can see its library: forward_bg)
GUEST_NEWS = {"bg", "queue", "exports", "comments", "vaults_changed", "prefs", "glossary", "people_saved", "library_changed",
              "power", "agent_power", "agent_model_dl", "video_description", "deleted", "target"}
from .streaming import Detected, Partial, Segment, StreamingTranscriber
from .translate import Translator
from .session_dub import DubMixin
from .session_import import ImportMixin
from .session_agent import AgentMixin
from .session_library import LibraryMixin
from .session_admin import AdminMixin
from .session_edit import EditMixin
from . import diag, i18n, jsonio
from .dialogs import downloads, reveal


class Session(DubMixin, ImportMixin, AgentMixin, LibraryMixin, AdminMixin, EditMixin):
    def __init__(self, ws, asr, gpu: ThreadPoolExecutor, store: Store,
                 translator: Translator, info: dict, dubber=None, tts_exec: ThreadPoolExecutor | None = None,
                 youtube=None, library=None, res=None, processor=None, prefs=None, notify=None, exporter=None,
                 vaults=None, access: Access | None = None, admin=None, perf=None, storage=None, appmute=None,
                 backup_audio=None):
        self.ws = ws
        self.appmute = appmute  # mute the other apps while this tab records a window (vt/appmute.py)
        self.backup_audio = backup_audio  # backup sound while this tab records (vt/sysaudio.py)
        self.perf = perf  # computer, profile and limits (vt/perf.py)
        self.storage = storage  # how much each thing takes up and what can be freed (vt/storage.py)
        self.gpu = gpu
        # who it is (vt/auth.py): the owner or a guest with per-library permissions
        self.access = access or Access(owner=True, local=True)
        self.admin = admin  # access, API keys, webhooks and network (owner only)
        self._my_exports: set[str] = set()
        # libraries: the one this tab has open; each video opens in its own
        self.vaults = vaults
        req = getattr(ws, "request", None)
        asked = vaults.get((req.query.get("lib") if req else "") or "")  # /b/<library>
        if asked and self.access.can_view(asked.id):
            self.vault = asked
        elif self.access.owner:
            self.vault = vaults.get(vaults.last) or vaults.main
        else:
            self.vault = next((v for v in vaults.all() if self.access.can_view(v.id)), vaults.main)
        self._store = RoutedStore(vaults, lambda: self.vault)
        self.translator = translator
        self.info = info
        self.st = StreamingTranscriber(asr)
        self.tr: Transcript | None = None
        self._st_tr: Transcript | None = None  # which transcript the live-recognized span belongs to
        self._st_run = 0  # the run (Transcript.run) the live-recognized span belongs to
        self.q: asyncio.Queue = asyncio.Queue()
        self._live_src = ""
        self._live_es = ""
        self._backfill: asyncio.Task | None = None
        self.dubber = dubber
        self.tts_exec = tts_exec
        self.dub_pending: dict[int, tuple[int, Transcript, float | None]] = {}
        self.dub_event = asyncio.Event()
        self.playhead = 0.0
        self.res = res
        self.processor = processor
        self.watching: str | None = None
        self.prefs = prefs
        self.notify = notify or (lambda msg: None)
        self.exporter = exporter
        self._dub_seq = 0
        self._dub_task: asyncio.Task | None = None

    # the library open in this tab
    @property
    def store(self):
        return self._store

    @property
    def library(self):
        return self.vault.library

    @property
    def youtube(self):
        return self.vault.youtube

    @property
    def glossary(self):
        return self.vault.glossary

    def _vault_of(self, vid: str):
        """A video's library (if it is not in any yet, the open one)."""
        return self.vaults.of(vid) or self.vault

    def _reopen_moved(self):
        """The open video moved to another library (or came back from the trash): carry on in its current file. In the
        previous one nothing is saved anymore, and a correction made there would be lost."""
        if self.tr is not None and self.tr.deleted and self.vaults.of(self.tr.data["id"]):
            self.tr = self.store.open(self.tr.data["id"])

    def _gl(self, tr):
        return self._vault_of(tr.data["id"]).glossary if tr is not None else self.vault.glossary

    def _pref(self, key: str, vault=None):
        own = (vault or self.vault).meta.get("prefs") or {}
        return own[key] if key in VAULT_PREFS and key in own else self.prefs.values.get(key)

    @property
    def _summaries(self):
        return self.exporter.summaries if self.exporter else None

    def _prefs_msg(self) -> dict:
        m = self.prefs.public()
        if not (self.access.owner and self.access.local):  # folders on this computer: only for someone who is at it
            m["values"].update({p["key"]: "" for p in m["schema"] if p["type"] == "path"})
        own = self.vault.meta.get("prefs") or {}
        m["values"].update({k: v for k, v in own.items() if k in VAULT_PREFS})
        m["vault_keys"] = list(VAULT_PREFS)
        return m

    def _vaults_msg(self) -> dict:
        items = [i for i in self.vaults.public() if self.access.can_view(i["id"])]
        if not self.access.owner:  # a guest does not see where the folders are
            items = [{**i, "path": "", "access": None, "perm": self.access.perm(i["id"])} for i in items]
        return {"type": "vaults", "current": self.vault.id, "items": items}

    async def _send_vault_state(self):
        """Everything that changes with the library: list, preferences, glossary and videos."""
        await self.ws.send_json(self._vaults_msg())
        await self.ws.send_json(self._prefs_msg())
        await self.ws.send_json({"type": "glossary", "entries": self.glossary.entries, "vault": self.vault.id})
        await self.ws.send_json({"type": "people_saved", "vault": self.vault.id, "items": self._people_saved()})
        await self._library({"type": "library"})

    def _auth_msg(self) -> dict:
        req = getattr(self.ws, "request", None)
        asked = self.vaults.get((req.query.get("lib") if req else "") or "")
        acc = (asked.meta.get("access") or {}) if asked else {}
        return {"type": "auth", **self.access.public(), "vault": self.vault.id if self.access.any else None,
                "asked": asked.id if asked else None, "asked_name": asked.name if asked else "",
                "asked_mode": acc.get("mode", "private") if asked else "",
                "owner_set": bool(self.admin and self.admin.auth.owner_set),
                # what needs permission: the page does not send what it cannot (so a guest does not see permission notices)
                "owner_only": sorted(OWNER_ONLY), "import_only": sorted(IMPORT_ONLY),
                "owner_prefixes": list(OWNER_PREFIXES),
                "public": [{"id": v.id, "name": v.name, "color": v.meta.get("color"), "icon": v.meta.get("icon")}
                           for v in self.vaults.all() if (v.meta.get("access") or {}).get("mode") == "public"]}

    def _allowed(self, t: str, m: dict) -> bool:
        """Can this connection ask for this?"""
        a = self.access
        if t == "open" and m.get("ephemeral"):
            # live subtitles: what plays on this computer, only for someone who is at it
            return bool(a.owner and a.local)
        if a.owner:
            return True
        if t in OWNER_ONLY or t.startswith(OWNER_PREFIXES) or t == "server_restart" or \
                (t.startswith("vault_") and t != "vault_open"):
            return False
        if t == "vault_open":
            return a.can_view(str(m.get("id", "")))
        if t in IMPORT_ONLY:
            if t == "queue_add":
                v = self.vaults.of(str(m.get("video", "")))
                return bool(v) and a.can_import(v.id)
            if t == "queue_video":
                vs = [self.vaults.of(str(x)) for x in m.get("videos", [])]
                return bool(vs) and all(v and a.can_import(v.id) for v in vs)
            if t == "lib_register":
                return a.can_import(self._vault_of(str(m.get("id", ""))).id)
            if t in ("watch", "video_lang", "summarize", "summary_cancel", "agent_ask", "agent_continue", "agent_stop",
                     "agent_clear", "agent_power", "agent_dictate"):
                # the video's, if it is already in a library: by the field the action uses ("id" is something else)
                return a.can_import(self._vault_of(str(m.get("video", ""))).id)
            return a.can_import(self.vault.id)
        if t == "open":
            return self._may_open(str(m.get("id", "")), self.vault)
        return t in GUEST_OK

    def _may_open(self, vid: str, vault) -> bool:
        """A video in a library: whoever can see it; one not in any yet (it opens in `vault`): whoever can import there."""
        if not _SAFE_VID.fullmatch(vid):
            return False
        v = self.vaults.of(vid)
        return self.access.can_view(v.id) if v else self.access.can_import(vault.id) and not vault.library.twins([vid])

    def _can_feed(self) -> bool:
        """Can it recognize audio in the open video? The video's library is checked, which may not be the tab's:
        with "view" there, the audio would replace the owner's sentences."""
        tr = self.tr
        if tr is None or tr.ephemeral or self.access.owner:
            return tr is not None and self.access.owner
        v = self.vaults.holding(tr)  # where it is saved, not where a video with that id is today
        return v is not None and self.access.can_import(v.id)

    async def _repaired(self):
        """What was repaired at startup (a file damaged by a power cut, vt/jsonio.py): the owner is told once."""
        if not jsonio.repairs:
            return
        items, jsonio.repairs[:] = list(jsonio.repairs), []
        out = []
        for it in items:
            v = next((v for v in self.vaults.all() if v.root == Path(it["file"]).parent), None) if self.vaults else None
            out.append({"name": it["name"], "how": it["how"], "kind": it.get("kind", ""), "videos": it.get("videos", 0),
                        "vault": v.name if v else ""})
        await self.ws.send_json({"type": "repaired", "items": out})

    async def run(self):
        await self.ws.send_json(self._auth_msg())
        if not self.access.any:  # no permission: the view shows the sign-in
            while await self.ws.recv() is not None:
                pass
            return
        worker = asyncio.create_task(self._worker())
        if self.dubber:
            self._dub_task = asyncio.create_task(self._dub_worker())
        await self.ws.send_json({"type": "ready", **self.info})
        await self.ws.send_json({"type": "power", "state": self.res.state})
        if self.prefs:
            await self.ws.send_json(self._vaults_msg())
            await self.ws.send_json(self._prefs_msg())
            if self.access.owner:
                await self._cookies_status()
                await self._repaired()
        if self.processor:
            out = self.forward_bg(self.processor.public())
            if out:
                await self.ws.send_json(out)
        if self.exporter:
            out = self.forward_bg(self.exporter.public())
            if out:
                await self.ws.send_json(out)
        try:
            while (msg := await self.ws.recv()) is not None:
                if isinstance(msg, bytes):
                    if not (self.access.owner or any(map(self.access.can_import, self.access.perms))):
                        continue  # processing live audio uses the GPU: not for someone who only views (_can_feed checks the video)
                    t = jsonio.seconds(struct.unpack("<d", msg[:8])[0]) if len(msg) > 8 else None
                    if t is not None:
                        self.res.touch()
                        pcm = np.frombuffer(msg[8:], "<i2").astype(np.float32) / 32768.0
                        self.q.put_nowait(("audio", t, pcm))
                else:
                    m = jsonio.parse(msg)
                    if not self._allowed(str(m.get("type", "")), m):
                        # the interface should not ask for it (it filters it with owner_only/import_only): it is an error
                        who = "owner" if self.access.owner else "guest"
                        if self._page_note(guest_cap=not self.access.owner):
                            diag.error(f"denied.{str(m.get('type'))[:40]}", f"rejected ({who}, library {self.vault.id})")
                        await self.ws.send_json({"type": "denied", "what": m.get("type")})
                        continue
                    if m.get("type", "").startswith("admin_"):
                        asyncio.create_task(self._admin(m))
                    elif m.get("type") == "pos":
                        t = jsonio.seconds(m.get("t", 0))
                        if t is None:
                            continue
                        self.playhead = t
                        if self.tr is not None and not self.tr.ephemeral:  # in its library (which may not be the open one)
                            self.vaults.library.position(self.tr.data["id"], self.playhead)
                        if self.watching and self.processor:
                            self.processor.position(self.watching, self.playhead)
                    elif m.get("type") == "watch" and self.processor:
                        if self.watching and self.watching != m.get("video"):
                            self.processor.unwatch(self.watching)
                        self.watching = str(m.get("video"))
                        self.processor.watch(self.watching, jsonio.seconds(m.get("t", 0)) or 0.0)
                    elif m.get("type") == "unwatch" and self.processor:
                        if self.watching:
                            self.processor.unwatch(self.watching)
                        self.watching = None
                    elif m.get("type", "").startswith("comment_"):
                        self._comment(m)
                    elif m.get("type") in ("summarize", "summary_cancel") and self._summaries:
                        vid = str(m.get("video", ""))
                        if m["type"] == "summary_cancel":
                            self._summaries.cancel(vid)
                        elif _SAFE_VID.fullmatch(vid) and self.vaults.of(vid):
                            ok = await asyncio.get_running_loop().run_in_executor(
                                None, self._summaries.request, vid, bool(m.get("force")))
                            if not ok:  # no transcript (or it already has one): the view does not stay "queued"
                                await self.ws.send_json({"type": "summary_state", "state": None})
                    elif m.get("type") == "agent_model_download" and self._agent:  # download it in advance
                        self._agent.download(str(m.get("key", "")))
                    elif m.get("type") == "agent_models" and self._agent:  # Settings › Agent › Model
                        out = await asyncio.get_running_loop().run_in_executor(None, self._agent.catalog)
                        await self.ws.send_json({"type": "agent_models", **out})
                    elif m.get("type") == "agent_context":
                        asyncio.create_task(self._agent_context(m))
                    elif m.get("type", "").startswith("agent_") and self._agent:
                        asyncio.create_task(self._agent_msg(m))
                    elif m.get("type") == "search":
                        asyncio.create_task(self._search(str(m.get("q", ""))))
                    elif m.get("type") in ("glossary_get", "glossary_set"):
                        asyncio.create_task(self._glossary(m))
                    elif m.get("type") == "people_set":
                        await self._people(m)
                    elif m.get("type") in ("people_save", "people_forget"):
                        await self._people_saved_op(m)
                    elif m.get("type") == "people_get":
                        v = self.vaults.get(str(m.get("vault", ""))) or self.vault
                        if self.access.can_view(v.id):  # a guest only sees those of their libraries
                            await self.ws.send_json({"type": "people_saved", "vault": v.id, "items": self._people_saved(v)})
                    elif m.get("type", "").startswith("vault_"):
                        asyncio.create_task(self._vault(m))
                    elif m.get("type", "").startswith("trash_"):
                        asyncio.create_task(self._trash(m))
                    elif m.get("type") in ("perf_get", "perf_set", "perf_plan", "perf_prune", "server_restart") and self.perf:
                        asyncio.create_task(self._perf(m))
                    elif m.get("type") == "final_pass" and self.library:
                        asyncio.create_task(self._final_pass(m))
                    elif m.get("type") == "retranscribe" and self.processor:
                        await self._retranscribe(str(m.get("video", "")))
                    elif self.library and m.get("type") in ("lib_delete", "lib_clear"):
                        asyncio.create_task(self._delete(m))
                    elif self.library and m.get("type", "").startswith(("lib", "coll")):
                        await self._library(m)
                    elif m.get("type") in ("cookies_browsers", "cookies_import", "yt_connect", "yt_disconnect"):
                        asyncio.create_task(self._cookies(m))
                    elif m.get("type") == "prefs_set" and self.prefs:
                        key, value = str(m.get("key")), m.get("value")
                        if key in VAULT_PREFS:  # specific to the open library
                            if self.prefs._valid(key, value):
                                self.vaults.set_pref(self.vault.id, key, value)
                                self.notify({"type": "prefs"})  # each tab, with its library's values
                        elif self.prefs.kind(key) == "path":  # only chosen with the Windows dialog (server)
                            pass
                        elif self.prefs.set(key, value):
                            self.notify({"type": "prefs"})  # all tabs
                            ag = self.processor.agent if self.processor else None
                            if key == "language" and self.tr and ag:  # the open video's description, in the new one
                                ag.describe(self.tr.data["id"])
                            if key == "dub_fit":  # "Improve dubbing" appears in or disappears from the library
                                self.notify({"type": "library_changed"})
                    elif m.get("type") == "power_info":
                        import sys as _sys
                        import threading as _th
                        import traceback as _tb
                        names = {t.ident: t.name for t in _th.enumerate()}
                        stacks = {names.get(i, str(i)): "".join(_tb.format_stack(f)[-4:])
                                  for i, f in _sys._current_frames().items()}
                        await self.ws.send_json({"type": "power_info", **self.res.info(), "threads": stacks})
                    elif m.get("type") == "youtube":
                        # the library open now, which is the one that was checked: it may change before it starts
                        asyncio.create_task(self._youtube(str(m.get("url", "")), bool(m.get("queue")), self.vault))
                    elif m.get("type") == "playlist":
                        asyncio.create_task(self._playlist(str(m.get("url", "")), str(m.get("lang") or "auto"),
                                                           str(m.get("mode") or ""), self.vault))
                    elif m.get("type") == "video_lang":
                        await self._video_lang(str(m.get("video", "")), str(m.get("lang") or ""),
                                               str(m.get("mode") or ""))
                    elif m.get("type") == "update_check":
                        asyncio.create_task(self._update_check(bool(m.get("force"))))
                    elif m.get("type") == "yt_batch":
                        asyncio.create_task(self._batch(list(m.get("urls", [])), str(m.get("coll") or ""),
                                                        bool(m.get("quiet")), bool(m.get("front")),
                                                        lang=str(m.get("lang") or "auto"),
                                                        tmode=str(m.get("mode") or ""), vault=self.vault))
                    elif m.get("type", "").startswith("export") and self.exporter:
                        asyncio.create_task(self._export(m))  # the folder dialog waits for the person
                    elif m.get("type", "").startswith("storage_"):
                        asyncio.create_task(self._storage(m))
                    elif m.get("type", "").startswith("queue_") and self.processor:
                        await self._queue(m)
                    elif m.get("type") in ("seg_edit", "seg_takes", "seg_take"):  # sentence editor (vt/session_edit.py)
                        asyncio.create_task(self._guarded(getattr(self, "_" + m["type"])(m), "editor." + m["type"]))
                    elif m.get("type") == "client_error":
                        self._client_error(m)
                    elif m.get("type") == "diag_report":
                        asyncio.create_task(self._diag_report())
                    elif m.get("type") == "rec_mute" and self.appmute:
                        asyncio.create_task(self._rec_mute(m))
                    elif m.get("type") == "rec_backup" and self.backup_audio:
                        asyncio.create_task(self._rec_backup(m))
                    else:
                        self.q.put_nowait((m.get("type"), m, self.vault))  # handled later: with the current library
        finally:
            if self.appmute:  # the tab that was recording closed or dropped: the other apps get their sound back
                await asyncio.to_thread(self.appmute.restore, self)
            if self.backup_audio:  # and its sound backup ends with what it managed to record
                await asyncio.to_thread(self.backup_audio.stop, None, self)
            self.q.put_nowait(("close", None))
            await worker
            if self._backfill:
                self._backfill.cancel()
            if self._dub_task:
                self._dub_task.cancel()
            self._finish_voices()
            if self.watching and self.processor:
                self.processor.unwatch(self.watching)

    async def _worker(self):
        while True:
            ops = [await self.q.get()]
            while not self.q.empty():
                ops.append(self.q.get_nowait())
            for op in ops:
                kind = op[0]
                self._reopen_moved()
                if kind == "close":
                    await self._finish()
                    return
                if kind == "audio":
                    if not self._can_feed():
                        continue
                    _, t, pcm = op
                    if self.st.is_gap(t):
                        await self._finish(abort=True)
                    # a re-transcription was requested, or the video moved: the previous span no longer applies
                    if self._st_tr is not self.tr or self._st_run != self.tr.run:
                        self.st.reset(0.0)
                        self._st_tr, self._st_run = self.tr, self.tr.run
                    self.st.feed(t, pcm)
                elif kind == "seek":
                    await self._finish(abort=True)
                elif kind in ("stop", "end"):
                    await self._finish(keep_context=True)
                elif kind == "open" and op[1].get("ephemeral"):
                    await self._finish()
                    vid = str(op[1].get("id", ""))
                    # always "live_…": with a real video's id, what is requested about it (comments, glossary,
                    # editor) would point to that video
                    ok = vid.startswith("live_") and _SAFE_VID.fullmatch(vid)
                    self.tr = LiveTranscript(vid if ok else f"live_{int(time.time())}")
                    self.st.language = ""  # detected from the first voice
                    await self.ws.send_json({"type": "transcript", **self.tr.public(), "ephemeral": True})
                elif kind == "open":
                    await self._finish()
                    vid = str(op[1].get("id", ""))
                    if not self._may_open(vid, op[2]):  # again: it waited its turn, and the video or the permission may have changed
                        await self.ws.send_json({"type": "denied", "what": "open"})
                        continue
                    self.tr = (self.vaults.of(vid) or op[2]).store.open(vid, str(op[1].get("name") or ""))
                    self.st.language = self.tr.lang  # "" = detected from the first voice
                    self._st_tr, self._st_run = self.tr, self.tr.run
                    vault = self._vault_of(self.tr.data["id"])
                    await self.ws.send_json({"type": "transcript", **self.tr.public(),
                                             "summary_state": self._summaries.state(self.tr.data["id"])
                                             if self._summaries else None,
                                             "voice_refs": self._voice_refs(self.tr.data["id"]),
                                             "screen_text": self.processor.screen.public(self.tr.data["id"])
                                             if self.processor and self.processor.screen else None,
                                             "prefix": vault.prefix, "vault": vault.id})
                    # the description under the title (vt/agentsvc.py), if missing and the video is already recognized
                    ag = self.processor.agent if self.processor else None
                    if ag and self.tr.data["id"] in vault.library.data["videos"] and \
                            self.processor.progress(self.tr.data["id"])["asr"] >= 0.98:
                        ag.describe(self.tr.data["id"])
                    # the separated background of a video dubbed before it existed (or whose end was not seen): on opening it
                    sep = getattr(self.processor, "separator", None) if self.access.owner else None
                    if sep and self.tr.data["id"] in vault.library.data["videos"] and                             self.processor.progress(self.tr.data["id"])["dub"] >= 0.99:
                        sep.request(self.tr.data["id"])
                    # the final pass (vt/fit.py) of a video dubbed before it existed, with "Timed dubbing"
                    # turned off or with a pass from an earlier version: on opening it, in the background
                    fit = getattr(self.processor, "fitter", None) if self.access.owner else None
                    try:
                        if fit and fit.offer(self.tr.data["id"], auto=True):
                            self.notify({"type": "final_state", "videos": {self.tr.data["id"]: "queued"}})
                    except Exception:  # noqa: BLE001 — a locked file does not cut the session; it stays in app.log
                        diag.exception("fit.open")
                    if self._backfill:
                        self._backfill.cancel()
                    self._backfill = asyncio.create_task(self._translate_stale(self.tr))
                    # the missing voice is filled in by the queue (vt/processor.py) on viewing or
                    # processing the video: doing it here too duplicated the work
            if self.tr is not None and self.st.ready():
                if self.tr.lang and self.st.language != self.tr.lang:
                    # the queue detected it (or corrected it with the full file, or it was chosen) meanwhile
                    self.st.language = self.tr.lang
                try:
                    await self._run(self.st.step)
                except Exception:  # a failure must not stop the session
                    diag.exception("session.job")
                    await self.ws.send_json({"type": "stats", "infer_ms": 0, "buffer_s": 0})

    async def _finish(self, keep_context: bool = False, abort: bool = False):
        """Closes the current span and restarts the streamer.

        stop/end: everything pending is committed (the span really ended).
        seek: the open sentence is discarded (it would be cut in half).
        A pause does not get here: on resume, the audio is still continuous.
        """
        if self.st._started:
            await self._run(self.st.abort if abort else self.st.flush)
        self.st.reset(0.0, keep_context=keep_context)

    async def _run(self, fn):
        loop = asyncio.get_running_loop()
        t = time.perf_counter()
        tr = self.tr
        if tr is not self._st_tr:  # the span belongs to the earlier transcript (the video moved)
            return
        events = await loop.run_in_executor(self.gpu, self.res.run, ("asr",), fn)
        ms = (time.perf_counter() - t) * 1000
        # what predates a re-transcription covers nothing of the new video; nor does what can no longer be written count
        if tr is not self.tr or tr.run != self._st_run or not self._can_feed():
            return
        dirty = False
        for ev in events:
            if isinstance(ev, Detected):
                await self._detected(tr, ev)
                dirty = True
            elif isinstance(ev, Segment):
                # translator still downloading (first video in that language): the sentence stays
                # untranslated and _translate_stale completes it when it is ready
                ready = tr.translates and self.translator.ready(tr.lang)
                target = tr.target
                translation = await loop.run_in_executor(
                    self.gpu, self.res.run, ("mt",), partial(self.translator.translate, glossary=self._gl(tr),
                                                             src=tr.lang), ev.text) if ready else None
                if tr.run != self._st_run:  # a re-transcription was requested while translating
                    return
                if tr.target != target:  # another language was chosen while translating: it stays untranslated, not in the previous one
                    ready, translation = False, None
                seg, removed = tr.add_segment(ev.start, ev.end, ev.text, translation,
                                              self.translator.name_for(tr.lang) if ready else None)
                if seg is None:  # there is a hand-corrected sentence there
                    continue
                if self.dubber and tr.translates and not tr.ephemeral:  # only transcribing (or live): no people or voice
                    seg["speaker"] = await loop.run_in_executor(None, self.dubber.identify, tr, seg, ev.audio)
                    self._queue_dub(0, tr, seg, self.dubber.loudness(ev.audio))
                    for fixed in self.dubber.relabel(tr):  # short sentences with a corrected person
                        await self.ws.send_json({"type": "speaker", "id": fixed["id"], "speaker": fixed["speaker"]})
                        self._queue_dub(0, tr, fixed, fixed.get("orig_db"))
                await self.ws.send_json({"type": "segment", "segment": seg, "removed": removed})
                if removed and tr.comments:  # those of the replaced sentences moved to the new one
                    await self.ws.send_json({"type": "comments", "video": tr.data["id"], "comments": tr.comments})
                dirty = True
            elif isinstance(ev, Partial):
                es = await self._live_translation(f"{ev.committed} {ev.tentative}".strip())
                await self.ws.send_json({"type": "partial", "committed": ev.committed,
                                         "tentative": ev.tentative, "es": es})
        if self.st.final_t > self.st.start_t:
            before = list(map(list, tr.covered))
            tr.add_covered(self.st.start_t, self.st.final_t)
            if tr.covered != before:
                await self.ws.send_json({"type": "covered", "ranges": tr.covered})
                dirty = True
        if dirty:
            tr.save()
        await self.ws.send_json({"type": "stats", "infer_ms": round(ms),
                                 "buffer_s": round(self.st.duration, 2)})


    # --------------------------------------------------------- background queue
    async def _queue(self, m: dict):
        kind, vid = m["type"], str(m.get("video", ""))
        if kind == "queue_add":
            # download_only: "Download" from "View" (download it without opening or translating it)
            self.processor.add_many([vid], front=bool(m.get("front")), download_only=bool(m.get("download_only")))
        elif kind == "queue_remove":
            self.processor.remove(vid)
        elif kind == "queue_hold":  # stop or resume a single video in the queue
            self.processor.set_held(vid, bool(m.get("held")))
        elif kind == "queue_pause":
            self.processor.set_paused(True)
            # paused and no video being watched: deep sleep immediately
            # (the voice process is closed too: the GPU is freed)
            if not self.st._started and not self.processor.focus["vid"]:
                await asyncio.get_running_loop().run_in_executor(None, self._sleep_when_idle)
        elif kind == "queue_resume":
            self.processor.set_paused(False)
        elif kind == "queue_clear":
            self.processor.clear_done()
        elif kind == "queue_unblock":
            self.processor.unblock()
        elif kind == "queue_video":  # "Download video" for one that only has the audio
            n = self.processor.fetch_videos([str(v) for v in m.get("videos", [])])
            await self.ws.send_json({"type": "video_fetch", "count": n})

    def _sleep_when_idle(self):
        # what was in progress (a translation or a voice) finishes first
        for _ in range(60):
            if self.res.info()["busy"] == 0:
                break
            time.sleep(0.5)
        self.res.sleep(deep=True)

    def forward_bg(self, msg: dict) -> dict | None:
        """Background progress of the video this tab has open."""
        t = msg.get("type")
        if not self.access.owner:
            if t not in GUEST_NEWS:
                return None
            if t in ("bg", "video_description"):
                v = self.vaults.of(str(msg.get("video", "")))
                if not v or not self.access.can_view(v.id):
                    return None
            if t == "deleted" and not self.access.can_view(str(msg.get("vault", ""))):
                return None
            if t == "target":
                seen = [v for v in msg["videos"] if (o := self.vaults.of(v)) and self.access.can_view(o.id)]
                return {**msg, "videos": seen}
            if t == "queue":  # only what is in their libraries
                mine = {k: [j for j in msg[k] if self.access.can_view(j.get("lib") or "")] for k in ("jobs", "done") if k in msg}
                now = msg.get("current")
                return {**msg, **mine, "current": now if any(j["id"] == now for j in mine.get("jobs", [])) else None}
            if t == "exports":
                return {**msg, "jobs": [j for j in msg["jobs"] if j["id"] in self._my_exports]}
            if t == "comments":
                v = self.vaults.of(str(msg.get("video", "")))
                return msg if v and self.access.can_view(v.id) else None
            if t == "vaults_changed":  # access changed: it is recalculated (they may no longer be allowed in)
                req = getattr(self.ws, "request", None)
                if self.admin and req is not None:
                    self.access = self.admin.auth.access(req)
                if not self.access.can_view(self.vault.id):
                    asyncio.ensure_future(self.ws.close())
                    return None
                return self._vaults_msg()
        if t == "bg":
            return msg["msg"] if self.tr is not None and msg["video"] == self.tr.data["id"] else None
        if t == "prefs":  # with the values specific to this tab's library
            return self._prefs_msg()
        if t in ("glossary", "people_saved") and msg.get("vault") not in (None, self.vault.id):
            return None
        if t == "vaults_changed":
            if self.vaults.get(self.vault.id) is None:  # it was removed from another tab
                self.vault = self.vaults.main
                asyncio.ensure_future(self._send_vault_state())
                return None
            return self._vaults_msg()
        return msg

    # ------------------------------------------------------- administration
    def _client_error(self, m: dict):
        """An interface error (JavaScript or an action attempted without permission) goes to the log. Bounded:
        up to 50 per connection, short texts (anyone can send it, even a guest)."""
        if not self.access.owner or not self._page_note():  # what a guest writes does not reach the owner's log
            return
        kind = "".join(ch for ch in str(m.get("kind", "js"))[:30] if ch.isalnum() or ch in "._-") or "js"
        diag.error(f"ui.{kind}", str(m.get("message", ""))[:400])

    async def _guarded(self, coro, context: str):
        """A background task of the session: if it fails, it is logged (and does not die silently)."""
        try:
            await coro
        except Exception:  # noqa: BLE001
            diag.exception(context)

    def _page_note(self, guest_cap: bool = False) -> bool:
        """Is what this connection sends (page errors, rejections) logged? Up to 20 per minute; from a guest,
        only their first 3 rejections per connection (they cannot fill the log); the log also has a cap for
        all of them together (vt/diag.py)."""
        if guest_cap:
            self._guest_notes = getattr(self, "_guest_notes", 0) + 1
            if self._guest_notes > 3:
                return False
        now = time.time()
        win = getattr(self, "_notes", None)
        if not win or now - win[0] > 60:
            self._notes = win = [now, 0]
        win[1] += 1
        return win[1] <= 20

    async def _diag_report(self):
        """Settings › Performance › "Save report": the diagnostics report (vt/diag.py). On this computer it is
        saved to Downloads and shown in Explorer; from another computer the text is returned to download it."""
        info = {i18n.t("Profile"): (self.info or {}).get("profile", ""), i18n.t("Device"): (self.info or {}).get("device", ""),
                i18n.t("Voice"): (self.info or {}).get("voice", ""), i18n.t("Libraries"): len(self.vaults.all()),
                i18n.t("Log"): str(diag.path() or "")}
        text = await asyncio.to_thread(diag.report, info)
        name = time.strftime("Translay-report-%Y%m%d-%H%M%S.txt")
        if self.access.local:
            # TRANSLAY_REPORT_DIR: another folder and without opening Explorer (the e2e tests do not touch Downloads)
            folder = Path(os.environ.get("TRANSLAY_REPORT_DIR") or downloads())
            try:
                folder.mkdir(parents=True, exist_ok=True)
                out = folder / name
                await asyncio.to_thread(out.write_text, text, "utf-8")
                if not os.environ.get("TRANSLAY_REPORT_DIR"):
                    reveal(out)
                return await self.ws.send_json({"type": "diag_report", "path": str(out), "name": name})
            except OSError as e:  # Downloads protected or out of space: it is downloaded from the page
                diag.error("report", f"could not be saved to Downloads: {e}")
        await self.ws.send_json({"type": "diag_report", "name": name, "text": text})

    async def _rec_backup(self, m: dict):
        """{"type":"rec_backup","on":true,"id":<recording>,"lib":<library>} when starting to record a window or the
        screen (which brings the sound of the whole computer); on=false when stopping it. Only on this computer and for
        someone who can add: records the output of its audio devices (vt/sysaudio.py). While it lasts, every 3 s
        it replies whether any output has sound, for the notice on the recording bar."""
        cid = str(m.get("id", ""))
        from .capture import ID_RE
        if not self.access.local or not ID_RE.fullmatch(cid):
            return await self.ws.send_json({"type": "rec_backup", "id": cid, "error": "remote"})
        if not m.get("on"):
            await asyncio.to_thread(self.backup_audio.stop, cid, self)
            return
        lib = str(m.get("lib") or "") or None
        if not await asyncio.to_thread(self.backup_audio.start, cid, lib, self):
            return await self.ws.send_json({"type": "rec_backup", "id": cid, "error": "unsupported"})
        while self.backup_audio.recording(cid):
            await self.ws.send_json({"type": "rec_backup", "id": cid, "sound": bool(self.backup_audio.sound(cid))})
            await asyncio.sleep(3)

    async def _rec_mute(self, m: dict):
        """{"type":"rec_mute","on":true,"label":<track label>} when starting to record a window with
        "Mute other apps when recording a window"; on=false when finished. Only the owner on this computer:
        it touches the sound of their applications."""
        if not self.access.local:
            return await self.ws.send_json({"type": "rec_mute", "error": "remote"})
        if m.get("on"):
            out = await asyncio.to_thread(self.appmute.mute_others, str(m.get("label", ""))[:200], self)
        else:
            out = {"restored": await asyncio.to_thread(self.appmute.restore, self)}
        await self.ws.send_json({"type": "rec_mute", **out})
