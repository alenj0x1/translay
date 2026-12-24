"""Screen recording in parts (vt/capture.py): order, retries, cuts and final assembly."""

import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vt import capture  # noqa: E402
from vt.capture import Captures, parse_crop, parse_opts  # noqa: E402

CID = "cap_abcdef123456"


async def chunks(data: bytes):
    yield data


def run(coro):
    return asyncio.run(coro)


def make_caps(root: Path) -> Captures:
    return Captures(lambda vid, lib: root)


def test_parts_in_order_retries_and_gaps():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        caps = make_caps(root)
        assert run(caps.part(CID, 0, chunks(b"aaa"), None)) == (200, "next=1")
        assert run(caps.part(CID, 0, chunks(b"aaa"), None)) == (200, "next=1")  # retry: it isn't duplicated
        assert run(caps.part(CID, 2, chunks(b"ccc"), None)) == (409, "next=1")  # 1 is missing
        assert run(caps.part(CID, 1, chunks(b"bbb"), None)) == (200, "next=2")
        assert (root / "captures" / f"{CID}.webm.part").read_bytes() == b"aaabbb"


def test_resume_discards_unconfirmed_bytes():
    # the server went down after writing and before noting it: the extra is discarded
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        caps = make_caps(root)
        run(caps.part(CID, 0, chunks(b"aaa"), None))
        part = root / "captures" / f"{CID}.webm.part"
        part.write_bytes(b"aaaXXXX")
        assert run(caps.part(CID, 1, chunks(b"bbb"), None)) == (200, "next=2")
        assert part.read_bytes() == b"aaabbb"
        # another instance (restarted server) continues from what was noted
        assert run(make_caps(root).part(CID, 2, chunks(b"c"), None)) == (200, "next=3")


def test_parse_options():
    assert parse_crop("11,21,641,361") == (10, 20, 640, 360)
    assert parse_crop("0,0,8,8") is None and parse_crop("x") is None
    o = parse_opts({"q": "nada", "fps": "15", "crop": ""})
    assert o == {"quality": "medium", "fps": 15, "crop": None, "sizes": [], "t0": 0.0}
    assert parse_opts({"t0": "1765400000123"})["t0"] == 1765400000.123
    cmd = capture.convert_cmd(Path("a"), Path("b"), "low", 15, (0, 0, 640, 360))
    vf = cmd[cmd.index("-vf") + 1]
    assert "crop=" in vf and "min(480" in vf and "fps=15" in vf
    assert cmd[cmd.index("-maxrate") + 1] == "600k"
    assert "-vn" in capture.convert_cmd(Path("a"), Path("b"), "audio", 30, None)


def test_source_that_changes_shape():
    """From a phone (portrait) to a screen: a canvas that fits both, without distortion."""
    assert capture.parse_sizes("1080x2340,1920x1080,1920x1080,x,9x9") == [(1080, 2340), (1920, 1080)]
    assert capture.canvas([(1080, 2340), (1920, 1080)], 720) == (1280, 720)
    assert capture.canvas([(1920, 1080), (1916, 1080)], 720) is None  # a window that resized itself
    assert capture.canvas([(1280, 720)], 720) is None
    cmd = capture.convert_cmd(Path("a"), Path("b"), "medium", 30, None, [(1080, 2340), (1920, 1080)])
    vf = cmd[cmd.index("-vf") + 1]
    assert "force_original_aspect_ratio=decrease" in vf and "pad=1280:720" in vf


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="sin ffmpeg")
@pytest.mark.parametrize("quality,crop,ext", [("medium", None, "mp4"), ("low", "100,50,320,240", "mp4"),
                                              ("audio", None, "m4a")])
