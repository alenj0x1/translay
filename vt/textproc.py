"""Procesamiento de texto alrededor del traductor.

Las reglas de antes de traducir son de cada idioma de origen (código de `vt/langs.py`);
un idioma sin reglas propias se traduce tal cual.

Antes de traducir:
  * `split_sentences`: los modelos MT a veces omiten una oración cuando reciben
    dos juntas ("Are you ready? Because…" → solo la segunda). Se traducen por
    separado, sin cortar en abreviaturas del idioma ("Mr.", "Sra.").
  * `preedit`: reescribe modismos a su sentido literal; ningún modelo probado
    traduce bien "raining cats and dogs" ni "pisou na bola". En portugués también
    se escribe completo lo coloquial ("pra", "tá", "bora"), que Opus-MT confunde
    (medido con tools/lab/langs_mt.py).

Después:
  * `match_shape`: las frases de Whisper pueden ser fragmentos (cortadas por
    pausa o largo). Si el original empieza en minúscula o no termina en punto,
    la traducción tampoco.
  * `polish`: espacios y símbolos; en español, además, convenciones latinoamericanas.
"""

import re

# abreviaturas que terminan en punto sin cerrar la oración
ABBR = {
    "en": ("Mr", "Mrs", "Ms", "Dr", "St", "vs", "Jr", "Sr", "[A-Z]"),
    "pt": ("Sr", "Sra", "Srta", "Dr", "Dra", "Prof", "Profa", "vs", "[A-Z]"),
    # «Sig.ra», «Dott.ssa»: tras el punto no hay espacio, así que ya no cortan
    "it": ("Sig", "Sigg", "Dott", "Dr", "Prof", "Avv", "Ing", "Arch", "Geom", "Rag", "Gent", "Egr",
           "Spett", "On", "Mons", "pag", "vs", "[A-Z]"),
    "es": ("Sr", "Sra", "Srta", "Dr", "Dra", "Lic", "Ing", "Prof", "Ud", "Uds", "vs", "[A-Z]"),
    "ko": ("Mr", "Dr", "vs", "[A-Z]"),
}
# fin de oración, también con la puntuación japonesa (。！？) y sus comillas 「」『』
_END = re.compile(r"[.!?…。！？][\"')\]」』）]*$")
_COMMA = (",", "、", "，")
# escrituras sin mayúsculas (kana, kanji, hangul): en ellas la inicial no dice nada de la frase
_UNCASED = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\u1100-\u11ff]")


def _splitter(abbr, capital: bool = True) -> re.Pattern:
    """Corte tras [.!?…] y un espacio. capital: la oración siguiente empieza en mayúscula o
    número (el coreano no tiene mayúsculas: basta el espacio)."""
    look = "".join(rf"(?<!\b{a}\.)" for a in abbr)
    head = r"(?=[\"'(\[]?[A-ZÀ-Ý0-9¿¡])" if capital else r"(?=\S)"
    return re.compile(r"(?<=[.!?…])" + look + r"[\"')\]]*\s+" + head)


_SPLIT = {lang: _splitter(a, capital=lang != "ko") for lang, a in ABBR.items()}
# japonés: sin espacios ni mayúsculas. Se corta tras 。！？ (con su comilla de cierre), salvo
# que siga otro cierre o la cita continúe («「すごい！」と言った»)
_SPLIT["ja"] = re.compile(r"(?:(?<=[。！？!?])|(?<=[。！？!?][」』）)]))(?![。！？!?」』）)…])(?!\s*(?:と|って))\s*")
_SPLIT_ANY = _splitter(("[A-Z]",))

# modismo → sentido literal, en el idioma de origen, antes de traducir. Ampliable.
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
    # giros que Opus-MT traduce literal (detectados con tools/eval_translation.py)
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
    # modismos que Opus-MT traduce literal ("pisó la pelota", "los ojos a la cara")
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
    # lo coloquial, escrito completo (Whisper lo transcribe como se dice)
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
    # Opus-MT lo traduce literal: «un ojo de la cabeza» (tools/lab/langs_mt.py)
    (r"(costa|costano|costato|costata|costati|costare|costava) un occhio della testa", r"\1 moltissimo"),
]
IDIOMS["ko"] = [
    # interjecciones del inglés escritas en coreano que MADLAD traduce por su sonido o su raíz («파이팅» → «¡Lucha!»,
    # «짠» → «¡Azúcar!», y reescritas en coreano tampoco: «힘내자» → «¡Esfuérzate!»). En su sentido y en inglés,
    # MADLAD las da bien en los tres destinos («¡Vamos!», «Vamos!», «Let's go!»); medido en un video de TWICE.
    (r"[파화]이팅", "Let's go"),
    (r"짜잔", "Ta-da"),
    (r"짠(?=\s*[!~.]|\s*$)", "Ta-da"),  # solo como interjección («짠 음식», salado, queda)
]
# los bordes con letras Unicode: \b no siempre corta bien junto a una tilde ("tá", "né")
_IDIOMS = {lang: [(re.compile(r"(?<!\w)" + p + r"(?!\w)", re.I), r) for p, r in rules]
           for lang, rules in IDIOMS.items()}

# convenciones latinoamericanas sobre salidas típicas de Opus-MT (entrenado con
# mucho español peninsular)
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
    # "vosotros" (España) → "ustedes"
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
        pass  # japonés, coreano: el original no dice si la frase empieza o continúa
    elif src[0].islower() and es[0].isupper() and not (len(es) > 1 and es[1].isupper()):
        es = es[0].lower() + es[1:]
    elif src[0].isupper() and es[0].islower() and head not in ("iPhone", "iPad", "eBay"):
        es = es[0].upper() + es[1:]
    if not _END.search(src) and es.endswith(".") and not es.endswith("..."):
        es = es[:-1]
    # fragmento que continúa la frase anterior: ", which …" → "lo que …"
    if re.match(r"which\b", src) and re.match(r"que\b", es):
        es = "lo " + es
    if src.endswith(_COMMA) and not es.endswith(","):
        es = es.rstrip(".") + ","
    return es


def polish(es: str, lang: str = "es") -> str:
    """Espacios y símbolos en cualquier destino; las convenciones latinoamericanas, solo en español."""
    # Opus-MT en→es no tiene la «ü» en su vocabulario: sale «ling ⁇ ístico». En español solo va entre g y e/i
    es = re.sub(r"([gG])\s*⁇\s*([eiéí])", r"\1ü\2", es)
    es = re.sub(r"\s+", " ", es).strip()
    es = re.sub(r"\s+([,.;:!?%])", r"\1", es)
    es = re.sub(r"([¿¡])\s+", r"\1", es)
    es = re.sub(r"(US)?\$\s+(\d)", r"\1$\2", es)
    if lang == "es":
        for rx, rep in _LATAM:
            es = rx.sub(rep, es)
    return es
