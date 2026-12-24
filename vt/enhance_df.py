"""Neural speech enhancement (DeepFilterNet3) to clean reference voices.

Runs inside the voice process (environment with torch). DeepFilterNet imports a
module that torchaudio ≥2.9 removed; it is replaced with a minimal one before importing.
"""

import sys
import types

import numpy as np


def _shim_torchaudio():
    if "torchaudio.backend.common" in sys.modules:
        return
    import torchaudio  # noqa: F401

    backend = types.ModuleType("torchaudio.backend")
    common = types.ModuleType("torchaudio.backend.common")

    class AudioMetaData:  # only used as a type annotation
        pass

    common.AudioMetaData = AudioMetaData
    backend.common = common
    sys.modules["torchaudio.backend"] = backend
    sys.modules["torchaudio.backend.common"] = common


class Enhancer:
    def __init__(self):
        _shim_torchaudio()
        from df.enhance import init_df

        self.model, self.state, _ = init_df(log_level="ERROR")
        self.sr = self.state.sr()

    def __call__(self, x: np.ndarray, sr: int, atten_db: float = 30.0) -> np.ndarray:
        import torch
        from df.enhance import enhance

        sys.path.insert(0, __file__.rsplit("vt", 1)[0])
        from vt.audiofx import resample

        y = resample(x, sr, self.sr)
        out = enhance(self.model, self.state, torch.from_numpy(y)[None], atten_lim_db=atten_db)
        return resample(out[0].numpy().astype(np.float32), self.sr, sr)
