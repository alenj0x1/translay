"""Voice process: runs in the engine's environment (.venvs/<engine>), not in the server's.

Protocol (vt/ipc.py) over stdin/stdout:
  → {"op":"synth","text","lang","ref","ref_text","params"}   ← {"ok","sr"} + float32
  → {"op":"quit"}
On startup it answers {"ok":true,"sr":<sample rate>} when the model has loaded.
"""

import argparse
import os
import sys
import traceback

# stdout is reserved for the frames; whatever the libraries print goes to stderr
_OUT = os.fdopen(os.dup(sys.stdout.fileno()), "wb")
_IN = sys.stdin.buffer
sys.stdout = sys.stderr

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import numpy as np  # noqa: E402

from vt.ipc import read_msg, write_msg  # noqa: E402
from vt.langs import LANGS  # noqa: E402

LANG_NAMES = {c: l.tts for c, l in LANGS.items()}  # OmniVoice asks for the name in English («Portuguese»)



def pick_duration(nat: float, p: dict) -> float | None:
    """How much time to ask the engine for (None: its natural pace). If it doesn't fit in max_duration, faster, but no
    more than max_speedup (the server compresses the rest). If there is time to spare and the person speaks more slowly
    (speech: how long the original sentence lasts), more unhurried up to max_slowdown, without exceeding how long they
    speak or the cap."""
    top = float(p["max_duration"])
    if nat <= 0:  # no estimate: at its own pace
        return None
    if nat > top:
        return max(top, nat / float(p.get("max_speedup") or 1e9))
    room = min(top, float(p.get("speech") or top))
    if p.get("max_slowdown") and nat * 1.05 < room:
        return min(room, nat * float(p["max_slowdown"]))
    return None

class Chatterbox:
    def __init__(self, device):
        from chatterbox.mtl_tts import ChatterboxMultilingualTTS
        import torch

        self.model = ChatterboxMultilingualTTS.from_pretrained(device=torch.device(device))
        self.sr = self.model.sr
        self._ref = None

    def synth(self, text, lang, ref, ref_text, p):
        kw = dict(exaggeration=p.get("exaggeration", 0.5), cfg_weight=p.get("cfg_weight", 0.5),
                  temperature=p.get("temperature", 0.8))
        if ref and ref != self._ref:
            kw["audio_prompt_path"] = ref
            self._ref = ref
        import torch

        # fp16 autocast: the internal language model runs in fp32 by default
        with torch.autocast("cuda", dtype=torch.float16, enabled=p.get("fp16", True)):
            wav = self.model.generate(text, language_id=lang, **kw)
        return wav.squeeze(0).float().cpu().numpy()


class VoxCPM:
    def __init__(self, device):
        import soundfile as sf
        import torch
        import torchaudio

        # torchaudio ≥2.9 requires torchcodec (tied to FFmpeg versions); to read
        # the reference WAV, soundfile is enough
        def _load(path, *a, **k):
            x, sr = sf.read(str(path), dtype="float32", always_2d=True)
            return torch.from_numpy(x.T.copy()), sr

        torchaudio.load = _load
        from voxcpm import VoxCPM as V

        self.model = V.from_pretrained("openbmb/VoxCPM2", load_denoiser=False)
        self.sr = self.model.tts_model.sample_rate

    def synth(self, text, lang, ref, ref_text, p):
        kw = dict(text=text, cfg_value=p.get("cfg_value", 2.0),
                  inference_timesteps=p.get("timesteps", 10))
        if ref and ref_text:
            kw.update(prompt_wav_path=ref, prompt_text=ref_text)
        return np.asarray(self.model.generate(**kw), np.float32)


