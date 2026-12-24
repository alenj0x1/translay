"""YouTube videos: local download with yt-dlp to process them like a file.

They're saved in data/youtube/<id>.mp4 (H.264 + AAC, up to 720p, playable in
any browser) and <id>.m4a (audio only, light: it's what the browser
decodes to process ahead of playback). If they already exist, they aren't
downloaded again.
"""

import re
import subprocess
import threading
import urllib.error
from collections import defaultdict
from pathlib import Path

from . import clean, i18n, jsonio, ytsession
from .clean import FF_IN
from .links import BadLink

_ID = re.compile(r"(?:v=|youtu\.be/|shorts/|embed/|live/)([A-Za-z0-9_-]{11})")
_LIST = re.compile(r"[?&]list=([A-Za-z0-9_-]{10,})")


def playlist_id(url: str) -> str | None:
    """Playlist id from the link. Automatic mixes (RD…) are infinite: they don't count."""
    m = _LIST.search(url.strip())
    return m.group(1) if m and not m.group(1).startswith(("RD", "UL")) else None


def video_id(url: str) -> str | None:
    url = url.strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", url):
        return url
    m = _ID.search(url)
    return m.group(1) if m else None


class _Log:
    """Silent yt-dlp logger; it only handles the expired-cookies warning."""

    def __init__(self, session):
        self.session = session

    def debug(self, msg):
        pass

    info = debug

    def warning(self, msg):
        if "cookies are no longer valid" in msg:
            self.session.mark_stale()

    def error(self, msg):
        pass


