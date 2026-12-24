"""Lab: does the queue finish a video sooner if the graphics card does not lower its clock (vt/gpuclock.py)?

Processes the beginning of a video with the app's Processor (recognize, translate, people and voice, with their turns
on the GPU), in a new data folder each time, and alternates:
  none   the driver decides the clock
  voice  held only while each sentence's voice is generated (with its 2 s wait before releasing it)
  turns  held on every GPU turn, whether recognizing, translating or voicing (what the app does: Resources.clock)
  whole  held during the whole job
  1 to 5 the level of Settings › Performance › Graphics card use, just as the app applies it
The rounds go back and forth (none voice turns · turns voice none …) so that the computer's heat or load does not favor
any of them. For each run it records the seconds, those of voice per sentence, the clock with the card busy
(nvidia-smi) and its reasons. The original video is only read.

    python tools/lab/queue_speed.py charla.m4a --seconds 120 --rounds 4 --out data/labs/queue_speed

Needs the GPU (run it through the GPU lock if there are other jobs) and TRANSLAY_VENVS with the voice engines.
"""

import argparse
import json
import statistics as st
import subprocess
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
QUERY = "clocks.gr,utilization.gpu,clocks_event_reasons.active,memory.used,temperature.gpu"


TOP_MHZ = 2730


def cool(top: int, limit_s: float = 150):
    """Waits for the card to drop below `top` °C, so that each variant starts the same."""
    end = time.monotonic() + limit_s
    while time.monotonic() < end:
        got = subprocess.run(["nvidia-smi", "--query-gpu=temperature.gpu", "--format=csv,noheader"], capture_output=True, text=True).stdout
        if float(got) < top:
            return
        time.sleep(2)


class Smi:
    """The card's clock every 0.2 s, into a file; it always ends with the block."""

    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        self.f = open(self.path, "w")
        self.p = subprocess.Popen(["nvidia-smi", f"--query-gpu={QUERY}", "--format=csv,noheader,nounits", "-lms", "200"],
                                  stdout=self.f, stderr=subprocess.DEVNULL)
        return self

    def __exit__(self, *a):
        self.p.kill()
        self.p.wait()
        self.f.close()

    def read(self) -> dict:
        rows = [[x.strip() for x in ln.split(",")] for ln in self.path.read_text().splitlines() if ln.count(",") == 4]
        busy = [r for r in rows if int(r[1]) > 50]
        return {"samples": len(rows), "busy_pct": round(100 * len(busy) / max(1, len(rows))),
                "clock_busy": st.median(int(r[0]) for r in busy) if busy else None,
                "clock_all": st.median(int(r[0]) for r in rows) if rows else None,
                "reasons": Counter(r[2] for r in busy).most_common(2), "vram_mb": max((int(r[3]) for r in rows), default=0), "temp_max": max((float(r[4]) for r in rows), default=0),
                # what share of the card was used: busy × clock, relative to its highest clock while working
                "load_pct": round(st.mean(int(r[1]) * min(1, int(r[0]) / TOP_MHZ) for r in rows)) if rows else 0,
                "temp_end": st.median([float(r[4]) for r in rows[-100:]] or [0]), "temps": [round(float(r[4])) for r in rows[::50]]}