class OmniVoice:
    def __init__(self, device):
        import torch
        from omnivoice import OmniVoice as O

        _cap_gpu(device)
        self.model = O.from_pretrained("k2-fsa/OmniVoice", device_map=device, dtype=torch.float16)
        self.sr = self.model.sampling_rate
        self._prompts = {}
        self._clean = {}
        self._warm_ref = None
        try:
            from vt.enhance_df import Enhancer

            self.enhancer = Enhancer()
        except Exception as e:  # without an enhancer the reference is cloned as is
            print(f"DeepFilterNet is not available: {e}", flush=True)
            self.enhancer = None

    def warm(self):
        """The first voice cloning takes ~25–50 s when Whisper already occupies the GPU
        (measured; the following ones ~2 s). It is paid here, on load, with a short
        voice of our own, and not on the video's first sentence."""
        import tempfile

        from vt.audiofx import write_wav

        y = np.asarray(self.model.generate(text="Hola, esto es una prueba de voz.", language="Spanish",
                                           num_step=16)[0], np.float32).reshape(-1)
        if self._warm_ref is None:
            self._warm_ref = os.path.join(tempfile.gettempdir(), "vt_warm_ref.wav")
        write_wav(self._warm_ref, y, self.sr)
        prompt = self.model.create_voice_clone_prompt(ref_audio=self._warm_ref,
                                                      ref_text="Hola, esto es una prueba de voz.")
        self.model.generate(text="Listo.", language="Spanish", num_step=16, voice_clone_prompt=prompt)
        _trim_gpu_cache(0)

    def _clean_ref(self, ref: str, mode) -> str:
        """Cleans the reference with DeepFilterNet if it is noisy (SNR < 20 dB).

        Measured with tools/eval_tts.py: with strong noise the clone's voice similarity
        goes up from 0.45 to 0.59 and the tone stops drifting; clean references are left
        untouched (any processing takes away a bit of identity)."""
        if not mode or self.enhancer is None:
            return ref
        key = (ref, os.path.getmtime(ref))
        if key not in self._clean:
            from vt.audiofx import read_wav, snr_estimate, write_wav

            x, sr = read_wav(ref)
            if mode == "always" or snr_estimate(x, sr) < 20:
                out = ref[:-4] + "_df.wav"
                write_wav(out, self.enhancer(x, sr), sr)
                self._clean[key] = out
            else:
                self._clean[key] = ref
        return self._clean[key]

    def _prompt(self, ref, ref_text, clean):
        ref = self._clean_ref(ref, clean)
        key = (ref, os.path.getmtime(ref))
        if key not in self._prompts:
            import torch

            # OmniVoice creates the voice without inference_mode: each saved voice dragged along the audio encoder graph
            # (hundreds of MB per person; with seven people the voice reached its 4 GB cap and failed)
            with torch.inference_mode():
                self._prompts[key] = self.model.create_voice_clone_prompt(ref_audio=ref, ref_text=ref_text)
            while len(self._prompts) > 8:  # references change version: only the recent ones
                self._prompts.pop(next(iter(self._prompts)))
        return self._prompts[key]

    def estimate(self, texts, ref, ref_text, p) -> list[float]:
        """Seconds the engine would use for each text at its natural pace, with that voice (its own estimator:
        the text length relative to the reference's, times the reference duration). Without generating audio."""
        prompt = self._prompt(ref, ref_text, p.get("clean_ref", "auto")) if ref else None
        rate = self.model.audio_tokenizer.config.frame_rate
        ref_tokens = prompt.ref_audio_tokens.size(-1) if prompt is not None else None
        rt = prompt.ref_text if prompt is not None else None
        out = [self.model._estimate_target_tokens(t, rt, ref_tokens) / rate for t in texts]
        _trim_gpu_cache()  # creating the voice (and cleaning a noisy reference) left ~2.8 GB reserved and unused
        return out

    def synth(self, text, lang, ref, ref_text, p):
        kw = dict(text=text, language=LANG_NAMES.get(lang, lang), num_step=p.get("num_step", 16),
                  guidance_scale=p.get("guidance_scale", 2.0))
        prompt = self._prompt(ref, ref_text, p.get("clean_ref", "auto")) if ref else None
        if prompt is not None:
            kw["voice_clone_prompt"] = prompt
        self.info = {}
        if p.get("duration"):  # fixed duration (the previous policy; the lab compares it)
            kw["duration"] = float(p["duration"])
        elif p.get("max_duration"):
            # at its natural pace; only if it doesn't fit under the cap is that cap requested (speaks faster). It is
            # never asked for more than natural: stretching a short sentence filled it with sighs and syllable bits at the end
            nat = self.estimate([text], ref, ref_text, p)[0]
            self.info["natural"] = round(nat, 3)
            d = pick_duration(nat, p)
            if d is not None:
                kw["duration"] = d
        y = np.asarray(self.model.generate(**kw)[0], np.float32).reshape(-1)
        _trim_gpu_cache()
        return y


