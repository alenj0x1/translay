"""Lab: ¿el doblaje cabe en su tiempo sin apurarse, sin estirarse y sin ruidos al final?

Material real: frases de videos de una biblioteca (transcripción con traducción, personas y sus referencias de voz),
dobladas de nuevo con el código del servidor (vt/dub.py › Dubber.synthesize) en cada variante. Se copian a
data/labs/timed_dub/<variante>/ (las referencias también), así la biblioteca no se toca.

Variantes
  fixed     la política anterior: se le pide al motor la duración de la frase original (+5 %), con un piso de
            ~20 caracteres/s, siempre dentro del espacio hasta la frase siguiente.
  natural   fase 1: el motor habla a su ritmo; si no cabe, hasta MAX_SPEEDUP más rápido y luego WSOLA.
  fit       fase 3: «natural» con las traducciones acortadas por vt/fit.py (las que no cabían).
  slow      «natural», y a la frase que le sobra tiempo se le pide al motor hasta SLOWDOWN más lenta (el doblaje
            calla menos mientras la persona sigue hablando; estirarla después con WSOLA bajaba la naturalidad,
            tools/lab/slow_dub.py).

Medidas (por frase; mediana o % por variante)
  ritmo       aceleración respecto del ritmo natural de esa voz: natural ÷ duración final (1,00 = a su ritmo;
              >1 apurada; <1 estirada). «natural» la estima el propio motor sin generar audio.
  apuradas    % de frases con ritmo > 1,15 (se nota rápido)       estiradas   % con ritmo < 0,85 (se nota lento)
  desborde    % de frases que siguen sonando más de 0,2 s después de que empieza la siguiente.
  hueco       % de frases que terminan más de 0,5 s antes que la persona (el doblaje calla mientras ella habla).
  cola        % de frases con ruido después de la última palabra: Whisper (con marcas de tiempo por palabra) sobre
              la voz doblada; si después del fin de la última palabra quedan más de 0,35 s de sonido, o se oyen
              palabras que el texto no tiene al final, hay cola (el suspiro o pedazo de palabra que se oía).
  cer         errores de la voz (Whisper vuelve a transcribir; letra por letra contra el texto pedido).
  mos         naturalidad UTMOS22 (1–5), si su modelo está (tools/lab/dub_quality.py --utmos).
  sil/s       sílabas por segundo de la voz doblada (vt/syllables.py), mediana y p90.

    python tools/lab/timed_dub.py --data C:/Users/Alejandro/Videos/Translay --videos yt_bmSAYlu0NcY --n 60
    python tools/lab/timed_dub.py --only-measure

Resultados: data/labs/timed_dub/resumen-<etiqueta>.json y cada frase en <variante>/<video>/ para escucharla.
"""

import argparse
import json
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from vt.audiofx import read_wav, resample  # noqa: E402
from vt.syllables import count as syllables  # noqa: E402

OUT = ROOT / "data" / "labs" / "timed_dub"
SR = 16000
TAIL_S = 0.35
VARIANTS = ("fixed", "natural", "fit", "slow")
SLOWDOWN = 1.09


class _Tr:
    """Lo que Dubber.synthesize necesita de una transcripción."""

    def __init__(self, root: Path, data: dict, segs: list[dict]):
        self.path = str(root / "transcripts" / f"{data['id']}.json")
        self.data = {"id": data["id"], "speakers": data.get("speakers"), "voice_map": data.get("voice_map") or {}}
        self.segments = segs
        self.target = "es"


def pick(data_dir: Path, vid: str, n: int, start: float = 0.0) -> tuple[dict, list[dict]]:
    """n frases seguidas con traducción y persona, desde `start` s (por defecto, desde el principio del habla)."""
    d = json.loads((data_dir / "transcripts" / f"{vid}.json").read_text(encoding="utf-8"))
    segs = sorted(d["segments"], key=lambda s: s["start"])
    ok = [s for s in segs if s.get("translation") and s.get("speaker") is not None and s["start"] >= start]
    first = ok[0]["start"] if ok else 0
    keep = [s for s in segs if s["start"] >= first][: n + 1]  # +1: la siguiente marca el espacio de la última
    return d, keep


