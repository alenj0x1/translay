"""El reloj de la tarjeta mientras trabaja el agente (vt/gpuclock.py): un pedido compartido, que se suelta siempre."""

import ctypes
import threading
import time
from types import SimpleNamespace

import pytest

from vt import agentsvc, gpuclock
from vt.resources import Resources, Turn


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
    monkeypatch.setattr(gpuclock, "CHECK_S", 0.01)
    gpuclock.set_level(5)
    yield made
    wait_released(made)
    gpuclock.set_level(3)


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
    monkeypatch.setattr(gpuclock, "_level", 5)  # sin tope: que no dependa de la temperatura real de la tarjeta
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


def test_low_never_asks_and_a_change_applies_at_once(boosts):
    gpuclock.set_level(2)
    with gpuclock.hold():
        time.sleep(0.08)
        assert not boosts
        gpuclock.set_level(5)  # a mitad del trabajo
        assert wait_for(lambda: any(b.open for b in boosts))
        gpuclock.set_level(2)
        assert wait_for(lambda: not any(b.open for b in boosts))
        time.sleep(0.05)
        assert len(boosts) == 1


def test_balanced_follows_the_temperature(boosts, monkeypatch):
    temp = [50]
    monkeypatch.setattr(gpuclock, "_read", lambda: temp[0])
    gpuclock.set_level(3)
    with gpuclock.hold():
        assert wait_for(lambda: any(b.open for b in boosts))
        temp[0] = 60
        assert wait_for(lambda: not any(b.open for b in boosts))
        temp[0] = 57  # todavía no bajó lo suficiente
        time.sleep(0.08)
        assert not any(b.open for b in boosts)
        temp[0] = 56
        assert wait_for(lambda: any(b.open for b in boosts)) and len(boosts) == 2


def test_balanced_without_a_thermometer_leaves_the_driver_alone(boosts, monkeypatch):
    monkeypatch.setattr(gpuclock, "_read", None)
    monkeypatch.setattr(gpuclock, "_thermometer", lambda: 1 / 0)
    gpuclock.set_level(3)
    with gpuclock.hold():
        time.sleep(0.08)
        assert not boosts


def test_the_queue_rests_but_never_makes_the_person_wait():
    model = SimpleNamespace(load=lambda: None, unload=lambda: None, onload=lambda: None, offload=lambda **k: None)
    res = Resources(model, model, model)
    gpuclock.set_level(1)
    res.rest = gpuclock.rest

    def took(run, work=0.15):
        t = time.perf_counter()
        run(("mt",), time.sleep, work)
        return time.perf_counter() - t
    try:
        assert took(res.run) < 0.25  # lo que pide la persona, sin descanso
        assert took(res.run_queued) >= 0.29  # la cola, tanto descanso como trabajo
        queued = threading.Thread(target=took, args=(res.run_queued, 1.0))
        queued.start()
        time.sleep(1.05)  # ya calculó y está descansando
        assert took(res.run, 0.05) < 0.3
        queued.join()
        with Turn("gpu") as gpu:  # y por el mismo hilo que está descansando
            gpu.res = res
            gpu.submit(res.run_queued, ("mt",), time.sleep, 1.0)
            time.sleep(1.05)
            t = time.perf_counter()
            gpu.submit(res.run, ("mt",), time.sleep, 0.05).result()
            assert time.perf_counter() - t < 0.3
        assert res._waiting == 0
        gpuclock.set_level(2)
        assert took(res.run_queued) < 0.25
    finally:
        gpuclock.set_level(3)


def test_the_request_is_renewed(boosts, monkeypatch):
    monkeypatch.setattr(gpuclock, "RENEW_S", 0.02)
    with gpuclock.hold():
        assert wait_for(lambda: boosts)
        boosts[0].open = False  # el driver se reinició: el pedido viejo ya no existe
        assert wait_for(lambda: len(boosts) == 2 and boosts[1].open)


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
