"""Lab: which translation keeps the meaning of what the person said, on real sentences of the library.

Sentences come from videos already in the library (talks, podcasts, a class): every N-th sentence plus the ones
named in --ids, each with the three sentences before it. Systems:

  opus       Opus-MT tc-big, sentence by sentence (today; the stored translation before any shortening)
  hy18       Hy-MT2 1.8B (vt/llm.py, llama.cpp): background (video title + sentences before) and rules in the prompt
  hy7        Hy-MT2 7B, the same prompt
  grev       Gemma 4 E4B revises the Opus draft with the sentences before (evaluate, then the smallest edit)
  gdir       Gemma 4 E4B translates directly with the sentences before

Outputs data/labs/mt_fidelity/<label>/: outputs.json (every system per sentence, with ms) and blind.json (the
candidates shuffled per sentence, for a blind grader: meaning 0-3 and naturalness 0-2 per candidate); `--score`
reads grades.json back and prints the table.

    python tools/lab/mt_fidelity.py --videos yt_MN9dGgmLyso yt_zjkBMFhNj_g --every 25
    python tools/lab/mt_fidelity.py --label run1 --score
"""

import argparse
import json
import random
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from vt import llm  # noqa: E402

# translators built for translating (Tencent, Apache-2.0), only for this lab: they lost (see docs, development/testing)
for _m in (llm.Model("hy-mt2-1.8b", "Hy-MT2 1.8B", "tencent/Hy-MT2-1.8B-GGUF", "6c541cd9ce", "Hy-MT2-1.8B-Q4_K_M.gguf",
                     1.13, "Apache-2.0"),
           llm.Model("hy-mt2-7b", "Hy-MT2 7B", "tencent/Hy-MT2-7B-GGUF", "0924f827be", "Hy-MT2-7B-Q4_K_M.gguf", 4.62,
                     "Apache-2.0")):
    llm.MODELS.setdefault(_m.key, _m)

DATA = Path.home() / "Videos" / "Translay"
OUT = ROOT / "data" / "labs" / "mt_fidelity"
RULES = ("Keep names of people, nicknames, companies, products, models and code exactly as in the source; never "
         "translate a name. Use Latin American Spanish and address the listener with «tú». Keep every idea of the "
         "source: do not drop, add or soften anything.")


def sample(vids: list[str], every: int, ids: dict[str, list[int]]) -> list[dict]:
    rows = []
    for vid in vids:
        tr = json.loads((DATA / "transcripts" / f"{vid}.json").read_text(encoding="utf-8"))
        segs = sorted(tr["segments"], key=lambda s: s["start"])
        want = set(ids.get(vid, []))
        for i, s in enumerate(segs):
            if not s.get("translation") or s.get("manual"):
                continue
            if i % every != 7 and s["id"] not in want:
                continue
            draft = (s.get("fit") or {}).get("draft") or s["translation"]
            rows.append({"vid": vid, "id": s["id"], "title": tr.get("name", ""), "src": s["text"],
                         "before": [x["text"] for x in segs[max(0, i - 3):i]], "opus": draft})
    return rows


def p_hy(r: dict) -> str:
    bg = f"Video: {r['title']}\nWhat was said just before:\n" + "\n".join(r["before"])
    return (f"[Background Information]\n{bg}\n\n[Translation Tasks]\n1. {RULES}\n2. Translate the [Source Text] into "
            f"Spanish, taking the background information into consideration. Only output the translated result "
            f"without any additional explanation.\n\n[Source Text]\n{r['src']}")


def p_rev(r: dict) -> str:
    before = "\n".join(f"- {b}" for b in r["before"])
    return (f"Video: {r['title']}\nSentences before (English):\n{before}\n\nSentence: {r['src']}\nDraft Spanish "
            f"translation: {r['opus']}\n\nFirst check the draft against the sentence: wrong meaning for this context, "
            f"a translated name, a missing or added idea, unnatural Spanish. Then write the corrected Latin American "
            f"Spanish translation, changing only what is wrong. {RULES} Reply with the translation only.")


def p_dir(r: dict) -> str:
    before = "\n".join(f"- {b}" for b in r["before"])
    return (f"Video: {r['title']}\nSentences before (English):\n{before}\n\nSentence: {r['src']}\n\nTranslate the "
            f"sentence into Latin American Spanish as a professional subtitler would. {RULES} Reply with the "
            f"translation only.")


def p_rev2(r: dict) -> str:
    before = "\n".join(f"- {b}" for b in r["before"])
    return (f"Video: {r['title']}\nSentences before (English):\n{before}\n\nSentence: {r['src']}\nDraft Spanish "
            f"translation: {r['opus']}\n\nThe English comes from automatic speech recognition: a word that makes no "
            f"sense may be a misheard word that sounds alike; translate what the speaker clearly meant. First check "
            f"the draft against the sentence: wrong meaning for this context, a translated name, a missing or added "
            f"idea, who does what, a dropped negation, unnatural or literal Spanish. Then write the corrected Latin "
            f"American Spanish translation as a native speaker would say it, changing only what is wrong. {RULES} "
            f"Reply with the translation only.")