def close_browser(profile: str):
    """Closes only the lab's browser, by the name of its profile."""
    subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | ? { $_.Name -in 'brave.exe','chrome.exe' "
                    f"-and $_.CommandLine -match '{profile}' }} | % {{ Stop-Process -Id $_.ProcessId -Force -EA 0 }}"], check=False)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("media", nargs="+")
    ap.add_argument("--seconds", type=int, default=120)
    ap.add_argument("--start", type=int, default=60)
    ap.add_argument("--rounds", type=int, default=4)
    ap.add_argument("--arms", default="none,voice,turns")
    ap.add_argument("--cool", type=int, default=0, help="before each variant, wait for the card to drop below these °C")
    ap.add_argument("--frames", action="store_true", help="with an animation on screen: how many frames stutter")
    ap.add_argument("--out", default="data/labs/queue_speed")
    a = ap.parse_args()
    from vt import gpuclock, hardware, profiles
    from vt.asr import WhisperASR
    from vt.dub import Dubber
    from vt.processor import Processor
    from vt.resources import Resources
    from vt.translate import Translators
    from vt.tts import TTSClient
    from vt.vaults import Vaults

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    prof = profiles.PROFILES[profiles.recommend(hardware.detect(), {})]
    asr = WhisperASR(prof["asr"], "cuda", prof["asr_ct"], prof["beam"])
    asr.warmup()
    mt = Translators(prof["mt"], "cuda", prof["mt_ct"])
    tts = TTSClient("omnivoice", "cuda", lazy=True)
    res = Resources(asr, mt, tts, idle_s=600)
    voice_s: list[float] = []
    arm = "none"

    def one(media: Path, n: int) -> dict:
        data = Path(tempfile.mkdtemp(prefix="translay-queue-"))
        vaults = Vaults(data)
        vid = f"lab{n:08d}"
        lib = vaults.main.root / "library"
        lib.mkdir(exist_ok=True)
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", str(a.start), "-t", str(a.seconds), "-i", str(media),
                        "-vn", "-c:a", "aac", str(lib / f"{vid}.m4a")], check=True)
        vaults.main.library.register(vid, title="lab", source="file", duration=a.seconds, media=f"/media/lib/{vid}.m4a",
                                     audio=f"/media/lib/{vid}.m4a")
        vaults.main.store.open(vid, "lab").set_lang("en")
        dubber = Dubber(tts, data)
        dubber.tts_params = {"num_step": prof["steps"] or 16}
        real = dubber.synthesize

        def synth(*x, **k):
            t = time.perf_counter()
            with gpuclock.hold() if arm == "voice" else nullcontext():
                r = real(*x, **k)
            voice_s.append(time.perf_counter() - t)
            return r
        dubber.synthesize = synth
        gpu, tts_exec = ThreadPoolExecutor(1), ThreadPoolExecutor(1)
        p = Processor(data, vaults.store, vaults.library, asr, mt, dubber, res, gpu, tts_exec, lambda m: None, vaults=vaults)
        p.data["jobs"].append({"id": vid, "state": "processing"})  # without its job in the queue it would stop right away
        voice_s.clear()
        gpuclock.set_level(int(arm) if arm.isdigit() else 5)
        res.clock = gpuclock.hold if arm == "turns" or arm.isdigit() else nullcontext
        res.rest = gpuclock.rest
        with gpuclock.hold() if arm == "whole" else nullcontext():
            t0 = time.perf_counter()
            ok = p._process(vid, 0.0)
            wall = time.perf_counter() - t0
        segs = vaults.main.store.open(vid).segments
        if not ok or not voice_s:
            raise RuntimeError(f"the queue did not finish the video: {len(segs)} sentences, {len(voice_s)} voices")
        gpu.shutdown()
        tts_exec.shutdown()
        return {"ok": ok, "wall_s": round(wall, 2), "segments": len(segs), "dubbed": sum(bool(s.get("dub")) for s in segs),
                "voice_s": round(sum(voice_s), 2), "voice_each": round(st.median(voice_s), 3) if voice_s else None,
                "text": [s.get("translation") for s in segs]}

    rows, frames, profile = [], None, None
    if a.frames:
        sys.path.insert(0, str(ROOT / "tools" / "lab"))
        import footprint as fp

        frames = fp.Frames()
        _, profile = fp.open_browser(frames.port)

    def janky(t0: float, t1: float) -> dict:
        """Frames that take more than double the normal time (the median of the run itself)."""
        if not frames:
            return {}
        at = frames.between(t0 * 1000, t1 * 1000)
        gaps = [y - x for x, y in zip(at, at[1:])]
        if len(gaps) < 100:
            raise RuntimeError("the animation is not being drawn")
        return {"fps": round(len(at) / (t1 - t0)), "janky_pct": round(100 * sum(g > 2 * st.median(gaps) for g in gaps) / len(gaps), 1),
                "worst_ms": round(max(gaps)), "touched": fp.idle_ms() < (t1 - t0) * 1000}
    try:
        one(Path(a.media[0]), 0)  # warm up: loads the models
        n = 0
        for r in range(a.rounds):
            order = a.arms.split(",")
            for media in a.media:
                for arm in order if r % 2 == 0 else order[::-1]:
                    n += 1
                    time.sleep(4)  # the previous clock has already been released (LINGER_S)
                    if a.cool:
                        cool(a.cool)
                    with Smi(out / f"{n}-{arm}.smi") as smi:
                        time.sleep(0.5)
                        began = time.time()
                        got = one(Path(media), n)
                        ended = time.time()
                    rows.append({"round": r, "arm": arm, "media": Path(media).name, **got, **smi.read(), **janky(began, ended)})
                    print({k: v for k, v in rows[-1].items() if k != "text"}, flush=True)
    finally:
        tts.close()
        if frames:
            frames.srv.shutdown()
            close_browser(Path(profile).name)
        (out / "result.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    for media in a.media:
        mine = [x for x in rows if x["media"] == Path(media).name]
        base = st.mean(x["wall_s"] for x in mine if x["arm"] == mine[0]["arm"])  # relative to the first variant
        for name in a.arms.split(","):
            w = [x["wall_s"] for x in mine if x["arm"] == name]
            print(f"{Path(media).name} {name:5} {st.mean(w):6.1f} s ({min(w):.1f}–{max(w):.1f}) {100 * (st.mean(w) / base - 1):+.1f} %  "
                  f"voice per sentence {st.mean(x['voice_each'] for x in mine if x['arm'] == name):.2f} s")


if __name__ == "__main__":
    main()
