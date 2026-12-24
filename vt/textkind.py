"""What is each line of text that appears in a video? An extensible registry of kinds.

  KINDS                 name → Kind (label, whether it is translated, whether it forms code blocks)
  register(...)         adds a kind: `@register("email", "Email", order=25)` on its function
  kind(text)            the kind of a line ("text" if none recognizes it)
  settle(kinds)         corrects a block: in a code one, the doubtful is code too
  translatable(name)    is it translated? (common text and comments yes; code no)

In a programming course, translating `return data` or `pip install requests` ruins what is
on screen: code, commands and links are left as they are, and comments are translated.

Each kind is a function `text → bool | float`: those that return bool decide on their own, in order
(lowest `order` first); those that return a score compete and the highest wins if it reaches its
`threshold`. For Translay to recognize a new element, just register its function here; the
rest (tracking, saving, the view) uses the name and label from the registry.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

DEFAULT = "text"


@dataclass(frozen=True)
class Kind:
    name: str
    label: str                       # what it is called in the view
    test: Callable[[str], object]    # bool (decides) or float (score)
    order: int = 50                  # in what order it is tried
    translate: bool = False          # translated and placed on top of the original
    block: bool = False              # dominates its block: the doubtful around it becomes this kind
    threshold: float = 1.0           # minimum score (scored ones only)
    joiner: str = " "                # how its lines are joined into a block
    where: bool = False              # the function also receives where it is: test(text, ctx), ctx = {h, y}


KINDS: dict[str, Kind] = {}


def register(name: str, label: str, **opts):
    """Decorator: registers the function as the recognizer of kind `name`."""
    def wrap(fn):
        KINDS[name] = Kind(name, label, fn, **opts)
        return fn
    return wrap


def translatable(name: str) -> bool:
    k = KINDS.get(name)
    return bool(k and k.translate)


def joiner(name: str) -> str:
    k = KINDS.get(name)
    return k.joiner if k else " "


_LETTERS = re.compile(r"[^\W\d_]")


def _letters(s: str) -> int:
    return len(_LETTERS.findall(s))


# what the editor or console puts in front of the code: line number, Jupyter cell, Python prompt
_GUTTER = re.compile(r"^(?:\d{1,4}\s+(?=\S)|\[\d*\]:?\s*|In \[\d*\]:\s*)")
_REPL = re.compile(r"^(?:>>>|\.\.\.)\s")


def gutter(text: str) -> str:
    """The line without the editor's line number or the cell mark: `22 activity = [` → `activity = [`."""
    t = text.strip()
    m = _GUTTER.match(t)
    return t[m.end():] if m and m.end() < len(t) else t


def kind(text: str, ctx: dict | None = None) -> str:
    """ctx: where the line is, as a fraction of the frame: {"h": height, "y": top}. Without ctx, the kinds
    that depend on position (the interface) are not tried."""
    t = text.strip()
    if _REPL.match(t):
        return "code"  # >>> import this
    t = gutter(t)
    scores: list[tuple[float, int, str]] = []
    for k in sorted(KINDS.values(), key=lambda k: k.order):
        if k.where:
            if ctx is None:
                continue
            r = k.test(t, ctx)
        else:
            r = k.test(t)
        if isinstance(r, bool):
            if r:
                return k.name
        elif r is not None and r >= k.threshold:
            scores.append((float(r), -k.order, k.name))
    return max(scores)[2] if scores else DEFAULT


def settle(kinds: list[str]) -> list[str]:
    """In a block where the majority is of a dominating kind (code, commands), what was left
    as common text is too: lone `data`, `else`, `end` are not sentences."""
    hard = [k for k in kinds if k in KINDS and KINDS[k].block]
    if len(hard) >= 2 and len(hard) * 2 >= sum(k != "noise" for k in kinds):
        main = max(set(hard), key=hard.count)
        return [main if k == DEFAULT else k for k in kinds]
    return kinds


# ------------------------------------------------------------------- kinds
KINDS[DEFAULT] = Kind(DEFAULT, "Text", lambda t: None, order=999, translate=True)  # what nobody recognizes


@register("noise", "Noise", order=0)
def _noise(t: str) -> bool:
    """Icons and leftovers: fewer than two letters."""
    return _letters(t) < 2


