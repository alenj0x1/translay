"""Sílabas de un texto en español, portugués o inglés: la medida del largo hablado de una frase.

El doblaje a tiempo (vt/fit.py) pide traducciones que quepan en el espacio de la frase original; los caracteres
engañan («ch», «ll», «qu», letras mudas, números), las sílabas siguen mejor lo que tarda una voz en decirlas.

Reglas propias, sin diccionario:
  español/portugués  cada grupo de vocales es un núcleo, salvo dos fuertes juntas (a, e, o y las acentuadas
                     í, ú, á…), que son dos sílabas (hiato: «le-er», «dí-a»). «y» es vocal solo al final de la
                     palabra o sola («hoy», «y»). La «u» de «que/qui/gue/gui» no suena.
  inglés             grupos de vocales (con «y» como vocal), menos la «e» muda final («make»), como mínimo una.
  números            cada cifra se cuenta como dos sílabas (una aproximación: «2026» ≈ «dos mil veintiséis»).
"""

import re
import unicodedata

_STRONG = set("aeoáéóíúàèòâêôãõ")  # las débiles i/u acentuadas rompen el diptongo: suenan como fuertes
_WEAK = set("iuüy")
_WORD = re.compile(r"[^\W\d_]+|\d+", re.UNICODE)


def _romance(word: str) -> int:
    w = re.sub(r"(?<=[qg])u(?=[eiéí])", "", word)  # «que», «guitarra»: la u no suena
    n, prev = 0, None  # prev: None (consonante), "s" (fuerte) o "w" (débil)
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
            n += 1  # núcleo nuevo: tras consonante, o hiato entre dos fuertes
        prev = kind
    return max(n, 1)


def _english(word: str) -> int:
    w = word.lower()
    groups = re.findall(r"[aeiouy]+", w)
    n = len(groups)
    if w.endswith("e") and not w.endswith(("le", "ee", "ye")) and n > 1:
        n -= 1  # «make», «time»: la e final no suena
    if w.endswith("es") and not w.endswith(("ses", "zes", "ches", "shes", "ges", "ces")) and n > 1:
        n -= 1  # «makes», «times»
    if w.endswith("ed") and not w.endswith(("ted", "ded")) and n > 1:
        n -= 1  # «talked»
    return max(n, 1)


def count(text: str, lang: str = "es") -> int:
    """Sílabas habladas del texto (aproximadas, para comparar largos en el mismo idioma)."""
    total = 0
    for tok in _WORD.findall(unicodedata.normalize("NFC", text or "").lower()):
        if tok.isdigit():
            total += 2 * len(tok)
        elif lang == "en":
            total += _english(tok)
        else:
            total += _romance(tok)
    return total
