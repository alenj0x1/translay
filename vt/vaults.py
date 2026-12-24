"""Libraries: several independent libraries, each in its own folder.

Like Obsidian vaults: a library is a folder with everything of its own, and
it can be anywhere (another disk, for example):

  <folder>/vault.json      name, color, icon and its own preferences
  <folder>/library.json    videos and collections (vt/library.py)
  <folder>/glossary.json   its glossary (vt/glossary.py)
  <folder>/transcripts/    transcripts            <folder>/youtube/   downloads
  <folder>/library/        imported files         <folder>/audio/     Spanish voice
  <folder>/voices/         each video's voices    <folder>/people/    saved people

The "Principal" library is data/ (what existed before there were libraries stays there,
without moving anything). What is global stays in data/: queue, cookies, general preferences
and the list of libraries, with who can get into each one (data/libraries.json).

A video lives in a single library (it can be moved to another): that way the queue, the
transcripts and the files are located by its id alone.

Paths in the browser: Main's are served as always (/media/yt/…,
/audio/…); those of the others, with the prefix /v/<id>/ (see Vault.url).
"""

import re
import shutil
import threading
import time
import unicodedata
import uuid
from collections import ChainMap
from pathlib import Path

from . import clean, i18n, jsonio, values
from .glossary import Glossary
from .jsonio import read_json, write_json
from .library import Library
from .links import Links
from .store import _SAFE_ID as _SAFE_VID, Store
from .youtube import YouTube

MAIN = "principal"
# preferences specific to each library (the rest are general)
VAULT_PREFS = ("theme_mode", "import_mode", "download_what")
COLORS = ["#e4572e", "#f3a712", "#29bf12", "#00a5cf", "#7d5ba6", "#e84f9b", "#2b2d42", "#8d6e63"]
ICONS = ["library", "flask", "smile", "music", "book", "globe", "star", "film", "heart", "atom", "cap", "gamepad",
         "ball", "plane", "chat", "brush", "news", "paw"]
_PATTERN = re.compile(r"[a-z0-9]{0,12}")  # banner seed (web/js/patterns.js)
# subfolders that belong to the library (removing it deletes only these, never the whole folder)
OWN = ("vault.json", "library.json", "glossary.json", "transcripts", "youtube", "library", "audio", "voices",
       "people", "library.tmp", "glossary.tmp", "vault.tmp", "vault.json.bak", "library.json.bak", "glossary.json.bak",
       # damaged files set aside (vault.json.broken-* may hold a password hash) and the temporaries
       # of a cut-off write (vt/jsonio.py): patterns, as in glob
       "vault.json*.broken-*", "library.json*.broken-*", "glossary.json*.broken-*",
       "vault.json.*.tmp", "library.json.*.tmp", "glossary.json.*.tmp")
_ID = re.compile(r"^[a-z0-9-]{1,40}$")


def _closed() -> dict:
    """Private. Its password number starts at the current time, so that no other library's session matches."""
    return {"mode": "private", "perm": "view", "pv": int(time.time())}