SYSTEMS = {"hy18": ("hy-mt2-1.8b", p_hy, dict(temperature=0.7, top_p=0.6, top_k=20, repeat_penalty=1.05)),
           "hy7": ("hy-mt2-7b", p_hy, dict(temperature=0.7, top_p=0.6, top_k=20, repeat_penalty=1.05)),
           "grev": ("gemma4-e4b", p_rev, dict(temperature=0.0)),
           "gdir": ("gemma4-e4b", p_dir, dict(temperature=0.0)),
           "grev2": ("gemma4-e4b", p_rev2, dict(temperature=0.0)),
           "e2rev2": ("gemma4-e2b", p_rev2, dict(temperature=0.0)),
           "q4rev2": ("qwen3.5-4b", p_rev2, dict(temperature=0.0))}


def run(rows: list[dict], systems: list[str], build: str):
    exe = llm.ensure(build, ROOT / "data" / "labs" / "agent")
    by_model: dict[str, list[str]] = {}
    for k in systems:
        by_model.setdefault(SYSTEMS[k][0], []).append(k)
    for key, names in by_model.items():
        srv = llm.Server(exe, llm.model_file(key), ctx=4096, gpu_layers=99)
        srv.start()
        try:
            for name in names:
                _, fn, kw = SYSTEMS[name]
                for r in rows:
                    extra = {k: v for k, v in kw.items() if k != "temperature"}
                    res = srv.chat([{"role": "user", "content": fn(r)}], max_tokens=200,
                                   temperature=kw.get("temperature", 0.0),
                                   chat_template_kwargs={"enable_thinking": False}, **extra)
                    t = res["text"].strip().strip('"').strip()
                    r[name] = t.splitlines()[0].strip() if t else ""
                    r[name + "_ms"] = round(res["total_s"] * 1000)
                print(f"  {name}: median {statistics.median(r[name + '_ms'] for r in rows)} ms/sentence", flush=True)
        finally:
            srv.stop()


def blind(rows: list[dict], systems: list[str]) -> list[dict]:
    rnd = random.Random(7)
    out = []
    for i, r in enumerate(rows):
        cands = [(s, r.get(s, "")) for s in ["opus"] + systems]
        rnd.shuffle(cands)
        out.append({"n": i, "context": r["before"], "source": r["src"],
                    "candidates": {chr(65 + j): t for j, (_, t) in enumerate(cands)},
                    "_key": {chr(65 + j): s for j, (s, _) in enumerate(cands)}})
    return out


def score(d: Path):
    b = json.loads((d / "blind.json").read_text(encoding="utf-8"))
    g = {x["n"]: x for x in json.loads((d / "grades.json").read_text(encoding="utf-8"))}
    tot: dict[str, list] = {}
    for x in b:
        gr = g.get(x["n"])
        if not gr:
            continue
        for letter, sysname in x["_key"].items():
            m, n = gr["grades"][letter]
            tot.setdefault(sysname, []).append((m, n))
    print("| System | Meaning 0-3 | % full meaning (3) | % meaning error (≤1) | Naturalness 0-2 |")
    print("|---|---|---|---|---|")
    for s, v in sorted(tot.items(), key=lambda kv: -statistics.mean(m for m, _ in kv[1])):
        ms = [m for m, _ in v]
        print(f"| {s} | {statistics.mean(ms):.2f} | {100 * sum(m == 3 for m in ms) / len(ms):.0f} | "
              f"{100 * sum(m <= 1 for m in ms) / len(ms):.0f} | {statistics.mean(n for _, n in v):.2f} |")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--videos", nargs="+", default=[])
    ap.add_argument("--every", type=int, default=25)
    ap.add_argument("--ids", default="{}", help='JSON {"video": [ids]} always included')
    ap.add_argument("--systems", nargs="+", default=list(SYSTEMS))
    ap.add_argument("--build", default="cuda")
    ap.add_argument("--label", default="run1")
    ap.add_argument("--score", action="store_true")
    ap.add_argument("--keep", nargs="*", default=[], help="systems of the reused run shown to the grader too")
    ap.add_argument("--reuse", default="", help="label of a run whose sentences (and outputs) are reused")
    a = ap.parse_args()
    d = OUT / a.label
    if a.score:
        return score(d)
    d.mkdir(parents=True, exist_ok=True)
    if a.reuse:  # the same sentences (and what was already translated) from another run
        rows = json.loads((OUT / a.reuse / "outputs.json").read_text(encoding="utf-8"))
    else:
        rows = sample(a.videos, a.every, json.loads(a.ids))
    print(f"{len(rows)} sentences", flush=True)
    t0 = time.time()
    run(rows, a.systems, a.build)
    (d / "outputs.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    shown = a.systems + [k for k in a.keep if k not in a.systems]
    (d / "blind.json").write_text(json.dumps(blind(rows, shown), ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"done in {time.time() - t0:.0f}s → {d}", flush=True)


if __name__ == "__main__":
    main()
