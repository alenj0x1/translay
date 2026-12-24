"""Idle mode: the models occupy the GPU only while a video is being processed.

Every use of a model goes through `Resources.use(...)`: if it was asleep it
wakes up (loads) and is marked as busy. A thread watches for inactivity:

  unused for `idle_s`  →  Whisper and the translator move to RAM (back in
                          ~1 s) and so does the voice model (~1 s).
  unused for `deep_s`  →  (2 min) the voice process is closed: on the GPU only the
                          server's minimal context remains (~110 MB).

Measured on an RTX 4060: Whisper + translator 2.7 GB → 0.1 GB idle; voice
2.1 GB → 0.85 GB (RAM) → 0 GB (process closed).

With unified memory (DGX Spark) «moving to RAM» frees nothing: the server
uses `idle_s = deep_s` and goes straight to sleep when closing the voice.
"""

import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext


# what the GPU leaves free for Windows (drawing the windows, the browser) when a model takes it for itself
DESKTOP_MB = 768
# what each model occupies when loaded on the GPU (approx., with its peak while computing)
LOAD_MB = {"asr": 1800, "mt": 700, "tts": 2800}
ROOM_WAIT_S = 30


class FairLock:
    """Lock in order of arrival (Python's doesn't guarantee turns): recognition
    requests the GPU as soon as it releases it and left the voice waiting
    (one sentence took as long as 75 s)."""

    def __init__(self):
        self._cond = threading.Condition()
        self._next = 0
        self._serving = 0

    def __enter__(self):
        with self._cond:
            ticket = self._next
            self._next += 1
            while ticket != self._serving:
                self._cond.wait()

    def __exit__(self, *exc):
        with self._cond:
            self._serving += 1
            self._cond.notify_all()

    def waiting(self) -> int:
        """How many are waiting their turn (not counting the holder)."""
        with self._cond:
            return max(0, self._next - self._serving - 1)


class Turn(ThreadPoolExecutor):
    """The GPU thread or the voice one: one job at a time. What the person asks for (`Resources.run`) counts as
    waiting from the moment it joins the line: if the queue is resting on this same thread, it stops resting and serves it."""

    def __init__(self, name: str):
        super().__init__(max_workers=1, thread_name_prefix=name)
        self.res: "Resources | None" = None

    def submit(self, fn, /, *args, **kw):
        res = self.res
        if res is None or fn != res.run:
            return super().submit(fn, *args, **kw)
        res.expect(1)
        try:
            job = super().submit(fn, *args, **kw)
        except BaseException:
            res.expect(-1)
            raise
        job.add_done_callback(lambda _: res.expect(-1))
        return job


