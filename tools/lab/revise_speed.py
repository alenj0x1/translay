"""Lab: ¿en qué se va el tiempo de la revisión de traducciones (vt/fit.py › Fitter._revise) y qué la acelera sin
cambiar lo que responde?

Arma los pedidos de verdad de un video ya procesado (los mismos que haría la app: título, nombres, contexto, borrador)
y los corre con llama-server en tandas, como AgentService.complete pero SIN el descanso de «Uso del equipo»: ese
descanso se calcula aparte (al 50 % dura lo mismo que el trabajo) para separar lo que cuesta de lo que se espera.
Cada variante cambia solo las opciones del servidor o el tamaño de la tanda. Anota segundos por frase, cuánto se va en
leer (hasta la primera palabra) y en escribir, la VRAM y cuántas respuestas salen iguales a las de la variante base.

    python tools/lab/revise_speed.py --data <carpeta de datos> --video yt_XXXX --variants base ngram swa --n 56

Mirar el reloj de la tarjeta (nvidia-smi --query-gpu=clocks.gr) en cada corrida: sin --clock depende de lo que elija
el driver, y otro programa que lo sostenga hace parecer rápida la misma variante.

Necesita la GPU (con el candado, si hay otros trabajos) y TRANSLAY_LLAMA_SERVER.
"""

import argparse
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

SIMPLE = ["--spec-type", "ngram-simple", "--spec-ngram-simple-min-hits", "1"]
# nombre → (opciones de llama-server, pedidos a la vez)
VARIANTS = {
    "base": ([], 8),
    "base2": ([], 8),  # la misma, al final: cuánto cambian solas las respuestas y los tiempos
    "one": ([], 1),
    "s16": ([], 16),
    "ub1024": (["-ub", "1024"], 8),
    "ub2048": (["-ub", "2048"], 8),
    "swa": (["--swa-full"], 8),
    "ng3": (SIMPLE + ["--spec-ngram-simple-size-n", "3", "--spec-ngram-simple-size-m", "8"], 8),
    "ng2": (SIMPLE + ["--spec-ngram-simple-size-n", "2", "--spec-ngram-simple-size-m", "12"], 8),
    "ng3x16": (SIMPLE + ["--spec-ngram-simple-size-n", "3", "--spec-ngram-simple-size-m", "8"], 16),
}


def prompts_of(data: Path, vid: str) -> list[list[dict]]:
    """Los pedidos de Fitter._revise para el video, con los borradores del traductor (sin tocar la carpeta)."""
    from vt import fit

    tr = json.loads((data / "transcripts" / f"{vid}.json").read_text(encoding="utf-8"))
    segs = tr["segments"]
    for s in segs:
        rev = s.pop("rev", None) or {}
        s["translation"] = rev.get("draft") or (s.pop("fit", None) or {}).get("draft") or s.get("translation")
        s.pop("fit", None)
    f = fit.Fitter.__new__(fit.Fitter)
    vault = SimpleNamespace(root=data)
    # lo que hace falta para la lista de nombres (vt/names.py), leído aquí: abrir la carpeta con Vaults vacía su papelera
    # vieja, crea carpetas y aparta archivos dañados, y esto solo mira
    try:
        vault.glossary = SimpleNamespace(entries=json.loads((data / "glossary.json").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        vault.glossary = SimpleNamespace(entries=[])
    f.vaults = SimpleNamespace(of=lambda v: vault)
    entry = (json.loads((data / "library.json").read_text(encoding="utf-8")).get("videos") or {}).get(vid) or {}
    f._title, f._channel, f.describe = tr.get("name") or entry.get("title") or "", entry.get("channel") or "", None
    got: list = []
    f._ask = lambda v, p, plan, cancelled, **kw: (got.extend(p), [""] * len(p))[1]
    fake = SimpleNamespace(segments=segs, data=tr, lang=tr.get("lang") or "en", target=tr.get("target") or "es", save=lambda: None)
    f._revise(vid, fake, {}, lambda: False)
    return got


def vram() -> int:
    o = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"], capture_output=True, text=True)
    return int(o.stdout.split()[0])


def run(name: str, prompts, exe: Path, ctx: int) -> dict:  # con --clock, el reloj sostenido (vt/gpuclock.py)
    from vt import agent, llm
    from vt.agentsvc import wave_size

    extra, slots = VARIANTS[name]
    v0 = vram()
    dev = next(d["id"] for d in llm.devices(exe) if not d["integrated"])
    srv = llm.Server(exe, llm.model_file("gemma4-e4b"), ctx=ctx, threads=6, gpu_layers=99, device=dev, slots=slots, extra=extra)
    srv.start()
    try:
        out, waves = [], []
        chat = lambda p: srv.chat(p, max_tokens=320, temperature=0.0, chat_template_kwargs={"enable_thinking": False})  # noqa: E731
        with ThreadPoolExecutor(slots) as pool:
            t0 = time.perf_counter()
            while len(out) < len(prompts):
                k = wave_size(prompts[len(out):len(out) + slots], 320, ctx)
                t = time.perf_counter()
                got = list(pool.map(chat, prompts[len(out):len(out) + k]))
                waves.append({"k": k, "s": time.perf_counter() - t, "read": max(g["ttft_s"] for g in got),
                              "in": sum(g["prompt_n"] or 0 for g in got), "cached": sum(g["cached_n"] or 0 for g in got),
                              "gen": sum(g["gen_n"] or 0 for g in got), "gen_max": max(g["gen_n"] or 0 for g in got)})
                out += got
            work = time.perf_counter() - t0
        return {"variant": name, "n": len(prompts), "load_s": round(srv.load_s, 1), "work_s": round(work, 1),
                "s_per": round(work / len(prompts), 3), "read_s": round(sum(w["read"] for w in waves), 1),
                "wave_k": [w["k"] for w in waves], "wave_max_s": round(max(w["s"] for w in waves), 1),
                "tok_in": sum(w["in"] for w in waves), "cached": sum(w["cached"] for w in waves),
                "tok_out": sum(w["gen"] for w in waves), "vram_mb": vram() - v0,
                "answers": [agent.clean(g["text"]) for g in out]}
    finally:
        srv.stop()
        time.sleep(3)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data", required=True)
    ap.add_argument("--video", required=True)
    ap.add_argument("--variants", nargs="+", default=["base"], choices=list(VARIANTS))
    ap.add_argument("--n", type=int, default=56)
    ap.add_argument("--skip", type=int, default=0)
    ap.add_argument("--ctx", type=int, default=8192)
    ap.add_argument("--out", default=str(ROOT / "data" / "labs" / "revise_speed" / "out.json"))
    ap.add_argument("--clock", action="store_true", help="con el reloj de la tarjeta sostenido (vt/gpuclock.py)")
    a = ap.parse_args()
    from vt import gpuclock
    prompts = prompts_of(Path(a.data), a.video)[a.skip:a.skip + a.n]
    print(f"{len(prompts)} pedidos, {sum(len(p[0]['content']) for p in prompts) // max(1, len(prompts))} letras cada uno", flush=True)
    exe = Path(os.environ["TRANSLAY_LLAMA_SERVER"])
    res, base = [], None
    for v in a.variants:
        with gpuclock.hold() if a.clock else nullcontext():
            r = run(v, prompts, exe, a.ctx)
        base = base or r
        r["same"] = sum(x == y for x, y in zip(r["answers"], base["answers"]))
        res.append(r)
        print({k: x for k, x in r.items() if k != "answers"}, flush=True)
        out = Path(a.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"prompts": prompts, "runs": res}, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
