"""Text processing around the translator.

The pre-translation rules belong to each source language (`vt/langs.py` code);
a language without its own rules is translated as is.

Before translating:
  * `split_sentences`: MT models sometimes omit a sentence when they receive
    two together ("Are you ready? Because…" → only the second). They are translated
    separately, without cutting at the language's abbreviations ("Mr.", "Sra.").
  * `preedit`: rewrites idioms into their literal meaning; no model tested
    translates "raining cats and dogs" or "pisou na bola" well. In Portuguese, colloquial
    forms are also written out in full ("pra", "tá", "bora"), which Opus-MT gets wrong
    (measured with tools/lab/langs_mt.py).

After:
  * `match_shape`: Whisper's sentences may be fragments (cut by
    pause or length). If the original starts in lowercase or doesn't end with a period,
    neither does the translation.
  * `polish`: spaces and symbols; in Spanish, also Latin American conventions.
"""

import re

# abbreviations that end with a period without closing the sentence
ABBR = {
    "en": ("Mr", "Mrs", "Ms", "Dr", "St", "vs", "Jr", "Sr", "[A-Z]"),
    "pt": ("Sr", "Sra", "Srta", "Dr", "Dra", "Prof", "Profa", "vs", "[A-Z]"),
    # «Sig.ra», «Dott.ssa»: there is no space after the period, so they no longer cut
    "it": ("Sig", "Sigg", "Dott", "Dr", "Prof", "Avv", "Ing", "Arch", "Geom", "Rag", "Gent", "Egr",
           "Spett", "On", "Mons", "pag", "vs", "[A-Z]"),
    "es": ("Sr", "Sra", "Srta", "Dr", "Dra", "Lic", "Ing", "Prof", "Ud", "Uds", "vs", "[A-Z]"),
    "ko": ("Mr", "Dr", "vs", "[A-Z]"),
}
# end of sentence, also with Japanese punctuation (。！？) and its quotes 「」『』
_END = re.compile(r"[.!?…。！？][\"')\]」』）]*$")
_COMMA = (",", "、", "，")
# scripts without capitals (kana, kanji, hangul): in them the initial says nothing about the sentence
_UNCASED = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\u1100-\u11ff]")


def _splitter(abbr, capital: bool = True) -> re.Pattern:
    """Cut after [.!?…] and a space. capital: the next sentence starts with a capital or a
    number (Korean has no capitals: the space is enough)."""
    look = "".join(rf"(?<!\b{a}\.)" for a in abbr)
    head = r"(?=[\"'(\[]?[A-ZÀ-Ý0-9¿¡])" if capital else r"(?=\S)"
    return re.compile(r"(?<=[.!?…])" + look + r"[\"')\]]*\s+" + head)


_SPLIT = {lang: _splitter(a, capital=lang != "ko") for lang, a in ABBR.items()}
# Japanese: no spaces or capitals. It cuts after 。！？ (with its closing quote), unless
# another closer follows or the quotation goes on («「すごい！」と言った»)
_SPLIT["ja"] = re.compile(r"(?:(?<=[。！？!?])|(?<=[。！？!?][」』）)]))(?![。！？!?」』）)…])(?!\s*(?:と|って))\s*")
_SPLIT_ANY = _splitter(("[A-Z]",))

