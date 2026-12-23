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
AFTER = 1  # la frase siguiente (menos si esta quedó cortada, ver is_cut): aclara una palabra mal oída («Jack's leader» → la siguiente dice «Java User Group»)
_LANGS = {"es": "Latin American Spanish", "pt": "Brazilian Portuguese", "en": "English", "ja": "Japanese",
          "ko": "Korean", "it": "Italian"}
RULES = ("Keep names of people, nicknames, companies, products, models and code exactly as in the source; never "
         "translate a name. Address the one person the speaker talks to with «{you}», and a general «you» meaning "
         "anyone too. Use «{yall}» when the speaker talks to several people: you guys, all of you, everyone here, "
         "and the audience or the viewers of the video or the live stream («if you're watching this», «if you "
         "can't attend», «for those of you», «let us know», «we'll show you», «subscribe»). Keep every idea of the "
         "source: do not drop, add or soften anything.")
# «tú» a secas convertía «all of you» en «a ti» y «listeners» en «ti»; y sin ejemplos del público, «if you're watching
# this» y «if you aren't able to attend» de un en vivo quedaban en singular (tools/lab/address.py)
_YOU = {"es": ("tú", "ustedes"), "pt": ("você", "vocês")}
PLURAL = _YOU  # idiomas de destino con un trato plural que el paso de trato sabe pedir
# variante de cada idioma (tools/lab/final_check.py: «Vale», «al cien por cien», «personas que están molestos»)
LANG_RULES = {"es": "Use neutral Latin American Spanish, never words only used in Spain (vale as «okay», cien por "
                    "cien, coger, ordenador, móvil) and never vosotros or its forms (os, contaros, vuestro). Check "
                    "gender and number agreement and object pronouns («que te ayude a ti», not «que ayude a ti»).",
              "pt": "Use Brazilian Portuguese, never European Portuguese words or forms."}


def prompt(title: str, before: list[str], src: str, draft: str, src_lang: str, lang: str,
           after: list[str] | None = None, names: list[str] | None = None) -> list[dict]:
    """names: los nombres del video (vt/names.py): un nombre mal oído que suena como uno de ellos se escribe como en
    la lista («Omnigens» → Omnigent, «Potato» → poteto). Sin nombres, el prompt es el de siempre."""
    name, sname = _LANGS.get(lang, lang), _LANGS.get(src_lang, src_lang)
    ctx = "\n".join(f"- {b}" for b in before)
    nxt = "".join(f"\nNext sentence (context only, do not translate it): {a}" for a in after or [])
    you, yall = _YOU.get(lang, ("you", "you all"))
    rules = RULES.format(you=you, yall=yall)
    if LANG_RULES.get(lang):
        rules += " " + LANG_RULES[lang]
    listed = f"Names in this video: {', '.join(names)}\n" if names else ""
    alike = (" (a name that sounds like one in the list above is that name: write it as listed)" if names else "")
    text = (f"Video: {title}\n{listed}Sentences before ({sname}):\n{ctx}\n\nSentence: {src}{nxt}\nDraft {name} "
            f"translation: {draft}\n\nThe {sname} comes from automatic speech recognition: a word that makes no sense "
            f"may be a misheard word that sounds alike{alike}; translate what the speaker clearly meant. First check the draft against "
            f"the sentence: wrong meaning for this context, a translated name, a missing or added idea, who does what, "
            f"a dropped negation, unnatural or literal wording. Then write the corrected {name} translation as a "
            f"native speaker would say it, changing only what is wrong. {rules} Reply with the translation only.")
    return [{"role": "user", "content": text}]


# Trato: la revisión casi nunca corregía un «tú» del borrador dicho al público («if you're watching this», «if you
# can't attend», «let us take you»): un paso aparte pregunta a quién le habla y, si es a varios, pasa la frase a plural
# (tools/lab/address.py).
_YOU_EN = re.compile(r"\b(you|your|yours|yourself|yourselves)\b", re.I)


# muletillas y fórmulas que no le hablan a nadie en particular: «you know» en una charla de dos quedaba «ya saben»
_FILLER = re.compile(r"\b(you know|you see|mind you|if you will|thank you|see you)\b", re.I)
# A quién le habla lo dice el inglés, no solo el modelo: también responde GROUP al «you» general de quien explica algo
# («if you want to use TypeScript, you should…»), y pasarlo a plural dejaba a la misma persona entre «tú» y «ustedes»
# (en 10 personas de 7 videos, la forma que más usa cada una cubría el 69 % de sus frases; ahora el 88 %).
_SEVERAL = re.compile(r"\b(you guys|y'all|you folks|(?:all|each|many|some|those|both|most|any|none) of you|yourselves)\b",
                      re.I)
_MAYBE = re.compile(r"\b(you all|you two|guys|folks|everyone|everybody|ladies and gentlemen|watching|tuning in|tune in|"
                    r"subscribe|listeners|viewers|audience|join us|joining us|let us (?:take|show|know)|"
                    r"(?:we'll|we will) show you|showed you)\b", re.I)


def several(src: str) -> str:
    """¿La frase le habla a varios? "yes": lo dice sin dudas («you guys», «those of you»); "ask": puede ser al público
    («if you're watching this»), se le pregunta al modelo; "": a una persona o a cualquiera, queda en «tú»."""
    if _SEVERAL.search(src):
        return "yes"
    return "ask" if _MAYBE.search(src) and _YOU_EN.search(_FILLER.sub(" ", src)) else ""