def test_finish_builds_file_once(quality, crop, ext):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        src = root / "src.webm"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=640x480:rate=30:d=3",
                        "-f", "lavfi", "-i", "sine=f=440:d=3", "-c:v", "libvpx", "-b:v", "500k", "-c:a", "libopus",
                        "-shortest", str(src)], check=True)
        data = src.read_bytes()
        caps = make_caps(root)
        size = 4096  # arbitrary parts, like MediaRecorder's
        pieces = [data[i:i + size] for i in range(0, len(data), size)]
        for i, b in enumerate(pieces):
            assert run(caps.part(CID, i, chunks(b), None))[0] == 200
        got = []
        opts = parse_opts({"q": quality, "crop": crop or ""})

        async def both():
            # two "Finish" at once (retry after a cut): a single conversion
            return await asyncio.gather(caps.finish(CID, len(pieces), opts, None, lambda *a, **k: got.append(a)),
                                        caps.finish(CID, len(pieces), opts, None, lambda *a, **k: got.append(a)))

        r1, r2 = run(both())
        assert r1 == r2 == (200, f"{CID}.{ext}")
        assert len(got) == 1
        out, thumb, dur = got[0]
        assert out.exists() and 2.5 < dur < 3.5
        assert (thumb is None) == (quality == "audio")
        assert not (root / "captures" / f"{CID}.webm.part").exists()
        assert json.loads((root / "captures" / f"{CID}.json").read_text())["done"] == out.name
        # already assembled: responds instantly, even if repeated
        assert run(caps.finish(CID, len(pieces), opts, None, lambda *a, **k: got.append(a))) == (200, out.name)
        assert len(got) == 1
        if crop:
            r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "stream=width,height",
                                "-of", "csv=p=0", str(out)], capture_output=True, text=True)
            assert r.stdout.strip() == "320,240"


def test_finish_waits_for_missing_parts():
    with tempfile.TemporaryDirectory() as tmp:
        caps = make_caps(Path(tmp))
        run(caps.part(CID, 0, chunks(b"a"), None))
        assert run(caps.finish(CID, 3, parse_opts({}), None, lambda *a, **k: None)) == (409, "next=1")


def _webm(root: Path, secs: int) -> bytes:
    src = root / f"src{secs}.webm"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"testsrc=size=320x240:rate=15:d={secs}",
                    "-f", "lavfi", "-i", f"sine=f=440:d={secs}", "-c:v", "libvpx", "-b:v", "300k", "-c:a", "libopus",
                    "-shortest", str(src)], check=True)
    return src.read_bytes()


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="sin ffmpeg")
def test_abandoned_capture_is_finished_by_the_server():
    """The page doesn't come back (browser closed, another address): the server assembles it on its own with the parts'
    options; if the page later comes back with what was missing, it is added and reassembled in full."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        data = _webm(root, 4)
        pieces = [data[i:i + 4096] for i in range(0, len(data), 4096)]
        half = len(pieces) // 2
        caps = make_caps(root)
        q = {"q": "ligera", "fps": "15", "title": "Mi grabación", "lib": "principal", "crop": "", "sizes": "320x240"}
        for i in range(half):
            assert run(caps.part(CID, i, chunks(pieces[i]), None, q))[0] == 200
        got = []

        def register_for(cid, lib, title, quality):
            assert (cid, lib, title, quality) == (CID, "principal", "Mi grabación", "low")
            return lambda *a, **k: got.append(a)

        meta = root / "captures" / f"{CID}.json"
        at = json.loads(meta.read_text())["at"]
        assert run(caps.sweep([root], register_for, now=at + 5)) == []  # more may still arrive
        assert run(caps.sweep([root], register_for, now=at + capture.IDLE_S + 1)) == [CID]
        out, _, dur = got[0]
        assert out.exists() and dur > 0
        st = json.loads(meta.read_text())
        assert st["done"] == out.name and st["auto"]
        assert (root / "captures" / f"{CID}.webm.part").exists()  # it is kept in case the page comes back
        assert run(caps.sweep([root], register_for, now=at + capture.IDLE_S + 100)) == []  # it isn't reassembled

        # the page comes back with the rest and finishes it: it is reassembled with everything
        for i in range(half, len(pieces)):
            assert run(caps.part(CID, i, chunks(pieces[i]), None, q))[0] == 200
        assert run(caps.finish(CID, len(pieces), parse_opts(q), None, lambda *a, **k: got.append(a))) == (200, out.name)
        assert len(got) == 2 and 3.5 < got[1][2] < 4.5
        assert not (root / "captures" / f"{CID}.webm.part").exists()
        assert "auto" not in json.loads(meta.read_text())


def test_sweep_leaves_alone_what_is_still_arriving_or_empty():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        caps = make_caps(root)
        run(caps.part(CID, 0, chunks(b"a"), None, {"q": "medium"}))
        at = json.loads((root / "captures" / f"{CID}.json").read_text())["at"]
        assert run(caps.sweep([root], lambda *a, **k: None, now=at + 10)) == []
        assert run(caps.sweep([root / "no-existe"], lambda *a, **k: None, now=at + 1e6)) == []


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="sin ffmpeg")
def test_page_confirms_what_the_server_already_built():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        data = _webm(root, 2)
        caps = make_caps(root)
        q = {"q": "audio"}
        run(caps.part(CID, 0, chunks(data), None, q))
        at = json.loads((root / "captures" / f"{CID}.json").read_text())["at"]
        got = []
        assert run(caps.sweep([root], lambda *a: (lambda *b, **k: got.append(b)), now=at + capture.IDLE_S + 1)) == [CID]
        # the page comes back with nothing new: the video already exists and what was received is left over
        assert run(caps.finish(CID, 1, parse_opts(q), None, lambda *a, **k: got.append(a))) == (200, f"{CID}.m4a")
        assert len(got) == 1
        assert not (root / "captures" / f"{CID}.webm.part").exists()


def test_mute_others_needs_a_known_window():
    """Without a recognizable window nothing is muted, and restoring with nothing saved doesn't touch the sound."""
    from vt import appmute
    from vt.prefs import SCHEMA

    assert appmute.window_exe("screen:0:0") == "" and appmute.window_exe("") == ""
    assert appmute.window_exe("window:0:0") == ""  # a window that no longer exists
    with tempfile.TemporaryDirectory() as tmp:
        am = appmute.AppMute(Path(tmp) / "muted.json")
        assert am.mute_others("screen:0:0", object()) == {"error": "no_window" if appmute.AVAILABLE else "unsupported"}
        assert am.restore() == 0
        assert am.restore(owner=object()) == 0  # another tab doesn't restore what one requested
    assert next(p for p in SCHEMA if p["key"] == "rec_mute_others")["default"] is False


