"""What arrives from the page over HTTP (PUT): the copy of a local file, its thumbnail and a recording in parts.

The guard (vt/api.py, make_guard) decides which library each upload belongs to and whether the sender may; here it is
written to that same one (`req.vault`), without looking it up again. An upload can take hours: on finishing it is checked that it is still valid.
"""

import re
import time
import uuid
from pathlib import Path

from . import capture, i18n
from .capture import Captures

MEDIA_EXTS = {"mp4", "m4v", "webm", "mkv", "mov", "avi", "ts", "flv", "wmv", "3gp", "mpg", "mpeg", "mp3", "m4a", "wav", "ogg", "opus", "flac", "aac"}


class Uploads:
    def __init__(self, vaults, prefs, notify, backup=None):
        self.vaults, self.prefs, self.notify = vaults, prefs, notify
        self.processor = None  # the queue (vt/app.py connects it when it exists)
        self.captures = Captures(lambda cid, lib: (vaults.get(lib) or vaults.main).root / "library", backup=backup)
        vaults.in_use = self.captures.busy

    def routes(self) -> dict:
        return {"/api/upload/": self.media, "/api/thumb/": self.thumb, "/api/capture/": self.capture}

    def _still(self, vid: str, req, what: str) -> bool:
        """When an upload finishes arriving: is what was authorized at the start still valid? Meanwhile the video may have
        ended up in another library, or received its file."""
        return self.vaults.home(vid, req.vault.id) is req.vault and (req.owner or not req.vault.taken(vid, what))

    async def media(self, rest, req, body):
        """Copy of a local file, to watch it again from the library."""
        vid = rest  # the same address the permission check reviewed (vt/api.py, make_guard)
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", vid):
            return 400, "invalid id"
        ext = re.sub(r"[^a-z0-9]", "", Path(req.query.get("name", "video.mp4")).suffix.lower())[:5] or "mp4"
        if ext not in MEDIA_EXTS:  # only video or audio: nothing the browser would open as a page
            return 400, i18n.t("unsupported format")
        out = req.vault.root / "library" / f"{vid}.{ext}"
        out.parent.mkdir(parents=True, exist_ok=True)
        videos = req.vault.library.data["videos"]
        known = vid in videos
        tmp = out.with_name(f"{vid}.{uuid.uuid4().hex[:8]}.part")  # its own: two uploads at once don't mix
        for old in out.parent.glob(f"{vid}.*.part"):  # those a power cut left half-done
            try:
                if time.time() - old.stat().st_mtime > 86400:
                    old.unlink()
            except OSError:
                pass
        try:
            with tmp.open("wb") as f:
                async for chunk in body:
                    f.write(chunk)
            if known and vid not in videos:  # deleted while it was arriving
                return 409, i18n.t("the video was deleted")
            if not self._still(vid, req, "media"):
                return 409, i18n.t("the video already has its file")
            tmp.replace(out)
        finally:
            tmp.unlink(missing_ok=True)  # upload cut off: no half-written file is left
        if vid not in videos:  # the file arrived before the page's notice: without this it would be left orphaned
            req.vault.library.register(vid, title=Path(req.query.get("name", "")).stem[:300] or vid, source="file")
        req.vault.library.set_field(vid, media=f"/media/lib/{out.name}")
        return 200, "OK"

    async def capture(self, rest, req, body):
        """Screen recording in parts, resumable (vt/capture.py)."""
        cid, _, seq = rest.partition("/")
        if not capture.ID_RE.fullmatch(cid):
            return 400, "invalid id"
        lib = req.vault.id  # the one that was authorized
        query = {**req.query, "lib": lib}

        def ours():
            return self.vaults.home(cid, lib) is req.vault
        if seq != "end":
            if not seq.isdigit():
                return 400, "invalid part"
            return await self.captures.part(cid, int(seq), body, lib, query, owner=req.owner, ours=ours)
        async for _ in body:
            pass
        opts = capture.parse_opts(query)
        parts = int(query.get("parts", "0") or 0)
        return await self.captures.finish(cid, parts, opts, lib, self.register(cid, lib, query.get("title"), opts["quality"]),
                                          owner=req.owner)

    def register(self, cid, lib, title, quality, auto=False):
        """The function that adds the finished recording to its library. auto: the server finished it (the
        page didn't come back), so it also puts it in the queue as the page would and notifies the tabs."""
        title = (title or i18n.t("Screen recording"))[:200]

        def register(out, thumb, duration, replaced=()):
            # where the file ended up: the library from when it started may now be a different one
            v = next((v for v in self.vaults.all() if v.root / "library" == out.parent), None)
            if v is None or self.vaults.home(cid, v.id) is not v:  # that video now belongs to another library: not touched
                return
            if replaced:  # stretches with the backup sound: live they arrived silent, the queue transcribes them
                tr = v.store.open(cid)
                for a, b in replaced:
                    tr.uncover(a, b)
                tr.save()
            v.library.register(cid, title=title, duration=duration, source="file", media=f"/media/lib/{out.name}",
                               thumb=f"/media/lib/{thumb.name}" if thumb else "")
            if quality == "audio":
                v.library.set_field(cid, audio=f"/media/lib/{out.name}", audio_only=True)
            if auto:
                own = v.meta.get("prefs") or {}  # the library's own «When adding», or the general one
                if own.get("import_mode", self.prefs.values.get("import_mode")) != "download":
                    self.processor.add_many([cid])
                self.notify({"type": "library_changed"})
        return register

    async def thumb(self, rest, req, body):
        vid = rest
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", vid):
            return 400, "invalid id"
        out = req.vault.root / "library" / f"{vid}.jpg"
        out.parent.mkdir(parents=True, exist_ok=True)
        data = b""
        async for c in body:  # 2 MB at most: the rest is not kept in memory
            data += c[: (2 << 20) - len(data)]
        if not data.startswith(b"\xff\xd8"):
            return 400, i18n.t("not a JPEG image")
        if not self._still(vid, req, "thumb"):
            return 409, i18n.t("the video already has its thumbnail")
        out.write_bytes(data)
        req.vault.library.set_field(vid, thumb=f"/media/lib/{out.name}")
        return 200, "OK"
