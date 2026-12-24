"""Library: translated videos and collections.

data/library.json stores:
  videos       id → {title, duration, source (file|youtube|link), media, audio, thumb,
                     channel, categories, added, opened, position,
                     url (the shared link, if it's a link), lang (spoken language; "en" if missing),
                     mode (translate or transcribe, see vt/store.py), summarized (already has a summary),
                     renamed (the person named it: the title is no longer taken from YouTube or the file)}
  collections  [{id, name, items: [ids], created}]   (the ones the person creates)
               + {kind: "playlist", playlist, url, channel}  (playlists imported from YouTube)

A playlist's videos are registered before being downloaded (without `media`): the
queue downloads them in order. Until they're here, they only show up in their playlist.

Automatic collections aren't stored: they're computed when the library is requested.
  recent       the videos already on the computer, from last opened to first
  all          all the videos in the library, from last added to first
  channel      one per YouTube channel
  category     one per YouTube category
"""

import re
import time
import uuid
from pathlib import Path

from . import i18n
from . import clean, jsonio, values
from .jsonio import write_json

# YouTube's categories
CATEGORIES = (
    "Film & Animation", "Autos & Vehicles", "Music", "Pets & Animals", "Sports", "Travel & Events", "Gaming",
    "People & Blogs", "Comedy", "Entertainment", "News & Politics", "Howto & Style", "Education",
    "Science & Technology", "Nonprofits & Activism",
)


def category_names() -> dict[str, str]:
    """Slug of each YouTube category → its name in the app's language."""
    return {
        "film-animation": i18n.t("Film & animation"), "autos-vehicles": i18n.t("Autos & vehicles"),
        "music": i18n.t("Music"), "pets-animals": i18n.t("Pets & animals"),
        "sports": i18n.t("Sports"), "travel-events": i18n.t("Travel & events"),
        "gaming": i18n.t("Video games"), "people-blogs": i18n.t("People & blogs"),
        "comedy": i18n.t("Comedy"), "entertainment": i18n.t("Entertainment"),
        "news-politics": i18n.t("News & politics"), "howto-style": i18n.t("How-to & style"),
        "education": i18n.t("Education"), "science-technology": i18n.t("Science & technology"),
        "nonprofits-activism": i18n.t("Nonprofits & activism")}


def _category_slug(name: str) -> str:
    return _slug(name)


_FIELDS = ("title", "duration", "source", "media", "audio", "thumb", "channel", "categories", "url", "lang", "mode")


def _keep_name(v: dict, kw: dict) -> dict:
    """What comes from YouTube, from a link or from the file doesn't overwrite a name set by hand."""
    return {k: x for k, x in kw.items() if k != "title"} if v.get("renamed") else kw


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "x"