def test_capture_stops_before_filling_the_disk(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        caps = make_caps(root)
        assert run(caps.part(CID, 0, chunks(b"aaa"), None)) == (200, "next=1")
        monkeypatch.setattr(capture, "_free", lambda folder: capture.KEEP_FREE)  # the disk reached the reserve
        assert run(caps.part(CID, 1, chunks(b"bbb"), None)) == (507, "sin espacio para seguir grabando")
        monkeypatch.setattr(capture, "_free", lambda folder: 1 << 40)
        monkeypatch.setattr(capture, "MAX_CAPTURE", 5)  # the cap of a recording
        assert run(caps.part(CID, 1, chunks(b"bbb"), None))[0] == 507
        assert (root / "captures" / f"{CID}.webm.part").read_bytes() == b"aaa"  # what was recorded stays


# ------------------------------------------------------------------ backup sound (vt/sysaudio.py)
def _media(path: Path, secs: int, audio: str | None, video: bool = True):
    """A test file: image (or not) and the audio that `audio` says (lavfi filter) or none."""
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    if video:
        cmd += ["-f", "lavfi", "-i", f"testsrc=size=320x240:rate=15:d={secs}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", audio]
    cmd += (["-c:v", "libvpx", "-b:v", "300k"] if video else []) + (["-c:a", "libopus"] if audio else [])
    subprocess.run(cmd + ["-t", str(secs), str(path)], check=True)


def _db(path: Path, start: float, dur: float) -> float:
    r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-ss", str(start), "-t", str(dur), "-i", str(path),
                        "-vn", "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True)
    return float(r.stderr.split("mean_volume:")[1].split()[0])


def _finish_with_backup(root: Path, src: Path, backups: list[tuple[str, float]], q: str = "medium"):
    """Uploads `src` in parts with backups (lavfi filter, seconds from t0 at which each one started) and finishes it."""
    t0 = 1_765_400_000.0
    caps = make_caps(root)
    d = root / "captures"
    d.mkdir(exist_ok=True)
    for i, (audio, off) in enumerate(backups):
        _media(d / f"{CID}.sys{i}.ogg", 10, audio, video=False)
        (d / f"{CID}.sys{i}.json").write_text(json.dumps({"start": t0 + off, "device": f"d{i}", "rate": 48000}))
    data = src.read_bytes()
    pieces = [data[i:i + 4096] for i in range(0, len(data), 4096)]
    for i, b in enumerate(pieces):
        run(caps.part(CID, i, chunks(b), None))
    got = []
    opts = parse_opts({"q": q, "t0": str(t0 * 1000)})
    code, name = run(caps.finish(CID, len(pieces), opts, None, lambda *a, **k: got.append((a, k))))
    assert code == 200, name
    (out, _, dur), kw = got[0]
    assert not list(d.glob(f"{CID}.sys*")), "el respaldo se borra con lo recibido"
    return out, dur, kw["replaced"]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="sin ffmpeg")
