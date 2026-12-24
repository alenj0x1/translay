"""Faithful translation: the local model reviews each translation with what was said before (final pass, vt/fit.Fitter).

The fast translator (Opus-MT, MADLAD) translates sentence by sentence and without context: that lets you watch the video
while it's processed, but it changes the meaning (tools/lab/mt_fidelity.py, 112 real sentences from 5 videos rated
blind: 22% with a meaning error: a nickname translated as a word, «PRs» as «relaciones públicas», «ship» as
«enviar», a lost negation). When the video finishes, the agent's model (Gemma 4 E4B) reads the title, the three
previous sentences, the sentence and the draft, first checks what's wrong and fixes only that. In the lab, meaning
errors dropped from 22% to 5% and sentences with the full meaning rose from 65% to 85%.

The draft stays in `seg["rev"]["draft"]`; a sentence corrected by hand is never reviewed, and a new translation
(another translator, the glossary) erases the review (vt/store.py).
"""

from __future__ import annotations

import re

CONTEXT = 3
AFTER = 1  # the next sentence (unless this one was cut off, see is_cut): helps with a misheard word («Jack's leader» → next says «Java User Group»)
_LANGS = {"es": "Latin American Spanish", "pt": "Brazilian Portuguese", "en": "English", "ja": "Japanese",
          "ko": "Korean", "it": "Italian"}
RULES = ("Keep names of people, nicknames, companies, products, models and code exactly as in the source; never "
         "translate a name. Address the one person the speaker talks to with «{you}», and a general «you» meaning "
         "anyone too. Use «{yall}» when the speaker talks to several people: you guys, all of you, everyone here, "
         "and the audience or the viewers of the video or the live stream («if you're watching this», «if you "
         "can't attend», «for those of you», «let us know», «we'll show you», «subscribe»). Keep every idea of the "
         "source: do not drop, add or soften anything.")
# a bare «tú» turned «all of you» into «a ti» and «listeners» into «ti»; and without audience examples, «if you're watching
# this» and «if you aren't able to attend» from a live stream stayed in the singular (tools/lab/address.py)
_YOU = {"es": ("tú", "ustedes"), "pt": ("você", "vocês")}
PLURAL = _YOU  # target languages with a plural form of address that the address step knows how to request
# variant of each language (tools/lab/final_check.py: «Vale», «al cien por cien», «personas que están molestos»)  language-guard: ok
LANG_RULES = {"es": "Use neutral Latin American Spanish, never words only used in Spain (vale as «okay», cien por "
                    "cien, coger, ordenador, móvil) and never vosotros or its forms (os, contaros, vuestro). Check "
                    "gender and number agreement and object pronouns («que te ayude a ti», not «que ayude a ti»).",
              "pt": "Use Brazilian Portuguese, never European Portuguese words or forms."}


def prompt(title: str, before: list[str], src: str, draft: str, src_lang: str, lang: str,
           after: list[str] | None = None, names: list[str] | None = None) -> list[dict]:
    """names: the video's names (vt/names.py): a misheard name that sounds like one of them is written as in
    the list («Omnigens» → Omnigent, «Potato» → poteto). Without names, the prompt is the usual one."""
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


# Form of address: the review almost never fixed a «tú» in the draft said to the audience («if you're watching this»,
# «if you can't attend», «let us take you»): a separate step asks who is being spoken to and, if it's several, moves the
# sentence to the plural (tools/lab/address.py).
_YOU_EN = re.compile(r"\b(you|your|yours|yourself|yourselves)\b", re.I)


# filler words and formulas that don't speak to anyone in particular: «you know» in a two-person talk ended up «ya saben»
_FILLER = re.compile(r"\b(you know|you see|mind you|if you will|thank you|see you)\b", re.I)
# Who is being spoken to is decided by the English, not just the model: it also answers GROUP to the generic «you» of
# someone explaining («if you want to use TypeScript, you should…»), and moving it to plural left the same person between
# «tú» and «ustedes» (in 10 people from 7 videos, each one's most used form covered 69% of their sentences; now 88%).
_SEVERAL = re.compile(r"\b(you guys|y'all|you folks|(?:all|each|many|some|those|both|most|any|none) of you|yourselves)\b",
                      re.I)
_MAYBE = re.compile(r"\b(you all|you two|guys|folks|everyone|everybody|ladies and gentlemen|watching|tuning in|tune in|"
                    r"subscribe|listeners|viewers|audience|join us|joining us|let us (?:take|show|know)|"
                    r"(?:we'll|we will) show you|showed you)\b", re.I)


def several(src: str) -> str:
    """Does the sentence speak to several people? "yes": it says so without doubt («you guys», «those of you»); "ask": it
    may be to the audience («if you're watching this»), the model is asked; "": to one person or anyone, stays as «tú»."""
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
    """A pair that only agrees with the move to plural: the pronoun attached to the verb («basándote» → «basándose»,
    «imagínate» → «imagínense») or the adjective («abrumado» → «abrumados»)."""  # language-guard: ok
    if len(o) > 4 and o.endswith("te") and n in (o[:-2] + "se", o[:-3] + "anse", o[:-3] + "ense"):
        return True
    return len(o) >= 4 and n == o + "s" and not o.endswith("s")


def plural_only(old: str, new: str) -> bool:
    """The plural rewrite changed only what speaks to the listener. In a talk, «I was creating skills… I was
    finding it difficult» went from «estaba creando… me resultaba» to «estaban creando… les resultaba»: it changed who
    does what. Each changed word of the original has to be second person (tú, te, tu…, or a verb like
    puedes, sabes, mira) and each new word, its plural (pueden, saben, miren, ustedes, les, su…)."""
    import difflib

    a, b = _words(old), _words(new)

    def second(w: str) -> bool:
        # «des», «vas», «das»; «estamos» no: it's «nosotros»
        return w in _SECOND or (len(w) >= 3 and w.endswith("s") and not w.endswith("mos"))

    def plural(w: str, like: str | None) -> bool:
        if w in _PLURAL_WORDS:
            return True
        return (w.endswith(("n", "nse", "nme", "nlo", "nla", "nles", "nnos")) and
                (like is None or w[:2] == like[:2]))  # «des» → «den»: the stem can change at the third letter

    spoke = False  # «eficiente» → «eficientes» alone isn't speaking to anyone: something from «tú» has to change
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        olds, news = a[i1:i2], b[j1:j2]
        if len(olds) == len(news):  # word by word: those that only agree don't count against it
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
    """Did recognition cut the sentence before it ended? (no final period: it continues in the next one)

    A cut sentence isn't shown the next one: the model completed it with what came after, the idea was
    said twice and the voice no longer fit (in a 70 min interview, delays of up to 50 s). Of 30 such sentences, 27
    grew; without the next one, 2, and telling it the sentence was cut, 8 (tools/lab/revise_cut.py)."""
    return not re.search(r"[.?!…。？！][\"'”»)\]]*$", src.strip())


def spilled(new: str, draft: str, next_draft: str) -> int:
    """How many content words the review added that weren't in the draft and are in the next sentence's."""
    def heavy(t: str) -> set[str]:
        return {w for w in _words(t) if len(w) > 3}
    return len((heavy(new) - heavy(draft)) & heavy(next_draft))


def clean(answer: str, draft: str) -> str | None:
    """The review, or None if it's no good (empty, an explanation instead of the sentence, or of a length that doesn't fit)."""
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
