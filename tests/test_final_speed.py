"""Faster final pass: the model stays loaded while nobody is waiting for the GPU, and serves several requests at once."""

import threading
import time

from vt import agentsvc, llm
from vt.resources import Resources


class _Prefs:
    def __init__(self, usage=100):
        self.values = {"agent_usage": usage}


def _svc(tmp_path, usage=100):
    return agentsvc.AgentService(tmp_path, vaults=None, prefs=_Prefs(usage), notify=lambda m: None,
                                 hw=lambda: {"gpu": {}})


class _Srv:
    def __init__(self, slots=1, delay=0.01):
        self.slots, self.delay = slots, delay
        self.live = 0
        self.peak = 0
        self.lock = threading.Lock()

    def chat(self, messages, **kw):
        with self.lock:
            self.live += 1
            self.peak = max(self.peak, self.live)
        time.sleep(self.delay)
        with self.lock:
            self.live -= 1
        return {"text": messages[0]["content"].upper()}


PLAN = {"ctx": 8192}


def _prompts(n):
    return [[{"role": "user", "content": f"p{i}"}] for i in range(n)]


def test_the_model_keeps_going_past_its_turn_while_nobody_waits(tmp_path):
    svc = _svc(tmp_path)
    svc._ensure = lambda vid, plan: _Srv()
    got = svc.complete("v", _prompts(20), plan=PLAN, budget_s=0.001, yield_now=lambda: False)
    assert got == [f"P{i}" for i in range(20)]  # a single turn: the model wasn't released halfway


def test_the_model_gives_the_gpu_back_when_someone_waits(tmp_path):
    svc = _svc(tmp_path)
    svc._ensure = lambda vid, plan: _Srv()
    got = svc.complete("v", _prompts(20), plan=PLAN, budget_s=0.001, yield_now=lambda: True)
    assert 1 <= len(got) < 20
    # without yield_now, as before: the turn ends when the time runs out
    assert len(svc.complete("v", _prompts(20), plan=PLAN, budget_s=0.001)) < 20


def test_a_question_in_the_queue_ends_the_turn(tmp_path):
    svc = _svc(tmp_path)
    svc._ensure = lambda vid, plan: _Srv()

    class Waiting:  # a question in the line (without the agent thread that would take it)
        @staticmethod
        def empty():
            return False
    svc._q = Waiting()
    got = svc.complete("v", _prompts(20), plan=PLAN, budget_s=0.001, yield_now=lambda: False)
    assert len(got) < 20


def test_several_slots_answer_at_once_and_in_order(tmp_path):
    svc = _svc(tmp_path)
    srv = _Srv(slots=4, delay=0.05)
    svc._ensure = lambda vid, plan: srv
    got = svc.complete("v", _prompts(10), plan=PLAN)
    assert got == [f"P{i}" for i in range(10)]
    assert srv.peak == 4


def test_a_batch_never_asks_for_more_context_than_there_is(tmp_path):
    """Simultaneous requests share the context: eight long ones together overflowed it and those sentences went
    unreviewed."""
    long = [[{"role": "user", "content": "x" * 6000}]] * 8  # ~2000 tokens each
    assert agentsvc.wave_size(long, 200, 8192) == 3
    assert agentsvc.wave_size(long, 200, 1000) == 1  # at least one, even if it doesn't fit: the server will say no
    assert agentsvc.wave_size(_prompts(8), 200, 8192) == 8
    japanese = [[{"role": "user", "content": "あ" * 2000}]] * 8  # one letter, one token
    assert agentsvc.wave_size(japanese, 200, 8192) == 3
    svc = _svc(tmp_path)
    srv = _Srv(slots=8)
    svc._ensure = lambda vid, plan: srv
    assert len(svc.complete("v", long, max_tokens=200, plan=PLAN)) == 8 and srv.peak <= 3


def test_a_request_that_fails_in_a_batch_is_asked_again_alone(tmp_path):
    svc = _svc(tmp_path)

    class Flaky(_Srv):
        failed = set()

        def chat(self, messages, **kw):
            text = messages[0]["content"]
            if text == "p2" and text not in self.failed:
                self.failed.add(text)
                raise RuntimeError("sin contexto")
            return super().chat(messages, **kw)
    svc._ensure = lambda vid, plan: Flaky(slots=4)
    assert svc.complete("v", _prompts(4), plan=PLAN) == ["P0", "P1", "P2", "P3"]


