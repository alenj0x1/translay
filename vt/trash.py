"""Papelera: lo que se borra (videos, una biblioteca vaciada o eliminada) se guarda 30 días.

Nada se destruye al momento: los archivos se RENOMBRAN a la papelera, siempre dentro del
mismo disco (es instantáneo y no puede quedar a medias: si un archivo está en uso, ese
queda donde estaba y se anota), junto con lo necesario para devolverlos tal cual: datos
de cada video, colecciones en que estaba y, si se eliminó una biblioteca, su configuración.

  <biblioteca>/papelera/<id>/entry.json     qué es, cuándo, qué había
  <biblioteca>/papelera/<id>/files/…        los archivos, con su ruta relativa

Una biblioteca eliminada deja sus archivos en su propio disco
(<carpeta>/.translay-eliminada-<id>/) y su entrada en la papelera de Principal
(data/papelera), que es la que se lista. Al arrancar se vacía lo que tenga más de 30 días.
Nunca se borra una entrada que no se pudo devolver entera.
"""

import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path

from . import clean, i18n, jsonio

KEEP_DAYS = 30
DIR = "papelera"
_TID = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")
_BODY = {"transcripts", "audio", "voices", "youtube", "library"}  # carpetas de donde sale (y adonde vuelve) un video
_SAFE_VID = re.compile(r"^[A-Za-z0-9_-]{8,128}$")


def _rel_files(root: Path, vid: str) -> list[Path]:
    """Archivos de un video dentro de su biblioteca (rutas relativas a la biblioteca)."""
    out = []
    if not _SAFE_VID.fullmatch(vid):  # un id raro nunca apunta fuera de la biblioteca
        return out
    for rel in (Path("transcripts") / f"{vid}.json", Path("transcripts") / f"{vid}.screen.json",
                Path("transcripts") / f"{vid}.agent.json",
                Path("audio") / vid, Path("voices") / vid):
        if (root / rel).exists():
            out.append(rel)
    out += [Path("library") / "captures" / f.name for f in (root / "library" / "captures").glob(f"{vid}.*")]
    # lo dañado que quedó aparte (vt/jsonio.py) también es del video: borrarlo del todo se lo lleva
    out += [Path("transcripts") / f.name for f in (root / "transcripts").glob(f"{vid}.json*.broken-*")]
    folder, stem = (Path("youtube"), vid[3:]) if vid.startswith("yt_") else (Path("library"), vid)
    if (root / folder).is_dir():
        out += [folder / f.name for f in (root / folder).glob(f"{stem}.*")
                if f.stem == stem or re.fullmatch(r"\.json(\.bak)?\.broken-.*", f.name[len(stem):])]
    return out