def address_prompt(title: str, before: list[str], src: str, after: list[str] | None = None) -> list[dict]:
    ctx = "\n".join(f"- {b}" for b in before)
    nxt = "".join(f"\nNext sentence: {a}" for a in after or [])
    text = (f"Video: {title}\nSentences before:\n{ctx}\n\nSentence: {src}{nxt}\n\nWho does «you» in the sentence "
            f"refer to? PERSON: the one person the speaker is talking with. GROUP: several people the speaker talks to, "
            f"or the audience, the listeners or the viewers of the video or the live stream. ANYONE: people in "
            f"general, not someone in particular. Answer with one word: PERSON, GROUP or ANYONE.")
    return [{"role": "user", "content": text}]


_SECOND = {"tu", "tus", "te", "ti", "contigo", "tuyo", "tuya", "tuyos", "tuyas"}
_PLURAL_WORDS = {"ustedes", "les", "los", "las", "su", "sus", "a", "se"}


def _norm(w: str) -> str:
    import unicodedata

    w = unicodedata.normalize("NFKD", w.lower())
    return "".join(c for c in w if not unicodedata.combining(c))


def _words(t: str) -> list[str]:
    return [_norm(w) for w in re.findall(r"\w+", t)]


def _agree(o: str, n: str) -> bool:
    """Un par que solo concuerda con el paso a plural: el pronombre pegado al verbo («basándote» → «basándose»,
    «imagínate» → «imagínense») o el adjetivo («abrumado» → «abrumados»)."""
    if len(o) > 4 and o.endswith("te") and n in (o[:-2] + "se", o[:-3] + "anse", o[:-3] + "ense"):
        return True
    return len(o) >= 4 and n == o + "s" and not o.endswith("s")


def plural_only(old: str, new: str) -> bool:
    """La reescritura a plural cambió solo lo que le habla al oyente. En una charla, «I was creating skills… I was
    finding it difficult» pasó de «estaba creando… me resultaba» a «estaban creando… les resultaba»: cambió quién
    hace qué. Cada palabra cambiada del original tiene que ser de segunda persona (tú, te, tu…, o un verbo como
    puedes, sabes, mira) y cada palabra nueva, su plural (pueden, saben, miren, ustedes, les, su…)."""
    import difflib

    a, b = _words(old), _words(new)

    def second(w: str) -> bool:
        # «des», «vas», «das»; «estamos» no: es «nosotros»
        return w in _SECOND or (len(w) >= 3 and w.endswith("s") and not w.endswith("mos"))

    def plural(w: str, like: str | None) -> bool:
        if w in _PLURAL_WORDS:
            return True
        return (w.endswith(("n", "nse", "nme", "nlo", "nla", "nles", "nnos")) and
                (like is None or w[:2] == like[:2]))  # «des» → «den»: la raíz puede cambiar en la tercera letra

    spoke = False  # «eficiente» → «eficientes» sola no es hablarle a nadie: tiene que cambiar algo de «tú»
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        olds, news = a[i1:i2], b[j1:j2]
        if len(olds) == len(news):  # palabra por palabra: las que solo concuerdan no cuentan en contra
            spoke = spoke or any(o.endswith("te") and _agree(o, n) and n != o + "s" for o, n in zip(olds, news))
            left = [(o, n) for o, n in zip(olds, news) if not _agree(o, n)]
            olds, news = [o for o, _ in left], [n for _, n in left]
        spoke = spoke or bool(olds or news)
        if any(not second(w) for w in olds):
            return False
        for k, w in enumerate(news):
            if not plural(w, olds[k] if k < len(olds) else (olds[-1] if olds else None)):
                return False
    return spoke


def is_group(answer: str) -> bool:
    return (answer or "").strip().upper().startswith("GROUP")


def plural_prompt(src: str, text: str, lang: str) -> list[dict]:
    name = _LANGS.get(lang, lang)
    _, yall = _YOU.get(lang, ("you", "you all"))
    extra = f" {LANG_RULES[lang]}" if LANG_RULES.get(lang) else ""
    msg = (f"Source: {src}\n{name} translation: {text}\n\nThe speaker is talking to several people (the audience). "
           f"Rewrite the translation addressing them in plural with «{yall}» (its verb forms and pronouns), changing "
           f"nothing else.{extra} Reply with the translation only.")
    return [{"role": "user", "content": msg}]


def is_cut(src: str) -> bool:
    """¿El reconocimiento cortó la frase antes de terminar? (sin punto final: sigue en la próxima)

    A una frase cortada no se le muestra la siguiente: el modelo la completaba con lo que venía después, la idea se
    decía dos veces y la voz ya no cabía (en una entrevista de 70 min, retrasos de hasta 50 s). De 30 frases así, 27
    crecían; sin la siguiente, 2, y avisándole que estaba cortada, 8 (tools/lab/revise_cut.py)."""
    return not re.search(r"[.?!…。？！][\"'”»)\]]*$", src.strip())


def spilled(new: str, draft: str, next_draft: str) -> int:
    """Cuántas palabras con peso agregó la revisión que no estaban en el borrador y sí en el de la frase siguiente."""
    def heavy(t: str) -> set[str]:
        return {w for w in _words(t) if len(w) > 3}
    return len((heavy(new) - heavy(draft)) & heavy(next_draft))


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
