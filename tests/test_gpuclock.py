"""El reloj de la tarjeta mientras trabaja el agente (vt/gpuclock.py): un pedido compartido, que se suelta siempre."""

import ctypes
from types import SimpleNamespace

import pytest

from vt import agentsvc, gpuclock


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
    return made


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
    assert not boosts[0].open
    with gpuclock.hold():
        assert len(boosts) == 2


def test_released_when_the_work_fails(boosts):
    with pytest.raises(ValueError):
        with gpuclock.hold():
            raise ValueError
    assert not boosts[0].open and gpuclock._holders == 0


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
    assert len(boosts) == held and got[0].open == bool(held) and not any(b.open for b in boosts)
