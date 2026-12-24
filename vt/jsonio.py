"""JSON en disco que aguanta un apagón: se escribe aparte, se baja al disco y se reemplaza de una vez.

write_atomic guarda primero en un temporal único (dos hilos no se pisan), lo baja al disco (flush + fsync) y
recién entonces reemplaza el archivo. Sin el fsync, Windows deja los datos en su caché y anota el reemplazo en el
disco: un corte de luz justo después dejaba el archivo nuevo del tamaño correcto pero lleno de ceros (le pasó a
library.json y a su .bak el 2026-12-12, tras un cuelgue del equipo).

write_json además deja la versión anterior como <archivo>.bak, pero solo si esa versión se puede leer: un archivo
dañado nunca reemplaza a un respaldo bueno.

load (y read_json) usa el respaldo si el archivo está dañado. Si los dos lo están (ceros, cortado, basura), los
deja aparte como <archivo>.broken-<fecha> (nada se borra), anota una línea en app.log (vt/diag.py) y devuelve el
valor por defecto: quien lo llama decide cómo rearmarlo (vt/library.py rearma la biblioteca con lo que hay en su
carpeta). Lo reparado queda en `repairs` para avisarle al dueño (vt/session.py).
"""

import json
import math
import os
import shutil
import threading
import time
import uuid
from pathlib import Path

_locks: dict[str, threading.Lock] = {}
_guard = threading.Lock()
# archivo → (tamaño, fecha) de lo último que se escribió o leyó entero: no hace falta volver a leerlo para saber
# que se puede usar como respaldo (una transcripción de 1 MB tarda ~10 ms en leerse)
_good: dict[str, tuple[int, int]] = {}
# lo reparado desde que arrancó la app: {file, how ("bak" | "broken"), aside, at, …}; vt/session.py se lo
# muestra al dueño una vez
repairs: list[dict] = []
aside: dict[str, list[str]] = {}  # archivo → lo que load dejó aparte la última vez (para quien llama con report=False)
# archivos que load no pudo abrir (otro programa los tiene tomados): nada se escribe encima hasta leerlos bien,
# porque lo que hay en memoria son los valores por defecto, no su contenido
_unread: set[str] = set()
LOCK_WAIT_S = 3.0  # cuánto se reintenta abrir un archivo tomado antes de rendirse


class Unreadable(OSError):
    """Un archivo de datos que otro programa tiene tomado. El mensaje es la línea que ve la persona (también en la
    pantalla de inicio de la app de escritorio)."""

    def __init__(self, path):
        self.path = Path(path)
        super().__init__(f"No se pudo abrir {self.path.name} en {self.path.parent}: otro programa lo tiene abierto "
                         "(un antivirus, una sincronización en la nube, un editor). Ciérralo y vuelve a abrir Translay.")


def _lock(path: Path) -> threading.Lock:
    with _guard:
        return _locks.setdefault(str(path), threading.Lock())


def finite(data):
    """Los datos sin NaN ni infinitos (quedan en None): no existen en JSON y el navegador rechaza el mensaje entero."""
    if isinstance(data, float):
        return data if math.isfinite(data) else None
    if isinstance(data, dict):
        return {k: finite(v) for k, v in data.items()}
    if isinstance(data, (list, tuple)):
        return [finite(v) for v in data]
    return data


def encode(data, indent=None) -> str:
    """JSON que cualquiera puede leer: con un NaN o un infinito en los datos, se escribe sin él."""
    try:
        return json.dumps(data, ensure_ascii=False, indent=indent, allow_nan=False)
    except ValueError:
        return json.dumps(finite(data), ensure_ascii=False, indent=indent, allow_nan=False)


def seconds(value) -> float | None:
    """Un momento del video que llega de afuera, en segundos (nunca negativo), o None si no es un tiempo posible."""
    try:
        t = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return max(0.0, t) if math.isfinite(t) and t < 1e6 else None


def parse(text):
    """json.loads, con un solo tipo de error: miles de listas una dentro de otra también son un archivo dañado."""
    try:
        return json.loads(text)
    except RecursionError:
        raise ValueError("JSON demasiado anidado") from None


def plain(name) -> bool:
    """¿Es una ruta relativa común («a/b.wav»)? Se mira antes de tocar el disco: con «\\\\equipo\\carpeta», solo preguntar
    si existe ya hace que Windows se conecte a ese equipo con la cuenta de la persona."""
    return (isinstance(name, str) and bool(name) and not any(c in name for c in "\\:\0") and not name.startswith("/")
            and ".." not in name.split("/"))


