""""Transcribe again": what was recognized is redone from the audio without losing what the person wrote."""

import asyncio
import threading

import numpy as np

from vt import fit
from vt.asr import Word
from vt.auth import Access
from vt.processor import SR, Processor
from vt.session import Session
from vt.store import Store
from vt.streaming import Segment, StreamingTranscriber

VID = "yt_prueba0001"


def _old(tmp_path):
    """A previously processed video: a fix whose sentence will stay the same, another that will change and two comments."""
    tr = Store(tmp_path / "transcripts").open(VID)
    tr.data.update(lang="en", target="es", speaker_names={"0": "Ana"}, voice_map={"0": "1"}, people_pass=1, final_pass=1)
    tr.data.pop("detect", None)
    a, _ = tr.add_segment(0.0, 4.0, "hello and welcome", "hola y bienvenidos")
    b, _ = tr.add_segment(4.0, 12.0, "this is a cut one that goes on and", "esto es una cortada que")
    c, _ = tr.add_segment(12.0, 14.0, "bye", "adiós")
    tr.set_translation(a["id"], "Hola, bienvenidos.", "manual")
    a["manual"] = True
    tr.set_translation(b["id"], "Mi corrección.", "manual")
    b["manual"] = True
    tr.add_comment(b["id"], "revisar")
    tr.add_comment(c["id"], "final")
    tr.add_covered(0, 14)
    tr.save()
    return tr


def test_what_the_person_wrote_comes_back_on_the_new_sentences(tmp_path):
    tr = _old(tmp_path)
    tr.restart()
    assert tr.segments == [] and tr.covered == [] and tr.comments == {} and tr.run == 1
    assert not {"people_pass", "final_pass"} & tr.data.keys()  # people and final pass, again
    assert tr.data["speaker_names"] == {"0": "Ana"} and tr.data["voice_map"] == {"0": "1"}

    same, _ = tr.add_segment(0.1, 4.1, "Hello, and welcome.", "Hola y bienvenidos.")
    assert same["translation"] == "Hola, bienvenidos." and same["manual"]  # before dubbing it
    first, _ = tr.add_segment(4.1, 7.0, "This is one.", "Esta es una.")
    second, _ = tr.add_segment(7.0, 12.0, "And this is another.", "Y esta es otra.")
    last, _ = tr.add_segment(12.2, 14.0, "Bye.", "Adiós.")
    assert not any(s.get("manual") for s in (first, second, last))
    assert second["id"] > 3  # numbers aren't repeated: an old voice never plays on a new sentence
    assert tr.settle()
    assert [c["text"] for c in tr.comments[str(second["id"])]] == ["revisar", "Corrección anterior: Mi corrección."]
    assert [c["text"] for c in tr.comments[str(last["id"])]] == ["final"]
    assert str(same["id"]) not in tr.comments and "carry" not in tr.data and not tr.settle()


def test_asking_twice_before_it_ends_loses_nothing(tmp_path):
    tr = _old(tmp_path)
    tr.restart()
    tr.add_segment(0.1, 4.1, "Hello, and welcome.", "Hola y bienvenidos.")  # only got to the first
    tr.save()
    tr = Store(tmp_path / "transcripts").open(VID)  # the app closed midway
    tr.restart()
    seg, _ = tr.add_segment(0.0, 4.0, "Hello, and welcome.", "Hola y bienvenidos.")
    assert seg["translation"] == "Hola, bienvenidos."
    tr.add_segment(4.0, 14.0, "All the rest.", "Todo lo demás.")
    tr.settle()
    texts = [c["text"] for notes in tr.comments.values() for c in notes]
    assert sorted(texts) == ["Corrección anterior: Mi corrección.", "final", "revisar"]


def test_a_correction_in_another_language_stays_as_a_comment(tmp_path):
    tr = _old(tmp_path)
    tr.restart()
    tr.use_target("pt")
    seg, _ = tr.add_segment(0.0, 4.0, "Hello, and welcome.", "Olá e bem-vindos.")
    assert seg["translation"] == "Olá e bem-vindos." and not seg.get("manual")
    tr.settle()
    assert any("Hola, bienvenidos." in c["text"] for c in tr.comments[str(seg["id"])])


