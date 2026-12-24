"""Lab: who notices that a shortened version lost an idea? (vt/fit.py › verify_prompt)

Gathers the shortened sentences of runs already made (final_speed.py) and asks the model about each one in several
forms:

  current   does it keep every idea? YES or NO (the one that was used)
  strict    the same, saying what counts as an idea and that when in doubt it is NO
  listing   write the idea that is missing or changed, or NONE
  changes   write the part that means something else, or NONE
  examples  like «listing», with examples of what counts and what does not

With `labels.json` in --out ({"run:id": true if something was lost or changed}) it counts how many losses each form
catches and how many good versions it rejects in excess. Needs the GPU and TRANSLAY_LLAMA_SERVER.

  python tools/lab/verify_short.py --runs <folder>/completa-Yp <folder>/publico-250 --out data/labs/verify_short
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def current(src, full, short):
    return (f"Original: {src}\nFull Latin American Spanish translation: {full}\nShorter version: {short}\n\nDoes the "
            f"shorter version keep every idea of the original (it may drop only fillers, repetitions and hedges like "
            f"«you know», «basically», «really»)? Answer YES or NO.")


def strict(src, full, short):
    return (f"Original: {src}\nFull translation: {full}\nShorter version: {short}\n\nThe shorter version replaces the "
            f"full translation in a dub. Compare them idea by idea: who does what, every statement, comparison, reason, "
            f"condition, example, opinion of the speaker, negation, number and name. Dropping fillers, repetitions and "
            f"hedges («you know», «basically», «I think», «really») is fine, and so is saying the same with fewer words. "
            f"Dropping or changing anything else is not. Does the shorter version say everything the full translation "
            f"says? If in doubt, answer NO. Answer YES or NO.")


def listing(src, full, short):
    from vt import fit

    return fit.missing_prompt(src, full, short)[0]["content"]


def changes(src, full, short):
    return (f"Original: {src}\nFull translation: {full}\nShorter version: {short}\n\nThe shorter version replaces the "
            f"full translation in a dub. Fewer words and synonyms are fine. Does any part of the shorter version mean "
            f"something different from the full translation: another number or quantity, another person doing it, another "
            f"time or place, a wrong word, a sentence that no longer makes sense? Write that part, or NONE.")


def examples(src, full, short):
    return (f"You check shortened dubbing lines. Name the idea that the short line loses or changes, or NONE. Fillers, "
            f"hedges, repetitions, emphasis and wording never count.\n\n"
            f"Full: Quiero decir, creo que básicamente lo lanzamos en marzo, ¿sabes?\nShort: Lo lanzamos en marzo.\n"
            f"Answer: NONE\n\n"
            f"Full: Facturan miles de millones, y yo diseñé la primera versión en casa.\nShort: Facturan mil millones, y "
            f"la primera versión se diseñó en casa.\nAnswer: «miles de millones» became «mil millones»; who designed it\n\n"
            f"Full: Hoy vamos a hablar un poco sobre cómo la gente elige sus herramientas.\nShort: Hoy hablaremos de cómo "
            f"la gente elige sus herramientas.\nAnswer: NONE\n\n"
            f"Full: No es tan rápido porque, por cierto, nadie quiso pagar el servidor.\nShort: No es tan rápido.\n"
            f"Answer: the reason: nobody wanted to pay for the server\n\n"
            f"Full: {full}\nShort: {short}\nAnswer:")


FORMS = {"current": (current, 4), "strict": (strict, 4), "listing": (listing, 40), "changes": (changes, 40),
         "examples": (examples, 40)}


def kept(form, ans):
    a = ans.strip().upper()
    return a.startswith("YES") if form in ("current", "strict") else a.startswith("NONE")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--runs", nargs="+", type=Path)
    ap.add_argument("--llm", default="gemma4-e4b")
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "labs" / "verify_short")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    f = a.out / "answers.json"
    if a.runs:
        from vt import llm

        rows = []
        for run in a.runs:
            for p in (run / "transcripts").glob("yt_*.json"):
                for s in json.loads(p.read_text(encoding="utf-8"))["segments"]:
                    if s.get("fit"):
                        rows.append({"key": f"{run.name}:{s['id']}", "src": s["text"], "full": s["fit"]["draft"], "short": s["translation"]})
        srv = llm.Server(Path(os.environ["TRANSLAY_LLAMA_SERVER"]), llm.model_file(a.llm), ctx=4096, gpu_layers=99)
        srv.start()
        took = dict.fromkeys(FORMS, 0.0)
        try:
            for r in rows:
                for form, (make, n) in FORMS.items():
                    t = time.time()
                    r[form] = srv.chat([{"role": "user", "content": make(r["src"], r["full"], r["short"])}], max_tokens=n,
                                       temperature=0.0, chat_template_kwargs={"enable_thinking": False})["text"].strip()
                    took[form] += time.time() - t
        finally:
            srv.stop()
        f.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        print({k: round(v / max(1, len(rows)), 2) for k, v in took.items()}, "s per sentence")
    rows = json.loads(f.read_text(encoding="utf-8"))
    lab = a.out / "labels.json"
    labels = json.loads(lab.read_text(encoding="utf-8")) if lab.exists() else {}
    for form in FORMS:
        no = [r for r in rows if not kept(form, r[form])]
        line = f"{form:9} rejects {len(no)} of {len(rows)}"
        if labels:
            bad = {k for k, v in labels.items() if v}
            good = {k for k, v in labels.items() if not v}
            keys = {r["key"] for r in no}
            line += f" · catches {len(bad & keys)} of {len(bad)} losses · rejects in excess {len(good & keys)} of {len(good)}"
        print(line)


if __name__ == "__main__":
    main()
