"""Background without the original voice: splits the audio of each dubbed video into dialogue and background (music +
effects), so the dubbed voice plays over the whole background instead of over the downloaded original (where the
English could still be heard).

When: when a video being dubbed finishes processing (Processor.on_done), if "Background without the original voice" is
on (Settings › Audio and subtitles), the server runs with voice and the computer has its environment (torch and demucs).
Up to MAX_S of audio per video (measured with ffprobe on the file, not with what the library says): a longer one keeps
the downloaded original. One at a time, in
its own thread, on the GPU if there is one (0.08 of real time, 575 MB) or on the CPU with half the threads.

What it leaves: <library>/audio/<video>/fondo.m4a (stereo AAC) and the video's `bg` field in the library
(/audio/<video>/fondo.m4a). The player plays it in sync with the video and mutes the original while
there is dubbing (web/js/dubaudio.js); export uses it instead of the downloaded original (vt/exporter.py).

The model (CDX23, MIT, 54 MB) is downloaded the first time from its release published on GitHub and verified with its
SHA-256 before use; the process (vt/separate_worker.py) reads it in torch's safe mode.
"""

import hashlib
import json
import queue
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

from . import diag, i18n
from .clean import FF_IN
from .tts import venv_python

MODEL_URL = "https://github.com/ZFTurbo/MVSEP-CDX23-Cinematic-Sound-Demixing/releases/download/v.1.0.0/97d170e1-dbb4db15.th"
MODEL_NAME = "97d170e1-dbb4db15.th"
MODEL_SHA256 = "dbb4db154df7e45a5cb72d1659c48937e757f6d6b0eef8ca4199e6e38f8d8f37"
MAX_S = 3 * 3600
MODEL_MAX_BYTES = 100 << 20  # the model weighs 54 MB: more than that is a wrong download
FILE = "fondo.m4a"  # its name on disk doesn't change: libraries already have it
ENGINE = "omnivoice"  # the voice engine's environment includes torch (and demucs, desktop/locks/voice.txt)
WORKER = Path(__file__).with_name("separate_worker.py")


def bg_url(vid: str) -> str:
    return f"/audio/{vid}/{FILE}"


class Separator:
    def __init__(self, data: Path, vaults, prefs, notify, media_of, library, enabled: bool = True):
        self.enabled = enabled  # the server runs with a voice engine (without voice there is no dubbing to put the background under)
        self.models = data / "models" / "separation"
        self.vaults, self.prefs, self.notify, self.media_of, self.library = vaults, prefs, notify, media_of, library
        self.q: "queue.Queue[str]" = queue.Queue()
        self.pending: set[str] = set()
        self.current: str | None = None
        self._ok: bool | None = None
        self._ok_at = 0.0
        threading.Thread(target=self._loop, name="separation", daemon=True).start()

    # ------------------------------------------------------------ when
    def available(self) -> bool:
        """Is there a voice environment with demucs? (found out once)"""
        if not self.enabled:
            return False
        if self._ok is None or (not self._ok and time.time() - self._ok_at > 600):  # it may have been installed later
            self._ok_at = time.time()
            py = venv_python(ENGINE)
            try:
                self._ok = py.exists() and subprocess.run([str(py), "-c", "import demucs"], capture_output=True,
                                                          timeout=60).returncode == 0
            except (OSError, subprocess.SubprocessError):
                self._ok = False
        return self._ok

    def wanted(self, vid: str) -> bool:
        v = self.library.data["videos"].get(vid) or {}
        vault = self.vaults.of(vid)
        if not self.prefs.values.get("bg_separate", True) or v.get("mode") == "transcribe" or not vault:
            return False
        return not (vault.root / "audio" / vid / FILE).exists()

    def request(self, vid: str):
        """A video finished (or was opened without a background): into the separation queue if needed."""
        if vid in self.pending or not self.enabled or not self.wanted(vid):
            return
        self.pending.add(vid)
        self.q.put(vid)  # whether the environment works is checked in the separation thread, not in the queue's

    # ------------------------------------------------------------ work
    def weights(self) -> Path:
        f = self.models / MODEL_NAME
        if f.exists() and _sha256(f) == MODEL_SHA256:
            return f
        self.models.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".part")
        try:
            got = 0
            with urllib.request.urlopen(MODEL_URL, timeout=60) as r, tmp.open("wb") as out:
                while chunk := r.read(1 << 20):
                    got += len(chunk)
                    if got > MODEL_MAX_BYTES:
                        raise RuntimeError(i18n.t("the separation model download is larger than expected"))
                    out.write(chunk)
            if _sha256(tmp) != MODEL_SHA256:
                raise RuntimeError(i18n.t("the downloaded separation model doesn't match its hash"))
            tmp.replace(f)
        finally:
            tmp.unlink(missing_ok=True)  # cut short, rejected or already moved: nothing is left half done
        return f

    def _loop(self):
        while True:
            vid = self.q.get()
            self.current = vid
            try:
                if self.wanted(vid) and self.available():
                    self.separate(vid)
            except Exception as e:  # noqa: BLE001  a video that fails does not hold back the others
                diag.error("separation", f"{vid}: {e}")
            finally:
                self.pending.discard(vid)
                self.current = None

    def separate(self, vid: str):
        vault = self.vaults.of(vid)
        src = self.media_of(vid)
        if not vault or not src or not Path(src).exists():
            return
        folder = vault.root / "audio" / vid
        folder.mkdir(parents=True, exist_ok=True)
        wav, out = folder / "background.tmp.wav", folder / FILE
        dur = _duration(src)  # from the file: whoever imports can set the one in the library
        if not dur or dur > MAX_S:
            print(f"[separation] {vid}: {dur / 3600:.1f} h, over {MAX_S // 3600} h: it keeps the original turned down", flush=True)
            return
        cmd = [str(venv_python(ENGINE)), "-u", str(WORKER), "--weights", str(self.weights()), "--input", str(src),
               "--out", str(wav)]
        t0 = time.time()
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=600 + dur * 3)
            if p.returncode != 0:
                raise RuntimeError((p.stderr or p.stdout).strip()[-300:])
            last = json.loads([x for x in p.stdout.splitlines() if x.startswith("{")][-1])
            tmp_out = out.with_suffix(".tmp.m4a")
            subprocess.run(["ffmpeg", "-y", "-v", "error", *FF_IN, "-i", str(wav), "-c:a", "aac", "-b:a", "128k", "-movflags",
                            "+faststart", str(tmp_out)], check=True, capture_output=True, timeout=600)
            tmp_out.replace(out)
        finally:
            wav.unlink(missing_ok=True)
        self.library.set_field(vid, bg=bg_url(vid))
        print(f"[separation] {vid}: background ready in {time.time() - t0:.0f} s ({last.get('device')})", flush=True)
        self.notify({"type": "library_changed"})


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _duration(p) -> float:
    try:
        r = subprocess.run(["ffprobe", *FF_IN, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)],
                           capture_output=True, text=True, timeout=60)
        return float(r.stdout.strip() or 0)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0.0
