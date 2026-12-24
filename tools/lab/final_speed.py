"""Lab: where does the final pass's time go (vt/fit.py › Fitter.run) and how much can be saved?

Runs the real final pass (the agent model, the translator and the voice on the GPU, as in the app) on a copy of an
already processed video, in a separate data folder: the transcript goes back to how the queue left it (without
revision, shortened sentences, form of address or final pass) and each draft's duration at a natural pace is estimated
once before measuring, as the dubbing would have left it. The original folder is only read.

For each stage (people, revision, address, natural pace, fitting, voice) it records
  s            seconds of the stage
  prompts      requests to the model, tokens read / written / taken from the cache and tokens per second (written / s)
  loads        times the agent model was loaded and how long it took; unloads, likewise
  exclusive    turns with the GPU to itself and how long was waited in them before using the model (putting the
               others to sleep)
  wake         loads of the translator and the voice (they come back after each turn of the model) and their seconds
  voice        calls to the voice engine: estimates (and how many texts) and syntheses, with their seconds
  mt           translator scores (calls and pairs)
And writes answers.json (each sentence's final translation, the revision, the address and the fitting) to compare two
runs: --compare A B says how many revisions and address answers (temperature 0) came out the same.

    python tools/lab/final_speed.py --video yt_Yp_u1NpbkJg --out data/labs/final_speed/base-Yp
    python tools/lab/final_speed.py --video yt_Yp_u1NpbkJg --limit 80 --out data/labs/final_speed/try
    python tools/lab/final_speed.py --compare data/labs/final_speed/base-Yp data/labs/final_speed/new-Yp

Needs the GPU (run it through the GPU lock if there are other jobs), TRANSLAY_VENVS with the voice engines and
Vulkan's llama-server (TRANSLAY_LLAMA_SERVER, or the one in data/labs/agent).
"""

import argparse
import json
import os
import shutil
import sys
import threading
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

SRC = Path(os.environ.get("TRANSLAY_LAB_SRC") or Path.home() / "Videos" / "Translay")  # only read
EXE = ROOT.parent.parent.parent / "data" / "labs" / "agent" / "runtime" / "llama" / "b12383" / "vulkan" / "llama-server.exe"
if not EXE.exists():
    EXE = ROOT / "data" / "labs" / "agent" / "runtime" / "llama" / "b12383" / "vulkan" / "llama-server.exe"


# ------------------------------------------------------------------ prepare
def fresh(tr: dict, limit: int | None) -> tuple[dict, list[int]]:
    """The transcript as the queue left it: without revision or fitting (the draft comes back), without form of address
    or final pass. Also returns the sentences whose dubbing has to go back to the draft (their natural duration is
    estimated separately)."""
    tr = json.loads(json.dumps(tr))
    for k in ("final_pass", "final_pending", "people_pass"):
        tr.pop(k, None)
    segs = sorted(tr["segments"], key=lambda s: s["start"])
    if limit:
        segs = segs[:limit]
    restored = []
    for s in segs:
        if s.get("manual"):
            continue
        draft = None
        if s.get("fit"):
            draft = s["fit"].get("draft")
            s.pop("fit")
        if s.get("rev"):
            draft = s["rev"].get("draft") or draft
            s.pop("rev")
        if draft and draft != s.get("translation"):
            s["translation"] = draft
        d = s.get("dub")
        if d and s.get("translation") and d.get("text") != s["translation"]:
            d["text"] = s["translation"]
            restored.append(s["id"])
    tr["segments"] = segs
    return tr, restored


