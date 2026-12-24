"""Lab: does the dubbing fit in its time without rushing, without stretching and without noises at the end?

Real material: sentences from videos of a library (transcript with translation, people and their voice references),
dubbed again with the server's code (vt/dub.py › Dubber.synthesize) in each variant. They are copied to
data/labs/timed_dub/<variant>/ (the references too), so the library is not touched.

Variants
  fixed     the previous policy: the engine is asked for the original sentence's duration (+5 %), with a floor of
            ~20 characters/s, always within the space up to the next sentence.
  natural   phase 1: the engine speaks at its own pace; if it does not fit, up to MAX_SPEEDUP faster and then WSOLA.
  fit       phase 3: «natural» with the translations shortened by vt/fit.py (those that did not fit).
  slow      «natural», and for a sentence with spare time the engine is asked for up to SLOWDOWN slower (the dubbing
            goes quiet less while the person keeps talking; stretching it afterwards with WSOLA lowered naturalness,
            tools/lab/slow_dub.py).

Measures (per sentence; median or % per variant)
  pace        speed-up relative to that voice's natural pace: natural ÷ final duration (1.00 = at its pace;
              >1 rushed; <1 stretched). The engine itself estimates «natural» without generating audio.
  rushed      % of sentences with pace > 1.15 (sounds fast)      stretched   % with pace < 0.85 (sounds slow)
  overflow    % of sentences that keep playing more than 0.2 s after the next one starts.
  gap         % of sentences that end more than 0.5 s before the person (the dubbing is quiet while they talk).
  tail        % of sentences with noise after the last word: Whisper (with per-word timestamps) over the dubbed
              voice; if more than 0.35 s of sound remain after the end of the last word, or words that the text does
              not have are heard at the end, there is a tail (the sigh or bit of word that was heard).
  cer         voice errors (Whisper transcribes again; letter by letter against the requested text).
  mos         UTMOS22 naturalness (1–5), if its model is there (tools/lab/dub_quality.py --utmos).
  sil/s       syllables per second of the dubbed voice (vt/syllables.py), median and p90.

    python tools/lab/timed_dub.py --data ~/Videos/Translay --videos yt_bmSAYlu0NcY --n 60
    python tools/lab/timed_dub.py --only-measure

Results: data/labs/timed_dub/summary-<label>.json and each sentence in <variant>/<video>/ to listen to it.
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
    """What Dubber.synthesize needs from a transcript."""

    def __init__(self, root: Path, data: dict, segs: list[dict]):
        self.path = str(root / "transcripts" / f"{data['id']}.json")
        self.data = {"id": data["id"], "speakers": data.get("speakers"), "voice_map": data.get("voice_map") or {}}
        self.segments = segs
        self.target = "es"


def pick(data_dir: Path, vid: str, n: int, start: float = 0.0) -> tuple[dict, list[dict]]:
    """n consecutive sentences with translation and person, from `start` s (by default, from where speech begins)."""
    d = json.loads((data_dir / "transcripts" / f"{vid}.json").read_text(encoding="utf-8"))
    segs = sorted(d["segments"], key=lambda s: s["start"])
    ok = [s for s in segs if s.get("translation") and s.get("speaker") is not None and s["start"] >= start]
    first = ok[0]["start"] if ok else 0
    keep = [s for s in segs if s["start"] >= first][: n + 1]  # +1: the next one marks the last one's slot
    return d, keep


def produce(variant: str, data_dir: Path, vid: str, n: int, start: float, models: dict, fits: dict | None) -> Path:
    from vt.dub import Dubber

    out = OUT / variant / vid
    done = out / "sentences.json"
    if done.exists():
        return out
    shutil.rmtree(out, ignore_errors=True)
    (out / "transcripts").mkdir(parents=True)
    d, segs = pick(data_dir, vid, n, start)
    src = data_dir / "voices" / vid
    if not src.exists():
        raise SystemExit(f"{vid}: no voice references in {src}")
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
        if nat is None:  # the fixed variant does not ask for it: the engine is asked separately
            nat = models["tts"].estimate([s["translation"]], ref, ref_text, clean_ref="auto")[0]
        rows.append({"id": s["id"], "start": s["start"], "end": s["end"], "slot": round(slot, 3), "en": s["text"],
                     "es": s["translation"], "speaker": s["speaker"], "file": info["file"], "dur": info["dur"],
                     "rate": info["rate"], "natural": round(nat, 3), "gpu": info["gpu"]})
    done.write_text(json.dumps({"video": vid, "variant": variant, "seconds": round(time.perf_counter() - t0, 1),
                                "sentences": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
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
    """(seconds of sound after the last word, extra words at the end, what Whisper heard)."""
    segs, _ = asr.model.transcribe(y16, language="es", beam_size=5, vad_filter=False, word_timestamps=True,
                                   condition_on_previous_text=False)
    ws = [w for s in segs for w in (s.words or [])]
    heard = " ".join(w.word.strip() for w in ws)
    if not ws:
        return 0.0, False, heard
    end = ws[-1].end
    # real sound after the last word (not silence): 20 ms frames above -45 dBFS
    after = y16[int(end * SR):]
    fr = int(0.02 * SR)
    loud = 0
    for i in range(0, len(after) - fr + 1, fr):
        if 20 * np.log10(np.sqrt(np.mean(after[i:i + fr] ** 2)) + 1e-9) > -45:
            loud += 1
    extra = False
    w_want, w_heard = words(want), words(heard)
    if len(w_heard) > len(w_want) and w_want:
        # the extra that was heard is at the end (it is not just a word said wrong in the middle)
        extra = edits(w_want, w_heard[: len(w_want)]) < edits(w_want, w_heard[-len(w_want):]) or \
            w_heard[len(w_want) - 1] == w_want[-1]
    return loud * 0.02, extra, heard


def utmos(paths: list[Path]) -> dict:
    from dub_quality import utmos as _u

    return _u(paths)


def measure(out: Path, asr) -> dict:
    meta = json.loads((out / "sentences.json").read_text(encoding="utf-8"))
    fr = meta["sentences"]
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
    (out / "sentences.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    pct = lambda c: round(100 * sum(1 for f in fr if c(f)) / max(1, len(fr)), 1)  # noqa: E731
    med = lambda k: round(statistics.median([f[k] for f in fr if f.get(k) is not None]), 3) if fr else None  # noqa: E731
    sps = sorted(f["sps"] for f in fr)
    return {"variant": meta["variant"], "video": meta["video"], "sentences": len(fr),
            "rushed": pct(lambda f: f["pace"] > 1.15), "stretched": pct(lambda f: f["pace"] < 0.85),
            "pace": med("pace"), "overflow": pct(lambda f: f["over"] > 0.2),
            "gap": pct(lambda f: f["dur"] < min(f["end"] - f["start"], f["slot"]) - 0.5),
            "tail": pct(lambda f: f["tail_s"] > TAIL_S or f["tail_words"]), "cer": med("cer"),
            "mos": med("mos") if any(f.get("mos") for f in fr) else None,
            "sil_s": med("sps"), "sil_s_p90": sps[int(0.9 * (len(sps) - 1))] if sps else None,
            "voice_rtf": round(meta["seconds"] / max(1e-6, sum(f["dur"] for f in fr)), 2)}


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
    ap.add_argument("--data", default=str(ROOT / "data"), help="Translay data folder (the library's one)")
    ap.add_argument("--videos", nargs="+", required=False, default=[])
    ap.add_argument("--n", type=int, default=60, help="sentences per video")
    ap.add_argument("--start", type=float, default=0.0, help="from which second of each video")
    ap.add_argument("--variant", nargs="+", default=["fixed", "natural"], choices=VARIANTS)
    ap.add_argument("--only-measure", action="store_true")
    ap.add_argument("--label", default="")
    a = ap.parse_args()
    data = Path(a.data).expanduser()
    vids = a.videos or sorted(p.name for v in a.variant for p in (OUT / v).glob("*") if p.is_dir())
    from vt.asr import WhisperASR

    if not a.only_measure:
        busy = gpu_busy()
        if busy is not None and busy > 20:
            sys.exit(f"the graphics card is busy ({busy} %): wait for it to be free to measure")
        from vt.tts import TTSClient

        models = {"tts": TTSClient("omnivoice")}
        try:
            for v in a.variant:
                for vid in vids:
                    fits = None
                    if v == "fit":
                        p = OUT / "fit" / f"{vid}.fits.json"
                        fits = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
                    print(f"produce {v}/{vid}", flush=True)
                    produce(v, data, vid, a.n, a.start, models, fits)
        finally:
            models["tts"].close()
    asr = WhisperASR()
    asr.warmup()
    rows = []
    for v in a.variant:
        for vid in sorted(set(vids)):
            out = OUT / v / vid
            if (out / "sentences.json").exists():
                r = measure(out, asr)
                rows.append(r)
                print(json.dumps(r, ensure_ascii=False), flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    summary = OUT / f"summary-{a.label or time.strftime('%Y%m%d-%H%M%S')}.json"
    summary.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    cols = ["sentences", "rushed", "stretched", "pace", "overflow", "gap", "tail", "cer", "mos", "sil_s", "sil_s_p90", "voice_rtf"]
    print("\n" + "variant/video".ljust(28) + "".join(c.rjust(10) for c in cols))
    for r in rows:
        print(f"{r['variant']}/{r['video']}".ljust(28) + "".join(str(r.get(c, "")).rjust(10) for c in cols))
    print(f"summary: {summary}")


if __name__ == "__main__":
    main()
