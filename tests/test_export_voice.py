"""The voice of the exported video catches up when it falls behind, without overlapping or losing any sentence.

    python -m pytest tests/test_export_voice.py
"""

import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vt.audiofx import read_wav, write_wav  # noqa: E402
from vt.exporter import CATCH_UP, LATE_S, SLIP_S, SR, Exporter, voice_clips  # noqa: E402


def talk(tmp_path, spans):
    """Sentences (start, how long their voice lasts), each with its own tone."""
    segs = []
    for i, (start, dur) in enumerate(spans):
        t = np.arange(int(dur * SR)) / SR
        write_wav(tmp_path / f"{i}.wav", 0.3 * np.sin(2 * np.pi * (200 + 20 * i) * t), SR)
        segs.append({"id": i, "start": start, "end": start + dur, "dub": {"file": f"{i}.wav", "dur": dur}})
    return segs


def lags(segs, clips):
    return [a / SR - s["start"] for s, (a, _) in zip(segs, clips)]


def test_a_voice_on_time_is_left_alone(tmp_path):
    segs = talk(tmp_path, [(0, 1.0), (1.5, 1.0), (2.55, 1.0)])
    clips = voice_clips(segs, tmp_path)
    assert max(map(abs, lags(segs, clips))) < 0.001
    assert [len(x) for _, x in clips] == [SR] * 3


def test_a_late_voice_catches_up_without_a_pause(tmp_path):
    # three quick replies leave a 3 s lag; then people talk without pauses and each sentence fills its slot
    segs = talk(tmp_path, [(0, 2.0), (1, 2.0), (2, 2.0)] + [(3 + 4 * i, 4.0) for i in range(14)])
    clips = voice_clips(segs, tmp_path)
    late = lags(segs, clips)
    assert max(late) < 3.0
    assert late[-1] <= LATE_S + 0.01  # without catching up it would stay at 3 s until the end
    assert all(len(x) >= SR * s["dub"]["dur"] / CATCH_UP * 0.98 for s, (_, x) in zip(segs, clips))


def test_no_sentence_is_lost_or_overlaps_the_next(tmp_path):
    segs = talk(tmp_path, [(0, 1.5), (0.4, 1.0), (0.6, 0.6), (0.8, 2.0), (6, 1.0)])
    clips = voice_clips(segs, tmp_path)
    assert len(clips) == len(segs)
    assert all(a + len(x) <= b for (a, x), (b, _) in zip(clips, clips[1:]))
    assert clips[-1][0] == 6 * SR


def test_a_sentence_without_voice_is_skipped(tmp_path):
    segs = talk(tmp_path, [(0, 1.0), (2, 1.0)])
    (tmp_path / "0.wav").unlink()
    assert [a for a, _ in voice_clips(segs + [{"id": 9, "start": 5, "end": 6}], tmp_path)] == [2 * SR]


def test_it_goes_at_the_speed_of_the_player():
    js = (ROOT / "web/js/dubaudio.js").read_text(encoding="utf-8")
    assert float(re.search(r"const CATCH_UP = ([\d.]+);", js)[1]) == CATCH_UP
    assert float(re.search(r"const SLIP_S = ([\d.]+);", js)[1]) == SLIP_S
    assert float(re.search(r"late > ([\d.]+) && late < SLIP_S", js)[1]) == LATE_S


def test_a_damaged_sentence_does_not_stop_the_export(tmp_path):
    segs = talk(tmp_path, [(i * 2, 1.0) for i in range(8)])
    segs[0]["start"], segs[1]["start"], segs[2]["start"], segs[3]["start"] = float("nan"), float("inf"), 1e300, None
    (tmp_path / "4.wav").write_bytes(b"")
    (tmp_path / "5.wav").write_bytes((tmp_path / "5.wav").read_bytes()[:20])
    segs[6]["dub"]["file"] = "../fuera.wav"
    write_wav(tmp_path.parent / "fuera.wav", np.zeros(SR), SR)
    for rate in (0, 47999):  # a damaged header: 47999 Hz asked for 51 GB
        bad = bytearray((tmp_path / "7.wav").read_bytes())
        bad[24:28] = rate.to_bytes(4, "little")
        (tmp_path / f"r{rate}.wav").write_bytes(bad)
        segs.append({"id": 90 + rate, "start": 20, "translation": "x", "dub": {"file": f"r{rate}.wav", "dur": 1}})
    assert [a for a, _ in voice_clips(segs, tmp_path, 60)] == [14 * SR]


