"""Transcripción en streaming sincronizada con el tiempo del video.

Política (diseño propio, inspirada en "local agreement"):

* El audio llega en bloques de ~100 ms con su tiempo de medio (segundos del
  video). Se acumula en un búfer cuyo inicio es `t0`.
* Cada `step_s` de audio nuevo se re-transcribe el búfer completo. Las palabras
  que coinciden entre dos hipótesis consecutivas se **confirman**; el resto se
  muestra como **tentativo**.
* Una frase se **cierra** (evento `Segment`) al confirmar un final de oración,
  al detectar silencio tras la voz, o al superar `max_segment_s`.
* Al cerrar, el búfer se recorta: todo lo anterior a `final_t` es definitivo.
  Ese valor permite a la sesión saber qué tramos del video ya están cubiertos.
"""

import re
from dataclasses import dataclass, field

import numpy as np

from .asr import Word
from .vad import FRAME, SR, EnergyVAD

_SENT_END = re.compile(r"[.!?…。！？][\"')\]」』）]*$")
_CLAUSE_END = re.compile(r"[,;:—–\-、，][\"')\]」』）]*$")
_CLOSED = re.compile(r"[.!?…,;:。！？、，]\W*$")
_NORM = re.compile(r"[^\w']+")

# idiomas que se escriben sin espacios: Whisper los parte en trozos de caracteres (no en
# palabras), así que el largo de una frase se cuenta en caracteres y las palabras se unen sin
# espacio. Su punto final, si no es «.».
NO_SPACES = {"ja"}
PERIOD = {"ja": "。"}
_PUNCT = re.compile(r"[.!?,;:¿¡…]")
# frases de ejemplo bien puntuadas, para cuando lo último reconocido no tiene puntuación (StreamingTranscriber._prompt)
PRIMER = {
    "en": "Hello, and welcome back. Today, we're talking about something new. Let's get started!",
    "es": "Hola, bienvenidos de nuevo. Hoy hablamos de algo nuevo. ¡Empecemos!",
    "pt": "Olá, bem-vindos de volta. Hoje, vamos falar de algo novo. Vamos começar!",
    "it": "Ciao, e bentornati. Oggi parliamo di qualcosa di nuovo. Cominciamo!",
}
MIN_CHARS = 5  # en esos idiomas, lo que equivale a «3 palabras» para cerrar con un punto

