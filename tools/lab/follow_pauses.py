"""Lab: ¿el doblaje sigue las pausas de la persona? Sobre los doblajes ya hechos de un video (sin volver a sintetizar),
compara dos formas de ubicar cada frase doblada:

  base     el audio tal cual, desde el inicio de la frase original (lo que suena hoy)
  follow   follow_pauses (aquí): el tiempo que sobra se reparte en las pausas del propio doblaje, para que cada
           tramo empiece cuando la persona retoma

Mide, en tramas de 20 ms sobre todo el video:
  sin_doblaje   de lo que la persona original habla, qué parte queda sin voz doblada (el «silencio» que se oye)
  en_su_pausa   de lo que suena el doblaje, qué parte cae donde la persona original está callada
  pausa_extra   segundos agregados por pausa (mediana y p90) y frases cambiadas

Y escribe pares para escuchar (original de fondo + doblaje, base y follow) de las frases que más cambian, en
data/labs/follow_pauses/<video>/.

Con --slowdowns (usa la gráfica: espera a que esté libre) vuelve a sintetizar las --n frases con más hueco pidiéndole
al motor de voz más tiempo que su ritmo natural (×1,15, ×1,3…, sin pasar del espacio), con y sin follow_pauses, y
compara su naturalidad (UTMOS22) y lo que queda sin doblar en esas frases.

  python tools/lab/follow_pauses.py --data C:/Users/me/Videos/Translay --videos yt_MN9dGgmLyso
  python tools/lab/follow_pauses.py --data ... --videos yt_MN9dGgmLyso --slowdowns 1.15 1.3 --n 40
"""
from __future__ import annotations

import argparse
import json
import statistics as st
import subprocess
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vt.audiofx import read_wav, resample, speech_runs, write_wav  # noqa: E402

SR = 16000
FR = 0.02


def follow_pauses(y: np.ndarray, sr: int, runs: list, room: float, max_extra: float = 1.0,
                  snap: float = 0.6) -> tuple[np.ndarray, float]:
    """Reparte el tiempo que le sobra a una frase doblada en sus propias pausas (comas, puntos), para que cada tramo
    empiece cuando la persona original retoma: una persona que habla lento hace pausas largas, y el doblaje a su ritmo
    natural terminaba segundos antes y quedaba callado mientras ella seguía (este laboratorio: ayuda poco una vez que el motor habla más lento, y quedó fuera de la app). La voz no se
    estira: solo se alargan sus silencios, hasta max_extra cada uno, sin pasar de room. runs: los tramos con voz de la
    frase original, desde su inicio. Devuelve el audio y los segundos agregados."""
    mine = speech_runs(y, sr)
    total = len(y) / sr
    if len(mine) < 2 or not runs or room - total < 0.3:
        return y, 0.0
    said = sum(b - a for a, b in runs)
    mine_len = sum(b - a for a, b in mine)

    def when(frac: float) -> float:  # cuándo la persona original ya dijo esa fracción de lo que dice en la frase
        need, acc = frac * said, 0.0
        for i, (a, b) in enumerate(runs):
            if acc + (b - a) >= need:
                if need - acc > (b - a) - 0.1 and i + 1 < len(runs):  # cae al final del tramo: lo que sigue
                    return runs[i + 1][0]                              # empieza cuando la persona retoma
                return a + (need - acc)
            acc += b - a
        return runs[-1][1]

    starts = [a for a, _ in runs]
    cuts, shift, acc = [], 0.0, 0.0
    for j in range(1, len(mine)):
        acc += mine[j - 1][1] - mine[j - 1][0]
        target = when(acc / mine_len)
        near = [a for a in starts if abs(a - target) <= snap]  # mejor justo cuando retoma, si está cerca
        if near:
            target = min(near, key=lambda a: abs(a - target))
        extra = min(target - (mine[j][0] + shift), max_extra, room - total - shift)
        if extra > 0.05:
            cuts.append(((mine[j - 1][1] + mine[j][0]) / 2, extra))
            shift += extra
    if not cuts:
        return y, 0.0
    parts, last = [], 0
    for t, extra in cuts:
        i = int(t * sr)
        parts += [y[last:i], np.zeros(int(extra * sr), y.dtype)]
        last = i
    parts.append(y[last:])
    return np.concatenate(parts), round(shift, 2)


def media_of(data: Path, vid: str) -> Path:
    raw = vid.split("_", 1)[1] if vid.startswith("yt_") else vid
    for p in (data / "youtube").glob(f"{raw}.*"):
        if p.suffix in (".m4a", ".webm", ".mp4", ".opus"):
            return p
    raise SystemExit(f"sin audio original para {vid}")


