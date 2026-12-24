"""Compares voice engines (EN cloning → ES voice) with objective metrics.

For each test dialogue, builds each person's reference from their original voice (according to <name>.truth.json),
translates their sentences into Spanish and synthesizes them with their cloned voice. Measures:

  sim     voice similarity: cosine of voiceprints (WeSpeaker), ES clone ↔ EN original
  id      % of sentences where the clone sounds more like its own person than like the others
  wer     intelligibility: Whisper (es) transcribes the clone vs. the requested text
  f0      pitch: median F0 of the clone / median F0 of the original (1.00 = the same)
  rtf     GPU seconds per second of audio generated
  dur     duration of the clone / duration of the original sentence in English

The audio files are left in samples/tts_eval/<engine>/ to listen to them.

    python tools/eval_tts.py --engines chatterbox omnivoice voxcpm --samples podcast panel friends
"""

import argparse
import json
import re
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vt.asr import WhisperASR  # noqa: E402
from vt.audiofx import denoise, enhance, median_f0, read_wav, resample, snr_estimate, trim_silence, write_wav  # noqa: E402
from vt.speakers import SpeakerEmbedder  # noqa: E402
from vt.translate import load_translator  # noqa: E402
from vt.tts import TTSClient  # noqa: E402

OUT = ROOT / "samples" / "tts_eval"


def decode(path, sr):
    import av

    out = []
    with av.open(str(path)) as c:
        res = av.AudioResampler(format="s16", layout="mono", rate=sr)
        for frame in c.decode(audio=0):
            for f in res.resample(frame):
                out.append(f.to_ndarray().reshape(-1))
    return np.concatenate(out).astype(np.float32) / 32768.0


def norm_words(t):
    t = t.lower()
    t = re.sub(r"[¿¡.,;:!?\"“”()«»—–-]", " ", t)
    return t.split()


def wer(ref, hyp):
    d = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        prev, d[0] = d[0], i
        for j, h in enumerate(hyp, 1):
            prev, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, prev + (r != h))
    return d[len(hyp)] / max(1, len(ref))


