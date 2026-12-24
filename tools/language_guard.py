"""Keeps a project in English, so anyone can work on it: comments, texts in the code, docs and commit messages.

  language_guard.py staged                 the lines about to be committed (git hook)
  language_guard.py message FILE           a commit message (git hook)
  language_guard.py repo [PATH] [--count]  every tracked file
  language_guard.py files PATH...          given files
  language_guard.py text                   text on stdin (a pull request, release notes)
  language_guard.py agent                  Claude Code PreToolUse hook (JSON on stdin)
  language_guard.py install | status       the hooks on this PC

Exit code: 0 clean, 1 text in another language found, 2 it could not check.

It looks for Spanish, by its words. Translations are fine where they belong: files with a language in their path
(es.json, es/guide.md, README.es.md) are skipped, of those that hold several (i18n.ts, locales/) only the comments are
checked, and .language-guard.json at the root of the project says the rest:

  {"allow": ["path/glob", ...],            files that hold another language on purpose (samples, word lists)
   "samples": ["path/glob", ...],          files whose data is in other languages: only their comments are checked
   "allow_text": ["exact text", ...]}      stored values that can't change

A line with "language-guard: ok" is skipped too. A project is checked when it has that file, or when this PC's
~/.language-guard/config.json names its repository ({"repos": ["owner/*"], "skip": ["owner/spanish-site"]}). Without the
file only what other programmers read is checked: comments, documentation and messages, not the texts in the code.
"""

from __future__ import annotations

import fnmatch
import io
import json
import re
import shutil
import subprocess
import sys
import tokenize
from pathlib import Path

HOME = Path.home()
CONFIG = HOME / ".language-guard" / "config.json"
PROJECT = ".language-guard.json"
MARK = "language-guard: ok"
MAX_SIZE = 2 * 1024 * 1024
LOCALE = re.compile(r"(?:^|[/._-])(?:es|spa|spanish|pt|por|fr|de|it|ja|ko|zh)(?:[-_][A-Za-z0-9]{2,4})?(?=[/.]|$)", re.I)
CATALOG = re.compile(r"(?:^|/)(?:i18n|locales?|translations?)(?:/|\.\w+$)", re.I)
PROSE = {".md", ".mdx", ".txt"}
TEXT = {".md", ".mdx", ".txt", ".html", ".htm", ".astro", ".vue", ".svelte", ".xml", ".json", ".jsonc", ".yml", ".yaml", ".toml", ".ini", ".cfg",
        ".ps1", ".psm1", ".psd1", ".sh", ".bat", ".cmd", ".sql", ".rb", ".iss", ".nsi", ".nsh", ".csv", ".svg", ".xaml", ".resx", ".razor", ".cshtml"}
CODE = {".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".jsx", ".tsx", ".rs", ".go", ".java", ".kt", ".cs", ".c", ".h", ".cpp", ".hpp", ".cc", ".css", ".scss",
        ".less", ".swift", ".dart", ".php", ".wgsl", ".glsl"}
NAMES = {"Dockerfile", "Makefile", ".gitignore", ".gitattributes", ".dockerignore", ".editorconfig", ".env.example"}
SKIP_NAMES = {"package-lock.json", "Cargo.lock", "yarn.lock", "pnpm-lock.yaml", "uv.lock", "poetry.lock"}

