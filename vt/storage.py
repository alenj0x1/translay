"""Storage: how much each part of Translay takes up and what can be freed (Settings → Storage).

Per library
  media          youtube/ and library/: what was downloaded (or uploaded) for each video. What comes from
                 YouTube or a link can be freed (it's downloaded again when opened or exported): those that were
                 never translated, or one by one from «Largest space use». What was uploaded from the computer can't.
  dubs           audio/: the voice in Spanish, sentence by sentence
  text           transcripts, each video's voices, people, thumbnails and YouTube data
  trash          papelera/ (empties itself after 30 days; here, right away)
  loose          files that no longer belong to any video (a video deleted by hand, a cut
                 download) and .tmp files left over from an interrupted write. Never the
                 transcripts: what was opened without saving it to the library also has them
Across all of Translay
  exports        data/exports: what was exported for download (deleted on its own after 24 h)
  models         Translay's ones in the Hugging Face cache; the active profile's can't be deleted
                 (the others are downloaded again if you change profile or language)
  setup          the desktop app's package cache (only for reinstalling faster).
                 It shares files with the environments (hard links): it counts only what gets freed
  labs           data/labs: development measurements (tools/lab)

On startup the leftover .tmp files are deleted on their own (sweep_tmp); what was exported for download
is cleaned by vt/exporter.py. scan() is fast (walks folders); the install cache is measured separately, in the
background, because it's hundreds of thousands of files. Nothing is deleted without going through free().
"""

import os
import re
import shutil
import threading
import time
from pathlib import Path

from . import i18n, modelset, modelusage
from .exporter import dir_size
from .trash import DIR as TRASH
from .modelusage import VOICE_REPOS  # noqa: F401 (vt/app.py uses it from here)

MEDIA_EXT = {".m4a", ".mp4", ".webm", ".mkv", ".mp3", ".opus", ".ogg", ".wav", ".mov", ".flac", ".aac", ".m4v"}
_TMP = re.compile(r"\.(tmp|part)$|\.[0-9a-f]{8}\.tmp$")
TMP_AGE = 3600  # a .tmp more than an hour old isn't being written by anyone anymore
LARGEST = 40


def known_models() -> dict[str, str]:
    """repo → display name, for everything Translay can download."""
    return {repo: m["label"] for repo, m in modelset.info().items()}


def hub_dir() -> Path:
    from huggingface_hub import constants
    return Path(constants.HF_HUB_CACHE)


model_path = modelset.path


def install_cache() -> Path | None:
    """The desktop app's uv cache (next to its environments, TRANSLAY_VENVS)."""
    venvs = os.environ.get("TRANSLAY_VENVS")
    return Path(venvs).parent / "cache" if venvs else None


def unique_size(p: Path) -> int:
    """Bytes freed by deleting p: without the files that are also linked elsewhere."""
    total = 0
    for root, _, files in os.walk(p):
        for f in files:
            try:
                st = os.stat(os.path.join(root, f))
            except OSError:
                continue
            if st.st_nlink <= 1:
                total += st.st_size
    return total


def _files(d: Path):
    try:
        with os.scandir(d) as it:
            for e in it:
                if e.is_file(follow_symlinks=False):
                    yield e
    except OSError:
        return


