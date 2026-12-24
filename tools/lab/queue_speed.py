"""Lab: ¿la cola termina antes un video si la tarjeta no baja su reloj (vt/gpuclock.py)?

Procesa el comienzo de un video con el Processor de la app (reconocer, traducir, personas y voz, con sus turnos en la
GPU), en una carpeta de datos nueva cada vez, y alterna:
  sin    el driver decide el reloj
  voz    sostenido solo mientras se genera la voz de cada frase (con su espera de 2 s al soltarlo)
  turnos sostenido en cada turno de la GPU, sea de reconocer, traducir o dar voz (lo que hace la app: Resources.clock)
  todo   sostenido durante el trabajo entero
Las rondas van y vuelven (sin voz turnos · turnos voz sin …) para que el calor o la carga del equipo no favorezcan a ninguna.
Por corrida anota los segundos, los de voz por frase, el reloj con la tarjeta ocupada (nvidia-smi) y sus motivos. El video
original solo se lee.

    python tools/lab/queue_speed.py charla.m4a --seconds 120 --rounds 4 --out data/labs/queue_speed

Necesita la GPU (pasarlo por el candado de GPU si hay otros trabajos) y TRANSLAY_VENVS con los motores de voz.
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


class Smi:
    """El reloj de la tarjeta cada 0,2 s, en un archivo; siempre termina con el bloque."""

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
                "reasons": Counter(r[2] for r in busy).most_common(2), "vram_mb": max((int(r[3]) for r in rows), default=0), "temp_max": max((float(r[4]) for r in rows), default=0)}


def close_browser(profile: str):
    """Cierra solo el navegador del laboratorio, por el nombre de su perfil."""
    subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | ? { $_.Name -in 'brave.exe','chrome.exe' "
                    f"-and $_.CommandLine -match '{profile}' }} | % {{ Stop-Process -Id $_.ProcessId -Force -EA 0 }}"], check=False)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("media", nargs="+")
    ap.add_argument("--seconds", type=int, default=120)
    ap.add_argument("--start", type=int, default=60)
    ap.add_argument("--rounds", type=int, default=4)
    ap.add_argument("--arms", default="sin,voz,turnos")
    ap.add_argument("--frames", action="store_true", help="con una animación en pantalla: cuántos cuadros se traban")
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
    arm = "sin"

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
            with gpuclock.hold() if arm == "voz" else nullcontext():
                r = real(*x, **k)
            voice_s.append(time.perf_counter() - t)
            return r
        dubber.synthesize = synth
        gpu, tts_exec = ThreadPoolExecutor(1), ThreadPoolExecutor(1)
        p = Processor(data, vaults.store, vaults.library, asr, mt, dubber, res, gpu, tts_exec, lambda m: None, vaults=vaults)
        p.data["jobs"].append({"id": vid, "state": "procesando"})  # sin su trabajo en la cola se detendría enseguida
        voice_s.clear()
        res.clock = gpuclock.hold if arm == "turnos" else nullcontext
        with gpuclock.hold() if arm == "todo" else nullcontext():
            t0 = time.perf_counter()
            ok = p._process(vid, 0.0)
            wall = time.perf_counter() - t0
        segs = vaults.main.store.open(vid).segments
        if not ok or not voice_s:
            raise RuntimeError(f"la cola no terminó el video: {len(segs)} frases, {len(voice_s)} voces")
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
        """Cuadros que tardan más del doble de lo normal (la mediana de la propia corrida)."""
        if not frames:
            return {}
        at = frames.between(t0 * 1000, t1 * 1000)
        gaps = [y - x for x, y in zip(at, at[1:])]
        if len(gaps) < 100:
            raise RuntimeError("la animación no se está dibujando")
        return {"fps": round(len(at) / (t1 - t0)), "janky_pct": round(100 * sum(g > 2 * st.median(gaps) for g in gaps) / len(gaps), 1),
                "worst_ms": round(max(gaps)), "touched": fp.idle_ms() < (t1 - t0) * 1000}
    try:
        one(Path(a.media[0]), 0)  # calentar: carga los modelos
        n = 0
        for r in range(a.rounds):
            order = a.arms.split(",")
            for media in a.media:
                for arm in order if r % 2 == 0 else order[::-1]:
                    n += 1
                    time.sleep(4)  # el reloj anterior ya se soltó (LINGER_S)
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
        base = st.mean(x["wall_s"] for x in mine if x["arm"] == "sin")
        for name in a.arms.split(","):
            w = [x["wall_s"] for x in mine if x["arm"] == name]
            print(f"{Path(media).name} {name:5} {st.mean(w):6.1f} s ({min(w):.1f}–{max(w):.1f}) {100 * (st.mean(w) / base - 1):+.1f} %  "
                  f"voz por frase {st.mean(x['voice_each'] for x in mine if x['arm'] == name):.2f} s")


if __name__ == "__main__":
    main()
