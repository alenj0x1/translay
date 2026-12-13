"""Traducción fiel: el modelo local revisa cada traducción con lo que se dijo antes (pasada final, vt/fit.Fitter).

El traductor rápido (Opus-MT, MADLAD) traduce frase por frase y sin contexto: eso permite ver el video mientras se
procesa, pero cambia el sentido (tools/lab/mt_fidelity.py, 112 frases reales de 5 videos calificadas a ciegas:
22 % con un error de sentido: un apodo traducido como palabra, «PRs» como «relaciones públicas», «ship» como
«enviar», una negación perdida). Al terminar el video, el modelo del agente (Gemma 4 E4B) lee el título, las tres
frases anteriores, la frase y el borrador, revisa primero qué está mal y corrige solo eso. En el lab, los errores de
sentido bajaron de 22 % a 5 % y las frases con el sentido completo subieron de 65 % a 85 %.

El borrador queda en `seg["rev"]["draft"]`; una frase corregida a mano nunca se revisa, y una traducción nueva
(otro traductor, el glosario) borra la revisión (vt/store.py).
"""

from __future__ import annotations

import re

CONTEXT = 3
AFTER = 1  # la frase siguiente: aclara una palabra mal oída («Jack's leader» → la siguiente dice «Java User Group»)
_LANGS = {"es": "Latin American Spanish", "pt": "Brazilian Portuguese", "en": "English", "ja": "Japanese",
          "ko": "Korean", "it": "Italian"}
RULES = ("Keep names of people, nicknames, companies, products, models and code exactly as in the source; never "
         "translate a name. Address one listener with «{you}», but keep «{yall}» when the speaker talks to several "
         "people (all of you, you guys, listeners, an audience). Keep every idea of the source: do not drop, add or "
         "soften anything.")
# «tú» a secas convertía «all of you» en «a ti» y «listeners» en «ti»: el plural se conserva
_YOU = {"es": ("tú", "ustedes"), "pt": ("você", "vocês")}
# variante de cada idioma (tools/lab/final_check.py: «Vale», «al cien por cien», «personas que están molestos»)
LANG_RULES = {"es": "Use neutral Latin American Spanish, never words only used in Spain (vale as «okay», vosotros, "
                    "cien por cien, coger, ordenador, móvil). Check gender and number agreement.",
              "pt": "Use Brazilian Portuguese, never European Portuguese words or forms."}


def prompt(title: str, before: list[str], src: str, draft: str, src_lang: str, lang: str,
           after: list[str] | None = None) -> list[dict]:
    name, sname = _LANGS.get(lang, lang), _LANGS.get(src_lang, src_lang)
    ctx = "\n".join(f"- {b}" for b in before)
    nxt = "".join(f"\nNext sentence (context only, do not translate it): {a}" for a in after or [])
    you, yall = _YOU.get(lang, ("you", "you all"))
    rules = RULES.format(you=you, yall=yall)
    if LANG_RULES.get(lang):
        rules += " " + LANG_RULES[lang]
    text = (f"Video: {title}\nSentences before ({sname}):\n{ctx}\n\nSentence: {src}{nxt}\nDraft {name} translation: "
            f"{draft}\n\nThe {sname} comes from automatic speech recognition: a word that makes no sense may be a "
            f"misheard word that sounds alike; translate what the speaker clearly meant. First check the draft against "
            f"the sentence: wrong meaning for this context, a translated name, a missing or added idea, who does what, "
            f"a dropped negation, unnatural or literal wording. Then write the corrected {name} translation as a "
            f"native speaker would say it, changing only what is wrong. {rules} Reply with the translation only.")
    return [{"role": "user", "content": text}]


def clean(answer: str, draft: str) -> str | None:
    """La revisión, o None si no sirve (vacía, una explicación en vez de la frase, o de un largo que no corresponde)."""
    lines = [x.strip() for x in (answer or "").strip().splitlines() if x.strip()]
    if not lines:
        return None
    t = lines[0]
    t = t.replace("*", "").strip()
    t = re.sub(r"^(?:translation|traducción|tradução)\s*:\s*", "", t, flags=re.I)
    t = t.strip('"“”«»').strip()
    if not t or len(t) > max(40, len(draft) * 2.2) or len(t) < len(draft) * 0.35:
        return None
    return t