def test_the_rest_is_counted_per_batch(tmp_path, monkeypatch):
    """At 50% it rests as long as the whole batch worked: simultaneous requests resting each on their own left the
    GPU working without pause."""
    svc = _svc(tmp_path, usage=50)
    srv = _Srv(slots=4, delay=0.1)
    svc._ensure = lambda vid, plan: srv
    rests = []
    monkeypatch.setattr(svc, "_rest", lambda worked, cancelled=lambda: False: rests.append(worked))
    svc.complete("v", _prompts(8), plan=PLAN)
    assert len(rests) == 2 and all(0.09 < r < 0.5 for r in rests)


def test_a_server_with_slots_shares_its_context(monkeypatch, tmp_path):
    seen = {}

    class Stop(Exception):
        pass

    def popen(cmd, **kw):
        seen["cmd"] = cmd
        raise Stop
    monkeypatch.setattr(llm.subprocess, "Popen", popen)
    for slots, want in ((1, False), (8, True)):
        try:
            llm.Server(tmp_path / "llama-server.exe", tmp_path / "m.gguf", slots=slots).start()
        except Stop:
            pass
        cmd = seen["cmd"]
        assert cmd[cmd.index("-np") + 1] == str(slots)
        assert ("-kvu" in cmd) == want


def test_the_final_plan_asks_for_its_slots(tmp_path):
    svc = _svc(tmp_path)
    svc.choose = lambda **kw: {"plan": "gpu-big", "build": "vulkan", "model": "qwen3.5-4b", "budget": 1, "ctx": 1,
                               "threads": 1, "gpu_layers": 99}
    assert svc.final_plan()["slots"] == agentsvc.FINAL_SLOTS


def test_the_gpu_knows_when_someone_waits_for_it():
    res = Resources(None, None)
    res._wake = lambda parts: None
    assert not res.contended()
    inside, go = threading.Event(), threading.Event()
    seen = []

    def hold():
        inside.set()
        go.wait(2)
        seen.append(res.contended())
    t = threading.Thread(target=lambda: res.exclusive(0, lambda: 10 ** 6, hold))
    t.start()
    inside.wait(2)
    q = threading.Thread(target=lambda: res.run(("asr",), lambda: None))
    q.start()
    time.sleep(0.2)
    assert res.contended()  # the queue waits its turn in the FairLock
    go.set()
    t.join(2)
    q.join(2)
    assert seen == [True] and not res.contended()


def test_a_model_waiting_to_load_counts_as_waiting():
    res = Resources(None, None)
    res._shared.clear()  # someone has the GPU to themselves
    t = threading.Thread(target=res._wait_shared)
    t.start()
    time.sleep(0.1)
    assert res.contended()
    res._shared.set()
    t.join(2)
    assert not res.contended()


def test_versions_are_measured_in_a_few_calls_and_land_on_their_sentence():
    from concurrent.futures import ThreadPoolExecutor

    from vt import fit

    calls = {"voice": [], "mt": []}

    class TTS:
        @staticmethod
        def estimate(texts, ref, ref_text, **kw):
            calls["voice"].append((ref, list(texts)))
            return [len(t) / 10 for t in texts]

    class Translator:
        @staticmethod
        def score(sources, tgt, src="en"):
            calls["mt"].append(len(tgt))
            return [-len(t) / 100 for t in tgt]

    class Res:
        @staticmethod
        def run_queued(parts, fn, *a):
            return fn(*a)

    class VV:
        @staticmethod
        def ref_for(spk):
            return f"ref{spk}", ""

    f = fit.Fitter.__new__(fit.Fitter)
    f.res, f.translator = Res(), Translator()
    f.dubber = type("D", (), {"tts": TTS()})()
    f.gpu = f.tts_exec = ThreadPoolExecutor(1)
    f._vid, f.queue_busy = "v", lambda vid: False
    f._voice = lambda fn, *a, **kw: fn(*a, **kw)
    rows = [({"id": i, "speaker": i % 2, "text": f"src{i}", "translation": f"draft{i}"},
             [f"c{i}a", f"c{i}bb"][: 1 + i % 2]) for i in range(40)]
    tr = type("T", (), {"lang": "en"})()
    secs, scores = f._measure(tr, VV(), rows, lambda: False)
    for k, (s, cands) in enumerate(rows):
        assert secs[k] == [len(c) / 10 for c in cands]
        assert scores[k] == [-len(t) / 100 for t in [s["translation"]] + cands]
    # 2 people × 20 sentences in batches of MEASURE_ROWS, not 40 + 40 calls
    assert len(calls["voice"]) == 2 * -(-20 // fit.MEASURE_ROWS)
    assert {r for r, _ in calls["voice"]} == {"ref0", "ref1"}
    assert len(calls["mt"]) == -(-40 // fit.MEASURE_ROWS)
