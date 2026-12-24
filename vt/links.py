"""Videos from shared links (for now, Dropbox): downloaded like an imported file.

They stay at <library>/library/lk_<fingerprint>.<ext> together with their audio (.m4a, without
re-encoding if it is already AAC) and a thumbnail (.jpg) taken from the video itself. The
fingerprint comes from the link without its tracking parameters, so the same link
pasted twice is the same video.
"""

import hashlib
import json
import re
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path

from . import clean, i18n, jsonio
from .clean import FF_IN

MEDIA_EXTS = {"mp4", "m4v", "webm", "mkv", "mov", "avi", "ts", "flv", "wmv", "3gp", "mpg", "mpeg",
              "mp3", "m4a", "wav", "ogg", "opus", "flac", "aac"}
_DROPBOX = re.compile(r"^(?:www\.|dl\.)?dropbox(?:usercontent)?\.com$", re.I)


class BadLink(ValueError):
    """The link is no good (it asks for an account, it is something else): retrying doesn't fix it (vt/youtube.py · permanent_error)."""


def parse(url: str) -> dict | None:
    """Dropbox link to a file → {id, url, direct, name}; None if it isn't one.

    Raises ValueError if it is from Dropbox but doesn't point to a video (e.g. a folder)."""
    u = urllib.parse.urlsplit(url.strip())
    if not _DROPBOX.match(u.hostname or ""):
        return None
    q = urllib.parse.parse_qs(u.query)
    parts = [urllib.parse.unquote(p) for p in u.path.split("/") if p]
    # /scl/fi/<id>/<file> · /scl/fo/<id>/<key>/<file> · /s/<id>/<file>
    name = parts[-1] if len(parts) >= 3 else ""
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext not in MEDIA_EXTS:
        raise ValueError(i18n.t("The Dropbox link isn't for a video. Open the video and copy its link"))
    keep = {k: q[k][0] for k in ("rlkey",) if k in q}  # without "st", "e" or "dl": they change every time
    clean = urllib.parse.urlunsplit(("https", "www.dropbox.com", u.path, urllib.parse.urlencode(keep), ""))
    direct = urllib.parse.urlunsplit(("https", "www.dropbox.com", u.path,
                                      urllib.parse.urlencode({**keep, "dl": "1"}), ""))
    vid = "lk_" + hashlib.sha1(clean.encode()).hexdigest()[:16]
    return {"id": vid, "url": clean, "direct": direct, "name": name.rsplit(".", 1)[0], "ext": ext}


def link_id(url: str) -> str | None:
    try:
        p = parse(url)
    except ValueError:
        return None
    return p["id"] if p else None


class Links:
    def __init__(self, root: Path):
        self.root = root  # <library>/library: the same files as what is imported from the computer

    def fetch(self, vid: str, url: str, progress=None, audio_only: bool = False) -> dict:
        """Downloads (if needed) and returns {title, duration, video, audio, thumb, audio_only}.

        `progress(stage, fraction, title, stats)` as in vt/youtube.py. With audio_only the
        whole file is still downloaded (Dropbox doesn't give audio alone) and only the .m4a is kept."""
        p = parse(url)
        if not p or p["id"] != vid:
            raise BadLink(i18n.t("the link doesn't match this video"))
        self.root.mkdir(parents=True, exist_ok=True)
        media, m4a, thumb = self.root / f"{vid}.{p['ext']}", self.root / f"{vid}.m4a", self.root / f"{vid}.jpg"
        meta = self.root / f"{vid}.json"
        if m4a.exists() and meta.exists() and (media.exists() or audio_only):
            data = jsonio.parse(meta.read_text(encoding="utf-8"))
            if not media.exists():
                data.update(video="", audio_only=True)
            return clean.fetched(data, vid)

        title = p["name"]
        if not media.exists():
            self._download(p["direct"], media, lambda f, s=None: progress and progress("video", f, title, s))
        if progress:
            progress("preparing", 0.0, title)
        duration = _duration(media)
        if p["ext"] != "m4a":
            # separate audio track: direct copy if it is AAC; if not, converted
            r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *FF_IN, "-i", str(media), "-vn", "-c:a", "copy", str(m4a)],
                               capture_output=True)
            if r.returncode != 0 or not m4a.exists() or m4a.stat().st_size == 0:
                subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *FF_IN, "-i", str(media), "-vn", "-c:a", "aac",
                                "-b:a", "160k", str(m4a)], check=True)
        if not thumb.exists():
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", str(min(10.0, duration * 0.1)), *FF_IN, "-i", str(media),
                            "-frames:v", "1", "-vf", "scale='min(640,iw)':-2", "-q:v", "4", str(thumb)], check=False)
        has_video = thumb.exists()  # an .mp3 or .wav gives no thumbnail: it is audio only
        data = {"id": vid, "title": title, "duration": duration, "source_url": p["url"],
                "video": f"/media/lib/{media.name}" if has_video else "", "audio": f"/media/lib/{m4a.name}",
                "thumb": f"/media/lib/{thumb.name}" if has_video else ""}
        if audio_only or not has_video:
            if media != m4a:
                media.unlink(missing_ok=True)  # audio only: the full video isn't kept
            data.update(video="", audio_only=True)
        jsonio.write_atomic(meta, json.dumps(data, ensure_ascii=False))
        if progress:
            progress("done", 1.0, title)
        return data

    @staticmethod
    def _download(url: str, out: Path, progress):
        tmp = out.with_suffix(".part")
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                if "text/html" in (r.headers.get("Content-Type") or ""):
                    raise BadLink(i18n.t("Dropbox didn't deliver the file: check that the link is public"))
                total = int(r.headers.get("Content-Length") or 0)
                done, t0, last = 0, time.time(), 0.0
                with tmp.open("wb") as f:
                    while chunk := r.read(1 << 20):
                        f.write(chunk)
                        done += len(chunk)
                        now = time.time()
                        if now - last > 0.5:
                            last = now
                            speed = done / max(now - t0, 1e-3)
                            progress(done / total if total else 0.0,
                                     {"speed": speed, "eta": (total - done) / speed if total and speed else None,
                                      "done": done, "total": total})
            if total and done < total:
                raise ConnectionError(i18n.t("the download was cut off"))
            tmp.replace(out)
            progress(1.0)
        finally:
            tmp.unlink(missing_ok=True)  # cut off: no half-written file is left


def _duration(path: Path) -> float:
    r = subprocess.run(["ffprobe", *FF_IN, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                       capture_output=True, text=True)
    try:
        return round(float(r.stdout.strip()), 2)
    except ValueError:
        return 0.0