# Reglas por idioma (código de vt/langs.py). Un idioma sin reglas propias usa solo lo
# que no depende del idioma (puntuación y pausas).
#
# NO_END: palabras con las que una oración casi nunca termina: tras ellas, una pausa +
# mayúscula es un nombre propio ("translated into Spanish"), no un corte.
NO_END = {
    "en": {
        "a", "an", "the", "to", "of", "in", "into", "on", "onto", "at", "by", "for", "from",
        "with", "about", "as", "and", "or", "but", "nor", "so", "than", "that", "if", "my",
        "your", "our", "their", "his", "her", "its", "is", "are", "was", "were", "be", "been",
        "am", "will", "would", "can", "could", "should", "has", "have", "had", "do", "does",
        "did", "not", "very", "like", "called", "named", "visit", "visited", "use", "using",
    },
    "pt": {
        "o", "a", "os", "as", "um", "uma", "uns", "umas", "de", "do", "da", "dos", "das", "em",
        "no", "na", "nos", "nas", "ao", "à", "para", "pra", "pro", "por", "pelo", "pela", "com",
        "sem", "sobre", "entre", "até", "e", "ou", "mas", "que", "se", "meu", "minha", "seu",
        "sua", "nosso", "nossa", "é", "são", "foi", "era", "ser", "está", "estão", "vai", "vou",
        "tem", "não", "muito", "como", "chamado", "chamada", "usar", "usando", "visitar",
    },
    "it": {
        "il", "lo", "la", "i", "gli", "le", "un", "uno", "una", "di", "del", "dello", "della",
        "dei", "degli", "delle", "a", "al", "allo", "alla", "ai", "agli", "alle", "da", "dal",
        "dalla", "in", "nel", "nello", "nella", "nei", "negli", "nelle", "con", "su", "sul",
        "sulla", "per", "tra", "fra", "e", "o", "ma", "che", "se", "mio", "mia", "tuo", "tua",
        "suo", "sua", "nostro", "nostra", "è", "sono", "era", "essere", "sta", "stanno", "va",
        "vado", "ha", "hanno", "non", "molto", "come", "chiamato", "chiamata", "usare", "usando",
        "visitare",
    },
    "es": {
        "el", "la", "los", "las", "un", "una", "unos", "unas", "de", "del", "en", "a", "al",
        "para", "por", "con", "sin", "sobre", "entre", "hasta", "y", "o", "pero", "que", "si",
        "mi", "tu", "su", "nuestro", "nuestra", "es", "son", "fue", "era", "ser", "está",
        "están", "va", "voy", "tiene", "no", "muy", "como", "llamado", "llamada", "usar",
        "usando", "visitar",
    },
}
# palabras que siempre van con mayúscula (no indican oración nueva)
ALWAYS_CAP = {"en": {"I"}}
# palabras comunes que tras una coma van en minúscula ("watching, see you")
LOWER_AFTER_COMMA = {
    "en": {
        "see", "the", "and", "but", "so", "we", "you", "it", "that", "this", "then", "they",
        "he", "she", "there", "what", "how", "a", "an", "in", "on", "to", "for", "or", "which",
    },
    "pt": {
        "e", "mas", "então", "o", "a", "os", "as", "que", "eu", "você", "vocês", "ele", "ela",
        "isso", "isto", "aí", "porque", "se", "um", "uma", "no", "na", "em", "para", "pra", "com",
        "tipo", "né", "depois", "agora",
    },
    "it": {
        "e", "ma", "quindi", "allora", "il", "lo", "la", "i", "gli", "le", "che", "io", "tu", "lei",
        "lui", "voi", "noi", "questo", "questa", "quello", "perché", "se", "un", "una", "in", "per",
        "con", "poi", "adesso", "ora", "cioè", "tipo",
    },
    "es": {
        "y", "pero", "entonces", "el", "la", "los", "las", "que", "yo", "usted", "ustedes", "él",
        "ella", "eso", "esto", "porque", "si", "un", "una", "en", "para", "con", "después", "ahora",
    },
}
# frases que Whisper inventa sobre silencio o ruido en los bordes del audio (normalizadas:
# minúsculas, sin puntuación). Las de pt/it/es son las conocidas de sus datos de entrenamiento
# (créditos de subtítulos y cierres de video).
HALLUCINATIONS = {
    "en": {
        "you", "thank", "thank you", "thanks", "thank you very much", "thanks for watching",
        "thank you for watching", "bye", "okay", "so", "the end", "uh", "um",
    },
    "pt": {
        "obrigado", "obrigada", "obrigado por assistir", "obrigada por assistir", "tchau",
        "legendas pela comunidade amaraorg", "inscrevase no canal", "até a próxima", "ok", "é",
    },
    "it": {
        "grazie", "grazie a tutti", "grazie per la visione", "grazie per l'attenzione", "ciao",
        "sottotitoli creati dalla comunità amaraorg", "sottotitoli a cura di qtss",
        "sottotitoli e revisione a cura di qtss", "iscriviti al canale", "alla prossima", "ok",
    },
    # japonés y coreano: las que escribieron large-v3-turbo y small sobre 66 audios sin voz
    # (silencio, ruido, zumbido, acordes; tools/lab/langs_silence.py). El japonés va sin espacios.
    "ja": {
        "ご視聴ありがとうございました", "最後までご視聴ありがとうございました", "ありがとうございました",
    },
    "ko": {
        "다음 영상에서 만나요", "감사합니다", "고맙습니다", "아멘", "시청해주셔서 감사합니다",
        "시청해 주셔서 감사합니다", "구독과 좋아요 부탁드려요", "구독과 좋아요는 저에게 아주 큰 힘이 됩니다",
        "한글자막 by 한효정",
    },
    "es": {
        "gracias", "muchas gracias", "gracias por ver", "gracias por ver el video", "adiós",
        "chao", "suscríbete", "subtítulos realizados por la comunidad de amaraorg",
        "subtítulos por la comunidad de amaraorg", "ok", "eh",
    },
}


