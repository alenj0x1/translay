"""Speech recognition engine (ASR).

Wraps Whisper (weights converted to CTranslate2) behind a minimal
interface: float32 16 kHz audio → list of words with timestamps. Streaming,
segmentation and sync with the video live in `vt.streaming`.
"""

from dataclasses import dataclass

import numpy as np

from . import i18n, modelusage
from .gpu import enable_cuda_dlls

MODELS = {
    "large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
    "large-v3": "Systran/faster-whisper-large-v3",
    "medium.en": "Systran/faster-whisper-medium.en",
    "small.en": "Systran/faster-whisper-small.en",
    "small": "Systran/faster-whisper-small",
    "base.en": "Systran/faster-whisper-base.en",
}


@dataclass
class Word:
    start: float
    end: float
    text: str  # includes the leading space and punctuation, exactly as Whisper emits it
    prob: float = 1.0

    def shifted(self, dt: float) -> "Word":
        return Word(self.start + dt, self.end + dt, self.text, self.prob)


class WhisperASR:
    def __init__(self, model="large-v3-turbo", device="cuda",
                 compute_type="float16", beam_size=5, language="en"):
        enable_cuda_dlls()
        from faster_whisper import WhisperModel

        self.name = model
        self.device = device
        self.language = language
        self.beam_size = beam_size
        self.model = WhisperModel(MODELS.get(model, model), device=device,
                                  compute_type=compute_type)

    # idle: the weights move to RAM and come back in ~1 s (see vt/resources.py)
    def load(self):
        if not self.model.model.model_is_loaded:
            self.model.model.load_model()

    def unload(self):
        if self.model.model.model_is_loaded:
            self.model.model.unload_model(to_cpu=True)

    def warmup(self):
        self.transcribe(np.zeros(16000, np.float32))

    def detect(self, audio: np.ndarray) -> tuple[str, float]:
        """Spoken language (Whisper code) and its probability, using up to 30 s of audio.
        Measured in tools/lab/langs_asr.py: ~250 ms with large-v3-turbo."""
        if self.name.endswith(".en"):
            return "en", 1.0
        code, prob, _ = self.model.detect_language(audio)
        return code, float(prob)

    def detect_probs(self, audio: np.ndarray) -> dict[str, float]:
        """Probability of each language (Whisper code) in up to 30 s of audio."""
        if self.name.endswith(".en"):
            return {"en": 1.0}
        _, _, probs = self.model.detect_language(audio)
        return {code: float(p) for code, p in probs}

    def transcribe(self, audio: np.ndarray, prompt: str | None = None, language: str | None = None) -> list[Word]:
        """language: the video's (by default, the engine's)."""
        modelusage.mark(MODELS.get(self.name, self.name))
        language = language or self.language
        if language != "en" and self.name.endswith(".en"):
            raise ValueError(i18n.t("the {name} model only recognizes English: use another performance profile", name=self.name))
        segments, _ = self.model.transcribe(
            audio,
            language=language,
            beam_size=self.beam_size,
            word_timestamps=True,
            condition_on_previous_text=False,
            initial_prompt=prompt or None,
            temperature=0.0,
            vad_filter=False,
        )
        words: list[Word] = []
        for s in segments:
            # typical hallucination discards
            if s.no_speech_prob > 0.6 and s.avg_logprob < -1.0:
                continue
            if s.compression_ratio > 2.4:
                continue
            for w in s.words or []:
                words.append(Word(w.start, w.end, w.word, w.probability))
        return words
