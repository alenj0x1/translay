"""¿Whisper sigue puntuando en conversaciones largas? Compara el prompt del streaming con y sin resguardo.

Whisper imita el estilo del prompt (lo último reconocido): si una vez omite la puntuación, lo siguiente sale también
sin puntos ni mayúsculas y las frases se cortan por largo (12 s) en vez de por oración. Este laboratorio pasa tramos
reales de la biblioteca por `StreamingTranscriber` como lo hace la cola (vt/processor.py) con cada variante y mide:
frases, duración mediana, % de más de 10 s, % que empiezan en minúscula, % que terminan en punto, y cuántas veces
aparecen términos del video (nombres que el título ayuda a escribir bien).

    python tools/lab/asr_punct.py --media C:/.../Yp_u1NpbkJg.m4a --from 240 --to 900 \
        --title "The Agent Cloud: Databricks' Bet on the Future of AI" --terms Databricks Matei Reynold "Latent Space" \\
        --seed C:/.../transcripts/yt_Yp_u1NpbkJg.json   # arranca con el contexto real (sin puntuación) de la biblioteca
"""
import argparse
import json
import re
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vt.asr import WhisperASR  # noqa: E402
from vt.streaming import Config, Segment, StreamingTranscriber  # noqa: E402

SR = 16000
VARIANTS = {"base": dict(prompt_guard=False, prompt_hint=False), "guard": dict(prompt_guard=True, prompt_hint=False),
            "guard+title": dict(prompt_guard=True, prompt_hint=True)}


def decode(path: str, a: float, b: float) -> np.ndarray:
    import av

    out = []
    with av.open(path) as c:
        res = av.AudioResampler(format="s16", layout="mono", rate=SR)
        for frame in c.decode(audio=0):
            if frame.time is not None and frame.time > b + 1:
                break
            for f in res.resample(frame):
                out.append(f.to_ndarray().reshape(-1))
    x = np.concatenate(out).astype(np.float32) / 32768.0
    return x[int(a * SR):int(b * SR)]


def seed_text(transcript: Path, t0: float) -> str:
    """Lo que la cola ya había reconocido antes de t0: reproduce el contexto (quizá sin puntuación) de la corrida real."""
    segs = json.loads(transcript.read_text(encoding="utf-8"))["segments"]
    return " ".join(s["text"] for s in segs if s["end"] <= t0)[-1000:]


def run(asr, audio: np.ndarray, t0: float, cfg: Config, title: str, lang: str, seed: str = "") -> list[Segment]:
    st = StreamingTranscriber(asr, cfg=cfg, language=lang, hint=title)
    st.context = seed
    step, segs = int(0.5 * SR), []
    for i in range(0, len(audio), step):
        st.feed(t0 + i / SR, audio[i:i + step])
        if st.ready():
            segs += [e for e in st.step() if isinstance(e, Segment)]
    segs += [e for e in st.flush() if isinstance(e, Segment)]
    return segs


def stats(segs: list[Segment], terms: list[str]) -> dict:
    d = np.array([s.end - s.start for s in segs]) if segs else np.zeros(1)
    text = " ".join(s.text for s in segs)
    return {"sentences": len(segs), "dur_median": round(float(np.median(d)), 1), "over_10s": round(float((d > 10).mean()), 3),
            "lowercase_start": round(float(np.mean([s.text[:1].islower() for s in segs])) if segs else 0, 3),
            "ends_punct": round(float(np.mean([bool(re.search(r"[.!?…]['\")]*$", s.text)) for s in segs])) if segs else 0, 3),
            "terms": {t: len(re.findall(re.escape(t), text, re.I)) for t in terms}}


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--media", required=True)
    ap.add_argument("--from", dest="a", type=float, default=0)
    ap.add_argument("--to", dest="b", type=float, default=600)
    ap.add_argument("--title", default="")
    ap.add_argument("--terms", nargs="*", default=[])
    ap.add_argument("--lang", default="en")
    ap.add_argument("--seed", type=Path, help="transcripción de la biblioteca: arranca con su texto previo como contexto")
    ap.add_argument("--variants", nargs="*", default=list(VARIANTS))
    ap.add_argument("--out", type=Path, default=Path("data/labs/asr_punct"))
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    audio = decode(a.media, a.a, a.b)
    asr = WhisperASR("large-v3-turbo", language=a.lang)
    asr.warmup()
    a.out.mkdir(parents=True, exist_ok=True)
    name = Path(a.media).stem + f"_{int(a.a)}" + ("_seed" if a.seed else "")
    seed = seed_text(a.seed, a.a) if a.seed else ""
    if seed:
        print(f"contexto inicial: …{seed[-200:]}", flush=True)
    for v in a.variants:
        t = time.time()
        segs = run(asr, audio, a.a, Config(**VARIANTS[v]), a.title, a.lang, seed)
        r = stats(segs, a.terms)
        print(f"{name} {v}: {json.dumps(r, ensure_ascii=False)} · {time.time() - t:.0f} s", flush=True)
        (a.out / f"{name}_{v}.txt").write_text("\n".join(f"[{s.start:7.1f}] {s.text}" for s in segs), encoding="utf-8")


if __name__ == "__main__":
    main()