# Spanish words that are not English ones. One word of these is not proof (a name, a quote): see spanish().
STRONG = set("""
el los las una unos unas del al que qué para con sin por pero como cómo cuando cuándo donde dónde más está están estaba eso esa ese esto esta este estos estas
aquí allí ahí ahora antes después luego entonces también tampoco solo sólo sino aunque porque según desde hasta entre sobre bajo cada todo toda todos todas
otro otra otros otras mismo misma mismos nada nadie nunca siempre ya aún todavía muy mucho mucha muchos muchas poco poca pocos menos hay había fue ser sido
siendo tiene tienen tenía puede pueden podría debe deben hace hacen hacer hecho va van sus nos les lo ni sí si se le su tu mi es son era cual cuál quien quién
archivo archivos carpeta carpetas idioma idiomas texto textos frase frases palabra palabras voz voces subtítulos traducción traducir traducido traduce doblaje
doblar doblado cola lista listo lista listos nuevo nueva nuevos nuevas usuario usuarios persona personas equipo equipos servidor página páginas pantalla
ventana botón menú clave claves contraseña enlace enlaces descarga descargas descargar descargando descargado subir subido abrir abre abierto abierta cerrar
cierra cerrado guardar guarda guardado guardada borrar borra borrado eliminar eliminado quitar quita agregar agrega agregado cambiar cambia cambio cambios
crear crea creado escribir escribe leer lee buscar busca buscando mostrar muestra ver vista falta faltan error errores fallo falla prueba pruebas ejemplo
nombre nombres número tamaño tiempo segundos minutos hora horas día días vez veces primero primera segundo segunda último última siguiente anterior mayor menor
mejor peor igual distinto distinta varios varias ambos dos tres cuatro cinco seis siete ocho nueve diez valor valores dato datos función funciones línea líneas
parte partes lado arriba abajo dentro fuera cerca lejos izquierda derecha centro fondo borde color colores tarjeta memoria modelo modelos ajustes opción opciones
biblioteca bibliotecas colección colecciones versión versiones instalar instalador instalado sitio paso pasos orden estado aviso avisos registro informe resumen
usa usar usan uso queda quedan sigue siguen llega sale salen entra entran pasa pasan empieza termina terminar espera esperar esperando corre correr lleva
vuelve volver pone poner sirve necesita permite evita junta calcula mide medir revisa revisar comprueba devuelve recibe manda enviar elegir elige elegido pedir
pide pedido propio propia propios sola solos vacío vacía lleno rápido lento largo corto grande pequeño pequeña alto alta nivel misma cosa cosas algo alguien algún
alguna algunos ningún ninguna ninguno mientras durante además así tal casi apenas quizá sea sean haya fuera fuese hubo han he hemos tras ante contra hacia mediante
""".split())  # language-guard: ok
# Also English words (or names, or code): they only add to other evidence.
WEAK = set("a de en la un y o e no me es se son sin solo sea cola error color colores come van he le lo mi si ya su tu ni nos les do os dos ha has han va fue ser "
           "todo paso persona personas dentro voz modelo memoria salen pone parte corre dato alto alta vista crea menos entre como con para del al lee falla mayor lista valor sale hay".split())
# endings no English word has, but for a few
ENDING = re.compile(r"(?:ción|ciones|[aeiou][a-z]+mente|[a-z]{2}(?:[ai]d[oa]s?|ando|iendo))$")
NOT_ENDING = set("avocado avocados tornado tornados commando commandos colorado canada nevada armada armadas florida libido aikido bravado "
                 "desperado stampedo orlando fernando armando escalado ada idos ".split())
ACCENT = re.compile(r"[áéíóúñü¿¡]", re.I)
ENGLISH = set("the of to and is in it for that with this are be on as not from by an or when if its one only at was has have can which but they so than".split())
WORD = re.compile(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]+")
NOISE = re.compile(r"https?://\S+|#[0-9a-fA-F]{3,8}\b|\b(?=[a-zA-Z]*\d)\w{4,}\b|\b[\w.-]+@[\w.-]+|`[^`]*`|\$\{[^}]*\}|\{\w+\}|--?[a-z][\w-]*|\b\w+(?:[_/\\.]\w+)+\b|\bel-[a-z][\w-]*|</?[a-zA-Z][^>]*>"
                   r"|\bEspañol\b")  # language-guard: ok (how a language names itself)


class CannotCheck(Exception):
    pass


def spanish(text: str) -> bool:
    """Is this text in Spanish? A Spanish word quoted in an English sentence is not."""
    words = [w.lower() for w in WORD.findall(NOISE.sub(" ", text))]
    if not words:
        return False
    strong = [w for w in words if w in STRONG and w not in WEAK or (ENDING.search(w) and w not in NOT_ENDING) or (ACCENT.search(w) and w not in ("café", "résumé", "naïve"))]
    weak = sum(w in WEAK for w in words)
    kinds = len({w for w in words if w in WEAK})
    english = sum(w in ENGLISH for w in words)
    if "¿" in text or "¡" in text:
        strong.append("¿")
    if not strong:
        return weak >= 3 and kinds >= 3 and english == 0 and weak >= len(words) * 0.4
    if len(words) <= 3:
        return english == 0 and len(strong) + weak * 0.5 >= len(words) * 0.5
    return len(strong) + weak * 0.5 >= max(1.5, len(words) * 0.2) and len(strong) + weak * 0.5 > english * 1.2


