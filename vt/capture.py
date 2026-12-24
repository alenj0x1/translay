"""Screen recordings that arrive in parts (web/js/capture.js).

The browser records with MediaRecorder and saves each part (1 s of WebM) in
IndexedDB before uploading it; it deletes it once the server confirms it. That way, if the
network drops, the server goes down or the tab is closed, what was recorded stays on the
computer and resumes from what was confirmed.

Upload (PUT /api/capture/<id>/<n>): the server only appends the next part.
  n == next   it's appended, forced to disk and answered with 200 «next=n+1»
  n <  next   it was already there (retry): 200 with the next one expected
  n >  next   an earlier one is missing: 409 with the next one expected
Finish (PUT /api/capture/<id>/end?parts=N&q=media&fps=30&crop=x,y,w,h&sizes=WxH,…&title=…):
with the N parts received it builds the final file in the library and registers it.
Repeating it (the network dropped while it was converting) waits for the same conversion or
answers that it's already done.

<library>/library/captures/<id>.webm.part   what was received
<library>/library/captures/<id>.json        {"next": n, "bytes": b, "at": time, "opts": {...}, "done": file}

Nothing depends on the page coming back: each part carries the recording's options (quality,
frame rate, area, sizes, title, library) and, if no parts arrive for IDLE_S without
«finish» (the browser or the desktop app was closed, the computer was shut down, the page
came back through another address and doesn't see what it saved), the server builds the video with what
it received and adds it to the library on its own (sweep). What was received is kept KEEP_S longer: if the page
comes back with parts that were missing, they're added and the video is built again in full.
tools/lab/capture.py measures every way of being cut off.

If what's being recorded changes size halfway (you switch from sharing a phone to a
screen), `sizes` carries the sizes it had: the final video uses a canvas that fits them
all (the quality's height and the width of the widest) and each part is fitted inside without
distortion, with black bars where there's room left. The chosen area is discarded in that case (the
interface doesn't send it: it no longer matches the new source).

Backup sound (vt/sysaudio.py): when recording a window or the full screen on this computer, the
server also records the output of each audio device. When building the video, the browser's audio is measured
second by second; in each silent stretch of at least MIN_GAP_S where the backup does have sound,
the backup is used (aligned by the recording's start time, `t0`). Those stretches are passed to
register() so the queue transcribes them (live, they were taken as reviewed, with no speech).

The final file is compressed on the CPU according to the chosen quality (QUALITY): H.264
with constant quality (CRF) and a bitrate cap, cropped to the area and scaled to
the quality's height; «Audio only» ends up as M4A. The cap is the one the interface uses
to estimate the size: a screen with little movement weighs quite a bit less.
"""

import asyncio
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from . import i18n, sysaudio, values
from .clean import FF_IN
from .jsonio import read_json, write_json

