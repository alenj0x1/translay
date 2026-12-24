"""GPU-free tests of the core: streaming (with a fake ASR) and storage.

    python -m pytest tests   or   python tests/test_core.py
"""

import json
import sys
import tempfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vt.asr import Word  # noqa: E402
from vt.store import Store, merge_ranges  # noqa: E402
from vt.streaming import Segment, StreamingTranscriber  # noqa: E402
from vt.textproc import match_shape, polish, preedit, split_sentences  # noqa: E402

SR = 16000
SCRIPT = [(0.2, 0.6, " Hello"), (0.7, 1.1, " world."), (1.5, 1.9, " This"),
          (2.0, 2.3, " is"), (2.4, 2.9, " a"), (3.0, 3.5, " test.")]


class FakeASR:
    """Returns the script words whose audio is already in the buffer."""

    def __init__(self, st_ref):
        self.st_ref = st_ref

    def transcribe(self, audio, prompt=None, language=None):
        t0 = self.st_ref[0].t0
        end = t0 + len(audio) / SR
        return [Word(a - t0, b - t0, w, 0.99) for a, b, w in SCRIPT if b <= end and a >= t0 - 0.01]


def tone(seconds):
    t = np.arange(int(seconds * SR)) / SR
    return (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def test_streaming_commits_sentences():
    ref = []
    st = StreamingTranscriber(FakeASR(ref))
    ref.append(st)
    audio = np.concatenate([tone(3.6), np.zeros(SR, np.float32)])
    segs = []
    for i in range(0, len(audio), 1600):
        st.feed(i / SR, audio[i:i + 1600])
        if st.ready():
            segs += [e for e in st.step() if isinstance(e, Segment)]
    segs += [e for e in st.flush() if isinstance(e, Segment)]
    assert [s.text for s in segs] == ["Hello world.", "This is a test."]
    assert st.final_t >= 3.5


def test_store_overlap_and_ranges():
    with tempfile.TemporaryDirectory() as d:
        store = Store(Path(d))
        tr = store.open("abcdef0123456789", "demo.mp4")
        tr.add_segment(0.0, 2.0, "Then, a neural network converges.", None)
        seg, removed = tr.add_segment(0.1, 3.0, "Then, a neural network converts the sound.", None)
        assert removed == [1] and len(tr.segments) == 1
        tr.add_covered(0, 10)
        tr.add_covered(10.1, 20)
        assert tr.covered == [[0, 20]]
        tr.save()
        assert Store(Path(d)).open("abcdef0123456789").segments[0]["id"] == seg["id"]
    assert merge_ranges([[5, 6], [0, 1], [0.9, 2]]) == [[0, 2], [5, 6]]


def test_textproc():
    assert split_sentences("Mr. Smith went to the U.S. Army. He left.") == [
        "Mr. Smith went to the U.S. Army.", "He left."]
    assert split_sentences("Are you ready? Because yes.") == ["Are you ready?", "Because yes."]
    assert split_sentences("I paid $5. It was 3.5 percent.") == ["I paid $5.", "It was 3.5 percent."]
    assert preedit("Let's call it a day.") == "Let's stop for today."
    assert preedit("Would you go back?") == "Would you return?"
    assert preedit("that's pretty much it, let us know") == "that's all, tell us"
    assert match_shape("the text will be", "El texto será.") == "el texto será"
    assert match_shape("Finally, in a version,", "Finalmente, en una versión.") == "Finalmente, en una versión,"
    assert match_shape("which is fine", "que está bien") == "lo que está bien"
    assert polish("Cuesta $ 799 , mira el vídeo") == "Cuesta $799, mira el video"
    assert polish("Hoy quiero hablaros de esto y os voy a mostrar") == "Hoy quiero hablarles de esto y les voy a mostrar"
    assert preedit("Opus has been out for a bit") == "Opus has been available for a bit"


def test_audiofx():
    from vt.audiofx import median_f0, resample, time_stretch

    sr = 16000
    t = np.arange(sr * 2) / sr
    x = (0.4 * np.sin(2 * np.pi * 150 * t)).astype(np.float32)
    y = time_stretch(x, sr, 1.3)
    assert abs(len(y) - len(x) / 1.3) < sr * 0.02
    assert abs(median_f0(y, sr) - 150) < 3          # the tone doesn't change
    z = resample(x, sr, 24000)
    assert len(z) == 48000 and abs(median_f0(resample(z, 24000, sr), sr) - 150) < 3


def test_speaker_tracker():
    from vt.speakers import SpeakerTracker

    rng = np.random.default_rng(0)
    a, b = rng.standard_normal(256), rng.standard_normal(256)
    unit = lambda v: v / np.linalg.norm(v)  # noqa: E731
    tr = SpeakerTracker()
    ids = [tr.assign(unit(v + 0.3 * rng.standard_normal(256)), 3.0)[0] for v in (a, b, a, b, a)]
    assert ids == [0, 1, 0, 1, 0]
    # a short sentence that resembles someone doesn't create a new person
    assert tr.assign(unit(a + 0.8 * rng.standard_normal(256)), 0.9)[0] == 0
    tr.assign(unit(b), np.float64(2.5))  # numpy durations (they come from Whisper's timings)
    import json
    json.dumps(tr.state())  # the state is saved in the transcript JSON
    # a reference is never trimmed (the text would stop matching the audio)
    tone = lambda sec: (0.3 * np.sin(2 * np.pi * 180 * np.arange(int(16000 * sec)) / 16000)).astype(np.float32)  # noqa: E731
    assert not tr.add_reference(0, tone(15), "demasiado larga")          # more than 12 s: never
    assert tr.add_reference(0, tone(10), "larga, a falta de otra")       # last resort, whole
    assert len(tr.refs[0][0][1]) == 10 * 16000 and tr.refs[0][0][2] == "larga, a falta de otra"
    assert not tr.add_reference(0, tone(11), "otra larga")               # already has one
    assert tr.add_reference(0, tone(5), "frase completa.")               # a normal one replaces it
    assert [r[2] for r in tr.refs[0]] == ["frase completa."]
    restored = SpeakerTracker(state=tr.state())
    assert restored.assign(unit(b + 0.3 * rng.standard_normal(256)), 3.0)[0] == 1


def test_cookies_import():
    from vt import cookies

    rows = [  # made-up cookies: only for the test
        (".youtube.com", "LOGIN_INFO", "falso123"),
        (".youtube.com", "PREF", "f6=40000000"),
        (".google.com", "SID", "falso456"),
        (".banco-ejemplo.com", "SESSION", "no-se-guarda"),
    ]
    lines = ["# Netscape HTTP Cookie File"]
    lines += ["\t".join([dom, "TRUE", "/", "TRUE", "2000000000", name, val]) for dom, name, val in rows]
    fake = "\n".join(lines).encode()
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "cookies.txt"
        info = cookies.import_file(fake, out)
        assert info["count"] == 3 and info["logged_in"]
        assert "banco-ejemplo" not in out.read_text(encoding="utf-8")  # only YouTube/Google
        assert cookies.status(out)["present"]
        try:
            cookies.import_file(b"esto no es un cookies.txt", out)
            raise AssertionError("debió rechazarse")
        except ValueError:
            pass


def test_youtube_account_session():
    """Connected account: only youtube.com data is saved, encrypted, and yt-dlp receives it in memory."""
    import sys

    from vt import ytsession
    from vt.youtube import friendly_error

    fake = [  # made-up cookies: only for the test
        {"domain": ".youtube.com", "name": "__Secure-3PSID", "value": "falso1", "path": "/", "expires": 2000000000,
         "secure": True, "httpOnly": True},
        {"domain": ".youtube.com", "name": "PREF", "value": "f6=4", "path": "/", "expires": -1, "session": True},
        {"domain": ".google.com", "name": "SID", "value": "falso2", "path": "/", "expires": 2000000000},
        {"domain": ".banco-ejemplo.com", "name": "SESSION", "value": "no-se-guarda", "path": "/", "expires": -1},
    ]
    assert ytsession._logged_in(fake)
    assert not ytsession._logged_in([c for c in fake if c["domain"] != ".youtube.com"])  # Google alone isn't enough
    c = ytsession._cookie(fake[0])
    assert c.domain == ".youtube.com" and c.secure and c.expires == 2000000000 and c.has_nonstandard_attr("HttpOnly")
    assert ytsession._cookie(fake[1]).expires is None
    assert "cuenta" in friendly_error(FileNotFoundError("cuenta de YouTube"), "account")
    assert "restricción de edad" in friendly_error(Exception("Sign in to confirm your age"), "none")
    if sys.platform != "win32":  # DPAPI is Windows-only
        return
    with tempfile.TemporaryDirectory() as d:
        s = ytsession.Session(Path(d))
        assert not s.connected() and s.status()["connected"] is False
        s.dir.mkdir()
        assert s._save(fake) == 2                                    # only youtube.com
        raw = s.store.read_bytes()
        assert b"falso1" not in raw and b"youtube" not in raw         # encrypted on disk
        s._write_meta(browser="brave", renewed=1)
        s._jar = None
        assert {c.name for c in s.jar()} == {"__Secure-3PSID", "PREF"}
        assert s.connected() and "ua" not in s.status()               # nothing about the account in the state
        s.mark_stale()
        assert s.meta()["renewed"] == 0
        s.store.write_bytes(b"no es DPAPI")                            # damaged: clear error, not without a session
        s._jar = None
        try:
            s.jar()
            raise AssertionError("debió fallar")
        except ValueError as e:
            assert "vuelve a conectarla" in str(e).lower()


def test_pending_titles():
    """YouTube videos that still have their id as their name are looked up in all libraries."""
    import threading

    from vt.library import Library
    from vt.processor import Processor

    with tempfile.TemporaryDirectory() as d:
        lib = Library(Path(d) / "library.json")
        lib.add_pending([{"id": "abcdefghijk"}, {"id": "bbbbbbbbbbb"}])
        lib.set_field("yt_bbbbbbbbbbb", title="Ya tiene nombre")
        p = Processor.__new__(Processor)  # no models or threads: only the search for pending ones
        p.vaults, p.library, p._titles_wake = None, lib, threading.Event()
        assert [v for _, v in p._pending_titles(set())] == ["yt_abcdefghijk"]
        assert p._pending_titles({"yt_abcdefghijk"}) == []           # failed recently: waits
        lib.rename_video("yt_abcdefghijk", "abcdefghijk")              # renamed by hand: respected
        assert p._pending_titles(set()) == []


def test_playlist_library_and_srt():
    from vt.exporter import safe_name, srt
    from vt.library import Library
    from vt.youtube import playlist_id

    assert playlist_id("https://www.youtube.com/watch?v=ejjBbaq9RmY&list=PLKfy8g4yBtRY") == "PLKfy8g4yBtRY"
    assert playlist_id("https://www.youtube.com/watch?v=ejjBbaq9RmY&list=RDejjBbaq9RmY") is None  # mix
    with tempfile.TemporaryDirectory() as d:
        lib = Library(Path(d) / "library.json")
        info = {"id": "PLprueba123", "title": "Mi lista", "url": "u", "channel": "c",
                "entries": [{"id": f"vid{i:08d}", "title": f"T{i}", "duration": 60, "channel": "c", "thumb": ""}
                            for i in range(3)]}
        c = lib.import_playlist(info)
        assert c["items"] == ["yt_vid00000000", "yt_vid00000001", "yt_vid00000002"]
        pub = lib.public()
        by = {x["id"]: x for x in pub["collections"]}
        assert by["recent"]["items"] == [] and len(by["all"]["items"]) == 3  # not downloaded: only in All
        assert lib.import_playlist(info)["id"] == c["id"]  # reimporting doesn't duplicate
        lib.set_field("yt_vid00000000", media="/media/yt/x.mp4")
        assert sorted(lib.delete(c["id"])) == ["yt_vid00000001", "yt_vid00000002"]  # what was downloaded stays
    segs = [{"start": 1.0, "end": 2.5, "text": "Hi.", "translation": "Hola."}, {"start": 3, "end": 3.1, "text": "x"}]
    out = srt(segs, "translation")
    assert out.startswith("1\n00:00:01,000 --> 00:00:02,500\nHola.") and "x" not in out
    assert safe_name('a/b:c?"d') == "a b c d"


def test_download_only_queue():
    """"Download only": it is downloaded but not processed until requested."""
    from vt.library import Library
    from vt.processor import Processor

    loop, Processor._loop = Processor._loop, lambda self: None  # no processing thread in the test
    try:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            lib = Library(root / "library.json")
            lib.add_pending([{"id": "abcdefghij1"}])
            p = Processor(root, Store(root / "tr"), lib, None, None, None, None, None, None, lambda m: None)
            p.add_many(["yt_abcdefghij1"], download_only=True)
            job = p._job("yt_abcdefghij1")
            assert job["download_only"] and p._next() is None
            lib.set_field("yt_abcdefghij1", media="/media/yt/x.mp4")
            job["state"] = "downloaded"
            assert p._next() is None                      # downloaded: it isn't processed on its own
            p._broadcast()
            assert p._job("yt_abcdefghij1") is None       # and it finished: it leaves the queue (it stays in the library)
            p.add_many(["yt_abcdefghij1"], download_only=True)
            assert p._job("yt_abcdefghij1") is None       # reimporting it once downloaded doesn't leave it waiting
            p.add("yt_abcdefghij1")                       # "Process"
            job = p._job("yt_abcdefghij1")
            assert job["state"] == "queued" and "download_only" not in job and p._next() is job
            job["state"] = "downloaded"
            p.clear_done()
            assert p._job("yt_abcdefghij1") is None       # "Clear finished" removes it too
            # "Download video": what only has audio goes in to download without being processed again
            lib.set_field("yt_abcdefghij1", media="/media/yt/x.m4a", audio_only=True)
            assert p.fetch_videos(["yt_abcdefghij1"]) == 1
            job = p._job("yt_abcdefghij1")
            assert job["fetch_video"] and job["state"] in ("done", "downloaded") and p._next() is None
            assert p._next_download() is job
            p.clear_done()
            assert p._job("yt_abcdefghij1") is job        # pending: "Clear finished" doesn't remove it
    finally:
        Processor._loop = loop


def test_finished_jobs_leave_the_queue():
    """The queue shows only what's left: what was processed or downloaded leaves in the same notice that declares it
    finished (`done`, to notify the person); what failed stays; what remained from a previous version leaves on open."""
    from vt.library import Library
    from vt.processor import Processor

    loop, Processor._loop = Processor._loop, lambda self: None
    try:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            lib = Library(root / "library.json")
            sent = []
            p = Processor(root, Store(root / "tr"), lib, None, None, None, None, None, None, sent.append)
            p.add_many(["v_listo00001", "v_desc000001", "v_error00001", "v_espera0001"])
            p._job("v_listo00001")["state"] = "done"
            p._job("v_desc000001")["state"] = "downloaded"
            p._job("v_error00001").update(state="error", error="no se pudo")
            p._broadcast()
            msg = sent[-1]
            assert [j["id"] for j in msg["jobs"]] == ["v_error00001", "v_espera0001"]
            assert sorted((x["id"], x["state"]) for x in msg["done"]) == [("v_desc000001", "downloaded"), ("v_listo00001", "done")]
            assert p._job("v_listo00001") is None and p._job("v_desc000001") is None
            p._broadcast()
            assert "done" not in sent[-1]  # notified only once
            # "Download video" of something already ready: it stays in the queue until it is downloaded
            lib.data["videos"]["yt_abcdefghij1"] = {"id": "yt_abcdefghij1", "source": "youtube", "audio_only": True,
                                                    "media": "/media/yt/x.m4a"}
            assert p.fetch_videos(["yt_abcdefghij1"]) == 1
            assert p._job("yt_abcdefghij1")["fetch_video"]
            # a queue saved by a previous version, with the finished ones inside
            data = json.loads((root / "queue.json").read_text(encoding="utf-8"))
            data["jobs"].append({"id": "v_viejo00001", "state": "done", "added": 0, "error": ""})
            (root / "queue.json").write_text(json.dumps(data), encoding="utf-8")
            p2 = Processor(root, Store(root / "tr"), lib, None, None, None, None, None, None, lambda m: None)
            assert p2._job("v_viejo00001") is None and p2._job("yt_abcdefghij1") and p2._job("v_error00001")
    finally:
        Processor._loop = loop


def test_queue_hold_and_stop_all():
    """Stopping a video takes it out of the turn (without being downloaded or processed); stopping the whole queue
    also halts downloads, except what is being watched."""
    from vt.library import Library
    from vt.processor import Processor, Stopped

    loop, Processor._loop = Processor._loop, lambda self: None
    try:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            lib = Library(root / "library.json")
            lib.add_pending([{"id": "abcdefghij1"}, {"id": "abcdefghij2"}])
            for v in ("yt_abcdefghij1", "yt_abcdefghij2"):
                lib.set_field(v, source="youtube")
            p = Processor(root, Store(root / "tr"), lib, None, None, None, None, None, None, lambda m: None)
            p.add_many(["yt_abcdefghij1", "yt_abcdefghij2"])
            a, b = p._job("yt_abcdefghij1"), p._job("yt_abcdefghij2")
            assert p._next_download() is a
            p.set_held("yt_abcdefghij1", True)
            assert a["held"] and p._next_download() is b and p._stopped(a) and not p._stopped(b)
            p.add("yt_abcdefghij1", front=True)          # "Do first" on something stopped: it goes on
            assert "held" not in a and p._next_download() is a
            p.set_paused(True)
            assert p._next_download() is None and p._stopped(b)
            p.focus = {"vid": "yt_abcdefghij2", "t": 0.0}  # what is being watched is downloaded anyway
            assert p._next_download() is b and not p._stopped(b)
            p.focus = {"vid": None, "t": 0.0}
            p.set_paused(False)
            lib.set_field("yt_abcdefghij1", media="/media/yt/x.mp4")
            p.set_held("yt_abcdefghij1", True)
            assert p._next() is None                     # stopped: it isn't processed
            p.set_held("yt_abcdefghij1", False)
            assert p._next() is a
            assert issubclass(Stopped, Exception)
    finally:
        Processor._loop = loop


def test_vaults():
    """Libraries: each in its own folder; a video lives in only one and can be moved with its files."""
    from vt.vaults import Vaults

    with tempfile.TemporaryDirectory() as d:
        data = Path(d) / "data"
        vs = Vaults(data)
        vs.main.library.add_pending([{"id": "abcdefghij1"}])
        (data / "youtube").mkdir(exist_ok=True)
        (data / "youtube" / "abcdefghij1.m4a").write_bytes(b"x")
        vs.main.library.set_field("yt_abcdefghij1", media="/media/yt/abcdefghij1.m4a")
        tr = vs.store.open("yt_abcdefghij1")
        tr.save()
        sci = vs.create("Ciencia", str(Path(d) / "otro disco" / "ciencia"), prefs={"theme_style": "pastel"})
        assert vs.get("ciencia") is sci and sci.prefix == "/v/ciencia"
        assert vs.of("yt_abcdefghij1") is vs.main
        moved, skipped = vs.move(["yt_abcdefghij1"], "ciencia")
        assert (moved, skipped) == (1, 0) and vs.of("yt_abcdefghij1") is sci
        assert (sci.root / "youtube" / "abcdefghij1.m4a").exists() and not (data / "youtube" / "abcdefghij1.m4a").exists()
        assert (sci.root / "transcripts" / "yt_abcdefghij1.json").exists()
        assert sci.public_library()["videos"]["yt_abcdefghij1"]["media"] == "/v/ciencia/media/yt/abcdefghij1.m4a"
        assert sci.file("/media/yt/../../x") is None                       # without leaving the folder
        assert vs.library.data["videos"]["yt_abcdefghij1"]["id"] == "yt_abcdefghij1"  # the queue sees them all
        again = Vaults(data)                                               # on restart it is still there
        assert again.get("ciencia").name == "Ciencia" and again.get("ciencia").meta["prefs"]["theme_style"] == "pastel"
        (sci.root / "mio.txt").write_text("no es de la biblioteca")
        vids = vs.remove("ciencia", delete_files=True)
        assert vids == ["yt_abcdefghij1"] and (sci.root / "mio.txt").exists()  # only its own is deleted
        assert not (sci.root / "youtube").exists() and vs.get("ciencia") is None


def test_access_and_webhooks():
    """Access: local owner, guests per library, API keys; signed webhooks."""
    import hashlib
    import hmac
    import http.server
    import threading
    import time as _t

    from vt import events
    from vt.auth import Auth
    from vt.httpws import Request
    from vt.vaults import Vaults
    from vt.webhooks import Webhooks

    with tempfile.TemporaryDirectory() as d:
        data = Path(d)
        vs = Vaults(data)
        sci = vs.create("Ciencia")
        assert vs.create("Océanos").id == "oceanos"                         # the /b/<id> link without broken accented characters
        auth = Auth(data / "auth.json", vs)
        req = lambda peer="127.0.0.1", **h: Request("GET", "/", {}, {"host": "127.0.0.1:8765", **{k.replace("_", "-"): v for k, v in h.items()}}, peer)
        assert auth.access(req()).owner                                    # this computer: owner
        assert not auth.access(req(x_forwarded_for="1.2.3.4")).any         # through a tunnel: remote
        assert not auth.access(req("192.168.1.5")).any                     # everything is private
        auth.set_vault_access("ciencia", "public", "view")
        a = auth.access(req("192.168.1.5"))
        assert a.can_view("ciencia") and not a.can_import("ciencia") and not a.can_view("principal")
        auth.set_vault_access("ciencia", "password", "import", "secreta1")
        assert not auth.access(req("192.168.1.5")).any
        assert auth.login("mala", "ciencia") is None
        tok = auth.login("secreta1", "ciencia")
        a = auth.access(req("192.168.1.5", cookie=f"vt_s={tok}"))
        assert a.can_import("ciencia") and not a.owner
        auth.set_vault_access("ciencia", "password", "import", "otra1234")  # new password: the old session doesn't get in
        assert not auth.access(req("192.168.1.5", cookie=f"vt_s={tok}")).any
        auth.set_vault_access("ciencia", "password", "import", "otra1234")
        tok2 = auth.login("otra1234", "ciencia")
        auth.set_vault_access("ciencia", "public", "view")
        auth.set_vault_access("ciencia", "password", "import")              # sets the same password again
        assert not auth.access(req("192.168.1.5", cookie=f"vt_s={tok2}")).any  # the earlier session doesn't come back to life
        auth.set_owner_password("dueño123")
        tok = auth.login("dueño123")
        assert auth.access(req("192.168.1.5", cookie=f"vt_s={tok}")).owner
        key, token = auth.create_key("script", "ciencia", "read")
        a = auth.access(req("192.168.1.5", authorization=f"Bearer {token}"))
        assert a.perm("ciencia") == "view" and not a.can_view("principal") and "hash" not in auth.keys_public()[0]
        assert not auth.access(req("192.168.1.5", authorization="Bearer vt_falsa")).any

        got = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                got.append((self.headers["X-VT-Event"], self.headers["X-VT-Signature"], body))
                self.send_response(204)
                self.end_headers()

            def log_message(self, *a):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        hooks = Webhooks(data / "webhooks.json")
        h = hooks.upsert({"url": f"http://127.0.0.1:{srv.server_port}/x", "events": ["video.processed"], "vault": "ciencia"})
        events.emit("video.processed", "principal", video="a")             # another library: no
        events.emit("video.downloaded", "ciencia", video="b")              # another event: no
        events.emit("video.processed", "ciencia", video="c")
        events.emit("library.created", "ciencia", name="Ciencia")         # "name" in the data doesn't clash
        for _ in range(50):
            if got:
                break
            _t.sleep(0.05)
        srv.shutdown()
        assert len(got) == 1 and got[0][0] == "video.processed"
        sig = "sha256=" + hmac.new(h["secret"].encode(), got[0][2], hashlib.sha256).hexdigest()
        assert got[0][1] == sig and b'"video": "c"' in got[0][2]
        events._sinks.remove(hooks.on_event)


def test_same_origin():
    """Another site open in the browser can't use the app (CSRF / cross-origin WebSocket)."""
    import asyncio

    from vt.auth import same_origin
    from vt.httpws import AppServer

    h = {"host": "127.0.0.1:8765"}
    assert same_origin(h)                                                  # no Origin: curl, scripts
    assert same_origin({**h, "origin": "http://127.0.0.1:8765"})
    assert not same_origin({**h, "origin": "https://malo.example"})
    assert not same_origin({**h, "origin": "null"})
    assert same_origin({**h, "origin": "https://t.example.com", "x-forwarded-host": "t.example.com"})
    assert same_origin({**h, "origin": "https://t.example.com/"}, ("https://t.example.com",))

    async def run():
        hits = []

        async def api(req):
            hits.append(req.method)
            return 200, {"ok": True}, {}

        async def ws(sock):
            hits.append("ws")

        srv = AppServer({}, {"/ws": ws}, http_routes={"/api/v1": api}, origin_ok=same_origin)
        server = await asyncio.start_server(srv._handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]

        async def ask(lines):
            r, w = await asyncio.open_connection("127.0.0.1", port)
            w.write(("\r\n".join(lines + [f"Host: 127.0.0.1:{port}", "Content-Length: 0", "", ""])).encode())
            await w.drain()
            status = (await r.readline()).decode()
            w.close()
            return int(status.split()[1])

        evil = "Origin: https://malo.example"
        assert await ask(["POST /api/v1/queue HTTP/1.1", evil]) == 403
        assert await ask(["GET /ws HTTP/1.1", "Upgrade: websocket", "Connection: Upgrade",
                          "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==", evil]) == 403
        assert await ask(["GET /api/v1 HTTP/1.1", evil]) == 200                # reading doesn't change anything
        assert await ask(["POST /api/v1/queue HTTP/1.1", evil, "Authorization: Bearer vt_x"]) == 200
        assert await ask(["POST /api/v1/queue HTTP/1.1", f"Origin: http://127.0.0.1:{port}"]) == 200
        assert await ask(["POST /api/v1/queue HTTP/1.1"]) == 200
        assert hits == ["GET", "POST", "POST", "POST"]
        server.close()

    asyncio.run(run())


if __name__ == "__main__":
    test_same_origin()
    test_access_and_webhooks()
    test_vaults()
    test_download_only_queue()
    test_playlist_library_and_srt()
    test_cookies_import()
    test_audiofx()
    test_speaker_tracker()
    test_streaming_commits_sentences()
    test_store_overlap_and_ranges()
    test_textproc()
    print("ok")


def test_renamed_video_keeps_its_name(tmp_path):
    from vt.library import Library

    lib = Library(tmp_path / "library.json")
    lib.register("lk_0123456789abcdef", source="link", title="21_10")
    assert lib.rename_video("lk_0123456789abcdef", "  Clase   de estadística ")
    # what arrives later (download, opening it in the browser) doesn't overwrite the name
    lib.set_field("lk_0123456789abcdef", title="21_10", duration=60)
    lib.set_fields({"lk_0123456789abcdef": {"title": "21_10"}})
    lib.register("lk_0123456789abcdef", title="21_10")
    v = Library(tmp_path / "library.json").data["videos"]["lk_0123456789abcdef"]
    assert v["title"] == "Clase de estadística" and v["duration"] == 60
    assert not lib.rename_video("lk_0123456789abcdef", "   ") and not lib.rename_video("no_existe_123", "x")


def test_export_mp3_and_skips_unavailable():
    """A batch goes on even if one video is no longer on YouTube; the audio comes out as MP3."""
    import subprocess
    import time
    import zipfile

    from vt.exporter import Exporter
    from vt.library import Library

    class YT:
        def fetch(self, *a, **k):
            raise RuntimeError("ERROR: [youtube] gone0000000: Video unavailable. This video has been removed by the uploader")

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        (root / "youtube").mkdir()
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=d=1", "-c:a", "aac",
                        str(root / "youtube" / "okokokokoko.m4a")], check=True)
        lib = Library(root / "library.json")
        for vid, title in (("yt_okokokokoko", "Sí está"), ("yt_gone0000000", "Ya no está")):
            lib.data["videos"][vid] = {"id": vid, "source": "youtube", "title": title}
        lib.set_field("yt_okokokokoko", media="/media/yt/okokokokoko.m4a", audio="/media/yt/okokokokoko.m4a")
        ex = Exporter(root, None, lib, None, YT(), type("P", (), {"values": {}})(), lambda m: None)
        job = ex.add(["yt_okokokokoko", "yt_gone0000000"], ["orig_audio"], "lote", audio="mp3")
        for _ in range(100):
            if job["state"] in ("done", "error"):
                break
            time.sleep(0.1)
        assert job["state"] == "done", job["error"]
        assert ex.public()["jobs"][0]["skipped"] == 1
        with zipfile.ZipFile(root / "exports" / job["id"] / "export.zip") as z:
            assert sorted(z.namelist()) == ["Sí está (audio original).mp3", "skipped.txt"]
            assert "ya no está disponible en YouTube" in z.read("skipped.txt").decode()
        one = ex.add(["yt_gone0000000"], ["orig_audio"])  # only that one: error with the clear reason
        for _ in range(100):
            if one["state"] in ("done", "error"):
                break
            time.sleep(0.1)
        assert one["state"] == "error" and "ya no está disponible" in one["error"]