def test_a_voice_far_behind_hurries(tmp_path):
    segs = talk(tmp_path, [(0, 9.0), (1, 2.0)] + [(3 + 2.2 * i, 2.2) for i in range(14)])
    late = lags(segs, voice_clips(segs, tmp_path))
    assert max(late) > SLIP_S and late[-1] < SLIP_S  # with CATCH_UP only it would stay at 5.8 s


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="sin ffmpeg")
def test_the_last_sentence_is_heard_whole(tmp_path):
    root = tmp_path / "lib"
    (root / "audio" / "v").mkdir(parents=True)
    segs = talk(root / "audio", [(1, 3.0), (3.5, 3.0)])
    write_wav(tmp_path / "o.wav", np.zeros(5 * SR), SR)
    ex = Exporter.__new__(Exporter)
    ex.store = SimpleNamespace(open=lambda vid: SimpleNamespace(segments=segs))
    ex.prefs, ex._root = SimpleNamespace(values={}), lambda vid: root
    seen = []
    ex._mix("v", tmp_path / "o.wav", tmp_path / "out.mp3", seen.append)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(tmp_path / "out.mp3"), "-ar", str(SR), "-ac", "1",
                    str(tmp_path / "out.wav")], check=True)
    x, _ = read_wav(tmp_path / "out.wav")
    assert 6.6 < len(x) / SR < 7.1  # the video lasts 5 s; the second voice ends at ~6.8
    assert np.abs(x[int(6.2 * SR):int(6.6 * SR)]).max() > 0.1 and seen[-1] == 1.0


def test_a_voice_is_replaced_whole_even_while_it_plays(tmp_path):
    f = tmp_path / "a.wav"
    write_wav(f, np.zeros(SR), SR)
    with open(f, "rb"):
        write_wav(f, np.zeros(2 * SR), SR)
    assert len(read_wav(f)[0]) == 2 * SR and [p.name for p in tmp_path.iterdir()] == ["a.wav"]


def test_a_sentence_after_the_end_keeps_the_clean_background(tmp_path):
    """The background without the original voice is used if all the video's sentences have a voice: one that starts
    afterwards isn't part of it."""
    root = tmp_path / "lib"
    (root / "audio" / "v").mkdir(parents=True)
    segs = talk(root / "audio", [(1, 1.0), (5.02, 1.0)])
    for s in segs:
        s["translation"] = "x"
    tone = 0.5 * np.sin(np.arange(5 * SR) * 2 * np.pi * 440 / SR)
    write_wav(tmp_path / "o.wav", tone, SR)  # the original voice
    write_wav(tmp_path / "f.wav", np.zeros(5 * SR), SR)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(tmp_path / "f.wav"), str(root / "audio" / "v" / "fondo.m4a")],
                   check=True)
    ex = Exporter.__new__(Exporter)
    ex.store = SimpleNamespace(open=lambda vid: SimpleNamespace(segments=segs))
    ex.prefs, ex._root = SimpleNamespace(values={}), lambda vid: root
    ex._mix("v", tmp_path / "o.wav", tmp_path / "out.mp3", lambda p: None)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(tmp_path / "out.mp3"), "-ar", str(SR), "-ac", "1",
                    str(tmp_path / "out.wav")], check=True)
    x, _ = read_wav(tmp_path / "out.wav")
    assert np.abs(x[int(3 * SR):int(4 * SR)]).max() < 0.01