# idiom → literal meaning, in the source language, before translating. Extensible.
IDIOMS: dict[str, list[tuple[str, str]]] = {}
IDIOMS["en"] = [
    (r"raining cats and dogs", "raining very heavily"),
    (r"call it a day", "stop for today"),
    (r"call it a night", "stop for tonight"),
    (r"(a )?piece of cake", "very easy"),
    (r"break a leg", "good luck"),
    (r"under the weather", "a little sick"),
    (r"hit the (sack|hay)", "go to bed"),
    (r"on the fence", "undecided"),
    (r"once in a blue moon", "very rarely"),
    (r"cost(s|ed)? an arm and a leg", r"cost\1 a fortune"),
    (r"spill(ed)? the beans", r"reveal\1 the secret"),
    (r"bite the bullet", "do it even though it is hard"),
    (r"the ball is in your court", "it is your decision now"),
    (r"beat around the bush", "avoid the main topic"),
    (r"(it'?s|that'?s) not rocket science", r"\1 not complicated"),
    (r"hang in there", "do not give up"),
    (r"no brainer", "obvious decision"),
    (r"(a )?game changer", "something that changes everything"),
    (r"low[- ]hanging fruit", "easiest opportunities"),
    (r"at the end of the day", "in the end"),
    (r"let'?s get (this|the) ball rolling", "let's start"),
    (r"let'?s dive in", "let's start"),
    (r"without further ado", "without more delay"),
    (r"smash (that|the) like button", "press the like button"),
    # turns of phrase that Opus-MT translates literally (detected with tools/eval_translation.py)
    (r"(totally|completely|definitely|so|absolutely) worth it", "really worth it"),
    (r"pretty much it", "all"),
    (r"let us know", "tell us"),
    (r"let me know", "tell me"),
    (r"count me in", "I'm in"),
    (r"would you go back", "would you return"),
    (r"want to go(?=[.!?,])", "want to go there"),
    (r"works out to", "is equivalent to"),
    (r"worked out to", "was equivalent to"),
    (r"(has|have|had) been out for", r"\1 been available for"),
    (r"(the code|what) it puts out", r"\1 it produces"),
    (r",? if I'?m being real", ", honestly"),
    (r"super legit", "very trustworthy"),
]
IDIOMS["pt"] = [
    # idioms that Opus-MT translates literally ("pisó la pelota", "los ojos a la cara")  language-guard: ok
    (r"pisou na bola", "errou"),
    (r"pisei na bola", "errei"),
    (r"pisaram na bola", "erraram"),
    (r"pisar na bola", "errar"),
    (r"(custa|custou|custam|custaram|custar) os olhos da cara", r"\1 muito caro"),
    (r"(é )?(uma )?moleza", r"\1muito fácil"),
    (r"(fica|fique) ligado", "fique atento"),
    (r"(fiquem|ficam) ligados", "fiquem atentos"),
    (r"fala,? galera", "olá, pessoal"),
    (r"e aí,? (galera|pessoal|gente)", "olá, pessoal"),
    (r"galera", "pessoal"),
    (r"(colocar|botar|pôr) a mão na massa", "começar a trabalhar"),
    (r"(chutou|chutar|chuta) o balde", "desistiu de tudo"),
    (r"(enfiou|enfiar) o pé na jaca", "exagerou"),
    (r"encher linguiça", "falar sem dizer nada"),
    (r"show de bola", "excelente"),
    (r"(pagou|pagar|paguei) mico", "passou vergonha"),
    (r"quebrar o galho", "ajudar"),
    (r"quebra-galho", "solução temporária"),
    (r"deixa pra lá", "esquece"),
    (r"do nada", "de repente"),
    (r"de boa", "tranquilo"),
    (r"sem noção", "sem bom senso"),
    # colloquial forms, written out in full (Whisper transcribes them as spoken)
    (r"dá pra", "é possível"),
    (r"bora", "vamos"),
    (r"valeu(?!( muito)? a pena)", "obrigado"),
    (r"pras", "para as"),
    (r"pros", "para os"),
    (r"pra", "para"),
    (r"tá", "está"),
    (r"tão(?= \w+ndo\b)", "estão"),
    (r"tô", "estou"),
    (r"tava", "estava"),
    (r"tavam", "estavam"),
    (r"cê", "você"),
    (r"vc", "você"),
    (r"né(?=[?,.!])", "certo"),
]
IDIOMS["it"] = [
    # Opus-MT translates it literally: «un ojo de la cabeza» (tools/lab/langs_mt.py)  language-guard: ok
    (r"(costa|costano|costato|costata|costati|costare|costava) un occhio della testa", r"\1 moltissimo"),
]
IDIOMS["ko"] = [
    # English interjections written in Korean that MADLAD translates by their sound or root («파이팅» → «¡Lucha!»,
    # «짠» → «¡Azúcar!», and rewritten in Korean neither: «힘내자» → «¡Esfuérzate!»). In their meaning and in English,
    # MADLAD gets them right in all three targets («¡Vamos!», «Vamos!», «Let's go!»); measured on a TWICE video.
    (r"[파화]이팅", "Let's go"),
    (r"짜잔", "Ta-da"),
    (r"짠(?=\s*[!~.]|\s*$)", "Ta-da"),  # only as an interjection («짠 음식», salty, stays)
]
# the boundaries with Unicode letters: \b doesn't always cut well next to an accent mark ("tá", "né")
_IDIOMS = {lang: [(re.compile(r"(?<!\w)" + p + r"(?!\w)", re.I), r) for p, r in rules]
           for lang, rules in IDIOMS.items()}