# créditos de subtítulos que Whisper escribe con variantes (otro nombre, repetidos): por cómo empiezan
CREDITS = {"ko": re.compile(r"^(한글\s*)?자막\s*(제공|by|제작)")}


def _speaker_label(words: list[Word]) -> int:
    """Cuántas palabras del comienzo son una etiqueta de quién habla, como en los subtítulos («MATTHEW RENOVSKY- Yeah»).

    Nadie la dijo: Whisper imita los subtítulos con los que aprendió, a veces con un nombre inventado, y como lo último
    reconocido va en su prompt la repite en cada frase (9 de 20 en un tramo de entrevista): la traducción la conservaba
    y la voz la leía. Una sola palabra cuenta si lleva guion y es larga: «JSON- No» o «NOTE: …» pueden ser dichas."""
    n = 0
    while n < len(words) and words[n].text.strip() in (">>", ">>>", "-"):
        n += 1
    for i, w in enumerate(words[n:n + 4]):
        raw = w.text.strip()
        name = raw.rstrip("-–—:")
        # japonés y coreano no tienen mayúsculas
        if not name.isupper() or not all(c.isalpha() or c in ".'’" for c in name):
            return n
        if raw != name:
            single = i == 0 and (raw.endswith(":") or len(name) < 5)
            after = words[n + i + 1].text.strip()[:1] if n + i + 1 < len(words) else "A"
            return n if single or not after.isupper() else n + i + 1
    return n


def _looped(key: str) -> bool:
    """¿Termina en un mismo trozo de 2 a 4 palabras repetido tres veces? («자막 제공 및 자막 제공 및 자막 제공 및»):
    el bucle típico de Whisper sobre música o ruido."""
    t = key.split()
    return any(len(t) >= 3 * n and t[-n:] == t[-2 * n:-n] == t[-3 * n:-2 * n] for n in (2, 3, 4))


def speech_sample(audio: np.ndarray, seconds: float = 15.0, scan_s: float = 300.0) -> np.ndarray:
    """Los primeros `seconds` de voz de un audio (VAD de energía, en los primeros `scan_s`):
    para detectar el idioma sin que una intro musical o un silencio lo confundan."""
    flags = EnergyVAD().process(audio[: int(scan_s * SR)])
    idx = np.flatnonzero(flags)[: int(seconds * SR / FRAME)]
    if len(idx) == 0:
        return audio[: 30 * SR]
    return np.concatenate([audio[i * FRAME:(i + 1) * FRAME] for i in idx])


def speech_samples(audio: np.ndarray, points: int = 3, seconds: float = 15.0, scan_s: float = 300.0) -> list[np.ndarray]:
    """Voz de varios puntos del audio (inicio, un tercio, dos tercios…): un solo trozo del
    comienzo engaña cuando el video abre con música, una sala de espera o alguien que saluda
    en otro idioma. Cada trozo, como `speech_sample`."""
    total = len(audio)
    out = []
    for i in range(points):
        a = int(total * i / points)
        if i and total - a < 10 * SR:
            break
        s = speech_sample(audio[a:], seconds, scan_s)
        if len(s) >= SR:
            out.append(s)
    return out or [audio[: 30 * SR]]


def vote_language(probs: list[dict[str, float]]) -> tuple[str, float]:
    """El idioma con más probabilidad sumada entre varios trozos, y su promedio."""
    total: dict[str, float] = {}
    for p in probs:
        for code, v in p.items():
            total[code] = total.get(code, 0.0) + v
    code = max(total, key=total.get)
    return code, total[code] / max(1, len(probs))


def _norm(w: Word) -> str:
    return _NORM.sub("", w.text.lower())


def _text(words: list[Word]) -> str:
    return "".join(w.text for w in words).strip()