def _rename(src: Path, dst: Path) -> bool:
    """Renombra (mismo disco: atómico). Si algo está en uso, no mueve nada y devuelve False."""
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
        """main: la de Principal, la única que guarda bibliotecas eliminadas."""
        self.root = root  # carpeta de la biblioteca
        self.main = main
        self.dir = root / DIR

    def _read(self, d: Path) -> dict:
        """Una entrada, sin nada que apunte fuera de su lugar: la carpeta de una biblioteca puede ser de otra persona, y
        lo que diga aquí decide qué se mueve y qué se borra."""
        e = jsonio.finite(jsonio.parse((d / "entry.json").read_text(encoding="utf-8")))
        if not isinstance(e, dict):
            raise ValueError("entrada de papelera inválida")
        e["id"] = d.name
        for k in ("title", "vault_name", "kind"):
            if not isinstance(e.get(k), str):
                e[k] = ""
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
        if e.get("kind") != "biblioteca":
            e.pop("store", None)
            e["files"] = [f for f in e["files"] if jsonio.plain(f) and f.split("/")[0] in _BODY and "/" in f]
        else:
            root, store = Path(str(e.get("root") or "")), str(e.get("store") or "")
            e["files"] = [f for f in e["files"] if jsonio.plain(f) and "/" not in f]
            if not self.main or (store and Path(store) != root / f".translay-eliminada-{d.name}"):
                raise ValueError("entrada de papelera inválida")
        return e

    # ------------------------------------------------------------- guardar
    def _new(self) -> tuple[str, Path]:
        tid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        d = self.dir / tid
        (d / "files").mkdir(parents=True, exist_ok=True)
        return tid, d

    def videos(self, vault, vids: list[str], cleared: bool = False, busy=lambda vid: False) -> dict | None:
        """Mueve a la papelera los videos (datos + archivos). cleared: se vació toda la biblioteca. busy: los que no se
        pueden tocar ahora, que se quedan (la entrada dice cuáles se fueron)."""
        lib = vault.library
        vids = [v for v in vids if v in lib.data["videos"]]
        if not vids:
            return None
        # reservados hasta que salen de la biblioteca: el que se está mudando o borrando no se toca
        with vault.store.leaving(vids, save=True, busy=lambda v: busy(v) or v not in lib.data["videos"]) as mine:
            vids = [v for v in vids if v in mine]
            if not vids:
                raise ValueError(i18n.t("Ese video se está mudando, borrando o grabando. Inténtalo de nuevo en un momento."))
            entry = self._keep(vault, vids, cleared)
            lib.remove_many(vids)
        return entry

    def _keep(self, vault, vids: list[str], cleared: bool) -> dict:
        lib = vault.library
        tid, d = self._new()
        rels = [rel for vid in vids for rel in _rel_files(self.root, vid)]
        moved, kept = [str(rel).replace("\\", "/") for rel in rels], []
        entry = {
            "id": tid, "kind": "biblioteca-vaciada" if cleared else "videos", "created": time.time(),
            "vault": vault.id, "vault_name": vault.name, "count": len(vids),
            "title": (i18n.t("«{name}» vaciada", name=vault.name) if cleared else
                      (lib.data["videos"][vids[0]].get("title") or vids[0]) if len(vids) == 1
                      else i18n.t("{n} videos", n=len(vids))),
            "videos": {v: lib.data["videos"][v] for v in vids},
            "memberships": {c["id"]: [i for i in c["items"] if i in vids] for c in lib.data["collections"]},
            "collections": [dict(c) for c in lib.data["collections"]] if cleared else [],
            "files": moved,
            "kept": kept,  # en uso al borrar: quedaron en su lugar
        }
        # la entrada, antes que los archivos: con el disco lleno no se mueve nada que después no se pueda devolver
        try:
            _write_json(d / "entry.json", entry)
        except OSError:
            shutil.rmtree(d, ignore_errors=True)  # recién creada y vacía
            raise
        for rel, name in zip(rels, list(moved)):
            if not _rename(self.root / rel, d / "files" / rel):
                moved.remove(name)
                kept.append(name)
        if kept:
            try:
                _write_json(d / "entry.json", entry)
            except OSError:  # queda la de antes: al devolver, un archivo que no está en la papelera se salta
                pass
        return entry

    def vault(self, v, own: tuple[str, ...]) -> dict:
        """Una biblioteca eliminada: sus archivos se renombran dentro de su propia carpeta (mismo
        disco, aunque sea externo) y la entrada va a esta papelera (la de Principal)."""
        tid, d = self._new()
        store = v.root / f".translay-eliminada-{tid}"
        store.mkdir(parents=True, exist_ok=True)
        moved, kept = [], []
        names = []
        for name in (*own, DIR):  # también su propia papelera: vuelve con ella
            # un patrón (lo dañado que quedó aparte, temporales) se busca; un nombre se toma tal cual
            names += sorted(p.name for p in v.root.glob(name)) if "*" in name else [name]
        for name in dict.fromkeys(names):
            p = v.root / name
            if p.exists():
                (moved if _rename(p, store / name) else kept).append(name)
        entry = {"id": tid, "kind": "biblioteca", "created": time.time(), "vault": v.id, "vault_name": v.name,
                 "title": i18n.t("Biblioteca «{name}»", name=v.name), "root": str(v.root), "store": str(store),
                 "count": len(v.library.data["videos"]), "meta": v.meta, "files": moved, "kept": kept}
        _write_json(d / "entry.json", entry)
        return entry

    # ------------------------------------------------------------- consultar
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
            raise ValueError(i18n.t("El elemento ya no está en la papelera"))
        return self._read(d), d

    # ------------------------------------------------------------- devolver
    def restore_videos(self, vault, tid: str, vaults=None) -> list[str]:
        """Devuelve los videos a su biblioteca, con sus archivos y colecciones. Si alguno ya volvió
        a estar en una biblioteca (lo importaste de nuevo), no se pisa: se avisa y la entrada queda."""
        e, d = self._entry(tid)
        lib = vault.library
        vids = list(e.get("videos", {}))

        def back(vid):
            return (vid in lib.data["videos"] or bool(lib.twins([vid]))
                    or (vaults is not None and vaults.of(vid) not in (None, vault)))
        clash = [vid for vid in vids if back(vid)]
        if clash:
            raise ValueError(
                i18n.t("Ya hay una copia nueva de ese video en tus bibliotecas. Elimínala antes de restaurar la de la papelera.")
                if len(clash) == 1 else
                i18n.t("Ya hay una copia nueva de {n} de esos videos en tus bibliotecas. Elimínala antes de restaurar la de la papelera.",
                       n=len(clash)))
        with vault.store.leaving(vids, busy=back) as mine:
            if len(mine) < len(vids):
                raise ValueError(i18n.t("Ese video se está mudando, borrando o grabando. Inténtalo de nuevo en un momento."))
            return self._restore(lib, e, d)

    def _restore(self, lib, e: dict, d: Path) -> list[str]:
        vids, left = list(e["videos"]), []
        for rel in e.get("files", []):
            src = jsonio.inside(d / "files", rel)
            if not src or not src.exists():
                continue
            folder, _, name = rel.partition("/")
            dst = jsonio.inside(self.root / folder, name)  # esa carpeta puede ser un enlace a otra unidad
            if not dst:
                left.append(rel)
                continue
            if dst.exists():  # algo lo recreó después de borrar (p. ej. una voz en camino): vale lo guardado
                shutil.rmtree(dst, ignore_errors=True) if dst.is_dir() else dst.unlink(missing_ok=True)
            if not _rename(src, dst):
                left.append(rel)
        for vid, meta in e.get("videos", {}).items():
            lib.data["videos"][vid] = meta
        have = {c["id"] for c in lib.data["collections"]}
        for c in e.get("collections", []):  # biblioteca vaciada: vuelven sus colecciones
            if c["id"] not in have:
                lib.data["collections"].append(c)
                have.add(c["id"])
        for c in lib.data["collections"]:
            for vid in e.get("memberships", {}).get(c["id"], []):
                if vid not in c["items"]:
                    c["items"].append(vid)
        lib.save()
        # nada se borra con archivos adentro: tampoco los que la entrada no nombraba
        for p in (d / "files").rglob("*"):
            f = p.relative_to(d / "files").as_posix()
            if p.is_file() and not any(f == x or f.startswith(x + "/") for x in left):
                left.append(f)
        if left:  # en uso ahora: la entrada queda con lo que falta, para no perderlo
            e.update(files=left, videos={}, collections=[], memberships={}, title=e["title"] + " (" + i18n.t("archivos pendientes") + ")")
            _write_json(d / "entry.json", e)
        else:
            shutil.rmtree(d, ignore_errors=True)
        return vids

    def restore_vault_files(self, tid: str) -> dict:
        """Devuelve los archivos de una biblioteca eliminada a su carpeta. Si en esa carpeta ya hay
        otra biblioteca (creaste una con el mismo nombre), se devuelve a <carpeta>-restaurada."""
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
            raise ValueError(i18n.t("Algunos archivos de la biblioteca están en uso. Ciérralos y vuelve a intentarlo."))
        if e.get("store"):
            shutil.rmtree(src_dir, ignore_errors=True)
        shutil.rmtree(d, ignore_errors=True)
        e["root"] = str(root)
        return e

    # ------------------------------------------------------------- borrar del todo
    def purge(self, tid: str | None = None, everything: bool = False, older_than_days: float | None = None) -> int:
        """Borra para siempre: una entrada (tid), todas (everything) o las más viejas que N días.
        Sin ninguna de las tres, no borra nada."""
        if not self.dir.is_dir() or not (tid or everything or older_than_days is not None):
            return 0
        n = 0
        now = time.time()
        for d in [x for x in self.dir.iterdir() if x.is_dir() and _TID.match(x.name)]:
            try:
                e = self._read(d)
            except (OSError, ValueError):
                # ilegible (p. ej. un corte de luz al escribirla) o no es de aquí: solo su carpeta, según su fecha
                e = {"id": d.name, "created": d.stat().st_mtime}
            if tid and e.get("id") != tid:
                continue
            if older_than_days is not None and now - e.get("created", now) < older_than_days * 86400:
                continue
            if e.get("store"):
                shutil.rmtree(e["store"], ignore_errors=True)
                try:
                    Path(e["root"]).rmdir()  # la carpeta de la biblioteca, si quedó vacía
                except OSError:
                    pass
            shutil.rmtree(d, ignore_errors=True)
            n += 1
        return n
