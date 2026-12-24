"""Lab: how good is the dubbing? Six numbers over the same dialogues, to compare changes.

Two steps, to measure each change quickly:

  produce    the server's pipeline over each sample (tools/dub_file.py › produce: recognizes, translates, identifies
             each person and dubs) and the track that gets exported, mixed like vt/exporter.py (original under each
             sentence with 120 ms ramps, each sentence without overlapping the previous one). Slow: it is saved in
             data/labs/dub_quality/<variant>/<sample>/ and is not repeated if it is already there.
  measure    over what was saved, seconds.

What is measured (per sentence, and its median per sample):

  cer        voice errors: Whisper (Spanish) transcribes each dubbed sentence again and it is compared with the
             requested text, letter by letter (ignoring capitals, punctuation and spaces). What is most noticeable: a
             word said wrong or made up.
  wer        the same, word by word.
  sim        voice similarity: cosine of WeSpeaker voiceprints between the dubbed sentence and the same original
             sentence of that person (Translay's internal measure; papers use WavLM-ECAPA, another scale).
  id         % of dubbed sentences that sound more like their own person than like the others in the video.
  mos        naturalness (UTMOS22, 1–5), if its model is in data/labs/models/ (--utmos explains it). It is a model
             trained on English voices: it serves to compare variants, not as an absolute score.
  pitch      intonation: correlation of the pitch contour (semitones over the sentence's median) between the
             original and the dubbing, both brought to 40 points along the sentence.
  energy     the same with the volume (dB per 20 ms frame).
  offset     how long after its moment the dubbed sentence starts on the track (because the previous one is still
             playing).
  overflow   % of sentences that keep playing more than 0.5 s after the original one has ended.
  speedup    how much the voice was sped up to fit in its place (1.00 = not at all).
  orig_voice how much of the original voice is heard under the dubbing, in dB relative to the dubbed voice, within the
             dubbed stretches (lower = better). Measured by projecting what plays apart from the dubbing onto the
             clean speech of the sample (samples/<dialogue>.mp4: the noisy samples are that speech plus the noise,
             on the same line).
  background at what level the background (music, ambience) stays in those stretches, in dB relative to the original
             (0 = untouched). Only in samples with noise or music (<dialogue>_music10…).

    python tools/lab/dub_quality.py                         # «base» variant, three dialogues
    python tools/lab/dub_quality.py --samples podcast_music10 --variant base
    python tools/lab/dub_quality.py --only-measure --label base

Variants: VARIANTS (data); each one changes something about the dubbing and is compared against «base» on the same
material. The tracks are kept to listen to them (<sample>.es.wav).
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tools.eval_tts import decode  # noqa: E402
from vt.audiofx import f0_track, read_wav, resample, write_wav  # noqa: E402

OUT = ROOT / "data" / "labs" / "dub_quality"
MODELS = ROOT / "data" / "labs" / "models"
UTMOS_FILE = MODELS / "utmos22_strong_step7459_v1.pt"
UTMOS_URL = "https://huggingface.co/k2-fsa/TTS_eval_models/resolve/main/mos/utmos22_strong_step7459_v1.pt"
OMNI_PY = Path(os.environ.get("TRANSLAY_VENVS") or ROOT / ".venvs") / "omnivoice" / "Scripts" / "python.exe"
SR = 16000
MIX_SR = 48000
SAMPLES = ["podcast", "panel", "friends"]
# each variant: what changes in the dubbing (produce_variant understands the keys)
MIX_ONLY = {"separate", "duck"}  # options that only change the mix (they reuse the «base» sentences)
VARIANTS = {
    "base": {},  # as today: the original under each sentence
    "sep-cdx23": {"separate": "cdx23"},
    "ref-sentence": {"ref": "sentence"},  # each sentence (2.5 s or more) is cloned with its own original audio: it carries its intonation
    # the separated background (without voice) whole, without lowering it (tools/lab/separate.py)
}


# ------------------------------------------------------------------ produce

def mix_like_export(orig: np.ndarray, clips: list[tuple[float, np.ndarray]], duck: float, sr: int):
    """The dubbed track as vt/exporter.py › _mix builds it: each sentence at its time without overlapping the previous
    one and the original under each one (120 ms ramps). Returns (track, [(start, end) as placed, in seconds])."""
    placed, prev_end, out = [], 0, orig.astype(np.float32).copy()
    starts = []
    for start, x in clips:
        a = max(int(start * sr), prev_end)
        starts.append((a, x))
        prev_end = a + len(x)
    ramp = int(0.12 * sr)
    t = np.arange(len(out))
    g = np.ones(len(out), np.float32)
    for a, x in starts:
        lo, hi = max(0, a - ramp), min(len(out), a + len(x) + ramp)
        w = np.clip(np.minimum(t[lo:hi] - (a - ramp), (a + len(x) + ramp) - t[lo:hi]) / ramp, 0, 1)
        g[lo:hi] = np.minimum(g[lo:hi], 1 - (1 - duck) * w)
    out *= g
    for a, x in starts:
        hi = min(len(out), a + len(x))
        if hi > a:
            out[a:hi] += x[: hi - a]
        placed.append((a / sr, (a + len(x)) / sr))
    return np.clip(out, -1, 1), placed


def produce_variant(sample: str, variant: str, opts: dict, models: dict) -> Path:
    """Dubs the sample («base» variant) or, in a variant that only changes the mix (MIX_ONLY), takes exactly the same
    dubbed sentences from «base» and mixes again: this way the comparison changes a single thing."""
    from tools.dub_file import produce
    from vt.exporter import DUCK_LEVELS

    media = ROOT / "samples" / f"{sample}.mp4"
    out = OUT / variant / sample
    done = out / "sentences.json"
    if done.exists():
        return out
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    if set(opts) <= MIX_ONLY and opts:
        base = produce_variant(sample, "base", VARIANTS["base"], models)
        meta = json.loads((base / "sentences.json").read_text(encoding="utf-8"))
        for f in meta["sentences"]:
            shutil.copyfile(base / f["en"], out / f["en"])
            shutil.copyfile(base / f["dub"], out / f["dub"])
        sentences, secs, redone, duration = meta["sentences"], meta["seconds"], meta["redone"], meta["duration"]
    else:
        work = out / "data"
        work.mkdir()
        t0 = time.perf_counter()
        rows, tr, audio16, redo = produce(media, opts.get("voice", "omnivoice"), work, log=lambda *_: None,
                                          ref=opts.get("ref", "speaker"), **models)
        secs, redone, duration = time.perf_counter() - t0, len(redo), len(audio16) / SR
        sentences = []
        for i, (seg_audio, seg, info) in enumerate(rows):
            orig_wav = out / f"{i:03d}.en.wav"
            write_wav(orig_wav, seg_audio.audio, SR)
            y, ysr = read_wav(work / "audio" / info["file"])
            write_wav(out / f"{i:03d}.es.wav", y, ysr)
            sentences.append({"i": i, "start": seg_audio.start, "end": seg_audio.end, "text": seg_audio.text,
                           "es": seg["translation"], "speaker": seg["speaker"], "rate": info["rate"], "gpu": info["gpu"],
                           "en": orig_wav.name, "dub": f"{i:03d}.es.wav"})
        shutil.rmtree(work, ignore_errors=True)  # the heavy part of the pipeline is already copied
    clips = []
    for f in sentences:
        y, ysr = read_wav(out / f["dub"])
        clips.append((f["start"], resample(y.astype(np.float32), ysr, MIX_SR)))
    orig = decode(media, MIX_SR)
    duck, sep = DUCK_LEVELS["low"], None
    if opts.get("separate"):
        bg_dir = out / "separated"
        r = subprocess.run([str(OMNI_PY), str(Path(__file__).with_name("separate.py")), "--model", opts["separate"], str(media),
                            str(bg_dir)], capture_output=True, text=True, encoding="utf-8")
        if r.returncode != 0:
            raise RuntimeError(f"separation failed: {r.stderr.strip()[-400:]}")
        sep = json.loads(r.stdout.strip().splitlines()[-1])
        bg = decode(bg_dir / "background.wav", MIX_SR)[: len(orig)]
        orig = np.pad(bg, (0, len(orig) - len(bg)))
        duck = opts.get("duck", 1.0)  # the background no longer carries voice: it stays whole unless the variant says otherwise
    bed, _ = mix_like_export(orig, [(st, np.zeros_like(x)) for st, x in clips], duck, MIX_SR)  # what plays apart
    write_wav(out / "background_in_mix.wav", bed, MIX_SR)
    track, placed = mix_like_export(orig, clips, duck, MIX_SR)
    for f, (a, b) in zip(sentences, placed):
        f["placed_start"], f["placed_end"] = round(a, 3), round(b, 3)
    write_wav(out / f"{sample}.es.wav", track, MIX_SR)
    done.write_text(json.dumps({"sample": sample, "variant": variant, "opts": opts, "seconds": round(secs, 1), "separation": sep,
                                "duration": round(duration, 1), "redone": redone, "sentences": sentences},
                               ensure_ascii=False, indent=1), encoding="utf-8")
    return out


# ------------------------------------------------------------------ measure

def norm_text(s: str) -> str:
    s = unicodedata.normalize("NFC", s.lower())
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", s)).strip()


def edits(a, b) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def contour(x: np.ndarray, sr: int, kind: str, n: int = 40) -> np.ndarray | None:
    """The sentence's contour brought to n points: pitch in semitones over its median, or energy in dB."""
    if kind == "pitch":
        f = f0_track(x, sr)
        voiced = f > 0
        if voiced.sum() < 8:
            return None
        idx = np.arange(len(f))
        st = 12 * np.log2(f[voiced] / np.median(f[voiced]))
        c = np.interp(idx, idx[voiced], st)[idx[voiced][0]: idx[voiced][-1] + 1]
    else:
        hop = int(sr * 0.02)
        frames = len(x) // hop
        if frames < 8:
            return None
        e = np.array([np.sqrt(np.mean(x[i * hop:(i + 1) * hop] ** 2) + 1e-10) for i in range(frames)])
        c = 20 * np.log10(e)
        keep = c > c.max() - 40  # without the silence at the start and the end
        c = c[np.argmax(keep): len(keep) - np.argmax(keep[::-1])]
    if len(c) < 8:
        return None
    return np.interp(np.linspace(0, len(c) - 1, n), np.arange(len(c)), c)