# without `'` (VB) or `* ` (JSDoc): in videos they were almost always a cut-off string or a modified file
_COMMENT = re.compile(r"^(?://|#(?![\w-]*[({=<])(?!include\b|define\b|pragma\b|region\b)|/\*|\*/|<!--|--\s"
                      r"|rem\s)", re.I)


# line height (fraction of the frame, with the box margin). Measured in tools/lab/screentext.py: the
# sidebar and tabs of a shared browser measure 0.020–0.030; real titles, from 0.030.
UI_H = 0.0295     # below this, interface lettering (~21 px at 720p)
UI_UNSURE_H = 0.036
UI_UNSURE_CONF = 0.95  # at the edge, what OCR reads with little confidence is misread interface (0.77–0.94);
                       # content of that size reads at 0.97–1.00
UI_SCREEN = 5  # small texts in the same frame from which it counts as a screen (browser, editor, app)
UI_GARBLED_CONF = 0.85  # on a screen, below this the reading comes out garbled (measured on the Office ribbon)
_FUNCTION_WORDS = {"the", "a", "an", "to", "of", "and", "in", "for", "is", "it", "you", "with", "on", "that", "this",
                   "can", "are", "be", "your", "how", "what", "i", "if", "do", "my", "we", "our", "from", "by", "or",
                   "as", "at", "was", "will", "me", "when", "there", "they", "about"}


def _prose(toks: list[str]) -> bool:
    """A sentence? Five words or more with at least two linking words (the, to, you…)."""
    words = [w.strip(".,;:!?()\"'").lower() for w in toks]
    fw = sum(w in _FUNCTION_WORDS for w in words)
    return (len(words) >= 5 and fw >= 2) or (len(words) >= 6 and fw >= 1)
_SHORTCUT = re.compile(r"^(?:\^[A-Za-z\\\]_]|M-[A-Za-z])")
_KEY = re.compile(r"^(?:ESC|TAB|CAPS|SHIFT|CTRL|ALT|FN|ENTER|RETURN|BACK|DEL|INS|HOME|END|PGUP|PGDN|SPACE|WIN|CMD|OPT|"
                  r"F\d{1,2})+$", re.I)  # whole keys, also glued together (CTRLALT); `Optious` is not Option
_MENU = {"File", "Edit", "View", "Selection", "Find", "Go", "Goto", "Run", "Terminal", "Help", "Window", "Tools",
         "Insert", "Format", "Cell", "Kernel", "Widgets", "Project", "History", "Bookmarks", "Profiles", "Shell",
         "Develop", "Navigate", "Refactor", "Build", "Debug", "Tabs", "Extensions", "Preferences", "Toolbelt",
         # the file sidebar (Finder, Explorer) and Jupyter's menus
         "Favorites", "Applications", "Desktop", "Documents", "Downloads", "Recent", "Devices", "Users", "Pictures",
         "Music", "Videos", "Markdown", "NBConvert",
         # the Office ribbon (PowerPoint, Excel, Word), also in UPPERCASE
         "Home", "Draw", "Design", "Layout", "Formulas", "Data", "Review", "Automate", "Developer", "Transitions",
         "Animations", "Slide", "Show", "Add-ins", "References", "Mailings", "Pivot", "Copilot"}
_KEY_ROW = re.compile(r"^(?:ESC|TAB|CAPS|SHIFT|CTRL|ALT|ENTER)[A-Z]{3,}$")


