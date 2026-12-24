"""Moving a video, deleting it or bringing it back while a tab has it open: the good transcript is never lost.

    python -m pytest tests/test_moving.py
"""

import asyncio
import json
import shutil
from types import SimpleNamespace as NS

import pytest

from vt import store as store_mod, trash, vaults as vaults_mod
from vt.jsonio import write_atomic as real
from vt.processor import Processor
from vt.session import Session
from vt.trash import Trash
from vt.vaults import RoutedStore, Vaults

VID, MINE = "vid00000001", "LA CORRECCIÓN"


@pytest.fixture
def w(tmp_path):
    vs = Vaults(tmp_path / "data")
    b = vs.create("B", str(tmp_path / "B"))
    vs.main.library.register(VID, title="x", duration=60)
    t = vs.main.store.open(VID)
    t.set_lang("en")
    t.add_segment(0, 3, "Hello there.", "auto", "opus")
    t.set_translation(1, MINE, "manual")  # not saved yet
    sent = []

    async def send_json(m):
        sent.append(m)
    s = Session.__new__(Session)
    s.__dict__.update(vaults=vs, vault=vs.main, dubber=None, processor=None, notify=lambda m: None, tr=t,
                      ws=NS(send_json=send_json))
    s._store = RoutedStore(vs, lambda: s.vault)

    def edit(text):
        sent.clear()
        asyncio.run(s._seg_edit({"video": VID, "seg": 1, "translation": text}))
        return [m["type"] for m in sent]

    def disk(vault):
        f = vault.root / "transcripts" / f"{VID}.json"
        return [x["translation"] for x in json.loads(f.read_text("utf-8"))["segments"]] if f.exists() else None
    return NS(vs=vs, a=vs.main, b=b, s=s, edit=edit, disk=disk, sent=sent)


def busy(monkeypatch, where, name, act):
    """`act` happens right after moving the transcript, with the other files still on their way."""
    real, done = getattr(where, name), []

    def slow(src, dst):
        r = real(src, dst)
        if str(src).endswith(f"{VID}.json") and not done:
            done.append(1)
            act()
        return r
    monkeypatch.setattr(where, name, slow)
    return done


def test_a_tab_working_while_the_video_moves(w, monkeypatch):
    answers = []

    def act():
        w.s._reopen_moved()  # any message from the tab
        w.vs.store.open(VID).save()  # the library list opens each video; another saves it
        w.b.store.open(VID).save()
        answers.append(w.edit("EN MEDIO"))
    done = busy(monkeypatch, vaults_mod.shutil, "move", act)
    assert w.vs.move([VID], w.b.id) == (1, 0) and done
    assert answers == [["takes", "edit_lost"]] and "mudando" in w.sent[1]["error"]  # it wasn't saved, and it says so
    assert w.disk(w.a) is None and w.disk(w.b) == [MINE]
    assert w.edit("DESPUÉS") == ["translations"] and w.disk(w.b) == ["DESPUÉS"]
    assert w.vs.move([VID], w.a.id) == (1, 0) and w.disk(w.a) == ["DESPUÉS"]
    assert w.vs.store.open(VID).segments[0]["translation"] == "DESPUÉS"


def test_a_move_that_fails_leaves_everything(w, monkeypatch):
    real = shutil.move

    def fail(src, dst):
        if str(src).endswith(".screen.json") and "data" in str(src):
            raise PermissionError
        return real(src, dst)
    (w.a.root / "transcripts" / f"{VID}.screen.json").write_text("{}", "utf-8")
    monkeypatch.setattr(vaults_mod.shutil, "move", fail)
    assert w.vs.move([VID], w.b.id) == (0, 1)
    assert w.edit("DESPUÉS") == ["translations"] and w.disk(w.a) == ["DESPUÉS"]


def test_a_tab_working_while_the_video_goes_to_the_trash_and_back(w, monkeypatch):
    def act():
        w.s._reopen_moved()
        w.vs.store.open(VID).save()
    done = busy(monkeypatch, trash, "_rename", act)
    bin_ = Trash(w.a.root)
    e = bin_.videos(w.a, [VID])
    assert done and VID not in w.a.library.data["videos"] and w.disk(w.a) is None
    w.vs.store.open(VID)  # something that still referred to it opens it empty while it is in the trash
    done.clear()
    bin_.restore_videos(w.a, e["id"], w.vs)
    w.s._reopen_moved()
    w.vs.store.open(VID).save()
    assert w.disk(w.a) == [MINE] and w.edit("DESPUÉS") == ["translations"] and w.disk(w.a) == ["DESPUÉS"]


