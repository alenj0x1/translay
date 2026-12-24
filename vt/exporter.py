"""Export: translated video or audio (and the original) of one or several videos.

Types («es_» is the old name: today, the language translated into, vt/langs.py › target)
  es_video    MP4 with the translated voice (main track), the original as a second
              track and subtitles translated and in the original language (enabled in the player)
  es_audio    M4A, MP3 or Opus with the translated voice
  orig_video  the original video
  orig_audio  the original audio, M4A, MP3 or Opus
  srt_es · srt_orig · txt   translated subtitles, subtitles in the original language and bilingual
                            transcript (with the time, the person and the comments)
  txt_es · txt_orig         only the text, in paragraphs: translated or in the original language
  summary                   the video's summary (what it was about and its important points, vt/summarize.py);
                            if it doesn't have one yet, it is made before exporting

Quality: the audio in «high», «medium» or «low» (AUDIO_CODEC: fewer kbps and, the light one,
in mono, which is enough for a voice); the video «original» (no re-encoding) or lowered to 480p
or 360p with H.264 (VIDEO_HEIGHT: takes longer, uses the CPU). The original audio in «high» and in
its same format is delivered as is.

Destination: without `dest`, the result stays in data/exports/<id>/ and the browser downloads it
(it is deleted when removed from the list or after 24 h). With `dest` (a folder on this computer,
e.g. on another disk) everything is built in `dest/.translay-exporting-<id>/` and the result is
moved there: it doesn't go through the data disk nor leave a second copy. Several files go
loose in a folder with the same subfolders as the .zip (_Folder), not in a .zip.
A single file with `filename` (the one chosen in «Save as») is saved under that name.
What is saved to a folder stays in the list with its path (data/exports.json, the last
HISTORY), also after restarting, as long as the file is still there.

A video that is only transcribed has no translation or voice: its translated types are
omitted (if nothing is left, the video goes to «skipped.txt»).

The Spanish mix is the same one heard in the view: each dubbed sentence
at its moment (or right after the previous one and somewhat faster, if that one overran its
time: voice_clips) and the original under the voice (level from Settings). Where there is no
voice, the original stays at normal volume. It is built in blocks (a long video doesn't
go through memory whole) with ffmpeg on the CPU: it doesn't use the GPU.

What is translated waits for the dubbing to finish (the video enters the queue if
needed). A single file is delivered as is; several, in a .zip, loose
or in folders like the library groups (`layout`). If one
video of a batch can't be exported (e.g. it is no longer on YouTube and has no
copy on the computer), it is skipped and the rest continues; the .zip carries «skipped.txt».
"""

import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
import wave
import zipfile
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

import numpy as np

from . import clean, events, i18n, jsonio, langs, values
from .clean import FF_IN, FF_SRT
from .audiofx import read_wav, resample, time_stretch
from . import diag, separation