def _cap_gpu(device: str, share: float = 0.5):
    """The voice never takes more than half the card (4 GB on an 8 one): if one day it asked for more, that sentence
    fails with an error instead of the driver spilling into shared memory and Windows being left without graphics
    (the PC frozen). Measured: 2.5 GB loaded, 2.7 GB when synthesizing."""
    import torch

    if str(device).startswith("cuda") and torch.cuda.is_available():
        torch.cuda.set_per_process_memory_fraction(share)


def _trim_gpu_cache(limit_gb: float = 2.5):
    """The GPU (8 GB) is shared with Whisper and the translator: if the torch cache
    holds on to too much after a long sentence, it is returned (otherwise Windows spills into
    shared memory and everything becomes tens of times slower)."""
    import torch

    if torch.cuda.is_available() and torch.cuda.memory_reserved() > limit_gb * 2 ** 30:
        torch.cuda.empty_cache()


ENGINES = {"chatterbox": Chatterbox, "voxcpm": VoxCPM, "omnivoice": OmniVoice}


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--engine", required=True)
    a.add_argument("--device", default="cuda")
    args = a.parse_args()
    try:
        eng = ENGINES[args.engine](args.device)
        if hasattr(eng, "warm"):
            eng.warm()
        write_msg(_OUT, {"ok": True, "sr": int(eng.sr)})
    except Exception as e:
        traceback.print_exc()
        write_msg(_OUT, {"ok": False, "error": f"{type(e).__name__}: {e}"})
        return
    while True:
        try:
            h, _ = read_msg(_IN)
        except EOFError:
            return
        if h.get("op") == "quit":
            return
        if h.get("op") in ("offload", "onload"):  # idle: model to RAM and back
            try:
                import torch

                dev = "cpu" if h["op"] == "offload" else args.device
                main = getattr(eng, "model", None)
                if h["op"] == "offload" and not hasattr(main, "to"):
                    # engines without .to (Chatterbox, VoxCPM): they can't be moved to RAM; the client
                    # closes the process, which is what really frees the VRAM
                    write_msg(_OUT, {"ok": False, "error": "this engine cannot be moved to RAM"})
                    continue
                for m in (main, getattr(getattr(eng, "enhancer", None), "model", None)):
                    if m is not None and hasattr(m, "to"):
                        m.to(dev)
                if dev == "cpu":
                    torch.cuda.empty_cache()
                elif hasattr(eng, "warm"):
                    eng.warm()  # back on the GPU: the first use is slow again
                write_msg(_OUT, {"ok": True})
            except Exception as e:
                write_msg(_OUT, {"ok": False, "error": str(e)})
            continue
        if h.get("op") == "estimate":
            try:
                if not hasattr(eng, "estimate"):  # engines without their own estimator: the server estimates on its own
                    write_msg(_OUT, {"ok": True, "seconds": None})
                else:
                    secs = eng.estimate(h["texts"], h.get("ref"), h.get("ref_text"), h.get("params") or {})
                    write_msg(_OUT, {"ok": True, "seconds": [round(float(s), 3) for s in secs]})
            except Exception as e:
                traceback.print_exc()
                write_msg(_OUT, {"ok": False, "error": f"{type(e).__name__}: {e}"})
            continue
        try:
            eng.info = {}
            y = eng.synth(h["text"], h.get("lang", "es"), h.get("ref"), h.get("ref_text"), h.get("params") or {})
            write_msg(_OUT, {"ok": True, "sr": int(eng.sr), **(getattr(eng, "info", None) or {})},
                      np.asarray(y, np.float32).tobytes())
        except Exception as e:
            traceback.print_exc()
            write_msg(_OUT, {"ok": False, "error": f"{type(e).__name__}: {e}"})


if __name__ == "__main__":
    main()