def prepare(vid: str, data: Path, limit: int | None, cache: Path) -> tuple[dict, list[int]]:
    if data.exists():
        shutil.rmtree(data)
    (data / "transcripts").mkdir(parents=True)
    (data / "youtube").mkdir()
    yid = vid[3:]
    src_tr = json.loads((SRC / "transcripts" / f"{vid}.json").read_text(encoding="utf-8"))
    tr, restored = fresh(src_tr, limit)
    (data / "transcripts" / f"{vid}.json").write_text(json.dumps(tr, ensure_ascii=False), encoding="utf-8")
    shutil.copytree(SRC / "voices" / vid, data / "voices" / vid)
    media = cache / f"{yid}.m4a"
    if not media.exists():
        cache.mkdir(parents=True, exist_ok=True)
        shutil.copy2(SRC / "youtube" / f"{yid}.m4a", media)
    shutil.copy2(media, data / "youtube" / media.name)
    meta = cache / f"{yid}.json"  # with the description, which is requested only once (the names come from it)
    if not meta.exists() and (SRC / "youtube" / meta.name).exists():
        shutil.copy2(SRC / "youtube" / meta.name, meta)
    if meta.exists():
        shutil.copy2(meta, data / "youtube" / meta.name)
    info = {}
    if (SRC / "youtube" / f"{yid}.json").exists():
        info = json.loads((SRC / "youtube" / f"{yid}.json").read_text(encoding="utf-8"))
    entry = {"title": info.get("title") or tr.get("name") or vid, "channel": info.get("channel") or "",
             "source": "youtube", "audio": f"/media/yt/{media.name}"}
    (data / "library.json").write_text(json.dumps({"videos": {vid: entry}}, ensure_ascii=False), encoding="utf-8")
    (data / "prefs.json").write_text(json.dumps({"dub_fit": True}), encoding="utf-8")
    return tr, restored


# ------------------------------------------------------------------ measure
class Meter:
    def __init__(self):
        self.stage = "-"
        self.m = defaultdict(lambda: defaultdict(float))
        self.lock = threading.Lock()

    def add(self, key, val=1.0, stage=None):
        with self.lock:
            self.m[stage or self.stage][key] += val

    def wrap(self, obj, name, key, count=None):
        """Counts the calls to obj.name and adds up their seconds (and whatever count(args, result) says)."""
        orig = getattr(obj, name)
        meter = self

        def w(*a, **kw):
            t = time.perf_counter()
            try:
                r = orig(*a, **kw)
                return r
            finally:
                meter.add(key + "_n")
                meter.add(key + "_s", time.perf_counter() - t)
                if count:
                    try:
                        for k, v in count(a, kw, locals().get("r")).items():
                            meter.add(k, v)
                    except Exception:
                        pass
        setattr(obj, name, w)


def instrument(meter: Meter, fitter, agent, res, translator, tts):
    from vt import fit as fitmod, llm

    for st in ("_people", "_revise", "_address", "_natural", "_fit", "_redub"):
        orig = getattr(fitter, st)

        def w(*a, _o=orig, _st=st, **kw):
            meter.stage = _st.strip("_")
            t = time.perf_counter()
            try:
                return _o(*a, **kw)
            finally:
                meter.add("s", time.perf_counter() - t)
        setattr(fitter, st, w)

    def chat_count(a, kw, r):
        r = r or {}
        return {"tok_in": r.get("prompt_n") or 0, "tok_out": r.get("gen_n") or 0, "tok_cached": r.get("cached_n") or 0}
    meter.wrap(llm.Server, "chat", "chat", chat_count)
    o_start, o_stop = llm.Server.start, llm.Server.stop

    def start(self, *a, **kw):
        t = time.perf_counter()
        try:
            return o_start(self, *a, **kw)
        finally:
            meter.add("load_n")
            meter.add("load_s", time.perf_counter() - t)

    def stop(self, *a, **kw):
        alive = self.proc is not None and self.proc.poll() is None
        t = time.perf_counter()
        try:
            return o_stop(self, *a, **kw)
        finally:
            if alive:
                meter.add("unload_n")
                meter.add("unload_s", time.perf_counter() - t)
    llm.Server.start, llm.Server.stop = start, stop
    meter.wrap(agent, "complete", "llm", lambda a, kw, r: {"prompts": len(a[1]) if len(a) > 1 else len(kw.get("prompts", []))})
    if hasattr(agent, "complete_many"):
        meter.wrap(agent, "complete_many", "llm", lambda a, kw, r: {"prompts": sum(len(p) for _, p, _ in a[1])})
    o_ex = res.exclusive

    def exclusive(need, free, fn, *a, **kw):
        t0 = time.perf_counter()

        def inner():
            meter.add("exclusive_wait_s", time.perf_counter() - t0)
            return fn()
        t = time.perf_counter()
        try:
            return o_ex(need, free, inner, *a, **kw)
        finally:
            meter.add("exclusive_n")
            meter.add("exclusive_s", time.perf_counter() - t)
    res.exclusive = exclusive
    meter.wrap(translator, "load", "wake_mt")
    meter.wrap(translator, "unload", "sleep_mt")
    meter.wrap(tts, "onload", "wake_tts")
    meter.wrap(tts, "offload", "sleep_tts")
    meter.wrap(tts, "estimate", "voice_est", lambda a, kw, r: {"voice_est_texts": len(a[0]) if a else 0})
    meter.wrap(tts, "synth", "voice_synth")
    meter.wrap(translator, "score", "mt_score", lambda a, kw, r: {"mt_pairs": len(a[0]) if a else 0})
    meter.wrap(fitter, "_wait", "wait")
    _ = fitmod


