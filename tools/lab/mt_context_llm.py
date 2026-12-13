"""Lab: can a local language model fix the meaning MADLAD gets wrong, by reading the sentences before?

tools/lab/mt_context.py showed MADLAD-400 does not use context (2026-11-25: same meaning with or without the
sentences before, even translating them together). This lab tries the other way: MADLAD translates the sentence
alone (as today) and a local model (vt/llm.py, llama.cpp on the GPU) gets the sentences before, the sentence and
MADLAD's draft, and writes the final translation.

Per model:
  sense      % right meaning on tools/lab/mt_context_cases.json (two conversations per sentence)
  control    the same without the sentences before: must stay near MADLAD (if it rises, the model guesses)
  pairs      pairs where both meanings came out right
  chrF       FLEURS ko→es / ja→es: MADLAD alone vs after the model (general quality must not drop)
  ms         median ms per sentence (the model's part only)

    python tools/lab/mt_context_llm.py --models qwen3.5-4b gemma4-e4b
"""

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from langs_mt import chrf, load_fleurs  # noqa: E402
from mt_context import CASES, Contextual, gpu_busy, has  # noqa: E402
from vt import llm  # noqa: E402

OUT = ROOT / "data" / "labs" / "mt_context"
NAMES = {"ko": "Korean", "ja": "Japanese"}


def prompt(lang: str, ctx: list[str], text: str, draft: str) -> str:
    before = "\n".join(f"- {s}" for s in ctx)
    head = f"Previous sentences of the video ({NAMES[lang]}):\n{before}\n\n" if ctx else ""
    # the instruction goes LAST (tools/lab/lang_adherence.py: models follow it best there)
    return (f"{head}Sentence ({NAMES[lang]}): {text}\nDraft Spanish translation: {draft}\n\n"
            "Write the Latin American Spanish translation of the sentence. If a word in the draft has the wrong "
            "meaning for what the previous sentences talk about, fix it; otherwise keep the draft. "
            "Reply with the translation only.")


def ask(srv: llm.Server, p: str) -> tuple[str, float]:
    r = srv.chat([{"role": "user", "content": p}], max_tokens=120, temperature=0.0,
                 chat_template_kwargs={"enable_thinking": False})
    return r["text"].strip().strip('"').splitlines()[0].strip() if r["text"].strip() else "", r["total_s"] * 1000


