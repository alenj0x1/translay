"""Lab: ¿qué modelo local acorta mejor las traducciones que no caben? (vt/fit.py, fase 3 del doblaje a tiempo)

Parte de lo que produjo tools/lab/timed_dub.py en la variante «natural»: las frases cuya voz, a su ritmo, dura más
que su espacio (vt/fit.py › TIGHT). Para cada modelo:

  1. el modelo (llama.cpp en la GPU, como el agente) escribe las versiones con el mismo prompt que la app;
  2. el motor de voz estima cuánto duraría cada versión con la voz de esa persona (sin generar audio) y el
     traductor puntúa su fidelidad al original;
  3. vt/fit.py › choose elige, igual que en la app.

Mide por modelo
  resueltas   % de las frases apretadas con una versión que cabe a ritmo natural
  mejoradas   % con alguna versión elegida (cabe, o dura al menos 10 % menos)
  ahorro      cuánto menos dura la elegida respecto del borrador (mediana)
  fidelidad   puntaje del traductor: borrador vs elegida (mediana; más alto = más fiel)
  vacías      % de respuestas sin versiones utilizables
  ms          mediana de milisegundos del modelo por frase

Y escribe report-<modelo>.md con cada borrador, sus versiones y la elegida, para leerlas.

    python tools/lab/timed_fit.py --models qwen3.5-4b gemma4-e2b
    python tools/lab/timed_fit.py --use qwen3.5-4b      # deja fit/<video>.fits.json para timed_dub.py --variant fit
"""

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from vt import fit, llm  # noqa: E402

OUT = ROOT / "data" / "labs" / "timed_dub"


def tight_rows(vid: str) -> list[dict]:
    meta = json.loads((OUT / "natural" / vid / "frases.json").read_text(encoding="utf-8"))
    fr = meta["frases"]
    for i, f in enumerate(fr):
        f["before"] = [(x["en"], x["es"]) for x in fr[max(0, i - fit.CONTEXT):i]]
    return [f for f in fr if f["natural"] > f["slot"] * fit.TIGHT]


def generate(models: list[str], vids: list[str], build: str):
    exe = llm.ensure(build, ROOT / "data" / "labs" / "agent")
    for key in models:
        path = OUT / "fit" / f"cands.{key}.json"
        if path.exists():
            continue
        srv = llm.Server(exe, llm.model_file(key), ctx=8192, gpu_layers=0 if build == "cpu" else 99)
        srv.start()
        out = {}
        try:
            srv.chat([{"role": "user", "content": "Hola"}], max_tokens=8, chat_template_kwargs={"enable_thinking": False})
            for vid in vids:
                for f in tight_rows(vid):
                    p = fit.prompt(f["en"], f["es"], fit.target_syllables(f["es"], f["natural"], f["slot"], "es"),
                                   f["before"], "es")
                    t0 = time.perf_counter()
                    r = srv.chat(p, max_tokens=320, temperature=0.7, chat_template_kwargs={"enable_thinking": False})
                    out[f"{vid}/{f['id']}"] = {"text": r["text"], "ms": round((time.perf_counter() - t0) * 1000)}
                    print(f"  {key} {vid}/{f['id']}: {len(fit.parse(r['text']))} versiones", flush=True)
        finally:
            srv.stop()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")


def judge(models: list[str], vids: list[str], use: str | None):
    from vt.dub import VideoVoices
    from vt.translate import load_translator
    from vt.tts import TTSClient

    tts = TTSClient("omnivoice")
    mt = load_translator("opus-big", tgt="es")
    rows = []
    try:
        for key in models:
            cands_all = json.loads((OUT / "fit" / f"cands.{key}.json").read_text(encoding="utf-8"))
            res, lines, fits = [], [f"# {key}\n"], {}
            for vid in vids:
                vv = VideoVoices(OUT / "natural" / vid / "voices", vid, None)
                for f in tight_rows(vid):
                    got = cands_all.get(f"{vid}/{f['id']}") or {}
                    cands = fit.parse(got.get("text", ""))
                    r = {"ms": got.get("ms"), "empty": not cands, "fits": False, "picked": False}
                    if cands:
                        ref, ref_text = vv.ref_for(f["speaker"])
                        secs = tts.estimate(cands, ref, ref_text, clean_ref="auto")
                        scores = mt.score([f["en"]] * len(cands), cands)
                        draft_score = mt.score([f["en"]], [f["es"]])[0]
                        pick = fit.choose(f["es"], cands, secs, scores, f["natural"], f["slot"], f["en"])
                        lines.append(f"**{f['en']}**  \nborrador ({f['natural']:.2f} s, espacio {f['slot']:.2f} s, "
                                     f"fidelidad {draft_score:.2f}): {f['es']}")
                        for c, s, sc in zip(cands, secs, scores):
                            mark = "→ " if pick and pick[0] == c else "  "
                            lines.append(f"- {mark}{c} ({s:.2f} s, {sc:.2f})")
                        lines.append("")
                        if pick:
                            text, info = pick
                            r.update(picked=True, fits=info["fits"], saving=1 - info["natural"] / f["natural"],
                                     drop=draft_score - info["score"])
                            fits.setdefault(vid, {})[str(f["id"])] = text
                    res.append(r)
            n = max(1, len(res))
            med = lambda k: round(statistics.median([x[k] for x in res if k in x]), 3) if any(k in x for x in res) else None  # noqa: E731
            row = {"modelo": key, "frases": len(res), "resueltas": round(100 * sum(x["fits"] for x in res) / n, 1),
                   "mejoradas": round(100 * sum(x["picked"] for x in res) / n, 1), "ahorro": med("saving"),
                   "caida_fidelidad": med("drop"), "vacias": round(100 * sum(x["empty"] for x in res) / n, 1),
                   "ms": med("ms")}
            rows.append(row)
            print(json.dumps(row, ensure_ascii=False), flush=True)
            (OUT / "fit" / f"report-{key}.md").write_text("\n".join(lines), encoding="utf-8")
            if use == key:
                for vid, m in fits.items():
                    (OUT / "fit" / f"{vid}.fits.json").write_text(json.dumps(m, ensure_ascii=False, indent=1),
                                                                 encoding="utf-8")
    finally:
        tts.close()
    (OUT / "fit" / "resumen.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="+", default=["qwen3.5-4b", "gemma4-e2b"])
    ap.add_argument("--videos", nargs="+", default=[])
    ap.add_argument("--use", default=None, help="el modelo cuyas versiones elegidas pasan a la variante «fit»")
    ap.add_argument("--build", default="vulkan")
    a = ap.parse_args()
    vids = a.videos or sorted(p.name for p in (OUT / "natural").glob("*") if p.is_dir())
    generate(a.models, vids, a.build)   # el modelo deja la GPU antes de que cargue la voz
    judge(a.models, vids, a.use)


if __name__ == "__main__":
    main()