def corr(a, b) -> float | None:
    if a is None or b is None or a.std() < 1e-6 or b.std() < 1e-6:
        return None
    return float(np.corrcoef(a, b)[0, 1])


def utmos(paths: list[Path]) -> dict[str, float]:
    if not UTMOS_FILE.exists() or not OMNI_PY.exists():
        return {}
    script = Path(__file__).with_name("utmos_score.py")
    r = subprocess.run([str(OMNI_PY), str(script), str(UTMOS_FILE), *map(str, paths)], capture_output=True, text=True,
                       encoding="utf-8")
    if r.returncode != 0:
        print(f"  UTMOS failed: {r.stderr.strip()[-300:]}", flush=True)
        return {}
    return json.loads(r.stdout)


def measure(out: Path, asr, emb) -> dict:
    meta = json.loads((out / "sentences.json").read_text(encoding="utf-8"))
    sentences = meta["sentences"]
    # voiceprints: each original sentence and each dubbed one
    en_emb, es_emb = {}, {}
    for f in sentences:
        x, sr = read_wav(out / f["en"])
        y, ysr = read_wav(out / f["dub"])
        en_emb[f["i"]] = emb.embed(resample(x.astype(np.float32), sr, SR))
        es_emb[f["i"]] = emb.embed(resample(y.astype(np.float32), ysr, SR))
    by_spk = {}
    for f in sentences:
        if en_emb[f["i"]] is not None:
            by_spk.setdefault(f["speaker"], []).append(en_emb[f["i"]])
    centers = {k: np.mean(v, axis=0) for k, v in by_spk.items()}
    mos = utmos([out / f["dub"] for f in sentences])
    for f in sentences:
        y, ysr = read_wav(out / f["dub"])
        y16 = resample(y.astype(np.float32), ysr, SR)
        x, sr = read_wav(out / f["en"])
        x16 = resample(x.astype(np.float32), sr, SR)
        heard = asr_text(asr, y16)
        want, got = norm_text(f["es"]), norm_text(heard)
        f["heard"] = heard
        f["cer"] = edits(want.replace(" ", ""), got.replace(" ", "")) / max(1, len(want.replace(" ", "")))
        f["wer"] = edits(want.split(), got.split()) / max(1, len(want.split()))
        a, b = en_emb[f["i"]], es_emb[f["i"]]
        f["sim"] = float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b))) if a is not None and b is not None else None
        if b is not None and len(centers) > 1:
            sims = {k: float(np.dot(b, c) / (np.linalg.norm(b) * np.linalg.norm(c))) for k, c in centers.items()}
            f["id"] = max(sims, key=sims.get) == f["speaker"]
        f["pitch"] = corr(contour(x16, SR, "pitch"), contour(y16, SR, "pitch"))
        f["energy"] = corr(contour(x16, SR, "energy"), contour(y16, SR, "energy"))
        f["offset"] = round(f["placed_start"] - f["start"], 3)
        f["overflow"] = (f["placed_end"] - f["end"]) > 0.5
        f["mos"] = mos.get(str(out / f["dub"]))
    (out / "measures.json").write_text(json.dumps(sentences, ensure_ascii=False, indent=1), encoding="utf-8")

    def med(k):
        v = [f[k] for f in sentences if f.get(k) is not None]
        return round(float(np.median(v)), 3) if v else None

    ids = [f["id"] for f in sentences if "id" in f]
    leak, bed = leak_and_bed(out, meta)
    return {"sample": meta["sample"], "variant": meta["variant"], "sentences": len(sentences), "cer": med("cer"),
            "cer_mean": round(float(np.mean([f["cer"] for f in sentences])), 3), "wer": med("wer"), "sim": med("sim"),
            "id": round(sum(ids) / len(ids), 3) if ids else None, "mos": med("mos"), "pitch": med("pitch"),
            "energy": med("energy"), "offset": med("offset"),
            "overflow": round(sum(f["overflow"] for f in sentences) / len(sentences), 3), "speedup": med("rate"),
            "voice_rtf": round(sum(f["gpu"] for f in sentences) / meta["duration"], 3), "orig_voice": leak, "background": bed,
            "sep_rtf": (meta.get("separation") or {}).get("rtf")}