class Library:
    def __init__(self, path: Path):
        self.path = path
        self.repaired = None  # {videos, aside}: it was rebuilt on opening (vt/librepair.py)
        # held by another program (retried for a few seconds): better not to start than to save it empty on top.
        # Damaged: the files stay where they are until the library is rebuilt and saved (below)
        data, how = jsonio.load_or_fail(path, None, report=False, aside_broken=False,
                                        check=lambda d: isinstance(d, dict) and isinstance(d.get("videos"), dict))
        if how == "bak":
            jsonio.note(path, "bak", jsonio.aside.get(str(path)))
        self.data = data or {"videos": {}, "collections": []}
        self.data = clean.library(self.data)  # the folder may be someone else's
        # remote thumbnails from earlier versions → the local copy (downloaded only once)
        for vid, v in self.data["videos"].items():
            if "position" in v:  # an earlier version could have saved an impossible time
                v["position"] = jsonio.seconds(v["position"]) or 0
            t = v.get("thumb") or ""
            if t.startswith("https://i.ytimg.com/vi/"):
                v["thumb"] = f"/thumb/yt/{vid[3:]}.jpg"
        self._dirty_at = 0.0
        if how == "broken":  # library.json and its copy damaged (a power cut): rebuilt with what's in the folder
            from .librepair import rebuild

            bak = path.with_name(path.name + ".bak")
            # first a copy of the damaged ones; they're only replaced once the rebuilt one is saved. If saving fails
            # (disk full, held), the damaged ones are still there and the next start tries again
            aside = jsonio.set_aside([f for f in (path, bak) if f.exists()], copy=True)
            self.data = clean.library(rebuild(path.parent))
            self.save()
            bak.unlink(missing_ok=True)  # the damaged one (its copy was set aside)
            n = len(self.data["videos"])
            self.repaired = {"videos": n, "aside": aside}
            jsonio.note(path, "broken", aside, kind="library", videos=n,
                        detail=f"rebuilt with {n} videos from its folder; collections are not recovered")

    def save(self):
        write_json(self.path, self.data)

    # ---------------------------------------------------------------- videos
    def twins(self, vids) -> set[str]:
        """Of those new ids, the ones that differ only in case from one already there: on Windows their files would be
        the same, and one would overwrite the other."""
        have = {k.lower() for k in self.data["videos"]}
        return {v for v in vids if v not in self.data["videos"] and v.lower() in have}

    def register(self, vid: str, **info) -> dict:
        """Adds or updates a video (when it's opened)."""
        if self.twins([vid]):
            raise ValueError("invalid video id")
        v = self.data["videos"].setdefault(vid, {"id": vid, "added": time.time(), "position": 0})
        for k in _FIELDS:
            if k == "title" and v.get("renamed"):
                continue
            if info.get(k) not in (None, "", []):
                v[k] = info[k]
        v["opened"] = time.time()
        self.save()
        return v

    def set_field(self, vid: str, **kw):
        v = self.data["videos"].get(vid)
        if v:
            v.update(_keep_name(v, kw))
            self.save()

    def set_fields(self, changes: dict[str, dict]):
        """Several videos at once (a single save)."""
        for vid, kw in changes.items():
            if vid in self.data["videos"]:
                self.data["videos"][vid].update(_keep_name(self.data["videos"][vid], kw))
        if changes:
            self.save()

    def rename_video(self, vid: str, title: str) -> bool:
        """Name the person gives it (e.g. to «21_10»): it stays even if it's downloaded again."""
        v = self.data["videos"].get(vid)
        title = " ".join(title.split())[:300]
        if not v or not title:
            return False
        v.update(title=title, renamed=True)
        self.save()
        return True

    def position(self, vid: str, t: float):
        """Playback point (to resume); saved at most every 5 s."""
        v, t = self.data["videos"].get(vid), jsonio.seconds(t)
        if not v or t is None:
            return
        v["position"] = round(min(t, jsonio.seconds(v.get("duration")) or t), 1)
        if time.time() - self._dirty_at > 5:
            self._dirty_at = time.time()
            self.save()

    def remove(self, vid: str):
        self.remove_many([vid])

    def remove_many(self, vids):
        vids = set(vids)
        for vid in vids:
            self.data["videos"].pop(vid, None)
        for c in self.data["collections"]:
            c["items"] = [i for i in c["items"] if i not in vids]
        self.save()

    def clear(self) -> list[str]:
        """Empties the library: all videos and collections. Returns the deleted ids."""
        vids = list(self.data["videos"])
        self.data = {"videos": {}, "collections": []}
        self.save()
        return vids

    # ----------------------------------------------------------- collections
    def create(self, name: str) -> dict:
        c = {"id": uuid.uuid4().hex[:10], "name": name.strip()[:80] or i18n.t("Untitled"), "items": [],
             "created": time.time()}
        self.data["collections"].append(c)
        self.save()
        return c

    def rename(self, cid: str, name: str):
        for c in self.data["collections"]:
            if c["id"] == cid and name.strip():
                c["name"] = name.strip()[:80]
        self.save()

    def delete(self, cid: str) -> list[str]:
        """Deletes the collection. Returns the videos left orphaned without being downloaded
        (from a playlist): they're also removed from the library."""
        self.data["collections"] = [c for c in self.data["collections"] if c["id"] != cid]
        used = {i for c in self.data["collections"] for i in c["items"]}
        orphans = [vid for vid, v in self.data["videos"].items()
                   if v.get("source") == "youtube" and not v.get("media") and vid not in used]
        for vid in orphans:
            self.data["videos"].pop(vid, None)
        self.save()
        return orphans

    def add_pending(self, entries: list[dict]) -> list[str]:
        """YouTube videos not yet downloaded (standalone links): the queue downloads them in order."""
        now, out = time.time(), []
        twins = self.twins("yt_" + e["id"] for e in entries)
        for n, e in enumerate(entries):
            vid = "yt_" + e["id"]
            if vid in twins:
                continue
            if vid not in self.data["videos"]:
                self.data["videos"][vid] = {"id": vid, "source": "youtube", "title": e.get("title") or e["id"],
                                            "duration": e.get("duration") or 0, "channel": e.get("channel", ""),
                                            "thumb": f"/thumb/yt/{e['id']}.jpg",  # saved when it's shown
                                            "added": now - n * 1e-3, "position": 0}
            out.append(vid)
        self.save()
        return out

    def import_playlist(self, info: dict, exclude: set | None = None) -> dict:
        """A YouTube playlist as a collection (if it already exists, it's updated with its current order)."""
        c = next((x for x in self.data["collections"] if x.get("playlist") == info["id"]), None)
        if c is None:
            c = {"id": uuid.uuid4().hex[:10], "kind": "playlist", "playlist": info["id"], "items": [],
                 "created": time.time()}
            self.data["collections"].append(c)
        c.update(name=info["title"][:120], url=info["url"], channel=info.get("channel", ""))
        now = time.time()
        exclude = set(exclude or ()) | self.twins("yt_" + e["id"] for e in info["entries"])
        for n, e in enumerate(info["entries"]):
            vid = "yt_" + e["id"]
            if vid not in self.data["videos"] and vid not in exclude:  # exclude: already in another library
                self.data["videos"][vid] = {"id": vid, "source": "youtube", "title": e["title"],
                                            "duration": e["duration"], "channel": e["channel"],
                                            "thumb": e["thumb"], "added": now - n * 1e-3, "position": 0}
        c["items"] = ["yt_" + e["id"] for e in info["entries"]]
        self.save()
        return c

    def toggle(self, cid: str, vid: str, on: bool):
        cid = values.of(values.CATEGORIES, cid)
        if cid.startswith("cat-"):  # category chosen by hand (when importing into it)
            names = [*CATEGORIES, *{n for v in self.data["videos"].values() for n in v.get("cats_extra") or []}]
            name = next((n for n in names if "cat-" + _category_slug(n) == cid), None)
            v = self.data["videos"].get(vid)
            if name and v is not None:
                extra = [n for n in v.get("cats_extra") or [] if "cat-" + _category_slug(n) != cid]
                v["cats_extra"] = extra + [name] if on else extra
                self.save()
            return
        for c in self.data["collections"]:
            if c["id"] == cid:
                if on and vid not in c["items"]:
                    c["items"].insert(0, vid)
                elif not on:
                    c["items"] = [i for i in c["items"] if i != vid]
        self.save()

    # ----------------------------------------------------------------- view
    def public(self) -> dict:
        videos = self.data["videos"]
        # recent: what's on the computer and what was just imported (still downloading);
        # what's pending from a playlist stays only in it
        in_lists = {i for c in self.data["collections"] if c.get("kind") == "playlist" for i in c["items"]}
        recent = sorted((i for i in videos if videos[i].get("media") or i not in in_lists),
                        key=lambda i: -(videos[i].get("opened") or videos[i].get("added", 0)))
        # all: every video in the library (also what's pending download), from last added to first
        every = sorted(videos, key=lambda i: -videos[i].get("added", 0))
        auto = [{"id": "recent", "name": i18n.t("Recent"), "kind": "auto", "items": recent},
                {"id": "all", "name": i18n.t("All"), "kind": "auto", "items": every}]
        cat_names = category_names()
        channels, cats = {}, {}
        for vid in recent:
            v = videos[vid]
            if v.get("channel"):
                channels.setdefault(v["channel"], []).append(vid)
            slugs = {_category_slug(c): c for c in (v.get("categories") or []) + (v.get("cats_extra") or [])}
            for slug, cat in slugs.items():
                cats.setdefault(slug, (cat_names.get(slug, cat), []))[1].append(vid)
        auto += [{"id": "ch-" + _slug(n), "name": n, "kind": "channel", "items": i} for n, i in sorted(channels.items())]
        auto += [{"id": "cat-" + slug, "name": n, "kind": "category", "items": i}
                 for slug, (n, i) in sorted(cats.items(), key=lambda c: c[1][0])]
        own = [{**c, "kind": c.get("kind", "own"), "items": [i for i in c["items"] if i in videos]}
               for c in self.data["collections"]]
        return {"videos": videos, "collections": auto[:2] + own + auto[2:]}

    def import_youtube(self, root: Path):
        """Registers the YouTube videos already downloaded (from before the library)."""
        changed = False
        for meta in root.glob("*.json"):
            try:
                info = jsonio.parse(meta.read_text(encoding="utf-8"))
                vid = "yt_" + info["id"]
                if not clean.SAFE_ID.fullmatch(vid):
                    continue
                info = clean.video(vid, {**info, "id": vid, "media": info.get("video")})
            except (OSError, ValueError, TypeError, KeyError):  # damaged (a power cut): that video returns if redownloaded
                continue
            if vid not in self.data["videos"]:
                self.data["videos"][vid] = {"id": vid, "source": "youtube", "added": meta.stat().st_mtime,
                                            "opened": meta.stat().st_mtime, "position": 0,
                                            **{k: info.get(k) for k in _FIELDS if info.get(k) is not None},
                                            "media": info.get("media")}
                changed = True
        if changed:
            self.save()
