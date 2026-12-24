"""Own glossary: terms that are not translated or are always translated the same way.

data/glossary.json:  [{"src": "Jupyter Notebook", "dst": ""}, {"src": "prompt", "dst": "instrucción"}]
  empty dst = don't translate (it stays as in English)

Before translating, each term is swapped for a placeholder that the translator leaves
intact (ZQXJ1, ZQXJ2…; measured with Opus-MT: 3 of 3 pass through) and afterwards its
fixed translation is put back. That way a name isn't "translated" and an agreed term isn't changed.
"""

import hashlib
import json
import re
import threading
from pathlib import Path

from . import jsonio

# the placeholder as the translator returns it: Opus-MT keeps it, MADLAD sometimes splits it («ZQX J2», «ZQXJ 2»)
_MARK = re.compile(r"Z\s?Q\s?X\s?J\s?(\d+)", re.I)
# Korean and Japanese: particles are attached to the name («투둥이의», «트와이스를», «東京で»), so a term that
# ends in hangul, kana or kanji asks for no boundary after it; Japanese has no spaces between words either, so one
# that starts with kana or kanji asks for none before it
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
            # held by another program: Unreadable (the library doesn't open) instead of saving an empty one over it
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
        # the longest terms first ("Jupyter Notebook" before "Notebook")
        ordered = sorted(self.entries, key=lambda e: -len(e["src"]))
        self._rules = [(re.compile(_before(e["src"]) + re.escape(e["src"]) + _after(e["src"]), re.I), e) for e in ordered]

    @property
    def version(self) -> str:
        return hashlib.sha1(json.dumps(self.entries, sort_keys=True).encode()).hexdigest()[:8]

    def set(self, items) -> tuple[list[dict], list[dict]]:
        """Saves the glossary. Returns (previous, new) to see what changed."""
        with self._lock:
            old = self.entries
            self.entries = self._clean(items)
            self._compile()
            jsonio.write_json(self.path, self.entries)
            return old, self.entries

    # ------------------------------------------------------------ translate
    def protect(self, text: str) -> tuple[str, list[str]]:
        """Swaps each term for a placeholder; returns the text and the replacement of each placeholder."""
        repl: list[str] = []
        for rx, e in self._rules:
            def sub(m, e=e):
                repl.append(e["dst"] or m.group(0))  # without a fixed translation: the term as is
                return f"ZQXJ{len(repl)}"
            text = rx.sub(sub, text)
        return text, repl

    @staticmethod
    def restore(text: str, repl: list[str]) -> str:
        if not repl or not text:
            return text
        return _MARK.sub(lambda m: repl[int(m.group(1)) - 1] if 0 < int(m.group(1)) <= len(repl) else m.group(0), text)

    def matches(self, text: str, entries: list[dict] | None = None) -> bool:
        """Does the sentence contain any term (of `entries`, or of the whole glossary)?"""
        terms = entries if entries is not None else self.entries
        low = (text or "").lower()
        return any(e["src"].lower() in low for e in terms)
