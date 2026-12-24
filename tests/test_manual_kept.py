"""A translation fixed by hand isn't overwritten by an automatic one that was already on its way."""

import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from vt import jsonio
from vt.session import Session
from vt.session_dub import DubMixin
from vt.session_library import LibraryMixin
from vt.store import Store
from vt.vaults import RoutedStore, Vaults

VID, MINE = "vid00000001", "Hoy hacemos un pan casero en casa."


class Translator:
    """Translates slowly: the test fixes a sentence while the batch is on its way."""

    def __init__(self):
        self.asked, self.go = threading.Event(), threading.Event()

    def name_for(self, lang):
        return "opus"

    def prepare(self, lang):
        pass

    def translate_many(self, texts, glossary=None, src="en"):
        self.asked.set()
        assert self.go.wait(5)
        return [f"auto {t}" for t in texts]


@pytest.fixture
def tr(tmp_path):
    t = Store(tmp_path).open(VID, "x.mp4")
    t.set_lang("en")
    for i, text in enumerate(("One.", "Two.", "Three.")):
        t.add_segment(i * 2.0, i * 2.0 + 1.5, text, f"viejo {text}", "otro")
    t.save()
    return t


def session(cls, tr, sent):
    async def send_json(m):
        sent.append(m)
    s = cls.__new__(cls)
    s.__dict__.update(tr=tr, translator=Translator(), gpu=ThreadPoolExecutor(1), dubber=None, processor=None,
                      res=SimpleNamespace(run=lambda parts, fn, *a: fn(*a)), ws=SimpleNamespace(send_json=send_json),
                      notify=sent.append, _gl=lambda t: None)
    return s


async def edit_meanwhile(s, tr, job):
    task = asyncio.create_task(job)
    assert await asyncio.to_thread(s.translator.asked.wait, 5)
    seg = tr.segments[1]  # what the sentence editor does (vt/session_edit.py)
    tr.set_translation(seg["id"], MINE, "manual")
    s.translator.go.set()
    await task


def check(tr, sent):
    seg = tr.segments[1]
    assert seg["translation"] == MINE and seg["manual"] and seg["tr_model"] == "manual"
    assert [tr.segments[i]["translation"] for i in (0, 2)] == ["auto One.", "auto Three."]
    shown = {i["id"]: i["translation"] for m in sent for i in (m.get("msg") or m).get("items", [])}
    assert shown.get(seg["id"], MINE) == MINE  # the tab doesn't show the automatic one either


def test_retranslating_with_another_model(tr):
    sent = []
    s = session(DubMixin, tr, sent)
    asyncio.run(asyncio.wait_for(edit_meanwhile(s, tr, s._translate_stale(tr)), 10))
    check(tr, sent)


def test_applying_the_glossary(tr):
    sent = []
    s = session(LibraryMixin, tr, sent)
    s.vault = SimpleNamespace(glossary=SimpleNamespace(matches=lambda text, changed: True),
                              store=SimpleNamespace(root=tr.path.parent, open=lambda vid: tr),
                              library=SimpleNamespace(data={"videos": {VID: {}}}))
    asyncio.run(asyncio.wait_for(edit_meanwhile(s, tr, s._retranslate([])), 10))
    check(tr, sent)


def test_correcting_again_by_hand(tr):
    sid = tr.segments[0]["id"]
    assert tr.set_translation(sid, "uno", "manual") and tr.set_translation(sid, "dos", "manual")
    assert not tr.set_translation(sid, "auto", "opus")
    assert tr.segments[0]["translation"] == "dos"


def mine(tr):
    tr.set_translation(2, MINE, "manual")
    return tr.segments[1]


def test_another_target_language_and_back(tr):
    seg = mine(tr)
    seg.update(dub={"file": "a", "text": MINE}, takes=[{"file": "b"}])
    before = dict(seg)
    assert tr.use_target("pt") and not tr.segments[1].get("manual") and tr.segments[1]["translation"] is None
    assert tr.use_target("es")
    assert {k: v for k, v in tr.segments[1].items() if k != "alt"} == before
    assert seg not in tr.stale("opus") and not tr.set_translation(2, "auto", "opus")