@dataclass
class Config:
    step_s: float = 0.5          # audio nuevo mínimo entre inferencias
    min_audio_s: float = 1.0     # búfer mínimo para la primera inferencia
    silence_close_s: float = 0.6 # silencio final que cierra la frase
    min_new_speech_s: float = 0.3  # voz nueva mínima para consultar al ASR
    pause_cut_s: float = 0.4     # pausa entre palabras que corta la frase
    max_segment_s: float = 12.0  # duración máxima de una frase sin puntuación
    max_buffer_s: float = 24.0   # Whisper procesa ventanas de 30 s
    prompt_chars: int = 200      # contexto previo pasado como prompt
    prompt_guard: bool = True    # contexto sin puntuación → frase de ejemplo puntuada (ver _prompt)
    prompt_hint: bool = True     # el título del video al comienzo del prompt (nombres, términos)
    gap_s: float = 0.5           # salto de tiempo que se considera discontinuidad
    detect_speech_s: float = 3.0   # voz mínima para detectar el idioma
    detect_prob: float = 0.7       # confianza para darlo por detectado (si no, se espera más voz)
    detect_max_s: float = 15.0     # con esta voz se decide aunque la confianza sea menor
    detect_final_s: float = 1.5    # al cerrar (pausa, otro video), voz mínima para decidir; si no, se espera
    detect_min_prob: float = 0.5   # por debajo nunca se decide en vivo: con ruido, música o silencio Whisper
                                   # suele decir «inglés» y todo se reconocería (traducido) en otro idioma;
                                   # lo decide la cola con el archivo completo (Processor._detect)


@dataclass
class Segment:
    start: float
    end: float
    text: str
    audio: np.ndarray | None = field(default=None, repr=False)  # voz original 16 kHz


@dataclass
class Partial:
    committed: str
    tentative: str


@dataclass
class Detected:
    """Idioma detectado en lo primero que se reconoció (cuando el video no lo tenía)."""
    lang: str
    prob: float