def build_refs(sample, media, truth, ref_sr, max_s, clean, ref_wav=None):
    """Reference per person: their longest sentences, up to max_s seconds."""
    if ref_wav:
        audio, sr = read_wav(ref_wav.format(s=sample))
        audio = resample(audio, sr, ref_sr)
    else:
        audio = decode(media, ref_sr)
    refs = {}
    for spk in sorted({t["speaker"] for t in truth}):
        utts = sorted([t for t in truth if t["speaker"] == spk], key=lambda t: t["end"] - t["start"], reverse=True)
        parts, texts, total = [], [], 0.0
        for t in utts:
            if total >= max_s:
                break
            parts.append(audio[int(t["start"] * ref_sr): int(t["end"] * ref_sr)])
            parts.append(np.zeros(int(0.15 * ref_sr), np.float32))
            texts.append(t["text"])
            total += t["end"] - t["start"]
        x = np.concatenate(parts[:-1])
        if clean == "gate" and snr_estimate(x, ref_sr) < 25:
            x = denoise(x, ref_sr)
        elif clean == "wiener" and snr_estimate(x, ref_sr) < 25:
            x = enhance(x, ref_sr)
        path = OUT / "refs" / f"{media.stem}_{spk}_{ref_sr // 1000}k.wav"
        path.parent.mkdir(parents=True, exist_ok=True)
        write_wav(path, x, ref_sr)
        refs[spk] = (str(path), " ".join(texts), x)
    return refs


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser()
    p.add_argument("--engines", nargs="+", default=["chatterbox", "omnivoice", "voxcpm"])
    p.add_argument("--samples", nargs="+", default=["podcast", "panel", "friends"])
    p.add_argument("--noise", default="", help="noise variant suffix, e.g. _cafe10")
    p.add_argument("--ref-sr", type=int, default=16000)
    p.add_argument("--ref-s", type=float, default=10.0)
    p.add_argument("--clean", default="none", choices=["none", "gate", "wiener"])
    p.add_argument("--ref-wav", help="audio for the references, e.g. samples/tts_eval/{s}_pink5_df.wav")
    p.add_argument("--lines", type=int, default=6, help="sentences per dialogue")
    p.add_argument("--fit", action="store_true", help="asks for the original sentence's duration (if the engine allows it)")
    p.add_argument("--params", default="{}", help="JSON with engine parameters")
    a = p.parse_args()

    # Phase 0: sentences and references (the translator is freed before the voice)
    emb = SpeakerEmbedder()
    mt = load_translator("opus-big", tgt="es")
    jobs = []  # (sample, idx, spk, en, es, orig_dur, ref)
    orig_emb, orig_f0 = {}, {}
    for s in a.samples:
        truth = json.loads((ROOT / "samples" / f"{s}.truth.json").read_text(encoding="utf-8"))
        media = ROOT / "samples" / f"{s}{a.noise}.mp4"
        refs = build_refs(s, media, truth, a.ref_sr, a.ref_s, a.clean, a.ref_wav)
        clean16 = decode(ROOT / "samples" / f"{s}.mp4", 16000)  # metrics against the clean voice
        for spk in refs:
            seg = np.concatenate([clean16[int(t["start"] * 16000): int(t["end"] * 16000)]
                                  for t in truth if t["speaker"] == spk])
            orig_emb[(s, spk)] = emb.embed(seg)
            orig_f0[(s, spk)] = median_f0(seg, 16000)
        lines = truth[: a.lines] if a.lines else truth
        es = mt.translate_many([t["text"] for t in lines])
        for i, (t, e) in enumerate(zip(lines, es)):
            jobs.append((s, i, t["speaker"], t["text"], e, t["end"] - t["start"], refs[t["speaker"]]))
    del mt

    # Phase 1: synthesis with the engine alone on the GPU (real speed)
    params = json.loads(a.params)
    gen = {}
    for engine in a.engines:
        t0 = time.perf_counter()
        tts = TTSClient(engine)
        load = time.perf_counter() - t0
        tts.synth("Hola, esto es una prueba.", ref=jobs[0][6][0], ref_text=jobs[0][6][1], **params)
        out = OUT / engine
        out.mkdir(parents=True, exist_ok=True)
        gen[engine] = []
        for s, i, spk, en, es, odur, (ref, ref_text, _) in jobs:
            extra = dict(params)
            if a.fit:
                extra["duration"] = round(odur * 1.1, 2)
            y, sr, gpu = tts.synth(es, ref=ref, ref_text=ref_text, **extra)
            y = trim_silence(y, sr)
            write_wav(out / f"{s}{a.noise}_{i:02}_{spk}.wav", y, sr)
            gen[engine].append((y, sr, gpu))
        tts.close()
        print(f"{engine}: load {load:.0f}s, synthesis {sum(g for _, _, g in gen[engine]):.0f}s", flush=True)

    # Phase 2: scoring (Whisper comes in once the GPU is free)
    asr = WhisperASR(language="es")
    summary = []
    for engine in a.engines:
        rows = []
        print(f"\n=== {engine}")
        for (s, i, spk, en, es, odur, _), (y, sr, gpu) in zip(jobs, gen[engine]):
            y16 = resample(y, sr, 16000)
            e = emb.embed(y16)
            own = float(e @ orig_emb[(s, spk)]) if e is not None else 0
            others = [float(e @ v) for (ss, sp), v in orig_emb.items() if ss == s and sp != spk and e is not None]
            hyp = " ".join(w.text for w in asr.transcribe(y16))
            w = wer(norm_words(es), norm_words(hyp))
            f0r = median_f0(y16, 16000) / (orig_f0[(s, spk)] or 1)
            dur = len(y) / sr
            rows.append((own, own > max(others, default=-1), w, f0r, gpu / max(dur, 0.1), dur / odur))
            print(f"  {s}#{i:02} {spk:<11} sim {own:.2f} wer {w:5.1%} f0 {f0r:.2f} rtf {gpu / dur:.2f} "
                  f"dur {dur / odur:.2f} | {es}")
            if w > 0.25:
                print(f"{'':16}↳ heard: {hyp}")
        r = np.array(rows, dtype=float)
        summary.append((engine, r[:, 0].mean(), r[:, 1].mean(), r[:, 2].mean(), np.median(r[:, 3]),
                        np.abs(np.log(np.maximum(r[:, 3], 1e-3))).mean(), r[:, 4].mean(), r[:, 5].mean()))
    print(f"\n{'engine':<12} {'sim':>5} {'id':>5} {'wer':>6} {'f0':>5} {'|Δf0|':>6} {'rtf':>5} {'dur':>5}")
    for e, sim, ide, w, f0, df0, rtf, dur in summary:
        print(f"{e:<12} {sim:5.2f} {ide:5.0%} {w:6.1%} {f0:5.2f} {df0:6.2f} {rtf:5.2f} {dur:5.2f}")


if __name__ == "__main__":
    main()