# ---------- the texts of a file ----------


def python_pieces(src: str):
    inner = getattr(tokenize, "FSTRING_MIDDLE", None)
    layout = (tokenize.NEWLINE, tokenize.NL, tokenize.INDENT, tokenize.DEDENT, tokenize.COMMENT, getattr(tokenize, "ENCODING", None))
    starts = True  # a string that starts a statement is documentation
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type in (tokenize.COMMENT, tokenize.STRING, inner):
                for i, line in enumerate(tok.string.split("\n")):
                    yield tok.start[0] + i, line, tok.type == tokenize.COMMENT or (starts and tok.type == tokenize.STRING)
            starts = tok.type in layout and (tok.type != tokenize.NL or starts) and (tok.type != tokenize.COMMENT or starts)
    except (tokenize.TokenError, SyntaxError, IndentationError):
        yield from line_pieces(src)


TOKENS = re.compile(r"""/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`""", re.S)


def code_pieces(src: str):
    for m in TOKENS.finditer(src):
        first = src.count("\n", 0, m.start()) + 1
        for i, line in enumerate(m[0].split("\n")):
            yield first + i, line, m[0].startswith("/")


def line_pieces(src: str):
    for n, line in enumerate(src.split("\n"), 1):
        yield n, line, bool(re.match(r"\s*(?:#|//|<!--|rem\b|::)", line, re.I))


def pieces(path: str, src: str):
    ext = Path(path).suffix.lower()
    return python_pieces(src) if ext in (".py", ".pyi") else code_pieces(src) if ext in CODE else line_pieces(src)


def looks_at(path: str) -> bool:
    p = Path(path)
    return p.name not in SKIP_NAMES and p.name != PROJECT and (p.suffix.lower() in TEXT | CODE | {".py", ".pyi"} or p.name in NAMES) \
        and not LOCALE.search(path.replace("\\", "/"))


class Project:
    def __init__(self, root: Path) -> None:
        f = root / PROJECT
        self.named = f.is_file()
        try:
            conf = json.loads(f.read_text(encoding="utf-8")) if self.named else {}
        except ValueError as e:
            raise CannotCheck(f"{PROJECT} is not valid JSON: {e}") from e
        self.allow, self.samples = conf.get("allow", []), conf.get("samples", [])
        # longest first: a text may hold a shorter one
        self.texts = sorted(conf.get("allow_text", []), key=len, reverse=True)
        self.drop = re.compile("|".join(rf"(?<!\w){re.escape(t)}(?!\w)" for t in self.texts)) if self.texts else None

    def skips(self, path: str) -> bool:
        return any(fnmatch.fnmatch(path, g) for g in self.allow)

    def find(self, path: str, src: str, lines: set[int] | None = None) -> list[tuple[int, str]]:
        """(line, text) of what is in another language; lines: only those."""
        if self.skips(path) or not looks_at(path):
            return []
        marked = {i for i, line in enumerate(src.split("\n"), 1) if MARK in line}
        out: dict[int, str] = {}
        only_comments = any(fnmatch.fnmatch(path, g) for g in self.samples) or bool(CATALOG.search(path)) \
            or (not self.named and Path(path).suffix.lower() not in PROSE)
        for n, text, comment in pieces(path, src):
            if n in marked or (only_comments and not comment) or len(text) > 3000 or (lines is not None and n not in lines):
                continue
            if path.endswith(".txt") and " " not in text.strip():  # a list of words
                continue
            if spanish(self.drop.sub(" ", text) if self.drop else text):
                out.setdefault(n, text.strip())
        return sorted(out.items())


# ---------- git ----------


def git(*args: str, cwd: Path | None = None, ok: bool = False) -> bytes:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True)
    if r.returncode and not ok:
        raise CannotCheck(f"git {args[0]}: {r.stderr.decode('utf-8', 'replace').strip()}")
    return r.stdout


def root_of(cwd: Path | None = None) -> Path | None:
    top = git("rev-parse", "--show-toplevel", cwd=cwd, ok=True).decode().strip()
    return Path(top) if top else None


