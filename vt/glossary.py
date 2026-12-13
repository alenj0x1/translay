"""Glosario propio: términos que no se traducen o que siempre se traducen igual.

data/glossary.json:  [{"src": "Jupyter Notebook", "dst": ""}, {"src": "prompt", "dst": "instrucción"}]
  dst vacío = no traducir (queda como en inglés)

Antes de traducir, cada término se cambia por un marcador que el traductor deja
intacto (ZQXJ1, ZQXJ2…; medido con Opus-MT: pasan 3 de 3) y después se repone por
su traducción fija. Así no se "traduce" un nombre ni se cambia un término acordado.
"""

import hashlib
import json
import re
import threading
from pathlib import Path

from . import jsonio

# el marcador como vuelve del traductor: Opus-MT lo deja intacto, MADLAD a veces lo parte («ZQX J2», «ZQXJ 2»)
_MARK = re.compile(r"Z\s?Q\s?X\s?J\s?(\d+)", re.I)
# coreano y japonés: las partículas van pegadas al nombre («투둥이의», «트와이스를», «東京で»), así que un término que
# termina en hangul, kana o kanji no pide borde detrás; el japonés tampoco separa palabras con espacios, así que uno que
# empieza en kana o kanji tampoco lo pide delante
_HANGUL = re.compile(r"[가-힯ᄀ-ᇿ]")
_KANA_KANJI = re.compile(r"[぀-ヿ㐀-鿿]")


def _before(src: str) -> str:
    return "" if _KANA_KANJI.match(src[0]) else r"(?<![\w-])"


def _after(src: str) -> str:
    return "" if _HANGUL.match(src[-1]) or _KANA_KANJI.match(src[-1]) else r"(?![\w-])"


class Glossary:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self.entries: list[dict] = []
        try:
            # tomado por otro programa: Unreadable (la biblioteca no se abre) en vez de guardar uno vacío encima
            self.entries = self._clean(jsonio.load_or_fail(path, [], check=lambda d: isinstance(d, list))[0])
        except (ValueError, TypeError, KeyError, AttributeError):
            self.entries = []
        self._compile()

    @staticmethod
    def _clean(items) -> list[dict]:
        out, seen = [], set()
        for e in items or []:
            src = str(e.get("src", "")).strip()[:120]
            dst = str(e.get("dst", "")).strip()[:120]
            if src and src.lower() not in seen:
                seen.add(src.lower())
                out.append({"src": src, "dst": dst})
        return out

    def _compile(self):
        # los términos más largos primero ("Jupyter Notebook" antes que "Notebook")
        ordered = sorted(self.entries, key=lambda e: -len(e["src"]))
        self._rules = [(re.compile(_before(e["src"]) + re.escape(e["src"]) + _after(e["src"]), re.I), e) for e in ordered]

    @property
    def version(self) -> str:
        return hashlib.sha1(json.dumps(self.entries, sort_keys=True).encode()).hexdigest()[:8]

    def set(self, items) -> tuple[list[dict], list[dict]]:
        """Guarda el glosario. Devuelve (anterior, nuevo) para ver qué cambió."""
        with self._lock:
            old = self.entries
            self.entries = self._clean(items)
            self._compile()
            jsonio.write_json(self.path, self.entries)
            return old, self.entries

    # ------------------------------------------------------------- traducir
    def protect(self, text: str) -> tuple[str, list[str]]:
        """Cambia cada término por un marcador; devuelve el texto y el reemplazo de cada marcador."""
        repl: list[str] = []
        for rx, e in self._rules:
            def sub(m, e=e):
                repl.append(e["dst"] or m.group(0))  # sin traducción fija: el término tal cual
                return f"ZQXJ{len(repl)}"
            text = rx.sub(sub, text)
        return text, repl

    @staticmethod
    def restore(text: str, repl: list[str]) -> str:
        if not repl or not text:
            return text
        return _MARK.sub(lambda m: repl[int(m.group(1)) - 1] if 0 < int(m.group(1)) <= len(repl) else m.group(0), text)

    def matches(self, text: str, entries: list[dict] | None = None) -> bool:
        """¿La frase contiene algún término (de `entries`, o de todo el glosario)?"""
        terms = entries if entries is not None else self.entries
        low = (text or "").lower()
        return any(e["src"].lower() in low for e in terms)
