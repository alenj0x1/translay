"""Lab: does MADLAD-400 translate ambiguous Korean and Japanese words better when it sees the sentences before?

Method (forced prefix): the source is «previous sentences + current sentence»; the translation of the previous
sentences (as Translay already has it) is forced as the start of the output (CTranslate2 `target_prefix`), so the
model only writes the current sentence, with the context in view. What follows the prefix is the result.

Variants
  c0     the current sentence alone (today, the baseline)
  c1     one previous sentence
  c2     two previous sentences
  c2t    two previous sentences, with the video title before them

Measures
  sense      % right meaning on tools/lab/mt_context_cases.json: the same sentence after two conversations that call
             for different meanings (sentence alone: at most one of each pair can be right). Per language.
  pairs      pairs where both meanings came out right (the context really decided).
  chrF       FLEURS ko→es and ja→es (corpus level, as tools/lab/langs_mt.py), each sentence with the ones before
             it in FLEURS order as context: the general quality must not drop.
  fallback   outputs that came back empty or without the forced prefix (the app would translate alone).
  ms/sent.   one sentence at a time (live), median of two interleaved rounds; sent./s in batches of 24 (a video).

    python tools/lab/mt_context.py                      # everything, ~5 min on an RTX 4060
    python tools/lab/mt_context.py --variants c0 c2 -n 100

Results: data/labs/mt_context/<label>/ (results.json, report.md with every translation to read).
"""

import argparse
import json
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from langs_mt import chrf, load_fleurs  # noqa: E402
from vt.translate import CT2Translator  # noqa: E402

CASES = Path(__file__).with_name("mt_context_cases.json")
OUT = ROOT / "data" / "labs" / "mt_context"
VARIANTS = {"c0": (0, False), "c1": (1, False), "c2": (2, False), "c2t": (2, True)}


