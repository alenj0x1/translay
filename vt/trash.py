"""Trash: what gets deleted (videos, an emptied or removed library) is kept for 30 days.

Nothing is destroyed at once: files are RENAMED into the trash, always within the
same disk (it is instant and cannot be left half done: if a file is in use, it
stays where it was and is noted), together with what is needed to give them back as they were: the data
of each video, the collections it was in and, if a library was removed, its configuration.

  <library>/papelera/<id>/entry.json     what it is, when, what there was
  <library>/papelera/<id>/files/…        the files, with their relative path

A removed library leaves its files on its own disk
(<folder>/.translay-eliminada-<id>/) and its entry in Main's trash
(data/papelera), which is the one listed. At startup, anything older than 30 days is emptied.
An entry that could not be fully restored is never deleted.
"""

import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path

from . import clean, i18n, jsonio, values

KEEP_DAYS = 30
DIR = "papelera"  # its name on disk doesn't change: libraries already have it
_TID = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")
_BODY = {"transcripts", "audio", "voices", "youtube", "library"}  # folders a video leaves from (and returns to)
_SAFE_VID = re.compile(r"^[A-Za-z0-9_-]{8,128}$")


def _rel_files(root: Path, vid: str) -> list[Path]:
    """Files of a video inside its library (paths relative to the library)."""
    out = []
    if not _SAFE_VID.fullmatch(vid):  # a weird id never points outside the library
        return out
    for rel in (Path("transcripts") / f"{vid}.json", Path("transcripts") / f"{vid}.screen.json",
                Path("transcripts") / f"{vid}.agent.json",
                Path("audio") / vid, Path("voices") / vid):
        if (root / rel).exists():
            out.append(rel)
    out += [Path("library") / "captures" / f.name for f in (root / "library" / "captures").glob(f"{vid}.*")]
    # damaged files set aside (vt/jsonio.py) also belong to the video: deleting it for good takes them along
    out += [Path("transcripts") / f.name for f in (root / "transcripts").glob(f"{vid}.json*.broken-*")]
    folder, stem = (Path("youtube"), vid[3:]) if vid.startswith("yt_") else (Path("library"), vid)
    if (root / folder).is_dir():
        out += [folder / f.name for f in (root / folder).glob(f"{stem}.*")
                if f.stem == stem or re.fullmatch(r"\.json(\.bak)?\.broken-.*", f.name[len(stem):])]
    return out


def _rename(src: Path, dst: Path) -> bool:
    """Renames (same disk: atomic). If something is in use, moves nothing and returns False."""
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_file():
            os.replace(src, dst)
        else:
            os.rename(src, dst)
        return True
    except OSError:
        return False


def _write_json(path: Path, data: dict):
    jsonio.write_atomic(path, json.dumps(data, ensure_ascii=False, indent=1))