def test_export_quality_and_destination_folder():
    """Audio in lightweight Opus (mono, smaller), straight to a chosen folder: no copy in data/exports
    or working folder; removing a download export deletes its own files."""
    import json
    import subprocess
    import time

    from vt.exporter import Exporter
    from vt.library import Library

    def wait(job):
        for _ in range(150):
            if job["state"] in ("done", "error"):
                return
            time.sleep(0.1)

    with tempfile.TemporaryDirectory() as d:
        root, dest = Path(d).resolve() / "data", Path(d).resolve() / "otro disco" / "exportado"
        (root / "youtube").mkdir(parents=True)
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=d=4", "-ac", "2", "-c:a", "aac",
                        "-b:a", "192k", str(root / "youtube" / "qqqqqqqqqqq.m4a")], check=True)
        lib = Library(root / "library.json")
        lib.data["videos"]["yt_qqqqqqqqqqq"] = {"id": "yt_qqqqqqqqqqq", "source": "youtube", "title": "Charla",
                                               "duration": 4, "media": "/media/yt/qqqqqqqqqqq.m4a",
                                               "audio": "/media/yt/qqqqqqqqqqq.m4a"}
        ex = Exporter(root, None, lib, None, None, type("P", (), {"values": {}})(), lambda m: None)
        job = ex.add(["yt_qqqqqqqqqqq"], ["orig_audio"], audio="opus", quality="low", dest=str(dest))
        wait(job)
        assert job["state"] == "done", job["error"]
        out = Path(job["path"])
        assert out == dest / "Charla (audio original).opus" and out.exists()
        assert [p.name for p in dest.iterdir()] == [out.name]  # no .translay-exporting-…
        assert not any((root / "exports").iterdir())
        info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,channels",
                                          "-of", "json", str(out)], capture_output=True, text=True).stdout)
        assert info["streams"][0] == {"codec_name": "opus", "channels": 1}
        again = ex.add(["yt_qqqqqqqqqqq"], ["orig_audio"], audio="opus", quality="low", dest=str(dest))
        wait(again)
        assert Path(again["path"]).name == "Charla (audio original) (2).opus"  # doesn't overwrite the previous one
        # several files to one folder: loose, in a folder with the name (no .zip)
        both = ex.add(["yt_qqqqqqqqqqq"], ["orig_audio", "orig_video"], "Lote", audio="mp3", quality="medium",
                      dest=str(dest))
        wait(both)
        assert both["state"] == "done", both["error"]
        assert sorted(p.name for p in Path(both["path"]).iterdir()) == ["Charla (audio original).mp3", "Charla.m4a"]
        assert Path(both["path"]) == dest / "Lote" and not list(dest.glob(".translay-*"))
        # high and in its format: the original as is; medium: re-encoded
        dl = ex.add(["yt_qqqqqqqqqqq"], ["orig_audio"], quality="medium")
        wait(dl)
        assert dl["state"] == "done" and (root / "exports" / dl["id"]).exists()
        ex.remove(dl["id"])
        assert not (root / "exports" / dl["id"]).exists()
        # deleted from Storage: they leave the panel (they can no longer be downloaded); those in a folder stay
        dl2 = ex.add(["yt_qqqqqqqqqqq"], ["orig_audio"], quality="medium")
        wait(dl2)
        assert ex.sweep(everything=True) > 0
        assert dl2 not in ex.jobs and job in ex.jobs
        for bad in ({"quality": "ultra"}, {"video": "4k"}, {"audio": "wav"}, {"dest": "relativa/sin/disco"},
                    {"dest": "\\\\10.0.0.66\\share"}, {"dest": "\\\\?\\C:\\x"}, {"dest": "//host/share"},
                    {"dest": str(root / "youtube" / "aqui")}):
            try:
                ex.add(["yt_qqqqqqqqqqq"], ["orig_audio"], **bad)
                raise AssertionError(f"debió rechazar {bad}")
            except ValueError:
                pass


