""""Improve dubbing": the final pass (vt/fit.py) over already dubbed videos, when they are opened or chosen in the
library, without processing them again. Only the owner, only videos from the open library and only those that
need it."""

import asyncio
import json

from vt import fit
from vt.auth import Access
from vt.session import Session


class Tr:
    def __init__(self, path, translates=True, **data):
        self.path, self.translates = path, translates
        self.data = {"id": path.stem, "segments": [], **data}

    def save(self):
        self.path.write_text(json.dumps(self.data), encoding="utf-8")


def _fitter(tmp_path, trs, ready=lambda vid, busy=None, dub=None: True, enabled=True):
    class Vault:
        id = "principal"
        root = tmp_path
        library = type("L", (), {"data": {"videos": {v: {"media": f"/media/lib/{v}.mp4"} for v in trs}}})()
        opened = []

        class store:
            @staticmethod
            def open(vid):
                Vault.opened.append(vid)
                return trs[vid]

    class Vaults:
        def of(self, vid):
            return Vault if vid in trs or vid == "fuera" else None

        def all(self):
            return [Vault]

    f = fit.Fitter.__new__(fit.Fitter)
    f.vaults, f._pending, f.enabled, f.ready = Vaults(), set(), lambda: enabled, ready
    f._drop = set()
    f.queue_ids = lambda: set()
    f.queued = []
    f._q = type("Q", (), {"put": lambda self, v: f.queued.append(v)})()
    f.vault = Vault
    return f


def _trs(tmp_path):
    (tmp_path / "transcripts").mkdir(exist_ok=True)
    p = lambda v: tmp_path / "transcripts" / f"{v}.json"  # noqa: E731
    return {
        "viejo": Tr(p("viejo")),                                   # dubbed before 1.17: no final pass
        "hecho": Tr(p("hecho"), final_pass=fit.FINAL_PASS),        # already has it
        "anterior": Tr(p("anterior"), final_pass=fit.FINAL_PASS - 1),  # from a previous version of the pass
        "subtitles": Tr(p("subtitles"), translates=False),                 # transcribe only: never
        "raro": Tr(p("raro"), final_pass="x"),                     # a broken value counts as no pass
    }


def test_needs_final_only_for_dubbed_videos_without_the_current_pass(tmp_path):
    trs = _trs(tmp_path)
    assert {v for v, tr in trs.items() if fit.needs_final(tr)} == {"viejo", "anterior", "raro"}


def test_opening_or_choosing_a_video_queues_its_final_pass_once(tmp_path):
    trs = _trs(tmp_path)
    f = _fitter(tmp_path, trs)
    assert f.state("viejo") == "need" and f.state("hecho") == "" and f.state("subtitles") == ""
    assert f.offer("viejo") and not f.offer("viejo")  # two requests (opening it and the button): a single pass
    assert f.queued == ["viejo"] and f.state("viejo") == "queued"
    assert json.loads(trs["viejo"].path.read_text())["final_pending"] == 1  # resume() picks it up if the app closes
    assert not f.offer("hecho") and not f.offer("subtitles") and not f.offer("fuera") and not f.offer("nadie")
    assert f.offer("anterior")  # a pass from a previous version is redone
    assert "final_pass" not in trs["anterior"].data
    assert f.queued == ["viejo", "anterior"]


def test_a_video_the_queue_is_processing_waits_for_its_own_end(tmp_path):
    """What the queue processes (or is halfway) requests it when it finishes (Processor.on_done), not when opened."""
    trs = _trs(tmp_path)
    f = _fitter(tmp_path, trs, ready=lambda vid, busy=None, dub=None: vid != "viejo")
    assert f.state("viejo") == "" and not f.offer("viejo") and f.queued == []
    off = _fitter(tmp_path, trs, enabled=False)  # "Timed dubbing" off or no voice
    assert off.state("raro") == "" and not off.offer("raro")


def test_a_request_that_fails_to_mark_does_not_stay_pending(tmp_path):
    trs = _trs(tmp_path)
    f = _fitter(tmp_path, trs)

    def broken():
        raise OSError("disco lleno")
    trs["viejo"].save = broken
    try:
        f.offer("viejo")
    except OSError:
        pass
    assert "viejo" not in f._pending and f.state("viejo") == "need"