def decode(path: Path) -> np.ndarray:
    out = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(out, np.float32)


def mark(track: np.ndarray, t0: float, runs: list):
    for a, b in runs:
        track[int((t0 + a) / FR):int((t0 + b) / FR)] = True


def run(data: Path, vid: str, out: Path, max_extra: float, samples: int) -> dict:
    tr = json.loads((data / "transcripts" / f"{vid}.json").read_text(encoding="utf-8"))
    segs = sorted((s for s in tr["segments"] if (s.get("dub") or {}).get("file")), key=lambda s: s["start"])
    orig = decode(media_of(data, vid))
    n = int(len(orig) / SR / FR) + 1
    voice = np.zeros(n, bool)
    dub = {"base": np.zeros(n, bool), "follow": np.zeros(n, bool)}
    added, changed, rows = [], 0, []
    for s, nxt in zip(segs, segs[1:] + [None]):
        end = min(s["end"], nxt["start"]) if nxt else s["end"]
        if end - s["start"] < 0.3:
            continue
        clip = orig[int(s["start"] * SR):int(end * SR)]
        runs = speech_runs(clip, SR)
        mark(voice, s["start"], runs)
        p = data / "audio" / s["dub"]["file"]
        if not p.exists():
            continue
        y, sr = read_wav(p)
        room = (nxt["start"] - s["start"] - 0.08) if nxt else s["dub"].get("slot", len(y) / sr)
        mark(dub["base"], s["start"], speech_runs(y, sr))
        z, extra = follow_pauses(y, sr, runs, room, max_extra=max_extra)
        mark(dub["follow"], s["start"], speech_runs(z, sr))
        if extra:
            changed += 1
            added.append(extra)
            rows.append((extra, s, y, z, sr, clip))
    said = voice.sum() or 1
    res = {"video": vid, "sentences": len(segs), "changed": changed,
           "added_median_s": round(st.median(added), 2) if added else 0,
           "added_p90_s": round(float(np.percentile(added, 90)), 2) if added else 0}
    for k, d in dub.items():
        res[k] = {"sin_doblaje": round(float((voice & ~d).sum() / said), 3),
                  "en_su_pausa": round(float((d & ~voice).sum() / max(d.sum(), 1)), 3)}
    # pares para escuchar: el original bajo (−14 dB) y encima el doblaje, de las frases que más cambian
    folder = out / vid
    folder.mkdir(parents=True, exist_ok=True)
    rows.sort(key=lambda r: -r[0])
    for i, (extra, s, y, z, sr, clip) in enumerate(rows[:samples]):
        bed = resample(clip, SR, sr) * 0.2
        for name, a in (("base", y), ("follow", z)):
            mix = np.zeros(max(len(bed), len(a)), np.float32)
            mix[:len(bed)] += bed
            mix[:len(a)] += a
            write_wav(folder / f"{i:02d}_{name}.wav", mix, sr)
        (folder / f"{i:02d}.txt").write_text(f"{s['start']:.1f}s  +{extra}s\nEN: {s['text']}\nES: {s['translation']}\n",
                                             encoding="utf-8")
    return res


def hard(data: Path, vids: list[str], n: int) -> list:
    """Las n frases con más voz original sin doblaje."""
    picks = []
    for vid in vids:
        tr = json.loads((data / "transcripts" / f"{vid}.json").read_text(encoding="utf-8"))
        meta = json.loads((data / "voices" / vid / "voices.json").read_text(encoding="utf-8"))
        orig = decode(media_of(data, vid))
        segs = sorted((s for s in tr["segments"] if (s.get("dub") or {}).get("file")), key=lambda s: s["start"])
        for s, nxt in zip(segs, segs[1:]):
            end = min(s["end"], nxt["start"])
            v = meta.get(str(s.get("speaker")))
            if not v or end - s["start"] < 1.0:
                continue
            clip = orig[int(s["start"] * SR):int(end * SR)]
            runs = speech_runs(clip, SR)
            hole = sum(b - a for a, b in runs if b > s["dub"]["dur"]) if runs else 0
            picks.append((hole, s, nxt["start"] - s["start"] - 0.08, runs, clip,
                          str(data / "voices" / vid / v["file"]), v.get("text", ""), vid))
    picks.sort(key=lambda r: -r[0])
    picks = picks[:n]
    return picks


