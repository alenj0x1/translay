"""La voz del video exportado se pone al día cuando se atrasa, sin pisar ni perder ninguna frase.

    python -m pytest tests/test_export_voice.py
"""

import re
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vt.audiofx import write_wav  # noqa: E402
from vt.exporter import CATCH_UP, LATE_S, SR, voice_clips  # noqa: E402


def talk(tmp_path, spans):
    """Frases (inicio, cuánto dura su voz), cada una con un tono propio."""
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
    # tres réplicas rápidas dejan 3 s de atraso; después se habla sin pausas y cada frase llena su espacio
    segs = talk(tmp_path, [(0, 2.0), (1, 2.0), (2, 2.0)] + [(3 + 4 * i, 4.0) for i in range(14)])
    clips = voice_clips(segs, tmp_path)
    late = lags(segs, clips)
    assert max(late) < 3.0
    assert late[-1] <= LATE_S + 0.01  # sin alcanzarlo quedaría en 3 s hasta el final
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
    assert float(re.search(r"late > ([\d.]+) && late < SLIP_S", js)[1]) == LATE_S