class WS:
    def __init__(self):
        self.sent = []

    async def send_json(self, m):
        self.sent.append(m)


def _session(tmp_path, access, f):
    s = Session.__new__(Session)
    s.access, s.ws, s.notified = access, WS(), []
    s.notify = s.notified.append
    s.vault = f.vault
    s.processor = type("P", (), {"fitter": f})()
    return s


def test_only_the_owner_can_ask_for_it():
    s = Session.__new__(Session)
    for access in (Access(perms={"principal": "import"}), Access(perms={"principal": "view"}),
                   Access(key={"id": "k"}, perms={"principal": "write"})):
        s.access = access
        assert not s._allowed("final_pass", {"type": "final_pass", "videos": ["viejo"]})
    s.access = Access(owner=True)
    assert s._allowed("final_pass", {"type": "final_pass", "videos": ["viejo"]})


def test_the_bulk_action_takes_only_videos_of_the_open_library(tmp_path):
    trs = _trs(tmp_path)
    f = _fitter(tmp_path, trs)
    s = _session(tmp_path, Access(owner=True), f)
    asyncio.run(s._final_pass({"type": "final_pass",
                               "videos": ["viejo", "viejo", "hecho", "subtitles", "../x", "fuera", 7, {"a": 1}, "anterior"]}))
    assert f.queued == ["viejo", "anterior"]
    assert s.ws.sent[-1] == {"type": "final_queued", "count": 2, "skipped": 2,  # "done" and "text"; others don't count
                             "why": {"done": 2}}
    assert s.notified == [{"type": "final_state", "videos": {"viejo": "queued", "anterior": "queued"}}]
    asyncio.run(s._final_pass({"type": "final_pass", "videos": "viejo"}))  # not a list: nothing
    assert len(s.ws.sent) == 1


def test_the_bulk_action_is_capped_and_says_when_it_is_off(tmp_path, monkeypatch):
    trs = _trs(tmp_path)
    f = _fitter(tmp_path, trs)
    s = _session(tmp_path, Access(owner=True), f)
    monkeypatch.setattr(fit, "MAX_OFFER", 3)
    asyncio.run(s._final_pass({"type": "final_pass", "videos": ["hecho", "subtitles", "hecho", "viejo"]}))
    assert f.queued == [] and s.ws.sent[-1]["count"] == 0  # only the first 3 are looked at
    for dubber, why in ((object(), "pref"), (None, "voice")):  # "Timed dubbing" off · no voice engine
        g = _fitter(tmp_path, trs, enabled=False)
        g.dubber = dubber
        off = _session(tmp_path, Access(owner=True), g)
        asyncio.run(off._final_pass({"type": "final_pass", "videos": ["viejo"]}))
        assert off.ws.sent[-1] == {"type": "final_queued", "count": 0, "skipped": 1, "off": why}


def test_guests_never_hear_about_it():
    s = Session.__new__(Session)
    s.access = Access(perms={"public": "view"})
    assert s.forward_bg({"type": "final_state", "videos": {"viejo": "queued"}}) is None


