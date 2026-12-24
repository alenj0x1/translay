"""Lab: where does the translation revision's time go (vt/fit.py › Fitter._revise) and what speeds it up without
changing what it answers?

Builds the real requests of an already processed video (the same ones the app would make: title, names, context,
draft) and runs them with llama-server in batches, like AgentService.complete but WITHOUT the «Computer usage» rest:
that rest is computed separately (at 50 % it lasts the same as the work) to separate what it costs from what is waited.
Each variant changes only the server options or the batch size. It records seconds per sentence, how much goes into
reading (up to the first word) and into writing, the VRAM and how many answers come out identical to the base
variant's.

    python tools/lab/revise_speed.py --data <data folder> --video yt_XXXX --variants base ngram swa --n 56

Watch the card's clock (nvidia-smi --query-gpu=clocks.gr) on each run: without --clock it depends on what the driver
chooses, and another program holding it makes the same variant look fast.

Needs the GPU (with the lock, if there are other jobs) and TRANSLAY_LLAMA_SERVER.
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
# name → (llama-server options, requests at a time)
VARIANTS = {
    "base": ([], 8),
    "base2": ([], 8),  # the same one, at the end: how much the answers and times change on their own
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
    """The Fitter._revise requests for the video, with the translator's drafts (without touching the folder)."""
    from vt import fit

    tr = json.loads((data / "transcripts" / f"{vid}.json").read_text(encoding="utf-8"))
    segs = tr["segments"]
    for s in segs:
        rev = s.pop("rev", None) or {}
        s["translation"] = rev.get("draft") or (s.pop("fit", None) or {}).get("draft") or s.get("translation")
        s.pop("fit", None)
    f = fit.Fitter.__new__(fit.Fitter)
    vault = SimpleNamespace(root=data)
    # what the list of names needs (vt/names.py), read here: opening the folder with Vaults empties its old trash,
    # creates folders and sets damaged files aside, and this only looks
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


def run(name: str, prompts, exe: Path, ctx: int) -> dict:  # with --clock, the clock held (vt/gpuclock.py)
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
    ap.add_argument("--clock", action="store_true", help="with the card's clock held (vt/gpuclock.py)")
    a = ap.parse_args()
    from vt import gpuclock
    prompts = prompts_of(Path(a.data), a.video)[a.skip:a.skip + a.n]
    print(f"{len(prompts)} requests, {sum(len(p[0]['content']) for p in prompts) // max(1, len(prompts))} characters each", flush=True)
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