def produce(variant: str, data_dir: Path, vid: str, n: int, start: float, models: dict, fits: dict | None) -> Path:
    from vt.dub import Dubber

    out = OUT / variant / vid
    done = out / "frases.json"
    if done.exists():
        return out
    shutil.rmtree(out, ignore_errors=True)
    (out / "transcripts").mkdir(parents=True)
    d, segs = pick(data_dir, vid, n, start)
    src = data_dir / "voices" / vid
    if not src.exists():
        raise SystemExit(f"{vid}: sin referencias de voz en {src}")
    shutil.copytree(src, out / "voices" / vid)
    segs = [dict(s) for s in segs]
    for s in segs:
        s.pop("dub", None)
        if fits and str(s["id"]) in fits:
            s["translation"] = fits[str(s["id"])]
    dub = models.get("dubber")
    if dub is None:
        dub = models["dubber"] = Dubber(models["tts"], out)
    dub.timing = "fixed" if variant == "fixed" else "natural"
    dub.max_slowdown = SLOWDOWN if variant == "slow" else 1.0
    dub._videos.clear()
    tr = _Tr(out, d, segs)
    rows = []
    t0 = time.perf_counter()
    for s in segs[:n]:
        if not s.get("translation") or s.get("speaker") is None:
            continue
        slot = dub.slot(tr, s)
        info = dub.synthesize(tr, s, s.get("orig_db"), slot=slot)
        if not info:
            continue
        ref, ref_text = dub.voices(tr).ref_for(s["speaker"])
        nat = info.get("natural")
        if nat is None:  # la variante fija no la pide: se le pregunta al motor aparte
            nat = models["tts"].estimate([s["translation"]], ref, ref_text, clean_ref="auto")[0]
        rows.append({"id": s["id"], "start": s["start"], "end": s["end"], "slot": round(slot, 3), "en": s["text"],
                     "es": s["translation"], "speaker": s["speaker"], "file": info["file"], "dur": info["dur"],
                     "rate": info["rate"], "natural": round(nat, 3), "gpu": info["gpu"]})
    done.write_text(json.dumps({"video": vid, "variant": variant, "seconds": round(time.perf_counter() - t0, 1),
                                "frases": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def words(s: str) -> list[str]:
    import re
    import unicodedata

    s = unicodedata.normalize("NFKD", (s or "").lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9 ]+", " ", s).split()


def edits(a, b) -> int:
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def tail(asr, y16: np.ndarray, want: str) -> tuple[float, bool, str]:
    """(segundos de sonido después de la última palabra, palabras de más al final, lo que oyó Whisper)."""
    segs, _ = asr.model.transcribe(y16, language="es", beam_size=5, vad_filter=False, word_timestamps=True,
                                   condition_on_previous_text=False)
    ws = [w for s in segs for w in (s.words or [])]
    heard = " ".join(w.word.strip() for w in ws)
    if not ws:
        return 0.0, False, heard
    end = ws[-1].end
    # sonido real después de la última palabra (no el silencio): tramas de 20 ms sobre -45 dBFS
    after = y16[int(end * SR):]
    fr = int(0.02 * SR)
    loud = 0
    for i in range(0, len(after) - fr + 1, fr):
        if 20 * np.log10(np.sqrt(np.mean(after[i:i + fr] ** 2)) + 1e-9) > -45:
            loud += 1
    extra = False
    w_want, w_heard = words(want), words(heard)
    if len(w_heard) > len(w_want) and w_want:
        # lo que se oyó de más está al final (no es solo una palabra mal dicha en el medio)
        extra = edits(w_want, w_heard[: len(w_want)]) < edits(w_want, w_heard[-len(w_want):]) or \
            w_heard[len(w_want) - 1] == w_want[-1]
    return loud * 0.02, extra, heard


def utmos(paths: list[Path]) -> dict:
    from dub_quality import utmos as _u

    return _u(paths)


def measure(out: Path, asr) -> dict:
    meta = json.loads((out / "frases.json").read_text(encoding="utf-8"))
    fr = meta["frases"]
    mos = utmos([out / "audio" / f["file"] for f in fr])
    for f in fr:
        y, ysr = read_wav(out / "audio" / f["file"])
        y16 = resample(y.astype(np.float32), ysr, SR)
        f["pace"] = round(f["natural"] / max(f["dur"], 0.05), 3)
        f["over"] = round(f["dur"] - f["slot"], 3)
        f["sps"] = round(syllables(f["es"]) / max(f["dur"], 0.05), 2)
        t, extra, heard = tail(asr, y16, f["es"])
        f["tail_s"], f["tail_words"], f["heard"] = round(t, 2), extra, heard
        want, got = "".join(words(f["es"])), "".join(words(heard))
        f["cer"] = round(edits(want, got) / max(1, len(want)), 3)
        f["mos"] = mos.get(str(out / "audio" / f["file"]))
    (out / "frases.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    pct = lambda c: round(100 * sum(1 for f in fr if c(f)) / max(1, len(fr)), 1)  # noqa: E731
    med = lambda k: round(statistics.median([f[k] for f in fr if f.get(k) is not None]), 3) if fr else None  # noqa: E731
    sps = sorted(f["sps"] for f in fr)
    return {"variante": meta["variant"], "video": meta["video"], "frases": len(fr),
            "apuradas": pct(lambda f: f["pace"] > 1.15), "estiradas": pct(lambda f: f["pace"] < 0.85),
            "ritmo": med("pace"), "desborde": pct(lambda f: f["over"] > 0.2),
            "hueco": pct(lambda f: f["dur"] < min(f["end"] - f["start"], f["slot"]) - 0.5),
            "cola": pct(lambda f: f["tail_s"] > TAIL_S or f["tail_words"]), "cer": med("cer"),
            "mos": med("mos") if any(f.get("mos") for f in fr) else None,
            "sil_s": med("sps"), "sil_s_p90": sps[int(0.9 * (len(sps) - 1))] if sps else None,
            "rtf_voz": round(meta["seconds"] / max(1e-6, sum(f["dur"] for f in fr)), 2)}


def gpu_busy() -> int | None:
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=10)
        return int(r.stdout.strip().splitlines()[0])
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(ROOT / "data"), help="carpeta de datos de Translay (la de la biblioteca)")
    ap.add_argument("--videos", nargs="+", required=False, default=[])
    ap.add_argument("--n", type=int, default=60, help="frases por video")
    ap.add_argument("--start", type=float, default=0.0, help="desde qué segundo de cada video")
    ap.add_argument("--variant", nargs="+", default=["fixed", "natural"], choices=VARIANTS)
    ap.add_argument("--only-measure", action="store_true")
    ap.add_argument("--label", default="")
    a = ap.parse_args()
    data = Path(a.data)
    vids = a.videos or sorted(p.name for v in a.variant for p in (OUT / v).glob("*") if p.is_dir())
    from vt.asr import WhisperASR

    if not a.only_measure:
        busy = gpu_busy()
        if busy is not None and busy > 20:
            sys.exit(f"la gráfica está ocupada ({busy} %): espera a que se libere para medir")
        from vt.tts import TTSClient

        models = {"tts": TTSClient("omnivoice")}
        try:
            for v in a.variant:
                for vid in vids:
                    fits = None
                    if v == "fit":
                        p = OUT / "fit" / f"{vid}.fits.json"
                        fits = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
                    print(f"producir {v}/{vid}", flush=True)
                    produce(v, data, vid, a.n, a.start, models, fits)
        finally:
            models["tts"].close()
    asr = WhisperASR()
    asr.warmup()
    rows = []
    for v in a.variant:
        for vid in sorted(set(vids)):
            out = OUT / v / vid
            if (out / "frases.json").exists():
                r = measure(out, asr)
                rows.append(r)
                print(json.dumps(r, ensure_ascii=False), flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    summary = OUT / f"resumen-{a.label or time.strftime('%Y%m%d-%H%M%S')}.json"
    summary.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    cols = ["frases", "apuradas", "estiradas", "ritmo", "desborde", "hueco", "cola", "cer", "mos", "sil_s", "sil_s_p90", "rtf_voz"]
    print("\n" + "variante/video".ljust(28) + "".join(c.rjust(10) for c in cols))
    for r in rows:
        print(f"{r['variante']}/{r['video']}".ljust(28) + "".join(str(r.get(c, "")).rjust(10) for c in cols))
    print(f"resumen: {summary}")


if __name__ == "__main__":
    main()