def gpu_busy(samples: int = 6) -> int:
    """Median GPU use over ~3 s (one sample catches the desktop's own spikes)."""
    vals = []
    for _ in range(samples):
        out = subprocess.run(["nvidia-smi", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True).stdout
        vals.append(int(out.split()[0]) if out.strip() else 0)
        time.sleep(0.5)
    return int(statistics.median(vals))


class Contextual:
    """MADLAD with forced prefix. The params are the app's (vt/translate.py › translate_batch)."""

    def __init__(self, src: str, tgt: str = "es"):
        self.tr = CT2Translator("madlad-3b", src=src, tgt=tgt)
        self.sp = self.tr._src
        self.tgt = tgt

    def _run(self, src_tokens, prefixes=None):
        with self.tr._lock:
            return self.tr.model.translate_batch(
                src_tokens, target_prefix=prefixes, beam_size=self.tr.beam_size,
                max_decoding_length=256, repetition_penalty=1.1, no_repeat_ngram_size=4)

    def alone(self, texts: list[str], batch: int = 24) -> list[str]:
        out = []
        for k in range(0, len(texts), batch):
            src = [self.sp.encode(f"<2{self.tgt}> {t}", out_type=str) + ["</s>"] for t in texts[k:k + batch]]
            out += [self.sp.decode(r.hypotheses[0]) for r in self._run(src)]
        return out

    def with_context(self, items: list[tuple[list[str], list[str], str]], batch: int = 24) -> tuple[list[str], int]:
        """items: (context sentences, their translations, sentence). Returns (translations, fallbacks)."""
        outs, fallbacks = [], 0
        for k in range(0, len(items), batch):
            chunk = items[k:k + batch]
            src, pre = [], []
            for ctx, ctx_t, text in chunk:
                src.append(self.sp.encode(f"<2{self.tgt}> " + " ".join(ctx + [text]), out_type=str) + ["</s>"])
                pre.append(self.sp.encode(" ".join(ctx_t), out_type=str) if ctx_t else [])
            res = self._run(src, pre if any(pre) else None)
            for r, p, (_, _, text) in zip(res, pre, chunk):
                hyp = r.hypotheses[0]
                rest = self.sp.decode(hyp[len(p):]).strip() if hyp[:len(p)] == p else ""
                if not rest:
                    fallbacks += 1
                    rest = self.alone([text])[0]
                outs.append(rest)
        return outs, fallbacks


def context_for(ctx_src: list[str], ctx_tgt: list[str], n: int, title: str | None, title_t: str | None):
    s, t = ctx_src[-n:] if n else [], ctx_tgt[-n:] if n else []
    if title and n:
        s, t = [title] + s, [title_t] + t
    return s, t


def has(text: str, stems: list[str]) -> bool:
    low = text.lower()
    return any(re.search(r"(?<!\w)" + re.escape(s.lower()), low) for s in stems)


def lab_cases(m: Contextual, lang: str, pairs: list[dict], variants: list[str]) -> dict:
    cases = [(p, c) for p in pairs if p["lang"] == lang for c in p["cases"]]
    # context translated alone, as the app has it when the sentence before was translated
    ctx_t = {s: t for s, t in zip(*(lambda xs: (xs, m.alone(xs)))(
        sorted({s for _, c in cases for s in c["ctx"]} | {c["title"] for _, c in cases})))}
    out = {}
    for v in variants:
        n, title = VARIANTS[v]
        items = []
        for p, c in cases:
            s, t = context_for(c["ctx"], [ctx_t[x] for x in c["ctx"]], n, c["title"] if title else None,
                               ctx_t[c["title"]] if title else None)
            items.append((s, t, p["text"]))
        hyps, fb = m.with_context(items)
        rows = []
        for (p, c), h in zip(cases, hyps):
            rows.append({"word": p["word"], "sense": c["sense"], "text": p["text"], "out": h,
                         "ok": has(h, c["ok"]) and not has(h, c["bad"])})
        both = sum(all(r["ok"] for r in rows if r["word"] == p["word"]) for p in pairs if p["lang"] == lang)
        out[v] = {"sense": round(100 * sum(r["ok"] for r in rows) / len(rows), 1), "pairs": both,
                  "n_pairs": sum(p["lang"] == lang for p in pairs), "fallback": fb, "rows": rows}
    return out


def lab_fleurs(m: Contextual, lang: str, n: int, variants: list[str]) -> dict:
    pairs = load_fleurs(lang, "es", "test", n)
    srcs, refs = [p[0] for p in pairs], [p[1] for p in pairs]
    alone = m.alone(srcs)  # first pass (as the app's batch path): every sentence alone
    out = {}
    for v in variants:
        k, _ = VARIANTS[v]
        if k == 0:
            hyps, fb = alone, 0
        else:
            items = [(srcs[max(0, i - k):i], alone[max(0, i - k):i], s) for i, s in enumerate(srcs)]
            hyps, fb = m.with_context(items)
        out[v] = {"chrf": round(chrf(hyps, refs), 2), "fallback": fb, "hyps": hyps}
    out["_n"] = len(pairs)
    return out


def lab_speed(m: Contextual, lang: str, variants: list[str], n: int = 40, rounds: int = 2) -> dict:
    pairs = load_fleurs(lang, "es", "test", n + 24)
    srcs = [p[0] for p in pairs]
    alone = m.alone(srcs)
    lat = {v: [] for v in variants}
    for _ in range(rounds):  # interleaved: c0 c1 c2… per sentence, twice
        for i in range(2, n + 2):
            for v in variants:
                k, _ = VARIANTS[v]
                t = time.perf_counter()
                if k:
                    m.with_context([(srcs[i - k:i], alone[i - k:i], srcs[i])])
                else:
                    m.alone([srcs[i]])
                lat[v].append((time.perf_counter() - t) * 1000)
    per_s = {}
    for v in variants:
        k, _ = VARIANTS[v]
        items = [(srcs[max(0, i - k):i], alone[max(0, i - k):i], s) for i, s in enumerate(srcs)]
        t = time.perf_counter()
        m.with_context(items) if k else m.alone(srcs)
        per_s[v] = round(len(srcs) / (time.perf_counter() - t), 1)
    return {v: {"ms": round(statistics.median(lat[v]), 1), "p95": round(sorted(lat[v])[int(0.95 * len(lat[v])) - 1], 1),
                "per_s": per_s[v]} for v in variants}


def report(res: dict) -> str:
    md = [f"# MT context lab · {res['label']}\n", f"FLEURS n={res['n']} · variants {', '.join(res['variants'])}\n",
          "| Lang | Variant | Sense % | Both senses | chrF FLEURS | Fallback | ms/sent. | p95 | sent./s |",
          "|---|---|---|---|---|---|---|---|---|"]
    for lang, r in res["langs"].items():
        for v in res["variants"]:
            c, f, s = r["cases"][v], r["fleurs"][v], r.get("speed", {}).get(v, {"ms": "-", "p95": "-", "per_s": "-"})
            md.append(f"| {lang} | {v} | {c['sense']} | {c['pairs']}/{c['n_pairs']} | {f['chrf']} | "
                      f"{c['fallback'] + f['fallback']} | {s['ms']} | {s['p95']} | {s['per_s']} |")
    for lang, r in res["langs"].items():
        md.append(f"\n## {lang} · every case\n")
        rows0 = r["cases"][res["variants"][0]]["rows"]
        for i, row in enumerate(rows0):
            md.append(f"**{row['text']}** ({row['word']} → {row['sense']})\n")
            for v in res["variants"]:
                x = r["cases"][v]["rows"][i]
                md.append(f"- {v} {'✓' if x['ok'] else '✗'} {x['out']}")
            md.append("")
    return "\n".join(md)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--langs", nargs="+", default=["ko", "ja"])
    ap.add_argument("--variants", nargs="+", default=list(VARIANTS), choices=list(VARIANTS))
    ap.add_argument("-n", type=int, default=200, help="FLEURS sentences per language")
    ap.add_argument("--speed", type=int, default=40, help="sentences timed one by one (0: skip the timing)")
    ap.add_argument("--label", default=time.strftime("%Y%m%d-%H%M"))
    a = ap.parse_args()

    busy = gpu_busy()
    if busy > 15:
        sys.exit(f"The GPU is in use ({busy} %): close what uses it (Translay, a game) and run again.")
    pairs = json.loads(CASES.read_text(encoding="utf-8"))["pairs"]
    out = OUT / a.label
    out.mkdir(parents=True, exist_ok=True)
    res = {"label": a.label, "n": a.n, "variants": a.variants, "langs": {}}
    try:
        for lang in a.langs:
            print(f"{lang}: loading MADLAD-3B", flush=True)
            m = Contextual(lang)
            m.alone(["warm up"])
            r = res["langs"][lang] = {"cases": lab_cases(m, lang, pairs, a.variants)}
            print("  sense " + "  ".join(f"{v} {r['cases'][v]['sense']}%" for v in a.variants), flush=True)
            r["fleurs"] = lab_fleurs(m, lang, a.n, a.variants)
            (out / "report.md").write_text(report(res), encoding="utf-8")  # saved before the slow timing
            print("  chrF  " + "  ".join(f"{v} {r['fleurs'][v]['chrf']}" for v in a.variants), flush=True)
            if a.speed:
                r["speed"] = lab_speed(m, lang, a.variants, a.speed)
                print("  ms    " + "  ".join(f"{v} {r['speed'][v]['ms']}" for v in a.variants), flush=True)
            del m
    finally:  # what was measured is saved even if a language fails
        (out / "results.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
        if res["langs"]:
            (out / "report.md").write_text(report(res), encoding="utf-8")
            print(f"-> {out / 'report.md'}")


if __name__ == "__main__":
    main()
