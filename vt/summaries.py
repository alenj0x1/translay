"""Summary queue: summarizes videos one at a time, in the background (vt/summarize.py).

It is requested from the view («Summarize»), the API or when exporting the summary; with the preference
«Summarize when processing» on automatic, each video the queue finishes goes in on its own.

The model is the one in Settings › Summary or, on automatic, the one the computer recommends
(`summarize.recommend`). It runs on the GPU if it fits there; if at that moment there is no free
memory, it takes it for itself (`Resources.exclusive`) and gives back the other models when done.
If it doesn't fit on the GPU, it runs on the CPU with half the threads. The first time it is
downloaded, with its progress.

State of each video: «queued», «downloading», «summarizing» or «error», with `pct`.
"""

import threading
import time

from . import events, hardware, i18n, modelset, summarize
from . import diag


def reason(e: Exception) -> str:
    s = str(e)
    if "out of memory" in s.lower() or "CUDA failed" in s:
        return i18n.t("Not enough memory for the summary model. Pick a lighter one in Settings.")
    if "Connection" in type(e).__name__ or "HTTP" in s or "resolve" in s.lower():
        return i18n.t("Couldn’t download the summary model. Check your internet connection.")
    return i18n.t("Couldn’t summarize this video.")


class Summaries:
    def __init__(self, store, library, res, prefs, notify, hw=lambda: {}, limits=lambda: {},
                 device: str = "cuda", vaults=None, threads: int = 0):
        self.store, self.library, self.res, self.prefs, self.notify = store, library, res, prefs, notify
        self.hw, self.limits, self.device, self.vaults, self.threads = hw, limits, device, vaults, threads
        self.jobs: dict[str, dict] = {}  # video → {state, pct, error}
        self._order: list[str] = []
        self._cond = threading.Condition()
        self._model: summarize.Summarizer | None = None
        threading.Thread(target=self._loop, daemon=True, name="summaries").start()

    # ------------------------------------------------------------------ API
    def model_key(self) -> str:
        key = self.prefs.values.get("summary_model", "auto")
        return key if key in summarize.MODELS else summarize.recommend(self.hw(), self.limits())

    def request(self, vid: str, force: bool = False) -> bool:
        """Puts a video in the summary queue. force: redo it even if it already has one."""
        tr = self.store.open(vid)
        if not tr.segments:
            return False
        if tr.data.get("summary") and not force:
            return False
        with self._cond:
            if vid in self.jobs and self.jobs[vid]["state"] != "error":
                return True
            self.jobs[vid] = {"state": "queued", "pct": 0, "error": "", "force": force}
            self._order.append(vid)
            self._cond.notify_all()
        self._send(vid)
        return True

    def auto(self, vid: str):
        """A video finished processing: with automatic summaries, it enters the queue."""
        if self.prefs.values.get("summary_mode") == "auto":
            try:
                self.request(vid)
            except ValueError:
                pass

    def cancel(self, vid: str):
        with self._cond:
            j = self.jobs.get(vid)
            if j and j["state"] in ("queued", "downloading", "summarizing"):
                j["cancel"] = True
                if vid in self._order:
                    self._order.remove(vid)
                    self.jobs.pop(vid, None)
        self._send(vid)

    def state(self, vid: str) -> dict | None:
        j = self.jobs.get(vid)
        return {k: j[k] for k in ("state", "pct", "error")} if j else None

    def error(self, vid: str) -> str:
        j = self.jobs.get(vid)
        return j["error"] if j and j["state"] == "error" else ""

    # ---------------------------------------------------------------- loop
    def _send(self, vid: str, summary: dict | None = None):
        msg = {"type": "summary_state", "state": self.state(vid)}
        if summary is not None:
            msg = {"type": "summary", "summary": summary, "state": None}
        self.notify({"type": "bg", "video": vid, "msg": msg})

    def _loop(self):
        while True:
            with self._cond:
                while not self._order:
                    # nothing to summarize: the model doesn't keep memory occupied for more than a minute
                    if not self._cond.wait(timeout=60 if self._model else None) and self._model and not self._order:
                        self._model.unload()
                        self._model = None
                vid = self._order.pop(0)
                job = self.jobs.get(vid)
            if job is None:
                continue
            try:
                self._run(vid, job)
            except Exception as e:  # noqa: BLE001
                
                diag.exception("summary")
                job.update(state="error", error=reason(e))
                self._send(vid)
                events.emit("summary.error", self._vault(vid), video=vid, error=job["error"])

    def _vault(self, vid):
        v = self.vaults.of(vid) if self.vaults else None
        return v.id if v else None

    def _run_agent(self, vid: str, job: dict):
        """The complete summary (vt/digest.py) with the agent's model: GPU, integrated graphics or CPU."""
        v = self.library.data["videos"].get(vid) or {}
        job.update(state="summarizing", pct=0)
        self._send(vid)

        def progress(done, total):
            job["pct"] = int(done * 100 / total)
            self._send(vid)
        result = self.agent.summarize(vid, progress, cancelled=lambda: job.get("cancel", False))
        if result is None or job.get("cancel"):
            self.jobs.pop(vid, None)
            self._send(vid)
            return
        tr = self.store.open(vid)
        with tr._lock:
            tr.data["summary"] = result
        tr.save()
        self.jobs.pop(vid, None)
        self.library.set_field(vid, summarized=True)
        self._send(vid, summary=result)
        events.emit("summary.ready", self._vault(vid), video=vid, title=v.get("title") or "",
                    points=len(result["points"]), model=result["model"])

    def _summarizer(self) -> summarize.Summarizer:
        key = self.model_key()
        m = summarize.MODELS[key]
        gpu = (self.hw().get("gpu") or {}) if self.device == "cuda" else {}
        device = "cuda" if (gpu.get("vram_total_mb") or 0) >= m.vram_mb + summarize.MARGIN_MB else "cpu"
        if self._model is None or self._model.key != key or self._model.device != device:
            if self._model is not None:
                self._model.unload()
            self._model = summarize.Summarizer(key, device, threads=self.threads)
        return self._model

    def _download(self, s: summarize.Summarizer, vid: str, job: dict):
        """The first time: the model is downloaded with its progress (the folder size)."""
        if s.model_dir(download=False) is not None:
            return
        job.update(state="downloading", pct=0)
        self._send(vid)
        repo, total = s.model.repo, modelset.size(s.model.repo)
        done = threading.Event()

        def watch():
            while not done.wait(1):
                job["pct"] = min(99, int(modelset._dir_size(modelset.path(repo)) * 100 / total))
                self._send(vid)
        threading.Thread(target=watch, daemon=True).start()
        try:
            s.model_dir(download=True)
        finally:
            done.set()

    def _run(self, vid: str, job: dict):
        if getattr(self, "agent", None) is not None:
            return self._run_agent(vid, job)
        s = self._summarizer()
        self._download(s, vid, job)
        tr = self.store.open(vid)
        v = self.library.data["videos"].get(vid) or {}
        job.update(state="summarizing", pct=0)
        self._send(vid)
        segments = [dict(x) for x in tr.segments]

        def progress(done, total):
            job["pct"] = int(done * 100 / total)
            self._send(vid)

        def work():
            return s.summarize(segments, tr.lang or "en", v.get("title") or "", progress,
                               cancelled=lambda: job.get("cancel", False))

        if s.device == "cuda":
            from .fit import _vram_free

            # you asked for it: wait up to 2 minutes for another program to release the graphics card
            result = self.res.exclusive(s.model.vram_mb + summarize.MARGIN_MB, _vram_free, work, release=s.unload,
                                        wait_s=120)
        else:
            result = work()
        if result is None or job.get("cancel"):
            self.jobs.pop(vid, None)
            self._send(vid)
            return
        with tr._lock:
            tr.data["summary"] = result
        tr.save()
        self.jobs.pop(vid, None)
        self.library.set_field(vid, summarized=True)  # the export dialog knows it without opening each video
        self._send(vid, summary=result)
        events.emit("summary.ready", self._vault(vid), video=vid, title=v.get("title") or "",
                    points=len(result["points"]), model=result["model"])