def drafts(langs: list[str], pairs: list[dict], n: int) -> dict:
    """MADLAD alone for every case and FLEURS sentence (then it leaves the GPU for the model)."""
    out = {}
    for lang in langs:
        m = Contextual(lang)
        texts = sorted({p["text"] for p in pairs if p["lang"] == lang})
        fl = load_fleurs(lang, "es", "test", n)
        out[lang] = {"cases": dict(zip(texts, m.alone(texts))), "fleurs": fl, "fleurs_mt": m.alone([s for s, _ in fl])}
        del m
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--models", nargs="+", default=["qwen3.5-4b", "gemma4-e4b", "qwen3-4b", "gemma4-e2b", "qwen3.5-2b"])
    ap.add_argument("--langs", nargs="+", default=["ko", "ja"])
    ap.add_argument("-n", type=int, default=60, help="FLEURS sentences per language")
    ap.add_argument("--build", default="cuda", choices=["cuda", "vulkan", "cpu"])
    ap.add_argument("--busy-ok", action="store_true",
                    help="run with the GPU in use: meanings and chrF stay valid, the ms do not (marked in the report)")
    ap.add_argument("--label", default=time.strftime("llm-%Y%m%d-%H%M"))
    a = ap.parse_args()

    if (busy := gpu_busy()) > 15 and not a.busy_ok:
        sys.exit(f"The GPU is in use ({busy} %): close what uses it and run again.")
    pairs = json.loads(CASES.read_text(encoding="utf-8"))["pairs"]
    out = OUT / a.label
    out.mkdir(parents=True, exist_ok=True)
    d = drafts(a.langs, pairs, a.n)
    res = {"label": a.label, "gpu_busy_at_start": busy, "drafts": {k: v["cases"] for k, v in d.items()}, "models": {}}
    exe = llm.ensure(a.build, ROOT / "data" / "labs" / "agent")
    try:
        for key in a.models:
            srv = llm.Server(exe, llm.model_file(key), ctx=4096, gpu_layers=0 if a.build == "cpu" else 99)
            srv.start()
            try:
                ask(srv, "Hola")  # warm up
                r = res["models"][key] = {}
                for lang in a.langs:
                    rows, ms = [], []
                    for p in (p for p in pairs if p["lang"] == lang):
                        for c in p["cases"]:
                            draft = d[lang]["cases"][p["text"]]
                            got, t = ask(srv, prompt(lang, c["ctx"], p["text"], draft))
                            ctl, _ = ask(srv, prompt(lang, [], p["text"], draft))
                            ms.append(t)
                            rows.append({"word": p["word"], "sense": c["sense"], "draft": draft, "out": got, "control": ctl,
                                         "draft_ok": has(draft, c["ok"]) and not has(draft, c["bad"]),
                                         "ok": has(got, c["ok"]) and not has(got, c["bad"]),
                                         "control_ok": has(ctl, c["ok"]) and not has(ctl, c["bad"])})
                    fl, mt = d[lang]["fleurs"], d[lang]["fleurs_mt"]
                    post = []
                    for i, (s, _) in enumerate(fl):
                        got, t = ask(srv, prompt(lang, [x for x, _ in fl[max(0, i - 2):i]], s, mt[i]))
                        post.append(got or mt[i])
                        ms.append(t)
                    words = {p["word"] for p in pairs if p["lang"] == lang}
                    pct = lambda k: round(100 * sum(x[k] for x in rows) / len(rows), 1)  # noqa: E731
                    r[lang] = {"draft": pct("draft_ok"), "sense": pct("ok"), "control": pct("control_ok"),
                               "pairs": sum(all(x["ok"] for x in rows if x["word"] == w) for w in words),
                               "n_pairs": len(words),
                               "chrf_mt": round(chrf(mt, [ref for _, ref in fl]), 2),
                               "chrf_post": round(chrf(post, [ref for _, ref in fl]), 2),
                               "ms": round(statistics.median(ms)), "rows": rows}
                    print(f"{key:<12} {lang}  sense {r[lang]['draft']}% -> {r[lang]['sense']}% (control "
                          f"{r[lang]['control']}%)  pairs {r[lang]['pairs']}/{len(words)}  chrF {r[lang]['chrf_mt']} -> "
                          f"{r[lang]['chrf_post']}  {r[lang]['ms']} ms", flush=True)
            finally:
                srv.stop()
    finally:
        (out / "results.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
        md = [f"# MT context with a local model · {a.label}\n",
              "| Model | Lang | MADLAD sense % | After % | Control % | Both senses | chrF MADLAD | chrF after | ms |",
              "|---|---|---|---|---|---|---|---|---|"]
        for key, r in res["models"].items():
            for lang, x in r.items():
                md.append(f"| {key} | {lang} | {x['draft']} | {x['sense']} | {x['control']} | {x['pairs']}/{x['n_pairs']} | "
                          f"{x['chrf_mt']} | {x['chrf_post']} | {x['ms']} |")
        for key, r in res["models"].items():
            for lang, x in r.items():
                md.append(f"\n## {key} · {lang}\n")
                md += [f"- {'✓' if row['ok'] else '✗'} ({row['word']} → {row['sense']}) {row['out']}  ·  control: "
                       f"{row['control']}" for row in x["rows"]]
        (out / "report.md").write_text("\n".join(md), encoding="utf-8")
        print(f"-> {out / 'report.md'}")


if __name__ == "__main__":
    main()
