"""El reloj de la tarjeta mientras trabaja el agente (vt/gpuclock.py): un pedido compartido, que se suelta siempre."""

import ctypes
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from vt import agentsvc, fit, gpuclock


@pytest.fixture
def boosts(monkeypatch):
    made = []

    class Fake:
        def __init__(self):
            made.append(self)
            self.open = True

        def close(self):
            self.open = False
    monkeypatch.setattr(gpuclock, "_Boost", Fake)
    monkeypatch.setattr(gpuclock, "_unavailable", False)
    monkeypatch.setattr(gpuclock.sys, "platform", "win32")
    monkeypatch.setattr(gpuclock, "LINGER_S", 0.05)
    yield made
    wait_released(made)


def wait_released(made):
    end = time.monotonic() + 3
    while any(b.open for b in made) and time.monotonic() < end:
        time.sleep(0.01)
    assert not any(b.open for b in made) and gpuclock._holders == 0


def test_structures_match_the_headers():
    assert ctypes.sizeof(gpuclock._SleepMode) == 44  # NV_SET_SLEEP_MODE_PARAMS_V1
    assert gpuclock._SleepMode.boost.offset == 5 and gpuclock._SleepMode.interval_us.offset == 8
    if ctypes.sizeof(ctypes.c_void_p) == 8 and ctypes.sizeof(ctypes.c_wchar) == 2:
        assert ctypes.sizeof(gpuclock._AdapterDesc) == 312  # DXGI_ADAPTER_DESC1


def test_nested_holds_share_one_request(boosts):
    with gpuclock.hold():
        with gpuclock.hold():
            assert len(boosts) == 1
        assert boosts[0].open
    wait_released(boosts)
    with gpuclock.hold():
        assert len(boosts) == 2


def test_one_sentence_after_another_keeps_the_request(boosts, monkeypatch):
    monkeypatch.setattr(gpuclock, "LINGER_S", 0.3)
    for _ in range(3):
        with gpuclock.hold():
            time.sleep(0.02)
        assert boosts[0].open
    with gpuclock.hold():
        time.sleep(0.5)  # una frase más larga que la espera: la cuenta anterior no lo suelta en medio
        assert boosts[0].open
    assert len(boosts) == 1


def test_released_when_the_work_fails(boosts):
    with pytest.raises(ValueError):
        with gpuclock.hold():
            raise ValueError
    wait_released(boosts)


def test_a_machine_that_cannot_keeps_working(monkeypatch):
    tries = []

    def refused():
        tries.append(1)
        raise OSError
    monkeypatch.setattr(gpuclock, "_Boost", refused)
    monkeypatch.setattr(gpuclock, "_unavailable", False)
    monkeypatch.setattr(gpuclock.sys, "platform", "win32")
    for _ in range(2):
        with gpuclock.hold():
            pass
    assert len(tries) == 1 and gpuclock._holders == 0


@pytest.mark.parametrize("plan,held", [("gpu-big", 1), ("gpu", 1), ("igpu", 0), ("cpu", 0)])
def test_only_on_a_dedicated_card(boosts, monkeypatch, plan, held):
    svc = agentsvc.AgentService.__new__(agentsvc.AgentService)
    monkeypatch.setattr(svc, "_complete", lambda *a: [SimpleNamespace(open=any(b.open for b in boosts))], raising=False)
    got = svc.complete("v", [[]], plan={"plan": plan})
    assert len(boosts) == held and got[0].open == bool(held)


@pytest.mark.parametrize("device,held", [("cuda", 1), ("cpu", 0)])
def test_the_voice_of_the_final_pass(boosts, device, held):
    f = fit.Fitter.__new__(fit.Fitter)
    f._vid, f.queue_busy = "v", lambda vid: False
    f.dubber = SimpleNamespace(tts=SimpleNamespace(device=device))
    f.tts_exec, f.res = ThreadPoolExecutor(1), SimpleNamespace(run=lambda parts, fn: fn())
    assert f._voice(lambda: [b.open for b in boosts]) == [True] * held