def test_storage_scan_and_free():
    """Storage: counts downloads, loose files and .tmp; frees the untranslated ones without touching the translated."""
    import os
    import time

    from vt.storage import Storage
    from vt.vaults import Vaults

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        vaults = Vaults(root)
        v = vaults.main
        (root / "youtube").mkdir(exist_ok=True)
        old = time.time() - 7200
        for name, size in (("aaaaaaaaaaa.m4a", 1000), ("bbbbbbbbbbb.m4a", 3000), ("huerfano123.m4a", 500)):
            (root / "youtube" / name).write_bytes(b"x" * size)
            os.utime(root / "youtube" / name, (old, old))
        (root / "library.json.1a2b3c4d.tmp").write_text("{}")
        os.utime(root / "library.json.1a2b3c4d.tmp", (old, old))
        for vid in ("aaaaaaaaaaa", "bbbbbbbbbbb"):
            v.library.data["videos"]["yt_" + vid] = {"id": "yt_" + vid, "source": "youtube", "title": vid,
                                                     "media": f"/media/yt/{vid}.m4a", "audio": f"/media/yt/{vid}.m4a"}
        v.library.save()
        (root / "transcripts" / "yt_bbbbbbbbbbb.json").write_text("{}")  # translated
        st = Storage(root, vaults)
        r = st.scan()
        lib = r["libraries"][0]
        assert lib["media"] == {"bytes": 4000, "count": 2}
        assert lib["free"] == {"bytes": 1000, "count": 1}
        assert lib["loose"]["count"] == 2  # the orphan and the .tmp
        assert [x["video"] for x in r["largest"]] == ["yt_bbbbbbbbbbb", "yt_aaaaaaaaaaa"]
        assert st.free("untranslated") == 1000
        assert not (root / "youtube" / "aaaaaaaaaaa.m4a").exists() and (root / "youtube" / "bbbbbbbbbbb.m4a").exists()
        assert v.library.data["videos"]["yt_aaaaaaaaaaa"]["media"] == ""  # stays in the library
        assert st.free("loose") == 500 + 2
        assert not (root / "library.json.1a2b3c4d.tmp").exists()
        # the original of an export in progress isn't deleted
        st.exporter = type("E", (), {"busy_videos": lambda self: {"yt_bbbbbbbbbbb"}})()
        assert st.free("videos", videos=["yt_bbbbbbbbbbb"]) == 0
        assert v.library.data["videos"]["yt_bbbbbbbbbbb"]["media"]
        st.exporter = None
        # open (on Windows it can't be deleted): it keeps pointing to its file
        with open(root / "youtube" / "bbbbbbbbbbb.m4a", "rb"):
            if os.name == "nt":
                assert st.free("videos", videos=["yt_bbbbbbbbbbb"]) == 0
                assert v.library.data["videos"]["yt_bbbbbbbbbbb"]["media"]
        assert st.free("videos", videos=["yt_bbbbbbbbbbb"]) == 3000
        try:
            st.free("model", repo="otro/repo")
            raise AssertionError("debió rechazar un repo que no es de Translay")
        except ValueError:
            pass