def test_a_failed_pass_waits_before_running_again_on_its_own(tmp_path, monkeypatch):
    """A pass that fails isn't repeated on each open: it waits FAIL_WAIT_S, and after FAIL_MAX failures it is left for
    "Improve dubbing", which always forces it. No room on the graphics card isn't
    a failure: it only waits ROOM_WAIT_S."""
    import time

    trs = _trs(tmp_path)
    f = _fitter(tmp_path, trs)
    f.notify = lambda m: None
    calls = []
    monkeypatch.setattr(fit.diag, "exception", lambda where: calls.append(where))

    def boom(vid, cancelled=lambda: False):
        raise RuntimeError("falló")
    f.run = boom
    once = f._one  # what the pass queue does with each video

    assert f.offer("viejo", auto=True)
    once("viejo")
    assert trs["viejo"].data["final_fail"]["n"] == 1 and calls == ["fit.video"]  # one line in app.log
    assert not f.offer("viejo", auto=True)  # when opened again: waits
    assert f.state("viejo") == "need"  # the library keeps offering "Improve dubbing"
    trs["viejo"].data["final_fail"]["t"] = time.time() - fit.FAIL_WAIT_S - 1  # a day went by
    assert f.offer("viejo", auto=True)
    f._pending.clear()
    trs["viejo"].data["final_fail"]["n"] = fit.FAIL_MAX  # failed many times: it is no longer tried on its own
    assert not f.offer("viejo", auto=True)
    assert f.offer("viejo")  # "Improve dubbing" forces it

    def done(vid, cancelled=lambda: False):
        trs[vid].data["final_pass"] = fit.FINAL_PASS
    f.run = done
    once("viejo")
    assert "final_fail" not in trs["viejo"].data and not fit.needs_final(trs["viejo"])

    def busy(vid, cancelled=lambda: False):
        raise fit.NoRoom()
    f.run = busy
    assert f.offer("anterior", auto=True)
    once("anterior")
    assert "final_fail" not in trs["anterior"].data and trs["anterior"].data["final_room"]  # doesn't count as a failure
    assert not f.offer("anterior", auto=True)
    trs["anterior"].data["final_room"] = time.time() - fit.ROOM_WAIT_S - 1  # an hour later
    assert f.offer("anterior", auto=True)


def test_resume_skips_a_pass_that_failed_recently(tmp_path):
    import time

    trs = _trs(tmp_path)
    f = _fitter(tmp_path, trs)
    for v in ("viejo", "anterior"):
        trs[v].data["final_pending"] = 1
        trs[v].data.pop("final_pass", None)  # pending: request removed it when noting it
    trs["viejo"].data["final_fail"] = {"n": 1, "t": time.time()}
    for t in trs.values():
        t.save()
    f.resume()
    assert f.queued == ["anterior"]


def test_final_ready_with_a_fake_processor():
    from vt.app import final_ready, queue_ids

    class P:
        data = {"jobs": [{"id": "espera", "state": "queued"}, {"id": "ahora", "state": "processing"},
                         {"id": "done", "state": "done"}, {"id": "roto", "state": "error"}]}
        dub = {"espera": 1.0, "ahora": 1.0, "done": 1.0, "roto": 1.0, "medium": 0.5, "suelto": 0.995}
        asked = []

        def progress(self, vid):
            self.asked.append(vid)
            return {"asr": 1.0, "dub": self.dub[vid]}

    p = P()
    assert queue_ids(p) == {"espera", "ahora"}
    assert not final_ready(p, "espera") and not final_ready(p, "ahora")  # the queue requests it when it finishes
    assert not final_ready(p, "medium")  # half dubbed
    assert final_ready(p, "done") and final_ready(p, "roto") and final_ready(p, "suelto")
    p.asked.clear()
    busy = queue_ids(p)
    assert [final_ready(p, v, busy) for v in ("espera", "done")] == [False, True]
    assert p.asked == ["done"]  # with the queue computed once, the progress of what's in it isn't even looked at


def test_the_library_asks_the_queue_once(tmp_path):
    trs = _trs(tmp_path)
    f = _fitter(tmp_path, trs, ready=lambda vid, busy=None, dub=None: vid not in (busy or set()))
    n = []
    f.queue_ids = lambda: n.append(1) or {"viejo"}
    busy = f.queue_ids()
    states = {v: f.state(v, busy) for v in trs}
    assert n == [1] and states == {"viejo": "", "hecho": "", "anterior": "need", "subtitles": "", "raro": "need"}


def test_a_video_without_media_is_never_opened(tmp_path):
    """A playlist of thousands imported: its videos not yet downloaded aren't opened or created in the Store cache."""
    trs = _trs(tmp_path)
    f = _fitter(tmp_path, trs)
    f.vault.library.data["videos"]["viejo"] = {}  # not downloaded
    f.vault.opened.clear()
    assert f.state("viejo") == "" and not f.offer("viejo") and f.reason("viejo", set()) == "unfinished"
    assert "viejo" not in f.vault.opened


