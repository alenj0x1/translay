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


def _lock(path: Path) -> threading.Lock:
    with _guard:
        return _locks.setdefault(str(path), threading.Lock())


def _dumps(data, indent):
    for i in range(3):  # otro hilo puede estar cambiando los datos mientras se serializan
        try:
            return json.dumps(data, ensure_ascii=False, indent=indent)
        except RuntimeError:
            if i == 2:
                raise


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
    """Escribe el archivo entero o no lo toca, también si se corta la luz: temporal → disco (fsync) → reemplazo."""
    path = Path(path)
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
        json.loads(path.read_bytes().decode("utf-8-sig"))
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


def set_aside(files) -> list[str]:
    """Los archivos dañados quedan aparte (<nombre>.broken-<fecha>), nunca se borran. Devuelve los nombres nuevos."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = []
    for f in files:
        f = Path(f)
        dst = f.with_name(f"{f.name}.broken-{stamp}")
        n = 2
        while dst.exists():
            dst, n = f.with_name(f"{f.name}.broken-{stamp}-{n}"), n + 1
        try:
            os.replace(f, dst)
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


def load(path: Path, default=None, check=None, report: bool = True, use_bak: bool = True) -> tuple[object, str]:
    """Lee un JSON guardado con write_json. Devuelve (datos, cómo):
      ok          se leyó el archivo
      bak         el archivo estaba dañado: queda aparte y el .bak vuelve a ser el archivo (sigue también de .bak)
      missing     no existe ninguno de los dos: datos = default
      unreadable  no se pudo abrir (otro programa lo tiene tomado): datos = default, nada se toca
      broken      los dos dañados (o el único que hay): quedan aparte y datos = default
    check(datos) → bool: además de ser JSON, que tenga la forma esperada (p. ej. un dict con "videos").
    use_bak=False: lo que da permisos (auth.json, webhooks.json, libraries.json) nunca vuelve a una versión anterior:
    una clave revocada, una contraseña cambiada o un webhook quitado no pueden revivir desde el respaldo."""
    path = Path(path)
    bak = path.with_name(path.name + ".bak")
    bad, unreadable = [], False
    aside.pop(str(path), None)
    for f in (path, bak) if use_bak else (path,):
        try:
            raw = f.read_bytes()
        except FileNotFoundError:
            continue
        except OSError:
            unreadable = True
            continue
        try:
            data = json.loads(raw.decode("utf-8-sig"))
            if check is None or check(data):
                if f is path:
                    _remember(path)
                    return data, "ok"
                moved = []
                if bad:  # el dañado queda aparte y el respaldo vuelve a ser el archivo (sigue también como .bak)
                    with _lock(path):
                        moved = aside[str(path)] = set_aside(bad)
                        try:
                            write_atomic(path, raw.decode("utf-8-sig"))
                        except OSError:
                            pass
                if report:
                    note(path, "bak", moved)
                return data, "bak"
        except ValueError:  # ceros, cortado a la mitad, otra codificación
            pass
        bad.append(f)
    if unreadable:
        return default, "unreadable"
    if not bad:
        return default, "missing"
    moved = aside[str(path)] = set_aside(bad)
    if report:
        note(path, "broken", moved)
    return default, "broken"


def read_json(path: Path, default=None):
    return load(path, default)[0]
