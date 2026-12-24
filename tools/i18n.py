"""The interface's language catalogues (vt/i18n.py): collects the texts in the code and compares them with each
catalogue.

    python tools/i18n.py              how many texts there are and which are missing or extra in each catalogue
    python tools/i18n.py --fill       adds the missing ones to each catalogue, empty (to translate them)
    python tools/i18n.py --prune      removes from the catalogues the ones the code no longer uses
    python tools/i18n.py --check      fails if any catalogue is incomplete (scripts/release.py)
    python tools/i18n.py --missing pt the ones missing in a language, as JSON (to translate them all at once)

Where the texts come from:
  web/js/*.js, desktop/ui/*.js   t("…") and t(`…`) (without ${…}: variables go as {name})
  web/index.html    fixed texts and attributes (placeholder, title, aria-label, data-tip, alt, data-label)
  vt/*.py           i18n.t("…"), the preferences in vt/prefs.py (sections, options, groups and descriptions) and the
                    tables in TABLES (events, API routes, profiles, export types)
  desktop/src-tauri/src/*.rs     t("…") and tv("…") (text.rs)

tests/test_i18n.py requires es/pt to have all of them, with the same {variables}. Spanish texts written without
going through t() are found by tools/language_guard.py.
"""

import argparse
import ast
import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FOLDER = ROOT / "web" / "i18n"
LANGS = ("es", "pt")
ATTRS = ("placeholder", "title", "aria-label", "data-tip", "alt", "data-label")
_LETTER = re.compile(r"[A-Za-zÁÉÍÓÚáéíóúÑñ]")
_JS = re.compile(r"""(?<![\w.$])t\(\s*(?:"((?:\\.|[^"\\])*)"|'((?:\\.|[^'\\])*)'|`((?:\\.|[^`\\$])*)`)""")
_RS = re.compile(r"""\btv?\(\s*"((?:\\.|[^"\\])*)\"""")
# data tables with texts translated when shown: (module, name, which texts)
TABLES = (("events", "CATALOG", lambda d: d.values()), ("api", "ROUTES", lambda d: [r[2] for r in d]),
          ("profiles", "PROFILES", lambda d: [p[k] for p in d.values() for k in ("name", "desc")]),
          ("profiles", "STATES", lambda d: d.values()), ("perf", "LEVEL_NAMES", lambda d: d.values()),
          ("exporter", "KINDS", lambda d: [v[0] for v in d.values()]))


def literal(module: str, name: str):
    """The value of a table written with literals, without importing the module (no torch or GPU needed)."""
    for node in ast.parse((ROOT / "vt" / f"{module}.py").read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == name:
            return ast.literal_eval(node.value)
    raise KeyError(f"vt/{module}.py: {name}")


def _unescape(s: str) -> str:
    return s.encode("utf-8").decode("unicode_escape").encode("latin-1").decode("utf-8") if "\\" in s else s


def from_js() -> dict[str, str]:
    out = {}
    # Translay's page and the desktop app's setup and startup screens (desktop/ui), which use the same catalogues
    for f in [*sorted((ROOT / "web" / "js").glob("*.js")), *sorted((ROOT / "desktop" / "ui").glob("*.js"))]:
        if f.name in ("i18n.js",):
            continue
        for m in _JS.finditer(f.read_text(encoding="utf-8")):
            s = _unescape(next(g for g in m.groups() if g is not None))
            if _LETTER.search(s):
                out.setdefault(s, f.relative_to(ROOT).as_posix())
    return out


class _Html(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.found, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        for k, v in attrs:
            if k in ATTRS and v and _LETTER.search(v):
                self.found.append(v.strip())

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)

    def handle_data(self, data):
        s = data.strip()
        if not self.skip and s and _LETTER.search(s):
            self.found.append(s)


def from_html() -> dict[str, str]:
    out = {}
    for page in ("web/index.html", "desktop/ui/index.html"):
        p = _Html()
        p.feed((ROOT / page).read_text(encoding="utf-8"))
        for s in p.found:
            if s not in ("Translay", "translay"):
                out.setdefault(s, page)
    return out


def from_py() -> dict[str, str]:
    out = {}
    for f in sorted((ROOT / "vt").glob("*.py")):
        for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if not isinstance(n, ast.Call) or ast.unparse(n.func) not in ("i18n.t", "_t") or not n.args:
                continue
            first = n.args[0]
            for c in (first.body, first.orelse) if isinstance(first, ast.IfExp) else (first,):
                if isinstance(c, ast.Constant) and isinstance(c.value, str) and _LETTER.search(c.value):
                    out.setdefault(c.value, f"vt/{f.name}")
    for module, name, texts in TABLES:
        for s in texts(literal(module, name)):
            out.setdefault(s, f"vt/{module}.py")
    from vt import prefs

    def add(s):
        if isinstance(s, str) and _LETTER.search(s) and not s.startswith("#"):
            out.setdefault(s, "vt/prefs.py")
    native = set(__import__("vt.langs", fromlist=["NATIVE"]).NATIVE.values())
    for sec in prefs.SECTIONS:
        add(sec[1]), add(sec[2])
    for p in prefs.SCHEMA:
        add(p["label"]), add(p.get("group")), add(p.get("desc"))
        for o in p.get("options") or []:
            add(o[1])
        for v in (p.get("alt") or {}).values():
            if isinstance(v, str):
                add(v)
            else:
                for o in v:
                    add(o[1])
    for title, desc in prefs.ALT_SECTIONS.values():
        add(title), add(desc)
    for name, _ in prefs.SECTION_GROUPS:
        add(name)
    for n in native:
        out.pop(n, None)  # each language names itself: not translated
    return out


def from_rust() -> dict[str, str]:
    out = {}
    for f in sorted((ROOT / "desktop" / "src-tauri" / "src").glob("*.rs")):
        code = f.read_text(encoding="utf-8").split("#[cfg(test)]")[0]
        for m in _RS.finditer(re.sub(r"^\s*//.*$", "", code, flags=re.M)):
            if _LETTER.search(m[1]):
                out.setdefault(_unescape(m[1]), f"desktop/{f.name}")
    return out


def collect() -> dict[str, str]:
    return {**from_py(), **from_html(), **from_js(), **from_rust()}


def load(lang: str) -> dict[str, str]:
    f = FOLDER / f"{lang}.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


def save(lang: str, data: dict[str, str]):
    FOLDER.mkdir(parents=True, exist_ok=True)
    (FOLDER / f"{lang}.json").write_text(json.dumps(dict(sorted(data.items(), key=lambda kv: kv[0].lower())),
                                                    ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--fill", action="store_true")
    ap.add_argument("--prune", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--missing", metavar="LANG")
    a = ap.parse_args()
    keys = collect()
    if a.missing:
        cat = load(a.missing)
        print(json.dumps({k: "" for k in keys if not cat.get(k)}, ensure_ascii=False, indent=1))
        return
    print(f"{len(keys)} texts in the code")
    incomplete = False
    for lang in LANGS:
        cat = load(lang)
        missing = [k for k in keys if not cat.get(k)]
        unused = [k for k in cat if k not in keys]
        incomplete = incomplete or bool(missing)
        print(f"  {lang}: {len(missing)} missing, {len(unused)} extra")
        if a.fill:
            cat.update({k: "" for k in missing if k not in cat})
        if a.prune:
            cat = {k: v for k, v in cat.items() if k in keys}
        if a.fill or a.prune:
            save(lang, cat)
    return int(a.check and incomplete)


if __name__ == "__main__":
    sys.exit(main())