@register("ui", "Interface", order=3, where=True)
def _ui(t: str, ctx: dict) -> bool:
    """Small, short lettering: tabs, bookmarks, menus and bars of a shared screen. Covered it would be
    unreadable, and OCR misreads it at that size. A comment or a small sentence is translated."""
    if _COMMENT.match(t):
        return False
    toks = t.split()
    if toks and sum(bool(_SHORTCUT.match(w)) for w in toks) >= max(1, len(toks) // 4) and len(toks) <= 10:
        return True  # shortcut bar of a terminal editor: ^X Exit, M-U Undo
    keys = sum(bool(_KEY.match(w)) or (w.isupper() and bool(_KEY_ROW.match(w))) for w in toks)  # CTRL, CAPSASDF
    single = sum(len(w) == 1 and not w.isdigit() for w in toks)  # Q W E R T Y, S M L
    keyish = sum(bool(_KEY.match(w)) or (len(w) <= 2 and not w.isdigit() and not (w.isalpha() and w.islower()))
                 or (w.isupper() and bool(_KEY_ROW.match(w))) for w in toks)
    # a drawn keyboard (ESC, TAB Q W E R T Y, CTRL ALT, F1 F2): real keys or a row of loose
    # letters; `3. Why It Wo` (a title appearing) no
    if toks and keyish / len(toks) >= 0.75 and (keys or single >= 3):
        return True
    menu = sum(w in _MENU or w.title() in _MENU for w in toks)
    if (menu >= 3 or (menu >= 2 and len(toks) <= 4)) and not re.search(r"[.!?,]", t):
        return True  # an app's menu bar: File Edit View … Help
    if ctx.get("small", UI_SCREEN) < UI_SCREEN:
        return False  # few small texts in the frame: it is an animation or a slide, not a screen
    h = ctx.get("h", 1)
    if ctx.get("conf", 1) < UI_GARBLED_CONF:
        return True  # on a screen, a doubtful reading is never covered with a translation ("Bring FowardAlig3.79 m")
    if h < UI_UNSURE_H and ctx.get("conf", 1) < UI_UNSURE_CONF:
        return True  # small and misread on a screen: tabs and lists the detector merged into one strip
    if _prose(toks):
        return False  # a well-read sentence (a forum, an article on screen): it is read, it is not a button
    words = [w for w in toks if _letters(w)]
    sentence = len(words) >= 3 and re.search(r"[.!?]$", t)
    return h < UI_H and len(words) <= 6 and not sentence


@register("comment", "Comment", order=10, translate=True)
def _comment(t: str) -> bool:
    """// …, # …, /* … */, <!-- … -->, -- … (SQL), ; … , REM …"""
    return bool(_COMMENT.match(t))


_MARK = re.compile(r"^(\s*(?://+|#+|/\*+|\*+|<!--|--|;+|rem\b|')\s*)(.*?)(\s*(?:\*/|-->)\s*)?$", re.I | re.S)


def comment_parts(text: str) -> tuple[str, str, str]:
    """`# read the config` → ("# ", "read the config", ""): the mark is kept and only the text is translated."""
    m = _MARK.match(text)
    return (m.group(1), m.group(2), m.group(3) or "") if m else ("", text, "")


@register("hashtag", "Hashtag", order=9)
def _hashtag(t: str) -> bool:
    """#rtgfx4all: a social media tag, a single word stuck to the #, is left as is (a code
    comment has a space after the #)."""
    return bool(re.fullmatch(r"#[A-Za-z][\w]{2,}", t))


@register("handle", "Account", order=14)
def _handle(t: str) -> bool:
    """@monarchwebworld: a social media account is left as is."""
    return bool(re.fullmatch(r"@[\w.]{3,}", t))


@register("email", "Email", order=15)
def _email(t: str) -> bool:
    return bool(re.fullmatch(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", t))


_URL = re.compile(r"^(?:https?:/+|www\.)\S+$|^[\w-]+(?:\.[\w-]+)*\.(?:com|org|net|io|dev|app|ai|co|edu|gov|"
                  r"me|tv|ly|gg|xyz|info|es|mx|ar|br|uk|de)(?:/\S*)?$", re.I)


@register("link", "Link", order=20)
def _link(t: str) -> bool:
    return bool(_URL.match(t))


_PROMPT = re.compile(r"^(?:\$|>|%|#)\s+\S|^(?:PS\s+)?[A-Za-z]:\\[^>]*>\s*\S|^[\w.-]+@[\w.-]+[:~][^$#]*[$#]\s")
CLI = {
    "pip", "pip3", "pipx", "uv", "uvx", "python", "python3", "py", "conda", "poetry", "npm", "npx", "pnpm", "yarn",
    "bun", "deno", "node", "git", "gh", "cd", "ls", "dir", "mkdir", "rm", "rmdir", "cp", "mv", "cat", "echo",
    "touch", "chmod", "chown", "sudo", "apt", "apt-get", "brew", "winget", "choco", "docker", "kubectl", "helm",
    "dotnet", "cargo", "rustup", "go", "java", "javac", "mvn", "gradle", "curl", "wget", "ssh", "scp", "export",
    "source", "make", "cmake", "gcc", "g++", "clang", "composer", "php", "artisan", "rails", "bundle",
    "gem", "flutter", "dart", "terraform", "az", "aws", "gcloud", "code", "nano", "vim", "grep",
    "tar", "unzip", "systemctl", "ollama", "ng", "vite", "tsc", "jest", "pytest", "ffmpeg", "yt-dlp",
}


@register("command", "Command", order=30, block=True, joiner="\n")
def _command(t: str) -> bool:
    """With a prompt ($, >, PS C:\\…>) or starts with a known console program and has its arguments."""
    m = _PROMPT.match(t)
    if m:
        rest = t[1:].split() if t[0] in ">%#" else None
        # `> OUTLINE` (an editor tree) is not a prompt: after > comes a known program
        return rest is None or (bool(rest) and rest[0] in CLI)
    m = re.match(r"^[\w.~/-]+\s?>\s+(\S+)", t)
    if m and m.group(1) in CLI:
        return True  # a folder's prompt: docker-demo > docker run myapp
    words = t.split()
    # the program in lowercase, as it is typed (`Python version:` is a title) and an argument shaped
    # like an argument (`cat = [...]` is code; `python +`, nothing)
    return words[0] in CLI and len(words) > 1 and bool(_ARG.match(words[1])) and words[1] not in _PROSE \
        and not re.search(r"[.!?:]$", t) \
        and bool(re.search(r"(^|\s)--?\w|[\\/.@=]", t) or len(words) <= 4)


# `python is now available…`: after the program comes a word from a sentence, not an argument
_PROSE = {"is", "are", "was", "were", "will", "can", "has", "have", "the", "a", "an", "and", "or", "to", "for", "in",
          "on", "of", "with", "that", "this", "it", "also", "now", "lets", "let's"}
_ARG = re.compile(r"^(?:--?\w|[a-z0-9./~\"'$*][\w./\\:@=~\"'*,-]*$)")


KEYWORDS = {
    "def", "class", "function", "func", "fn", "const", "let", "var", "return", "import", "from", "export",
    "async", "await", "public", "private", "protected", "static", "void", "int", "string", "bool", "float",
    "double", "char", "using", "namespace", "package", "struct", "enum", "interface", "impl", "elif", "else",
    "switch", "case", "try", "catch", "except", "finally", "throw", "raise", "new", "lambda", "yield", "pub",
    "mut", "val", "type", "extends", "implements", "include", "require", "module", "select", "insert",
    "update", "delete", "create", "where", "print", "console", "self", "this", "null", "none", "true",
    "false", "nil", "foreach", "while", "for", "if", "end", "begin", "then", "do", "unless", "#include",
    "#define",
}
# keywords that are also common words in English: they add little without code symbols
_SOFT = {"for", "if", "do", "end", "then", "while", "type", "new", "case", "select", "update", "delete",
         "create", "where", "print", "from", "import", "return", "set", "begin", "include", "module",
         "require", "true", "false", "none", "this", "self", "try", "else", "export"}
_CALL = re.compile(r"[A-Za-z_]\w*\(")  # `print(`: a call has no space (`Outputs (code)` is text)
_ACCESS = re.compile(r"\b[A-Za-z_]\w+(?:\.[A-Za-z_]\w+)+\b")  # os.path, app.run; not acronyms (U.S., V.C)
_CAMEL = re.compile(r"\b\w*[a-z][A-Z]\w*\b")  # camelCase, PascalCase, EFMigrations
_SNAKE = re.compile(r"\b[a-z]+_[a-z_\d]+\b")
_OPS = re.compile(r"=>|->|==|!=|<=|>=|:=|\+=|-=|&&|\|\||::|</?\w+[^>]*>|[{};]\s*$|^\s*[{}\])]")
_ASSIGN = re.compile(r"^\s*[\w.\[\]\"']+\s*[:=]\s*\S")
_IMPORT = re.compile(r"^(?:import\s+[\w{*][^.!?]*\s+from\s+\S|from\s+[\w.]+\s+import\s|import\s+[\w.]+(?:\s+as\s+\w+)?$"
                     r"|using\s+[\w.]+;)")
# data: hex dumps, versions, times, loose numbers (`00 64 09 cd`, `3.7.3`, `22:22:05`)
_DATUM = re.compile(r"^[(\[]?(?:[0-9a-fA-F]{2}|v?\d+(?:[.:,]\d+)*[.,%)\]]?|0x[0-9a-fA-F]+)[,)\]]?$")
# Python and similar: `if True:`, `class Reptile:`, `else:`, `def f(x):`
_BLOCK_KW = re.compile(r"^(?:if|elif|else|for|while|def|class|try|except|finally|with|match|case|async def)\b[^.!?]*:")
_MULTI_ASSIGN = re.compile(r"^\s*\w+(?:\s*,\s*\w+)+\s*=\s*\S")
_ARITH = re.compile(r"\b\w+\s[*%]\s\w+|\)\s*:")  # without `/`: in prose it means "or" (`Tool calls / MCP calls`)
_FILE = re.compile(r"\b[\w-]{2,}\.(?:py|ipynb|js|mjs|ts|tsx|jsx|json|md|html|css|scss|ya?ml|toml|rs|go|java|kt|cs|cpp|"
                   r"c|h|rb|php|sh|ps1|bat|txt|csv|db|sql|xml|lock|env|cfg|ini|dockerfile)\b"
                   r"|\b(?-i:[a-z][\w-]*\.[a-z]{2,10})\b", re.I)  # any extension, lowercase only
# files without extension, with their exact spelling (`DOCKERFILE` in a title is text)
_BARE_FILE = re.compile(r"\b(?:Dockerfile|Makefile|README\.?|LICENSE|Gemfile|Procfile|Jenkinsfile)\b")
_NUMBERED = re.compile(r"^[A-Za-z][a-z]*\d+$")  # linode2, file10: file listings
_VIM = re.compile(r"^:(?:wq?|q|x|w!|q!|wq!|set\b.*|\d+)$")
_PATH = re.compile(r"(?:^|[\s:(])~?/?[\w.-]+/[\w.-]+")
# more languages that appear in courses: regex, SQL, HTML, CSS, YAML and a cut-off assignment
_REGEX = re.compile(r"^/[^/\s]+/[gimsuy]*$")
_SQL = re.compile(r"^(?:select\s+(?:\*|[\w.,\s]+?)\s+from|insert\s+into|update\s+\w+\s+set|delete\s+from|create\s+table"
                  r"|alter\s+table|drop\s+table)\b", re.I)
_HTML = re.compile(r"\b[\w-]+=\"|^</?[a-z][\w-]*\b(?![.!?])|^/[a-z]+\d?$")
_CSS = re.compile(r"^[.#][a-zA-Z][\w-]*\s*\{?$|^[a-z]+(?:-[a-z]+)+\s*:")
_YAML_KEY = re.compile(r"^[a-z_][\w-]*:$")
_DECL = re.compile(r"^(?:const|let|var|def|function|fn|func|struct|enum|interface|class)\s+[A-Za-z_]\w*")
_HALF_ASSIGN = re.compile(r"^[A-Za-z_][\w.]*\s*=$")
# spreadsheet formulas: =VLOOKUP(D2,A2:B16,2,FALSE), = FALSE, A2:B16
_FORMULA = re.compile(r"(?:^|\s)=\s*[A-Za-z]+\d*\s*\(|^[=↑]\s*(?:TRUE|FALSE|\d|\"|\{)|\b[A-Z]{1,2}\d+:[A-Z]{1,2}\d+\b")


def shell(text: str) -> bool:
    """Is it a terminal line (prompt or typical output)? To give context to the rest of the frame."""
    t = gutter(text)
    return bool(_SHELL.search(t) or _PROMPT.match(t))
# the terminal: a prompt anywhere (`exit chuck@host:~$`), `ls -l` permissions, "program: error",
# hex ids (`1e4467b07108`), `[sudo]`, a folder's prompt (`docker-demo > docker run`)
_SHELL = re.compile(r"\w+@[\w.-]+:[~/][^\s]*[$#]|^[\w.-]+:[\w~/.-]+ [\w.-]+\$|(?:^|\s)[-dlcb][rwx-]{8,9}(?:\s|$)|^\[sudo\]"
                    r"|^[a-z][\w-]*: (?:[a-z]|Permission|No such|cannot|failed)|^[a-z][\w.~/-]*\s?>$")
_HEXID = re.compile(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{10,}\b")
# Dockerfile: the instruction in uppercase and an argument shaped like code (`RUN some commands` is text)
_DOCKER = re.compile(r"^(?:FR[O0]M|RUN|ENV|CMD|COPY|ADD|WORKDIR|EXPOSE|ENTRYPOINT|ARG|USER|VOLUME|LABEL)\s+\S*[:=/.\-\[\"]")


@register("code", "Code", order=40, block=True, threshold=2.0, joiner="\n")
def _code(t: str) -> float:
    """Score: symbols, operators, calls, code-shaped names and keywords."""
    words = t.split()
    if re.fullmatch(r"(?:[A-Za-z]\.){2,}[A-Za-z]?\.?", t):
        return 0.0  # an acronym: U.S.A.
    first = words[0].lower().rstrip(":({")
    score = 0.0
    # quotes count in pairs (a string): a lone one is animated text that gets cut off (`"Dig`)
    quotes = sum(t.count(q) // 2 * 2 for q in "\"'")
    sym = (sum(t.count(c) for c in "(){}[];=<>_`$&|\\") + quotes) / max(1, len(t))
    score += min(2.0, sym * 12)
    if _OPS.search(t):
        score += 1.5
    if _CALL.search(t):
        score += 1.0
    if _ACCESS.search(t):
        score += 1.0
    if _CAMEL.search(t) or _SNAKE.search(t):
        score += 1.0
    if _ASSIGN.match(t):
        score += 1.0
    if _IMPORT.match(t):
        score += 1.5
    data = sum(bool(_DATUM.match(w)) for w in words) / len(words)
    if (len(words) >= 4 and data >= 0.5) or (len(words) >= 8 and data >= 0.35):
        score += 2.5  # almost all numbers: a dump, a version, a data table (1 505942 Aaron …)
    if _BLOCK_KW.match(t):
        score += 2.0
    if _MULTI_ASSIGN.match(t):
        score += 1.5
    if _ARITH.search(t):
        score += 1.0
    if (_FILE.search(t) or _BARE_FILE.search(t)) and len(words) <= 4:
        score += 2.0  # editor tabs and paths: hello.py, docker-compose.yml, Dockerfile
    if len(words) >= 2 and sum(bool(_NUMBERED.match(w)) for w in words) / len(words) >= 0.4:
        score += 2.5  # linode1 linode3 mynewdirectory: a file listing
    if _VIM.match(t):
        score += 3.0
    if len(_PATH.findall(t)) >= 2:
        score += 2.5  # /home/chuck:/bin/bash, src/app/main.py
    if _REGEX.match(t) or _SQL.match(t):
        score += 3.0  # /colou?r+/g · select * from players
    if _HTML.search(t) or _CSS.match(t):
        score += 2.5  # h1 class="title · <strong · .title { · background-color:
    if _FORMULA.search(t):
        score += 3.0  # an Excel formula is not translated
    if _YAML_KEY.match(t) or _HALF_ASSIGN.match(t):
        score += 2.0  # version: · result =
    if _DECL.match(t):
        score += 1.0  # const regex, def load
    if _SHELL.search(t):
        score += 4.0
    if _HEXID.search(t):
        score += 2.0
    if _DOCKER.match(t):
        score += 3.0
    if first in KEYWORDS:
        score += 0.5 if first in _SOFT else 1.5
    if len(words) == 1 and re.search(r"[._/:\\]|[a-z][A-Z]", t):
        score += 1.5  # a lone name: GameStore.db, EFMigrationsHistory, src/app.py
    if re.search(r"[.!?]$", t) and len(words) >= 4 and sym < 0.04:
        score -= 1.5  # ends like a sentence
    return score
