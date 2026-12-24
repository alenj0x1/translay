"""El reloj de la tarjeta mientras trabaja el agente (vt/gpuclock.py): un pedido compartido, que se suelta siempre."""

import ctypes
import threading
import time
from types import SimpleNamespace

import pytest

from vt import agentsvc, gpuclock
from vt.resources import Resources


@pytest.fixture
def boosts(monkeypatch):
    made = []

    class Fake:
        def __init__(self):
            made.append(self)
            self.open = True

        def renew(self):
            return self.open

        def close(self):
            self.open = False
    monkeypatch.setattr(gpuclock, "_Boost", Fake)
    monkeypatch.setattr(gpuclock.sys, "platform", "win32")
    monkeypatch.setattr(gpuclock, "LINGER_S", 0.05)
    yield made
    wait_released(made)


def wait_for(ok):
    end = time.monotonic() + 3
    while not ok() and time.monotonic() < end:
        time.sleep(0.005)
    return ok()


def wait_released(made):
    assert wait_for(lambda: not any(b.open for b in made)) and gpuclock._holders == 0


def test_structures_match_the_headers():
    assert ctypes.sizeof(gpuclock._SleepMode) == 44  # NV_SET_SLEEP_MODE_PARAMS_V1
    assert gpuclock._SleepMode.boost.offset == 5 and gpuclock._SleepMode.interval_us.offset == 8
    if ctypes.sizeof(ctypes.c_void_p) == 8 and ctypes.sizeof(ctypes.c_wchar) == 2:
        assert ctypes.sizeof(gpuclock._AdapterDesc) == 312  # DXGI_ADAPTER_DESC1


def test_nested_holds_share_one_request(boosts):
    with gpuclock.hold():
        with gpuclock.hold():
            assert wait_for(lambda: len(boosts) == 1)
        time.sleep(0.1)
        assert boosts[0].open
    wait_released(boosts)
    with gpuclock.hold():
        assert wait_for(lambda: len(boosts) == 2)


def test_one_sentence_after_another_keeps_the_request(boosts, monkeypatch):
    monkeypatch.setattr(gpuclock, "LINGER_S", 0.3)
    for _ in range(3):
        with gpuclock.hold():
            assert wait_for(lambda: boosts)
        assert boosts[0].open
    with gpuclock.hold():
        time.sleep(0.5)  # una frase más larga que la espera: la cuenta anterior no lo suelta en medio
        assert boosts[0].open
    assert len(boosts) == 1


def test_released_when_the_work_fails(boosts):
    with pytest.raises(ValueError):
        with gpuclock.hold():
            assert wait_for(lambda: boosts)
            raise ValueError
    wait_released(boosts)


def test_a_machine_that_cannot_keeps_working(monkeypatch):
    tries = []

    def refused():
        tries.append(1)
        raise OSError
    monkeypatch.setattr(gpuclock, "_Boost", refused)
    monkeypatch.setattr(gpuclock.sys, "platform", "win32")
    monkeypatch.setattr(gpuclock, "RETRY_S", 0.2)
    with gpuclock.hold():
        assert wait_for(lambda: tries)
        time.sleep(0.05)
        assert len(tries) == 1  # no insiste en cada frase…
        assert wait_for(lambda: len(tries) > 1)  # …pero un fallo pasajero no lo apaga hasta reiniciar
    assert gpuclock._holders == 0
    time.sleep(0.3)  # el hilo vuelve a esperar


def test_a_stuck_driver_does_not_stop_the_work(boosts, monkeypatch):
    stuck = threading.Event()
    fake = gpuclock._Boost
    monkeypatch.setattr(gpuclock, "_Boost", lambda: (stuck.wait(5), fake())[1])
    t = time.monotonic()
    with gpuclock.hold():
        for _ in range(20):
            with gpuclock.hold():
                pass
        assert time.monotonic() - t < 0.5 and not boosts
        stuck.set()
        assert wait_for(lambda: boosts)


def test_a_request_the_driver_forgot_is_made_again(boosts, monkeypatch):
    monkeypatch.setattr(gpuclock, "RENEW_S", 0.05)
    with gpuclock.hold():
        assert wait_for(lambda: boosts)
        boosts[0].open = False  # el driver se reinició
        assert wait_for(lambda: len(boosts) == 2 and boosts[1].open)


def test_the_device_is_released_when_the_driver_fails(monkeypatch):
    released = []
    monkeypatch.setattr(gpuclock, "_release", released.append)
    b = gpuclock._Boost.__new__(gpuclock._Boost)
    b.device, b._set = 7, lambda device, p: 1 / 0
    with pytest.raises(ZeroDivisionError):
        b.close()
    assert released == [7] and b.device is None


@pytest.mark.parametrize("plan,held", [("gpu-big", 1), ("gpu", 1), ("igpu", 0), ("cpu", 0)])
def test_only_on_a_dedicated_card(boosts, monkeypatch, plan, held):
    svc = agentsvc.AgentService.__new__(agentsvc.AgentService)
    monkeypatch.setattr(svc, "_complete", lambda *a: [SimpleNamespace(open=wait_for(lambda: any(b.open for b in boosts)) if held else bool(boosts))], raising=False)
    got = svc.complete("v", [[]], plan={"plan": plan})
    assert len(boosts) == held and got[0].open == bool(held)


@pytest.mark.parametrize("part", ["asr", "mt", "tts"])
def test_every_turn_of_the_queue(boosts, part):
    """Reconocer, traducir y dar voz piden el reloj; sin NVIDIA dedicada (Resources.clock sin tocar), nadie lo pide."""
    model = SimpleNamespace(load=lambda: None, unload=lambda: None, onload=lambda: None, offload=lambda **k: None)
    res = Resources(model, model, model)
    res.run((part,), time.sleep, 0.05)
    assert not boosts
    res.clock = gpuclock.hold
    assert res.run((part,), lambda: wait_for(lambda: boosts)) and len(boosts) == 1
    with pytest.raises(ZeroDivisionError):
        res.run((part,), lambda: 1 / 0)
    assert wait_for(lambda: not any(b.open for b in boosts)) and gpuclock._holders == 0


def test_without_a_thread_the_work_goes_on(boosts, monkeypatch):
    monkeypatch.setattr(gpuclock, "_thread", None)

    class NoThreads:
        def __init__(self, **k):
            pass

        def start(self):
            raise RuntimeError("can't start new thread")
    with monkeypatch.context() as m:
        m.setattr(gpuclock.threading, "Thread", NoThreads)
        with gpuclock.hold():
            pass
    assert gpuclock._holders == 0 and gpuclock._thread is None
    with gpuclock.hold():  # la próxima vez sí
        assert wait_for(lambda: boosts)