SR = 48000
# conversions at once (ffmpeg uses one core per audio); leaves half the computer free
WORKERS = max(1, min(6, (os.cpu_count() or 2) // 2))
BLOCK = SR * 10
DUCK_LEVELS = {"silence": 0.0, "low": 0.14, "medium": 0.3}
CATCH_UP = 1.08  # voice speed while running behind, and from how much delay (s): the same as the player
LATE_S = 0.1
# beyond SLIP_S the player goes back to the video and skips what already passed; the file loses no sentence, so
# it speeds up more, without going past what a voice that doesn't fit is already compressed (Dubber.max_rate)
SLIP_S, HURRY = 5.0, 1.25
# text: subtitles (SRT) and bilingual transcript with comments (TXT); they don't need the dubbing
TEXT_KINDS = ("srt_es", "srt_orig", "txt", "txt_es", "txt_orig", "summary")
TRANSLATED = ("es_video", "es_audio", "srt_es", "txt_es")  # they need translation (and voice)
SAME_IN_TARGET = ("srt_es", "txt_es")  # of a video already in the target language: the same text as the original
ALIASES = {"srt_en": "srt_orig"}  # name from before languages (the API still accepts it)
KINDS = {"es_video": ("Dubbed video", "mp4"), "es_audio": ("Dubbed audio", "m4a"),
         "srt_es": ("Translated subtitles", "srt"), "srt_orig": ("Original subtitles", "srt"),
         "txt": ("Transcript with its translation", "txt"), "txt_es": ("Translated text", "txt"),
         "txt_orig": ("Original text", "txt"), "summary": ("Summary", "txt"),
         "orig_video": ("Original video", "mp4"), "orig_audio": ("Original audio", "m4a")}
# format → quality → (codec, kbps, channels); one MB per hour ≈ kbps × 0.45
AUDIO_CODEC = {"m4a": {"high": ("aac", 160, 2), "medium": ("aac", 96, 2), "low": ("aac", 64, 1)},
               "mp3": {"high": ("libmp3lame", 192, 2), "medium": ("libmp3lame", 128, 2), "low": ("libmp3lame", 64, 1)},
               "opus": {"high": ("libopus", 128, 2), "medium": ("libopus", 64, 2), "low": ("libopus", 32, 1)}}
AUDIO_FORMATS = tuple(AUDIO_CODEC)


def kind_label(kind: str) -> tuple[str, str]:
    """(name, extension) of an export type, with the language translated into («text in Portuguese»)."""
    ext = KINDS[kind][1]
    lang = langs.name(langs.target(), langs.ui())
    labels = {
        "es_video": lang, "es_audio": lang,
        "srt_es": i18n.t("{language} subtitles", language=lang), "srt_orig": i18n.t("original subtitles"),
        "txt": i18n.t("transcript"), "txt_es": i18n.t("{language} text", language=lang),
        "txt_orig": i18n.t("original text"), "summary": i18n.t("summary"),
        "orig_video": i18n.t("original"), "orig_audio": i18n.t("original audio")}
    return labels[kind], ext
QUALITIES = ("high", "medium", "low")
ORIG_TRACK_KBPS = {"high": 128, "medium": 96, "low": 64}  # the original as the MP4's second track
VIDEO_HEIGHT = {"original": 0, "480p": 480, "360p": 360}
SWEEP_AGE = 86400  # what was exported for download is deleted after 24 h (if it wasn't removed from the list before)
HISTORY = 100  # exports saved to a folder that are remembered with their path


def audio_args(fmt: str, quality: str = "high") -> list[str]:
    codec, kbps, ch = AUDIO_CODEC[fmt][quality]
    return ["-c:a", codec, "-b:a", f"{kbps}k", *(["-ac", "1"] if ch == 1 else [])]
# .zip folders, like the library groups: none, one per channel, per own collection
# or per playlist (the first one the video has; not categories, a video usually has several)
# and «folder»: everything in a single folder (what is exported from a channel, collection or playlist)
LAYOUTS = ("flat", "channel", "collection", "playlist", "folder")


def reason(e: Exception) -> str:
    """The reason in the app's words, not the raw yt-dlp or ffmpeg text."""
    text = str(e)
    if "removed by the uploader" in text or "Video unavailable" in text or "Private video" in text:
        return i18n.t("it’s no longer available on YouTube and has no copy on this computer")
    if isinstance(e, subprocess.CalledProcessError):
        return i18n.t("ffmpeg couldn’t convert the file")
    return re.sub(r"^ERROR:\s*(\[\w+\]\s*)?", "", text)[:200]


def safe_name(text: str) -> str:
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", text or "video")
    return re.sub(r"\s+", " ", text).strip(" .")[:110] or "video"


def safe_file(name: str) -> str:
    """Like safe_name, but trims only the name and keeps the extension."""
    stem, dot, ext = name.rpartition(".")
    if not dot or not 1 <= len(ext) <= 5:
        return safe_name(name)
    return f"{safe_name(stem)}.{safe_name(ext)}"


class _Folder:
    """Like the .zip, but a folder: each file is moved into place (or copied, if it is the library's
    original)."""

    def __init__(self, root: Path, work: Path):
        self.root, self.work = root, work
        root.mkdir(parents=True, exist_ok=True)

    def write(self, f: Path, arc: str):
        dst = self.root / arc
        dst.parent.mkdir(parents=True, exist_ok=True)
        if f.is_relative_to(self.work):
            os.replace(f, dst)
        else:
            shutil.copy2(f, dst)

    def close(self):
        pass


def video_args(height: int, burn: str | None = None) -> list[str]:
    """Re-encoded H.264; with height, at most that height (a shorter video stays as it is). burn: ASS
    subtitles (name in the working folder) burned into the image before shrinking it: the on-screen text."""
    vf = ([f"subtitles={burn}"] if burn else []) + ([f"scale=-2:'min({height},ih)'"] if height else [])
    return [*(["-vf", ",".join(vf)] if vf else []), "-c:v", "libx264", "-preset", "veryfast",
            "-crf", "23" if height else "21", "-pix_fmt", "yuv420p"]


def unique_path(p: Path) -> Path:
    """p, or «name (2).ext», «name (3).ext»… if there is already a file with that name."""
    n = 2
    out = p
    while out.exists():
        out, n = p.with_name(f"{p.stem} ({n}){p.suffix}"), n + 1
    return out


def dir_size(p: Path) -> int:
    if p.is_file():
        return p.stat().st_size
    total = 0
    for root, _, files in os.walk(p):
        for f in files:
            try:
                total += os.stat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


def srt(segments: list[dict], key: str) -> str:
    def ts(t):
        ms = int(round(t * 1000))
        return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"

    out, n = [], 0
    for s in segments:
        text = (s.get(key) or "").strip()
        if text:
            n += 1
            out.append(f"{n}\n{ts(s['start'])} --> {ts(max(s['end'], s['start'] + 0.5))}\n{text}\n")
    return "\n".join(out)


def plain_text(title: str, segments: list[dict], key: str, gap: float = 2.0) -> str:
    """Only the text, in paragraphs: a new one after a long pause or when the person changes."""
    paras, cur, last = [], [], None
    for s in segments:
        text = (s.get(key) or "").strip()
        if not text:
            continue
        if cur and last and (s["start"] - last["end"] > gap or s.get("speaker") != last.get("speaker")):
            paras.append(" ".join(cur))
            cur = []
        cur.append(text)
        last = s
    if cur:
        paras.append(" ".join(cur))
    return "\n\n".join([title, *paras]) + "\n"


WAV_RATES = {8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000, 88200, 96000, 192000}


def _voice_of(s: dict, dub_dir: Path, until: float) -> np.ndarray | None:
    """A sentence's voice, or None if it has none, can't be read or its time isn't the video's: a damaged sentence
    doesn't leave the video unexported."""
    f = jsonio.inside(dub_dir, (s.get("dub") or {}).get("file"))
    start = jsonio.seconds(s.get("start"))
    if not f or not f.exists() or start is None or start > until:
        return None
    try:
        x, sr = read_wav(f)
        if sr not in WAV_RATES:  # a damaged header: resampling from 47999 Hz to 48000 would ask for tens of GB
            raise ValueError(f"{sr} Hz")
    except (OSError, EOFError, ValueError, ArithmeticError, wave.Error) as e:
        diag.error("export.voice", f"{f.name}: {type(e).__name__} {e}")
        return None
    if x.ndim > 1:
        x = x.mean(axis=1)
    return resample(x.astype(np.float32), sr, SR) if sr != SR else x


def voice_clips(segments: list[dict], dub_dir: Path, until: float = 1e6) -> list[tuple[int, np.ndarray]]:
    """Each sentence's voice and the sample where it starts: at its moment, or whole after the previous one if that
    one overran its time. While there is delay each sentence goes CATCH_UP faster, without changing the pitch, as in
    the player (web/js/dubaudio.js): without that, the delay of a fast exchange lasted until the next long pause.
    until: how long the video is (a sentence that starts later is not part of it)."""
    clips, prev_end = [], 0
    for s in sorted(segments, key=lambda x: jsonio.seconds(x.get("start")) or 0.0):
        x = _voice_of(s, dub_dir, until)
        if x is None:
            continue
        start = int(jsonio.seconds(s["start"]) * SR)
        a = max(start, prev_end)  # without stepping on the previous sentence
        if a - start > LATE_S * SR:
            x = time_stretch(x, SR, HURRY if a - start > SLIP_S * SR else CATCH_UP)
        clips.append((a, x.astype(np.float32)))
        prev_end = a + len(x)
    return clips


class Exporter:
    def __init__(self, root: Path, store, library, processor, youtube, prefs, notify, vaults=None, summaries=None):
        self.root = root
        self.summaries = summaries  # the summary queue (vt/summaries.py): the summary is made if missing
        self.vaults = vaults
        self.dir = root / "exports"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.store, self.library, self.processor = store, library, processor
        self.youtube, self.prefs, self.notify = youtube, prefs, notify
        self.jobs: list[dict] = []
        self._history = root / "exports.json"
        try:  # what was saved to a folder before restarting, if still there
            old = json.loads(self._history.read_text(encoding="utf-8"))
            self.jobs = [j for j in values.jobs(old) if j.get("path") and Path(j["path"]).exists()]
        except (OSError, ValueError):
            pass
        self._cond = threading.Condition()
        self._last = 0.0
        self.sweep()
        threading.Thread(target=self._loop, daemon=True).start()

    def sweep(self, everything: bool = False) -> int:
        """Deletes what was exported for download that is already over 24 h old (or everything not in
        progress, with everything). Returns the bytes freed."""
        busy = {j["id"] for j in self.jobs if j["state"] not in ("done", "error")}
        freed, gone = 0, set()
        for old in list(self.dir.iterdir()):
            try:  # another thread may be deleting the same thing (removing from the list, Storage)
                if old.name in busy or not (everything or time.time() - old.stat().st_mtime > SWEEP_AGE):
                    continue
                freed += dir_size(old)
                shutil.rmtree(old, ignore_errors=True) if old.is_dir() else old.unlink(missing_ok=True)
                gone.add(old.name)
            except OSError:
                continue
        if gone:  # they can no longer be downloaded: they leave the panel
            self.jobs = [j for j in self.jobs if j["id"] not in gone or j.get("dest")]
            self._broadcast(force=True)
        return freed

    def busy_videos(self) -> set[str]:
        """Videos of exports not yet finished (Storage doesn't delete their original)."""
        return {v for j in self.jobs if j["state"] not in ("done", "error") for v in j["videos"]}

    # ------------------------------------------------------------------ API
    def add(self, videos: list[str], kinds: list[str], name: str = "", audio: str = "m4a",
            layout: str = "flat", folder: str = "", quality: str = "high", video: str = "original",
            dest: str = "", filename: str = "") -> dict:
        videos = [v for v in dict.fromkeys(videos) if v in self.library.data["videos"]]
        kinds = [ALIASES.get(k, k) for k in kinds]
        kinds = [k for k in KINDS if k in kinds]
        if not videos or not kinds:
            raise ValueError(i18n.t("nothing to export"))
        if audio not in AUDIO_FORMATS:
            raise ValueError("audio: " + ", ".join(AUDIO_FORMATS))
        if quality not in QUALITIES:
            raise ValueError("quality: " + ", ".join(QUALITIES))
        if video not in VIDEO_HEIGHT:
            raise ValueError("video: " + ", ".join(VIDEO_HEIGHT))
        if layout not in LAYOUTS:
            raise ValueError("layout: " + ", ".join(LAYOUTS))
        if dest:
            d = Path(dest)
            # a folder on this computer: never a network one (opening \\server\… connects to another machine)
            if not d.is_absolute() or str(d).startswith(("\\\\", "//")):
                raise ValueError(i18n.t("can’t save to “{dest}”", dest=dest))
            # nor inside the data: Storage would take the exported files for orphan files
            roots = [self.root] + ([v.root for v in self.vaults.all()] if self.vaults else [])
            if any(d.resolve().is_relative_to(r.resolve()) for r in roots):
                raise ValueError(i18n.t("pick a folder outside your libraries’ folders"))
            try:
                d.mkdir(parents=True, exist_ok=True)  # the dialog lets you type a new folder
            except OSError:
                raise ValueError(i18n.t("can’t save to “{dest}”", dest=dest)) from None
            dest = str(d.resolve())
        if not name:
            name = self.library.data["videos"][videos[0]].get("title", "video") if len(videos) == 1 else "videos"
        job = {"id": uuid.uuid4().hex[:10], "name": name, "videos": videos, "kinds": kinds, "audio": audio,
               "quality": quality, "video": video, "dest": dest, "path": "", "filename": safe_file(filename) if filename else "",
               "layout": layout, "folder": folder, "state": "queued", "pct": 0, "detail": "", "url": "", "error": "", "skipped": [],
               "added": time.time()}
        with self._cond:
            self.jobs.append(job)
            self._cond.notify_all()
        self._broadcast(force=True)
        return job

    def plan(self, videos: list[str], kinds: list[str], name: str = "", audio: str = "m4a") -> tuple[bool, str]:
        """(a single file, its name): to propose it in «Save as» before exporting.
        Several videos or types go in a folder named after what is exported."""
        videos = [v for v in dict.fromkeys(videos) if v in self.library.data["videos"]]
        kinds = [k for k in KINDS if k in [ALIASES.get(k, k) for k in kinds]]
        if len(videos) == 1 and len(kinds) == 1:
            v = self.library.data["videos"][videos[0]]
            title, (label, ext) = safe_name(v.get("title") or videos[0])[:90], kind_label(kinds[0])
            if kinds[0] in ("es_audio", "orig_audio"):
                ext = audio if audio in AUDIO_FORMATS else "m4a"
            if kinds[0] == "orig_video":
                return True, f"{title}{Path(v.get('media') or 'x.mp4').suffix or '.mp4'}"
            return True, f"{title} ({label}).{ext}"
        if not name:
            name = self.library.data["videos"][videos[0]].get("title", "video") if len(videos) == 1 else "videos"
        return False, safe_name(name)

    def _save_history(self):
        keep = [{k: j[k] for k in ("id", "name", "videos", "kinds", "state", "pct", "detail", "url", "error",
                                    "path", "skipped", "added")}
                for j in self.jobs if j["state"] == "done" and j.get("path")][-HISTORY:]
        jsonio.write_atomic(self._history, json.dumps(keep, ensure_ascii=False, indent=1))

    def remove(self, jid: str):
        with self._cond:
            gone = [j for j in self.jobs if j["id"] == jid]
            self.jobs = [j for j in self.jobs if j["id"] != jid]
        for j in gone:  # what remained to be downloaded is no longer useful (in progress: _run deletes it when it sees it's gone)
            if j["state"] in ("done", "error"):
                shutil.rmtree(self.dir / j["id"], ignore_errors=True)  # what was saved to a folder is not touched
        if any(j.get("path") for j in gone):
            self._save_history()
        self._broadcast(force=True)

    def public(self) -> dict:
        return {"type": "exports", "jobs": [{k: j[k] for k in ("id", "name", "state", "pct", "detail", "url", "error", "path")}
                                            | {"count": len(j["videos"]), "videos": j["videos"][:50],
                                               "skipped": len(j["skipped"])} for j in self.jobs]}

    def _broadcast(self, force=False):
        if force or time.time() - self._last > 0.7:
            self._last = time.time()
            self.notify(self.public())

    def _set(self, job, **kw):
        job.update(kw)
        self._broadcast(force="state" in kw)

    # ---------------------------------------------------------------- loop
    def _loop(self):
        while True:
            with self._cond:
                while (job := next((j for j in self.jobs if j["state"] == "queued"), None)) is None:
                    if not self._cond.wait(timeout=3600):  # no work: every hour, what expired
                        try:
                            self.sweep()
                        except Exception:  # noqa: BLE001 — never stops exports
                            pass
            try:
                self._run(job)
            except Exception as e:
                
                diag.exception("export")
                shutil.rmtree(self._work_dir(job), ignore_errors=True)  # a half-done result is useless
                self._set(job, state="error", error=reason(e))
                events.emit("export.error", self._job_vault(job), job=job["id"], name=job["name"], error=job["error"])

    def _run(self, job):
        """The heavy work (converting, mixing) runs on several threads, one video per thread; downloading and waiting
        for the dubbing still go one at a time. Each file enters the .zip as soon as it is ready and its loose copy
        is deleted."""
        out_dir = self._work_dir(job)
        out_dir.mkdir(exist_ok=True)
        many = len(job["videos"]) > 1
        zpath = out_dir / "export.zip"
        # several: an uncompressed .zip (they already come compressed); to a chosen folder, a folder with
        # the loose files (a FAT32 USB stick doesn't accept files over 4 GB)
        z = None
        if many or len(job["kinds"]) > 1:
            z = (_Folder(out_dir / "folder", out_dir) if job.get("dest")
                 else zipfile.ZipFile(zpath, "w", zipfile.ZIP_STORED, allowZip64=True))
        files: list[tuple[Path, str]] = []  # (file, name on download) when there is only one
        used: set[str] = set()
        frac: dict[str, float] = {}  # progress of each video: 0 to 1
        lock = threading.Lock()

        def progress():
            with lock:
                pct = round(sum(frac.values()) / len(job["videos"]) * 100, 1)
            self._set(job, pct=pct)

        def skip(vid, v, e):
            if not many:
                raise e
            diag.exception("export.job")
            job["skipped"].append((v.get("title") or vid, reason(e)))  # the rest of the batch continues
            with lock:
                frac[vid] = 1.0

        def one(vid, v, title):  # on a pool thread: all the types of one video, in order
            out = []
            tr = self.store.open(vid) if any(k in TRANSLATED for k in job["kinds"]) else None
            only_text = bool(tr and tr.transcribe_only)  # no translation or voice
            # already in the target language: its translated subtitles are the same text
            skip = {k for k in TRANSLATED if not (k in SAME_IN_TARGET and tr and tr.lang == langs.target())}
            if only_text and all(k in skip for k in job["kinds"]):
                raise ValueError(i18n.t("transcription only: it has no translation or voice"))
            for i, kind in enumerate(job["kinds"]):
                if job not in self.jobs:
                    return out
                if only_text and kind in skip:
                    continue
                label, ext = kind_label(kind)
                if kind in ("es_audio", "orig_audio"):
                    ext = job.get("audio", "m4a")

                def prog(f, i=i):
                    with lock:
                        frac[vid] = (i + f) / len(job["kinds"])
                    progress()

                self._set(job, state="exporting", detail=f"{title} · {label}")
                path = self._make(kind, vid, v, out_dir, prog, job.get("audio", "m4a"),
                                  job.get("quality", "high"), job.get("video", "original"))
                if kind == "orig_video":
                    ext = path.suffix.lstrip(".")
                out.append((path, f"{title} ({label}).{ext}" if kind != "orig_video" else f"{title}.{ext}"))
            return out

        def collect(fut, vid, v):
            try:
                got = fut.result()
            except Exception as e:
                return skip(vid, v, e)
            folder = self._folder(job, vid, v)
            for f, arc in got:
                if z is None:
                    files.append((f, arc))
                    continue
                arc = f"{folder}/{arc}" if folder else arc
                stem, ext, n = arc.rsplit(".", 1)[0], arc.rsplit(".", 1)[1], 2
                while arc in used:
                    arc, n = f"{stem} ({n}).{ext}", n + 1
                used.add(arc)
                z.write(f, arc)
                if f.is_relative_to(out_dir):
                    f.unlink(missing_ok=True)  # already in the .zip: it doesn't take up disk twice
            with lock:
                frac[vid] = 1.0
            progress()

        pool = ThreadPoolExecutor(WORKERS, thread_name_prefix="export")
        pending: dict = {}
        try:
            for vid in job["videos"]:
                if job not in self.jobs:
                    return
                v = self.library.data["videos"][vid]
                title = safe_name(v.get("title") or vid)
                try:
                    if any(k not in TEXT_KINDS for k in job["kinds"]):  # text only: the file isn't needed
                        self._ensure_media(job, vid, video=any(k in ("es_video", "orig_video") for k in job["kinds"]))
                    v = self.library.data["videos"][vid]
                    if any(k.startswith("es_") for k in job["kinds"]):
                        self._wait_dub(job, vid, title)
                    elif any(k in TEXT_KINDS for k in job["kinds"]):
                        self._wait_dub(job, vid, title, key="asr")  # the text needs the complete transcript
                    if "summary" in job["kinds"]:
                        self._wait_summary(job, vid, title)
                except Exception as e:
                    skip(vid, v, e)
                    continue
                pending[pool.submit(one, vid, v, title)] = (vid, v)
                for f in [f for f in pending if f.done()]:
                    collect(f, *pending.pop(f))
            while pending:
                if job not in self.jobs:
                    return
                finished, _ = wait(list(pending), timeout=1, return_when=FIRST_COMPLETED)
                for f in finished:
                    collect(f, *pending.pop(f))
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
            if z is not None:
                z.close()
            if job not in self.jobs:  # canceled: what was done won't be downloaded
                shutil.rmtree(out_dir, ignore_errors=True)
        if not files and not used:
            raise RuntimeError(i18n.t("no video could be exported ({reason})", reason=job["skipped"][0][1]) if job["skipped"]
                               else i18n.t("nothing to export"))
        if z is None:
            path, name = files[0]
        else:
            skipped = (i18n.t("These couldn’t be exported:") + "\n\n" + "\n".join(f"- {t}: {r}" for t, r in job["skipped"]) + "\n"
                       if job["skipped"] else "")
            if isinstance(z, _Folder):
                if skipped:
                    (z.root / "skipped.txt").write_text(skipped, encoding="utf-8")
                path, name = z.root, safe_name(job["name"])
            else:
                if skipped:
                    with zipfile.ZipFile(zpath, "a", zipfile.ZIP_STORED, allowZip64=True) as za:
                        za.writestr("skipped.txt", skipped)
                path, name = zpath, safe_name(job["name"]) + ".zip"
        if job.get("dest"):  # to the chosen folder: it is moved (same disk) or, if it is the library's original, copied
            # the name chosen in «Save as» (replacing it was already confirmed); if not, a free one
            target = Path(job["dest"]) / job["filename"] if job.get("filename") and z is None \
                else unique_path(Path(job["dest"]) / name)
            if path.is_relative_to(out_dir):
                os.replace(path, target)
            else:
                shutil.copy2(path, target)
            shutil.rmtree(out_dir, ignore_errors=True)
            self._set(job, state="done", pct=100, detail="", path=str(target))
            self._save_history()
            events.emit("export.ready", self._job_vault(job), job=job["id"], name=job["name"], url="",
                        path=str(target), videos=job["videos"], kinds=job["kinds"])
            return
        url = None
        for vault in (self.vaults.all() if self.vaults else []):  # the original, straight from its library
            for sub, pre in (("youtube", "/media/yt/"), ("library", "/media/lib/")):
                if url is None and path.is_relative_to(vault.root / sub):
                    url = vault.url(pre + path.relative_to(vault.root / sub).as_posix())
        if url is None:
            rel = path.relative_to(self.root).as_posix() if path.is_relative_to(self.root) else ""
            if rel.startswith("youtube/"):
                url = "/media/yt/" + rel[8:]
            elif rel.startswith("library/"):
                url = "/media/lib/" + rel[8:]
            else:
                url = "/exports/" + path.relative_to(self.dir).as_posix()
        from urllib.parse import quote

        self._set(job, state="done", pct=100, detail="", url=f"{url}?dl={quote(name)}")
        events.emit("export.ready", self._job_vault(job), job=job["id"], name=job["name"], url=job["url"],
                    videos=job["videos"], kinds=job["kinds"])

    def _folder(self, job, vid, v) -> str:
        """The video's folder inside the .zip ("" = at the root)."""
        layout = job.get("layout", "flat")
        if layout == "channel":
            return safe_name(v.get("channel") or "") if v.get("channel") else i18n.t("No channel")
        if layout in ("collection", "playlist"):
            kind = "own" if layout == "collection" else "playlist"
            c = next((c for c in self.library.data.get("collections", [])
                      if c.get("kind", "own") == kind and vid in c.get("items", []) and c.get("name")), None)
            return safe_name(c["name"]) if c else (i18n.t("No collection") if kind == "own" else i18n.t("No playlist"))
        if layout == "folder":
            return safe_name(job.get("folder") or job["name"])
        return ""

    def _work_dir(self, job) -> Path:
        """Where it is built: next to the chosen destination (same disk: moving is instant) or in data/exports."""
        return Path(job["dest"]) / f".translay-exporting-{job['id']}" if job.get("dest") else self.dir / job["id"]

    def _job_vault(self, job):
        v = self.vaults.of(job["videos"][0]) if self.vaults and job["videos"] else None
        return v.id if v else None

    # ------------------------------------------------------------ inputs
    def _root(self, vid: str) -> Path:
        v = self.vaults.of(vid) if self.vaults else None
        return v.root if v else self.root

    def _media_path(self, src: str, vid: str = "") -> Path:
        src = (src or "").split("?")[0]
        v = self.vaults.of(vid) if self.vaults and vid else None
        if v and v.file(src):
            return v.file(src)
        if src.startswith("/media/yt/"):
            return self.root / "youtube" / Path(src[10:]).name  # just the name: never outside the folder
        if src.startswith("/media/lib/"):
            return self.root / "library" / Path(src[11:]).name
        raise FileNotFoundError(i18n.t("the video has no copy on this computer"))

    def _ensure_media(self, job, vid, video: bool = False):
        """Copy on the computer; if only the audio was downloaded and a video is asked for, the full video is downloaded."""
        v = self.library.data["videos"][vid]
        if v.get("media") and not (video and v.get("audio_only")):
            return
        vault = self.vaults.of(vid) if self.vaults else None
        if v.get("source") not in ("youtube", "link") or not self.youtube or (v.get("source") == "link" and not vault):
            raise FileNotFoundError(i18n.t("“{title}” has no copy on this computer", title=v.get("title", vid)))
        self._set(job, state="exporting", detail=i18n.t("downloading {title}", title=v.get("title", vid)))
        session = self.prefs.values.get("yt_session", "none")
        info = (vault.download(vid, None, session, audio_only=False) if vault
                else self.youtube.fetch(vid[3:], None, session, audio_only=False))
        self.library.set_field(vid, media=info["video"], audio=info["audio"], audio_only=False,
                               **{k: info[k] for k in ("title", "duration", "thumb", "channel", "categories")
                                  if info.get(k)})

    def _wait_dub(self, job, vid, title, key: str = "dub"):
        """What is translated needs the full dubbing (key="dub") or at least the transcript
        (key="asr", for subtitles and text): if missing, the video enters the queue."""
        queued = False
        what_t = i18n.t("dubbing") if key == "dub" else i18n.t("transcript")
        while job in self.jobs:
            p = self.processor.progress(vid)
            pj = self.processor._job(vid)
            if p[key] >= 0.99 or (queued and pj and pj["state"] in ("done", "error")):
                return
            if pj is None or pj["state"] in ("done", "error", "downloaded"):
                self.processor.add(vid)
            queued = True
            self._set(job, state="waiting", detail=f"{title} · {what_t} {round(p[key] * 100)} %")
            time.sleep(3)

    # ------------------------------------------------------------ output
    def _make(self, kind, vid, v, out_dir: Path, prog, fmt: str = "m4a", quality: str = "high",
              video: str = "original") -> Path:
        if kind in TEXT_KINDS:
            return self._make_text(kind, vid, v, out_dir)
        media = self._media_path(v["media"], vid)
        audio = self._media_path(v["audio"], vid) if v.get("audio") else media
        dur = float(v.get("duration") or 0)
        height = VIDEO_HEIGHT[video]
        if kind == "orig_video":
            if not height:
                return media
            out = out_dir / f"{vid}.orig.{video}.mp4"
            self._ffmpeg([*FF_IN, "-i", str(media), "-map", "0:v:0", "-map", "0:a?", *video_args(height),
                          "-c:a", "aac", "-b:a", f"{ORIG_TRACK_KBPS[quality]}k", "-movflags", "+faststart", str(out)],
                         prog, dur)
            return out
        if kind == "orig_audio":
            if audio.suffix == f".{fmt}" and quality == "high":
                return audio
            out = out_dir / f"{vid}.orig.{quality}.{fmt}"
            self._ffmpeg([*FF_IN, "-i", str(audio), "-vn", *audio_args(fmt, quality), str(out)], prog, dur)
            return out
        # the MP4 carries the mix in AAC (copied as is); loose audio, in the chosen format
        es = out_dir / f"{vid}.{langs.target()}.{quality}.{fmt if kind == 'es_audio' else 'm4a'}"
        mixed = 0.3 if height else 0.9  # part of the progress: the mix, and then building (or re-encoding) the MP4
        if not es.exists():
            self._mix(vid, audio, es, prog if kind == "es_audio" else (lambda f: prog(f * mixed)), quality)
        if kind == "es_audio":
            return es
        tr = self.store.open(vid)
        orig = langs.get(tr.lang).iso3 if langs.is_source(tr.lang) else "und"
        subs = []
        for key, lang in (("translation", langs.get(langs.target()).iso3), ("text", orig)):
            f = out_dir / f"{vid}.{lang}.srt"
            f.write_text(srt(tr.segments, key), encoding="utf-8")
            subs.append((f, lang))
        burn = self._screen_text(vid, media, out_dir)
        out = out_dir / f"{vid}.{langs.target()}.{quality}.{video}.mp4"
        tiso = langs.get(langs.target()).iso3
        ttitle = langs.name(langs.target(), langs.ui())
        ttitle = ttitle[:1].upper() + ttitle[1:]
        cmd = [*FF_IN, "-i", str(media), *FF_IN, "-i", str(es)]
        for f, _ in subs:
            cmd += [*FF_SRT, "-i", str(f)]
        cmd += ["-map", "0:v:0", "-map", "1:a", "-map", "0:a?", "-map", "2", "-map", "3",
                *(video_args(height, burn) if height or burn else ["-c:v", "copy"]), "-c:a:0", "copy",
                "-c:a:1", "aac", "-b:a:1", f"{ORIG_TRACK_KBPS[quality]}k", "-c:s", "mov_text",
                "-metadata:s:a:0", f"language={tiso}", "-metadata:s:a:0", f"title={ttitle}",
                "-metadata:s:a:1", f"language={orig}", "-metadata:s:a:1", f"title={i18n.t("Original")}",
                "-metadata:s:s:0", f"language={tiso}", "-metadata:s:s:1", f"language={orig}",
                "-disposition:a:0", "default", "-disposition:a:1", "0", "-disposition:s:0", "0",
                "-disposition:s:1", "0", "-movflags", "+faststart", str(out)]
        step = lambda f: prog(mixed + (1 - mixed) * f)  # noqa: E731
        try:
            self._ffmpeg(cmd, step, dur, cwd=out_dir)
        except subprocess.CalledProcessError:  # video codec that MP4 doesn't accept without re-encoding
            if height:
                raise
            i = cmd.index("-c:v")
            cmd[i:i + 2] = video_args(0)
            self._ffmpeg(cmd, step, dur)
        prog(1.0)
        return out

    def _screen_text(self, vid: str, media: Path, out_dir: Path) -> str | None:
        """The translated on-screen text (vt/screentext.py), as ASS subtitles to burn into the video:
        the file name in out_dir, or None if there is nothing to put on top."""
        screen = getattr(self.processor, "screen", None)
        if screen is None or not self.prefs.values.get("screen_text", True):
            return None
        items = [it for it in (screen.load(vid) or {}).get("items", []) if it.get("translation")]
        if not items:
            return None
        import av

        from .screentext import ass

        with av.open(str(media), options=dict(clean.AV_OPTIONS)) as c:
            s = c.streams.video[0]
            W, H = s.codec_context.width, s.codec_context.height
        name = f"{vid}.screen.ass"
        (out_dir / name).write_text(ass(items, W, H), encoding="utf-8")
        return name

    @staticmethod
    def _ffmpeg(args: list[str], prog, dur: float, cwd: Path | None = None):
        """ffmpeg with these arguments, reporting progress (converting hours of audio or video takes minutes).
        cwd: where the burned-in subtitles are (the subtitles filter reads them by name)."""
        p = subprocess.Popen(["ffmpeg", "-y", "-nostdin", "-loglevel", "error", "-progress", "pipe:1", "-nostats", *args],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                             cwd=cwd)
        for line in p.stdout:
            if dur > 0 and line.startswith("out_time_us=") and line[12:].strip().isdigit():
                prog(min(1.0, int(line[12:]) / 1e6 / dur))
        err = p.stderr.read()
        if p.wait() != 0:
            raise subprocess.CalledProcessError(p.returncode, "ffmpeg", stderr=err)

    def _wait_summary(self, job, vid, title):
        """The summary is made before exporting it, if there isn't one yet (in the summary queue)."""
        if self.summaries is None or self.store.open(vid).data.get("summary"):
            return
        self._set(job, state="waiting", detail=f"{title} · {i18n.t("summarizing")}")
        if not self.summaries.request(vid) and not self.store.open(vid).data.get("summary"):
            raise ValueError(i18n.t("it has no transcript to summarize"))
        while job in self.jobs:
            if self.store.open(vid).data.get("summary"):
                return
            err = self.summaries.error(vid)
            if err:
                raise RuntimeError(err)
            if self.summaries.state(vid) is None and not self.store.open(vid).data.get("summary"):
                raise RuntimeError(i18n.t("the summary was canceled"))  # no work and no summary: nothing to wait for
            time.sleep(1)

    def _make_text(self, kind, vid, v, out_dir: Path) -> Path:
        tr = self.store.open(vid)
        if kind == "summary":
            from . import digest, summarize
            s = tr.data.get("summary") or {}
            as_text = digest.as_text if s.get("version") == 2 else summarize.as_text
            out = out_dir / f"{vid}.summary.txt"
            out.write_text(as_text(v.get("title") or vid, s), encoding="utf-8")
            return out
        if kind in ("txt_es", "txt_orig"):
            translated = kind == "txt_es" and tr.lang != langs.target()
            code = langs.target() if kind == "txt_es" else tr.lang or "orig"
            out = out_dir / f"{vid}.{code}.txt"
            out.write_text(plain_text(v.get("title") or vid, tr.segments, "translation" if translated else "text"),
                           encoding="utf-8")
            return out
        if kind in ("srt_es", "srt_orig"):
            out = out_dir / f"{vid}.{langs.target() if kind == 'srt_es' else tr.lang or 'orig'}.srt"
            translated = kind == "srt_es" and tr.lang != langs.target()
            out.write_text(srt(tr.segments, "translation" if translated else "text"), encoding="utf-8")
            return out
        # transcript: time · person · what is said / its translation, and the comments of each sentence
        names = tr.data.get("speaker_names") or {}
        order: dict = {}
        for s in tr.segments:
            if s.get("speaker") is not None and s["speaker"] not in order:
                order[s["speaker"]] = len(order) + 1
        lines = [v.get("title") or vid, ""]
        for s in tr.segments:
            t = int(s["start"])
            stamp = f"{t // 3600}:{t // 60 % 60:02}:{t % 60:02}" if t >= 3600 else f"{t // 60}:{t % 60:02}"
            who = ""
            if len(order) > 1 and s.get("speaker") is not None:
                who = " " + (names.get(str(s["speaker"])) or f"P{order[s['speaker']]}") + ":"
            lines.append(f"[{stamp}]{who} {s.get('text', '').strip()}")
            if s.get("translation") and tr.translates:
                lines.append(f"    {s['translation'].strip()}")
            for c in (tr.data.get("comments") or {}).get(str(s["id"]), []):
                lines.append(f"    » {i18n.t("Comment")}: {c['text']}")
            lines.append("")
        out = out_dir / f"{vid}.txt"
        out.write_text("\n".join(lines), encoding="utf-8")
        return out

    def _mix(self, vid, src: Path, out: Path, prog, quality: str = "high"):
        """Original (under the voice) + each dubbed sentence at its moment → AAC, MP3 or Opus (per `out`)."""
        tr = self.store.open(vid)
        duck = DUCK_LEVELS.get(self.prefs.values.get("duck", "low"), 0.14)
        dub_dir = self._root(vid) / "audio"
        # with the background separated (vt/separation.py), the dubbed voice goes over all of it: no original voice below
        bg = dub_dir / vid / separation.FILE
        dur = float(json.loads(subprocess.run(
            ["ffprobe", *FF_IN, "-v", "error", "-show_entries", "format=duration", "-of", "json", str(src)],
            capture_output=True, text=True, check=True).stdout)["format"]["duration"])
        clips = voice_clips(tr.segments, dub_dir, dur)
        starts = [jsonio.seconds(s.get("start")) for s in tr.segments if s.get("translation")]
        dubbed = len(clips) >= sum(a is not None and a <= dur for a in starts)  # those that fall within the video
        if self.prefs.values.get("bg_separate", True) and bg.exists() and dubbed:  # no voice for any sentence: the original
            src, duck = bg, 1.0
        total = max([int(dur * SR)] + [a + len(x) for a, x in clips])  # the last sentence, whole even if the video ends
        # original gain: lowers under each sentence, with 120 ms ramps
        ramp = int(0.12 * SR)
        regions = [(max(0, a - ramp), a + len(x) + ramp) for a, x in clips]
        dec = subprocess.Popen(["ffmpeg", "-loglevel", "error", *FF_IN, "-i", str(src), "-vn", "-f", "f32le", "-ac", "2",
                                "-ar", str(SR), "-"], stdout=subprocess.PIPE)
        enc = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "f32le", "-ac", "2", "-ar", str(SR),
                                "-i", "-", *audio_args(out.suffix.lstrip("."), quality), str(out)], stdin=subprocess.PIPE)
        pos, ci, ri = 0, 0, 0
        try:
            while True:
                raw = dec.stdout.read(BLOCK * 8)
                y = np.frombuffer(raw[: len(raw) // 8 * 8], np.float32).reshape(-1, 2).copy()
                if not len(y):
                    end = max((a + len(x) for a, x in clips), default=0)
                    if pos >= end:
                        break
                    y = np.zeros((min(BLOCK, end - pos), 2), np.float32)  # the video ended: silence and whatever is left to say
                n = len(y)
                g = np.ones(n, np.float32)
                while ri < len(regions) and regions[ri][1] < pos:
                    ri += 1
                k = ri
                while k < len(regions) and regions[k][0] < pos + n:
                    a, b = regions[k]
                    t = np.arange(pos, pos + n)
                    # 1 far from the sentence, `duck` inside, linear ramp at the edges
                    w = np.clip(np.minimum(t - a, b - t) / ramp, 0, 1)
                    g = np.minimum(g, 1 - (1 - duck) * w.astype(np.float32))
                    k += 1
                y *= g[:, None]
                while ci < len(clips) and clips[ci][0] + len(clips[ci][1]) < pos:
                    ci += 1
                k = ci
                while k < len(clips) and clips[k][0] < pos + n:
                    a, x = clips[k]
                    lo, hi = max(a, pos), min(a + len(x), pos + n)
                    if hi > lo:
                        y[lo - pos:hi - pos] += x[lo - a:hi - a, None]
                    k += 1
                np.clip(y, -1, 1, out=y)
                enc.stdin.write(y.tobytes())
                pos += n
                prog(min(1.0, pos / max(1, total)))
        finally:
            enc.stdin.close()
            enc.wait()
            dec.wait()
        if enc.returncode != 0:
            raise RuntimeError(i18n.t("couldn’t encode the dubbed audio"))
