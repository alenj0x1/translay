"""Interface languages: catalogues of texts shared by the page, the server and the desktop app.

Texts are written in English in the code (`t("Add")` in web/js, `i18n.t("Add")` here) and every other language has its
catalogue in web/i18n/<lang>.json: English text → text in that language. What a catalogue lacks shows in English.
Adding a language = adding its catalogue (and its entry in vt/langs.py).

Variables go in braces: `t("{n} videos left", n=3)`; the text with its variables is the key of the catalogue. When the
same English text needs two translations, a context after @@ tells them apart and is never shown: "All@@feminine".

  t(text, lang=None, **vars)     the text in the language `lang` (by default, the app's: langs.ui())
  catalog(lang)                  {text: translation} of a language
  script(lang, folder)           web/i18n/<lang>.json as a script (window.I18N) for the page

tools/i18n.py collects the texts of the code, says which ones each catalogue lacks and adds them empty.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from . import langs

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "web" / "i18n"
SOURCE = "en"  # the language the code is written in
_VAR = re.compile(r"\{(\w+)\}")
_CONTEXT = re.compile(r"@@[\w ]+$")


@lru_cache(maxsize=None)
def catalog(lang: str) -> dict[str, str]:
    if lang == SOURCE:
        return {}
    f = FOLDER / f"{lang}.json"
    if not f.exists():
        return {}
    return {k: v for k, v in json.loads(f.read_text(encoding="utf-8")).items() if v}


def t(text: str, lang: str | None = None, **vars) -> str:
    out = catalog(lang or langs.ui()).get(text) or _CONTEXT.sub("", text)
    if vars:
        out = _VAR.sub(lambda m: str(vars[m.group(1)]) if m.group(1) in vars else m.group(0), out)
    return out


def tree(value, lang: str | None = None):
    """Translates the texts of a structure (the lists and dicts of the preferences). Only strings that are in the
    catalogue change: keys, codes and values stay as they are."""
    cat = catalog(lang or langs.ui())
    if isinstance(value, str):
        return cat.get(value) or _CONTEXT.sub("", value)
    if isinstance(value, list):
        return [tree(v, lang) for v in value]
    if isinstance(value, dict):
        return {k: tree(v, lang) for k, v in value.items()}
    return value


def script(lang: str, folder: Path) -> Path:
    """The catalogue as a script for the page (loaded before the rest: the texts are there on first paint)."""
    lang = lang if lang in langs.TARGETS else SOURCE
    src = FOLDER / f"{lang}.json"
    out = folder / f"{lang}.js"
    if not out.exists() or (src.exists() and src.stat().st_mtime > out.stat().st_mtime):
        folder.mkdir(parents=True, exist_ok=True)
        body = json.dumps({"lang": lang, "strings": catalog(lang)}, ensure_ascii=False)
        tmp = out.with_suffix(".tmp")
        tmp.write_text(f"window.I18N = {body};\n", encoding="utf-8")
        tmp.replace(out)
    return out
