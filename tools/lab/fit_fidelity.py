"""Lab: shortening sentences for timed dubbing without losing meaning (vt/fit.py), on sentences the app already shortened.

From library videos, the sentences the first version shortened (`fit.draft` is the full translation, `translation`
the shortened one). For each, the new policy runs again from the full translation:

  1. the local model (Gemma 4 E4B, as the final pass) writes versions with vt/fit.prompt;
  2. the voice engine estimates each one's length with that person's voice; the translator scores fidelity;
  3. vt/fit.choose picks (or keeps the full translation).

Measures, old (as shortened today) vs new:
  fill       how much of its slot the dubbed sentence lasts (median; low = silence after it)
  silence    % of sentences lasting under 80 % of their slot
  kept       % where the new policy keeps the full translation
And writes blind.json (full / old / new, shuffled) for a blind meaning grade; `--score` prints the table.

    python tools/lab/fit_fidelity.py --videos yt_MN9dGgmLyso yt_zjkBMFhNj_g -n 40
    python tools/lab/fit_fidelity.py --score
"""

import argparse
import json
import random
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from vt import fit, llm  # noqa: E402

DATA = Path.home() / "Videos" / "Translay"
OUT = ROOT / "data" / "labs" / "fit_fidelity"


def rows_for(vid: str, n: int) -> list[dict]:
    tr = json.loads((DATA / "transcripts" / f"{vid}.json").read_text(encoding="utf-8"))
    voices = json.loads((DATA / "voices" / vid / "voices.json").read_text(encoding="utf-8"))
    segs = sorted(tr["segments"], key=lambda s: s["start"])
    pos = {s["id"]: i for i, s in enumerate(segs)}
    done = [s for s in segs if s.get("fit") and s.get("dub") and not s.get("manual")]
    step = max(1, len(done) // n)
    out = []
    for s in done[::step][:n]:
        i = pos[s["id"]]
        v = voices.get(str(s.get("speaker"))) or next(iter(voices.values()))
        out.append({"vid": vid, "id": s["id"], "src": s["text"], "draft": s["fit"]["draft"], "old": s["translation"],
                    "slot": s["dub"]["slot"], "ref": str(DATA / "voices" / vid / v["file"]), "ref_text": v["text"],
                    "before": [(x["text"], (x.get("fit") or {}).get("draft") or x.get("translation") or "")
                               for x in segs[max(0, i - fit.CONTEXT):i]]})
    return out


def produce(rows: list[dict], model: str):
    from vt.translate import load_translator
    from vt.tts import TTSClient

    tts = TTSClient("omnivoice")
    try:
        for r in rows:
            r["draft_s"], r["old_s"] = tts.estimate([r["draft"], r["old"]], r["ref"], r["ref_text"], clean_ref="auto")
    finally:
        tts.close()
    exe = llm.ensure("cuda", ROOT / "data" / "labs" / "agent")
    srv = llm.Server(exe, llm.model_file(model), ctx=8192, gpu_layers=99)
    srv.start()
    try:
        for r in rows:
            p = fit.prompt(r["src"], r["draft"], fit.target_syllables(r["draft"], r["draft_s"], r["slot"], "es"),
                           r["before"], "es")
            res = srv.chat(p, max_tokens=320, temperature=0.7, chat_template_kwargs={"enable_thinking": False})
            r["cands"] = fit.parse(res["text"])
    finally:
        srv.stop()
    tts = TTSClient("omnivoice")
    mt = load_translator("opus-big", tgt="es")
    try:
        for r in rows:
            r["cand_s"] = tts.estimate(r["cands"], r["ref"], r["ref_text"], clean_ref="auto") if r["cands"] else []
            sc = mt.score([r["src"]] * (len(r["cands"]) + 2), [r["draft"], r["old"]] + r["cands"])
            r["draft_sc"], r["old_sc"], r["cand_sc"] = sc[0], sc[1], sc[2:]
            pick = fit.choose(r["draft"], r["cands"], r["cand_s"], r["cand_sc"], r["draft_s"], r["slot"], r["src"],
                              draft_score=r["draft_sc"]) if r["cands"] else None
            r["new"], r["new_s"] = (pick[0], pick[1]["natural"]) if pick else (r["draft"], r["draft_s"])
            r["kept"] = pick is None
            print(f"  {r['vid']}/{r['id']}: {'completa' if r['kept'] else r['new']}", flush=True)
    finally:
        tts.close()


def report(rows: list[dict]):
    for k in ("old", "new"):
        f = [min(r[k + "_s"], r["slot"]) / r["slot"] for r in rows]
        print(f"{k}: fill median {statistics.median(f):.2f} · under 80 % of slot {100 * sum(x < 0.8 for x in f) / len(f):.0f} %"
              f" · needs speed-up >1.15 {100 * sum(r[k + '_s'] > r['slot'] * 1.15 for r in rows) / len(rows):.0f} %")
    print(f"new keeps the full translation in {100 * sum(r['kept'] for r in rows) / len(rows):.0f} %")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--videos", nargs="+", default=["yt_MN9dGgmLyso", "yt_zjkBMFhNj_g"])
    ap.add_argument("-n", type=int, default=40)
    ap.add_argument("--model", default="gemma4-e4b")
    ap.add_argument("--label", default="run1")
    ap.add_argument("--score", action="store_true")
    a = ap.parse_args()
    d = OUT / a.label
    if a.score:
        b = json.loads((d / "blind.json").read_text(encoding="utf-8"))
        g = {x["n"]: x for x in json.loads((d / "grades.json").read_text(encoding="utf-8"))}
        tot: dict[str, list] = {}
        for x in b:
            for letter, name in x["_key"].items():
                if x["n"] in g:
                    tot.setdefault(name, []).append(g[x["n"]]["grades"][letter][0])
        for name, v in tot.items():
            print(f"{name}: meaning {statistics.mean(v):.2f} · full meaning {100 * sum(m == 3 for m in v) / len(v):.0f} % "
                  f"· meaning error {100 * sum(m <= 1 for m in v) / len(v):.0f} %")
        return
    d.mkdir(parents=True, exist_ok=True)
    rows = [r for v in a.videos for r in rows_for(v, a.n)]
    produce(rows, a.model)
    (d / "rows.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    report(rows)
    rnd = random.Random(3)
    blind = []
    for i, r in enumerate(rows):
        c = [("full", r["draft"]), ("old", r["old"]), ("new", r["new"])]
        rnd.shuffle(c)
        blind.append({"n": i, "context": [b[0] for b in r["before"]], "source": r["src"],
                      "candidates": {chr(65 + j): t for j, (_, t) in enumerate(c)},
                      "_key": {chr(65 + j): k for j, (k, _) in enumerate(c)}})
    (d / "blind.json").write_text(json.dumps(blind, ensure_ascii=False, indent=1), encoding="utf-8")
    (d / "to_grade.json").write_text(json.dumps([{k: v for k, v in x.items() if k != "_key"} for x in blind],
                                                ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