class Trash:
    def __init__(self, root: Path, main: bool = False):
        """main: Main's, the only one that keeps removed libraries."""
        self.root = root  # library folder
        self.main = main
        self.dir = root / DIR

    def _read(self, d: Path) -> dict:
        """An entry, with nothing that points out of place: a library's folder may belong to someone else, and
        what it says here decides what is moved and what is deleted."""
        e = jsonio.finite(jsonio.parse((d / "entry.json").read_text(encoding="utf-8")))
        if not isinstance(e, dict):
            raise ValueError("invalid trash entry")
        e["id"] = d.name
        for k in ("title", "vault_name", "kind"):
            if not isinstance(e.get(k), str):
                e[k] = ""
        e["kind"] = values.of(values.KINDS, e["kind"])
        if not isinstance(e.get("created"), (int, float)) or not 0 <= e["created"] < 1e11:
            e["created"] = d.stat().st_mtime
        for k, kind in (("videos", dict), ("memberships", dict), ("collections", list), ("files", list)):
            if not isinstance(e.get(k), kind):
                e[k] = kind()
        e.update({k: clean.library(e)[k] for k in ("videos", "collections")})
        e["memberships"] = {c: [i for i in m if isinstance(i, str)] for c, m in e["memberships"].items() if isinstance(m, list)}
        for m in e["videos"].values():
            if "position" in m:
                m["position"] = jsonio.seconds(m["position"]) or 0
        if e.get("kind") != "library":
            e.pop("store", None)
            e["files"] = [f for f in e["files"] if jsonio.plain(f) and f.split("/")[0] in _BODY and "/" in f]
        else:
            root, store = Path(str(e.get("root") or "")), str(e.get("store") or "")
            e["files"] = [f for f in e["files"] if jsonio.plain(f) and "/" not in f]
            if not self.main or (store and Path(store) != root / f".translay-eliminada-{d.name}"):
                raise ValueError("invalid trash entry")
        return e

    # ------------------------------------------------------------- save
    def _new(self) -> tuple[str, Path]:
        tid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        d = self.dir / tid
        (d / "files").mkdir(parents=True, exist_ok=True)
        return tid, d

    def videos(self, vault, vids: list[str], cleared: bool = False, busy=lambda vid: False) -> dict | None:
        """Moves the videos (data + files) to the trash. cleared: the whole library was emptied. busy: the ones that
        cannot be touched now, which stay (the entry says which ones left)."""
        lib = vault.library
        vids = [v for v in vids if v in lib.data["videos"]]
        if not vids:
            return None
        # reserved until they leave the library: one being moved or deleted is not touched
        with vault.store.leaving(vids, save=True, busy=lambda v: busy(v) or v not in lib.data["videos"]) as mine:
            vids = [v for v in vids if v in mine]
            if not vids:
                raise ValueError(i18n.t("That video is being moved, deleted or recorded. Try again in a moment."))
            entry = self._keep(vault, vids, cleared)
            lib.remove_many(vids)
        return entry

    def _keep(self, vault, vids: list[str], cleared: bool) -> dict:
        lib = vault.library
        tid, d = self._new()
        rels = [rel for vid in vids for rel in _rel_files(self.root, vid)]
        moved, kept = [str(rel).replace("\\", "/") for rel in rels], []
        entry = {
            "id": tid, "kind": "library-cleared" if cleared else "videos", "created": time.time(),
            "vault": vault.id, "vault_name": vault.name, "count": len(vids),
            "title": (i18n.t("“{name}” emptied", name=vault.name) if cleared else
                      (lib.data["videos"][vids[0]].get("title") or vids[0]) if len(vids) == 1
                      else i18n.t("{n} videos", n=len(vids))),
            "videos": {v: lib.data["videos"][v] for v in vids},
            "memberships": {c["id"]: [i for i in c["items"] if i in vids] for c in lib.data["collections"]},
            "collections": [dict(c) for c in lib.data["collections"]] if cleared else [],
            "files": moved,
            "kept": kept,  # in use when deleting: they stayed in place
        }
        # the entry before the files: with a full disk nothing is moved that could not be given back later
        try:
            _write_json(d / "entry.json", entry)
        except OSError:
            shutil.rmtree(d, ignore_errors=True)  # just created and empty
            raise
        for rel, name in zip(rels, list(moved)):
            if not _rename(self.root / rel, d / "files" / rel):
                moved.remove(name)
                kept.append(name)
        if kept:
            try:
                _write_json(d / "entry.json", entry)
            except OSError:  # the previous one stays: on restore, a file that is not in the trash is skipped
                pass
        return entry

    def vault(self, v, own: tuple[str, ...]) -> dict:
        """A removed library: its files are renamed inside its own folder (same
        disk, even if external) and the entry goes to this trash (Main's)."""
        tid, d = self._new()
        store = v.root / f".translay-eliminada-{tid}"
        store.mkdir(parents=True, exist_ok=True)
        moved, kept = [], []
        names = []
        for name in (*own, DIR):  # also its own trash: it comes back with it
            # a pattern (damaged files set aside, temporaries) is searched for; a name is taken as is
            names += sorted(p.name for p in v.root.glob(name)) if "*" in name else [name]
        for name in dict.fromkeys(names):
            p = v.root / name
            if p.exists():
                (moved if _rename(p, store / name) else kept).append(name)
        entry = {"id": tid, "kind": "library", "created": time.time(), "vault": v.id, "vault_name": v.name,
                 "title": i18n.t("Library “{name}”", name=v.name), "root": str(v.root), "store": str(store),
                 "count": len(v.library.data["videos"]), "meta": v.meta, "files": moved, "kept": kept}
        _write_json(d / "entry.json", entry)
        return entry

    # ------------------------------------------------------------ query
    def entries(self) -> list[dict]:
        out = []
        if not self.dir.is_dir():
            return out
        for f in sorted(self.dir.glob("*/entry.json"), reverse=True):
            try:
                e = self._read(f.parent)
            except (OSError, ValueError):
                continue
            for k in ("videos", "collections", "memberships", "meta"):
                e.pop(k, None)
            e["expires"] = e["created"] + KEEP_DAYS * 86400
            out.append(e)
        return out

    def _entry(self, tid: str) -> tuple[dict, Path]:
        d = self.dir / str(tid)
        if not _TID.match(str(tid)) or not (d / "entry.json").exists():
            raise ValueError(i18n.t("The item is no longer in the trash"))
        return self._read(d), d

    # ------------------------------------------------------------- restore
    def restore_videos(self, vault, tid: str, vaults=None) -> list[str]:
        """Returns the videos to their library, with their files and collections. If any is already
        back in a library (you imported it again), it is not overwritten: a notice is given and the entry stays."""
        e, d = self._entry(tid)
        lib = vault.library
        vids = list(e.get("videos", {}))

        def back(vid):
            return (vid in lib.data["videos"] or bool(lib.twins([vid]))
                    or (vaults is not None and vaults.of(vid) not in (None, vault)))
        clash = [vid for vid in vids if back(vid)]
        if clash:
            raise ValueError(
                i18n.t("There’s already a newer copy of that video in your libraries. Delete it before restoring "
                       "the one from the trash.")
                if len(clash) == 1 else
                i18n.t("There are already newer copies of {n} of those videos in your libraries. Delete them before "
                       "restoring the ones from the trash.",
                       n=len(clash)))
        with vault.store.leaving(vids, busy=back) as mine:
            if len(mine) < len(vids):
                raise ValueError(i18n.t("That video is being moved, deleted or recorded. Try again in a moment."))
            return self._restore(lib, e, d)

    def _restore(self, lib, e: dict, d: Path) -> list[str]:
        vids, left = list(e["videos"]), []
        for rel in e.get("files", []):
            src = jsonio.inside(d / "files", rel)
            if not src or not src.exists():
                continue
            folder, _, name = rel.partition("/")
            dst = jsonio.inside(self.root / folder, name)  # that folder may be a link to another drive
            if not dst:
                left.append(rel)
                continue
            if dst.exists():  # something recreated it after deleting (e.g. a voice on its way): what was saved wins
                shutil.rmtree(dst, ignore_errors=True) if dst.is_dir() else dst.unlink(missing_ok=True)
            if not _rename(src, dst):
                left.append(rel)
        for vid, meta in e.get("videos", {}).items():
            lib.data["videos"][vid] = meta
        have = {c["id"] for c in lib.data["collections"]}
        for c in e.get("collections", []):  # emptied library: its collections come back
            if c["id"] not in have:
                lib.data["collections"].append(c)
                have.add(c["id"])
        for c in lib.data["collections"]:
            for vid in e.get("memberships", {}).get(c["id"], []):
                if vid not in c["items"]:
                    c["items"].append(vid)
        lib.save()
        # nothing is deleted with files inside: not even the ones the entry did not name
        for p in (d / "files").rglob("*"):
            f = p.relative_to(d / "files").as_posix()
            if p.is_file() and not any(f == x or f.startswith(x + "/") for x in left):
                left.append(f)
        if left:  # in use now: the entry keeps what is missing, so as not to lose it
            e.update(files=left, videos={}, collections=[], memberships={}, title=e["title"] + " (" + i18n.t("pending files") + ")")
            _write_json(d / "entry.json", e)
        else:
            shutil.rmtree(d, ignore_errors=True)
        return vids

    def restore_vault_files(self, tid: str) -> dict:
        """Returns a removed library's files to its folder. If that folder already holds
        another library (you created one with the same name), it is restored to <folder>-restaurada."""
        e, d = self._entry(tid)
        root = Path(e["root"])
        src_dir = Path(e["store"]) if e.get("store") else d / "files"
        if any((root / n).exists() for n in e.get("files", [])):
            base, n = Path(str(root) + "-restaurada"), 2
            alt = base
            while alt.exists() and any(alt.iterdir()):
                alt, n = Path(f"{base}-{n}"), n + 1
            root = alt
        root.mkdir(parents=True, exist_ok=True)
        left = [n for n in e.get("files", []) if (src_dir / n).exists() and not _rename(src_dir / n, root / n)]
        if left:
            raise ValueError(i18n.t("Some library files are in use. Close them and try again."))
        if e.get("store"):
            shutil.rmtree(src_dir, ignore_errors=True)
        shutil.rmtree(d, ignore_errors=True)
        e["root"] = str(root)
        return e

    # ------------------------------------------------------------- delete for good
    def purge(self, tid: str | None = None, everything: bool = False, older_than_days: float | None = None) -> int:
        """Deletes forever: one entry (tid), all of them (everything) or those older than N days.
        With none of the three, deletes nothing."""
        if not self.dir.is_dir() or not (tid or everything or older_than_days is not None):
            return 0
        n = 0
        now = time.time()
        for d in [x for x in self.dir.iterdir() if x.is_dir() and _TID.match(x.name)]:
            try:
                e = self._read(d)
            except (OSError, ValueError):
                # unreadable (e.g. a power cut while writing it) or not from here: only its folder, by its date
                e = {"id": d.name, "created": d.stat().st_mtime}
            if tid and e.get("id") != tid:
                continue
            if older_than_days is not None and now - e.get("created", now) < older_than_days * 86400:
                continue
            if e.get("store"):
                shutil.rmtree(e["store"], ignore_errors=True)
                try:
                    Path(e["root"]).rmdir()  # the library folder, if it was left empty
                except OSError:
                    pass
            shutil.rmtree(d, ignore_errors=True)
            n += 1
        return n
