"""Client of the voice process (TTS with cloning).

Launches `vt/tts_worker.py` with the Python of the chosen engine's environment
(`.venvs/<engine>`) and asks it for synthesis over pipes. Thread-safe: one request
at a time (the engine uses the GPU).
"""

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

from . import i18n, modelusage
from .ipc import read_msg, write_msg

ROOT = Path(__file__).resolve().parent.parent
# voice engine environments: .venvs/ next to the code, or TRANSLAY_VENVS (the desktop app
# creates them in its user data folder)
VENVS = Path(os.environ.get("TRANSLAY_VENVS") or ROOT / ".venvs")

ENGINES = ("chatterbox", "voxcpm", "omnivoice")


def venv_python(engine: str) -> Path:
    exe = "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
    return VENVS / engine / exe


class TTSClient:
    """The voice process starts the first time it is needed (`onload`) and can
    be put to sleep: `offload()` moves the model to RAM; `offload(deep=True)` closes
    the process and frees the GPU completely."""

    def __init__(self, engine: str = "omnivoice", device: str = "cuda", log=None, lazy: bool = False):
        self.py = venv_python(engine)
        if not self.py.exists():
            raise FileNotFoundError(i18n.t("the voice engine environment doesn't exist: {path}", path=self.py))
        self.engine = engine
        self.device = device
        self.proc = None
        self.sr = None
        self.last: dict = {}
        self._lock = threading.RLock()
        self._log = log or (lambda s: print(s, file=sys.stderr, flush=True))
        if not lazy:
            self._start()

    def _start(self):
        env = dict(os.environ, TQDM_DISABLE="1", HF_HUB_DISABLE_SYMLINKS_WARNING="1",
                   PYTHONIOENCODING="utf-8")
        self.proc = subprocess.Popen(
            [str(self.py), "-u", str(ROOT / "vt" / "tts_worker.py"), "--engine", self.engine, "--device", self.device],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=str(ROOT), env=env,
        )
        threading.Thread(target=self._pump_stderr, args=(self.proc,), daemon=True).start()
        h, _ = read_msg(self.proc.stdout)  # waits for the model to load
        if not h.get("ok"):
            raise RuntimeError(i18n.t("the voice engine didn't load: {error}", error=h.get("error")))
        self.sr = h["sr"]

    def _alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _pump_stderr(self, proc):
        for line in proc.stderr:
            s = line.decode("utf-8", "replace").rstrip()
            if s and "Warning" not in s and "warn(" not in s and "NOTE: Redirects" not in s:
                self._log(f"[voice] {s}")

    def _call(self, header: dict, payload: bytes = b"", timeout: float = 300) -> tuple[dict, bytes]:
        """Request to the voice process. If it does not reply within `timeout` s (hung driver), it is closed:
        otherwise it would hold the GPU turn forever and nothing else would advance."""
        proc = self.proc
        write_msg(proc.stdin, header, payload)
        out: dict = {}

        def read():
            try:
                out["r"] = read_msg(proc.stdout)
            except Exception as e:  # noqa: BLE001 — re-raised below
                out["e"] = e

        th = threading.Thread(target=read, daemon=True)
        th.start()
        th.join(timeout)
        if th.is_alive():
            proc.kill()
            self.proc = None
            raise TimeoutError(i18n.t("the voice process didn't answer; it restarts on the next use"))
        if "e" in out:
            raise out["e"]
        return out["r"]

    # ---------------------------------------------------------------- sleep
    def onload(self):
        with self._lock:
            if not self._alive():
                self._start()
            else:
                h, _ = self._call({"op": "onload"})
                if not h.get("ok"):  # left half loaded: it is closed and the next use starts clean
                    self.close()
                    raise RuntimeError(i18n.t("the voice didn't load: {error}", error=h.get("error")))

    def offload(self, deep: bool = False):
        with self._lock:
            if not self._alive():
                return
            if deep:
                self.close()
            else:
                h, _ = self._call({"op": "offload"})
                if not h.get("ok"):  # it could not release the VRAM: the process is closed (which frees it for sure)
                    self.close()

    # --------------------------------------------------------------- synthesis
    def synth(self, text: str, ref: str | None = None, ref_text: str | None = None,
              lang: str = "es", **params) -> tuple[np.ndarray, int, float]:
        """Returns (audio float32, sr, GPU seconds)."""
        modelusage.mark(modelusage.VOICE_REPOS.get(self.engine, ""))
        with self._lock:
            if not self._alive():
                self._start()
            t = time.perf_counter()
            h, data = self._call({"op": "synth", "text": text, "ref": ref, "ref_text": ref_text,
                                  "lang": lang, "params": params})
            if not h.get("ok"):
                raise RuntimeError(h.get("error"))
            self.last = {k: v for k, v in h.items() if k not in ("ok", "sr")}  # e.g. "natural": s at its own pace
            return np.frombuffer(data, np.float32).copy(), h["sr"], time.perf_counter() - t

    def estimate(self, texts: list[str], ref: str | None = None, ref_text: str | None = None,
                 **params) -> list[float] | None:
        """Seconds the voice would take to say each text at its natural pace (without generating audio), or None if the
        engine cannot estimate it."""
        with self._lock:
            if not self._alive():
                self._start()
            h, _ = self._call({"op": "estimate", "texts": list(texts), "ref": ref, "ref_text": ref_text,
                               "params": params}, timeout=60)
            if not h.get("ok"):
                raise RuntimeError(h.get("error"))
            return h.get("seconds")

    def close(self):
        if not self._alive():
            return
        try:
            write_msg(self.proc.stdin, {"op": "quit"})
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()
        self.proc = None