def test_a_correction_kept_for_another_target_language_is_not_lost(tmp_path):
    """Fixed with Portuguese as the target, and then switched to Spanish: it is saved in `alt`, not in the sentence."""
    tr = _old(tmp_path)
    tr.use_target("pt")
    tr.set_translation(3, "Tchau, pessoal.", "manual")
    tr.segments[2]["manual"] = True
    tr.use_target("es")
    tr.restart()
    seg, _ = tr.add_segment(12.0, 14.0, "Bye.", "Adiós.")
    assert seg["translation"] == "Adiós."  # isn't put in the wrong language
    tr.settle()
    texts = [c["text"] for c in tr.comments[str(seg["id"])]]
    assert "final" in texts and "Corrección anterior: Tchau, pessoal." in texts


class Lib:
    def __init__(self, **v):
        self.data = {"videos": {VID: {"title": "Prueba", **v}}}

    def set_field(self, vid, **kw):
        self.data["videos"][vid].update(kw)


def test_the_queue_places_the_comments_and_deletes_only_the_old_voices(tmp_path):
    tr = _old(tmp_path)
    folder = tmp_path / "audio" / VID
    folder.mkdir(parents=True)
    tr.restart()
    seg, _ = tr.add_segment(0.0, 14.0, "Everything.", "Todo.")
    for name in ("1.es.wav", "2.es.t1.wav", "3.pt.wav", f"{seg['id']}.es.wav", "fondo.wav"):
        (folder / name).write_bytes(b"x")
    sent = []
    p = Processor.__new__(Processor)
    p.notify = sent.append
    p._settle(VID, tr)
    assert {f.name for f in folder.iterdir()} == {f"{seg['id']}.es.wav", "fondo.wav"}
    assert sent and sent[0]["type"] == "comments" and sent[0]["comments"] == tr.comments
    assert "old_audio" not in tr.data
    p._settle(VID, tr)  # an ordinary finished video: deletes nothing
    assert len(list(folder.iterdir())) == 2 and len(sent) == 1


def test_a_job_in_progress_starts_over_instead_of_mixing_both(tmp_path):
    """It is requested while the queue is processing it: what was on its way neither goes in nor marks the stretch as
    reviewed."""
    store = Store(tmp_path / "transcripts")
    tr = store.open(VID)
    tr.data.update(lang="en", target="es", mode="transcribe")
    tr.data.pop("detect", None)

    class Asr:
        calls = 0

        def transcribe(self, audio, prompt="", language=""):
            Asr.calls += 1
            if Asr.calls == 3:
                tr.restart()
            return [Word(0.1 + i * 0.4, 0.4 + i * 0.4, f" w{i}{'.' if i % 5 == 4 else ''}") for i in range(int(len(audio) / SR / 0.4))]

    class Now:
        def submit(self, fn, *a):
            r = fn(*a)
            return type("F", (), {"result": lambda self: r, "done": lambda self: True, "cancelled": lambda self: False})()

    p = Processor.__new__(Processor)
    p.asr, p.store, p.library, p.vaults = Asr(), store, Lib(media="x", duration=20), None
    p.gpu, p.tts_exec, p.dubber, p.screen, p.notify = Now(), Now(), None, None, lambda m: None
    p.res = type("R", (), {"run_queued": staticmethod(lambda need, fn, *a: fn(*a)), "touch": staticmethod(lambda: None)})()
    p.translator = type("T", (), {"translate": staticmethod(lambda *a, **k: ""), "name_for": staticmethod(lambda c: "m")})()
    p.data, p.focus, p.current, p.careful = {"jobs": [{"id": VID, "state": "processing"}], "paused": False}, {"vid": None, "t": 0}, VID, False
    p._last_note, p._broadcast, p.root = 0, lambda: None, tmp_path
    rng = np.random.default_rng(0)
    p._audio = (VID, (rng.normal(0, 0.2, 20 * SR)).astype(np.float32))
    assert p._process(VID, 0.0) is False
    assert tr.segments == [] and tr.covered == []  # nothing from the previous round
    assert p._process(VID, 0.0) is True and tr.segments and tr.covered[0][0] <= 0.05