def inside(root, name) -> Path | None:
    """El archivo `name` de la carpeta `root`, o None si apunta fuera de ella: el nombre viene de un archivo de datos,
    y una carpeta de biblioteca puede ser de otra persona."""
    if not plain(name):
        return None
    try:
        root = Path(root).resolve()
        f = (root / name).resolve()
    except (OSError, ValueError):
        return None
    return f if f != root and f.is_relative_to(root) else None


def _dumps(data, indent):
    for i in range(3):  # otro hilo puede estar cambiando los datos mientras se serializan
        try:
            return encode(data, indent)
        except RuntimeError:
            if i == 2:
                raise


dumps = _dumps  # para quien escribe con write_atomic (vt/store.py): reintenta si otro hilo cambia los datos


def replace(tmp: Path, path: Path, tries: int = 20):
    """os.replace que reintenta: en Windows no se puede reemplazar un archivo que otro programa tiene abierto en ese
    momento (un antivirus, el indexador, alguien que lo lee), y la cola perdía el video con «Access is denied»."""
    for i in range(tries):
        try:
            return os.replace(tmp, path)
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(0.1)


def _remember(path: Path):
    try:
        st = os.stat(path)
        _good[str(path)] = (st.st_size, st.st_mtime_ns)
    except OSError:
        _good.pop(str(path), None)


