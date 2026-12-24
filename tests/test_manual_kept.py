"""Una traducción corregida a mano no la pisa una automática que ya estaba en camino."""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from vt.session_dub import DubMixin
from vt.session_library import LibraryMixin
from vt.store import Store

VID, MINE = "vid00000001", "Hoy hacemos un pan casero en casa."


class Translator:
    """Traduce despacio: la prueba corrige una frase mientras el lote está en camino."""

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
    seg = tr.segments[1]  # lo que hace el editor de frases (vt/session_edit.py)
    tr.set_translation(seg["id"], MINE, "manual")
    s.translator.go.set()
    await task


def check(tr, sent):
    seg = tr.segments[1]
    assert seg["translation"] == MINE and seg["manual"] and seg["tr_model"] == "manual"
    assert [tr.segments[i]["translation"] for i in (0, 2)] == ["auto One.", "auto Three."]
    shown = {i["id"]: i["translation"] for m in sent for i in (m.get("msg") or m).get("items", [])}
    assert shown.get(seg["id"], MINE) == MINE  # la pestaña tampoco muestra la automática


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