def test_export_folders_by_channel_and_collection():
    """A batch from several channels: folders like the aside's groups, or a single one named after what is exported."""
    import subprocess
    import time
    import zipfile

    from vt.exporter import Exporter
    from vt.library import Library

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        (root / "youtube").mkdir()
        lib = Library(root / "library.json")
        for vid, title, channel in (("yt_aaaaaaaaaaa", "Uno", "Anthropic"), ("yt_bbbbbbbbbbb", "Dos", "Otro: canal"),
                                    ("yt_ccccccccccc", "Tres", "")):
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=d=1", "-c:a", "aac",
                            str(root / "youtube" / f"{vid[3:]}.m4a")], check=True)
            lib.data["videos"][vid] = {"id": vid, "source": "youtube", "title": title, "channel": channel,
                                       "media": f"/media/yt/{vid[3:]}.m4a", "audio": f"/media/yt/{vid[3:]}.m4a"}
        lib.data["collections"] = [{"id": "p1", "name": "Lista", "kind": "playlist", "items": ["yt_bbbbbbbbbbb"]},
                                   {"id": "c1", "name": "Charlas", "items": ["yt_aaaaaaaaaaa", "yt_bbbbbbbbbbb"]},
                                   {"id": "c2", "name": "Otra", "items": ["yt_aaaaaaaaaaa"]}]
        ex = Exporter(root, None, lib, None, None, type("P", (), {"values": {}})(), lambda m: None)
        vids = ["yt_aaaaaaaaaaa", "yt_bbbbbbbbbbb", "yt_ccccccccccc"]
        names = {}
        for layout in ("flat", "channel", "collection", "playlist", "folder"):
            job = ex.add(vids, ["orig_audio"], "Todos (3)", layout=layout, folder="Todos" if layout == "folder" else "")
            for _ in range(100):
                if job["state"] in ("done", "error"):
                    break
                time.sleep(0.1)
            assert job["state"] == "done", job["error"]
            with zipfile.ZipFile(root / "exports" / job["id"] / "export.zip") as z:
                names[layout] = sorted(z.namelist())
        assert names["flat"] == ["Dos (audio original).m4a", "Tres (audio original).m4a", "Uno (audio original).m4a"]
        assert names["channel"] == ["Anthropic/Uno (audio original).m4a", "Otro canal/Dos (audio original).m4a",
                                    "Sin canal/Tres (audio original).m4a"]
        assert names["collection"] == ["Charlas/Dos (audio original).m4a", "Charlas/Uno (audio original).m4a",
                                       "Sin colección/Tres (audio original).m4a"]
        assert names["playlist"] == ["Lista/Dos (audio original).m4a", "Sin playlist/Tres (audio original).m4a",
                                     "Sin playlist/Uno (audio original).m4a"]
        assert names["folder"] == ["Todos/Dos (audio original).m4a", "Todos/Tres (audio original).m4a",
                                   "Todos/Uno (audio original).m4a"]
        try:
            ex.add(vids, ["orig_audio"], layout="carpetas")
            raise AssertionError("debió rechazar el layout")
        except ValueError:
            pass