def test_a_mark_lost_by_an_earlier_version_comes_back(tr):
    seg = mine(tr)
    del seg["manual"]
    seg.update(translation="acortada", rev={"draft": MINE}, fit={"draft": "revisada"}, dub={"text": "acortada"})
    tr.segments[0].update(tr_model="manual", dub={"text": tr.segments[0]["translation"]})
    tr.save()
    again = Store(tr.path.parent).open(VID).segments
    assert again[1]["translation"] == MINE and again[1]["manual"] and "dub" not in again[1]  # what the person wrote
    assert again[0]["manual"] and again[0]["dub"] and not again[2].get("manual")


def test_an_answer_in_the_previous_target_language_is_dropped(tr):
    sent, s = [], None
    s = session(DubMixin, tr, sent)

    async def go():
        task = asyncio.create_task(s._translate_stale(tr))
        assert await asyncio.to_thread(s.translator.asked.wait, 5)
        tr.use_target("pt")
        s.tr = None  # a single batch
        s.translator.go.set()
        await task
    asyncio.run(asyncio.wait_for(go(), 10))
    assert [x["translation"] for x in tr.segments] == [None] * 3 and not sent[0]["items"]


@pytest.mark.parametrize("change", [lambda t: t.set_lang("pt"), lambda t: t.redetect("pt")])
def test_another_spoken_language_keeps_what_the_person_wrote(tr, change):
    mine(tr)
    tr.add_comment(3, "ojo aquí")
    assert change(tr) and not tr.segments and not tr.comments
    tr.add_segment(0, 6, "Um, dois, três.", "Uno, dos, tres.", "opus")
    assert tr.settle()
    texts = [c["text"] for notes in tr.comments.values() for c in notes]
    assert "ojo aquí" in texts and any(MINE in x for x in texts)


def test_saving_does_not_hold_back_an_edit(tr, monkeypatch):
    from vt import jsonio
    writing, go = threading.Event(), threading.Event()
    real = jsonio.write_atomic

    def slow(path, text):
        writing.set()
        assert go.wait(5)
        real(path, text)
    monkeypatch.setattr(jsonio, "write_atomic", slow)
    threads = [threading.Thread(target=tr.save)]
    threads[0].start()
    assert writing.wait(5)
    edit = threading.Thread(target=mine, args=(tr,))
    edit.start()
    edit.join(2)
    held = edit.is_alive()
    threads.append(threading.Thread(target=tr.save))
    threads[1].start()
    go.set()
    for t in threads:
        t.join(5)
    assert not held and Store(tr.path.parent).open(VID).segments[1]["translation"] == MINE  # the last save, at the end


class Voice:
    """A voice engine that is slow: the sentence is fixed while it says it."""

    engine, last = "omnivoice", {}

    def __init__(self):
        self.asked, self.go, self.said = threading.Event(), threading.Event(), []

    def synth(self, text, **kw):
        import numpy as np
        self.said.append(text)
        self.asked.set()
        assert self.go.wait(5)
        return 0.1 * np.sin(np.arange(24000) / 20).astype(np.float32), 24000, 0.0


@pytest.fixture
def dubber():
    from vt.dub import Dubber
    d = Dubber.__new__(Dubber)
    d.tts, d.timing, d.max_slowdown, d.max_rate, d.tts_params = Voice(), "natural", 1, 1.25, {}
    d.voices = lambda tr: SimpleNamespace(ref_for=lambda spk: (None, None))
    return d


def test_the_voice_remembers_what_it_said(tr, dubber):
    from vt.processor import Processor
    p = Processor.__new__(Processor)
    p.dubber, p.res, p.tts_exec = dubber, SimpleNamespace(run_queued=lambda parts, fn, *a: fn(*a)), ThreadPoolExecutor(1)
    p.notify, p._url, p.focus = (lambda m: None), (lambda vid, path: path), {"vid": None, "t": 0.0}
    seg = tr.segments[1]
    job = p._dub(tr, VID, seg, None, set())
    assert dubber.tts.asked.wait(5)
    mine(tr)
    dubber.tts.go.set()
    job.result(5)
    assert seg["dub"]["text"] == "viejo Two." != seg["translation"]  # that way it is known that the fix still has to be dubbed


