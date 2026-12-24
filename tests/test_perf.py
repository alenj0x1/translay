"""«En vivo», el estado y los avisos de cada perfil según el uso elegido para la tarjeta (vt/profiles.py, vt/perf.py)."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vt import perf, profiles


def pc(gb: float, **gpu) -> dict:
    return {"gpu": {"name": "NVIDIA GeForce RTX", "vram_total_mb": int(gb * 1024), "vram_free_mb": 4000, **gpu},
            "ram": {"total_mb": 32768, "available_mb": 16000}, "cpu": {"threads": 16}}


def rows(hw, level=None) -> dict:
    return {r["id"]: r for r in profiles.evaluate(hw, level=level)}


@pytest.fixture
def make(monkeypatch):
    monkeypatch.setattr(profiles.sys, "platform", "win32")

    def build(hw, level, active, choice="auto"):
        p = perf.Perf(SimpleNamespace(values={"gpu_level": level, "perf_profile": choice}), active=active)
        monkeypatch.setattr(p, "hw", lambda: hw)
        return p
    return build


def test_live_follows_the_card_level():
    top, low = rows(pc(4), 5)["ligero"], rows(pc(4), 2)["ligero"]
    assert top["live"] and top["state"] == "limite" and top["wait_s"]
    assert not low["live"] and low["state"] == "forzado" and low["wait_s"] is None
    assert low["speed"] == top["speed"] and low["minutes_per_10"] == top["minutes_per_10"]  # la interfaz les aplica el nivel


def test_starting_live_takes_longer_with_less_card():
    a, b = rows(pc(8), 5)["calidad"], rows(pc(8), 2)["calidad"]
    assert a["live"] and b["live"] and b["wait_s"] > a["wait_s"] and b["live_speed"] < a["live_speed"]


def test_minimum_does_not_pause_the_video_being_watched():
    assert rows(pc(8), 1)["calidad"]["live_speed"] == rows(pc(8), 2)["calidad"]["live_speed"]


def test_level_does_not_count_where_it_cannot_be_chosen(monkeypatch):
    monkeypatch.setattr(profiles.sys, "platform", "win32")
    assert profiles.gpu_level(pc(8), 2) == 2
    assert profiles.gpu_level(pc(8, unified=True), 2) is None
    assert profiles.gpu_level({"gpu": None}, 2) is None
    monkeypatch.setattr(profiles.sys, "platform", "linux")
    assert profiles.gpu_level(pc(8), 2) is None
    cpu = {"gpu": None, "ram": {"total_mb": 32768}, "cpu": {"threads": 8}}
    assert rows(cpu, 1) == rows(cpu)


def test_lowering_the_card_keeps_the_automatic_profile(make):
    for level in profiles.GPU_LEVELS:
        assert make(pc(4), level, "ligero").wanted() == "ligero"


def test_warns_which_level_is_enough_to_watch_live(make):
    msg = make(pc(4), 2, "ligero").public()
    texts = [a["text"] for a in msg["alerts"]]
    assert any("Bajo" in x and "Súbelo a Equilibrado" in x and "0.78" in x for x in texts), texts
    assert not any("ver en vivo" in a["text"] for a in make(pc(4), 3, "ligero").public()["alerts"])


def test_suggests_another_profile_when_no_level_is_enough(make):
    texts = [a["text"] for a in make(pc(4), 2, "calidad", "calidad").public()["alerts"]]
    assert any("Prueba con «Solo subtítulos»" in x for x in texts), texts  # lo que se ve en vivo con ese nivel