def write_atomic(path: Path, text: str):
    """Escribe el archivo entero o no lo toca, también si se corta la luz: temporal → disco (fsync) → reemplazo.
    Un archivo que load no pudo abrir no se pisa (Unreadable) hasta leerlo bien."""
    path = Path(path)
    if str(path) in _unread:
        raise Unreadable(path)
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(text.encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
        replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    _remember(path)


def _parses(path: Path) -> bool:
    """¿El archivo es JSON completo? (lo recién escrito por esta app no se vuelve a leer)."""
    try:
        st = os.stat(path)
        if _good.get(str(path)) == (st.st_size, st.st_mtime_ns):
            return True
        parse(path.read_bytes().decode("utf-8-sig"))
    except (OSError, ValueError):
        return False
    _remember(path)
    return True


def write_json(path: Path, data, indent: int | None = 1, backup: bool = True):
    path = Path(path)
    with _lock(path):
        text = _dumps(data, indent)
        # la versión anterior queda de respaldo (el archivo nunca falta), si se puede leer
        if backup and path.exists() and _parses(path):
            bak = path.with_name(path.name + ".bak")
            try:
                bak.unlink(missing_ok=True)
                os.link(path, bak)  # mismo contenido sin copiarlo: el reemplazo de abajo deja al .bak con el anterior
            except OSError:
                try:
                    shutil.copyfile(path, bak)
                except OSError:
                    pass
        write_atomic(path, text)


def set_aside(files, copy: bool = False) -> list[str]:
    """Los archivos dañados quedan aparte (<nombre>.broken-<fecha>), nunca se borran. Devuelve los nombres nuevos.
    copy: se copian y el original queda (quien llama lo reemplaza cuando ya tiene con qué)."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = []
    for f in files:
        f = Path(f)
        dst = f.with_name(f"{f.name}.broken-{stamp}")
        n = 2
        while dst.exists():
            dst, n = f.with_name(f"{f.name}.broken-{stamp}-{n}"), n + 1
        try:
            shutil.copy2(f, dst) if copy else os.replace(f, dst)
            out.append(dst.name)
        except OSError:
            pass
    return out


def note(path: Path, how: str, aside: list[str] | None = None, **extra):
    """Una reparación: una línea en app.log y la lista para avisarle al dueño."""
    from . import diag

    path = Path(path)
    item = {"file": str(path), "name": path.name, "how": how, "aside": aside or [], "at": time.time(), **extra}
    repairs.append(item)
    if how == "bak":
        msg = f"{path} estaba dañado: se usó su copia {path.name}.bak" + (f" (el dañado quedó como {aside[0]})" if aside else "")
    else:
        both = any(a.startswith(path.name + ".bak.") for a in aside or [])
        msg = (f"{path} y su copia estaban dañados" if both else f"{path} estaba dañado") + \
            f" (quedó aparte: {', '.join(aside or []) or '-'})"
    if extra.get("detail"):
        msg += "; " + str(extra["detail"])
    diag.error("datos.reparado", msg)
    return item


_LOCKED, _BAD = object(), object()  # tomado por otro programa · no es el JSON esperado


def _read(f: Path, wait: float):
    """Los bytes del archivo, None si no existe o _LOCKED si otro programa lo tiene tomado (se reintenta `wait` s)."""
    end = time.monotonic() + wait
    while True:
        try:
            return f.read_bytes()
        except FileNotFoundError:
            return None
        except OSError:
            if time.monotonic() >= end:
                return _LOCKED
            time.sleep(0.25)


def _parse(raw, check):
    try:
        data = parse(raw.decode("utf-8-sig"))
    except ValueError:  # ceros, cortado a la mitad, otra codificación
        return _BAD
    return data if check is None or check(data) else _BAD


def load(path: Path, default=None, check=None, report: bool = True, use_bak: bool = True,
         aside_broken: bool = True, wait: float | None = None, fix=None) -> tuple[object, str]:
    """Lee un JSON guardado con write_json. Devuelve (datos, cómo):
      ok          se leyó el archivo
      bak         el archivo estaba dañado: queda aparte y el .bak vuelve a ser el archivo (sigue también de .bak)
      missing     no existe ninguno de los dos: datos = default
      unreadable  no se pudo abrir (otro programa lo tiene tomado) aun reintentando: datos = default, nada se toca
                  y write_json/write_atomic no lo pisan (Unreadable) hasta que un load lo lea bien. Un archivo tomado
                  nunca pasa al .bak: sería la versión anterior, y el próximo guardado sacaría al bueno
      broken      los dos dañados (o el único que hay): quedan aparte (aside_broken=False: quedan donde están, para
                  quien los reemplaza recién cuando tiene con qué) y datos = default
    check(datos) → bool: además de ser JSON, que tenga la forma esperada (p. ej. un dict con "videos").
    fix(datos) → datos: cómo queda lo que sale del respaldo, antes de volver a ser el archivo (vt/vaults.py le cierra
    el acceso): lo anterior sin corregir nunca llega al disco, ni si la app se corta justo después.
    use_bak=False: lo que da permisos (auth.json, webhooks.json, libraries.json) nunca vuelve a una versión anterior:
    una clave revocada, una contraseña cambiada o un webhook quitado no pueden revivir desde el respaldo."""
    path = Path(path)
    key = str(path)
    wait = LOCK_WAIT_S if wait is None else wait
    aside.pop(key, None)
    raw = _read(path, wait)
    if raw is _LOCKED:
        _unread.add(key)
        return default, "unreadable"
    if raw is not None:
        data = _parse(raw, check)
        if data is not _BAD:
            _unread.discard(key)
            _remember(path)
            return data, "ok"
    bad = [path] if raw is not None else []
    bak = path.with_name(path.name + ".bak")
    braw = _read(bak, wait) if use_bak else None
    if braw is _LOCKED:  # el archivo no sirve y el respaldo está tomado: no se toca nada
        _unread.add(key)
        return default, "unreadable"
    _unread.discard(key)
    if braw is not None:
        data = _parse(braw, check)
        if data is not _BAD:
            text = braw.decode("utf-8-sig")
            if fix:
                data = fix(data)
                text = dumps(data, 1)
            moved = []
            if bad or fix:  # el dañado queda aparte y el respaldo vuelve a ser el archivo (sigue también como .bak)
                with _lock(path):
                    moved = aside[key] = set_aside(bad)
                    try:
                        write_atomic(path, text)
                    except OSError:
                        pass
            if report:
                note(path, "bak", moved)
            return data, "bak"
        bad.append(bak)
    if not bad:
        return default, "missing"
    if not aside_broken:
        return default, "broken"
    moved = aside[key] = set_aside(bad)
    if report:
        note(path, "broken", moved)
    return default, "broken"


def load_or_fail(path: Path, default=None, check=None, **kw) -> tuple[object, str]:
    """load para lo que la app necesita para arrancar: tomado por otro programa, no arranca (Unreadable, con un
    mensaje que la persona entiende) en vez de seguir con los valores por defecto y guardarlos encima."""
    data, how = load(path, default, check, **kw)
    if how == "unreadable":
        raise Unreadable(path)
    return data, how


def read_json(path: Path, default=None):
    return load(path, default)[0]
