"""Processing queue: the only place where saved videos are processed.

It processes whole videos from disk (YouTube: data/youtube/<id>.m4a;
files: data/library/<id>.*) with the usual pipeline
(recognition → translation → people → voice) and saves everything in the
video's transcript. What is already processed is skipped.

Focus: the video someone is watching goes first, starts from their playback
position and, if they jump to an unprocessed part, processing jumps with
them. When they stop watching it, it stays in the queue like any other (like a
browser download). Stopping the queue halts background work and
downloads; the video being watched keeps being processed. Each video can also be
stopped on its own («held»): it stays in its place without being downloaded or processed.

Recognition and voice share the GPU: recognition doesn't get more than
a few sentences ahead of the voice. State in data/queue.json.

The queue only shows what is left: a video that finishes (processed, or downloaded with «Download
only») leaves it in the same notice that reports it finished (`done` of the «queue» message,
to notify the person) and stays in the library. What failed remains, with its error, until
it is retried or removed.

Downloads: the videos of a playlist enter the queue without being downloaded. A separate
thread downloads them in order (without the GPU), at most MAX_DOWNLOADED_AHEAD ahead
of what is processed so the disk doesn't fill up; the queue only processes what is downloaded.
"""

import random
import threading
import time
from functools import partial
from pathlib import Path

import numpy as np

from . import clean, events, i18n, jsonio, values
from .streaming import Segment, StreamingTranscriber, speech_samples, vote_language
from . import diag

SR = 16000
CHUNK_S = 3.0
MAX_PENDING_DUBS = 3
MAX_AHEAD_OF_VOICE_S = 30  # recognition doesn't get further than this from the last sentence with voice
MAX_DOWNLOADED_AHEAD = 3   # downloaded videos waiting their turn (don't fill the disk)
# YouTube flags bursts of downloads from the same session: they are spaced out, and if it asks
# to verify you are not a bot, downloads pause for a while instead of retrying
DOWNLOAD_GAP_S = (1, 3)       # random pause between downloads (normal mode: ~5 s per video)
CAREFUL_GAP_S = (8, 15)       # careful mode: after a YouTube verification, until cookies are renewed
BLOCK_PAUSE_S = 20 * 60       # pause after YouTube's verification
RETRY_AFTER_S = 10 * 60       # a video that fails waits before retrying…
MAX_ATTEMPTS = 3              # …and after 3 attempts it stays in error
AUDIO_EXT = {".m4a", ".mp3", ".opus", ".ogg", ".wav", ".flac", ".aac", ".weba"}  # without picture


def finished(job: dict) -> bool:
    """Is there nothing left for this job? Processed, or downloaded with «Download only» (and without the full
    video pending download). An error doesn't count: it stays in view to be retried or removed."""
    return job["state"] in ("done", "downloaded") and not job.get("fetch_video") and not job.get("dl")


class Stopped(Exception):
    """The queue or that video was stopped while downloading: it is not an error (it resumes later)."""


def decode_audio(path: Path) -> np.ndarray:
    import av

    out = []
    with av.open(str(path), options=dict(clean.AV_OPTIONS)) as c:
        res = av.AudioResampler(format="s16", layout="mono", rate=SR)
        for frame in c.decode(audio=0):
            for f in res.resample(frame):
                out.append(f.to_ndarray().reshape(-1))
        for f in res.resample(None):
            out.append(f.to_ndarray().reshape(-1))
    return np.concatenate(out).astype(np.float32) / 32768.0 if out else np.zeros(0, np.float32)