def test_asking_while_a_sentence_is_translated_covers_nothing(tmp_path):
    tr = _old(tmp_path)
    s = Session.__new__(Session)
    sent = []

    class WS:
        async def send_json(self, m):
            sent.append(m)
    s._st_tr, s.access = tr, Access(owner=True)
    s.tr, s._st_run, s.gpu, s.ws, s.dubber = tr, tr.run, None, WS(), None
    s.res = type("R", (), {"run": staticmethod(lambda need, fn, *a: fn(*a))})()
    s._gl = lambda t: None

    def translate(text, **kw):
        tr.restart()
        return "Hola."
    s.translator = type("T", (), {"ready": staticmethod(lambda c: True), "name_for": staticmethod(lambda c: "m"),
                                  "translate": staticmethod(translate)})()
    s.st = StreamingTranscriber(None, language="en")

    def step():
        s.st.start_t, s.st.final_t = 0.0, 9.0
        return [Segment(0.0, 9.0, "Hello.", None)]
    asyncio.run(s._run(step))
    assert tr.segments == [] and tr.covered == [] and sent == []


def _asked(tmp_path, tr, there=True, owner=True):
    s = Session.__new__(Session)
    sent, added = [], []

    class WS:
        async def send_json(self, m):
            sent.append(m)
    media = tmp_path / "a.mp4"
    if there:
        media.write_bytes(b"x")
    vault = type("V", (), {"id": "principal", "prefix": "", "library": Lib(media="/media/lib/a.mp4"),
                           "store": type("S", (), {"open": staticmethod(lambda vid: tr)}),
                           "url": staticmethod(lambda u: u)})()
    s.vaults = type("Vs", (), {"of": staticmethod(lambda vid: vault if vid == VID else None), "main": vault})()
    s.access, s.ws, s.tr, s.notify = Access(owner=owner), WS(), None, sent.append
    s._vault_of, s._voice_refs = lambda vid: vault, lambda vid: {}
    dropped = []
    s.processor = type("P", (), {"_media": staticmethod(lambda vid: media), "add": staticmethod(added.append),
                                 "fitter": type("F", (), {"drop": staticmethod(dropped.append)})})()
    return s, sent, added, dropped


def test_without_its_audio_nothing_is_erased(tmp_path):
    tr = _old(tmp_path)
    s, sent, added, _ = _asked(tmp_path, tr, there=False)
    asyncio.run(s._retranscribe(VID))
    assert len(tr.segments) == 3 and tr.run == 0 and added == []
    assert sent == [{"type": "retranscribing", "video": VID, "ok": False}]
    for other in ("../../prefs", "yt_deotro00001", ""):  # nothing outside the libraries
        asyncio.run(s._retranscribe(other))
    assert len(sent) == 1


def test_it_empties_the_open_tabs_and_goes_to_the_queue(tmp_path):
    tr = _old(tmp_path)
    s, sent, added, dropped = _asked(tmp_path, tr)
    asyncio.run(s._retranscribe(VID))
    assert added == [VID] and dropped == [VID] and tr.run == 1
    assert Store(tmp_path / "transcripts").open(VID).run == 1  # saved: if the app closes, it goes on
    full = next(m["msg"] for m in sent if m.get("type") == "bg")
    assert full["type"] == "transcript" and full["segments"] == [] and full["speaker_names"] == {"0": "Ana"}
    assert sent[-1] == {"type": "retranscribing", "video": VID, "ok": True}


def test_only_the_owner_can_ask_for_it():
    s = Session.__new__(Session)
    for access in (Access(perms={"principal": "import"}), Access(perms={"principal": "view"}),
                   Access(key={"id": "k"}, perms={"principal": "write"})):
        s.access = access
        assert not s._allowed("retranscribe", {"type": "retranscribe", "video": VID})
    s.access = Access(owner=True)
    assert s._allowed("retranscribe", {"type": "retranscribe", "video": VID})


