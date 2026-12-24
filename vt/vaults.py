"""Bibliotecas: varias bibliotecas independientes, cada una en su propia carpeta.

Como las bóvedas de Obsidian: una biblioteca es una carpeta con todo lo suyo, y
puede estar en cualquier lugar (otro disco, por ejemplo):

  <carpeta>/vault.json      nombre, color, ícono y sus preferencias propias
  <carpeta>/library.json    videos y colecciones (vt/library.py)
  <carpeta>/glossary.json   su glosario (vt/glossary.py)
  <carpeta>/transcripts/    transcripciones        <carpeta>/youtube/   descargas
  <carpeta>/library/        archivos importados    <carpeta>/audio/     voz en español
  <carpeta>/voices/         voces de cada video    <carpeta>/people/    personas guardadas

La biblioteca «Principal» es data/ (lo de antes de haber bibliotecas sigue ahí,
sin mover nada). Lo global queda en data/: cola, cookies, preferencias generales
y la lista de bibliotecas, con quién entra a cada una (data/libraries.json).

Un video vive en una sola biblioteca (se puede mover a otra): así la cola, las
transcripciones y los archivos se ubican solo con su id.

Rutas en el navegador: lo de Principal se sirve como siempre (/media/yt/…,
/audio/…); lo de las demás, con el prefijo /v/<id>/ (ver Vault.url).
"""

import re
import shutil
import threading
import time
import unicodedata
import uuid
from collections import ChainMap
from pathlib import Path

from . import clean, i18n, jsonio
from .glossary import Glossary
from .jsonio import read_json, write_json
from .library import Library
from .links import Links
from .store import _SAFE_ID as _SAFE_VID, Store
from .youtube import YouTube

MAIN = "principal"
# preferencias propias de cada biblioteca (las demás son generales)
VAULT_PREFS = ("theme_mode", "import_mode", "download_what")
COLORS = ["#e4572e", "#f3a712", "#29bf12", "#00a5cf", "#7d5ba6", "#e84f9b", "#2b2d42", "#8d6e63"]
ICONS = ["library", "flask", "smile", "music", "book", "globe", "star", "film", "heart", "atom", "cap", "gamepad",
         "ball", "plane", "chat", "brush", "news", "paw"]
_PATTERN = re.compile(r"[a-z0-9]{0,12}")  # semilla del banner (web/js/patterns.js)
# subcarpetas que son de la biblioteca (al eliminarla se borra solo esto, nunca la carpeta entera)
OWN = ("vault.json", "library.json", "glossary.json", "transcripts", "youtube", "library", "audio", "voices",
       "people", "library.tmp", "glossary.tmp", "vault.tmp", "vault.json.bak", "library.json.bak", "glossary.json.bak",
       # lo dañado que quedó aparte (vault.json.broken-* puede tener el hash de una contraseña) y los temporales
       # de una escritura cortada (vt/jsonio.py): patrones, como en glob
       "vault.json*.broken-*", "library.json*.broken-*", "glossary.json*.broken-*",
       "vault.json.*.tmp", "library.json.*.tmp", "glossary.json.*.tmp")
_ID = re.compile(r"^[a-z0-9-]{1,40}$")


def _closed() -> dict:
    """Privada. Su número de contraseña empieza en la hora, para que ninguna sesión de otra biblioteca coincida."""
    return {"mode": "privada", "perm": "ver", "pv": int(time.time())}


