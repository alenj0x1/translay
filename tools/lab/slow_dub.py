"""¿Se nota alargar un poco una frase doblada que quedó corta para su espacio?

Cuando la traducción a ritmo natural dura mucho menos que lo que habla la persona, el doblaje calla mientras ella
sigue hablando. Alargarla con WSOLA (vt/audiofx.time_stretch, sin cambiar el tono) llena parte de ese hueco; este
laboratorio toma frases dobladas reales de una carpeta de datos, escribe cada una a su ritmo y alargada a cada ritmo
pedido, y compara la naturalidad (UTMOS22, 1–5) frase por frase.

    python tools/lab/slow_dub.py --data <carpeta de datos> --videos yt_x yt_y --rates 0.92 0.85 --n 40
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
        sys.exit("sin UTMOS: falta el modelo (ver tools/lab/dub_quality.py --utmos)")
    base = np.array([mos[str(p)] for p in paths[1.0]])
    print(f"{len(files)} frases · ritmo natural: UTMOS {base.mean():.2f}")
    for r in a.rates:
        x = np.array([mos[str(p)] for p in paths[r]])
        d = x - base
        print(f"  ritmo {r:.2f}: UTMOS {x.mean():.2f} · diferencia {d.mean():+.3f} "
              f"(peor en {np.mean(d < -0.1):.0%} de las frases por más de 0,1)")
    for ps in paths.values():
        for p in ps:
            p.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
