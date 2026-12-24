"""Qué frase doblada suena en cada momento (web/js/dubaudio.js › nextDub), con la función de verdad en Node.

    python -m pytest tests/test_player_voice.py
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

JS = (Path(__file__).resolve().parent.parent / "web/js/dubaudio.js").read_text(encoding="utf-8")
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(not NODE, reason="sin Node")

# reproduce de principio a fin como la página: una vuelta cada 80 ms mientras no suena nada
PLAY = """
const run = (segs, speed) => {
  const said = [], last = segs.at(-1);
  let t = 0, ended = null;
  while (t < last.start + last.dub.dur + 20) {
    const n = nextDub(segs, t, ended, (s) => !s.loading);
    if (n) {
      said.push([n.seg.id, +n.offset.toFixed(2), +(t - n.seg.start).toFixed(2)]);
      t += (n.seg.dub.dur - n.offset) / n.rate;
      ended = { id: n.seg.id, start: n.seg.start, at: t };
    }
    t += 0.08 * speed;
  }
  return said;
};
"""


def node(code: str):
    parts = [re.search(rf"^const {k} = .*?;", JS, re.M)[0] for k in ("SLIP_S", "CATCH_UP")]
    parts += [re.search(r"^function nextDub\(.*?^}", JS, re.M | re.S)[0], PLAY, f"console.log(JSON.stringify({code}))"]
    return json.loads(subprocess.run([NODE, "-"], input="\n".join(parts), capture_output=True, text=True, encoding="utf-8",
                                     check=True, timeout=30).stdout)


def play(spans, speed=1.0):
    segs = [{"id": i, "start": s, "dub": {"dur": d}} for i, (s, d) in enumerate(spans)]
    return node(f"run({json.dumps(segs)}, {speed})")


@pytest.mark.parametrize("speed", [1.0, 1.5, 2.0])
def test_a_quick_exchange_is_said_whole_in_order_and_once(speed):
    said = play([(0, 7.0), (6, 2.1), (7.1, 8.8), (14.5, 1.9), (15.4, 1.3), (16.4, 8.9), (25.4, 6.1)], speed)
    assert [x[0] for x in said] == list(range(7))
    assert all(offset < 0.2 for _, offset, _ in said)


def test_the_end_of_a_faster_sentence_is_not_said_again():
    # la segunda va atrasada, así que se dice a 1,08× y termina antes de lo que dura su archivo
    assert [x[0] for x in play([(0, 5.3), (5, 10.0), (30, 1.0)])] == [0, 1, 2]


def test_the_voice_catches_up_with_the_picture():
    said = play([(0, 3.0), (1, 3.0)] + [(2 + 4 * i, 4.0) for i in range(20)])
    assert max(x[2] for x in said) > 1.5
    assert said[-1][2] < 0.3


def test_after_a_jump_it_starts_where_the_video_is():
    segs = [{"id": 0, "start": 0, "dub": {"dur": 5}}, {"id": 1, "start": 6, "dub": {"dur": 5}}]
    assert node(f"nextDub({json.dumps(segs)}, 8, null, () => true)")["offset"] == 2


def test_a_delay_too_long_returns_to_the_video():
    segs = [{"id": 0, "start": 0, "dub": {"dur": 20}}, {"id": 1, "start": 2, "dub": {"dur": 3}},
            {"id": 2, "start": 19, "dub": {"dur": 4}}]
    n = node(f"nextDub({json.dumps(segs)}, 20, {{id: 0, at: 20}}, () => true)")
    assert n["seg"]["id"] == 2


def test_a_sentence_replaced_while_it_sounds_is_not_said_again():
    segs = [{"id": 1, "start": 0, "dub": {"dur": 3}}, {"id": 9, "start": 2, "dub": {"dur": 4}},
            {"id": 3, "start": 4, "dub": {"dur": 2}}]  # la 2 sonaba y ahora es la 9
    n = node(f"nextDub({json.dumps(segs)}, 4.6, {{id: 2, start: 2, at: 4.6}}, () => true)")
    assert n["seg"]["id"] == 3
    assert node(f"nextDub({json.dumps(segs)}, 7, {{id: 8, start: 5, at: 7}}, () => true)") is None


def test_two_sentences_with_the_same_id_do_not_loop():
    segs = [{"id": 2, "start": 0, "dub": {"dur": 3}}, {"id": 2, "start": 2, "dub": {"dur": 3}}]
    assert node(f"nextDub({json.dumps(segs)}, 4, {{id: 2, start: 2, at: 4}}, () => true)") is None