def test_two_operations_on_the_same_video_do_not_split_it(w, monkeypatch):
    c = w.vs.create("C", str(w.a.root.parent / "C"))
    seen = []

    def act():
        seen.append(w.vs.move([VID], c.id))
        with pytest.raises(ValueError):
            Trash(w.a.root).videos(w.a, [VID])
        with pytest.raises(ValueError):  # nor is the library it is arriving at removed
            w.vs.remove(w.b.id)
    done = busy(monkeypatch, vaults_mod.shutil, "move", act)
    assert w.vs.move([VID], w.b.id) == (1, 0) and done and seen == [(0, 1)]
    assert w.vs.of(VID) is w.b and w.disk(w.b) == [MINE] and w.disk(c) is None and not Trash(w.a.root).entries()


def test_a_video_the_queue_takes_at_the_last_moment_stays(w):
    held = []  # it is checked with the video already reserved: whoever starts afterwards finds it busy
    assert w.vs.move([VID], w.b.id, busy=lambda v: held.append(w.a.store.away(v)) or True) == (0, 1) and held == [True]
    assert w.edit("DESPUÉS") == ["translations"] and w.disk(w.a) == ["DESPUÉS"] and not w.a.store.away()


def test_the_queue_waits_for_a_video_that_is_moving(w):
    p = Processor.__new__(Processor)
    p.vaults, p.library, p.focus = w.vs, w.vs.library, {"vid": None, "t": 0}
    p.data = {"paused": False, "jobs": [{"id": VID, "state": "queued"}]}
    p._has_media = lambda vid: True
    for focus in (None, VID):
        p.focus["vid"] = focus
        assert p._next()["id"] == VID
        with w.a.store.leaving([VID]):
            assert p._next() is None
    assert p._next()["id"] == VID


def test_a_video_is_deleted_with_the_disk_full(w, monkeypatch):
    def full(path, text):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(store_mod.jsonio, "write_atomic", lambda p, t: full(p, t) if "transcripts" in str(p) else real(p, t))
    assert w.vs.move([VID], w.b.id) == (0, 1)  # moving it without the latest would lose it: it stays, and open as it was
    assert w.vs.store.open(VID) is w.s.tr and not w.s.tr.deleted
    assert Trash(w.a.root).videos(w.a, [VID])["count"] == 1 and w.vs.of(VID) is None and w.s.tr.deleted


def test_a_refused_restore_leaves_the_new_copy_working(w):
    e = Trash(w.a.root).videos(w.a, [VID])
    w.a.library.register(VID, title="otra vez")
    t = w.vs.store.open(VID)
    t.set_lang("en")
    t.add_segment(0, 3, "New.", "nueva", "opus")
    with pytest.raises(ValueError):
        Trash(w.a.root).restore_videos(w.a, e["id"], w.vs)
    assert t.save() and w.disk(w.a) == ["nueva"] and w.vs.store.open(VID) is t


def test_a_deleted_recording_takes_everything_with_it(w):
    cap = "cap_abcdefgh1"
    d = w.a.root / "library" / "captures"
    d.mkdir(parents=True)
    for n in (".json", ".webm.part"):
        (d / f"{cap}{n}").write_text("{}")
    w.a.library.register(cap, title="x")
    with pytest.raises(ValueError):
        Trash(w.a.root).videos(w.a, [cap], busy=lambda v: True)  # being recorded
    e = Trash(w.a.root).videos(w.a, [cap])
    assert not list(d.iterdir())
    Trash(w.a.root).restore_videos(w.a, e["id"], w.vs)
    assert len(list(d.iterdir())) == 2


def test_a_video_is_not_moved_over_another_with_the_same_file_name(w):
    w.b.library.register(VID.upper(), title="otro")
    assert w.vs.move([VID], w.b.id) == (0, 1) and w.vs.of(VID) is w.a


def test_the_same_file_is_not_opened_with_two_ids(w):
    w.a.store.open(VID).save()
    w.a.store.forget(VID)
    if (w.a.root / "transcripts" / f"{VID.upper()}.json").exists():  # Windows: it is the same file
        with pytest.raises(ValueError):
            w.a.store.open(VID.upper())
    assert w.a.library.add_pending([{"id": "AAAAAAAAAAA"}]) == ["yt_AAAAAAAAAAA"]
    assert w.a.library.add_pending([{"id": "aaaaaaaaaaa"}]) == []


def test_a_comment_while_the_video_moves_says_it_was_not_saved(w, monkeypatch):
    async def comment():
        w.s._comment({"type": "comment_add", "video": VID, "seg": 1, "text": "note"})
        await asyncio.sleep(0)
    busy(monkeypatch, vaults_mod.shutil, "move", lambda: asyncio.run(comment()))
    w.vs.move([VID], w.b.id)
    assert [m["type"] for m in w.sent] == ["edit_lost"]


def test_the_same_sentence_keeps_the_correction_of_another_target_language(w):
    t = w.s.tr
    t.use_target("pt")
    t.add_segment(0.1, 3, "Hello there.", "automática", "opus")
    t.use_target("es")
    assert [(x["translation"], x["manual"]) for x in t.segments] == [(MINE, True)] and not t.comments
