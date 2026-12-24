"""Lab: does the final pass's revision (vt/revise.py) complete a cut sentence with what the next one says?

When recognition cuts in the middle of an idea, the model tends to finish it with the sentence it gets as context:
the idea is said twice and the voice does not fit in its time. Takes from an already revised transcript the cut
sentences (without a final period): those that overran and others as control, and revises them again with each way of
asking.

  before     the usual prompt, with the next sentence
  without    without the next sentence
  warning    with the next one, and warning that the sentence is cut and where it ends
  no-warning without the next one, with the warning

For each way it counts how many grow more than 1.25 times the draft and how many bring 3 words or more that are only
in the next one. Needs the GPU and TRANSLAY_LLAMA_SERVER.

  python tools/lab/revise_cut.py --data <data> --video yt_Yp_u1NpbkJg --out data/labs/revise_cut
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from vt import revise  # noqa: E402

WARN = (" The recognizer cut this sentence before its end: it may stop in the middle of an idea. Translate only the words "
        "of «Sentence» and stop where it stops, even if the translation is left unfinished; the rest is translated with "
        "the next sentence.")
FORMS = {"before": (True, False), "without": (False, False), "warning": (True, True), "no-warning": (False, True)}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", required=True, type=Path, help="data folder with the video already revised (final_speed.py)")
    ap.add_argument("--video", required=True)
    ap.add_argument("--spilled", type=int, default=30)
    ap.add_argument("--control", type=int, default=15)
    ap.add_argument("--forms", nargs="+", default=list(FORMS), choices=list(FORMS))
    ap.add_argument("--llm", default="gemma4-e4b")
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "labs" / "revise_cut")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    import os

    from vt import llm, names
    from vt.vaults import Vaults

    vault = Vaults(a.data).of(a.video)
    tr = json.loads((a.data / "transcripts" / f"{a.video}.json").read_text(encoding="utf-8"))
    segs = sorted(tr["segments"], key=lambda s: s["start"])
    title = tr.get("name", "")
    listed = names.video_names(vault, a.video, " ".join(s["text"] for s in segs))

    def draft(s):
        return (s.get("rev") or {}).get("draft") or s["translation"]

    rows = []
    for i, s in enumerate(segs[:-1]):
        if s.get("rev") and revise.is_cut(s["text"]):
            now = (s.get("fit") or {}).get("draft") or s["translation"]
            rows.append((revise.spilled(now, draft(s), draft(segs[i + 1])), len(now) / len(draft(s)), i))
    bad = [r for r in sorted(rows, reverse=True) if r[0] >= 3 or r[1] > 1.25][: a.spilled]
    good = [r for r in rows if r[0] == 0 and r[1] <= 1.15]
    good = good[:: max(1, len(good) // max(1, a.control))][: a.control]
    print(f"{len(rows)} cut; {len(bad)} overrun and {len(good)} control", flush=True)
    srv = llm.Server(Path(os.environ["TRANSLAY_LLAMA_SERVER"]), llm.model_file(a.llm), ctx=4096, gpu_layers=99)
    srv.start()
    res = []
    try:
        for kind, group in (("over", bad), ("control", good)):
            for _, _, i in group:
                s, nxt = segs[i], segs[i + 1]
                before = [x["text"] for x in segs[max(0, i - revise.CONTEXT):i]]
                row = {"id": s["id"], "kind": kind, "src": s["text"], "next": nxt["text"], "draft": draft(s), "next_draft": draft(nxt)}
                for form in a.forms:
                    use_next, warn = FORMS[form]
                    msgs = revise.prompt(title, before, s["text"], draft(s), "en", tr.get("target", "es"),
                                         after=[nxt["text"]] if use_next else [], names=listed)
                    if warn:
                        msgs[0]["content"] = msgs[0]["content"].replace(" Reply with the translation only.", WARN + " Reply with the translation only.")
                    ans = srv.chat(msgs, max_tokens=320, temperature=0.0, chat_template_kwargs={"enable_thinking": False})["text"]
                    row[form] = revise.clean(ans, draft(s)) or draft(s)
                res.append(row)
    finally:
        srv.stop()
    (a.out / "answers.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    for kind in ("over", "control"):
        part = [r for r in res if r["kind"] == kind]
        for f in a.forms:
            long = sum(len(r[f]) > 1.25 * len(r["draft"]) for r in part)
            sp = sum(revise.spilled(r[f], r["draft"], r["next_draft"]) >= 3 for r in part)
            same = sum(r[f] == r[a.forms[0]] for r in part)
            ratio = sum(len(r[f]) for r in part) / max(1, sum(len(r["draft"]) for r in part))
            print(f"{kind:8} {f:10} of {len(part)}: grow >1.25: {long:3} · with the next one: {sp:3} "
                  f"· length ×{ratio:.2f} · same as «{a.forms[0]}»: {same}")


if __name__ == "__main__":
    main()