ID_RE = re.compile(r"cap_[A-Za-z0-9]{8,64}")
MAX_PART = 32 << 20  # 1 s of video never gets to this
MAX_CAPTURE = 24 << 30  # one recording: 12 h at high quality; more than that is something else
KEEP_FREE = 1 << 30  # what's left free on the disk: a recording never fills it
# maximum height and video cap (kbit/s) at 30 frames; at 15 frames, 2/3 of the cap.
# Same values in web/js/capture.js (size estimate)
QUALITY = {"high": (1080, 4000), "medium": (720, 2000), "low": (480, 900), "audio": (0, 0)}
AUDIO_KBPS = {"audio": 96}  # the rest: 128
# ffmpeg with half the computer: the app keeps responding while it compresses
THREADS = max(1, (os.cpu_count() or 2) // 2)
IDLE_S = 60          # no new parts and no «finish» for this long: the server finishes it on its own
KEEP_S = 24 * 3600   # what was received from a recording the server finished (in case the page comes back)
OPT_KEYS = ("q", "fps", "crop", "sizes", "title", "lib", "t0")
SILENT_DB = -60.0    # a second of the browser's audio quieter than this: silent
SOUND_DB = -50.0     # a second of the backup louder than this: it has sound
MIN_GAP_S = 3        # silent stretch shorter than which the backup doesn't fill in (a pause doesn't count)
MAX_RANGES = 200


def parse_crop(s: str) -> tuple[int, int, int, int] | None:
    """«x,y,w,h» in video pixels; even numbers (H.264 requires it) and at least 16 px."""
    try:
        x, y, w, h = (max(0, int(float(v))) for v in s.split(","))
    except ValueError:
        return None
    x, y, w, h = x & ~1, y & ~1, w & ~1, h & ~1
    return (x, y, w, h) if w >= 16 and h >= 16 else None


def parse_sizes(s: str) -> list[tuple[int, int]]:
    """«WxH,WxH…»: the sizes the source had during the recording (no repeats, up to 16)."""
    out: list[tuple[int, int]] = []
    for part in (s or "").split(",")[:16]:
        try:
            w, h = (int(float(v)) for v in part.lower().split("x"))
        except ValueError:
            continue
        if 16 <= w <= 16384 and 16 <= h <= 16384 and (w, h) not in out:
            out.append((w, h))
    return out


def canvas(sizes: list[tuple[int, int]], height: int) -> tuple[int, int] | None:
    """Canvas for a source that changed size (or None if its shape didn't change): the quality's
    height (without exceeding the tallest) and the width the widest one needs at that height. Even sides."""
    if len(sizes) < 2:
        return None
    ratios = [w / h for w, h in sizes]
    if max(ratios) / min(ratios) < 1.05 and max(h for _, h in sizes) / min(h for _, h in sizes) < 1.3:
        return None  # nearly the same (a window that settled): as usual
    h = min(height, max(hh for _, hh in sizes)) // 2 * 2
    w = int(h * max(ratios)) // 2 * 2
    return min(w, 7680), h


def parse_opts(query: dict) -> dict:
    q = values.of(values.QUALITY, query.get("q", "medium"))
    try:
        t0 = float(query.get("t0") or 0) / 1000  # the page's Date.now() when recording started
    except ValueError:
        t0 = 0.0
    return {"quality": q if q in QUALITY else "medium", "fps": 15 if query.get("fps") == "15" else 30,
            "crop": parse_crop(query.get("crop", "")), "sizes": parse_sizes(query.get("sizes", "")), "t0": t0}


def out_ext(quality: str) -> str:
    return "m4a" if quality == "audio" else "mp4"


def video_kbps(quality: str, fps: int) -> int:
    kbps = QUALITY[quality][1]
    return kbps if fps >= 30 else kbps * 2 // 3


def convert_cmd(src: Path, out: Path, quality: str, fps: int, crop, sizes=None, audio: dict | None = None) -> list[str]:
    """audio: the sound built with the backup (backup_audio): its files and the graph that produces [aout]."""
    cmd = ["ffmpeg", "-y", "-nostdin", "-loglevel", "error", "-threads", str(THREADS), *FF_IN, "-i", str(src)]
    if audio:
        for f in audio["inputs"]:
            cmd += [*FF_IN, "-i", str(f)]
        cmd += ["-filter_complex", audio["graph"]] + ([] if quality == "audio" else ["-map", "0:v:0"])
        cmd += ["-map", "[aout]"] + (["-shortest"] if audio.get("pad") else [])
    akbps = AUDIO_KBPS.get(quality, 128)
    if quality == "audio":
        return cmd + ["-vn", "-c:a", "aac", "-b:a", f"{akbps}k", "-movflags", "+faststart", "-f", "mp4", str(out)]
    height, kbps = QUALITY[quality][0], video_kbps(quality, fps)
    vf = []
    box = canvas(sizes or [], height)
    if box:
        # the source changed shape: each stretch, whole and centered on the same canvas (ffmpeg rebuilds
        # the filters with each new size, so the fit is recalculated)
        w, h = box
        vf += [f"scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2",
               f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black", "setsar=1", f"fps={fps}"]
        return cmd + ["-vf", ",".join(vf), "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
                      "-maxrate", f"{kbps}k", "-bufsize", f"{kbps * 2}k", "-pix_fmt", "yuv420p",
                      "-c:a", "aac", "-b:a", f"{akbps}k", "-movflags", "+faststart", "-f", "mp4", str(out)]
    if crop:
        x, y, w, h = crop
        # the source can shrink halfway through the recording (a window): the area is adjusted to what's there
        vf.append(f"crop=w='min({w}\\,iw)':h='min({h}\\,ih)':x='min({x}\\,iw-ow)':y='min({y}\\,ih-oh)'")
    # never bigger than what was recorded; even sides (H.264)
    vf += [f"scale=-2:'min({height}\\,trunc(ih/2)*2)'", f"fps={fps}"]
    return cmd + ["-vf", ",".join(vf), "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
                  "-maxrate", f"{kbps}k", "-bufsize", f"{kbps * 2}k", "-pix_fmt", "yuv420p",
                  "-c:a", "aac", "-b:a", f"{akbps}k", "-movflags", "+faststart", "-f", "mp4", str(out)]


def has_audio(path: Path) -> bool:
    try:
        r = subprocess.run(["ffprobe", *FF_IN, "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                            "-of", "csv=p=0", str(path)], capture_output=True, text=True, timeout=120)
        return bool(r.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return False


def db_per_second(args: list[str]) -> list[float]:
    """Volume (dB, RMS) of each second of the audio ffmpeg produces with `args` (inputs and -map/-filter_complex)."""
    import numpy as np

    out: list[float] = []
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", *args, "-ac", "1", "-ar", "8000", "-f", "s16le", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        while True:
            buf = p.stdout.read(16000)  # 1 s
            if len(buf) < 2:
                break
            a = np.frombuffer(buf[: len(buf) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768
            out.append(round(20 * float(np.log10(max(1e-6, float(np.sqrt(np.mean(a * a)))))), 1))
    finally:
        p.stdout.close()
        p.wait()
    return out


def backup_graph(backups: list[tuple[Path, float]], t0: float, first: int = 1) -> str:
    """The backups of each device, aligned to the recording (it started at t0) and mixed into [bk]."""
    parts = []
    for i, (_, start) in enumerate(backups):
        off = start - t0
        shift = f"adelay={int(off * 1000)}:all=1" if off > 0 else f"atrim=start={-off:.3f},asetpts=PTS-STARTPTS"
        parts.append(f"[{first + i}:a]aresample=48000,aformat=channel_layouts=stereo,{shift}[b{i}]")
    ins = "".join(f"[b{i}]" for i in range(len(backups)))
    parts.append(f"{ins}amix=inputs={len(backups)}:normalize=0:duration=longest[bk]" if len(backups) > 1
                 else "[b0]anull[bk]")
    return ";".join(parts)


def silent_ranges(browser: list[float], backup: list[float]) -> list[tuple[int, int]]:
    """Stretches (seconds) where the browser's audio is silent for at least MIN_GAP_S and the backup has
    sound at some point: the backup goes there."""
    out, i = [], 0
    while i < len(browser):
        if browser[i] >= SILENT_DB:
            i += 1
            continue
        j = i
        while j < len(browser) and browser[j] < SILENT_DB:
            j += 1
        if j - i >= MIN_GAP_S and any(x > SOUND_DB for x in backup[i:j]):
            out.append((i, j))
        i = j
    if len(out) > MAX_RANGES:  # very choppy: the longest ones
        out = sorted(sorted(out, key=lambda r: r[0] - r[1])[:MAX_RANGES])
    return out


def backup_audio(src: Path, backups: list[tuple[Path, float]], t0: float,
                 video: bool = True) -> tuple[dict | None, list[tuple[int, int]]]:
    """The final sound with the backup where the browser's went silent: (for convert_cmd, stretches) or
    (None, []) if the browser's is fine or the backup has nothing either. video: there is picture (the sound
    is stretched to where the picture reaches: an audio track that was cut ends before the video)."""
    if not backups or not t0:
        return None, []
    inputs = [f for f, _ in backups]
    graph = backup_graph(backups, t0)
    backup = db_per_second([a for f in inputs for a in (*FF_IN, "-i", str(f))] + ["-filter_complex", backup_graph(backups, t0, 0),
                                                                          "-map", "[bk]"])
    if not any(x > SOUND_DB for x in backup):
        return None, []
    if not has_audio(src):  # the recording brought no audio track: it's all backup
        return {"inputs": inputs, "graph": graph + ";[bk]apad[aout]", "pad": True}, [(0, len(backup))]
    browser = db_per_second([*FF_IN, "-i", str(src), "-map", "0:a:0"])
    if video:  # after the browser's track ended, it's silence (up to where the backup reaches)
        browser += [-120.0] * max(0, len(backup) - len(browser))
    ranges = silent_ranges(browser, backup)
    if not ranges:
        mid = sorted(browser)[len(browser) // 2] if browser else None
        print(f"[capture] {src.stem}: the backup was not needed (recording's audio: median {mid} dB)", flush=True)
        return None, []
    on = "+".join(f"between(t,{a},{b})" for a, b in ranges)
    pad = ",apad" if video else ""  # with picture, the sound lasts as long as it does (-shortest)
    graph += (f";[0:a:0]aresample=48000,aformat=channel_layouts=stereo{pad},volume=0:enable='{on}'[ba]"
              f";[bk]volume=0:enable='not({on})'[bb];[ba][bb]amix=inputs=2:normalize=0:duration=first[aout]")
    return {"inputs": inputs, "graph": graph, "pad": video}, ranges


def probe_duration(path: Path) -> float:
    try:
        r = subprocess.run(["ffprobe", *FF_IN, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                           capture_output=True, text=True, timeout=60)
        return float(r.stdout.strip() or 0)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0.0


def probe_sizes(path: Path) -> list[tuple[int, int]]:
    """Sizes the video has throughout the file, looking only at keyframes (fast
    even with an hour-long recording). Fallback for `sizes`: a resumed recording doesn't bring it."""
    try:
        r = subprocess.run(["ffprobe", *FF_IN, "-v", "error", "-select_streams", "v:0", "-skip_frame", "nokey",
                            "-show_entries", "frame=width,height", "-of", "csv=p=0", str(path)],
                           capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.SubprocessError):
        return []
    return parse_sizes(",".join(line.strip().strip(",").replace(",", "x") for line in r.stdout.split() if line.strip()))


def make_thumb(media: Path, out: Path, duration: float):
    """Frame at 10% (max. 30 s), like the thumbnails of imported files."""
    t = min(30.0, duration * 0.1)
    subprocess.run(["ffmpeg", "-y", "-nostdin", "-loglevel", "error", "-ss", f"{t:.2f}", *FF_IN, "-i", str(media),
                    "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "4", str(out)],
                   capture_output=True, timeout=120, check=True)


class Captures:
    def __init__(self, folder_of, backup: "sysaudio.SysAudio | None" = None):
        self.folder_of = folder_of  # (id, library) → that library's library/ folder
        self.backup = backup  # the backup sound in progress (vt/sysaudio.py)
        self._locks: dict[str, asyncio.Lock] = {}
        self._finishing: dict[str, asyncio.Task] = {}

    def _paths(self, cid: str, lib: str | None) -> tuple[Path, Path, Path]:
        d = self.folder_of(cid, lib) / "captures"
        d.mkdir(parents=True, exist_ok=True)
        return d, d / f"{cid}.webm.part", d / f"{cid}.json"

    def _state(self, meta: Path) -> dict:
        return read_json(meta, None) or {"next": 0, "bytes": 0}

    def busy(self, cid: str) -> bool:
        """Is it being received or built? Its files aren't moved in the meantime."""
        lock = self._locks.get(cid)
        return cid in self._finishing or bool(lock and lock.locked())

    def _closed(self, d: Path, cid: str, st: dict, owner: bool) -> bool:
        """Is this recording not the sender's? For a guest, one that wasn't started by a guest; and without its state, a video
        that's already in the folder: it would start from scratch on top of it."""
        if st["next"] and not owner and not st.get("guest"):
            return True
        return not st["next"] and any(f.stem == cid and f.suffix not in (".jpg", ".tmp") for f in d.parent.glob(f"{cid}.*"))

    async def part(self, cid: str, seq: int, body, lib: str | None, query: dict | None = None, owner: bool = True,
                   ours=lambda: True) -> tuple[int, str]:
        """query: the recording's options (OPT_KEYS), to be able to finish it without the page. owner: sent by the owner.
        ours: whether the video still belongs to this library (checked when the part finishes arriving)."""
        data = b""
        async for c in body:
            data += c
            if len(data) > MAX_PART:
                return 413, i18n.t("part too large")
        async with self._locks.setdefault(cid, asyncio.Lock()):
            d, part, meta = self._paths(cid, lib)
            st = self._state(meta)
            if not ours() or self._closed(d, cid, st, owner):
                return 403, i18n.t("No access")
            # finished by the page: nothing is added; by the server: what arrives is added and it's built again
            if st.get("done") and not (st.get("auto") and part.exists()):
                return 200, f"next={st['next']}"
            if seq != st["next"]:
                return (200 if seq < st["next"] else 409), f"next={st['next']}"
            if st["bytes"] + len(data) > MAX_CAPTURE or _free(meta.parent) - len(data) < KEEP_FREE:
                return 507, i18n.t("no space left to keep recording")
            await asyncio.to_thread(self._append, part, st["bytes"], data)
            opts = {k: str(v)[:400] for k, v in (query or {}).items() if k in OPT_KEYS} or st.get("opts") or {}
            if seq == 0 and not owner:
                st = {**st, "guest": True}
            st = {**st, "next": seq + 1, "bytes": st["bytes"] + len(data), "at": time.time(), "opts": opts}
            if st.get("done"):
                st["grew"] = True
            await asyncio.to_thread(write_json, meta, st)
            return 200, f"next={st['next']}"

    @staticmethod
    def _append(part: Path, at: int, data: bytes):
        # what's confirmed rules: if the server went down between writing and noting it, the excess is discarded
        with part.open("r+b" if part.exists() else "wb") as f:
            f.truncate(at)
            f.seek(at)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())

    async def finish(self, cid: str, parts: int, opts: dict, lib: str | None, register, owner: bool = True) -> tuple[int, str]:
        """opts: quality, fps, crop. register(file, thumbnail, duration) adds it to the library."""
        async with self._locks.setdefault(cid, asyncio.Lock()):
            d, part, meta = self._paths(cid, lib)
            st = self._state(meta)
            if self._closed(d, cid, st, owner):
                return 403, i18n.t("No access")
            if st.get("done") and not st.get("grew"):
                if st.get("auto"):  # the page confirms what the server already built: what was received is left over
                    part.unlink(missing_ok=True)
                    sysaudio.drop(d, cid)
                    await asyncio.to_thread(write_json, meta, {k: v for k, v in st.items() if k != "auto"})
                return 200, st["done"]
            if st["next"] < parts:
                return 409, f"next={st['next']}"
            if st["bytes"] == 0:
                return 400, i18n.t("The recording is empty")
            task = self._finishing.get(cid)
            if task is None:
                task = self._finishing[cid] = asyncio.create_task(self._convert(d, part, meta, st, cid, opts, register))
        try:
            return await asyncio.shield(task)
        finally:
            if task.done():
                self._finishing.pop(cid, None)

    async def _convert(self, d: Path, part: Path, meta: Path, st: dict, cid: str, opts: dict, register,
                       auto: bool = False) -> tuple[int, str]:
        lib_dir = d.parent
        out = lib_dir / f"{cid}.{out_ext(opts['quality'])}"
        tmp = out.with_name(out.name + ".tmp")
        sizes = list(opts.get("sizes") or [])
        if opts["quality"] != "audio":
            sizes += [x for x in await asyncio.to_thread(probe_sizes, part) if x not in sizes]
        crop = opts["crop"] if not canvas(sizes, QUALITY[opts["quality"]][0]) else None  # another source: the area no longer applies
        if self.backup and self.backup.recording(cid):  # finishes the backup before using it
            await asyncio.to_thread(self.backup.stop, cid)
        audio, replaced = None, []
        backups = sysaudio.files(d, cid)
        if backups:
            try:
                audio, replaced = await asyncio.to_thread(backup_audio, part, backups, opts.get("t0") or 0.0,
                                                          opts["quality"] != "audio")
            except (OSError, subprocess.SubprocessError) as e:  # without the backup, the video comes out the same
                print(f"[capture] {cid}: sound backup: {e}", flush=True)
        cmd = convert_cmd(part, tmp, opts["quality"], opts["fps"], crop, sizes, audio)
        try:
            r = await asyncio.to_thread(subprocess.run, cmd, capture_output=True, text=True)
            if r.returncode != 0:
                print(f"[capture] {cid}: {r.stderr.strip()[-400:]}", flush=True)
                return 500, i18n.t("Couldn’t assemble the recording’s video")
            tmp.replace(out)
        finally:
            tmp.unlink(missing_ok=True)
        dur = await asyncio.to_thread(probe_duration, out)
        # the backup can keep going a few seconds past the end: what falls outside the video doesn't count
        replaced = [(a, min(b, round(dur, 1))) for a, b in replaced if min(b, dur) - a >= 1]
        if replaced:
            print(f"[capture] {cid}: backup sound for {round(sum(b - a for a, b in replaced))} s "
                  f"({len(replaced)} stretches)", flush=True)
        thumb = lib_dir / f"{cid}.jpg" if opts["quality"] != "audio" else None
        if thumb:
            try:
                await asyncio.to_thread(make_thumb, out, thumb, dur)
            except (OSError, subprocess.SubprocessError):
                thumb = None
        register(out, thumb, dur, replaced=replaced)
        base = {k: v for k, v in st.items() if k not in ("grew", "auto")}
        await asyncio.to_thread(write_json, meta, {**base, "done": out.name, **({"auto": True} if auto else {})})
        if not auto:
            part.unlink(missing_ok=True)  # what was received is already the final video
            sysaudio.drop(d, cid)
        return 200, out.name

    async def sweep(self, folders, register_for, now: float | None = None) -> list[str]:
        """Finishes abandoned recordings (no parts for IDLE_S) and deletes what was received from those the
        server finished more than KEEP_S ago. folders: the library/ folders of each library;
        register_for(id, lib, title, quality) returns the function that adds it to the library."""
        now = now or time.time()
        finished = []
        for lib_dir in folders:
            d = Path(lib_dir) / "captures"
            if not d.is_dir():
                continue
            for meta in d.glob("cap_*.json"):
                cid = meta.stem
                if not ID_RE.fullmatch(cid) or cid in self._finishing:
                    continue
                part = d / f"{cid}.webm.part"
                st = self._state(meta)
                age = now - (st.get("at") or meta.stat().st_mtime)
                if st.get("done") and not st.get("grew"):
                    if st.get("auto") and age > KEEP_S:
                        part.unlink(missing_ok=True)
                        sysaudio.drop(d, cid)
                        write_json(meta, {k: v for k, v in st.items() if k != "auto"})
                    continue
                if age < IDLE_S or not part.exists():
                    continue
                if not st.get("bytes"):  # nothing ever arrived: there's no video to build
                    if age > KEEP_S:
                        meta.unlink(missing_ok=True)
                        part.unlink(missing_ok=True)
                        sysaudio.drop(d, cid)
                    continue
                q = st.get("opts") or {}
                opts = parse_opts(q)
                lib = q.get("lib") or None
                async with self._locks.setdefault(cid, asyncio.Lock()):
                    if self._state(meta) != st:
                        continue  # a part arrived or the page finished it in the meantime
                    task = self._finishing[cid] = asyncio.create_task(self._convert(
                        d, part, meta, st, cid, opts, register_for(cid, lib, q.get("title") or "", opts["quality"]), auto=True))
                try:
                    code, _ = await asyncio.shield(task)
                finally:
                    self._finishing.pop(cid, None)
                if code == 200:
                    finished.append(cid)
                    print(f"[capture] {cid}: finished by the server with {st.get('next', 0)} parts", flush=True)
        return finished

    async def watch(self, folders_of, register_for, every: float = 15):
        """sweep() every `every` seconds while the server runs (what was left over from before a shutdown is
        finished as soon as IDLE_S passes since its last part)."""
        while True:
            try:
                await self.sweep(folders_of(), register_for)
            except Exception as e:  # noqa: BLE001  a broken recording doesn't stop the others or the server
                print(f"[capture] check: {e}", flush=True)
            await asyncio.sleep(every)


def _free(folder: Path) -> int:
    try:
        return shutil.disk_usage(folder).free
    except OSError:
        return 1 << 62  # without being able to measure it, a recording isn't cut