class Storage:
    def __init__(self, data: Path, vaults, processor=None, exporter=None, in_use=lambda: set()):
        self.data, self.vaults, self.processor, self.exporter = data, vaults, processor, exporter
        self.in_use = in_use  # repos the active profile uses
        self._install: dict = {"bytes": None, "at": 0.0}
        self._lock = threading.Lock()

    # ------------------------------------------------------------- measure
    def _busy(self, vid: str) -> bool:
        """In the queue or in an export that hasn't finished yet: its original isn't touched."""
        if self.exporter and vid in self.exporter.busy_videos():
            return True
        j = self.processor._job(vid) if self.processor else None
        return bool(j and j.get("state") not in ("done", "error", "downloaded"))

    def _vault(self, v) -> dict:
        videos = v.library.data["videos"]
        transcripts = {p.stem for p in (v.root / "transcripts").glob("*.json") if "." not in p.stem}
        used: dict[str, str] = {}  # file name in youtube/ or library/ → video
        for vid, x in videos.items():
            for f in ("media", "audio", "thumb"):
                if x.get(f):
                    used[Path(x[f].split("?")[0]).name] = vid
        media = {"bytes": 0, "count": 0}
        text = {"bytes": 0}
        free = {"bytes": 0, "count": 0}
        loose = {"bytes": 0, "count": 0}
        per_video: dict[str, int] = {}
        now = time.time()
        for sub in ("youtube", "library"):
            for e in _files(v.root / sub):
                size = e.stat().st_size
                ext = os.path.splitext(e.name)[1].lower()
                if _TMP.search(e.name):
                    if now - e.stat().st_mtime > TMP_AGE:
                        loose["bytes"] += size
                        loose["count"] += 1
                    continue
                if ext not in MEDIA_EXT:
                    text["bytes"] += size  # thumbnails and YouTube data
                    continue
                vid = used.get(e.name)
                if vid is None:  # of no video (what's being downloaded isn't counted)
                    stem = e.name.split(".")[0]
                    if not self._busy("yt_" + stem) and not self._busy(stem) and now - e.stat().st_mtime > TMP_AGE:
                        loose["bytes"] += size
                        loose["count"] += 1
                    continue
                media["bytes"] += size
                media["count"] += 1
                per_video[vid] = per_video.get(vid, 0) + size
        # the ones that can be freed: from YouTube or a link, neither translated nor transcribed, not in the queue
        largest = []
        for vid, size in per_video.items():
            x = videos[vid]
            if x.get("source") not in ("youtube", "link"):
                continue
            done = vid in transcripts
            if not done and not self._busy(vid):
                free["bytes"] += size
                free["count"] += 1
            largest.append({"video": vid, "vault": v.id, "title": x.get("title") or vid, "bytes": size,
                            "duration": x.get("duration") or 0, "translated": done})
        dubs = dir_size(v.root / "audio") if (v.root / "audio").exists() else 0
        # dubs of videos that are no longer there (neither in the library nor with their transcript)
        for d in self._orphan_dubs(v, videos, transcripts):
            n = dir_size(d)
            dubs -= n
            loose["bytes"] += n
            loose["count"] += 1
        for sub in ("transcripts", "voices", "people"):
            if (v.root / sub).exists():
                text["bytes"] += dir_size(v.root / sub)
        for e in _files(v.root):  # library.json.<x>.tmp and similar
            if _TMP.search(e.name) and now - e.stat().st_mtime > TMP_AGE:
                loose["bytes"] += e.stat().st_size
                loose["count"] += 1
        trash = dir_size(v.root / TRASH) if (v.root / TRASH).exists() else 0
        return {"id": v.id, "name": v.name, "path": str(v.root),
                "media": media, "free": free, "dubs": {"bytes": dubs}, "text": text,
                "trash": {"bytes": trash}, "loose": loose, "largest": largest}

    def scan(self) -> dict:
        libs = [self._vault(v) for v in self.vaults.all()]
        largest = sorted((x for lib in libs for x in lib.pop("largest")), key=lambda x: -x["bytes"])[:LARGEST]
        in_use = self.in_use()
        usage = modelusage.snapshot()
        models = []
        from .llm import MODELS as AGENT
        agent = {m.repo for m in AGENT.values()}
        for repo, info in modelset.info().items():
            p = model_path(repo)
            if p.exists():
                models.append({"repo": repo, **info, "bytes": dir_size(p), "in_use": repo in in_use, "agent": repo in agent,
                               "used": usage["used"].get(repo), "downloaded": p.stat().st_mtime})
        # in use; then what was used at some point (most recent first); at the end what was never used, by size
        models.sort(key=lambda m: (not m["in_use"], m["used"] is None, -(m["used"] or 0), -m["bytes"]))
        extra = {}
        if (self.data / "exports").exists():
            extra["exports"] = dir_size(self.data / "exports")
        if (self.data / "labs").exists():
            extra["labs"] = dir_size(self.data / "labs")
        if (self.data / "yt-session").exists():
            extra["session"] = dir_size(self.data / "yt-session")
        cache = install_cache()
        install = None
        if cache and cache.exists():
            install = self._install["bytes"]
            if install is None or time.time() - self._install["at"] > 600:
                install = None  # measured in the background (measure_install)
        disks = {}
        for p in [self.data, *[Path(lib["path"]) for lib in libs], hub_dir()] + ([cache] if cache else []):
            try:
                drive = Path(p).resolve().anchor or "/"
                if drive not in disks:
                    u = shutil.disk_usage(drive)
                    disks[drive] = {"path": drive, "total": u.total, "free": u.free}
            except OSError:
                pass
        return {"type": "storage", "usage_since": usage["since"], "libraries": libs, "largest": largest, "models": models, "extra": extra,
                "install": install, "has_install": bool(cache and cache.exists()), "disks": list(disks.values()),
                "at": time.time()}

    def measure_install(self) -> int | None:
        cache = install_cache()
        if not cache or not cache.exists():
            return None
        with self._lock:
            if self._install["bytes"] is None or time.time() - self._install["at"] > 600:
                self._install = {"bytes": unique_size(cache), "at": time.time()}
        return self._install["bytes"]

    def sweep_tmp(self) -> int:
        """On startup: the .tmp files of interrupted writes (library.json.<x>.tmp…) that are more than an hour old."""
        n = 0
        for v in self.vaults.all():
            for e in _files(v.root):
                if _TMP.search(e.name) and time.time() - e.stat().st_mtime > TMP_AGE:
                    try:
                        os.unlink(e.path)
                        n += 1
                    except OSError:
                        pass
        return n

    # ------------------------------------------------------------- free
    def free(self, what: str, vault: str = "", videos: list[str] | None = None, repo: str = "") -> int:
        """Deletes one thing and returns the bytes freed. what: untranslated · videos · loose · trash ·
        exports · labs · model · unused_models · install."""
        if what in ("untranslated", "videos"):
            return self._free_media(what, vault, videos or [])
        if what == "loose":
            return sum(self._free_loose(v) for v in self.vaults.all() if not vault or v.id == vault)
        if what == "trash":
            from .trash import Trash
            freed = 0
            for v in self.vaults.all():
                if not vault or v.id == vault:
                    before = dir_size(v.root / TRASH) if (v.root / TRASH).exists() else 0
                    Trash(v.root, main=v.main).purge(everything=True)
                    freed += before - (dir_size(v.root / TRASH) if (v.root / TRASH).exists() else 0)
            return freed
        if what == "exports":
            return self.exporter.sweep(everything=True) if self.exporter else 0
        if what == "labs":
            return self._rmtree(self.data / "labs")
        if what == "unused_models":  # all the ones the running profile doesn't use
            from .llm import MODELS as AGENT  # the agent's don't depend on the profile: they're deleted one by one
            in_use = self.in_use() | {m.repo for m in AGENT.values()}
            return sum(modelset.remove(r) for r in known_models() if r not in in_use)
        if what == "model":
            if repo not in known_models() or repo in self.in_use():
                raise ValueError(i18n.t("The model is in use"))
            return self._rmtree(model_path(repo))
        if what == "install":
            cache = install_cache()
            if not cache:
                raise ValueError(i18n.t("Only available in the desktop app"))
            freed = unique_size(cache) if cache.exists() else 0
            shutil.rmtree(cache, ignore_errors=True)
            cache.mkdir(parents=True, exist_ok=True)
            self._install = {"bytes": 0, "at": time.time()}
            return freed
        raise ValueError(i18n.t("Nothing was specified to free up"))

    def _orphan_dubs(self, v, videos, transcripts) -> list[Path]:
        d = v.root / "audio"
        return [x for x in (d.iterdir() if d.is_dir() else [])
                if x.is_dir() and x.name not in videos and x.name not in transcripts and not self._busy(x.name)]

    @staticmethod
    def _rmtree(p: Path) -> int:
        if not p.exists():
            return 0
        n = dir_size(p)
        shutil.rmtree(p, ignore_errors=True)
        return n - (dir_size(p) if p.exists() else 0)

    def _free_media(self, what: str, vault: str, only: list[str]) -> int:
        """Deletes the copy on the computer (the video stays in the library and is downloaded again when opened)."""
        freed = 0
        for v in self.vaults.all():
            if vault and v.id != vault:
                continue
            videos = v.library.data["videos"]
            transcripts = {p.stem for p in (v.root / "transcripts").glob("*.json")}
            changes = {}
            for vid, x in list(videos.items()):
                if not x.get("media") or x.get("source") not in ("youtube", "link") or self._busy(vid):
                    continue
                if what == "videos" and vid not in only:
                    continue
                if what == "untranslated" and vid in transcripts:
                    continue
                kept = False
                for f in {x.get("media"), x.get("audio")} - {None, ""}:
                    p = v.file(f)
                    if p and p.is_file() and p.suffix.lower() in MEDIA_EXT:
                        try:
                            size = p.stat().st_size
                            p.unlink()
                            freed += size
                        except OSError:  # in use (it's playing): it stays, and the video keeps using it
                            kept = True
                if not kept:
                    changes[vid] = {"media": "", "audio": "", "audio_only": False}
            if changes:
                v.library.set_fields(changes)
        return freed

    def _free_loose(self, v) -> int:
        freed = 0
        now = time.time()
        videos = v.library.data["videos"]
        used = {Path(x[f].split("?")[0]).name for x in videos.values() for f in ("media", "audio", "thumb") if x.get(f)}

        def rm(p: Path):
            nonlocal freed
            try:
                n = dir_size(p)
                shutil.rmtree(p) if p.is_dir() else p.unlink()
                freed += n
            except OSError:
                pass

        for sub in ("youtube", "library"):
            for e in _files(v.root / sub):
                old = now - e.stat().st_mtime > TMP_AGE
                ext = os.path.splitext(e.name)[1].lower()
                stem = e.name.split(".")[0]
                if _TMP.search(e.name) and old:
                    rm(Path(e.path))
                elif ext in MEDIA_EXT and e.name not in used and old \
                        and not self._busy("yt_" + stem) and not self._busy(stem):
                    rm(Path(e.path))
        for d in self._orphan_dubs(v, videos, {p.stem for p in (v.root / "transcripts").glob("*.json")}):
            rm(d)
        for e in _files(v.root):
            if _TMP.search(e.name) and now - e.stat().st_mtime > TMP_AGE:
                rm(Path(e.path))
        return freed