class Resources:
    def __init__(self, asr, translator, tts=None, idle_s: float = 45, deep_s: float = 120, on_change=None):
        self.asr = asr
        self.translator = translator
        self.tts = tts
        self.idle_s = idle_s
        self.deep_s = deep_s
        self.on_change = on_change or (lambda state: None)
        self._lock = threading.RLock()
        self._busy = 0
        self._last = time.monotonic()
        self.state = "idle"  # «idle» | «loading» | «active»
        self._loaded = {"asr": False, "mt": False, "tts": False}
        self._part_locks = {p: threading.Lock() for p in self._loaded}
        self._compute = FairLock()  # one GPU computation at a time, in order of arrival
        self._shared = threading.Event()  # unset: the summary has the GPU (exclusive) and nothing gets loaded
        self._shared.set()
        self._loading_wait = 0  # how many are waiting to load a model while someone has the GPU for itself
        # VRAM safety net: before loading a model, if the free memory isn't enough for it plus DESKTOP_MB for
        # Windows, the agent is asked to release its own (vt/app.py connects gpu_free and make_room). Without this, the
        # chatting agent and the voice together could exceed the 8 GB and freeze the PC.
        self.gpu_free = None
        self.make_room = lambda force=False: False
        # the card's clock while computing: vt/app.py holds it on a dedicated NVIDIA (vt/gpuclock.py)
        self.clock = nullcontext
        self.rest = lambda: 0.0  # and how long the queue rests per second worked (gpuclock.rest)
        self._waiting = 0  # the person's requests (run) waiting for the GPU: with one, the queue doesn't rest
        # latest computations (part, seconds, moment): Performance shows if something is slow (vt/perf.py)
        self.recent: deque = deque(maxlen=200)
        threading.Thread(target=self._watch, daemon=True).start()

    # ------------------------------------------------------------------ use
    @contextmanager
    def use(self, *parts: str):
        """`with res.use("asr"):` guarantees the model is loaded during the block."""
        with self._lock:
            self._busy += 1
            self._last = time.monotonic()
        try:
            self._wake(parts)
            yield
        finally:
            with self._lock:
                self._busy -= 1
                self._last = time.monotonic()

    def expect(self, n: int):
        """The person is waiting (1) or no longer (-1) for something from the GPU: meanwhile, the queue doesn't rest."""
        with self._lock:
            self._waiting += n

    def run_queued(self, parts: tuple, fn, *args):
        """Like `run`, for what nobody is waiting for (the queue, the final pass): after computing it leaves the GPU
        still for as long as `rest` asks, without releasing the turn, unless the person needs the GPU."""
        return self._run(parts, fn, args, rest=True)

    def run(self, parts: tuple, fn, *args):
        """Runs `fn(*args)` with those models loaded (for run_in_executor).

        Computations take turns: in 8 GB, the recognition memory peak
        added to the voice one spilled the GPU into shared memory (each step went
        from 0.3 s to tens of seconds). The GPU already works at ~97%: taking turns doesn't
        cost it speed. The clock is held (self.clock): with short batches and turns, the driver doesn't take them as load."""
        return self._run(parts, fn, args)

    def _run(self, parts, fn, args, rest: bool = False):
        with self.clock(), self.use(*parts):
            if not rest:
                self.expect(1)
            with self._compute:
                if not rest:
                    self.expect(-1)
                t = time.perf_counter()
                try:
                    return fn(*args)
                finally:
                    took = time.perf_counter() - t
                    self.recent.append((parts[0] if parts else "", took, time.time()))
                    end = time.perf_counter() + (min(10.0, took * self.rest()) if rest else 0)
                    while time.perf_counter() < end and not self._waiting:
                        time.sleep(0.02)

    def exclusive(self, need_mb: int, free_mb, fn, release=None, cancelled=lambda: False, wait_s: float = 20):
        """Runs `fn()` with the GPU for itself (the summary, vt/summaries.py): nothing else computes in
        the meantime. If there aren't `need_mb` free (`free_mb()`), it puts the loaded models to sleep and loads
        them again when done: the summary doesn't fit next to the voice in 8 GB, and if it doesn't fit, the GPU spills
        into shared memory (what was measured in tools/lab/summary.py went from 33 s to minutes per stretch).
        `release()` releases its own model when done, always: if it stayed loaded (there was room at the start), the
        voice was loaded next to it, VRAM went over 8 GB, the driver spilled into shared memory and Windows was
        left without graphics to draw the windows (the PC frozen, only the cursor moved).
        It always leaves DESKTOP_MB free for Windows, and if even putting the others to sleep there is no room (another
        program occupies the graphics card), it waits up to wait_s and returns None without loading anything."""
        need_mb += DESKTOP_MB

        def short() -> bool:  # without data from nvidia-smi (None) it is taken as lack of room: the others are put to sleep
            f = free_mb()
            return f is None or f < need_mb

        with self.use():
            self.expect(1)
            with self._compute:
                self.expect(-1)
                was: list[str] = []
                self._shared.clear()
                try:  # whatever happens (a voice that crashes when put to sleep), the GPU is shared again on exit
                    # a model that already started loading (passed _shared.wait before the clear) finishes before measuring
                    for lk in self._part_locks.values():
                        lk.acquire()
                    try:
                        if short():
                            was = [p for p, on in self._loaded.items() if on]
                            if "asr" in was:
                                self.asr.unload()
                            if "mt" in was:
                                self.translator.unload()
                            if "tts" in was and self.tts:
                                self.tts.offload()
                            self._loaded = {p: False for p in self._loaded}
                    finally:
                        for lk in self._part_locks.values():
                            lk.release()
                    if short() and self.tts:
                        # the sleeping voice keeps its CUDA context (~900 MB): if that is what's missing, the process
                        # is closed (the next use opens it again)
                        self.tts.offload(deep=True)
                    t0 = time.monotonic()
                    while (f := free_mb()) is not None and f < need_mb:
                        # another program occupies the graphics card: never load beyond what there is. Wait briefly (the
                        # time the driver takes to free it): the caller retries later without holding up the queue
                        if cancelled() or time.monotonic() - t0 > wait_s:
                            return None
                        time.sleep(1)
                    t = time.perf_counter()
                    try:
                        return fn()
                    finally:
                        self.recent.append(("sum", time.perf_counter() - t, time.time()))
                        if release:
                            release()
                finally:
                    self._shared.set()
                    if was:  # whoever had them loaded waits for them this way
                        self._wake(was)

    def contended(self) -> bool:
        """Is anyone waiting for the GPU? (a computation in the FairLock line or a model that can't be loaded while
        another has it for itself). Whoever has it for itself releases it on finishing what it is doing (Fitter._ask)."""
        return self._compute.waiting() > 0 or self._loading_wait > 0

    def info(self) -> dict:
        return {"state": self.state, "busy": self._busy, "idle_s": round(time.monotonic() - self._last, 1),
                "loaded": dict(self._loaded)}

    def touch(self):
        """Activity without a model (e.g. audio arriving): postpones idle mode."""
        self._last = time.monotonic()

    def _room(self, part: str):
        if self.gpu_free is None or part == "tts" and not self.tts:
            return
        need = LOAD_MB.get(part, 0) + DESKTOP_MB
        try:
            if self.gpu_free() >= need:
                return
            # the driver frees a closed process's memory (the agent's model, the voice) with some delay:
            # loading right away put both together for an instant (the watcher saw 154 MB free). If the agent is
            # answering, it is asked again; past half the wait its answer is cut off: what is
            # lost is an answer, not Windows' graphics
            t0 = time.monotonic()
            while self.gpu_free() < need and time.monotonic() - t0 < ROOM_WAIT_S:
                self.make_room(force=time.monotonic() - t0 > ROOM_WAIT_S / 2)
                time.sleep(0.5)
            if self.gpu_free() < need:
                print(f"[resources] {part}: loading with {self.gpu_free()} MB free (another program is using the graphics card)",
                      flush=True)
        except Exception:
            pass  # without nvidia-smi: loaded as usual

    def _wake(self, parts):
        if any(not self._loaded[p] for p in parts):
            self._wait_shared()  # the summary has the GPU: load when it releases it
        # one lock per model: loading the voice (~20 s the first time) doesn't hold up Whisper
        for p in parts:
            with self._part_locks[p]:
                while not self._loaded[p] and not self._shared.is_set():
                    # the summary took the GPU between the wait above and this lock: wait for it to release it
                    self._part_locks[p].release()
                    try:
                        self._wait_shared()
                    finally:
                        self._part_locks[p].acquire()
                if self._loaded[p]:
                    continue
                before = self.state
                self._set("loading")
                self._room(p)
                try:
                    if p == "asr":
                        self.asr.load()
                    elif p == "mt":
                        self.translator.load()
                    elif p == "tts" and self.tts:
                        self.tts.onload()
                except Exception:
                    self._set(before if before != "loading" else "idle")  # doesn't stay «loading» forever
                    raise
                self._loaded[p] = True
        if all(self._loaded[p] for p in parts):
            self._set("active")

    def _wait_shared(self):
        if self._shared.is_set():
            return
        with self._lock:
            self._loading_wait += 1
        try:
            self._shared.wait()
        finally:
            with self._lock:
                self._loading_wait -= 1

    # ---------------------------------------------------------------- idle
    def sleep(self, deep: bool = False):
        for lk in self._part_locks.values():
            lk.acquire()
        try:
            with self._lock:
                if self._busy:
                    return
            if self._loaded["asr"]:
                self.asr.unload()
            if self._loaded["mt"]:
                self.translator.unload()
            if self.tts and (self._loaded["tts"] or deep):
                self.tts.offload(deep=deep)
            self._loaded = {"asr": False, "mt": False, "tts": False}
            self._set("idle")
        finally:
            for lk in self._part_locks.values():
                lk.release()

    def _watch(self):
        deep_done = True
        while True:
            time.sleep(2)
            idle = time.monotonic() - self._last
            if self._busy:
                deep_done = False
                continue
            try:  # an error putting a model to sleep can't kill the watcher (they would never sleep again)
                if any(self._loaded.values()) and idle > self.idle_s:
                    self.sleep()
                if not deep_done and idle > self.deep_s:
                    self.sleep(deep=True)
                    deep_done = True
            except Exception as e:  # noqa: BLE001
                print(f"[resources] idle: {e}", flush=True)
                self._loaded = {"asr": False, "mt": False, "tts": False}

    def _set(self, state: str):
        if state != self.state:
            print(f"[resources] {self.state} → {state}", flush=True)
            self.state = state
            try:
                self.on_change(state)
            except Exception:
                pass
