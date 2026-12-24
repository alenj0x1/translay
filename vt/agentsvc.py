"""The agent inside the app: pick the engine and the model for the machine, keep it loaded while
it's in use, and chat about each video (vt/agent.py builds what it reads; vt/llm.py runs the model).

Plan by machine (PLANS, measured in tools/lab/agent.py):
  gpu    NVIDIA with free VRAM: Vulkan build (light, performs like CUDA) and the whole video
  igpu   integrated Intel or AMD graphics over Vulkan: medium model, whole video up to ~10,000 tokens
  cpu    no GPU: small model according to the RAM, the video in chunks
If the NVIDIA card is busy (dubbing a video, no free VRAM), it uses the integrated one or the CPU.

One question at a time. The model stays loaded while it's in use (so the second question about the same
video reuses what was already read: it answers in tenths of a second) and closes after IDLE_S without questions.

Each video's conversation is saved in transcripts/<video>.agent.json.
Messages to the tabs (the video's bg): agent_state {state, pct, detail} · agent_delta {id, text} ·
agent_done {id, text, stats, stopped, cont} · agent_error {id, error}.
Stop (agent_stop) keeps what was written so far; «Continue» (agent_continue) carries on that same answer.
"""

from __future__ import annotations

import json
import queue
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path

from . import agent, gpuclock, hardware, i18n, jsonio, langs, llm
from . import diag

IDLE_S = 300
FIT_PLANS = ("gpu-big", "gpu")  # the ones that shorten translations for timed dubbing (vt/fit.py)
# the model for the final pass (review translations and shorten them, vt/fit.py), with the GPU to itself: Gemma 4 E4B
# was the most faithful in tools/lab/mt_fidelity.py (meaning errors 22% → 5%); with less than 7 GB, the E2B
FINAL_MODELS = {"gpu-big": "gemma4-e4b", "gpu": "gemma4-e2b"}
# requests at once in the final pass: the GPU reads the prompts of a batch together. With 8, reviewing 96 sentences went
# from 1.5 to 1.0 s per sentence with the same VRAM (shared context, -kvu; tools/lab/final_speed.py)
FINAL_SLOTS = 8
DESCRIBE_MODEL = "qwen3.5-0.8b"  # the short description: the smallest one is enough (~0.5 GB, a few seconds)
HISTORY = 60   # messages kept per video
# plan → (build, default model, token budget of the video, server context)
# Chosen with tools/lab/agent.py (43 questions on 3 videos, RTX 4060 and UHD 730, 2026-11-14):
#   qwen3.5-4b 1.00 quality at 63 t/s · gemma4-e2b 0.98 at 106 t/s with half the memory ·
#   on the integrated one qwen3.5-0.8b 0.95 at 15 t/s (qwen3.5-2b 0.93 at 10 t/s; lfm2.5 fails the trick questions).
PLANS = {
    "gpu-big": ("vulkan", "qwen3.5-4b", 24000, 32768),  # 7 GB of free VRAM or more
    "gpu": ("vulkan", "gemma4-e2b", 24000, 32768),      # 3.5 to 7 GB
    "igpu": ("vulkan", "qwen3.5-0.8b", 6000, 8192),     # the integrated one reads ~150 t/s: shorter video
    "cpu-big": ("cpu", "qwen3.5-2b", 5000, 8192),       # 12 GB of RAM or more
    "cpu": ("cpu", "qwen3.5-0.8b", 3000, 4096),         # 6 to 12 GB
    "cpu-tiny": ("cpu", "qwen3.5-0.8b", 2000, 3072),    # less than 6 GB (~1.9 GB in use)
}


# quality in the lab (tools/lab/agent.py, RTX 4060, 33 questions with their moment) and whether it answers the
# trick questions honestly (the ones that make things up aren't recommended)
QUALITY = {
    "lfm2.5-350m": (0.63, False), "qwen3-0.6b": (0.72, False), "qwen3.5-0.8b": (0.91, True), "gemma3-1b": (0.56, False),
    "lfm2.5-1.2b": (0.81, True), "granite4-1b": (0.79, False), "llama3.2-1b": (0.73, False), "qwen3-1.7b": (0.81, True),
    "qwen3.5-2b": (0.96, True), "smollm3-3b": (0.87, False), "granite4-micro": (0.91, True), "llama3.2-3b": (0.89, True),
    "gemma4-e2b": (0.98, True), "qwen3-4b": (0.97, True), "qwen3.5-4b": (1.00, True), "phi4-mini": (0.87, True),
    "gemma4-e4b": (0.98, True), "qwen3.5-9b": (1.00, True),
}


