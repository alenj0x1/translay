"""vt — Translay server: translates and dubs videos from English to Spanish.

Pipeline stages (each one replaceable on its own):

    audio → VAD → streaming recognition (Whisper) → translation (Opus-MT)
          → diarization (WeSpeaker) → cloned voice (OmniVoice, separate process)

Architecture: docs/src/content/docs/how-it-works/architecture.mdx
"""

__version__ = "1.20.0"