def applies(root: Path | None) -> bool:
    if not root:
        return False
    if (root / PROJECT).is_file():
        return True
    if not CONFIG.is_file():
        return False
    url = git("config", "--get", "remote.origin.url", cwd=root, ok=True).decode().strip()
    m = re.search(r"[:/]([^/:]+/[^/]+?)(?:\.git)?$", url)
    conf = json.loads(CONFIG.read_text(encoding="utf-8"))
    name = m[1] if m else ""
    return any(fnmatch.fnmatch(name, g) for g in conf.get("repos", [])) and not any(fnmatch.fnmatch(name, g) for g in conf.get("skip", []))


def read(data: bytes) -> str | None:
    if len(data) > MAX_SIZE or b"\0" in data[:4096]:
        return None
    return data.decode("utf-8", "replace").replace("\r\n", "\n")


def say(found: list[tuple[str, int, str]]) -> int:
    if not found:
        return 0
    for path, n, text in found[:40]:
        print(f"  {path}:{n}: {text[:110]}" if n else f"  {path}: {text[:110]}", file=sys.stderr)
    more = len(found) - 40
    print((f"  … and {more} more\n" if more > 0 else "") + f"\nlanguage-guard stopped this: {len(found)} line(s) not in English.\n"
          "Write them in English; a text people see goes through the project's translations (its catalogues).\n"
          f"Words that must stay (a sample, a stored value): {PROJECT} or \"{MARK}\" on the line.\n", file=sys.stderr)
    return 1


def staged() -> int:
    root = root_of()
    if not applies(root):
        return 0
    assert root
    project, found = Project(root), []
    path, lines = "", {}
    for raw in git("-c", "core.quotepath=off", "diff", "--cached", "-U0", "--no-color", "--no-ext-diff", "--no-renames", "--diff-filter=d", cwd=root).split(b"\n"):
        if raw.startswith(b"+++ b/"):
            path = raw[6:].decode("utf-8", "replace").rstrip("\t")
        elif raw.startswith(b"@@") and (m := re.search(rb"\+(\d+)(?:,(\d+))?", raw)):
            start, count = int(m[1]), int(m[2] or 1)
            lines.setdefault(path, set()).update(range(start, start + count))
    for path, added in lines.items():
        if looks_at(path) and not project.skips(path) and (src := read(git("show", f":{path}", cwd=root))) is not None:
            found += [(path, n, t) for n, t in project.find(path, src, added)]
    return say(found)


def message(file: str) -> int:
    root = root_of()
    if not applies(root):
        return 0
    assert root
    src = Path(file).read_text(encoding="utf-8", errors="replace").split("\n# ------------------------ >8 ------------------------")[0]
    body = "\n".join(x for x in src.split("\n") if not x.startswith("#") and not re.match(r"[A-Z][\w-]+: ", x))
    return say([("commit message", 0, t) for _, t in Project(root).find("message.txt", body)])


def repo(path: str, count: bool) -> int:
    root = root_of(Path(path))
    if not root:
        raise CannotCheck(f"{path} is not in a git repository")
    project, found = Project(root), []
    for name in git("ls-files", "-z", "--cached", "--others", "--exclude-standard", cwd=root).decode("utf-8", "replace").split("\0"):
        f = root / name
        if name and looks_at(name) and not project.skips(name) and f.is_file() and (src := read(f.read_bytes())) is not None:
            found += [(name, n, t) for n, t in project.find(name, src)]
    if count:
        per: dict[str, int] = {}
        for name, _, _ in found:
            per[name] = per.get(name, 0) + 1
        for name, n in sorted(per.items(), key=lambda x: -x[1]):
            print(f"{n:5} {name}")
        print(f"{len(found):5} in {len(per)} files")
        return 1 if found else 0
    if not found:
        print(f"language-guard: {root.name} is in English")
    return say(found)


def files(paths: list[str]) -> int:
    root = root_of() or Path()
    project, found = Project(root), []
    for given in paths:
        f = Path(given)
        if not f.is_file():
            raise CannotCheck(f"{given} is not a file")
        try:
            name = f.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            name = f.name
        if (src := read(f.read_bytes())) is not None:
            found += [(name, n, t) for n, t in project.find(name, src)]
    return say(found)


def text() -> int:
    src = sys.stdin.buffer.read().decode("utf-8", "replace")
    return say([("text", n, t) for n, t in Project(root_of() or Path()).find("text.md", src)])


