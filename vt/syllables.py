"""Syllables of a text in Spanish, Portuguese or English: the measure of a sentence's spoken length.

Timed dubbing (vt/fit.py) asks for translations that fit in the space of the original sentence; characters
are misleading ("ch", "ll", "qu", silent letters, numbers), syllables track better how long a voice takes to say them.

Our own rules, no dictionary:
  Spanish/Portuguese each vowel group is a nucleus, except two strong ones together (a, e, o and the accented
                     í, ú, á…), which are two syllables (hiatus: "le-er", "dí-a"). "y" is a vowel only at the end of
                     a word or alone ("hoy", "y"). The "u" of "que/qui/gue/gui" is silent.
  English            vowel groups (with "y" as a vowel), minus the final silent "e" ("make"), at least one.
  numbers            each digit counts as two syllables (an approximation: "2026" ≈ "dos mil veintiséis").
"""

import re
import unicodedata

_STRONG = set("aeoáéóíúàèòâêôãõ")  # the accented weak i/u break the diphthong: they sound like strong ones
_WEAK = set("iuüy")
_WORD = re.compile(r"[^\W\d_]+|\d+", re.UNICODE)


def _romance(word: str) -> int:
    w = re.sub(r"(?<=[qg])u(?=[eiéí])", "", word)  # "que", "guitarra": the u is silent
    n, prev = 0, None  # prev: None (consonant), "s" (strong) or "w" (weak)
    for i, ch in enumerate(w):
        if ch == "y":
            is_vowel = i == len(w) - 1 or len(w) == 1
            kind = "w" if is_vowel else None
        elif ch in _STRONG:
            kind = "s"
        elif ch in _WEAK:
            kind = "w"
        else:
            kind = None
        if kind is None:
            prev = None
            continue
        if prev is None or (prev == "s" and kind == "s"):
            n += 1  # new nucleus: after a consonant, or a hiatus between two strong ones
        prev = kind
    return max(n, 1)


def _english(word: str) -> int:
    w = word.lower()
    groups = re.findall(r"[aeiouy]+", w)
    n = len(groups)
    if w.endswith("e") and not w.endswith(("le", "ee", "ye")) and n > 1:
        n -= 1  # "make", "time": the final e is silent
    if w.endswith("es") and not w.endswith(("ses", "zes", "ches", "shes", "ges", "ces")) and n > 1:
        n -= 1  # "makes", "times"
    if w.endswith("ed") and not w.endswith(("ted", "ded")) and n > 1:
        n -= 1  # "talked"
    return max(n, 1)


def count(text: str, lang: str = "es") -> int:
    """Spoken syllables of the text (approximate, to compare lengths within the same language)."""
    total = 0
    for tok in _WORD.findall(unicodedata.normalize("NFC", text or "").lower()):
        if tok.isdigit():
            total += 2 * len(tok)
        elif lang == "en":
            total += _english(tok)
        else:
            total += _romance(tok)
    return total