def snapshot(tr) -> dict:
    out = {}
    for s in tr.segments:
        out[str(s["id"])] = {"translation": s.get("translation"), "rev": (s.get("rev") or {}).get("draft"),
                             "addr": (s.get("rev") or {}).get("addr"), "fit": bool(s.get("fit")),
                             "dub_text": (s.get("dub") or {}).get("text")}
    return out


def table(stages: dict) -> str:
    cols = ["s", "llm_prompts", "tok_in", "tok_out", "tok_cached", "tps", "load_n", "load_s", "unload_n", "unload_s",
            "exclusive_n", "exclusive_wait_s", "wake_mt_n", "wake_tts_n", "wake_s", "voice_est_n", "voice_est_texts",
            "voice_est_s", "voice_synth_n", "voice_synth_s", "mt_score_n", "mt_score_s"]
    lines = ["| stage | " + " | ".join(cols) + " |", "|" + "---|" * (len(cols) + 1)]
    for st, m in stages.items():
        lines.append(f"| {st} | " + " | ".join(str(m.get(c, "")) for c in cols) + " |")
    return "\n".join(lines)


def run(a):
    os.environ.setdefault("TRANSLAY_LLAMA_SERVER", str(EXE))
    os.environ.setdefault("TRANSLAY_VENVS", str(ROOT.parent.parent.parent / ".venvs")
                          if (ROOT.parent.parent.parent / ".venvs").exists() else str(ROOT / ".venvs"))
    from vt import diag, fit, hardware, profiles
    from vt.agentsvc import AgentService
    from vt.dub import Dubber
    from vt.prefs import Prefs
    from vt.resources import Resources
    from vt.translate import Translators
    from vt.tts import TTSClient
    from vt.vaults import Vaults

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    scratch = Path(a.scratch)
    data = scratch / "runs" / out.name
    _, restored = prepare(a.video, data, a.limit, scratch / "media")
    diag.setup(data)
    hw = hardware.detect()
    prof = profiles.PROFILES[profiles.recommend(hw, {})]
    prefs = Prefs(data / "prefs.json")
    prefs.values["agent_usage"] = a.usage
    translator = Translators(prof["mt"], "cuda", prof["mt_ct"])
    tts = TTSClient("omnivoice", "cuda", lazy=True)
    dubber = Dubber(tts, data)
    dubber.tts_params = {"num_step": prof["steps"] or 16}

    class NoASR:  # the final pass does not use Whisper
        def load(self):
            pass

        def unload(self):
            pass
    res = Resources(NoASR(), translator, tts)
    vaults = Vaults(data)
    agent = AgentService(data, vaults, prefs, lambda m: None, hw=lambda: hardware.detect())
    res.gpu_free, res.make_room = fit._vram_free, agent.yield_gpu
    from concurrent.futures import ThreadPoolExecutor

    gpu, tts_exec = ThreadPoolExecutor(1), ThreadPoolExecutor(1)
    fitter = fit.Fitter(vaults, prefs, lambda m: None, agent, translator, dubber, res, gpu, tts_exec,
                        media=lambda vid: data / "youtube" / f"{vid[3:]}.m4a")
    fitter.describe = lambda yid: vaults.of(a.video).youtube.describe(yid)  # as in the app (vt/app.py)
    tr = vaults.of(a.video).store.open(a.video)
    # the natural duration of each restored draft (what the dubbing would have left), before measuring
    cache = scratch / "cache" / f"{a.video}.nat.json"
    nat = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
    need = [s for s in tr.segments if str(s["id"]) in {str(i) for i in restored} and str(s["id"]) not in nat]
    if need:
        vv = dubber.voices(tr)
        by = defaultdict(list)
        for s in need:
            by[s.get("speaker")].append(s)
        for spk, segs in by.items():
            ref, rt = vv.ref_for(spk)
            for k in range(0, len(segs), 40):
                part = segs[k:k + 40]
                secs = res.run(("tts",), lambda: tts.estimate([s["translation"] for s in part], ref, rt, clean_ref="auto"))
                for s, x in zip(part, secs or []):
                    nat[str(s["id"])] = x
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(nat), encoding="utf-8")
    for s in tr.segments:
        if str(s["id"]) in nat and s.get("dub"):
            s["dub"]["natural"] = nat[str(s["id"])]
            s["dub"].pop("speed", None)
    tr.save()
    res.sleep(deep=True)  # starts as in the app when a video finishes: the models idle
    agent.unload()
    meter = Meter()
    instrument(meter, fitter, agent, res, translator, tts)
    print(f"[lab] {a.video}: {len(tr.segments)} sentences, {len(restored)} go back to the draft; the pass starts", flush=True)
    t0 = time.perf_counter()
    result = fitter.run(a.video)
    total = time.perf_counter() - t0
    stages = {}
    for st, m in meter.m.items():
        if st == "-":
            continue
        d = {k: round(v, 1) for k, v in m.items()}
        d["llm_prompts"] = int(m.get("prompts", 0))
        d["tps"] = round(m["tok_out"] / m["llm_s"], 1) if m.get("llm_s") else ""
        d["wake_s"] = round(m.get("wake_mt_s", 0) + m.get("wake_tts_s", 0), 1)
        stages[st] = d
    report = {"video": a.video, "limit": a.limit, "segments": len(tr.segments), "total_s": round(total, 1),
              "usage": a.usage, "result": result, "stages": stages, "profile": prof["name"]}
    (out / "result.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "answers.json").write_text(json.dumps(snapshot(tr), ensure_ascii=False, indent=1), encoding="utf-8")
    md = f"# {a.video} ({len(tr.segments)} sentences) — {round(total, 1)} s\n\n{table(stages)}\n\nresult: {result}\n"
    (out / "report.md").write_text(md, encoding="utf-8")
    print(md, flush=True)
    agent.unload()
    tts.close()
    os._exit(0)  # background threads (idle, agent): do not wait for them


def compare(a_dir: Path, b_dir: Path):
    A = json.loads((a_dir / "answers.json").read_text(encoding="utf-8"))
    B = json.loads((b_dir / "answers.json").read_text(encoding="utf-8"))
    ids = [i for i in A if i in B]
    rev = [i for i in ids if A[i]["rev"] is not None or B[i]["rev"] is not None]
    same_rev = 0
    for i in rev:  # the revision (temperature 0): the translation before fitting (fit varies, it runs at temperature 0.7)
        ra = A[i]["translation"] if not A[i]["fit"] else None
        rb = B[i]["translation"] if not B[i]["fit"] else None
        same_rev += ra == rb if ra is not None and rb is not None else 0
    both = [i for i in rev if not A[i]["fit"] and not B[i]["fit"]]
    addr = [i for i in ids if A[i]["addr"] or B[i]["addr"]]
    same_addr = sum(A[i]["addr"] == B[i]["addr"] for i in addr)
    ra, rb = json.loads((a_dir / "result.json").read_text(encoding="utf-8")), json.loads((b_dir / "result.json").read_text(encoding="utf-8"))
    print(f"revised: {len(rev)}; unfitted in both: {len(both)}, identical: {same_rev} "
          f"({round(100 * same_rev / max(1, len(both)))} %)")
    print(f"address: {len(addr)} asked, identical {same_addr}")
    for k in ("revised", "plural", "tight", "fitted", "dubbed", "seconds"):
        print(f"{k}: {ra['result'].get(k)} → {rb['result'].get(k)}")
    diff = [i for i in both if A[i]["translation"] != B[i]["translation"]]
    for i in diff[:15]:
        print(f"- {i}: {A[i]['translation']!r}\n  {' ' * len(i)}  {B[i]['translation']!r}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--video")
    ap.add_argument("--limit", type=int, default=None, help="only the first N sentences (short runs)")
    ap.add_argument("--usage", type=int, default=50, help="Settings › Agent › Computer usage (the app uses 50)")
    ap.add_argument("--out", default=str(ROOT / "data" / "labs" / "final_speed" / "run"))
    ap.add_argument("--scratch", default=os.environ.get("TRANSLAY_LAB_SCRATCH", str(ROOT / "data" / "labs" / "final_speed" / "_work")))
    ap.add_argument("--compare", nargs=2, metavar=("A", "B"))
    a = ap.parse_args()
    if a.compare:
        compare(Path(a.compare[0]), Path(a.compare[1]))
    else:
        run(a)


if __name__ == "__main__":
    main()