def leak_and_bed(out: Path, meta: dict) -> tuple[float | None, float | None]:
    """orig_voice and background (see above), within the dubbed stretches. None if the sample has no clean speech."""
    sample = meta["sample"]
    clean_name = sample.split("_")[0]
    clean_p = ROOT / "samples" / f"{clean_name}.mp4"
    bed_p = out / "background_in_mix.wav"
    if not clean_p.exists() or not bed_p.exists():
        return None, None
    speech = decode(clean_p, MIX_SR)
    orig = decode(ROOT / "samples" / f"{sample}.mp4", MIX_SR)
    bed, _ = read_wav(bed_p)
    n = min(len(speech), len(orig), len(bed))
    speech, orig, bed = speech[:n], orig[:n], bed[:n]
    mask = np.zeros(n, bool)
    dub_energy = []
    for f in meta["sentences"]:
        a, b = int(f["placed_start"] * MIX_SR), min(n, int(f["placed_end"] * MIX_SR))
        mask[a:b] = True
        y, ysr = read_wav(out / f["dub"])
        dub_energy.append(np.mean(resample(y.astype(np.float32), ysr, MIX_SR) ** 2))
    if not mask.any():
        return None, None
    s, r = speech[mask], bed[mask]
    alpha = float(np.dot(r, s) / (np.dot(s, s) + 1e-12))  # how much of the original speech is still in what plays apart
    leak = 20 * np.log10(abs(alpha) * np.sqrt(np.mean(s ** 2)) / np.sqrt(np.mean(dub_energy)) + 1e-9)
    noise = (orig - speech)[mask]  # the sample's background (noise or music)
    bed_db = None
    if np.mean(noise ** 2) > 1e-6 * np.mean(s ** 2) and clean_name != sample:
        beta = float(np.dot(r, noise) / (np.dot(noise, noise) + 1e-12))
        bed_db = round(20 * np.log10(abs(beta) + 1e-9), 1)
    return round(float(leak), 1), bed_db