def test_a_correction_made_while_its_voice_is_generated_is_said(tr, dubber):
    sent = []
    s = session(DubMixin, tr, sent)
    s.__dict__.update(dubber=dubber, tts_exec=ThreadPoolExecutor(1), dub_pending={}, dub_event=asyncio.Event(), playhead=0,
                      _dub_seq=0, _vault_of=lambda vid: SimpleNamespace(url=lambda p: p))
    seg = tr.segments[1]

    async def go():
        worker = asyncio.create_task(s._dub_worker())
        s._queue_dub(1, tr, seg, None)
        assert await asyncio.to_thread(dubber.tts.asked.wait, 5)
        mine(tr)
        s._queue_dub(0, tr, seg, None)
        dubber.tts.go.set()
        while len([m for m in sent if m["type"] == "dub"]) < 2:
            await asyncio.sleep(0.01)
        worker.cancel()
    asyncio.run(asyncio.wait_for(go(), 10))
    assert dubber.tts.said == ["viejo Two.", MINE] and seg["dub"]["text"] == MINE


def test_closing_the_tab_leaves_the_voice_to_the_queue(tr):
    added = []
    s = session(DubMixin, tr, [])
    s.dubber, s.processor = object(), SimpleNamespace(add=added.append)
    s.vaults = SimpleNamespace(of=lambda vid: SimpleNamespace(library=SimpleNamespace(data={"videos": {VID: {"media": "m"}}})))
    s._finish_voices()
    assert not added
    mine(tr)["dub"] = {"text": "viejo Two."}
    s._finish_voices()
    assert added == [VID]


def test_a_mark_lost_in_another_target_language_comes_back(tr):
    tr.segments[1]["alt"] = {"pt": {"translation": "revisada", "tr_model": "manual", "rev": {"draft": "MINHA"}, "dub": {"file": "x"}}}
    tr.repair()
    tr.use_target("pt")
    assert tr.segments[1]["translation"] == "MINHA" and tr.segments[1]["manual"] and not tr.segments[1].get("dub")


@pytest.mark.parametrize("gone", ["delete", "forget"])
def test_a_deleted_video_does_not_come_back(tmp_path, monkeypatch, gone):
    store = Store(tmp_path / "t")
    t = store.open(VID)
    t.save()
    writing, go, real = threading.Event(), threading.Event(), jsonio.write_atomic

    def slow(path, text):
        writing.set()
        assert go.wait(5)
        real(path, text)
    monkeypatch.setattr(jsonio, "write_atomic", slow)
    saver = threading.Thread(target=t.save)
    saver.start()
    assert writing.wait(5)
    threading.Timer(0.05, go.set).start()
    getattr(store, gone)(VID)  # waits for what was being saved
    t.path.unlink(missing_ok=True)  # the trash moves it right after
    saver.join()
    t.save()
    assert not t.path.exists()


def editor(vaults, vid, sent):
    async def send_json(m):
        sent.append(m)
    s = Session.__new__(Session)
    s.__dict__.update(vaults=vaults, vault=vaults.main, dubber=None, processor=None, notify=lambda m: None,
                      ws=SimpleNamespace(send_json=send_json))
    s._store = RoutedStore(vaults, lambda: s.vault)
    s.tr = s.store.open(vid)
    return s


def test_a_correction_after_moving_the_video_is_saved(tmp_path):
    vaults = Vaults(tmp_path / "data")
    other = vaults.create("Otra", str(tmp_path / "otra"))
    vaults.main.library.register(VID, title="x")
    t = vaults.main.store.open(VID)
    t.set_lang("en")
    t.add_segment(0, 2, "One.", "auto", "opus")
    s = editor(vaults, VID, [])
    assert vaults.move([VID], other.id) == (1, 0)
    asyncio.run(s._seg_edit({"video": VID, "seg": 1, "translation": MINE}))
    assert json.loads((other.root / "transcripts" / f"{VID}.json").read_text("utf-8"))["segments"][0]["translation"] == MINE
    assert not (vaults.main.root / "transcripts" / f"{VID}.json").exists()


def test_the_editor_says_when_a_correction_was_not_saved(tmp_path):
    vaults = Vaults(tmp_path / "data")
    vaults.main.library.register(VID, title="x")
    vaults.main.store.open(VID).set_lang("en")
    sent = []
    asyncio.run(editor(vaults, VID, sent)._seg_edit({"video": VID, "seg": 7, "translation": MINE, "takes": 3}))
    assert sent[0] == {"type": "takes", "id": 7, "items": []} and sent[1]["type"] == "edit_lost"
