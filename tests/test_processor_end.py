"""Cómo termina un trabajo de la cola (vt/processor.py): lo que se da por hecho y lo que se guarda.

    python -m pytest tests/test_processor_end.py
"""

import json
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from types import SimpleNamespace as NS

import numpy as np
import pytest

from vt import processor as P
from vt.store import Store
from vt.streaming import Segment

VID, LONG = "vid00000001", "Long sentence with much more in it."


class Recognizer:
    """Reconoce los 12 s como una sola frase."""

    def __init__(self, asr, language=None, hint=""):
        self.reset(0.0)

    def reset(self, t):
        self._started, self.start_t, self.final_t = False, t, t

    def feed(self, pos, audio):
        if not self._started:
            self._started, self.start_t = True, pos
        self.end = pos + len(audio) / 16000

    def ready(self):
        return False

    def abort(self):
        return []

    def flush(self):
        self.final_t = self.end
        return [Segment(start=0.0, end=12.0, text=LONG, audio=np.zeros(10, np.float32))]


@pytest.fixture
def job(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "StreamingTranscriber", Recognizer)
    store = Store(tmp_path / "transcripts")
    tr = store.open(VID)
    tr.set_lang("en")

    def run(while_dubbing=lambda: None, sent=None):
        p = P.Processor.__new__(P.Processor)
        p.__dict__.update(library=NS(data={"videos": {VID: {"duration": 12, "title": "x"}}}, set_field=lambda *a, **k: None),
                          store=store, screen=None, asr=None, gpu=ThreadPoolExecutor(1), _last_note=time.time(),
                          translator=NS(prepare=lambda lang: None, name_for=lambda lang: "opus",
                                        translate=lambda s, glossary=None, src="en": "auto"),
                          res=NS(run_queued=lambda w, f, *a: f(*a), touch=lambda: None),
                          notify=(sent if sent is not None else []).append, focus={"vid": None, "t": 0},
                          dubber=NS(identify=lambda *a: 1, relabel=lambda tr: [], loudness=lambda a: None, tts=NS(engine="e")),
                          _load_audio=lambda v: np.zeros(12 * 16000, np.float32), _vault=lambda v: None,
                          _interrupt=lambda *a: False, _bg=lambda *a: None, _broadcast=lambda: None)

        def dub(*a):
            f = Future()
            threading.Timer(0.05, lambda: (while_dubbing(), f.set_result(None))).start()
            return f
        p._dub = dub
        return p._process(VID, 0.0)
    return NS(run=run, tr=tr, disk=lambda: json.loads((store.root / f"{VID}.json").read_text("utf-8")))


def test_speech_around_a_correction_is_heard(job):
    """Una corrección de 2 s dentro de una frase de 12: antes la frase se descartaba y sus otros 10 s, dados por hechos."""
    job.tr.add_segment(5, 7, "Yes.", "Sí", "opus")
    job.tr.set_translation(1, "Claro.", "manual")
    job.tr.add_comment(1, "mi nota")
    sent = []
    assert job.run(sent=sent)
    seg, = job.tr.segments
    assert seg["text"] == LONG and job.tr.covered == [[0.0, 12.0]]
    assert [c["text"] for c in job.disk()["comments"][str(seg["id"])]] == ["mi nota", "Corrección anterior: Claro."]
    assert [m["comments"] for m in sent if m["type"] == "comments"][-1] == job.tr.comments


def test_the_same_sentence_keeps_the_correction(job):
    job.tr.add_segment(0.5, 11.5, LONG, "x", "opus")
    job.tr.set_translation(1, "La mía.", "manual")
    assert job.run()
    assert [(s["id"], s["translation"]) for s in job.tr.segments] == [(1, "La mía.")]


def test_the_same_words_in_a_longer_stretch_keep_the_correction(job):
    job.tr.add_segment(3, 11, LONG, "x", "opus")
    job.tr.set_translation(1, "La mía.", "manual")
    assert job.run()
    seg, = job.tr.segments
    assert seg["start"] == 0 and seg["translation"] == "La mía." and seg["manual"] and not job.tr.comments


def test_another_target_language_at_the_end_is_not_finished(job):
    assert not job.run(while_dubbing=lambda: job.tr.use_target("pt"))


@pytest.mark.parametrize("change", [lambda t: t.set_lang("pt"), lambda t: t.restart()])
def test_what_moves_to_the_new_sentences_is_saved(job, change):
    job.tr.add_segment(0, 4, "Otra cosa.", "x", "opus")
    job.tr.set_translation(1, "La mía.", "manual")
    job.tr.add_comment(1, "mi nota")
    change(job.tr)
    assert job.run()
    data = job.disk()
    assert "carry" not in data and [len(c) for c in data["comments"].values()] == [2]