def test_the_library_reuses_the_progress_it_already_has(tmp_path):
    trs = _trs(tmp_path)
    seen = []
    f = _fitter(tmp_path, trs, ready=lambda vid, busy=None, dub=None: seen.append(dub) or dub >= 0.99)
    assert f.state("viejo", set(), 1.0) == "need" and f.state("anterior", set(), 0.5) == ""
    assert seen == [1.0, 0.5]


def test_the_bulk_action_says_why_each_was_skipped_and_survives_a_locked_file(tmp_path, monkeypatch):
    trs = _trs(tmp_path)
    f = _fitter(tmp_path, trs, ready=lambda vid, busy=None, dub=None: vid not in busy)
    f.queue_ids = lambda: {"anterior"}
    f._pending.add("raro")  # already waiting (requested from another tab)
    logged = []
    monkeypatch.setattr("vt.session_library.diag.exception", lambda where: logged.append(where))
    trs["nuevo"] = Tr(tmp_path / "transcripts" / "nuevo.json")
    trs["roto"] = Tr(tmp_path / "transcripts" / "roto.json")
    f.vault.library.data["videos"].update({"nuevo": {"media": "x"}, "roto": {"media": "x"}})

    def locked():
        raise PermissionError("otro programa tiene el archivo abierto")
    trs["roto"].save = locked
    s = _session(tmp_path, Access(owner=True), f)
    asyncio.run(s._final_pass({"type": "final_pass", "videos": ["roto", "hecho", "raro", "anterior", "viejo", "nuevo"]}))
    assert f.queued == ["viejo", "nuevo"] and "roto" not in f._pending
    assert s.ws.sent[-1] == {"type": "final_queued", "count": 2, "skipped": 4,
                             "why": {"error": 1, "done": 1, "waiting": 1, "queue": 1}}
    assert logged == ["fit.request"]
    assert s.notified == [{"type": "final_state", "videos": {"viejo": "queued", "nuevo": "queued"}}]


def test_bulk_asks_the_queue_once(tmp_path):
    trs = _trs(tmp_path)
    f = _fitter(tmp_path, trs, ready=lambda vid, busy=None, dub=None: busy is not None)
    n = []
    f.queue_ids = lambda: n.append(1) or set()
    s = _session(tmp_path, Access(owner=True), f)
    asyncio.run(s._final_pass({"type": "final_pass", "videos": list(trs)}))
    assert n == [1] and f.queued == ["viejo", "anterior", "raro"]


def test_processing_again_clears_old_failures_but_forcing_does_not(tmp_path):
    import time

    trs = _trs(tmp_path)
    f = _fitter(tmp_path, trs)
    trs["viejo"].data["final_fail"] = {"n": 2, "t": time.time()}
    assert f.offer("viejo")  # "Improve dubbing": the failures go on until a pass finishes
    assert trs["viejo"].data["final_fail"]["n"] == 2
    f._pending.clear()
    trs["anterior"].data.update(final_fail={"n": 3, "t": time.time()}, final_room=time.time(), final_pending=1)
    assert f.request("anterior")  # the queue processed it again (on_done)
    assert not {"final_fail", "final_room"} & trs["anterior"].data.keys()


def test_marks_are_written_under_the_transcript_lock(tmp_path):
    """Transcript.save() from another thread walks the same dict: changing it without its lock broke the save."""
    import threading

    trs = _trs(tmp_path)
    f = _fitter(tmp_path, trs)
    f.notify = lambda m: None
    held = []

    class Dict(dict):
        def __setitem__(self, k, v):
            held.append(trs["viejo"]._lock.locked())
            super().__setitem__(k, v)

    for t in trs.values():
        t._lock = threading.Lock()
    trs["viejo"].data = Dict(trs["viejo"].data)
    f.request("viejo")

    def boom(vid, cancelled=lambda: False):
        raise RuntimeError("falló")
    f.run = boom
    f._one("viejo")
    assert held and all(held) and trs["viejo"].data["final_fail"]["n"] == 1