class StreamingTranscriber:
    def __init__(self, asr, cfg: Config | None = None, vad: EnergyVAD | None = None, language: str = "en",
                 hint: str = ""):
        self.asr = asr
        self.hint = " ".join(hint.split())[:120]  # título del video
        self.language = language  # el que se habla en el video (Transcript.lang); "" = detectarlo
        self.cfg = cfg or Config()
        self.vad = vad or EnergyVAD()
        self.context = ""
        self.reset(0.0)

    # ------------------------------------------------------------------ estado
    def reset(self, t0: float = 0.0, keep_context: bool = False):
        self.audio = np.zeros(0, np.float32)
        self.flags = np.zeros(0, bool)        # voz por trama, alineado con audio
        self.t0 = t0
        self.start_t = t0                     # inicio del tramo continuo actual
        self.final_t = t0                     # todo lo anterior es definitivo
        self.commit_t = t0                    # fin de la última palabra confirmada
        self.open: list[Word] = []            # confirmadas, frase aún abierta
        self.prev: list[Word] = []            # hipótesis tentativa anterior
        self.tail: list[str] = []             # últimas palabras confirmadas (dedupe)
        self._since = 0
        self._started = False
        if not keep_context:
            self.context = ""
        self.vad.reset()

    @property
    def end_t(self) -> float:
        return self.t0 + len(self.audio) / SR

    @property
    def duration(self) -> float:
        return len(self.audio) / SR

    def is_gap(self, t: float) -> bool:
        return self._started and abs(t - self.end_t) > self.cfg.gap_s

    def feed(self, t: float, pcm: np.ndarray):
        if not self._started:
            self._started = True
            self.t0 = self.final_t = self.commit_t = self.start_t = t
        elif len(self.audio) == 0:
            self.t0 = t
        self.audio = np.concatenate([self.audio, pcm])
        self.flags = np.concatenate([self.flags, self.vad.process(pcm)])
        self._since += len(pcm)

    def ready(self) -> bool:
        return (len(self.audio) >= self.cfg.min_audio_s * SR
                and self._since >= self.cfg.step_s * SR)

    # --------------------------------------------------------------- inferencia
    def step(self) -> list:
        self._since = 0
        events: list = []
        speech = np.flatnonzero(self.flags)
        if len(speech) == 0:
            # solo silencio: cerrar lo pendiente y no gastar GPU
            events += self._close(self.prev)
            self._trim_to(self.end_t - 0.3)
            self.final_t = max(self.final_t, self.t0)
            return events + [Partial("", "")]

        if not self.language:
            # búfer lleno sin decidir: se decide con lo que hay (Whisper mira hasta 30 s)
            full = self.duration > self.cfg.max_buffer_s
            det = self._detect(final=full)
            if not det:
                if full:  # sin idioma claro: lo más viejo se suelta sin darlo por cubierto (lo hace la cola)
                    self._drop_undecided(self.end_t - self.cfg.max_buffer_s / 2)
                return [Partial("", "")]  # se espera más voz para saber el idioma
            events.append(det)

        last_speech_t = self.t0 + (speech[-1] + 1) * FRAME / SR
        trailing = self.end_t - last_speech_t

        # casi sin voz nueva tras lo confirmado: Whisper tiende a repetir el
        # contexto previo ("episode.", "day."), así que no se le consulta
        c = max(0, int((self.commit_t - self.t0) * SR / FRAME))
        if self.flags[c:].sum() * FRAME / SR < self.cfg.min_new_speech_s:
            if trailing >= self.cfg.silence_close_s and (self.open or self.prev):
                events += self._close(self.prev, pause=True)
                self._trim_to(max(last_speech_t, self.commit_t))
                self.final_t = max(self.final_t, self.t0)
                return events + [Partial("", "")]
            return [Partial(_text(self.open), _text(self.prev))]

        hyp = self._hypothesis()
        self._refresh(hyp)
        fresh = self._uncommitted(hyp)

        if trailing >= self.cfg.silence_close_s:
            events += self._close(fresh, pause=True)
            self._trim_to(max(last_speech_t, self.commit_t))
            self.final_t = max(self.final_t, self.t0)
            return events + [Partial("", "")]

        # la última palabra de la hipótesis se retiene: aún puede ganar puntuación
        n, limit = 0, min(len(fresh) - 1, len(self.prev))
        while n < limit and _norm(fresh[n]) == _norm(self.prev[n]):
            n += 1
        self._commit(fresh[:n])
        self.prev = fresh[n:]
        events += self._cut()

        if self.duration > self.cfg.max_buffer_s:
            # sin cortar el audio de palabras confirmadas que aún no salieron en una frase
            cut = min(self.commit_t, self.open[0].start - 0.05) if self.open else self.commit_t
            if cut > self.t0 + 1.0:
                self._trim_to(cut)
            else:  # nada confirmado en 24 s: forzar cierre
                events += self._close(self.prev)
                self._trim_to(self.end_t)
        return events + [Partial(_text(self.open), _text(self.prev))]

    def flush(self) -> list:
        """Cierra todo lo pendiente (pausa, salto, fin del video)."""
        events: list = []
        if not self.language and self.flags.any():
            events += [d for d in [self._detect(final=True)] if d]
        if len(self.audio) >= 0.3 * SR and self.flags.any() and self.language:
            hyp = self._hypothesis()
            self._refresh(hyp)
            events += self._close(self._uncommitted(hyp))
        else:
            events += self._close([])
        if self.language:
            self.final_t = max(self.final_t, self.end_t)
        # sin idioma (muy poca voz para saberlo) el tramo no queda cubierto: se reconoce al volver
        self._trim_to(self.end_t)
        return events + [Partial("", "")]

    def abort(self) -> list:
        """Salto del usuario: descarta la frase abierta para no guardarla truncada.

        `final_t` queda al final de la última frase cerrada, así ese tramo se
        vuelve a transcribir completo la próxima vez que se reproduzca.
        """
        self.open, self.prev = [], []
        return [Partial("", "")]

    # ---------------------------------------------------------------- internos
    def _detect(self, final: bool = False) -> Detected | None:
        """Idioma de la voz del búfer. Espera a tener voz suficiente; con poca confianza,
        más voz (hasta detect_max_s). Medido en tools/lab/langs_asr.py."""
        speech_s = self.flags.sum() * FRAME / SR
        if speech_s < (self.cfg.detect_final_s if final else self.cfg.detect_speech_s):
            return None
        code, prob = self.asr.detect(self._voiced()[-30 * SR:])
        if prob < self.cfg.detect_min_prob:
            return None
        if prob < self.cfg.detect_prob and speech_s < self.cfg.detect_max_s and not final:
            return None
        self.language = code
        return Detected(code, round(prob, 3))

    def _prompt(self) -> str | None:
        """El prompt de Whisper: lo último reconocido. Whisper imita el estilo del prompt, así que un contexto sin
        puntuación lo hace seguir sin puntuación y sin mayúsculas, sin salir nunca (en la biblioteca, una entrevista
        quedó así desde el minuto 5 hasta el final: frases de 13 s que mezclaban personas). Si lo último no tiene
        puntuación, va una frase de ejemplo bien puntuada en su lugar (tools/lab/asr_punct.py)."""
        ctx = self.context[-self.cfg.prompt_chars:] if self.context else ""
        primer = PRIMER.get(self.language)
        if self.cfg.prompt_guard and primer and len(ctx) >= 60 and len(_PUNCT.findall(ctx)) < max(2, len(ctx) // 60):
            ctx = primer
        if self.cfg.prompt_hint and self.hint:
            ctx = f"{self.hint}. {ctx}".strip()
        return ctx or None

    def _hypothesis(self) -> list[Word]:
        prompt = self._prompt()
        words = [w.shifted(self.t0) for w in self.asr.transcribe(self.audio, prompt, self.language)]
        # descartar palabras que caen donde el VAD no oyó voz (alucinaciones)
        out = []
        n = len(self.flags)
        for w in words:
            a = max(0, int((w.start - 0.2 - self.t0) * SR / FRAME))
            b = min(n, int((w.end + 0.2 - self.t0) * SR / FRAME) + 1)
            if a < b and self.flags[a:b].any():
                out.append(w)
        return out

    def _refresh(self, hyp: list[Word]):
        """Actualiza mayúsculas/puntuación de palabras ya confirmadas.

        Una palabra se confirma con la versión de una hipótesis temprana (p. ej.
        "guys" sin la coma ni el "Hey" previo); hipótesis posteriores, con más
        audio, suelen escribirla mejor.
        """
        # todo o nada: mezclar versiones de hipótesis distintas produce cosas
        # como "watching, See you"
        new, j = [], 0
        for w in self.open:
            while j < len(hyp) and hyp[j].end < w.start - 0.35:
                j += 1
            if j < len(hyp) and abs(hyp[j].start - w.start) < 0.35 and _norm(hyp[j]) == _norm(w):
                new.append(hyp[j].text)
                j += 1
            else:
                return
        for w, t in zip(self.open, new):
            w.text = t

    def _uncommitted(self, words: list[Word]) -> list[Word]:
        out = [w for w in words if (w.start + w.end) / 2 > self.commit_t - 0.02]
        if out and self.tail and out[0].start - self.commit_t < 1.0:
            for k in range(min(5, len(self.tail), len(out)), 0, -1):
                if [_norm(w) for w in out[:k]] == self.tail[-k:]:
                    out = out[k:]
                    break
        return out

    def _commit(self, words: list[Word]):
        if not words:
            return
        self.open += words
        self.commit_t = max(self.commit_t, words[-1].end)
        self.tail = (self.tail + [_norm(w) for w in words])[-5:]

    def _cut(self) -> list[Segment]:
        events = []
        while self.open:
            idx = None
            for i, w in enumerate(self.open):
                if w.end - self.open[0].start < 0.8:
                    continue
                if _SENT_END.search(w.text):
                    idx = i
                    break
                # Whisper suele omitir el punto al borde del búfer: una pausa
                # seguida de mayúscula también marca fin de oración
                nxt = self.open[i + 1] if i + 1 < len(self.open) else None
                if nxt is None or _CLAUSE_END.search(w.text):
                    continue
                gap = nxt.start - w.end
                head = nxt.text.strip()
                capital = (head[:1].isupper() and head.split("'")[0] not in ALWAYS_CAP.get(self.language, ())
                           and _norm(w) not in NO_END.get(self.language, ()))
                if (capital and gap >= self.cfg.pause_cut_s / 2) or gap >= self.cfg.pause_cut_s:
                    if capital:
                        w.text += PERIOD.get(self.language, ".")
                    idx = i
                    break
            if idx is None and self.open[-1].end - self.open[0].start > self.cfg.max_segment_s:
                clauses = [i for i, w in enumerate(self.open) if _CLAUSE_END.search(w.text)]
                idx = clauses[-1] if clauses else len(self.open) - 1
            if idx is None:
                break
            seg, self.open = self.open[: idx + 1], self.open[idx + 1:]
            events += self._emit(seg)
            self._trim_to(seg[-1].end)
            self.final_t = max(self.final_t, seg[-1].end)
        return events

    def _close(self, fresh: list[Word], pause: bool = False) -> list[Segment]:
        self._commit(fresh)
        self.prev = []
        events = self._cut()
        if self.open:
            last = self.open[-1]
            if pause and self._long_enough(self.open) and not _CLOSED.search(last.text):
                last.text += PERIOD.get(self.language, ".")  # una pausa clara tras la voz cierra la oración
            events += self._emit(self.open)
            self.final_t = max(self.final_t, self.open[-1].end)
            self.open = []
        return events

    def _long_enough(self, words: list[Word]) -> bool:
        """¿Frase con cuerpo de oración? 3 palabras; sin espacios (japonés), MIN_CHARS caracteres."""
        if self.language in NO_SPACES:
            return sum(len(_norm(w)) for w in words) >= MIN_CHARS
        return len(words) >= 3

    def _emit(self, words: list[Word]) -> list[Segment]:
        n = _speaker_label(words)
        if n:
            if n == len(words):
                return []
            words[n].start = words[0].start  # Whisper le dio a la etiqueta parte del tiempo de lo que sí se dijo
            words = words[n:]
        for a, b in zip(words, words[1:]):
            if (a.text.endswith(",") and _norm(b) in LOWER_AFTER_COMMA.get(self.language, ())
                    and b.text.strip()[:1].isupper()):
                b.text = b.text.lower()
        text = _text(words)
        sep = "" if self.language in NO_SPACES else " "
        key = sep.join(_norm(w) for w in words)
        credit = CREDITS.get(self.language)
        if ((key in HALLUCINATIONS.get(self.language, ()) or (credit and credit.match(key)) or _looped(key))
                and float(np.mean([w.prob for w in words])) < 0.9):
            return []
        if text[:1].islower() and (not self.context or _SENT_END.search(self.context)):
            text = text[0].upper() + text[1:]
        self.context = (self.context + sep + text).strip()[-1000:]
        a = max(0, int((words[0].start - 0.05 - self.t0) * SR))
        b = max(a, int((words[-1].end + 0.1 - self.t0) * SR))
        clip = self.audio[a:b].copy() if b > a else None
        return [Segment(round(words[0].start, 3), round(words[-1].end, 3), text, clip)]

    def _voiced(self) -> np.ndarray:
        """Solo las tramas con voz del búfer (con su vecindad): el silencio y el ruido entre
        frases confunden la detección del idioma."""
        n = min(len(self.flags), len(self.audio) // FRAME)
        if not n or not self.flags[:n].any():
            return self.audio
        keep = np.convolve(self.flags[:n].astype(np.int8), np.ones(5, np.int8), mode="same") > 0
        return self.audio[: n * FRAME].reshape(n, FRAME)[keep].reshape(-1)

    def _drop_undecided(self, t: float):
        """Suelta el audio anterior a t sin idioma decidido: no se reconoció, así que el tramo
        no queda cubierto (empieza de nuevo en t)."""
        self._trim_to(t)
        self.start_t = self.final_t = self.commit_t = self.t0

    def _trim_to(self, t: float):
        frames = int((t - self.t0) * SR) // FRAME
        if frames <= 0:
            return
        frames = min(frames, len(self.flags), len(self.audio) // FRAME)
        if frames <= 0:
            return
        self.audio = self.audio[frames * FRAME:]
        self.flags = self.flags[frames:]
        self.t0 += frames * FRAME / SR