class Vault:
    def __init__(self, vid: str, root: Path, cookies: Path, main: bool = False, access: dict | None = None):
        """access: who gets in, according to libraries.json, which belongs to this computer. None: whatever its folder
        says (Main, which is on this computer, or a list from before 1.18.6)."""
        self.id, self.root, self.main = vid, root, main
        root.mkdir(parents=True, exist_ok=True)
        self.meta_path = root / "vault.json"
        self.meta = {"name": "Main" if main else root.name, "color": COLORS[0], "icon": "library", "prefs": {}}
        self._lock = threading.Lock()
        closed = False

        def close(d: dict) -> dict:
            # the backup is the previous version: its access may be one that has since changed (public, an old
            # password). Fails closed: private and without a password until the owner chooses it again
            nonlocal closed
            if d.get("access") and access is None:
                closed = True
                acc = d["access"] if isinstance(d["access"], dict) else {}
                try:
                    pv = int(acc.get("pv") or 0)
                except (TypeError, ValueError):
                    pv = 0
                d = {**d, "access": {"mode": "private", "perm": "view", "pv": pv + 1}}
            return d
        # held by another program: Unreadable (Main does not start; another library does not open, it stays in the list)
        saved, how = jsonio.load_or_fail(self.meta_path, None, check=lambda d: isinstance(d, dict), report=False, fix=close)
        if how == "bak":
            jsonio.note(self.meta_path, "bak", jsonio.aside.get(str(self.meta_path)),
                        **({"kind": "vault_access", "detail": "its access went back to private"} if closed else {}))
        elif how == "broken":
            jsonio.note(self.meta_path, "broken", jsonio.aside.get(str(self.meta_path)),
                        detail="its name and colour went back to the defaults" if access is not None
                        else "its name, colour and access went back to the defaults (private)")
        self.meta.update(clean.meta(saved or {}, COLORS, ICONS, _PATTERN))
        if access is not None:
            self.meta["access"] = clean.access(access)
        self.library = Library(root / "library.json")
        self.store = Store(root / "transcripts")
        self.youtube = YouTube(root / "youtube", cookies)
        self.links = Links(root / "library")
        self.glossary = Glossary(root / "glossary.json")
        self.prefix = "" if main else f"/v/{vid}"

    @property
    def name(self) -> str:
        name = self.meta["name"]
        return i18n.t("Main") if self.main and name in ("Main", values.MAIN_NAME) else name  # as long as its name is not changed

    def save_meta(self):
        """Without the access: it is saved in libraries.json (Vaults._save), which belongs to this computer. The folder
        may be shared, and whoever can write in it must not be able to open the library to others."""
        with self._lock:
            jsonio.write_json(self.meta_path, {**{k: v for k, v in self.meta.items() if self.main or k != "access"}, "id": self.id})

    def forget_folder_access(self):
        """Removes from its folder the access left by an earlier version (with the password hash), from the .bak too."""
        if self.main:
            return
        for f in (self.meta_path, self.meta_path.with_name("vault.json.bak")):
            try:
                if b'"access"' in f.read_bytes():
                    self.save_meta()
                    self.save_meta()  # the .bak is always the previous version
                    return
            except FileNotFoundError:
                pass

    def download(self, vid: str, progress=None, session: str = "none", audio_only: bool = False,
                 careful: bool = False) -> dict:
        """Downloads a video from YouTube or from a shared link (vt/links.py) into this library."""
        v = self.library.data["videos"].get(vid) or {}
        if v.get("source") == "link":
            return self.links.fetch(vid, v.get("url", ""), progress, audio_only=audio_only)
        return self.youtube.fetch(vid[3:], progress, session, audio_only=audio_only, careful=careful)

    def taken(self, vid: str, what: str = "media") -> bool:
        """Does the video already have its file (or its thumbnail)? Also counts one left in the folder without being noted."""
        if (self.library.data["videos"].get(vid) or {}).get(what):
            return True
        found = [f.suffix for f in (self.root / "library").glob(f"{glob_escape(vid)}.*")
                 if f.stem.lower() == vid.lower() and f.suffix not in (".part", ".tmp")]
        return ".jpg" in found if what == "thumb" else any(x != ".jpg" for x in found)

    # ------------------------------------------------------------------ paths
    def url(self, u: str) -> str:
        """Path of a library file for the browser."""
        if u and self.prefix and u.startswith(("/media/", "/audio/", "/voices/", "/people/")):
            return self.prefix + u
        return u

    def file(self, u: str) -> Path | None:
        """File on disk for a path /media/yt/…, /media/lib/…, /audio/…, /voices/…, /people/…"""
        u = (u or "").split("?")[0]
        for pre, sub in (("/media/yt/", "youtube"), ("/media/lib/", "library"), ("/audio/", "audio"),
                         ("/voices/", "voices"), ("/people/", "people")):
            if u.startswith(pre):
                return jsonio.inside(self.root / sub, u[len(pre):])
        return None

    def public_library(self) -> dict:
        data = self.library.public()
        if self.prefix:  # the file paths, with the library's prefix
            data["videos"] = {k: {**v, **{f: self.url(v[f]) for f in ("media", "audio", "thumb", "bg") if v.get(f)}}
                              for k, v in data["videos"].items()}
        return data

    def info(self) -> dict:
        vids = self.library.data["videos"]
        return {"id": self.id, "name": self.name, "color": self.meta.get("color"), "icon": self.meta.get("icon"),
                "pattern": self.meta.get("pattern", ""),
                "path": str(self.root), "main": self.main, "count": len(vids),
                "access": {"mode": (self.meta.get("access") or {}).get("mode", "private"),
                           "perm": (self.meta.get("access") or {}).get("perm", "view"),
                           "has_pw": bool((self.meta.get("access") or {}).get("pw"))},
                "downloaded": sum(1 for v in vids.values() if v.get("media"))}

    # ------------------------------------------------------- saved people
    def people(self) -> list[dict]:
        f = self.root / "people" / "people.json"
        return clean.people(read_json(f, []))

    def save_person(self, name: str, wav: Path, text: str, pid: str | None = None) -> dict:
        """Saves a person (name and voice) to use them in any video of the library."""
        d = self.root / "people"
        d.mkdir(parents=True, exist_ok=True)
        items = self.people()
        p = next((x for x in items if x["id"] == pid), None) if pid else None
        if p is None:
            p = {"id": uuid.uuid4().hex[:8]}
            items.append(p)
        file = f"{p['id']}_{int(time.time())}.wav"
        shutil.copyfile(wav, d / file)
        if old := jsonio.inside(d, p.get("file")):
            old.unlink(missing_ok=True)
        p.update(name=name.strip()[:60] or i18n.t("Untitled"), file=file, text=text)
        write_json(d / "people.json", items)
        return p

    def forget_person(self, pid: str):
        d = self.root / "people"
        items = self.people()
        for p in items:
            if p["id"] == pid and (f := jsonio.inside(d, p.get("file"))):
                f.unlink(missing_ok=True)
        items = [p for p in items if p["id"] != pid]
        if d.exists():
            write_json(d / "people.json", items)

    def person_ref(self, pid: str) -> tuple[str | None, str | None]:
        p = next((x for x in self.people() if x["id"] == pid), None)
        if not p:
            return None, None
        f = jsonio.inside(self.root / "people", p.get("file"))
        return (str(f), p.get("text", "")) if f and f.exists() else (None, None)