class Processor:
    def __init__(self, root: Path, store, library, asr, translator, dubber, res, gpu, tts_exec, notify,
                 youtube=None, session=lambda: "none", vaults=None, order=lambda: "queue",
                 own_lang=lambda: None, translating=lambda: True):
        self.root = root
        self.own_lang = own_lang  # own language (Settings): what is spoken in it is only transcribed
        self.translating = translating  # Settings › Usage: with «Transcribe and summarize», no translator and no voice
        self.on_done = lambda vid: None  # a video finished (the automatic summary, vt/summaries.py)
        self.screen = None  # on-screen text (vt/screentext.py): read in parallel, on the CPU
        self.vaults = vaults  # libraries (vt/vaults.py): each video is located in its own
        self.order = order    # download order: "queue" (the queue's) or "shuffle"
        self.youtube, self.session = youtube, session
        self.path = root / "queue.json"
        self.store, self.library, self.asr = store, library, asr
        self.translator, self.dubber, self.res = translator, dubber, res
        self.gpu, self.tts_exec, self.notify = gpu, tts_exec, notify
        # damaged and without a good copy (a power cut): it is set aside and the queue starts empty (vt/jsonio.py)
        # held by another program: the app doesn't start (vt/jsonio.py · Unreadable) instead of emptying it
        self.data = jsonio.load_or_fail(self.path, None, check=lambda d: isinstance(d, dict) and isinstance(d.get("jobs"), list))[0] \
            or {"jobs": [], "paused": False}
        if self.data["jobs"]:
            for j in values.jobs(self.data["jobs"]):
                if j["state"] == "processing":
                    j["state"] = "queued"  # cut off when the server closed: it resumes
            # what finished with an earlier version (which left it in the queue) leaves now
            self.data["jobs"] = [j for j in self.data["jobs"] if not finished(j)]
        self.current: str | None = None
        self.blocked_until = 0.0  # YouTube asked for verification: no downloads until then
        self.careful = False      # and from then on, more spaced-out downloads
        self.focus = {"vid": None, "t": 0.0}
        self._audio = (None, None)  # last decoded audio (to jump without re-decoding)
        self._cond = threading.Condition()
        self._last_note = 0.0
        self._titles_wake = threading.Event()
        threading.Thread(target=self._loop, daemon=True).start()
        if youtube:
            threading.Thread(target=self._download_loop, daemon=True).start()
            threading.Thread(target=self._titles_loop, daemon=True).start()

    # ------------------------------------------------------------------ API
    def _job(self, vid):
        return next((j for j in self.data["jobs"] if j["id"] == vid), None)

    def add(self, vid: str, front: bool = False):
        self.add_many([vid], front)

    def add_many(self, vids: list[str], front: bool = False, download_only: bool = False, audio_only: bool = False):
        """download_only: it is only downloaded (no GPU); it stays "downloaded" until processing is requested."""
        with self._cond:
            for vid in vids:
                job = self._job(vid)
                if job is None and download_only and self._has_media(vid):
                    continue  # already downloaded: there is nothing to do (and it doesn't stay waiting in the queue)
                if job is None:
                    job = {"id": vid, "state": "queued", "added": time.time(), "error": ""}
                    if download_only:
                        job["download_only"] = True
                    if audio_only:
                        job["audio_only"] = True  # only the original audio is downloaded
                    self.data["jobs"].append(job)
                elif download_only:
                    pass  # it was already there: left as it is (with «front», it just moves ahead to be downloaded now)
                elif job["state"] in ("done", "error", "downloaded"):
                    job.update(state="queued", error="")
                    job.pop("download_only", None)  # now it is processed
                elif job.get("download_only"):
                    job.pop("download_only", None)
                if front:  # priority: first in the queue and it leaves behind the background job in progress
                    job.pop("held", None)  # «Prioritize» on something stopped: it goes on
                    self.data["jobs"].remove(job)
                    self.data["jobs"].insert(0, job)
                    job["prio"] = True
            self._save()
            self._cond.notify_all()
        self._broadcast()

    def remove_many(self, vids):
        vids = set(vids)
        with self._cond:
            self.data["jobs"] = [j for j in self.data["jobs"] if j["id"] not in vids]
            self._save()
            self._cond.notify_all()
        self._broadcast()

    def remove(self, vid: str):
        with self._cond:
            self.data["jobs"] = [j for j in self.data["jobs"] if j["id"] != vid]
            if self.focus["vid"] == vid:
                self.focus = {"vid": None, "t": 0.0}
            self._save()
            self._cond.notify_all()
        self._broadcast()

    def fetch_videos(self, vids) -> int:
        """«Download video»: for what was downloaded with audio only, the full video is downloaded
        (without translating again: the transcript and the voices are already there)."""
        n = 0
        with self._cond:
            for vid in vids:
                v = self.library.data["videos"].get(vid) or {}
                if v.get("source") not in ("youtube", "link") or not v.get("audio_only"):
                    continue
                job = self._job(vid)
                if job is None:
                    done = self.progress(vid)["dub"] >= 0.99
                    job = {"id": vid, "state": "done" if done else "downloaded", "added": time.time(), "error": ""}
                    self.data["jobs"].append(job)
                elif job["state"] == "error":
                    job.update(state="downloaded", error="")
                job["fetch_video"] = True
                job.pop("retry_at", None)
                job.pop("attempts", None)
                n += 1
            self._save()
            self._cond.notify_all()
        self._broadcast()
        return n

    def clear_done(self):
        with self._cond:
            self.data["jobs"] = [j for j in self.data["jobs"]
                                 if j["state"] not in ("done", "error", "downloaded") or j.get("fetch_video")]
            self._save()
        self._broadcast()

    def set_held(self, vid: str, held: bool):
        """Stops (or lets go on) a video in the queue: it is not downloaded or processed until
        resumed; what was advanced stays saved. What is being watched goes on as usual."""
        with self._cond:
            job = self._job(vid)
            if job is None:
                return
            if held:
                job["held"] = True
                job.pop("prio", None)
            else:
                job.pop("held", None)
            self._save()
            self._cond.notify_all()
        self._broadcast()

    def _stopped(self, job) -> bool:
        """Should this background job be left? (the queue or the video was stopped)"""
        return job["id"] != self.focus["vid"] and (self.data["paused"] or bool(job.get("held")))

    def set_paused(self, paused: bool):
        with self._cond:
            self.data["paused"] = paused
            self._save()
            self._cond.notify_all()
        events.emit("queue.paused", paused=paused)
        self._broadcast()

    def _vid_event(self, name: str, vid: str, **extra):
        v = self._vault(vid)
        info = self.library.data["videos"].get(vid) or {}
        events.emit(name, v.id if v else None, video=vid, title=info.get("title", ""), **extra)

    def watch(self, vid: str, t: float):
        """Someone started watching `vid` at second `t`: it goes first."""
        if self.screen:
            self.screen.request(vid, front=True)
        if self.progress(vid)["dub"] >= 0.995:
            return  # everything is already ready: no need to touch the queue
        with self._cond:
            self.focus = {"vid": vid, "t": float(t)}
        self.add(vid, front=True)
        # the models start loading now (the voice takes ~15 s from deep idle)
        kinds = ("asr", "mt", "tts") if self.translating() else ("asr",)
        threading.Thread(target=self.res.run, args=(kinds, lambda: None), daemon=True).start()

    def position(self, vid: str, t: float):
        """Playback position of the video being watched (to follow jumps)."""
        if self.focus["vid"] == vid:
            self.focus["t"] = float(t)
            with self._cond:
                self._cond.notify_all()

    def unwatch(self, vid: str):
        with self._cond:
            if self.focus["vid"] == vid:
                self.focus = {"vid": None, "t": 0.0}
                self._cond.notify_all()
        self._broadcast()

    def progress(self, vid: str) -> dict:
        """Fraction recognized (time covered) and dubbed, over the whole video."""
        v = self.library.data["videos"].get(vid, {})
        if not v.get("media"):  # not downloaded: nothing processed (and without opening its transcript)
            return {"asr": 0.0, "dub": 0.0}
        dur = v.get("duration") or 0
        tr = self.store.open(vid, v.get("title", ""))
        covered = sum(b - a for a, b in tr.covered)
        segs = [s for s in tr.segments if s.get("translation")]
        dubbed = sum(1 for s in segs if s.get("dub"))
        asr = min(1.0, covered / dur) if dur else 0.0
        dub = asr * (dubbed / len(segs)) if segs else 0.0
        return {"asr": round(asr, 3), "dub": round(dub if self.dubber and tr.translates else asr, 3)}

    def _vault(self, vid: str):
        return self.vaults.of(vid) if self.vaults else None

    def _url(self, vid: str, u: str) -> str:
        v = self._vault(vid)
        return v.url(u) if v else u

    def pending(self, vid: str) -> bool:
        j = self._job(vid)
        return bool(j and j["state"] in ("queued", "processing"))

    def busy(self, vid: str) -> bool:
        """Is it being downloaded or processed? (so it isn't moved to another library halfway)"""
        j = self._job(vid)
        return self.current == vid or bool(j and j.get("dl"))

    def public(self) -> dict:
        jobs = []
        for j in self.data["jobs"]:
            try:
                p = self.progress(j["id"])
            except Exception:
                p = {"asr": 0, "dub": 0}
            v = self._vault(j["id"])
            jobs.append({**j, **p, "watching": j["id"] == self.focus["vid"], "downloaded": self._has_media(j["id"]),
                         "lib": v.id if v else ""})
        return {"type": "queue", "paused": self.data["paused"], "current": self.current, "jobs": jobs, "careful": self.careful,
                "blocked_until": self.blocked_until if self.blocked_until > time.time() else 0}

    # ----------------------------------------------------------------- loop
    def _next(self):
        fv = self.focus["vid"]
        job = self._job(fv) if fv else None
        if job and job["state"] not in ("done", "error") and not self._away(fv):
            return job
        if self.data["paused"]:
            return None
        return next((j for j in self.data["jobs"] if j["state"] == "queued" and not j.get("held")
                     and not j.get("download_only") and self._has_media(j["id"]) and not self._away(j["id"])), None)

    def _away(self, vid: str) -> bool:
        """Is it being moved or deleted? It is picked up when that finishes: right now it has nowhere to save."""
        v = self._vault(vid)
        return bool(v and v.store.away(vid))

    def _has_media(self, vid: str) -> bool:
        return bool((self.library.data["videos"].get(vid) or {}).get("media"))

    # -------------------------------------------------------------- titles
    def kick_titles(self):
        """Newly imported videos: their titles are looked up now (without waiting for the next round)."""
        self._titles_wake.set()

    def _pending_titles(self, skip: set) -> list[tuple]:
        """(library, video) from YouTube still named by their id, across all libraries."""
        libs = [v.library for v in self.vaults.all()] if self.vaults else [self.library]
        return [(lib, vid) for lib in libs for vid, v in list(lib.data["videos"].items())
                if vid.startswith("yt_") and vid not in skip and v.get("title") == vid[3:] and not v.get("renamed")]

    def _titles_loop(self):
        """Title and channel of the videos imported with just their link.

        When importing thousands of links they appear instantly with their id; here they are filled in
        little by little (3 queries at a time, with pauses: thousands together are the burst that YouTube
        flags). Since it walks the library, what was left halfway (server closed,
        YouTube not responding) is resumed on reopening and retried every hour."""
        from concurrent.futures import ThreadPoolExecutor

        failed: dict[str, float] = {}  # video → when to retry
        pool = ThreadPoolExecutor(3)

        def one(vid):
            info = self.youtube.quick_info(vid[3:])
            time.sleep(0.3)
            return info

        while True:
            now = time.time()
            for vid in [v for v, t in failed.items() if t <= now]:
                failed.pop(vid)
            pending = self._pending_titles(set(failed))
            if not pending:
                self._titles_wake.wait(timeout=min([t - now for t in failed.values()] + [3600]))
                self._titles_wake.clear()
                continue
            for k in range(0, len(pending), 30):  # saved and notified every 30
                chunk = pending[k:k + 30]
                infos = pool.map(lambda p: one(p[1]), chunk)
                changes: dict = {}
                for (lib, vid), info in zip(chunk, infos):
                    if info.get("title") and info["title"] != vid[3:]:
                        changes.setdefault(lib, {})[vid] = {"title": info["title"], "channel": info.get("channel", "")}
                    else:
                        failed[vid] = time.time() + 3600
                for lib, ch in changes.items():
                    # only if it still has the id (it could have been downloaded or renamed meanwhile)
                    lib.set_fields({v: f for v, f in ch.items() if (lib.data["videos"].get(v) or {}).get("title") == v[3:]})
                if changes:
                    self.notify({"type": "library_changed"})

    # ------------------------------------------------------------- downloads
    def unblock(self):
        """New cookies: downloads go on without waiting for the pause to end."""
        with self._cond:
            self.blocked_until = 0.0
            self.careful = False  # new session: back to normal mode
            for j in self.data["jobs"]:
                j.pop("retry_at", None)
            self._cond.notify_all()
        self._broadcast()

    def _account(self):
        from . import ytsession

        return ytsession.get(self.youtube.cookies.parent)

    def _account_changed(self):
        from . import cookies

        self.notify(cookies.message(self.youtube.cookies))

    def _next_download(self):
        if time.time() < self.blocked_until:
            return None
        # with the queue stopped, nothing is downloaded either (except what is being watched)
        fv = self.focus["vid"]
        if self.data["paused"]:
            job = self._job(fv) if fv else None
            v = self.library.data["videos"].get(fv) or {} if fv else {}
            if job and job["state"] == "queued" and not self._away(fv) and not v.get("media") and v.get("source") in ("youtube", "link"):
                return job
            return None
        now = time.time()
        # few downloads ahead of what is processed (with thousands imported, the disk would
        # fill up); what is done first or asked to be opened is downloaded right away
        waiting, capped = 0, None
        shuffle = self.order() == "shuffle"
        pending = []
        for j in self.data["jobs"]:
            if j.get("retry_at", 0) > now or j.get("held") or self._away(j["id"]):
                continue
            if j.get("fetch_video"):  # «Download video»: doesn't count toward the limit (it doesn't wait for the GPU)
                if shuffle:
                    pending.append(j)
                elif capped is None:
                    capped = j
                continue
            if j["state"] != "queued":
                continue
            v = self.library.data["videos"].get(j["id"]) or {}
            if v.get("media"):
                waiting += 0 if j.get("download_only") else 1
            elif v.get("source") in ("youtube", "link"):
                if j.get("prio"):
                    return j
                if shuffle:
                    pending.append(j)
                elif capped is None and (waiting < MAX_DOWNLOADED_AHEAD or j.get("download_only")):
                    capped = j
        if shuffle and pending:
            # random: what is done first still goes first; of the rest, any one (so the downloads are varied)
            ok = [j for j in pending if waiting < MAX_DOWNLOADED_AHEAD or j.get("download_only") or j.get("fetch_video")]
            return random.choice(ok) if ok else None
        return capped

    def _download_loop(self):
        while True:
            with self._cond:
                while (job := self._next_download()) is None:
                    self._cond.wait(timeout=30)
            vid = job["id"]
            last = [0.0]

            def progress(stage, frac, title=None, stats=None, job=job):
                if self._stopped(job) or self._job(vid) is not job:
                    raise Stopped()  # yt-dlp leaves the .part and next time continues from there
                job["dl"] = {"stage": stage, "pct": round(frac * 100), **(stats or {})}
                v = self._vault(vid)
                events.emit("download.progress", v.id if v else None, video=vid, **job["dl"])
                if time.time() - last[0] > 1 or stage == "done":
                    last[0] = time.time()
                    self._broadcast()

            try:
                if self.session() == "account":  # connected account: renewed if a week has passed
                    try:
                        self._account().ensure_fresh(self._account_changed)
                    except OSError as e:  # not the video's fault: it is downloaded with the ones there are
                        print(f"[youtube] could not renew the session: {e}", flush=True)
                audio_only = bool(job.get("audio_only")) and not job.get("fetch_video")
                vault = self._vault(vid)  # downloaded into its library's folder
                if vault:
                    info = vault.download(vid, progress, self.session(), audio_only=audio_only, careful=self.careful)
                else:
                    info = self.youtube.fetch(vid[3:], progress, self.session(), audio_only=audio_only,
                                              careful=self.careful)
                self.library.set_field(vid, media=info["video"] or info["audio"], audio=info["audio"],
                                       audio_only=bool(info.get("audio_only")),
                                       **{k: info[k] for k in ("title", "duration", "thumb", "channel", "categories")
                                          if info.get(k)})
                job.pop("dl", None)
                job.pop("attempts", None)
                job.pop("retry_at", None)
                if job.pop("fetch_video", None):  # it already has the video: it stays in the state it had
                    job.pop("audio_only", None)
                elif job.get("download_only"):  # «Download only»: ready to watch or export the original
                    job["state"] = "downloaded"
                self._vid_event("video.downloaded", vid, audio_only=bool(info.get("audio_only")))
            except Exception as e:
                from .youtube import friendly_error, permanent_error

                job.pop("dl", None)
                msg = str(e)
                if isinstance(e, Stopped) or self._stopped(job) or self._job(vid) is not job:
                    print(f"[download] {vid}: stopped", flush=True)  # resumes when resumed
                elif "confirm you" in msg and "bot" in msg:
                    print(f"[download] {vid}: {e}", flush=True)
                    self.careful = True
                    # with the account connected, the session is renewed and it goes on without the pause
                    if self.session() == "account" and self._account().renew(self._account_changed):
                        job["retry_at"] = time.time() + random.uniform(*CAREFUL_GAP_S)
                    else:
                        # YouTube verification: all downloads wait; the video isn't left in error
                        self.blocked_until = time.time() + BLOCK_PAUSE_S
                        self.notify({"type": "yt_blocked", "until": self.blocked_until,
                                     "error": friendly_error(e, self.session()), "session": self.session(),
                                     "account": self._account().status()})
                        events.emit("youtube.blocked", until=self.blocked_until)
                else:
                    print(f"[download] {vid}: {e}", flush=True)
                    if "confirm your age" in msg and self.session() != "account":
                        self.notify({"type": "yt_need_account", "reason": "age",
                                     "account": self._account().status()})
                    job["attempts"] = job.get("attempts", 0) + 1
                    if job["attempts"] >= MAX_ATTEMPTS or permanent_error(e):
                        job.pop("fetch_video", None)
                        job.update(state="error", error=friendly_error(e, self.session()))
                        self._vid_event("video.error", vid, error=job["error"])
                    else:
                        job["retry_at"] = time.time() + RETRY_AFTER_S
            with self._cond:
                self._save()
                self._cond.notify_all()
            self._broadcast()
            self.notify({"type": "library_changed"})
            # gap between downloads (interrupted if it has to stop)
            with self._cond:
                self._cond.wait(timeout=random.uniform(*(CAREFUL_GAP_S if self.careful else DOWNLOAD_GAP_S)))

    def _loop(self):
        while True:
            with self._cond:
                while (job := self._next()) is None:
                    # one that is being moved doesn't notify when done: with something pending, it looks again
                    self._cond.wait(timeout=2 if any(j["state"] == "queued" for j in self.data["jobs"]) else None)
                job["state"] = "processing"
                self.current = job["id"]
                start = self.focus["t"] if self.focus["vid"] == job["id"] else 0.0
                self._save()
            self._broadcast()
            began = time.time()
            try:
                done = self._process(job["id"], start)
                if done:
                    self._audio = (None, None)  # finished: the decoded audio doesn't stay in memory
                if self._job(job["id"]) is job:
                    job["state"] = "done" if done else "queued"
                    if done:
                        job.pop("prio", None)
                        self._vid_event("video.processed", job["id"])
                        self.on_done(job["id"])
                        if not any(j["state"] in ("queued", "processing") for j in self.data["jobs"]):
                            events.emit("queue.finished")
            except Exception as e:
                
                diag.exception("queue.video")
                job.update(state="error", error=str(e)[:200])
                self._vid_event("video.error", job["id"], error=job["error"])
            with self._cond:
                self.current = None
                self._save()
                # safeguard: a job that is cut off instantly is not retried in a burst
                if self._job(job["id"]) is job and job["state"] == "queued" and time.time() - began < 0.5:
                    self._cond.wait(timeout=1.0)
            self._broadcast()

    def _interrupt(self, vid: str, span_start: float, pos: float) -> bool:
        """Should this job be left? (removed, paused, another video is watched or there was a jump)."""
        cur = self._job(vid)
        if cur is None:
            return True
        fv = self.focus["vid"]
        # a job with priority (already downloaded) goes ahead of the background one in progress;
        # what was advanced stays saved and resumes later
        if fv != vid and not cur.get("prio"):
            first = next((j for j in self.data["jobs"] if j["state"] == "queued" and self._has_media(j["id"])), None)
            if first and first.get("prio"):
                return True
        fj = self._job(fv) if fv else None
        # the video being watched goes first, only if it is missing something: if it is already
        # finished, yielding to it left this job starting and getting cut off endlessly
        if fv and fv != vid and fj and fj["state"] not in ("done", "error"):
            return True
        if (self.data["paused"] or cur.get("held")) and fv != vid:
            return True
        if fv == vid:
            t = self.focus["t"]
            if not self._ready_at(vid, t) and (t < span_start - 1 or t > pos + 2):
                return True  # jump to an unfinished part: resumes from there
        return False

    def _ready_at(self, vid: str, t: float) -> bool:
        """Is what is going to be heard at t ready? (recognized and with voice for the next 10 s)"""
        tr = self.store.open(vid)
        if not any(a - 0.5 <= t < b for a, b in tr.covered):
            return False
        return all(x.get("dub") or not x.get("translation") or not self.dubber or tr.transcribe_only
                   for x in tr.segments if t - 0.5 <= x["start"] < t + 10)

    def _media(self, vid: str) -> Path:
        v = self.library.data["videos"].get(vid) or {}
        src = v.get("audio") or v.get("media") or ""
        vault = self._vault(vid)
        if vault:
            f = vault.file(src)
            if f:
                return f
        if f := self._own_file(src):
            return f
        raise FileNotFoundError(i18n.t("the video has no copy on the server"))

    def video_file(self, vid: str) -> Path | None:
        """The file with picture of the video (None if only the audio was downloaded)."""
        v = self.library.data["videos"].get(vid) or {}
        src = v.get("media") or ""
        if v.get("audio_only") or not src or Path(src.split("?")[0]).suffix.lower() in AUDIO_EXT:
            return None
        vault = self._vault(vid)
        f = vault.file(src) if vault else None
        if f and f.exists():
            return f
        f = self._own_file(src)
        return f if f and f.exists() else None

    def _own_file(self, src: str) -> Path | None:
        """The file of a /media/… path in Main's folder."""
        for prefix, folder in (("/media/yt/", "youtube"), ("/media/lib/", "library")):
            if src.startswith(prefix):
                return jsonio.inside(self.root / folder, src.rsplit("/", 1)[-1].split("?")[0])
        return None

    def _load_audio(self, vid: str) -> np.ndarray:
        if self._audio[0] != vid:
            self._audio = (vid, decode_audio(self._media(vid)))
        return self._audio[1]

    def _process(self, vid: str, start: float) -> bool:
        print(f"[queue] {vid} from {start:.0f}s", flush=True)
        audio = self._load_audio(vid)
        dur = len(audio) / SR
        title = (self.library.data["videos"].get(vid) or {}).get("title", "")
        if dur and not (self.library.data["videos"].get(vid) or {}).get("duration"):
            self.library.set_field(vid, duration=round(dur, 2))
        tr = self.store.open(vid, title)
        vault = self._vault(vid)
        if tr.detecting:
            self._detect(vid, tr, audio)
        elif tr.lang_unconfirmed:
            self._verify_lang(vid, tr, audio)
        if tr.translates:
            self.translator.prepare(tr.lang)  # the first time in this language: downloaded here, not on the GPU
            if self.screen:  # with the language already decided: the on-screen text is read meanwhile
                self.screen.request(vid)
        # of the video's language, with its glossary
        tx = partial(self.translator.translate, glossary=vault.glossary if vault else None, src=tr.lang)
        mt_name = self.translator.name_for(tr.lang)
        # the title guides Whisper with proper names (those added in bulk only have it in the library)
        lib = vault.library if vault else self.library
        hint = tr.data.get("name") or (lib.data["videos"].get(vid) or {}).get("title") or ""
        st = StreamingTranscriber(self.asr, language=tr.lang, hint=hint)
        # transcribe only (the person chose it or it is already in Spanish): no translation, people or voice
        dubber = self.dubber if tr.translates else None
        key = (tr.lang, tr.mode, tr.run, tr.target)

        def moved() -> bool:
            # language, mode or target changed, or transcribing again was requested: this job's work is no longer valid
            # nor if the video was moved or deleted: it isn't saved anywhere anymore
            return tr.deleted or (tr.lang, tr.mode, tr.run, tr.target) != key

        def stop(span_start: float, pos: float) -> bool:
            return moved() or self._interrupt(vid, span_start, pos)
        dubs = []
        inflight: set[int] = set()  # sentences with voice on the way
        voice_end = [start]  # end of the last sentence with voice of this job
        step = int(CHUNK_S * SR)

        def needs_dub(seg) -> bool:
            if not dubber or seg["id"] in inflight:
                return False
            d = seg.get("dub")
            return not (d and d.get("text") == seg.get("translation") and d.get("engine") == self.dubber.tts.engine
                        and d.get("voice") == seg.get("speaker"))

        def complete(lo: float, hi: float) -> bool:
            """Sentences already recognized in [lo, hi) that lack translation or voice
            (from processing that was cut off): they are completed in order. False if the job
            has to be left."""
            todo = [x for x in tr.segments if lo - 0.5 <= x["start"] < hi
                    and ((tr.translates and not x.get("translation")) or needs_dub(x))]
            if todo:
                print(f"[queue] filling {lo:.0f}-{hi:.0f}s: {len(todo)} sentences", flush=True)
            for seg in sorted((x for x in tr.segments if lo - 0.5 <= x["start"] < hi), key=lambda x: x["start"]):
                if stop(lo, seg["start"]):
                    return False  # jumped to another part: resumes from there
                if not seg.get("translation") and tr.translates:
                    es = self.gpu.submit(self._turn(vid), ("mt",), tx, seg["text"]).result()
                    tr.set_translation(seg["id"], es, mt_name, key[3])  # if you wrote it by hand meanwhile, yours stays
                    if not seg.get("translation"):
                        continue  # the sentence no longer exists (redone while it was being translated)
                    self._bg(vid, {"type": "translations", "items": [{"id": seg["id"], "translation": seg["translation"]}]})
                if needs_dub(seg):
                    while sum(not f.done() for f in dubs) > MAX_PENDING_DUBS:
                        time.sleep(0.1)
                        if stop(lo, seg["start"]):
                            return False
                    dubs.append(self._dub(tr, vid, seg, seg.get("orig_db"), inflight, voice_end))
            return True

        def handle(events):
            if moved():
                return
            for ev in events:
                if not isinstance(ev, Segment):
                    continue
                es = self.gpu.submit(self._turn(vid), ("mt",), tx, ev.text).result() if tr.translates else None
                if moved():  # changed while translating: neither the sentence nor its stretch is valid
                    return
                seg, removed = tr.add_segment(ev.start, ev.end, ev.text, es, mt_name)
                if seg is None:  # there is a hand-corrected sentence there
                    continue
                fixed = []
                if dubber:
                    seg["speaker"] = self.dubber.identify(tr, seg, ev.audio)
                    fixed = self.dubber.relabel(tr)
                    dubs.append(self._dub(tr, vid, seg, self.dubber.loudness(ev.audio), inflight, voice_end))
                    for s in fixed:
                        dubs.append(self._dub(tr, vid, s, s.get("orig_db"), inflight, voice_end))
                        self._bg(vid, {"type": "speaker", "id": s["id"], "speaker": s["speaker"]})
                self._bg(vid, {"type": "segment", "segment": seg, "removed": removed})
                if removed and tr.comments:  # the ones of the replaced sentences moved to the new one
                    self.notify({"type": "comments", "video": vid, "comments": tr.comments})
            if st.final_t > st.start_t:
                tr.add_covered(st.start_t, st.final_t)
                self._bg(vid, {"type": "covered", "ranges": tr.covered})
            tr.save()

        def drop_pending():
            # on jumping or leaving the job: the voices ordered that haven't started yet are
            # canceled (otherwise the voice of what is about to be heard waits behind them)
            for f in dubs:
                f.cancel()
            inflight.clear()

        def end_span(abort=False):
            if st._started:
                fn = st.abort if abort else st.flush
                handle(self.gpu.submit(self._turn(vid), ("asr",), fn).result())
            st.reset(0.0)

        # first from `start` to the end; then what was left before `start`
        for lo, hi in ((start, dur), (0.0, start)):
            pos, span_start = lo, lo
            while pos < hi - 0.05:
                if stop(span_start, pos):
                    end_span(abort=True)
                    drop_pending()
                    return False
                span = next(((a, b) for a, b in tr.covered if a - 0.05 <= pos < b - 0.25), None)
                if span:  # already recognized (earlier, or by another tab): complete what is missing and go on
                    end_span()
                    if not complete(pos, span[1]):
                        drop_pending()
                        return False
                    pos = span_start = span[1]
                    continue
                # the voice trails recognition: don't let it get far away (neither in
                # number of pending sentences nor in video time)
                while (sum(not f.done() for f in dubs) > MAX_PENDING_DUBS
                       or (inflight and pos - voice_end[0] > MAX_AHEAD_OF_VOICE_S)):
                    time.sleep(0.1)
                    if stop(span_start, pos):
                        end_span(abort=True)
                        drop_pending()
                        return False
                # never beyond the next already recognized stretch (nor the end of this pass):
                # transcribing again a piece of something done would replace it with a cut sentence
                lim = min([hi] + [ca for ca, _ in tr.covered if ca > pos + 0.05])
                a = int(pos * SR)
                b = min(a + step, int(lim * SR))
                st.feed(pos, audio[a:b])
                pos = min(lim, b / SR)
                if st.ready():
                    handle(self.gpu.submit(self._turn(vid), ("asr",), st.step).result())
                self.res.touch()
                if time.time() - self._last_note > 2:
                    self._last_note = time.time()
                    self._broadcast()
            end_span()
        for f in dubs:  # wait for the pending voice
            if not f.cancelled():
                f.result()
        covered = sum(b - a for a, b in tr.covered)
        done = covered >= dur - 2 and not moved()  # if it changed while waiting for the last voice, it has to be redone
        if done:
            self._settle(vid, tr)
        return done

    def _settle(self, vid: str, tr):
        """It finished being transcribed again: the comments go to its new sentences, and the voices of the sentences
        that no longer exist are deleted (a one-hour interview leaves ~200 MB)."""
        placed = tr.settle()
        if placed:
            self.notify({"type": "comments", "video": vid, "comments": tr.comments})
        last = tr.data.pop("old_audio", None)
        if placed or last is not None:
            tr.save()
        if last is None:
            return
        for f in (tr.path.parent.parent / "audio" / vid).glob("*.wav"):
            n = f.name.split(".")[0]
            if n.isdigit() and int(n) <= last:
                try:
                    f.unlink()
                except OSError:  # playing in a tab: left for the next cleanup
                    pass

    def _language(self, audio: np.ndarray) -> tuple[str, float]:
        """Language of the whole file: speech from several points (not only the start, which may be
        music or a waiting room), by vote. ~250 ms per point (tools/lab/langs_asr.py)."""
        def run():
            return vote_language([self.asr.detect_probs(s) for s in speech_samples(audio)])
        return self.gpu.submit(self.res.run, ("asr",), run).result()

    def _detect(self, vid: str, tr, audio: np.ndarray):
        """Language of a video that has none (the full audio is already decoded)."""
        code, prob = self._language(audio)
        print(f"[queue] {vid}: detected language {code} ({prob:.2f})", flush=True)
        if tr.set_detected(code, self.own_lang()):
            tr.save()
        self.lang_changed(vid, tr)

    def _verify_lang(self, vid: str, tr, audio: np.ndarray):
        """The language was decided live from a few seconds (a recording, a video watched
        before being processed): it is confirmed with the whole file. If it was another, what was recognized is
        redone in the right one (Whisper with the wrong language translates instead of transcribing)."""
        code, prob = self._language(audio)
        if code != tr.lang and prob >= 0.5 and tr.redetect(code):
            print(f"[queue] {vid}: the language was {code} ({prob:.2f}), not {tr.data.get('lang')}: starting over", flush=True)
            own = self.own_lang()
            if code == own and "mode" not in tr.data:
                tr.data.update(mode="transcribe", mode_auto=True)
            tr.save()
            self.lang_changed(vid, tr, reset=True)
        else:
            tr.redetect(tr.lang)  # confirmed: not checked again
            tr.save()

    def lang_changed(self, vid: str, tr, reset: bool = False):
        """New language or mode of a video: to the library and to the tabs that have it open.
        reset: what was recognized was deleted (it was another language) and the tabs empty their transcript."""
        vault = self._vault(vid)
        lib = vault.library if vault else self.library
        if vid in lib.data["videos"]:
            lib.set_field(vid, lang=tr.lang, mode=tr.mode)
        self._bg(vid, {"type": "lang", "lang": tr.lang, "mode": tr.mode, "translates": tr.translates,
                       **({"reset": True} if reset else {})})
        self.notify({"type": "library_changed"})

    def _turn(self, vid: str):
        """How a queued video uses the GPU: with the rests Performance asks for, except the one being watched."""
        return self.res.run if self.focus["vid"] == vid else self.res.run_queued

    def _dub(self, tr, vid, seg, orig_db, inflight: set, voice_end: list | None = None):
        if orig_db is not None:
            seg["orig_db"] = round(orig_db, 1)
        inflight.add(seg["id"])

        def job():
            t0 = time.perf_counter()
            try:
                info = self._turn(vid)(("tts",), self.dubber.synthesize, tr, seg, seg.get("orig_db"))
            except Exception as e:  # a sentence that fails doesn't bring down the video: no voice, it is retried
                print(f"[queue] voice {seg['start']:.0f}s failed: {e}", flush=True)
                return
            finally:
                inflight.discard(seg["id"])
            if time.perf_counter() - t0 > 5:  # warning only if something is slow (e.g. overflowing GPU)
                print(f"[queue] voice {seg['start']:.0f}s took {time.perf_counter() - t0:.1f}s", flush=True)
            if info:
                seg["dub"] = info
                tr.save()
                if voice_end is not None:
                    voice_end[0] = max(voice_end[0], seg["end"])
                self._bg(vid, {"type": "dub", "id": seg["id"], "speaker": seg.get("speaker"),
                               "url": self._url(vid, "/audio/" + info["file"]) + f"?v={int(time.time() * 1000)}",
                               "dur": info["dur"], "live": False})

        return self.tts_exec.submit(job)

    def _bg(self, vid, msg):
        self.notify({"type": "bg", "video": vid, "msg": msg})

    def _save(self):
        jsonio.write_json(self.path, self.data)

    def _broadcast(self):
        try:
            msg = self.public()
            # what finished leaves the queue in this same notice: `done` tells the page what finished
            # and how (to notify), and it is no longer in `jobs`
            if any(finished(j) for j in msg["jobs"]):
                with self._cond:
                    gone = {j["id"]: j["state"] for j in self.data["jobs"] if finished(j)}
                    self.data["jobs"] = [j for j in self.data["jobs"] if j["id"] not in gone]
                    self._save()
                libs = {j["id"]: j["lib"] for j in msg["jobs"]}
                msg["done"] = [{"id": vid, "state": st, "lib": libs.get(vid, "")} for vid, st in gone.items()]
                msg["jobs"] = [j for j in msg["jobs"] if j["id"] not in gone]
            self.notify(msg)
        except Exception:
            return
        # summary for the webhooks (coalesced: it arrives every few seconds)
        counts: dict = {}
        for j in msg["jobs"]:
            k = "downloading" if j.get("dl") else j["state"]
            counts[k] = counts.get(k, 0) + 1
        events.emit("queue.changed", paused=msg["paused"], current=msg["current"], counts=counts,
                    total=len(msg["jobs"]), blocked_until=msg["blocked_until"])
