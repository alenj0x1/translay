"""Lab: la revisión de la pasada final (vt/revise.py), ¿completa una frase cortada con lo que dice la siguiente?

Cuando el reconocimiento corta a mitad de una idea, el modelo tiende a terminarla con la frase que recibe como contexto:
la idea se dice dos veces y la voz no cabe en su tiempo. Toma de una transcripción ya revisada las frases cortadas (sin
punto final): las que se pasaron y otras de control, y las revisa de nuevo con cada forma de pedirlo.

  antes      el prompt de siempre, con la frase siguiente
  sin        sin la frase siguiente
  aviso      con la siguiente, y avisando que la frase está cortada y dónde termina
  sin-aviso  sin la siguiente, con el aviso

Por forma cuenta cuántas crecen más de 1,25 veces el borrador y cuántas traen 3 palabras o más que solo están en la
siguiente. Necesita la GPU y TRANSLAY_LLAMA_SERVER.

  python tools/lab/revise_cut.py --data <datos> --video yt_Yp_u1NpbkJg --out data/labs/revise_cut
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
FORMS = {"antes": (True, False), "sin": (False, False), "aviso": (True, True), "sin-aviso": (False, True)}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", required=True, type=Path, help="carpeta de datos con el video ya revisado (final_speed.py)")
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
    print(f"{len(rows)} cortadas; {len(bad)} pasadas y {len(good)} de control", flush=True)
    srv = llm.Server(Path(os.environ["TRANSLAY_LLAMA_SERVER"]), llm.model_file(a.llm), ctx=4096, gpu_layers=99)
    srv.start()
    res = []
    try:
        for kind, group in (("pasada", bad), ("control", good)):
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
    for kind in ("pasada", "control"):
        part = [r for r in res if r["kind"] == kind]
        for f in a.forms:
            long = sum(len(r[f]) > 1.25 * len(r["draft"]) for r in part)
            sp = sum(revise.spilled(r[f], r["draft"], r["next_draft"]) >= 3 for r in part)
            same = sum(r[f] == r[a.forms[0]] for r in part)
            ratio = sum(len(r[f]) for r in part) / max(1, sum(len(r["draft"]) for r in part))
            print(f"{kind:8} {f:10} de {len(part)}: crecen >1,25: {long:3} · con la siguiente: {sp:3} · largo ×{ratio:.2f} · iguales a «{a.forms[0]}»: {same}")


if __name__ == "__main__":
    main()