def test_backup_fills_a_recording_without_sound():
    """The browser delivered a silent track (Zoom was playing on another output): the final video carries the backup's
    sound, even if it started before the recording, and the queue knows which stretches to transcribe again."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        src = root / "src.webm"
        _media(src, 6, "anullsrc=r=48000:cl=stereo")
        out, dur, replaced = _finish_with_backup(root, src, [("anullsrc=r=48000:cl=stereo", -1), ("sine=f=440:d=10", -1)])
        assert 5.5 < dur < 6.5
        assert replaced and replaced[0][0] == 0 and replaced[-1][1] >= 5
        assert _db(out, 0.5, 5) > -40


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="sin ffmpeg")
@pytest.mark.parametrize("browser", ["sine=f=440:d=4,apad=whole_dur=8", "sine=f=440:d=4"])
def test_backup_fills_only_where_the_sound_was_lost(browser):
    """The browser track went silent halfway (the headphones were disconnected), or ended before the picture:
    what had sound stays the same and from the cut on comes the backup."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        src = root / "src.webm"
        _media(src, 8, browser)
        out, _, replaced = _finish_with_backup(root, src, [("sine=f=1000:d=10", 0.5)])
        assert len(replaced) == 1 and 3 <= replaced[0][0] <= 5 and replaced[0][1] >= 7
        assert _db(out, 0.5, 3) > -40 and _db(out, 5, 2.5) > -40
        # what comes before the cut is the browser's sound (440 Hz), not the mix with the backup (1000 Hz)
        r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-ss", "1", "-t", "2", "-i", str(out), "-vn",
                            "-af", "highpass=f=900,highpass=f=900,highpass=f=900,volumedetect", "-f", "null", "-"], capture_output=True, text=True)
        assert float(r.stderr.split("mean_volume:")[1].split()[0]) < -48


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="sin ffmpeg")
def test_backup_is_left_out_when_the_recording_has_sound():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        src = root / "src.webm"
        _media(src, 5, "sine=f=440:d=5")
        out, _, replaced = _finish_with_backup(root, src, [("sine=f=1000:d=10", 0)])
        assert replaced == [] and _db(out, 0.5, 4) > -40
        # and without sound on either side: nothing to replace
        root2 = root / "b"
        root2.mkdir()
        _media(root2 / "src.webm", 5, "anullsrc=r=48000:cl=stereo")
        _, _, replaced = _finish_with_backup(root2, root2 / "src.webm", [("anullsrc=r=48000:cl=stereo", 0)])
        assert replaced == []


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="sin ffmpeg")
def test_backup_gives_sound_to_a_recording_without_an_audio_track():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        src = root / "src.webm"
        _media(src, 5, None)
        out, dur, replaced = _finish_with_backup(root, src, [("sine=f=440:d=10", 0)])
        assert 4.5 < dur < 5.6 and replaced
        assert _db(out, 0.5, 4) > -40


def test_silent_ranges():
    loud, mute = -20.0, -91.0
    browser = [loud] * 3 + [mute] * 5 + [loud] * 2 + [mute] * 2 + [loud]
    backup = [loud] * len(browser)
    assert capture.silent_ranges(browser, backup) == [(3, 8)]  # the 2 s pause doesn't count
    assert capture.silent_ranges(browser, [mute] * len(browser)) == []  # the backup has nothing either