class Vault:
    def __init__(self, vid: str, root: Path, cookies: Path, main: bool = False, access: dict | None = None):
        """access: quién entra, según libraries.json, que es de este equipo. None: lo que diga su carpeta (Principal, que
        está en este equipo, o una lista de antes de la 1.18.6)."""
        self.id, self.root, self.main = vid, root, main
        root.mkdir(parents=True, exist_ok=True)
        self.meta_path = root / "vault.json"
        self.meta = {"name": "Principal" if main else root.name, "color": COLORS[0], "icon": "library", "prefs": {}}
        self._lock = threading.Lock()
        closed = False

        def close(d: dict) -> dict:
            # el respaldo es la versión anterior: su acceso puede ser uno que ya se cambió (pública, una contraseña
            # vieja). Falla cerrado: privada y sin contraseña hasta que el dueño la vuelva a elegir
            nonlocal closed
            if d.get("access") and access is None:
                closed = True
                acc = d["access"] if isinstance(d["access"], dict) else {}
                try:
                    pv = int(acc.get("pv") or 0)
                except (TypeError, ValueError):
                    pv = 0
                d = {**d, "access": {"mode": "privada", "perm": "ver", "pv": pv + 1}}
            return d
        # tomado por otro programa: Unreadable (Principal no arranca; otra biblioteca no se abre, sigue en la lista)
        saved, how = jsonio.load_or_fail(self.meta_path, None, check=lambda d: isinstance(d, dict), report=False, fix=close)
        if how == "bak":
            jsonio.note(self.meta_path, "bak", jsonio.aside.get(str(self.meta_path)),
                        **({"kind": "vault_access", "detail": "su acceso volvió a privada"} if closed else {}))
        elif how == "broken":
            jsonio.note(self.meta_path, "broken", jsonio.aside.get(str(self.meta_path)),
                        detail="su nombre y su color volvieron a los iniciales" if access is not None
                        else "su nombre, su color y su acceso volvieron a los iniciales (privada)")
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
        return self.meta["name"]

    def save_meta(self):
        """Sin el acceso: se guarda en libraries.json (Vaults._save), que es de este equipo. La carpeta puede estar
        compartida, y quien pueda escribir en ella no debe poder abrirle la biblioteca a los demás."""
        with self._lock:
            jsonio.write_json(self.meta_path, {**{k: v for k, v in self.meta.items() if self.main or k != "access"}, "id": self.id})

    def forget_folder_access(self):
        """Quita de su carpeta el acceso que dejó una versión anterior (con el hash de la contraseña), también del .bak."""
        if self.main:
            return
        for f in (self.meta_path, self.meta_path.with_name("vault.json.bak")):
            try:
                if b'"access"' in f.read_bytes():
                    self.save_meta()
                    self.save_meta()  # el .bak es siempre la versión anterior
                    return
            except FileNotFoundError:
                pass

    def download(self, vid: str, progress=None, session: str = "ninguna", audio_only: bool = False,
                 careful: bool = False) -> dict:
        """Baja un video de YouTube o de un enlace compartido (vt/links.py) a esta biblioteca."""
        v = self.library.data["videos"].get(vid) or {}
        if v.get("source") == "link":
            return self.links.fetch(vid, v.get("url", ""), progress, audio_only=audio_only)
        return self.youtube.fetch(vid[3:], progress, session, audio_only=audio_only, careful=careful)

    def taken(self, vid: str, what: str = "media") -> bool:
        """¿El video ya tiene su archivo (o su miniatura)? Cuenta también uno que quedó en la carpeta sin anotar."""
        if (self.library.data["videos"].get(vid) or {}).get(what):
            return True
        found = [f.suffix for f in (self.root / "library").glob(f"{glob_escape(vid)}.*")
                 if f.stem.lower() == vid.lower() and f.suffix not in (".part", ".tmp")]
        return ".jpg" in found if what == "thumb" else any(x != ".jpg" for x in found)

    # ------------------------------------------------------------------ rutas
    def url(self, u: str) -> str:
        """Ruta de un archivo de la biblioteca para el navegador."""
        if u and self.prefix and u.startswith(("/media/", "/audio/", "/voices/", "/people/")):
            return self.prefix + u
        return u

    def file(self, u: str) -> Path | None:
        """Archivo en disco de una ruta /media/yt/…, /media/lib/…, /audio/…, /voices/…, /people/…"""
        u = (u or "").split("?")[0]
        for pre, sub in (("/media/yt/", "youtube"), ("/media/lib/", "library"), ("/audio/", "audio"),
                         ("/voices/", "voices"), ("/people/", "people")):
            if u.startswith(pre):
                return jsonio.inside(self.root / sub, u[len(pre):])
        return None

    def public_library(self) -> dict:
        data = self.library.public()
        if self.prefix:  # las rutas de los archivos, con el prefijo de la biblioteca
            data["videos"] = {k: {**v, **{f: self.url(v[f]) for f in ("media", "audio", "thumb", "bg") if v.get(f)}}
                              for k, v in data["videos"].items()}
        return data

    def info(self) -> dict:
        vids = self.library.data["videos"]
        return {"id": self.id, "name": self.name, "color": self.meta.get("color"), "icon": self.meta.get("icon"),
                "pattern": self.meta.get("pattern", ""),
                "path": str(self.root), "main": self.main, "count": len(vids),
                "access": {"mode": (self.meta.get("access") or {}).get("mode", "privada"),
                           "perm": (self.meta.get("access") or {}).get("perm", "ver"),
                           "has_pw": bool((self.meta.get("access") or {}).get("pw"))},
                "downloaded": sum(1 for v in vids.values() if v.get("media"))}

    # ------------------------------------------------------- personas guardadas
    def people(self) -> list[dict]:
        f = self.root / "people" / "people.json"
        return clean.people(read_json(f, []))

    def save_person(self, name: str, wav: Path, text: str, pid: str | None = None) -> dict:
        """Guarda a una persona (nombre y su voz) para usarla en cualquier video de la biblioteca."""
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
        p.update(name=name.strip()[:60] or i18n.t("Sin nombre"), file=file, text=text)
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
        # sin respaldo .bak: una lista anterior podría devolver una biblioteca quitada (y pública). Dañada, queda
        # aparte y solo está Principal: las demás se vuelven a abrir con «Abrir carpeta» (vt/jsonio.py)
        # tomada por otro programa: la app no arranca (Unreadable) en vez de guardar encima solo Principal
        listed = jsonio.load_or_fail(self.path, None, report=False, use_bak=False,
                             check=lambda d: isinstance(d, dict) and isinstance(d.get("list", []), list))
        if listed[1] == "broken":
            jsonio.note(self.path, "broken", jsonio.aside.get(str(self.path)), kind="libraries",
                        detail="solo queda Principal; las demás se abren de nuevo con «Abrir carpeta»")
        saved.update(listed[0] or {})
        self.last = saved.get("last") or MAIN
        self._vaults: dict[str, Vault] = {MAIN: Vault(MAIN, data, self.cookies, main=True)}
        # las que no se pudieron abrir (un disco desconectado, un archivo tomado) siguen en la lista guardada
        self._unopened: list[dict] = []
        gone = saved.get("gone")  # las que se quitaron: id → su carpeta
        self._gone = {k: str(p) for k, p in gone.items()} if isinstance(gone, dict) else {}
        self._arriving: list[str] = []  # bibliotecas a las que se está moviendo algo: no se quitan mientras tanto
        for e in saved["list"]:
            if isinstance(e, dict) and e.get("id") != MAIN and _ID.match(str(e.get("id", ""))):
                try:
                    # solo la lista de una versión anterior toma, una vez, el acceso de la carpeta
                    acc = (e.get("access") or _closed()) if saved.get("v") else None
                    self._vaults[e["id"]] = Vault(e["id"], Path(e["path"]), self.cookies, access=acc)
                except Exception as ex:  # noqa: BLE001  un disco desconectado, o una carpeta con algo raro: las demás abren
                    self._vaults.pop(e["id"], None)
                    self._unopened.append({"id": e["id"], "path": str(e.get("path")),
                                           **({"access": e["access"]} if isinstance(e.get("access"), dict) else {})})
                    print(f"[bibliotecas] {e.get('path')}: {type(ex).__name__}: {ex}", flush=True)
        if self.last not in self._vaults:
            self.last = MAIN
        self.store = RoutedStore(self, lambda: self.main)
        self.library = RoutedLibrary(self)
        # papelera: lo que tiene más de 30 días se borra al arrancar
        from .trash import KEEP_DAYS, Trash

        for v in self._vaults.values():
            try:
                Trash(v.root, main=v.main).purge(older_than_days=KEEP_DAYS)
            except Exception as ex:  # noqa: BLE001  la limpieza nunca impide abrir la app
                print(f"[papelera] {v.name}: {type(ex).__name__}: {ex}", flush=True)
        try:
            if not saved.get("v") and saved["list"]:  # de una versión anterior: el acceso pasa de cada carpeta a este equipo
                self._save()
            for v in self._vaults.values():
                v.forget_folder_access()  # recién ahora: ya está guardado aquí
        except OSError as ex:  # disco lleno, archivo tomado: la app abre igual y el próximo arranque lo termina
            print(f"[bibliotecas] acceso: {type(ex).__name__}: {ex}", flush=True)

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
        """La biblioteca donde está un video."""
        for v in self._vaults.values():
            if video in v.library.data["videos"]:
                return v
        return None

    def home(self, video: str, asked: str | None = None) -> Vault:
        """Dónde va lo que se sube de un video: en la suya; si aún no está en ninguna, en la pedida o en la principal.
        El permiso y la subida preguntan aquí, para no hablar de dos bibliotecas distintas."""
        return self.of(video) or self.get(asked) or self.main

    def holding(self, tr) -> Vault | None:
        """La biblioteca donde se guarda una transcripción abierta (un video puede no estar en ninguna todavía)."""
        return next((v for v in self._vaults.values() if v.store.root == tr.path.parent), None)

    def public(self) -> list[dict]:
        return [v.info() for v in self._vaults.values()]

    def set_last(self, vid: str):
        if vid in self._vaults and vid != self.last:
            self.last = vid
            self._save()

    # ---------------------------------------------------------- administrar
    def create(self, name: str, folder: str = "", color: str = "", icon: str = "", prefs: dict | None = None,
               pattern: str = "") -> Vault:
        name = (name or "").strip()[:60] or "Biblioteca"
        with self._lock:
            plain = unicodedata.normalize("NFKD", name.lower()).encode("ascii", "ignore").decode()  # Océanos → oceanos
            vid = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:24] or "biblioteca"
            base, n = vid, 2
            # tampoco el de una que se quitó: una clave de API o una sesión de aquella abriría esta
            while vid in self._vaults or vid in self._gone or any(e["id"] == vid for e in self._unopened):
                vid, n = f"{base}-{n}", n + 1
            root = Path(folder).expanduser() if folder else self.data / "libraries" / vid
            if not root.is_absolute():
                raise ValueError(i18n.t("La carpeta debe ser una ruta completa (p. ej., D:\\Videos\\Ciencia)"))
            root = root.resolve()
            if any(v.root.resolve() == root for v in self._vaults.values()):
                raise ValueError(i18n.t("La carpeta ya es una biblioteca"))
            if root.exists() and (root / "library.json").exists():
                raise ValueError(i18n.t("La carpeta ya contiene una biblioteca. Usa «Abrir carpeta»"))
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
        """Una carpeta que ya es biblioteca (p. ej. de otro equipo o de un disco externo). Entra privada: quién la ve lo
        decide el dueño de este equipo, no la carpeta. access: el que tenía aquí (vuelve de la papelera)."""
        root = Path(folder).expanduser()
        if not root.is_absolute() or not (root / "library.json").exists():
            raise ValueError(i18n.t("La carpeta no contiene una biblioteca (falta library.json)"))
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
            away = next((e for e in self._unopened if Path(e["path"]) == root), None)  # su disco volvió: es la misma
            if away:
                access = access or away.get("access")
            vid = away["id"] if away else meta.get("id") if _ID.match(str(meta.get("id", ""))) and meta.get("id") != MAIN else ""
            base = vid or re.sub(r"[^a-z0-9]+", "-", root.name.lower()).strip("-")[:24] or "biblioteca"
            vid, n = base, 2
            # el de una que se quitó, solo si es ella: en otra carpeta, sus claves de API abrirían algo ajeno
            while (vid in self._vaults or any(e["id"] == vid for e in self._unopened if e is not away)
                   or (vid in self._gone and not access and Path(self._gone[vid]) != root)):
                vid, n = f"{base}-{n}", n + 1
            v = Vault(vid, root, self.cookies, access=access or _closed())
            # un video ya presente en otra biblioteca queda donde estaba
            dup = [k for k in v.library.data["videos"] if self.of(k)]
            if dup:
                v.library.remove_many(dup)
            v.save_meta()
            self._vaults[vid] = v
            self._gone.pop(vid, None)
            if away:
                self._unopened.remove(away)  # si no, volvería a la lista al quitarla
            self._save()
            return v

    def update(self, vid: str, **kw) -> Vault:
        v = self._vaults[vid]
        if kw.get("name", "").strip():
            v.meta["name"] = kw["name"].strip()[:60]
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
        """Quita la biblioteca de la lista (sus archivos quedan) o la elimina con sus archivos.
        Devuelve sus videos (para quitarlos de la cola)."""
        if vid == MAIN or vid not in self._vaults:
            raise ValueError(i18n.t("La biblioteca Principal no se puede quitar"))
        with self._lock:
            if self._vaults[vid].store.away() or vid in self._arriving:
                raise ValueError(i18n.t("Ese video se está mudando, borrando o grabando. Inténtalo de nuevo en un momento."))
            v = self._vaults.pop(vid)
            self._gone[vid] = str(v.root)
            if self.last == vid:
                self.last = MAIN
            self._save()
        vids = list(v.library.data["videos"])
        for t in list(v.store._cache.values()):
            t.retire()
        if delete_files:  # a la papelera de Principal (30 días), nunca se borra al momento
            from .trash import Trash

            Trash(self.main.root, main=True).vault(v, OWN)
        return vids

    in_use = staticmethod(lambda vid: False)  # una grabación que se está recibiendo o armando (vt/uploads.py)

    def move(self, videos: list[str], dest_id: str, busy=lambda vid: False) -> tuple[int, int]:
        """Mueve videos (con sus archivos) a otra biblioteca. Devuelve (movidos, saltados)."""
        with self._lock:
            dest = self._vaults[dest_id]
            self._arriving.append(dest_id)
        moved = skipped = 0
        try:
            for video in videos:
                src = self.of(video)
                if src is None or src is dest or not _SAFE_VID.fullmatch(video):
                    continue
                # descargándose o procesándose: se deja para no cortar el trabajo. O allá hay uno con el mismo nombre de
                # archivo (solo cambian las mayúsculas): lo pisaría
                def stays(vid):
                    return busy(vid) or self.in_use(vid) or bool(dest.library.twins([vid])) or self.of(vid) is not src
                # hasta que cambia de biblioteca, nadie abre una transcripción nueva ni donde estaba ni donde llega, y
                # ninguna otra mudanza ni borrado lo toca
                with src.store.leaving([video], save="must", busy=stays) as a, dest.store.leaving([video]) as b:
                    if a and b and self._move_files(video, src, dest):
                        moved += 1
                    else:
                        skipped += 1
        finally:
            self._arriving.remove(dest_id)
            if moved:  # aunque algo falle a mitad, lo ya movido queda anotado en el destino
                dest.library.save()
        return moved, skipped

    @staticmethod
    def _move_files(video: str, src: Vault, dest: Vault) -> bool:
        """Los archivos y la entrada de un video, a otra biblioteca. False: algo estaba en uso y todo quedó donde estaba."""
        files = [(f, dest.root / "transcripts")  # una transcripción dañada que quedó aparte (vt/store.py)
                 for f in (src.root / "transcripts").glob(f"{glob_escape(video)}.json.broken-*")]
        files += [(src.root / "transcripts" / f"{video}.json", dest.root / "transcripts"),
                 (src.root / "transcripts" / f"{video}.screen.json", dest.root / "transcripts"),
                 (src.root / "transcripts" / f"{video}.agent.json", dest.root / "transcripts"),
                 (src.root / "audio" / video, dest.root / "audio"),
                 (src.root / "voices" / video, dest.root / "voices")]
        folder, stem = (("youtube", video[3:]) if video.startswith("yt_") else ("library", video))
        files += [(f, dest.root / folder) for f in (src.root / folder).glob(f"{glob_escape(stem)}.*")
                  if f.stem == stem]
        # lo recibido de una grabación: sin su estado, parecería que nunca empezó y se podría grabar encima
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
        except OSError:  # algo en uso: lo ya movido vuelve y el video queda donde estaba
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
    """Transcripciones de cualquier biblioteca: cada video se abre en la suya.
    Lo que no es de un video (root, _cache) es de la biblioteca por defecto."""

    def __init__(self, vaults: Vaults, default):
        self.vaults, self.default = vaults, default

    def _for(self, vid: str) -> Vault:
        return self.vaults.of(vid) or self.default()

    def open(self, vid: str, name: str = ""):
        return self._for(vid).store.open(vid, name)

    def delete(self, vid: str):
        self._for(vid).store.delete(vid)

    def retarget(self, code: str) -> list[str]:
        """Las transcripciones abiertas de todas las bibliotecas pasan al nuevo idioma de destino."""
        return [vid for v in self.vaults.all() for vid in v.store.retarget(code)]

    @property
    def root(self) -> Path:
        return self.default().store.root

    @property
    def _cache(self) -> dict:
        return self.default().store._cache


class RoutedLibrary:
    """Los videos de todas las bibliotecas, para la cola y la exportación (que solo usan ids)."""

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