def asr_text(asr, audio: np.ndarray) -> str:
    """Whisper in Spanish over a whole sentence (no streaming)."""
    segs, _ = asr.model.transcribe(audio, language="es", beam_size=5, vad_filter=False, condition_on_previous_text=False)
    return " ".join(s.text.strip() for s in segs)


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
    ap.add_argument("--samples", nargs="+", default=SAMPLES + [f"{x}_music10" for x in SAMPLES])
    ap.add_argument("--variant", nargs="+", default=["base"], choices=list(VARIANTS))
    ap.add_argument("--only-measure", action="store_true", help="do not produce: measure what is already saved")
    ap.add_argument("--label", default="", help="name of the summary (data/labs/dub_quality/summary-<label>.json)")
    ap.add_argument("--utmos", action="store_true", help="says how to get the naturalness model and exits")
    a = ap.parse_args()
    if a.utmos:
        print(f"UTMOS22 (Apache-2.0, 411 MB): {UTMOS_URL}\n  save it to {UTMOS_FILE}")
        return
    busy = gpu_busy()
    if busy is not None and busy > 20:
        sys.exit(f"the graphics card is busy ({busy} %): wait for it to be free to measure")
    missing = [s for s in a.samples if not (ROOT / "samples" / f"{s}.mp4").exists()]
    if missing:
        sys.exit(f"missing samples: {missing} (tools/make_dialogue.py generates them)")

    from vt.asr import WhisperASR
    from vt.speakers import SpeakerEmbedder

    asr = WhisperASR()
    models = {"asr": asr}
    if not a.only_measure:
        from vt.translate import load_translator
        from vt.tts import TTSClient

        models["mt"] = load_translator("opus-big", tgt="es")
        models["tts"] = TTSClient("omnivoice")
        try:
            for v in a.variant:
                for s in a.samples:
                    print(f"produce {v}/{s}", flush=True)
                    produce_variant(s, v, VARIANTS[v], models)
        finally:
            models.pop("tts").close()  # the voice leaves the graphics card free for measuring
            models.pop("mt").unload()
    asr.warmup()
    emb = SpeakerEmbedder()
    rows = []
    for v in a.variant:
        for s in a.samples:
            out = OUT / v / s
            if not (out / "sentences.json").exists():
                print(f"  not produced: {v}/{s}")
                continue
            r = measure(out, asr, emb)
            rows.append(r)
            print(json.dumps(r, ensure_ascii=False), flush=True)
    if not UTMOS_FILE.exists():
        print("(no naturalness: the UTMOS model is missing; --utmos says how to get it)")
    summary = OUT / f"summary-{a.label or time.strftime('%Y%m%d-%H%M%S')}.json"
    summary.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    cols = ["sentences", "cer", "wer", "sim", "id", "mos", "pitch", "energy", "offset", "overflow", "speedup", "voice_rtf",
            "orig_voice", "background", "sep_rtf"]
    print("\n" + "variant/sample".ljust(24) + "".join(c.rjust(11) for c in cols))
    for r in rows:
        print(f"{r['variant']}/{r['sample']}".ljust(24) + "".join(str(r.get(c, "")).rjust(11) for c in cols))
    print(f"summary: {summary}")


if __name__ == "__main__":
    main()
