"""Checks videos already processed with the final pass, in a data folder (--data).

Per video: people and how much each one speaks, sentences whose voice was dubbed with a reference other than their
person's final one (voice change), silence after the dubbing (more than 0.5 s before the next sentence, when the
original was still speaking), how much of its space each sentence fills and how many exceed it. It also writes
`to_grade.json` with the translator's draft and the final translation of a sample of sentences (random order, without
saying which is which) to grade them blind, and `--score` reads `grades.json`.

    python tools/lab/final_check.py --data <folder> --videos yt_x yt_y --out data/labs/final_check/run1
    python tools/lab/final_check.py --out data/labs/final_check/run1 --score
"""
import argparse
import json
import random
import statistics as st
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


def load(data: Path, vid: str) -> dict:
    return json.loads((data / "transcripts" / f"{vid}.json").read_text(encoding="utf-8"))


def check(data: Path, vid: str) -> dict:
    tr = load(data, vid)
    segs = sorted((s for s in tr["segments"] if s.get("translation")), key=lambda s: s["start"])
    meta = {}
    mp = data / "voices" / vid / "voices.json"
    if mp.exists():
        meta = json.loads(mp.read_text(encoding="utf-8"))
    talk = {}
    for s in segs:
        k = str(s.get("speaker"))
        talk[k] = talk.get(k, 0) + (s["end"] - s["start"])
    off_ref = sum(1 for s in segs if (s.get("dub") or {}).get("ref")
                  and str(s.get("speaker")) in meta and s["dub"]["ref"] != meta[str(s.get("speaker"))].get("file"))
    refs = {}
    for s in segs:
        r = (s.get("dub") or {}).get("ref")
        if r:
            refs.setdefault(str(s.get("speaker")), set()).add(r)
    no_ref = sum(1 for s in segs if s.get("dub") and not s["dub"].get("ref"))
    fills, over, gaps = [], 0, 0
    for a, b in zip(segs, segs[1:] + [None]):
        d = a.get("dub") or {}
        if not d.get("dur"):
            continue
        slot = (b["start"] if b else a["end"] + 0.3) - a["start"]
        if slot <= 0:
            continue
        fills.append(d["dur"] / slot)
        over += d["dur"] > slot + 0.05
        # silence from the voice while the original is still speaking: the dubbing ends more than 0.5 s before the original
        # sentence (or than the next one, if it starts earlier)
        if b and min(a["end"], b["start"]) - (a["start"] + d["dur"]) > 0.5:
            gaps += 1
    n = len(fills) or 1
    return {
        "video": vid, "name": tr.get("name", ""), "sentences": len(segs), "final_pass": tr.get("people_pass"),
        "people": {k: round(v) for k, v in sorted(talk.items(), key=lambda x: -x[1])},
        "dubbed_with_old_voice": off_ref, "refs_per_person": {k: len(v) for k, v in refs.items()}, "dubbed_before_final": no_ref,
        "revised": sum(1 for s in segs if s.get("rev")), "shortened": sum(1 for s in segs if s.get("fit")),
        "fill_median": round(st.median(fills), 2) if fills else None,
        "under_80": round(sum(f < 0.8 for f in fills) / n, 3), "over_slot": round(over / n, 3),
        "silence_while_speaking": round(gaps / n, 3),
    }


def voice_drift(data: Path, vid: str, emb) -> dict:
    """Voice changes that can be heard: each dubbed sentence's voiceprint against the mean of those of its person. A
    sentence below 0.5 similarity sounds like another voice."""
    from vt.audiofx import read_wav
    from vt.speakers import SR, embed_long

    tr = load(data, vid)
    E, who = [], []
    for s in tr["segments"]:
        f = (s.get("dub") or {}).get("file")
        if not f or not (data / "audio" / f).exists():
            continue
        x, sr = read_wav(data / "audio" / f)
        if sr != SR:
            x = np.interp(np.arange(0, len(x), sr / SR), np.arange(len(x)), x).astype(np.float32)
        if len(x) < 1.6 * SR:
            continue
        e = embed_long(emb, x)
        if e is not None:
            E.append(e)
            who.append(str(s.get("speaker")))
    out = {}
    for p in set(who):
        X = np.array([e for e, w in zip(E, who) if w == p])
        c = X.mean(0)
        c /= np.linalg.norm(c) + 1e-9
        sim = X @ c
        out[p] = {"clips": len(X), "median_sim": round(float(np.median(sim)), 3), "other_voice": int((sim < 0.5).sum())}
    return out


def sample(data: Path, vids: list[str], per: int, rnd: random.Random) -> list[dict]:
    items = []
    for vid in vids:
        tr = load(data, vid)
        order = sorted(tr["segments"], key=lambda s: s["start"])
        pick = [i for i, s in enumerate(order) if s.get("translation") and s.get("rev")]
        for i in sorted(rnd.sample(pick, min(per, len(pick)))):
            s = order[i]
            draft = (s.get("rev") or {}).get("draft") or ""
            c = [("draft", draft), ("final", s["translation"])]
            rnd.shuffle(c)
            items.append({"video": vid, "title": tr.get("name", ""), "context": [x["text"] for x in order[max(0, i - 3):i]],
                          "source": s["text"], "candidates": {"A": c[0][1], "B": c[1][1]},
                          "_key": {"A": c[0][0], "B": c[1][0]}})
    return items


def score(out: Path):
    blind = json.loads((out / "blind.json").read_text(encoding="utf-8"))
    grades = json.loads((out / "grades.json").read_text(encoding="utf-8"))
    acc = {}
    for b, g in zip(blind, grades):
        for letter, (meaning, issues) in g["grades"].items():
            k = b["_key"][letter]
            a = acc.setdefault(k, {"n": 0, "m": 0, "full": 0, "err": 0, "issues": {}})
            a["n"] += 1
            a["m"] += meaning
            a["full"] += meaning == 3
            a["err"] += meaning <= 1
            for i in issues or []:
                a["issues"][i] = a["issues"].get(i, 0) + 1
    for k, a in acc.items():
        print(f"{k}: meaning {a['m'] / a['n']:.2f} · full {a['full'] / a['n']:.0%} · error {a['err'] / a['n']:.0%} · "
              f"issues {a['issues']}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data", type=Path)
    ap.add_argument("--videos", nargs="*", default=[])
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--per", type=int, default=25, help="sentences per video to grade blind")
    ap.add_argument("--score", action="store_true")
    ap.add_argument("--voices", action="store_true", help="also measure voice changes in the dubbed audio")
    a = ap.parse_args()
    if a.score:
        return score(a.out)
    a.out.mkdir(parents=True, exist_ok=True)
    rows = [check(a.data, v) for v in a.videos]
    if a.voices:
        from vt.speakers import SpeakerEmbedder
        emb = SpeakerEmbedder()
        for r in rows:
            r["voices"] = voice_drift(a.data, r["video"], emb)
    for r in rows:
        print(json.dumps(r, ensure_ascii=False))
    (a.out / "report.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    items = sample(a.data, a.videos, a.per, random.Random(7))
    (a.out / "blind.json").write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    (a.out / "to_grade.json").write_text(json.dumps([{k: v for k, v in x.items() if k != "_key"} | {"n": i}
                                                     for i, x in enumerate(items)], ensure_ascii=False, indent=1),
                                         encoding="utf-8")
    print(f"{len(items)} sentences to grade in {a.out / 'to_grade.json'}")


if __name__ == "__main__":
    main()