def slowdowns(data: Path, vids: list[str], ks: list[float], n: int, max_extra: float, out: Path) -> dict:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from dub_quality import utmos

    from vt.audiofx import trim_silence, trim_tail
    from vt.dub import speakable
    from vt.gpu import enable_cuda_dlls
    from vt.tts import TTSClient

    enable_cuda_dlls()
    picks = hard(data, vids, n)
    tts = TTSClient("omnivoice")
    folder = out / "slowdowns"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "texts.json").write_text(json.dumps([speakable(r[1]["translation"]) for r in picks], ensure_ascii=False),
                                       encoding="utf-8")
    files = {}
    holes = {}
    try:
        for i, (_, s, room, runs, clip, ref, ref_text, vid) in enumerate(picks):
            text = speakable(s["translation"])
            nat = tts.estimate([text], ref, ref_text, clean_ref="auto")[0]
            for k in [1.0] + ks:
                kw = {"duration": round(min(room, nat * k), 2)} if k > 1 else {"max_duration": round(room, 2),
                                                                                   "max_speedup": 1.0}
                y, sr, _ = tts.synth(text, ref=ref, ref_text=ref_text, lang="es", clean_ref="auto", **kw)
                y = trim_tail(trim_silence(y, sr, pad_s=0.03), sr)
                for tag, z in ((f"x{k}", y), (f"x{k}+follow", follow_pauses(y, sr, runs, room, max_extra)[0])):
                    p = folder / f"{i:02d}_{tag}.wav"
                    write_wav(p, z, sr)
                    files.setdefault(tag, []).append(p)
                    d = np.zeros(int(len(clip) / SR / FR) + 1, bool)
                    v = np.zeros_like(d)
                    mark(v, 0, runs)
                    mark(d, 0, speech_runs(z, sr))
                    h = holes.setdefault(tag, [0, 0])
                    h[0] += int((v & ~d).sum())
                    h[1] += int(v.sum())
    finally:
        tts.close()
    mos = utmos([p for ps in files.values() for p in ps])
    base = [mos.get(str(p)) for p in files["x1.0"]]
    res = {"sentences": len(picks)}
    for tag, ps in files.items():
        m = [mos.get(str(p)) for p in ps]
        ok = [(a, b) for a, b in zip(m, base) if a is not None and b is not None]
        res[tag] = {"utmos": round(float(np.mean([a for a, _ in ok])), 2) if ok else None,
                    "worse_0.1": round(sum(a < b - 0.1 for a, b in ok) / max(len(ok), 1), 2),
                    "sin_doblaje": round(holes[tag][0] / max(holes[tag][1], 1), 3)}
    return res


def listen(out: Path) -> dict:
    """Whisper escucha cada frase de --slowdowns: palabras mal dichas (WER) y palabras o sonidos de más al final, lo
    que pedirle al motor más tiempo producía antes (suspiros, pedazos de sílaba)."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from timed_dub import edits, tail, words

    from vt.asr import WhisperASR
    from vt.gpu import enable_cuda_dlls

    enable_cuda_dlls()
    folder = out / "slowdowns"
    texts = json.loads((folder / "texts.json").read_text(encoding="utf-8"))
    asr = WhisperASR("large-v3-turbo")
    res = {}
    for p in sorted(folder.glob("*.wav")):
        i, tag = p.stem.split("_", 1)
        if "+follow" in tag:
            continue
        y, sr = read_wav(p)
        t, extra, heard = tail(asr, resample(y, sr, SR), texts[int(i)])
        r = res.setdefault(tag, {"wer": [0, 0], "extra": 0, "tail_s": []})
        r["wer"][0] += edits(words(texts[int(i)]), words(heard))
        r["wer"][1] += len(words(texts[int(i)]))
        r["extra"] += extra
        r["tail_s"].append(t)
    return {k: {"wer": round(v["wer"][0] / max(v["wer"][1], 1), 3), "extra_at_end": v["extra"],
                "tail_median_s": round(st.median(v["tail_s"]), 2)} for k, v in sorted(res.items())}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--videos", nargs="+", required=True)
    ap.add_argument("--max-extra", type=float, default=1.0, help="segundos máximos agregados a cada pausa")
    ap.add_argument("--samples", type=int, default=6)
    ap.add_argument("--out", type=Path, default=Path("data/labs/follow_pauses"))
    ap.add_argument("--slowdowns", nargs="*", type=float, help="volver a sintetizar a estos ritmos (usa la gráfica)")
    ap.add_argument("--n", type=int, default=40, help="frases con más hueco que se vuelven a sintetizar")
    ap.add_argument("--listen", action="store_true", help="Whisper escucha lo que dejó --slowdowns")
    a = ap.parse_args()
    if a.listen:
        print(json.dumps(listen(a.out), ensure_ascii=False))
        return
    if a.slowdowns:
        print(json.dumps(slowdowns(a.data, a.videos, a.slowdowns, a.n, a.max_extra, a.out), ensure_ascii=False))
        return
    for vid in a.videos:
        print(json.dumps(run(a.data, vid, a.out, a.max_extra, a.samples), ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