class YouTube:
    def __init__(self, root: Path, cookies: Path | None = None):
        self.root = root
        self.cookies = cookies or root.parent / "cookies.txt"  # global (data/), not per library
        self.root.mkdir(parents=True, exist_ok=True)
        # the same video isn't downloaded twice at once (the queue and whoever opens it)
        self._locks: dict[str, threading.Lock] = defaultdict(threading.Lock)

    def paths(self, vid: str) -> tuple[Path, Path]:
        return self.root / f"{vid}.mp4", self.root / f"{vid}.m4a"

    def fetch(self, url: str, progress=None, session: str = "none", audio_only: bool = False,
              careful: bool = False) -> dict:
        """Downloads (if needed) and returns {id, title, duration, video, audio}.

        `progress(stage, fraction)` is called from this thread during the download."""

        vid = video_id(url)
        if not vid:
            raise ValueError(i18n.t("not a YouTube link"))
        self.careful = careful  # pauses between requests only in careful mode (8 s vs 3 s per video)
        with self._locks[vid]:
            return self._fetch(vid, progress, session, audio_only)

    def describe(self, vid: str, session: str = "none") -> bool:
        """The description, tags and chapters of a video downloaded before they were saved: that's where the names for the
        final pass review come from (vt/names.py). Without a connection or with YouTube blocked, the review goes on
        without them."""
        import json

        meta = self.root / f"{vid}.json"
        with self._locks[vid]:
            try:
                data = jsonio.parse(meta.read_bytes().decode("utf-8-sig"))
                if "description" in data:
                    return False
                data.update(self._extras(vid, download=False, session=session))
                jsonio.write_atomic(meta, json.dumps(data, ensure_ascii=False))
                return True
            except FileNotFoundError:  # from another library, or a file from the computer
                return False
            except Exception as e:  # noqa: BLE001 — the names help; they never stop the pass
                print(f"[youtube] {vid}: no description ({e})", flush=True)
                return False

    def _fetch(self, vid: str, progress, session: str, audio_only: bool = False) -> dict:
        """audio_only: only the original audio track (.m4a): much faster; the full
        video is downloaded later if needed (when exporting it)."""
        import json

        mp4, m4a = self.paths(vid)
        meta = self.root / f"{vid}.json"
        if m4a.exists() and meta.exists() and (mp4.exists() or audio_only):
            try:
                data = jsonio.parse(meta.read_bytes().decode("utf-8-sig"))
            except ValueError:  # damaged (a power cut with an earlier version): its data is requested again
                jsonio.note(meta, "broken", jsonio.set_aside([meta]), kind="youtube")
                data = {"id": vid, "video": f"/media/yt/{vid}.mp4" if mp4.exists() else "",
                        "audio": f"/media/yt/{vid}.m4a"}
            if "categories" not in data or not (self.root / f"{vid}.jpg").exists():
                data.update(self._extras(vid, download=False))  # downloaded before there were thumbnails
                jsonio.write_atomic(meta, json.dumps(data, ensure_ascii=False))
            if not mp4.exists():
                data.update(video="", audio_only=True)
            return clean.fetched(data, vid)

        # visible stages: searching → video → audio → merging → preparing → done
        def hook(d):
            if not progress:
                return
            title = (d.get("info_dict") or {}).get("title")
            # yt-dlp downloads video and audio separately: they're told apart by the file
            kind = "audio" if str(d.get("filename", "")).endswith((".m4a", ".webm.part", ".m4a.part")) else "video"
            if d.get("status") == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                progress(kind, d.get("downloaded_bytes", 0) / total if total else 0.0, title,
                         {"speed": d.get("speed") or 0, "eta": d.get("eta"), "done": d.get("downloaded_bytes", 0), "total": total})
            elif d.get("status") == "finished":
                progress(kind, 1.0, title)

        def pp_hook(d):
            if progress and d.get("postprocessor") == "Merger":
                progress("merging", 0.0 if d.get("status") == "started" else 1.0, None)

        if audio_only:
            info = self._extras(vid, download=True, hook=hook, session=session, audio_only=True)
            data = {"id": vid, "video": "", "audio": f"/media/yt/{vid}.m4a", "audio_only": True, **info}
            jsonio.write_atomic(meta, json.dumps(data, ensure_ascii=False))
            if progress:
                progress("done", 1.0, info["title"])
            return data

        info = self._extras(vid, download=True, hook=hook, pp_hook=pp_hook, session=session)
        if progress:
            progress("preparing", 0.0, info["title"])
        # separate audio track, without re-encoding
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *FF_IN, "-i", str(mp4), "-vn", "-c:a", "copy", str(m4a)],
                       check=True)
        data = {"id": vid, "video": f"/media/yt/{vid}.mp4", "audio": f"/media/yt/{vid}.m4a", **info}
        jsonio.write_atomic(meta, json.dumps(data, ensure_ascii=False))
        if progress:
            progress("done", 1.0, info["title"])
        return data

    @staticmethod
    def quick_info(vid: str) -> dict:
        """Title and channel instantly (YouTube's public oEmbed), without downloading."""
        import json
        import urllib.parse
        import urllib.request

        url = "https://www.youtube.com/oembed?format=json&url=" + urllib.parse.quote(
            f"https://www.youtube.com/watch?v={vid}")
        try:
            with urllib.request.urlopen(url, timeout=8) as r:
                d = json.loads(r.read().decode("utf-8"))
            return {"id": vid, "title": d.get("title") or vid, "channel": d.get("author_name") or ""}
        except Exception:
            return {"id": vid, "title": vid, "channel": ""}

    def playlist(self, url: str, session: str = "none") -> dict:
        """Title, channel and videos of a playlist (without downloading anything)."""
        import yt_dlp

        pid = playlist_id(url)
        if not pid:
            raise ValueError(i18n.t("not a playlist link"))
        opts = {"extract_flat": "in_playlist", "quiet": True, "no_warnings": True,
                "js_runtimes": {"node": {}}, **self._session_opts(session)}
        with self._ydl(opts, session) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/playlist?list={pid}", download=False)
        entries, seen = [], set()
        for e in info.get("entries") or []:
            vid = (e or {}).get("id") or ""
            if len(vid) != 11 or vid in seen or (e.get("title") or "").startswith(("[Private", "[Deleted")):
                continue
            seen.add(vid)
            entries.append({"id": vid, "title": e.get("title") or vid, "duration": e.get("duration") or 0,
                            "channel": e.get("channel") or e.get("uploader") or "",
                            "thumb": f"/thumb/yt/{vid}.jpg"})
        if not entries:
            raise ValueError(i18n.t("the playlist is empty or private"))
        return {"id": pid, "title": info.get("title") or "Playlist",
                "channel": info.get("channel") or info.get("uploader") or "",
                "url": f"https://www.youtube.com/playlist?list={pid}", "entries": entries}

    def channel_art(self, vid: str, out: Path, session: str = "none") -> dict:
        """Avatar and banner of a video's channel → out/<name>_avatar.jpg and _banner.jpg.

        Two queries (the video, to know its channel, and the channel's page); it's called
        only once per channel and stays on the computer."""
        import urllib.request
        import yt_dlp

        base = {"quiet": True, "no_warnings": True, "skip_download": True, "js_runtimes": {"node": {}},
                **self._session_opts(session)}
        with self._ydl({**base, "noplaylist": True}, session) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={vid}", download=False, process=False)
        url = info.get("channel_url") or (f"https://www.youtube.com/channel/{info['channel_id']}" if info.get("channel_id") else "")
        if not url:
            raise ValueError(i18n.t("the video doesn’t say which channel it belongs to"))
        with self._ydl({**base, "extract_flat": True, "playlist_items": "0"}, session) as ydl:
            ch = ydl.extract_info(url, download=False)
        thumbs = {t.get("id"): t.get("url") for t in ch.get("thumbnails") or [] if t.get("url")}
        got = {}
        for kind, keys in (("avatar", ("avatar_uncropped",)), ("banner", ("banner_uncropped",))):
            src = next((thumbs[k] for k in keys if k in thumbs), None)
            if not src:
                continue
            raw = out.with_name(f"{out.name}_{kind}.part")
            with urllib.request.urlopen(src, timeout=15) as r:
                raw.write_bytes(r.read(8 << 20))
            dst = out.with_name(f"{out.name}_{kind}.jpg")
            # to JPG and a reasonable size (the original banner is up to 2560 px; the avatar, 900)
            scale = "scale='min(1600,iw)':-2" if kind == "banner" else "scale='min(256,iw)':-2"
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *FF_IN, "-i", str(raw), "-vf", scale, "-q:v", "3", str(dst)], check=False)
            raw.unlink(missing_ok=True)
            if dst.exists():
                got[kind] = dst
        return got

    def _session_opts(self, session: str) -> dict:
        """The person's YouTube session, only if they chose it in Settings: the connected
        account (vt/ytsession.py, its cookies are loaded in memory in _ydl), their
        browser (Firefox can be read while open; Chrome-type ones lock their
        cookies while they're open) or a cookies.txt exported to data/."""
        if session == "account":
            if not ytsession.get(self.cookies.parent).connected():
                raise FileNotFoundError("youtube account")
            # yt-dlp warns (warning) if YouTube considered the cookies expired: they're renewed before the next one
            return {"no_warnings": False, "logger": _Log(ytsession.get(self.cookies.parent))}
        if session == "file":
            path = self.cookies
            if not path.exists():
                raise FileNotFoundError("cookies.txt")
            return {"cookiefile": str(path)}
        if session in ("firefox", "brave", "chrome", "edge"):
            return {"cookiesfrombrowser": (session,)}
        return {}

    def _ydl(self, opts: dict, session: str):
        """yt_dlp.YoutubeDL with the connected account, if it's the chosen session."""
        import yt_dlp

        ydl = yt_dlp.YoutubeDL(opts)
        if session == "account":
            for c in ytsession.get(self.cookies.parent).jar():
                ydl.cookiejar.set_cookie(c)
        return ydl

    def _extras(self, vid: str, download: bool, hook=None, pp_hook=None, session: str = "none",
                audio_only: bool = False) -> dict:
        """Title, channel, categories, duration, thumbnail (JPG), description, tags and chapters of the video."""
        import yt_dlp

        opts = {
            # H.264 + AAC: plays in the browser without re-encoding
            # video: H.264 + AAC up to 720p · audio only: the original track (m4a; if not, it's converted)
            "format": "ba[ext=m4a]/ba" if audio_only else "bv*[height<=720][vcodec^=avc1]+ba[ext=m4a]/b[ext=mp4][height<=720]/b",
            **({} if audio_only else {"merge_output_format": "mp4"}),
            "outtmpl": str(self.root / "%(id)s.%(ext)s"),
            "js_runtimes": {"node": {}},
            "progress_hooks": [hook] if hook else [],
            "postprocessor_hooks": [pp_hook] if pp_hook else [],
            "writethumbnail": True,
            "postprocessors": [{"key": "FFmpegThumbnailsConvertor", "format": "jpg"}]
            + ([{"key": "FFmpegExtractAudio", "preferredcodec": "m4a"}] if audio_only else []),
            "skip_download": not download,
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "sleep_interval_requests": 1 if getattr(self, "careful", False) else 0,  # careful: no bursts
            **self._session_opts(session),
        }
        with self._ydl(opts, session) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={vid}", download=True)
        thumb = self.root / f"{vid}.jpg"
        if not thumb.exists():  # without a download, yt-dlp doesn't convert the thumbnail (it stays webp/png)
            for src in self.root.glob(f"{vid}.*"):
                if src.suffix.lower() in (".webp", ".png", ".jpeg"):
                    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *FF_IN, "-i", str(src), str(thumb)], check=False)
                    if thumb.exists():
                        src.unlink(missing_ok=True)
                    break
        return {"title": info.get("title") or vid, "channel": info.get("channel") or "",
                "categories": info.get("categories") or [], "duration": info.get("duration") or 0,
                "thumb": f"/media/yt/{vid}.jpg" if thumb.exists() else "", **names_info(info)}