# ---------- the agents' side ----------

PUBLISH = re.compile(r"\bgh\s+(?:pr|issue|release)\s+(?:create|edit|comment|review)\b")
VALUE = re.compile(r"(?:--(?:title|body|notes|comment)|-[tbn])[= ]+(?:\"((?:\\.|[^\"\\])*)\"|'([^']*)')", re.S)
VALUE_FILE = re.compile(r"(?:--(?:body-file|notes-file)|-F)[= ]+[\"']?([^\s\"']+)")


def agent() -> int:
    """Stops a pull request, issue or release written in another language; commits are the git hooks' work."""
    call = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
    command = str(call.get("tool_input", {}).get("command", ""))
    if not PUBLISH.search(command):
        return 0
    cwd = Path(call.get("cwd") or ".")
    root = root_of(cwd)
    if not applies(root):
        return 0
    assert root
    project = Project(root)
    said = [a or b for a, b in VALUE.findall(command)]
    for name in VALUE_FILE.findall(command):
        f = cwd / re.sub(r"^/([a-zA-Z])/", r"\1:/", name)
        if f.is_file():
            said.append(f.read_text(encoding="utf-8", errors="replace"))
    # A second language under its own heading (### Español) is a translation, not a slip.
    found = [("the text to publish", 0, t) for s in said for _, t in project.find("text.md", re.split(r"^#+ Español\b", s, flags=re.M)[0])]
    return 2 if say(found) else 0


# ---------- installing ----------


def hooks_path() -> str:
    return git("config", "--global", "core.hooksPath", ok=True).decode().strip()


def install() -> int:
    """Adds this check to the global git hooks (skill privacy-guard owns them) and to the agents' settings."""
    hooks = Path(hooks_path() or "")
    if not hooks_path() or not hooks.is_dir():
        raise CannotCheck("there are no global git hooks yet: install the skill privacy-guard first")
    for name, call in (("pre-commit", "staged"), ("pre-merge-commit", "staged"), ("commit-msg", 'message "$1"')):
        d = hooks / f"{name}.d"
        d.mkdir(exist_ok=True)
        (d / "language-guard").write_text(
            '#!/bin/sh\nguard="$HOME/.claude/skills/language-guard/scripts/language_guard.py"\n[ -f "$guard" ] || exit 0\n'
            f'exec "$(command -v python || command -v python3)" -I "$guard" {call}\n', encoding="utf-8", newline="\n")
    settings_file = HOME / ".claude" / "settings.json"
    settings = json.loads(settings_file.read_text(encoding="utf-8"))
    before = settings.setdefault("hooks", {}).setdefault("PreToolUse", [])
    if not any("language_guard.py" in json.dumps(e) for e in before):
        shutil.copy2(settings_file, settings_file.with_suffix(".json.before-language-guard"))
        before.append({"matcher": "Bash|PowerShell", "hooks": [{"type": "command", "command": sys.executable,
                                                               "args": ["-I", str(Path(__file__).resolve()), "agent"], "timeout": 30}]})
        tmp = settings_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(settings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
        tmp.replace(settings_file)
    return status()


def status() -> int:
    hooks = hooks_path()
    on = bool(hooks) and (Path(hooks) / "pre-commit.d" / "language-guard").is_file()
    runs = on and "$name.d" in (Path(hooks) / "pre-commit").read_text(encoding="utf-8")
    f = HOME / ".claude" / "settings.json"
    agents = f.is_file() and "language_guard.py" in f.read_text(encoding="utf-8")
    print(f"git hooks: {'on' if runs else 'OFF'}\nagents' hook: {'on' if agents else 'OFF'}\nthis project: {'checked' if applies(root_of()) else 'not checked'}")
    return 0 if runs and agents else 1


def main(argv: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    try:
        match argv:
            case ["staged"]:
                return staged()
            case ["message", file]:
                return message(file)
            case ["repo", *rest]:
                return repo(next((r for r in rest if not r.startswith("--")), "."), "--count" in rest)
            case ["files", first, *rest]:
                return files([first, *rest])
            case ["text"]:
                return text()
            case ["agent"]:
                return agent()
            case ["install"]:
                return install()
            case ["status"]:
                return status()
        print(__doc__)
        return 2
    except CannotCheck as e:
        print(f"language-guard could not check this, so it stops: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
