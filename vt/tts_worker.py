"""Proceso de voz: corre en el entorno del motor (.venvs/<motor>), no en el del servidor.

Protocolo (vt/ipc.py) por stdin/stdout:
  → {"op":"synth","text","lang","ref","ref_text","params"}   ← {"ok","sr"} + float32
  → {"op":"quit"}
Al arrancar responde {"ok":true,"sr":<frecuencia>} cuando el modelo cargó.
"""

import argparse
import os
import sys
import traceback

# stdout queda reservado para las tramas; lo que impriman las librerías va a stderr
_OUT = os.fdopen(os.dup(sys.stdout.fileno()), "wb")
_IN = sys.stdin.buffer
sys.stdout = sys.stderr

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import numpy as np  # noqa: E402

from vt.ipc import read_msg, write_msg  # noqa: E402
from vt.langs import LANGS  # noqa: E402

LANG_NAMES = {c: l.tts for c, l in LANGS.items()}  # OmniVoice pide el nombre en inglés («Portuguese»)



def pick_duration(nat: float, p: dict) -> float | None:
    """Cuánto tiempo pedirle al motor (None: su ritmo natural). Si no cabe en max_duration, más rápido, pero no más de
    max_speedup (el resto lo comprime el servidor). Si le sobra tiempo y la persona habla más lento (speech: lo que
    dura la frase original), más pausado hasta max_slowdown, sin pasar de lo que ella habla ni del tope."""
    top = float(p["max_duration"])
    if nat <= 0:  # sin estimación: a su ritmo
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

        # autocast fp16: el modelo de lenguaje interno corre en fp32 por defecto
        with torch.autocast("cuda", dtype=torch.float16, enabled=p.get("fp16", True)):
            wav = self.model.generate(text, language_id=lang, **kw)
        return wav.squeeze(0).float().cpu().numpy()


class VoxCPM:
    def __init__(self, device):
        import soundfile as sf
        import torch
        import torchaudio

        # torchaudio ≥2.9 exige torchcodec (atado a versiones de FFmpeg); para leer
        # el WAV de referencia basta soundfile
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
        except Exception as e:  # sin realzador se clona la referencia tal cual
            print(f"DeepFilterNet no disponible: {e}", flush=True)
            self.enhancer = None

    def warm(self):
        """La primera clonación de voz tarda ~25–50 s cuando Whisper ya ocupa la GPU
        (medido; las siguientes ~2 s). Se paga aquí, al cargar, con una voz propia
        corta, y no en la primera frase del video."""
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
        """Limpia la referencia con DeepFilterNet si es ruidosa (SNR < 20 dB).

        Medido con tools/eval_tts.py: con ruido fuerte el parecido de voz del clon
        sube de 0.45 a 0.59 y el tono deja de desviarse; con referencias limpias no
        se toca (cualquier procesamiento le resta un poco de identidad)."""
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

            # OmniVoice crea la voz sin inference_mode: cada voz guardada arrastraba el grafo del codificador de audio
            # (cientos de MB por persona; con siete personas la voz llegaba a su tope de 4 GB y fallaba)
            with torch.inference_mode():
                self._prompts[key] = self.model.create_voice_clone_prompt(ref_audio=ref, ref_text=ref_text)
            while len(self._prompts) > 8:  # las referencias cambian de versión: solo las recientes
                self._prompts.pop(next(iter(self._prompts)))
        return self._prompts[key]

    def estimate(self, texts, ref, ref_text, p) -> list[float]:
        """Segundos que el motor usaría para cada texto a su ritmo natural, con esa voz (su propio estimador:
        el largo del texto respecto del de la referencia, por la duración de la referencia). Sin generar audio."""
        prompt = self._prompt(ref, ref_text, p.get("clean_ref", "auto")) if ref else None
        rate = self.model.audio_tokenizer.config.frame_rate
        ref_tokens = prompt.ref_audio_tokens.size(-1) if prompt is not None else None
        rt = prompt.ref_text if prompt is not None else None
        out = [self.model._estimate_target_tokens(t, rt, ref_tokens) / rate for t in texts]
        _trim_gpu_cache()  # crear la voz (y limpiar una referencia ruidosa) dejaba ~2,8 GB reservados sin usar
        return out

    def synth(self, text, lang, ref, ref_text, p):
        kw = dict(text=text, language=LANG_NAMES.get(lang, lang), num_step=p.get("num_step", 16),
                  guidance_scale=p.get("guidance_scale", 2.0))
        prompt = self._prompt(ref, ref_text, p.get("clean_ref", "auto")) if ref else None
        if prompt is not None:
            kw["voice_clone_prompt"] = prompt
        self.info = {}
        if p.get("duration"):  # duración fija (la política anterior; el laboratorio la compara)
            kw["duration"] = float(p["duration"])
        elif p.get("max_duration"):
            # a su ritmo natural; solo si no cabe en el tope se le pide ese tope (habla más rápido). Nunca se le
            # pide más de lo natural: estirar una frase corta la llenaba de suspiros y pedazos de sílaba al final
            nat = self.estimate([text], ref, ref_text, p)[0]
            self.info["natural"] = round(nat, 3)
            d = pick_duration(nat, p)
            if d is not None:
                kw["duration"] = d
        y = np.asarray(self.model.generate(**kw)[0], np.float32).reshape(-1)
        _trim_gpu_cache()
        return y


def _cap_gpu(device: str, share: float = 0.5):
    """La voz nunca toma más de la mitad de la tarjeta (4 GB en una de 8): si un día pidiera más, esa frase falla con
    un error en vez de que el driver desborde a la memoria compartida y Windows se quede sin gráfica (la PC congelada).
    Medido: 2,5 GB cargada, 2,7 GB al sintetizar."""
    import torch

    if str(device).startswith("cuda") and torch.cuda.is_available():
        torch.cuda.set_per_process_memory_fraction(share)


def _trim_gpu_cache(limit_gb: float = 2.5):
    """La GPU (8 GB) se comparte con Whisper y el traductor: si el caché de torch
    retiene de más tras una frase larga, se devuelve (si no, Windows desborda a
    memoria compartida y todo se vuelve decenas de veces más lento)."""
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
        if h.get("op") in ("offload", "onload"):  # reposo: modelo a la RAM y de vuelta
            try:
                import torch

                dev = "cpu" if h["op"] == "offload" else args.device
                main = getattr(eng, "model", None)
                if h["op"] == "offload" and not hasattr(main, "to"):
                    # motores sin .to (Chatterbox, VoxCPM): no se pueden pasar a la RAM; el cliente
                    # cierra el proceso, que es lo que de verdad libera la VRAM
                    write_msg(_OUT, {"ok": False, "error": "este motor no se puede mover a la RAM"})
                    continue
                for m in (main, getattr(getattr(eng, "enhancer", None), "model", None)):
                    if m is not None and hasattr(m, "to"):
                        m.to(dev)
                if dev == "cpu":
                    torch.cuda.empty_cache()
                elif hasattr(eng, "warm"):
                    eng.warm()  # de vuelta en la GPU: el primer uso vuelve a ser lento
                write_msg(_OUT, {"ok": True})
            except Exception as e:
                write_msg(_OUT, {"ok": False, "error": str(e)})
            continue
        if h.get("op") == "estimate":
            try:
                if not hasattr(eng, "estimate"):  # motores sin estimador propio: el servidor estima por su cuenta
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