# Latin American conventions on typical outputs of Opus-MT (trained on
# a lot of Peninsular Spanish)
_LATAM = [
    (re.compile(r"\bvídeo(s?)\b"), r"video\1"),
    (re.compile(r"\bVídeo(s?)\b"), r"Video\1"),
    (re.compile(r"\b([Vv])amos a por\b"), r"\1amos por"),
    (re.compile(r"\bordenador(es)?\b"), r"computadora\1"),
    (re.compile(r"\bmóvil(es)?\b"), r"celular\1"),
    (re.compile(r"\bcoche(s)?\b"), r"auto\1"),
    (re.compile(r"\b([Gg])racias por mirar\b"), r"\1racias por ver"),
    (re.compile(r"\bahí fuera\b"), "allá afuera"),
    (re.compile(r"\bes equivalente a\b"), "equivale a"),
    (re.compile(r"\bdar(le)? [\"“]?[Mm]e gusta[\"”]?"), r"dar\1 like"),
    # "vosotros" (Spain) → "ustedes"  language-guard: ok
    (re.compile(r"\b(habl|cont|mostr|enseñ|dej|pregunt|explic)aros\b"), r"\1arles"),
    (re.compile(r"\bos (voy|vamos|quiero|recomiendo|dejo|cuento|muestro|enseño)\b"), r"les \1"),
]


def split_sentences(text: str, lang: str = "en") -> list[str]:
    parts = [p.strip() for p in _SPLIT.get(lang, _SPLIT_ANY).split(text.strip())]
    return [p for p in parts if p]


def preedit(text: str, lang: str = "en") -> str:
    def sub(rx, rep, t):
        def f(m):
            out = m.expand(rep)
            return out[:1].upper() + out[1:] if m.group(0)[:1].isupper() else out
        return rx.sub(f, t)

    for rx, rep in _IDIOMS.get(lang, ()):
        text = sub(rx, rep, text)
    return text


def match_shape(src: str, es: str) -> str:
    src, es = src.strip(), es.strip()
    if not src or not es:
        return es
    head = src.split()[0]
    if _UNCASED.search(src):
        pass  # Japanese, Korean: the original doesn't say whether the sentence starts or continues
    elif src[0].islower() and es[0].isupper() and not (len(es) > 1 and es[1].isupper()):
        es = es[0].lower() + es[1:]
    elif src[0].isupper() and es[0].islower() and head not in ("iPhone", "iPad", "eBay"):
        es = es[0].upper() + es[1:]
    if not _END.search(src) and es.endswith(".") and not es.endswith("..."):
        es = es[:-1]
    # fragment that continues the previous sentence: ", which …" → "lo que …"  language-guard: ok
    if re.match(r"which\b", src) and re.match(r"que\b", es):
        es = "lo " + es
    if src.endswith(_COMMA) and not es.endswith(","):
        es = es.rstrip(".") + ","
    return es


def polish(es: str, lang: str = "es") -> str:
    """Spaces and symbols in any target; Latin American conventions, only in Spanish."""
    # Opus-MT en→es doesn't have «ü» in its vocabulary: it gives «ling ⁇ ístico». Spanish only has it in güe/güi
    es = re.sub(r"([gG])\s*⁇\s*([eiéí])", r"\1ü\2", es)
    es = re.sub(r"\s+", " ", es).strip()
    es = re.sub(r"\s+([,.;:!?%])", r"\1", es)
    es = re.sub(r"([¿¡])\s+", r"\1", es)
    es = re.sub(r"(US)?\$\s+(\d)", r"\1$\2", es)
    if lang == "es":
        for rx, rep in _LATAM:
            es = rx.sub(rep, es)
    return es
