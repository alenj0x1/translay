"""Is it noticeable to lengthen a little a dubbed sentence that came out short for its space?

When the translation at a natural pace lasts much less than the person speaks, the dubbing goes quiet while they are
still talking. Lengthening it with WSOLA (vt/audiofx.time_stretch, without changing the pitch) fills part of that gap;
this lab takes real dubbed sentences from a data folder, writes each one at its pace and lengthened to each requested
rate, and compares naturalness (UTMOS22, 1–5) sentence by sentence.

    python tools/lab/slow_dub.py --data <data folder> --videos yt_x yt_y --rates 0.92 0.85 --n 40
"""
import argparse
import json
import random
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from dub_quality import utmos  # noqa: E402

from vt.audiofx import read_wav, time_stretch, write_wav  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--videos", nargs="+", required=True)
    ap.add_argument("--rates", nargs="+", type=float, default=[0.92, 0.85])
    ap.add_argument("--n", type=int, default=40)
    ap.add_argument("--out", type=Path, default=Path("data/labs/slow_dub"))
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    files = []
    for vid in a.videos:
        tr = json.loads((a.data / "transcripts" / f"{vid}.json").read_text(encoding="utf-8"))
        files += [a.data / "audio" / s["dub"]["file"] for s in tr["segments"]
                  if (s.get("dub") or {}).get("file") and s["dub"].get("dur", 0) > 1.5]
    random.Random(7).shuffle(files)
    files = [f for f in files if f.exists()][:a.n]
    a.out.mkdir(parents=True, exist_ok=True)
    paths = {1.0: [], **{r: [] for r in a.rates}}
    for i, f in enumerate(files):
        y, sr = read_wav(f)
        for r in paths:
            p = a.out / f"{i:03d}_{r:.2f}.wav"
            write_wav(p, time_stretch(y.astype(np.float32), sr, r), sr)
            paths[r].append(p)
    mos = utmos([p for ps in paths.values() for p in ps])
    if not mos:
        sys.exit("no UTMOS: the model is missing (see tools/lab/dub_quality.py --utmos)")
    base = np.array([mos[str(p)] for p in paths[1.0]])
    print(f"{len(files)} sentences · natural pace: UTMOS {base.mean():.2f}")
    for r in a.rates:
        x = np.array([mos[str(p)] for p in paths[r]])
        d = x - base
        print(f"  rate {r:.2f}: UTMOS {x.mean():.2f} · difference {d.mean():+.3f} "
              f"(worse in {np.mean(d < -0.1):.0%} of the sentences by more than 0.1)")
    for ps in paths.values():
        for p in ps:
            p.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