class Vaults:
    def __init__(self, data: Path):
        self.data = data
        self.cookies = data / "cookies.txt"
        self.path = data / "libraries.json"
        self._lock = threading.RLock()
        saved = {"list": [], "last": MAIN}
        # no .bak backup: an earlier list could bring back a removed (and public) library. Damaged, it is set
        # aside and only Main is there: the others are opened again with "Open folder" (vt/jsonio.py)
        # held by another program: the app does not start (Unreadable) instead of saving only Main on top
        listed = jsonio.load_or_fail(self.path, None, report=False, use_bak=False,
                             check=lambda d: isinstance(d, dict) and isinstance(d.get("list", []), list))
        if listed[1] == "broken":
            jsonio.note(self.path, "broken", jsonio.aside.get(str(self.path)), kind="libraries",
                        detail="only the main library is left; open the others again with Open folder")
        saved.update(listed[0] or {})
        self.last = saved.get("last") or MAIN
        self._vaults: dict[str, Vault] = {MAIN: Vault(MAIN, data, self.cookies, main=True)}
        # the ones that could not be opened (a disconnected disk, a held file) stay in the saved list
        self._unopened: list[dict] = []
        gone = saved.get("gone")  # the removed ones: id → their folder
        self._gone = {k: str(p) for k, p in gone.items()} if isinstance(gone, dict) else {}
        self._arriving: list[str] = []  # libraries something is being moved into: they are not removed meanwhile
        for e in saved["list"]:
            if isinstance(e, dict) and e.get("id") != MAIN and _ID.match(str(e.get("id", ""))):
                try:
                    # only the list from an earlier version takes the folder's access, once
                    acc = (e.get("access") or _closed()) if saved.get("v") else None
                    self._vaults[e["id"]] = Vault(e["id"], Path(e["path"]), self.cookies, access=acc)
                except Exception as ex:  # noqa: BLE001  a disconnected disk, or a folder with something odd: the others still open
                    self._vaults.pop(e["id"], None)
                    self._unopened.append({"id": e["id"], "path": str(e.get("path")),
                                           **({"access": e["access"]} if isinstance(e.get("access"), dict) else {})})
                    print(f"[libraries] {e.get('path')}: {type(ex).__name__}: {ex}", flush=True)
        if self.last not in self._vaults:
            self.last = MAIN
        self.store = RoutedStore(self, lambda: self.main)
        self.library = RoutedLibrary(self)
        # trash: anything older than 30 days is deleted at startup
        from .trash import KEEP_DAYS, Trash

        for v in self._vaults.values():
            try:
                Trash(v.root, main=v.main).purge(older_than_days=KEEP_DAYS)
            except Exception as ex:  # noqa: BLE001  cleanup never stops the app from opening
                print(f"[trash] {v.name}: {type(ex).__name__}: {ex}", flush=True)
        try:
            if not saved.get("v") and saved["list"]:  # from an earlier version: the access moves from each folder to this computer
                self._save()
            for v in self._vaults.values():
                v.forget_folder_access()  # only now: it is already saved here
        except OSError as ex:  # full disk, held file: the app opens anyway and the next startup finishes it
            print(f"[libraries] access: {type(ex).__name__}: {ex}", flush=True)

    def _save(self):
        with self._lock:
            out = {"v": 2, "list": [{"id": v.id, "path": str(v.root), "access": v.meta.get("access") or {}}
                                    for v in self._vaults.values() if not v.main]
                   + [e for e in self._unopened if e["id"] not in self._vaults],
                   "last": self.last, "gone": self._gone}
            jsonio.write_json(self.path, out, backup=False)

    @property
    def main(self) -> Vault:
        return self._vaults[MAIN]

    def all(self) -> list[Vault]:
        return list(self._vaults.values())

    def get(self, vid: str | None) -> Vault | None:
        return self._vaults.get(vid or "")

    def of(self, video: str) -> Vault | None:
        """The library a video is in."""
        for v in self._vaults.values():
            if video in v.library.data["videos"]:
                return v
        return None

    def home(self, video: str, asked: str | None = None) -> Vault:
        """Where what is uploaded for a video goes: into its own; if it is in none yet, into the requested or the main one.
        The permission check and the upload both ask here, so they do not talk about two different libraries."""
        return self.of(video) or self.get(asked) or self.main

    def holding(self, tr) -> Vault | None:
        """The library where an open transcript is saved (a video may not be in any yet)."""
        return next((v for v in self._vaults.values() if v.store.root == tr.path.parent), None)

    def public(self) -> list[dict]:
        return [v.info() for v in self._vaults.values()]

    def set_last(self, vid: str):
        if vid in self._vaults and vid != self.last:
            self.last = vid
            self._save()

    # ---------------------------------------------------------- manage
    def create(self, name: str, folder: str = "", color: str = "", icon: str = "", prefs: dict | None = None,
               pattern: str = "") -> Vault:
        name = (name or "").strip()[:60] or i18n.t("Library")
        with self._lock:
            plain = unicodedata.normalize("NFKD", name.lower()).encode("ascii", "ignore").decode()  # Océanos → oceanos (language-guard: ok)
            vid = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:24] or "library"
            base, n = vid, 2
            # nor that of a removed one: an API key or a session of that one would open this one
            while vid in self._vaults or vid in self._gone or any(e["id"] == vid for e in self._unopened):
                vid, n = f"{base}-{n}", n + 1
            root = Path(folder).expanduser() if folder else self.data / "libraries" / vid
            if not root.is_absolute():
                raise ValueError(i18n.t("The folder must be a full path (e.g., D:\\Videos\\Science)"))
            root = root.resolve()
            if any(v.root.resolve() == root for v in self._vaults.values()):
                raise ValueError(i18n.t("The folder is already a library"))
            if root.exists() and (root / "library.json").exists():
                raise ValueError(i18n.t("The folder already contains a library. Use “Open folder”"))
            v = Vault(vid, root, self.cookies, access=_closed())
            v.meta.update(name=name, color=color if color in COLORS else COLORS[len(self._vaults) % len(COLORS)],
                          icon=icon if icon in ICONS else "library", prefs=dict(prefs or {}),
                          pattern=pattern if _PATTERN.fullmatch(pattern or "") else "")
            v.save_meta()
            v.library.save()
            self._vaults[vid] = v
            self._save()
            return v

    def open_folder(self, folder: str, access: dict | None = None) -> Vault:
        """A folder that is already a library (e.g. from another computer or an external disk). It comes in private: who
        sees it is decided by this computer's owner, not the folder. access: what it had here (coming back from the trash)."""
        root = Path(folder).expanduser()
        if not root.is_absolute() or not (root / "library.json").exists():
            raise ValueError(i18n.t("The folder doesn’t contain a library (library.json is missing)"))
        root = root.resolve()
        with self._lock:
            hit = next((v for v in self._vaults.values() if v.root.resolve() == root), None)
            if hit:
                return hit
            meta = {}
            try:
                meta = jsonio.parse((root / "vault.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
            meta = meta if isinstance(meta, dict) else {}
            away = next((e for e in self._unopened if Path(e["path"]) == root), None)  # its disk is back: it is the same one
            if away:
                access = access or away.get("access")
            vid = away["id"] if away else meta.get("id") if _ID.match(str(meta.get("id", ""))) and meta.get("id") != MAIN else ""
            base = vid or re.sub(r"[^a-z0-9]+", "-", root.name.lower()).strip("-")[:24] or "library"
            vid, n = base, 2
            # that of a removed one, only if it is that one: in another folder, its API keys would open something foreign
            while (vid in self._vaults or any(e["id"] == vid for e in self._unopened if e is not away)
                   or (vid in self._gone and not access and Path(self._gone[vid]) != root)):
                vid, n = f"{base}-{n}", n + 1
            v = Vault(vid, root, self.cookies, access=access or _closed())
            # a video already present in another library stays where it was
            dup = [k for k in v.library.data["videos"] if self.of(k)]
            if dup:
                v.library.remove_many(dup)
            v.save_meta()
            self._vaults[vid] = v
            self._gone.pop(vid, None)
            if away:
                self._unopened.remove(away)  # otherwise it would return to the list when removed
            self._save()
            return v

    def update(self, vid: str, **kw) -> Vault:
        v = self._vaults[vid]
        if kw.get("name", "").strip():
            name = kw["name"].strip()[:60]
            v.meta["name"] = "Principal" if v.main and name == i18n.t("Main") else name
        if kw.get("color") in COLORS:
            v.meta["color"] = kw["color"]
        if kw.get("icon") in ICONS:
            v.meta["icon"] = kw["icon"]
        if kw.get("pattern") is not None and _PATTERN.fullmatch(kw["pattern"]):
            v.meta["pattern"] = kw["pattern"]
        v.save_meta()
        return v

    def set_pref(self, vid: str, key: str, value):
        v = self._vaults[vid]
        v.meta.setdefault("prefs", {})[key] = value
        v.save_meta()

    def remove(self, vid: str, delete_files: bool = False) -> list[str]:
        """Removes the library from the list (its files stay) or deletes it with its files.
        Returns its videos (to remove them from the queue)."""
        if vid == MAIN or vid not in self._vaults:
            raise ValueError(i18n.t("The Main library can’t be removed"))
        with self._lock:
            if self._vaults[vid].store.away() or vid in self._arriving:
                raise ValueError(i18n.t("That video is being moved, deleted or recorded. Try again in a moment."))
            v = self._vaults.pop(vid)
            self._gone[vid] = str(v.root)
            if self.last == vid:
                self.last = MAIN
            self._save()
        vids = list(v.library.data["videos"])
        for t in list(v.store._cache.values()):
            t.retire()
        if delete_files:  # to Main's trash (30 days), never deleted at once
            from .trash import Trash

            Trash(self.main.root, main=True).vault(v, OWN)
        return vids

    in_use = staticmethod(lambda vid: False)  # a recording being received or assembled (vt/uploads.py)

    def move(self, videos: list[str], dest_id: str, busy=lambda vid: False) -> tuple[int, int]:
        """Moves videos (with their files) to another library. Returns (moved, skipped)."""
        with self._lock:
            dest = self._vaults[dest_id]
            self._arriving.append(dest_id)
        moved = skipped = 0
        try:
            for video in videos:
                src = self.of(video)
                if src is None or src is dest or not _SAFE_VID.fullmatch(video):
                    continue
                # downloading or processing: it is left so as not to cut off the work. Or there is one over there with the same
                # file name (only the capitalization differs): it would overwrite it
                def stays(vid):
                    return busy(vid) or self.in_use(vid) or bool(dest.library.twins([vid])) or self.of(vid) is not src
                # until it changes library, nobody opens a new transcript either where it was or where it is going, and
                # no other move or delete touches it
                with src.store.leaving([video], save="must", busy=stays) as a, dest.store.leaving([video]) as b:
                    if a and b and self._move_files(video, src, dest):
                        moved += 1
                    else:
                        skipped += 1
        finally:
            self._arriving.remove(dest_id)
            if moved:  # even if something fails halfway, what was already moved is recorded at the destination
                dest.library.save()
        return moved, skipped

    @staticmethod
    def _move_files(video: str, src: Vault, dest: Vault) -> bool:
        """A video's files and entry, to another library. False: something was in use and everything stayed where it was."""
        files = [(f, dest.root / "transcripts")  # a damaged transcript that was set aside (vt/store.py)
                 for f in (src.root / "transcripts").glob(f"{glob_escape(video)}.json.broken-*")]
        files += [(src.root / "transcripts" / f"{video}.json", dest.root / "transcripts"),
                 (src.root / "transcripts" / f"{video}.screen.json", dest.root / "transcripts"),
                 (src.root / "transcripts" / f"{video}.agent.json", dest.root / "transcripts"),
                 (src.root / "audio" / video, dest.root / "audio"),
                 (src.root / "voices" / video, dest.root / "voices")]
        folder, stem = (("youtube", video[3:]) if video.startswith("yt_") else ("library", video))
        files += [(f, dest.root / folder) for f in (src.root / folder).glob(f"{glob_escape(stem)}.*")
                  if f.stem == stem]
        # what was received of a recording: without its state, it would look never started and could be recorded over
        files += [(f, dest.root / "library" / "captures")
                  for f in (src.root / "library" / "captures").glob(f"{glob_escape(video)}.*")]
        done = []
        try:
            for f, to in files:
                if f.exists():
                    to.mkdir(parents=True, exist_ok=True)
                    target = to / f.name
                    if target.exists():
                        shutil.rmtree(target, ignore_errors=True) if target.is_dir() else target.unlink()
                    shutil.move(str(f), str(target))
                    done.append((f, target))
        except OSError:  # something in use: what was already moved goes back and the video stays where it was
            for f, target in reversed(done):
                try:
                    shutil.move(str(target), str(f))
                except OSError:
                    pass
            return False
        entry = src.library.data["videos"].get(video)
        if entry:
            dest.library.data["videos"][video] = entry
        src.library.remove_many([video])
        return True


def glob_escape(s: str) -> str:
    return re.sub(r"([\[\]*?])", r"[\1]", s)


class RoutedStore:
    """Transcripts of any library: each video opens in its own.
    What does not belong to a video (root, _cache) belongs to the default library."""

    def __init__(self, vaults: Vaults, default):
        self.vaults, self.default = vaults, default

    def _for(self, vid: str) -> Vault:
        return self.vaults.of(vid) or self.default()

    def open(self, vid: str, name: str = ""):
        return self._for(vid).store.open(vid, name)

    def delete(self, vid: str):
        self._for(vid).store.delete(vid)

    def retarget(self, code: str) -> list[str]:
        """The open transcripts of all libraries switch to the new target language."""
        return [vid for v in self.vaults.all() for vid in v.store.retarget(code)]

    @property
    def root(self) -> Path:
        return self.default().store.root

    @property
    def _cache(self) -> dict:
        return self.default().store._cache


class RoutedLibrary:
    """The videos of all libraries, for the queue and export (which only use ids)."""

    def __init__(self, vaults: Vaults):
        self.vaults = vaults

    @property
    def data(self) -> dict:
        return {"videos": ChainMap(*[v.library.data["videos"] for v in self.vaults.all()])}

    def set_field(self, vid: str, **kw):
        v = self.vaults.of(vid)
        if v:
            v.library.set_field(vid, **kw)

    def set_fields(self, changes: dict):
        by: dict = {}
        for vid, kw in changes.items():
            v = self.vaults.of(vid)
            if v:
                by.setdefault(v.id, {})[vid] = kw
        for k, ch in by.items():
            self.vaults.get(k).library.set_fields(ch)

    def position(self, vid: str, t: float):
        v = self.vaults.of(vid)
        if v:
            v.library.position(vid, t)