def names_info(info: dict) -> dict:
    """What vt/names.py reads to know which names are said in the video: the description, tags and
    chapters (trimmed: the description can be very long)."""
    return {"description": (info.get("description") or "")[:5000],
            "tags": [str(t)[:60] for t in (info.get("tags") or [])[:40]],
            "chapters": [{"t": round(float(c.get("start_time") or 0), 2), "title": str(c.get("title") or "")[:120]}
                         for c in (info.get("chapters") or [])[:80]]}


def friendly_error(e: Exception, session: str = "none") -> str:
    """A clear message (and what to do) instead of yt-dlp's raw error."""
    msg = str(e)
    browser = {"brave": "Brave", "chrome": "Chrome", "edge": "Edge", "firefox": "Firefox"}.get(session, session)
    if "confirm you" in msg and "bot" in msg:
        if session == "none":
            return i18n.t("YouTube asked to verify you’re not a bot. Connect your YouTube account in Settings → "
                          "YouTube, or wait a few hours.")
        if session == "account":
            return i18n.t("YouTube is still asking for verification with your connected account. Wait a few hours "
                          "or reconnect it in Settings → YouTube.")
        return i18n.t("YouTube is still asking for verification with the {browser} session. Make sure you’re signed "
                      "in to YouTube in that browser.", browser=browser)
    if "Could not copy" in msg and "cookie" in msg:
        return i18n.t("Couldn’t read the {browser} session. Chromium-based browsers lock their cookies while open. "
                      "Close it during the download, use Firefox, or export a cookies.txt.",
                      browser=browser)
    if "decrypt" in msg.lower() or "app-bound" in msg.lower():
        return i18n.t("{browser} encrypts its cookies and they can’t be read from here. Use Firefox or export a "
                      "cookies.txt (Settings → “cookies.txt file”).", browser=browser)
    if "confirm your age" in msg:
        return (i18n.t("The video is age-restricted. Connect your YouTube account (Settings → YouTube).")
                if session != "account" else i18n.t("The video is age-restricted and your account can’t watch it."))
    if isinstance(e, FileNotFoundError) and "youtube account" in msg:
        return i18n.t("The YouTube account isn’t connected. Connect it in Settings → YouTube.")
    if isinstance(e, FileNotFoundError) and "cookies.txt" in msg:
        return i18n.t("The data/cookies.txt file is missing (export it from your browser while signed in to YouTube).")
    if "playlist" in msg.lower() and ("does not exist" in msg or "private" in msg.lower()):
        return i18n.t("The playlist doesn’t exist or is private.")
    if "Private video" in msg:
        return i18n.t("The video is private: only the person who uploaded it can watch it.")
    if _MEMBERS in msg.lower() or "join this channel" in msg.lower():
        return i18n.t("The video is for channel members only.")
    if "Video unavailable" in msg:
        return i18n.t("The video isn’t available (removed or restricted).")
    if isinstance(e, urllib.error.HTTPError) and e.code in (401, 403, 404, 410):
        return i18n.t("Couldn’t open the link. It may be private, require an account, or have been removed.")
    return msg[:300]


_MEMBERS = "members-only"
_PERMANENT = ("Private video", "Video unavailable", "confirm your age", "members-only", "join this channel")


def permanent_error(e: Exception) -> bool:
    """An error that retrying doesn't fix (private, deleted, members only, age
    restricted, a link that requires an account): the video goes to error instantly and it's reported, instead of
    retrying 3 times in silence."""
    if isinstance(e, urllib.error.HTTPError):
        return e.code in (401, 403, 404, 410)
    if isinstance(e, BadLink):
        return True
    msg = str(e).lower()
    return any(k.lower() in msg for k in _PERMANENT)