def test_model_usage_and_info():
    """Last use of each model (data/models.json) and what it is for, with the profiles that use it."""
    from vt import modelusage
    from vt.modelset import info as model_info

    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "models.json"
        modelusage.configure(f)
        since = modelusage.snapshot()["since"]
        assert since > 0 and modelusage.snapshot()["used"] == {}
        modelusage.mark("Systran/faster-whisper-small")
        first = modelusage.snapshot()["used"]["Systran/faster-whisper-small"]
        modelusage.mark("Systran/faster-whisper-small")  # shortly after: doesn't write again
        assert modelusage.snapshot()["used"]["Systran/faster-whisper-small"] == first
        modelusage.configure(f)  # on restart it is kept, with the same record start
        assert modelusage.snapshot() == {"since": since, "used": {"Systran/faster-whisper-small": first}}
        modelusage._path = None
    info = model_info()
    assert "Ligero" in info["Systran/faster-whisper-small"]["profiles"]
    assert info["openbmb/VoxCPM2"]["profiles"] == [] and info["openbmb/VoxCPM2"]["purpose"]


def test_modelset_plan_and_prune(monkeypatch):
    """Each profile with its models; the plan says what still has to be downloaded and what stops being used; Storage
    deletes at once the ones the profile doesn't use (never another app's)."""
    from vt import modelset
    from vt.storage import Storage

    assert modelset.VOICE_REPOS["omnivoice"] in modelset.repos("balanced")
    assert modelset.VOICE_REPOS["omnivoice"] not in modelset.repos("subtitles")
    assert "Systran/faster-whisper-small" in modelset.repos("light")
    with tempfile.TemporaryDirectory() as d:
        cache = Path(d)
        monkeypatch.setattr(modelset, "path", lambda repo: cache / repo.replace("/", "--"))
        monkeypatch.setattr(modelset, "have", lambda repo: modelset.path(repo).exists())
        for repo in ("Systran/faster-whisper-small", "openbmb/VoxCPM2", "otra/app"):
            (modelset.path(repo)).mkdir()
            (modelset.path(repo) / "model.bin").write_bytes(b"x" * 1000)
        plan = modelset.plan("light")
        assert "Systran/faster-whisper-small" not in [m["repo"] for m in plan["missing"]]
        assert "michaelfeil/ct2fast-opus-mt-en-es" in [m["repo"] for m in plan["missing"]]
        assert plan["missing_bytes"] == sum(modelset.size(m["repo"]) for m in plan["missing"])
        assert [u["repo"] for u in plan["unused"]] == ["openbmb/VoxCPM2"]  # «otra/app» isn't Translay's
        st = Storage(cache, type("V", (), {"all": lambda self: []})(), in_use=lambda: set(modelset.repos("light")))
        monkeypatch.setattr("vt.storage.model_path", modelset.path)
        assert st.free("unused_models") == 1000
        assert not modelset.path("openbmb/VoxCPM2").exists()
        assert modelset.path("Systran/faster-whisper-small").exists() and modelset.path("otra/app").exists()


def test_trim_tail_cuts_room_noise_but_not_a_fading_voice():
    import numpy as np

    from vt.audiofx import trim_tail

    sr = 24000
    rng = np.random.default_rng(0)
    t = np.arange(int(1.0 * sr)) / sr
    voice = (0.3 * np.sin(2 * np.pi * 180 * t) * (1 + 0.5 * np.sin(2 * np.pi * 4 * t))).astype(np.float32)
    room = (0.006 * rng.standard_normal(int(0.8 * sr))).astype(np.float32)  # ~25 dB below the voice, flat
    y = trim_tail(np.concatenate([voice, room]), sr)
    assert 1.0 <= len(y) / sr <= 1.15                   # the whole voice, without the 0.8 s of noise
    fading = (voice * np.linspace(1, 0.02, len(voice))).astype(np.float32)
    assert len(trim_tail(fading, sr)) == len(fading)    # a fading voice isn't a flat floor
