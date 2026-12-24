"""Separates a video's audio into dialogue and background (music + effects). Runs in the voice engine's environment (torch);
vt/separation.py launches it, one at a time.

    python separate_worker.py --weights <97d170e1-dbb4db15.th> --input <video or audio> --out <background.wav> [--cpu]

Model: CDX23, HT-Demucs trained on Divide and Remaster (dialogue, effects, music), MIT
(github.com/ZFTurbo/MVSEP-CDX23-Cinematic-Sound-Demixing). Measured in tools/lab/dub_quality.py: it leaves the original
voice 17 to 41 dB lower than lowering the original's volume and keeps the background almost whole, at 0.08 of real
time on an RTX 4060 (575 MB of GPU memory).

Everything goes in 60 s stretches with a 2 s crossfade, end to end: the audio is read from ffmpeg one stretch at a time
and each finished stretch is written to the output ffmpeg, so memory stays bounded even if the video lasts hours. The
weights are read in torch's safe mode, allowing only the two classes the file brings. Prints one JSON line per stretch
({"progress": seconds}) and at the end {"done": true, "seconds": s, "device": "cuda"|"cpu"}.
"""

import argparse
import json
import subprocess
import sys
import time
from fractions import Fraction

import numpy as np
import torch

from clean import FF_IN  # vt/clean.py: this file runs alone, from its folder

SR = 44100
CHUNK_S = 60
CROSS_S = 2


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--weights", required=True)
    ap.add_argument("--input", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--cpu", action="store_true")
    a = ap.parse_args()
    from demucs.apply import apply_model
    from demucs.htdemucs import HTDemucs
    from demucs.states import load_model

    device = "cpu" if a.cpu or not torch.cuda.is_available() else "cuda"
    if device == "cpu":
        torch.set_num_threads(max(1, (torch.get_num_threads() or 2) // 2))  # half: the app stays responsive
    with torch.serialization.safe_globals([HTDemucs, Fraction]):
        model = load_model(a.weights).to(device).eval()
    dec = subprocess.Popen(["ffmpeg", "-v", "error", *FF_IN, "-i", a.input, "-vn", "-ac", "2", "-ar", str(SR), "-f", "f32le", "-"],
                           stdout=subprocess.PIPE)
    enc = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "f32le", "-ac", "2", "-ar", str(SR), "-i", "-", a.out],
                           stdin=subprocess.PIPE)
    step, cross = CHUNK_S * SR, CROSS_S * SR
    carry = np.zeros((2, 0), np.float32)  # the last 2 s of input of the previous stretch (crossfade context)
    tail = None  # the background of those 2 s according to the previous stretch: mixed with the next one's
    done_s, t0 = 0.0, time.perf_counter()

    def write(x):
        enc.stdin.write(np.ascontiguousarray(x.T, np.float32).tobytes())

    try:
        while True:
            raw = dec.stdout.read(step * 2 * 4)
            if not raw:
                break
            x = np.frombuffer(raw[: len(raw) // 8 * 8], np.float32).reshape(-1, 2).T
            inp = np.concatenate([carry, x], axis=1)
            with torch.no_grad():
                est = apply_model(model, torch.from_numpy(np.ascontiguousarray(inp))[None].to(device), shifts=1,
                                  overlap=0.5)[0].cpu().numpy()
            bg = est[0] + est[1]  # output: music, effects, dialogue
            k = carry.shape[1]
            if tail is not None and k:  # linear crossfade with what the previous stretch left
                w = np.linspace(0, 1, k, dtype=np.float32)
                bg[:, :k] = tail * (1 - w) + bg[:, :k] * w
            keep = min(cross, inp.shape[1])
            write(bg[:, : inp.shape[1] - keep])  # what is finished; the last 2 s wait for the next stretch
            tail, carry = bg[:, inp.shape[1] - keep:], inp[:, inp.shape[1] - keep:]
            done_s += x.shape[1] / SR
            print(json.dumps({"progress": round(done_s, 1)}), flush=True)
        if tail is not None:
            write(tail)
    finally:
        enc.stdin.close()
        enc.wait()
        dec.wait()
    if enc.returncode or dec.returncode:
        sys.exit("ffmpeg failed to read or write the audio")
    print(json.dumps({"done": True, "seconds": round(time.perf_counter() - t0, 1), "device": device}), flush=True)


if __name__ == "__main__":
    main()
