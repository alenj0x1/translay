"""Lab: who speaks in each sentence, online (as the app does while it listens) vs a second pass over the whole video.

For each video of the library: the original audio (youtube/<id>.m4a) is decoded once, every sentence gets its voice
print (vt/speakers.py, WeSpeaker ResNet34; long sentences as the mean of 3 s windows) and is grouped:

  online     vt/speakers.SpeakerTracker fed sentence by sentence, as during processing (today)
  ahc@T      agglomerative clustering over the whole video (average linkage, cosine distance < T), then groups with
             less than MIN_S seconds of speech go to the closest big group

Prints per video: groups found, seconds per group, and sample sentences of each group (to check by reading: the
host asks, the guests answer). Results: data/labs/diarize/<id>.json.

    python tools/lab/diarize.py yt_Yp_u1NpbkJg yt_MN9dGgmLyso --thresholds 0.5 0.6 0.7
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from vt.speakers import SR, SpeakerEmbedder, SpeakerTracker  # noqa: E402

DATA = Path.home() / "Videos" / "Translay"
OUT = ROOT / "data" / "labs" / "diarize"


def decode(path: Path) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.float32)


def embed_all(emb: SpeakerEmbedder, x: np.ndarray, segs: list[dict]) -> list[np.ndarray | None]:
    out = []
    for s in segs:
        a = x[int(s["start"] * SR):int(s["end"] * SR)]
        if len(a) > 4.5 * SR:  # ventanas de 3 s: una huella por frase larga mezcla menos
            w = [emb.embed(a[i:i + 3 * SR]) for i in range(0, len(a) - 2 * SR, 3 * SR)]
            w = [e for e in w if e is not None]
            e = np.mean(w, axis=0) if w else None
            out.append(e / np.linalg.norm(e) if e is not None else None)
        else:
            out.append(emb.embed(a))
    return out


def ahc(E: np.ndarray, dur: np.ndarray, th: float, min_s: float) -> np.ndarray:
    """Agrupamiento aglomerativo (enlace promedio, distancia coseno) y grupos chicos al grupo grande más cercano."""
    n = len(E)
    groups = [[i] for i in range(n)]
    S = E @ E.T
    sim = S.copy()
    np.fill_diagonal(sim, -9)
    size = np.ones(n)
    alive = np.ones(n, bool)
    while True:
        m = np.where(alive[:, None] & alive[None, :], sim, -9)
        i, j = np.unravel_index(np.argmax(m), m.shape)
        if 1 - m[i, j] >= th:
            break
        # enlace promedio: la similitud media entre los miembros
        sim[i, :] = (sim[i, :] * size[i] + sim[j, :] * size[j]) / (size[i] + size[j])
        sim[:, i] = sim[i, :]
        sim[i, i] = -9
        size[i] += size[j]
        groups[i] += groups[j]
        alive[j] = False
        sim[j, :] = -9
        sim[:, j] = -9
    gs = [groups[k] for k in range(n) if alive[k]]
    secs = [dur[g].sum() for g in gs]
    big = [g for g, s in zip(gs, secs) if s >= min_s] or [max(gs, key=len)]
    cents = [E[g].mean(0) / np.linalg.norm(E[g].mean(0)) for g in big]
    lab = np.zeros(n, int)
    for k, g in enumerate(big):
        lab[g] = k
    for g, s in zip(gs, secs):
        if s < min_s:
            for i in g:
                lab[i] = int(np.argmax([c @ E[i] for c in cents]))
    return lab


def report(name: str, segs, lab, dur):
    print(f"  {name}: {len(set(lab))} personas · " + ", ".join(
        f"{k}={dur[lab == k].sum():.0f}s/{(lab == k).sum()}" for k in sorted(set(lab))))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("videos", nargs="+")
    ap.add_argument("--thresholds", nargs="+", type=float, default=[0.55, 0.65, 0.75])
    ap.add_argument("--min-s", type=float, default=20.0)
    ap.add_argument("--data", type=Path, default=None, help="library folder (default: ~/Videos/Translay)")
    ap.add_argument("--show", type=float, default=None, help="threshold whose groups are printed with sentences")
    a = ap.parse_args()
    global DATA
    DATA = a.data or DATA
    OUT.mkdir(parents=True, exist_ok=True)
    emb = SpeakerEmbedder()
    for vid in a.videos:
        tr = json.loads((DATA / "transcripts" / f"{vid}.json").read_text(encoding="utf-8"))
        segs = sorted(tr["segments"], key=lambda s: s["start"])
        cache = OUT / f"{vid}.npz"
        if cache.exists():
            E = np.load(cache)["E"]
        else:
            x = decode(DATA / "youtube" / f"{vid.removeprefix('yt_')}.m4a")
            es = embed_all(emb, x, segs)
            E = np.array([e if e is not None else np.zeros(256, np.float32) for e in es], np.float32)
            np.savez(cache, E=E)
        ok = np.linalg.norm(E, axis=1) > 0
        dur = np.array([s["end"] - s["start"] for s in segs])
        print(f"{vid}  {tr.get('name', '')[:70]}  ({ok.sum()}/{len(segs)} con huella)")
        app = np.array([s.get("speaker") if s.get("speaker") is not None else -1 for s in segs])
        report("app (guardado)", segs, app, dur)
        t = SpeakerTracker()
        on = np.array([t.resolve(t.assign(e if o else None, d)[0]) if o else -1 for e, o, d in zip(E, ok, dur)])
        on = np.array([t.resolve(v) if v >= 0 else -1 for v in on])
        report("online (hoy)", segs, on, dur)
        res = {"app": app.tolist(), "online": on.tolist()}
        Ek, dk = E[ok], dur[ok]
        sims = Ek @ Ek.T
        print(f"  similitud entre frases: mediana {np.median(sims):.2f}, p10 {np.percentile(sims, 10):.2f}")
        for th in a.thresholds:
            lab = np.full(len(segs), -1)
            lab[ok] = ahc(Ek, dk, th, a.min_s)
            report(f"ahc@{th}", segs, lab, dur)
            res[f"ahc@{th}"] = lab.tolist()
            if a.show == th:
                for k in sorted(set(lab[ok])):
                    idx = [i for i in range(len(segs)) if lab[i] == k]
                    print(f"    -- grupo {k}")
                    for i in idx[:6] + idx[len(idx) // 2:len(idx) // 2 + 3]:
                        print(f"       {segs[i]['start']:7.1f} {segs[i]['text'][:90]}")
        (OUT / f"{vid}.json").write_text(json.dumps(res), encoding="utf-8")


if __name__ == "__main__":
    main()