def test_what_a_tab_was_recognizing_is_not_added_to_the_new_transcript(tmp_path):
    tr = _old(tmp_path)
    s = Session.__new__(Session)
    s._st_tr, s.access = tr, Access(owner=True)
    s.tr, s._st_run, s.gpu = tr, tr.run, None
    s.res = type("R", (), {"run": staticmethod(lambda need, fn: fn())})()
    s.st = StreamingTranscriber(None, language="en")

    def step():  # the request arrives while Whisper is working
        tr.restart()
        s.st.start_t, s.st.final_t = 0.0, 9.0
        return []
    asyncio.run(s._run(step))
    assert tr.covered == []


def test_the_final_pass_in_progress_stops_and_another_one_follows(tmp_path):
    tr = _old(tmp_path)
    f = fit.Fitter.__new__(fit.Fitter)
    vault = type("V", (), {"store": type("S", (), {"open": staticmethod(lambda vid: tr)}),
                           "library": Lib(media="/media/lib/a.mp4")})()
    f.vaults = type("Vs", (), {"of": staticmethod(lambda vid: vault)})()
    f._pending, f._drop, f._lock = {VID}, set(), threading.Lock()
    f.enabled, f.notify, f.media = lambda: True, lambda m: None, True
    f.ready = lambda vid, busy=None, dub=None: True
    queued = []
    f._q = type("Q", (), {"put": staticmethod(queued.append)})()

    def people(vid, t, cancelled):  # the request arrives while it groups the people of the previous version
        f.drop(vid)
        tr.restart()
        t.data["people_pass"] = 1
        return {}
    f._people = people
    tr.data.pop("people_pass")
    f._one(VID)
    assert "people_pass" not in tr.data and "final_pass" not in tr.data
    assert queued == [VID] and VID in f._pending and not f._drop  # its own, for the new sentences
    f._pending.clear()
    f.drop(VID)  # with no pass in progress nothing is left marked
    assert not f._drop


def test_asking_while_the_people_are_grouped_leaves_that_step_for_the_new_sentences(tmp_path, monkeypatch):
    """The request arrives while the earlier sentences are being listened to: grouping them then looked for sentences
    that no longer exist (KeyError) and left it marked that the new ones' people were already done."""
    from vt import diag, processor
    from vt.dub import VideoVoices

    tr = _old(tmp_path)
    tr.data.pop("people_pass")
    tr.data["speakers"] = None
    f = fit.Fitter.__new__(fit.Fitter)
    vault = type("V", (), {"store": type("S", (), {"open": staticmethod(lambda vid: tr)}),
                           "library": Lib(media="/media/lib/a.mp4")})()
    f.vaults = type("Vs", (), {"of": staticmethod(lambda vid: vault)})()
    f._pending, f._drop, f._lock = {VID}, set(), threading.Lock()
    f.enabled, f.notify, f.ready = lambda: True, lambda m: None, lambda vid, busy=None, dub=None: True
    f._q = type("Q", (), {"put": staticmethod(lambda vid: None)})()
    (tmp_path / "a.mp4").write_bytes(b"x")
    f.media = lambda vid: tmp_path / "a.mp4"
    monkeypatch.setattr(processor, "decode_audio", lambda path: np.ones(int(15 * SR), np.float32))
    heard = []

    class Emb:
        def embed(self, a):
            if not heard:
                f.drop(VID)
                tr.restart()
            heard.append(len(a))
            return np.eye(8, dtype=np.float32)[0]
    f.dubber = type("D", (), {"_lock": threading.Lock(), "embedder": Emb(),
                              "voices": staticmethod(lambda t: VideoVoices(tmp_path / "voices", VID, None))})()
    errors = []
    monkeypatch.setattr(diag, "exception", lambda where: errors.append(where))
    f._one(VID)
    assert heard and errors == []
    assert not {"people_pass", "final_pass", "final_fail"} & tr.data.keys()