def reason(e: Exception) -> str:
    s = str(e).lower()
    if "connection" in s or "urlopen" in s or "resolve" in s:
        return i18n.t("Couldn’t download the agent model. Check your internet connection.")
    if "sha-256" in s:
        return i18n.t("The engine download failed verification and was discarded for safety.")
    if "memory" in s or isinstance(e, llm.LoadFailed):
        return i18n.t("Not enough memory for the model. Pick a lighter one in Settings › Agent.")
    return i18n.t("The agent couldn’t answer.")


def wave_size(prompts: list[list[dict]], max_tokens: int, ctx: int) -> int:
    """How many of these requests fit at once in the context, which they share (-kvu): what they read plus what they can
    write. A token is ~4 letters in English and one in Japanese or Korean (3 bytes): bytes / 3 doesn't fall short."""
    used = 0
    for i, msgs in enumerate(prompts):
        used += sum(len(m["content"].encode("utf-8")) for m in msgs) // 3 + 32 + max_tokens
        if used > ctx:
            return max(1, i)
    return max(1, len(prompts))


class AgentService:
    def __init__(self, root: Path, vaults, prefs, notify, screen=None, hw=lambda: {}):
        self.root, self.vaults, self.prefs, self.notify, self.screen, self.hw = root, vaults, prefs, notify, screen, hw
        self.server: llm.Server | None = None
        self.key = None             # (build, device, model, context) of the loaded server
        self.plan = None
        self.state = {"state": "done", "pct": 0, "detail": ""}
        self.last = 0.0
        self.cancel = threading.Event()
        self.lock = threading.RLock()  # a question and a summary don't use the model at the same time
        self.off = False               # turned off by hand: it isn't loaded until something is asked
        self.downloading: dict[str, int] = {}  # models downloading from Settings: key → %
        self._q: queue.Queue = queue.Queue()
        self._dq: queue.Queue = queue.Queue()  # pending short descriptions (one at a time, in the background)
        self._describing: set[str] = set()
        threading.Thread(target=self._loop, daemon=True, name="agent").start()
        threading.Thread(target=self._describe_loop, daemon=True, name="agent-description").start()
        threading.Thread(target=self._idle, daemon=True, name="agent-idle").start()
        import atexit

        atexit.register(self.unload)  # the model server doesn't keep running after Translay closes

    # ------------------------------------------------------------- plan
    def choose(self, hw: dict | None = None, auto: bool = False, whole: bool = False) -> dict:
        """Which engine, GPU and model to use now (Settings › Agent can pin the model or the place).
        auto: the one «Automatic» would choose, even if one is pinned. whole: the one it would use with the GPU to itself
        (with Whisper, the translator and the voice asleep, like the adjustment in vt/fit.py), not with what's free now."""
        hw = hw or self.hw() or hardware.detect()
        ram = ((hw.get("ram") or {}).get("limit_mb") or (hw.get("ram") or {}).get("total_mb") or 8192)
        where = self.prefs.values.get("agent_device", "auto")
        gpu = hw.get("gpu") or {}
        plan = None
        vram = (gpu.get("vram_total_mb") if whole else gpu.get("vram_free_mb")) or 0
        if where in ("auto", "gpu") and gpu and vram >= 3500:
            plan = "gpu-big" if vram >= 7000 else "gpu"
        if plan is None and where in ("auto", "igpu", "gpu"):
            exe = llm.build_dir(self.root, "vulkan") / "llama-server.exe"
            igpus = [d for d in llm.devices(exe) if d.get("integrated")] if exe.exists() else []
            if igpus or where == "igpu":
                plan = "igpu"
        if plan is None:
            plan = "cpu-big" if ram >= 12_000 else "cpu" if ram >= 6_000 else "cpu-tiny"
        build, model, budget, ctx = PLANS[plan]
        chosen = self.prefs.values.get("agent_model", "auto")
        if chosen in llm.MODELS and not auto:
            model = chosen
        usable = (hw.get("cpu") or {}).get("usable_threads") or 4
        # on the CPU, «Computer usage» picks the cores (50% = half, as before); never all of them
        threads = max(1, min(usable - 1, round(usable * self.usage() / 100))) if build == "cpu" else max(1, usable // 2)
        return {"plan": plan, "build": build, "model": model, "budget": budget, "ctx": ctx, "threads": threads,
                "gpu_layers": 0 if build == "cpu" else 99}

    def usage(self) -> int:
        """Settings › Agent › Computer usage (25–100%)."""
        try:
            return max(25, min(100, int(self.prefs.values.get("agent_usage", 50))))
        except (TypeError, ValueError):
            return 50

    def _rest(self, worked: float, cancelled=lambda: False):
        """Rest after a job of `worked` seconds, according to «Computer usage» (at 50%, as long as it worked). A
        queued question doesn't wait."""
        u = self.usage()
        end = time.perf_counter() + min(60.0, worked * (100 - u) / u)
        while time.perf_counter() < end and not cancelled() and self._q.empty():
            time.sleep(0.1)

    def _paced(self, srv: llm.Server, cancelled=lambda: False):
        """The server for what the agent does on its own: after each request it rests in proportion to how long it took
        (at 50%, as long as it worked), so the GPU and the CPU are left free for other programs the other
        part of the time. Measured in tools/lab/footprint.py: what stalls the desktop is the GPU reading the
        prompt, and no llama.cpp knob (priority, batches, threads) smoothed it; what can be controlled
        is how long it works without a break."""
        svc = self

        class Paced:
            def __getattr__(self, name):
                return getattr(srv, name)

            def chat(self, *a, **kw):
                t0 = time.perf_counter()
                try:
                    return srv.chat(*a, **kw)
                finally:
                    svc._rest(time.perf_counter() - t0, cancelled)
        return Paced()

    def catalog(self) -> dict:
        """For choosing the model in Settings: which one «Automatic» would use on this machine, and for each model how
        much it weighs, how it did in the lab and whether it fits where it will run (free VRAM or RAM)."""
        hw = self.hw() or hardware.detect()
        plan = self.choose(hw, auto=True)
        ram = ((hw.get("ram") or {}).get("limit_mb") or (hw.get("ram") or {}).get("total_mb") or 8192)
        if plan["build"] == "cpu" or plan["plan"] == "igpu":
            room = ram * 0.45                                  # RAM is shared with everything else
        else:
            room = (hw.get("gpu") or {}).get("vram_free_mb") or 0
        out = []
        for k, m in llm.MODELS.items():
            q, honest = QUALITY.get(k, (None, True))
            need = m.gb * 1024 + (1500 if plan["ctx"] >= 16384 else 600)  # weights + what it reads from the video
            out.append({"key": k, "name": m.name, "gb": m.gb, "quality": q, "honest": honest,
                        "fits": need <= room, "slow": plan["build"] == "cpu" and m.gb > 2.2,
                        "downloaded": llm.model_file(k, download=False) is not None,
                        "downloading": self.downloading.get(k)})
        return {"recommended": plan["model"], "place": plan["plan"], "models": out}

    # ------------------------------------------------------------- state
    def _set(self, vid: str | None, **kw):
        self.state.update(kw)
        if vid:
            self.notify({"type": "bg", "video": vid, "msg": {"type": "agent_state", **self.state}})

    def _path(self, vid: str) -> Path:
        v = self.vaults.of(vid)
        return v.store.open(vid).path.with_name(f"{vid}.agent.json")

    def history(self, vid: str) -> list[dict]:
        try:
            p = self._path(vid)
            msgs = jsonio.parse(p.read_text(encoding="utf-8")).get("messages", []) if p.exists() else []
            return [{**m, "model": "action"} if m.get("model") == "acción" else m for m in msgs]  # language-guard: ok
        except (OSError, ValueError, AttributeError):
            return []

    def _save(self, vid: str, msgs: list[dict]):
        p = self._path(vid)
        jsonio.write_atomic(p, json.dumps({"messages": msgs[-HISTORY:]}, ensure_ascii=False))

    def clear(self, vid: str):
        self._path(vid).unlink(missing_ok=True)

    def public(self, vid: str, position: float | None = None) -> dict:
        v = self.vaults.of(vid)
        info = v.library.data["videos"].get(vid) or {} if v else {}
        tr = v.store.open(vid) if v else None
        screen = self.screen.load(vid) if self.screen else None
        out = agent.suggestions(info, tr, screen, position) if tr else []
        # the ones from the summary (the model wrote them for this video): they work even with the agent turned off
        made = [{"q": q} for q in ((tr.data.get("summary") or {}).get("suggestions") or [])] if tr else []
        lead = [s for s in out if s.get("action")]
        rest = made + [s for s in out if not s.get("action")]
        plan = self.plan or {}
        return {"messages": self.history(vid), "state": self.state, "suggestions": (lead + rest)[:5],
                "power": self.power_state(), "model": llm.MODELS[plan["model"]].name if plan.get("model") in llm.MODELS else ""}

    # ------------------------------------------------------------- questions
    def ask(self, vid: str, question: str, position: float | None, qid: str, cont: bool = False):
        """cont: carry on the last stopped answer from where it left off (the question is that answer's)."""
        self.cancel.clear()
        self._q.put((vid, question.strip()[:2000], position, qid, cont))

    def stop(self):
        self.cancel.set()

    def _loop(self):
        while True:
            vid, q, pos, qid, cont = self._q.get()
            try:
                with self.lock:
                    if q is None:
                        self._warm(vid, pos)  # «Turn on»: load the model and read the video ahead of time
                    else:
                        self._answer(vid, q, pos, qid, cont)
            except Exception as e:  # noqa: BLE001
                
                diag.exception("agent.summary")
                self.notify({"type": "bg", "video": vid, "msg": {"type": "agent_error", "id": qid, "error": reason(e)}})
                self._set(vid, state="done", pct=0, detail="")

    def _ensure(self, vid: str, plan: dict) -> llm.Server:
        device = None
        if plan["plan"] in ("gpu-big", "gpu", "igpu"):
            exe = llm.ensure(plan["build"], self.root, lambda d, t: self._set(vid, state="downloading", pct=int(d * 100 / t),
                                                                                 detail=i18n.t("the agent engine")))
            devs = llm.devices(exe)
            want = [d for d in devs if d["integrated"] == (plan["plan"] == "igpu")]
            device = (want or devs or [{"id": None}])[0]["id"]
        key = (plan["build"], device, plan["model"], plan["ctx"], plan["threads"], plan.get("slots", 1))
        if self.server and self.key == key and self.server.proc and self.server.proc.poll() is None:
            return self.server
        self.unload()
        exe = llm.ensure(plan["build"], self.root, lambda d, t: self._set(vid, state="downloading", pct=int(d * 100 / t),
                                                                             detail=i18n.t("the agent engine")))
        if llm.model_file(plan["model"], download=False) is None:
            self._fetch(plan["model"], lambda pct: self._set(vid, state="downloading", pct=pct,
                                                            detail=llm.MODELS[plan["model"]].name))
        self._set(vid, state="loading", pct=0, detail=llm.MODELS[plan["model"]].name)
        self.off = False
        srv = llm.Server(exe, llm.model_file(plan["model"]), ctx=plan["ctx"], threads=plan["threads"],
                         gpu_layers=plan["gpu_layers"], device=device, low_priority=plan["build"] == "cpu",
                         slots=plan.get("slots", 1))
        srv.start()
        self.server, self.key, self.plan = srv, key, plan
        self._power()
        return srv

    # ------------------------------------------------------------- downloads
    def _fetch(self, key: str, on_pct):
        """Downloads a model (pinned by revision in vt/llm.py), reporting progress in %, every second."""
        from .modelset import _byte_counter

        bar, got = _byte_counter()
        total = int(llm.MODELS[key].gb * 1e9)
        done = threading.Event()

        def watch():
            while not done.wait(1):
                on_pct(min(99, int(got() * 100 / total)))
        threading.Thread(target=watch, daemon=True).start()
        try:
            llm.model_file(key, tqdm_class=bar)
        finally:
            done.set()

    def download(self, key: str):
        """Settings › Agent › Model › «Download»: downloads the model ahead of time (in the background), so the
        first question doesn't wait. Tells every tab with agent_model_dl {key, state, pct}."""
        if key not in llm.MODELS or key in self.downloading or llm.model_file(key, download=False):
            return
        self.downloading[key] = 0

        def run():
            def pct(n):
                self.downloading[key] = n
                self.notify({"type": "agent_model_dl", "key": key, "state": "downloading", "pct": n})
            try:
                pct(0)
                self._fetch(key, pct)
                self.notify({"type": "agent_model_dl", "key": key, "state": "done", "pct": 100})
            except Exception as e:
                self.notify({"type": "agent_model_dl", "key": key, "state": "error", "error": reason(e)})
            finally:
                self.downloading.pop(key, None)
        threading.Thread(target=run, daemon=True, name="agent-download").start()

    # ------------------------------------------------------------- turning on and off
    def power(self, on: bool, vid: str | None = None, position: float | None = None):
        """Turn on (loads the model and reads the video ahead of time: the first question comes out instantly) or
        turn off (the model leaves memory right away)."""
        if on:
            self.off = False
            if vid:
                self._q.put((vid, None, position, "", False))
        else:
            self.off = True
            self.cancel.set()
            with self.lock:
                self.unload()
            self._power()

    def power_state(self) -> str:
        if self.state.get("state") in ("downloading", "loading", "thinking", "searching", "reading", "writing", "summarizing"):
            return "busy"
        return "on" if self.server and self.server.proc and self.server.proc.poll() is None else "off"

    def _power(self):
        plan = self.plan or {}
        self.notify({"type": "agent_power", "state": self.power_state(), "model": llm.MODELS[plan["model"]].name
                     if plan.get("model") in llm.MODELS else "", "plan": plan.get("plan", "")})

    def _warm(self, vid: str, position: float | None):
        v = self.vaults.of(vid)
        if not v:
            return
        plan = self.choose()
        srv = self._ensure(vid, plan)
        info = v.library.data["videos"].get(vid) or {}
        tr = v.store.open(vid)
        screen = self.screen.load(vid) if self.screen else None
        msgs, _ = agent.messages(info, tr, screen, "Hola", [], position, plan["budget"],
                                 name=self.prefs.values.get("agent_name", ""), tone=self.prefs.values.get("agent_tone", ""))
        self._set(vid, state="thinking", detail="")
        srv.chat(msgs[:1] + [{"role": "user", "content": "Answer only: ready"}], max_tokens=1,
                 chat_template_kwargs={"enable_thinking": False})
        self.last = time.time()
        self._set(vid, state="done", pct=0, detail="")
        self._power()

    # ------------------------------------------------------------- timed dubbing (vt/fit.py)
    def can_fit(self) -> bool:
        """Is this machine's model good enough to shorten translations? Only the GPU ones (tools/lab/timed_dub.py:
        the small ones for the CPU or integrated graphics lose the meaning)."""
        return self.choose(whole=True)["plan"] in FIT_PLANS

    def final_plan(self) -> dict:
        """The plan for the final pass: this machine's with the GPU to itself, with the FINAL_MODELS model (not the one
        pinned for chatting: the pass was measured with that one)."""
        plan = dict(self.choose(whole=True, auto=True))
        plan["model"] = FINAL_MODELS.get(plan["plan"], plan["model"])
        plan["ctx"] = 8192
        plan["slots"] = FINAL_SLOTS
        return plan

    def fit_need_mb(self) -> int:
        """How much free VRAM the final pass needs: if there isn't any, Resources.exclusive puts the other models to sleep."""
        return int(llm.MODELS[self.final_plan()["model"]].gb * 1024) + 600

    def complete(self, vid: str, prompts: list[list[dict]], max_tokens: int = 256, temperature: float = 0.3,
                 cancelled=lambda: False, plan: dict | None = None, budget_s: float | None = None,
                 yield_now=None) -> list[str]:
        """Several separate requests with the agent's model, in the background (it rests according to «Computer usage»).
        Returns the text of each one ("" if it was cancelled or failed). With `budget_s` it stops after that time (with at
        least one answered) and returns only the answered ones: the caller continues later. With `yield_now`, once that
        time has passed it keeps going while nobody else is waiting for the GPU (yield_now() false and no question
        queued): each turn costs loading and releasing the model.
        If the server handles several at once (plan["slots"]), they go in batches of that size: the GPU reads the
        batch's prompts together, and the rest is counted per batch (simultaneous requests each resting on its own left
        the GPU without a break).
        On a dedicated card, the clock doesn't drop while this lasts (gpuclock): the driver doesn't take the batches as
        load, and the rest lasts as long as the work, so going slow was paid for twice."""
        plan = plan or self.choose()
        with gpuclock.hold() if plan.get("plan") in FIT_PLANS else nullcontext():
            return self._complete(vid, prompts, max_tokens, temperature, cancelled, plan, budget_s, yield_now)

    def _complete(self, vid, prompts, max_tokens, temperature, cancelled, plan, budget_s, yield_now) -> list[str]:
        out: list[str] = []
        t0 = time.monotonic()
        with self.lock:
            srv = self._ensure(vid, plan)
            n = max(1, getattr(srv, "slots", 1))

            def one(p):
                if cancelled():
                    return ""
                try:
                    r = srv.chat(p, max_tokens=max_tokens, temperature=temperature,
                                 chat_template_kwargs={"enable_thinking": False})
                    return agent.clean(r.get("text") or "")
                except Exception:  # noqa: BLE001 — a request that fails leaves that sentence as it was
                    diag.exception("agent.complete")
                    return ""
            pool = ThreadPoolExecutor(n, thread_name_prefix="agent-batch") if n > 1 else None
            try:
                while len(out) < len(prompts):
                    if budget_s and out and time.monotonic() - t0 > budget_s and (
                            yield_now is None or yield_now() or not self._q.empty()):
                        break
                    if cancelled():
                        out += [""] * (len(prompts) - len(out))
                        break
                    k = wave_size(prompts[len(out):len(out) + n], max_tokens, plan["ctx"])
                    wave = prompts[len(out):len(out) + k]
                    t = time.perf_counter()
                    got = list(pool.map(one, wave)) if pool else [one(wave[0])]
                    if len(wave) > 1:  # one that failed in the batch is retried alone: without this the sentence stayed unreviewed
                        got = [g or one(p) for g, p in zip(got, wave)]
                    out += got
                    self._rest(time.perf_counter() - t, cancelled)
            finally:
                if pool:
                    pool.shutdown(wait=True)
                self.last = time.time()
                self._set(vid, state="done", pct=0, detail="")
                self._power()
        return out

    # ------------------------------------------------------------- summary (vt/digest.py)
    def summarize(self, vid: str, progress=None, cancelled=lambda: False) -> dict | None:
        """The full summary with the agent's model (vt/summaries.py requests it from its queue)."""
        from . import digest

        v = self.vaults.of(vid)
        with self.lock:
            plan = self.choose()
            srv = self._ensure(vid, plan)
            self._set(vid, state="summarizing", pct=0, detail="")
            info = v.library.data["videos"].get(vid) or {}
            tr = v.store.open(vid)
            screen = self.screen.load(vid) if self.screen else None
            try:
                return digest.summarize(self._paced(srv, cancelled), info, tr, screen, plan["budget"], progress, cancelled,
                                        model=llm.MODELS[plan["model"]].name)
            finally:
                self.last = time.time()
                self._set(vid, state="done", pct=0, detail="")
                self._power()

    def _answer(self, vid: str, question: str, position: float | None, qid: str, cont: bool = False):
        v = self.vaults.of(vid)
        if not v:
            return
        prefix = ""  # «Continue»: what was already written of the stopped answer; the model carries on from there
        if cont:
            hist0 = self.history(vid)
            if len(hist0) < 2 or not hist0[-1].get("stopped") or hist0[-2]["role"] != "user":
                return
            question, prefix = hist0[-2]["content"], hist0[-1].get("raw", "")
            position = hist0[-2].get("position", position)
        if not question:
            return
        info = v.library.data["videos"].get(vid) or {}
        tr = v.store.open(vid)
        screen = self.screen.load(vid) if self.screen else None
        hist = self.history(vid)
        # actions (export, go to, subtitles, save, alerts): instantly, without the model (vt/agentintents.py)
        from . import agentintents

        act = None if cont else agentintents.route(question, info, tr, screen, position)
        if act:
            hist.append({"role": "user", "content": question, "t": time.time(), "position": position})
            hist.append({"role": "assistant", "content": act["text"], "t": time.time(), "card": act.get("card"),
                         "action": act.get("action"), "model": "action"})
            self._save(vid, hist)
            self.notify({"type": "bg", "video": vid, "msg": {"type": "agent_done", "id": qid, "text": act["text"],
                                                             "card": act.get("card"), "action": act.get("action")}})
            self._set(vid, state="done", pct=0, detail="")
            return
        plan = self.choose()
        srv = self._ensure(vid, plan)
        self._set(vid, state="thinking", pct=0, detail="")
        name = self.prefs.values.get("agent_name", "") or agent.DEFAULT_NAME
        # stopped ones don't go to the model (nor does their question): a half answer confuses it, and some
        # templates (Gemma) require user and agent to alternate
        keep = [h for i, h in enumerate(hist) if not h.get("stopped")
                and not (h["role"] == "user" and i + 1 < len(hist) and hist[i + 1].get("stopped"))]
        msgs, mode = agent.messages(info, tr, screen, question, [{"role": h["role"], "content": h["content"]} for h in keep],
                                    position, plan["budget"], name=name, tone=self.prefs.values.get("agent_tone", ""))
        # what it's doing, step by step (the view shows them while you wait)
        if mode == "fragments":
            self._set(vid, state="searching", detail="")
        self._set(vid, state="reading", detail=i18n.t("{n}k words", n=agent.tokens_estimate(msgs[0]['content']) // 1000 or 1)
                  if agent.tokens_estimate(msgs[0]["content"]) >= 1000 else "")
        if cont:
            hist.pop()  # the stopped one: the complete one replaces it (the earlier text + the new one)
            if prefix.strip():  # llama-server continues the agent's last message (empty: it answers from scratch)
                msgs = msgs + [{"role": "assistant", "content": prefix}]
        else:
            hist.append({"role": "user", "content": question, "t": time.time(), "position": position})
        first = [True]

        def delta(piece: str):
            if first[0]:
                first[0] = False
                self._set(vid, state="writing", detail="")
            self.notify({"type": "bg", "video": vid, "msg": {"type": "agent_delta", "id": qid, "text": piece}})
        if self.cancel.is_set():  # stopped while the model was loading: it doesn't start
            r = {"text": "", "stopped": True, "total_s": 0}
        else:
            r = srv.chat(msgs, max_tokens=900, temperature=0.3, on_text=delta, stop_flag=self.cancel.is_set,
                         chat_template_kwargs={"enable_thinking": False})
        # its own citations: each sentence with the moment of the video that most resembles it (small models almost
        # never write the times; measured in tools/lab/agent.py: from 0–3% to 66–93% correct citations)
        raw = prefix + r["text"]
        text = agent.cite(agent.clean(raw), tr, screen) if raw.strip() else ""
        stopped = bool(r.get("stopped"))
        # stopped: what was written so far stays, plus the text exactly as it came out (raw) so it can be continued
        hist.append({"role": "assistant", "content": text, "t": time.time(), "model": plan["model"], "mode": mode,
                     "s": round(r.get("total_s") or 0, 1), **({"stopped": True, "raw": raw} if stopped else {})})
        self._save(vid, hist)
        self.last = time.time()
        stats = {k: r.get(k) for k in ("ttft_s", "total_s", "prompt_n", "cached_n", "gen_tps")}
        self.notify({"type": "bg", "video": vid, "msg": {"type": "agent_done", "id": qid, "text": text, "stopped": stopped, "cont": cont,
                                                         "stats": dict(stats, model=llm.MODELS[plan["model"]].name,
                                                                       plan=plan["plan"], mode=mode)}})
        self._set(vid, state="done", pct=0, detail="")
        self._power()

    # ------------------------------------------------------------- short description
    def describe(self, vid: str):
        """The description under the video's title: when it finishes processing and when one without it is opened.
        With the summary done, it's its first sentences; otherwise the smallest model (or the one already loaded)
        writes it by reading the translation. One in another language than the app's is written again. It reaches the tabs as video_description {video, text}."""
        if vid and vid not in self._describing:
            self._describing.add(vid)
            self._dq.put(vid)

    def _describe_loop(self):
        while True:
            vid = self._dq.get()
            try:
                self._describe(vid)
            except Exception:  # noqa: BLE001 (nothing happens without a description: it's tried again when it's reopened)
                diag.exception("agent.description")
            finally:
                self._describing.discard(vid)

    def _describe(self, vid: str):
        v = self.vaults.of(vid)
        info = (v.library.data["videos"].get(vid) or {}) if v else {}
        lang, had = langs.ui(), info.get("description") or ""
        if not v or had and (info.get("description_lang") or agent.language_of(had) or lang) == lang:
            return
        tr = v.store.open(vid)
        if not tr or not any((s.get("translation") or s.get("text")) for s in tr.segments):
            return
        summary = tr.data.get("summary") or {}
        overview = (summary.get("overview") or "").strip()
        if (summary.get("lang") or agent.language_of(overview) or lang) != lang:
            overview = ""
        if overview:
            text = agent.first_sentences(overview)
        else:
            with self.lock:  # not at the same time as an answer
                srv, temp = self._small_server()
                try:
                    r = srv.chat(agent.describe_messages(info, tr), max_tokens=160, temperature=0.3,
                                 chat_template_kwargs={"enable_thinking": False})
                finally:
                    if temp:  # loaded just for this: it leaves memory right away
                        temp.stop()
            text = agent.clean_description(r["text"])
        if len(text) < 20:
            return
        v.library.set_field(vid, description=text, description_lang=lang)
        self.notify({"type": "video_description", "video": vid, "text": text})

    def _small_server(self) -> tuple[llm.Server, llm.Server | None]:
        """The loaded one if there is one (not worth changing it); otherwise the smallest model, just for this."""
        if self.server and self.server.proc and self.server.proc.poll() is None:
            return self.server, None
        plan = self.choose()
        exe = llm.ensure(plan["build"], self.root, lambda d, t: None)
        device = None
        if plan["plan"] in ("gpu-big", "gpu", "igpu"):
            devs = llm.devices(exe)
            want = [d for d in devs if d["integrated"] == (plan["plan"] == "igpu")]
            device = (want or devs or [{"id": None}])[0]["id"]
        srv = llm.Server(exe, llm.model_file(DESCRIBE_MODEL), ctx=8192, threads=plan["threads"],
                         gpu_layers=plan["gpu_layers"], device=device)
        srv.start()
        return srv, srv

    # ------------------------------------------------------------- idle
    def yield_gpu(self, force: bool = False) -> bool:
        """Releases the model if it's loaded on the GPU and isn't answering anything right now (Resources asks for this
        before loading Whisper or the voice without room). Whatever is asked afterwards loads it again. With force it
        cuts the answer in progress: loading alongside it overflowed the graphics card and froze the PC."""
        if not self.server or (self.key and self.key[0] == "cpu"):
            return False
        if not self.lock.acquire(blocking=False):
            if not force:
                return False
            self.cancel.set()
            if not self.lock.acquire(timeout=10):
                return False
        try:
            self.unload()
            return True
        finally:
            self.lock.release()

    def unload(self):
        if self.server:
            self.server.stop()
        self.server, self.key = None, None

    def _idle(self):
        while True:
            time.sleep(15)
            if self.server and self.last and time.time() - self.last > IDLE_S and self._q.empty():
                with self.lock:
                    self.unload()  # idle: without questions, the model leaves memory (VRAM or RAM)
                self._power()

    def in_use(self) -> set[str]:
        """The ones Storage must not delete: the loaded one, the one used last time (even if it's turned off or
        idle) and the one pinned in Settings; otherwise «Delete unused models» would delete it and the next
        question would download it again."""
        keys = {self.key[2]} if self.key else set()
        if self.plan:
            keys.add(self.plan["model"])
        fixed = self.prefs.values.get("agent_model", "auto")
        if fixed in llm.MODELS:
            keys.add(fixed)
        return {llm.MODELS[k].repo for k in keys if k in llm.MODELS}
