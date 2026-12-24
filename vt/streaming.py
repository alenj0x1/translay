"""Streaming transcription synchronized with the video time.

Policy (own design, inspired by "local agreement"):

* The audio arrives in ~100 ms blocks with its media time (seconds of the
  video). It accumulates in a buffer that starts at `t0`.
* Every `step_s` of new audio the whole buffer is re-transcribed. The words
  that match between two consecutive hypotheses are **committed**; the rest is
  shown as **tentative**.
* A sentence is **closed** (`Segment` event) on committing an end of sentence,
  on detecting silence after speech, or on exceeding `max_segment_s`.
* On closing, the buffer is trimmed: everything before `final_t` is final.
  That value lets the session know which stretches of the video are already covered.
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

# languages written without spaces: Whisper splits them into pieces of characters (not into
# words), so the length of a sentence is counted in characters and the words are joined without
# a space. Their final period, if it isn't «.».
NO_SPACES = {"ja"}
PERIOD = {"ja": "。"}
_PUNCT = re.compile(r"[.!?,;:¿¡…]")
# well-punctuated example sentences, for when what was last recognized has no punctuation (StreamingTranscriber._prompt)
PRIMER = {
    "en": "Hello, and welcome back. Today, we're talking about something new. Let's get started!",
    "es": "Hola, bienvenidos de nuevo. Hoy hablamos de algo nuevo. ¡Empecemos!",
    "pt": "Olá, bem-vindos de volta. Hoje, vamos falar de algo novo. Vamos começar!",
    "it": "Ciao, e bentornati. Oggi parliamo di qualcosa di nuovo. Cominciamo!",
}
MIN_CHARS = 5  # in those languages, the equivalent of «3 words» to close with a period

# Rules per language (vt/langs.py code). A language without its own rules uses only what
# doesn't depend on the language (punctuation and pauses).
#
# NO_END: words a sentence almost never ends with: after them, a pause +
# capital letter is a proper name ("translated into Spanish"), not a cut.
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
# words that are always capitalized (they don't signal a new sentence)
ALWAYS_CAP = {"en": {"I"}}
# common words that go in lowercase after a comma ("watching, see you")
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
# sentences Whisper invents over silence or noise at the edges of the audio (normalized:
# lowercase, no punctuation). The pt/it/es ones are those known from its training data
# (subtitle credits and video sign-offs).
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
    # Japanese and Korean: the ones large-v3-turbo and small wrote over 66 audios without speech
    # (silence, noise, hum, chords; tools/lab/langs_silence.py). Japanese goes without spaces.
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


# subtitle credits that Whisper writes with variants (another name, repeated): by how they start
CREDITS = {"ko": re.compile(r"^(한글\s*)?자막\s*(제공|by|제작)")}


def _speaker_label(words: list[Word]) -> int:
    """How many words at the beginning are a speaker label, as in subtitles («MATTHEW RENOVSKY- Yeah»).

    Nobody said it: Whisper imitates the subtitles it learned from, sometimes with an invented name, and since what was
    last recognized goes into its prompt it repeats it in every sentence (9 of 20 in a stretch of an interview): the
    translation kept it and the voice read it. A single word counts if it has a hyphen and is long: «JSON- No» or
    «NOTE: …» may actually be spoken."""
    n = 0
    while n < len(words) and words[n].text.strip() in (">>", ">>>", "-"):
        n += 1
    for i, w in enumerate(words[n:n + 4]):
        raw = w.text.strip()
        name = raw.rstrip("-–—:")
        # Japanese and Korean have no capital letters
        if not name.isupper() or not all(c.isalpha() or c in ".'’" for c in name):
            return n
        if raw != name:
            single = i == 0 and (raw.endswith(":") or len(name) < 5)
            after = words[n + i + 1].text.strip()[:1] if n + i + 1 < len(words) else "A"
            return n if single or not after.isupper() else n + i + 1
    return n


def _looped(key: str) -> bool:
    """Does it end in the same chunk of 2 to 4 words repeated three times? («자막 제공 및 자막 제공 및 자막 제공 및»):
    Whisper's typical loop over music or noise."""
    t = key.split()
    return any(len(t) >= 3 * n and t[-n:] == t[-2 * n:-n] == t[-3 * n:-2 * n] for n in (2, 3, 4))


def speech_sample(audio: np.ndarray, seconds: float = 15.0, scan_s: float = 300.0) -> np.ndarray:
    """The first `seconds` of speech of an audio (energy VAD, in the first `scan_s`):
    to detect the language without a musical intro or a silence confusing it."""
    flags = EnergyVAD().process(audio[: int(scan_s * SR)])
    idx = np.flatnonzero(flags)[: int(seconds * SR / FRAME)]
    if len(idx) == 0:
        return audio[: 30 * SR]
    return np.concatenate([audio[i * FRAME:(i + 1) * FRAME] for i in idx])


def speech_samples(audio: np.ndarray, points: int = 3, seconds: float = 15.0, scan_s: float = 300.0) -> list[np.ndarray]:
    """Speech from several points of the audio (start, one third, two thirds…): a single piece from the
    beginning misleads when the video opens with music, a waiting room or someone who greets
    in another language. Each piece, like `speech_sample`."""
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
    """The language with the most probability added across several pieces, and its average."""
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
    step_s: float = 0.5          # minimum new audio between inferences
    min_audio_s: float = 1.0     # minimum buffer for the first inference
    silence_close_s: float = 0.6 # final silence that closes the sentence
    min_new_speech_s: float = 0.3  # minimum new speech to query the ASR
    pause_cut_s: float = 0.4     # pause between words that cuts the sentence
    max_segment_s: float = 12.0  # maximum duration of a sentence without punctuation
    max_buffer_s: float = 24.0   # Whisper processes 30 s windows
    prompt_chars: int = 200      # previous context passed as prompt
    prompt_guard: bool = True    # context without punctuation → punctuated example sentence (see _prompt)
    prompt_hint: bool = True     # the video title at the beginning of the prompt (names, terms)
    gap_s: float = 0.5           # time jump considered a discontinuity
    detect_speech_s: float = 3.0   # minimum speech to detect the language
    detect_prob: float = 0.7       # confidence to consider it detected (if not, more speech is awaited)
    detect_max_s: float = 15.0     # with this much speech it is decided even if confidence is lower
    detect_final_s: float = 1.5    # on closing (pause, another video), minimum speech to decide; if not, it waits
    detect_min_prob: float = 0.5   # below this it is never decided live: with noise, music or silence Whisper
                                   # usually says "English" and all gets recognized (translated) in another language;
                                   # the queue decides it with the whole file (Processor._detect)


@dataclass
class Segment:
    start: float
    end: float
    text: str
    audio: np.ndarray | None = field(default=None, repr=False)  # original voice 16 kHz


@dataclass
class Partial:
    committed: str
    tentative: str


@dataclass
class Detected:
    """Language detected in the first thing recognized (when the video didn't have it)."""
    lang: str
    prob: float


class StreamingTranscriber:
    def __init__(self, asr, cfg: Config | None = None, vad: EnergyVAD | None = None, language: str = "en",
                 hint: str = ""):
        self.asr = asr
        self.hint = " ".join(hint.split())[:120]  # video title
        self.language = language  # the one spoken in the video (Transcript.lang); "" = detect it
        self.cfg = cfg or Config()
        self.vad = vad or EnergyVAD()
        self.context = ""
        self.reset(0.0)

    # ------------------------------------------------------------------- state
    def reset(self, t0: float = 0.0, keep_context: bool = False):
        self.audio = np.zeros(0, np.float32)
        self.flags = np.zeros(0, bool)        # speech per frame, aligned with audio
        self.t0 = t0
        self.start_t = t0                     # start of the current continuous stretch
        self.final_t = t0                     # everything before is final
        self.commit_t = t0                    # end of the last committed word
        self.open: list[Word] = []            # committed, sentence still open
        self.prev: list[Word] = []            # previous tentative hypothesis
        self.tail: list[str] = []             # last committed words (dedupe)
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

    # ---------------------------------------------------------------- inference
    def step(self) -> list:
        self._since = 0
        events: list = []
        speech = np.flatnonzero(self.flags)
        if len(speech) == 0:
            # only silence: close what is pending and don't spend GPU
            events += self._close(self.prev)
            self._trim_to(self.end_t - 0.3)
            self.final_t = max(self.final_t, self.t0)
            return events + [Partial("", "")]

        if not self.language:
            # buffer full without deciding: decided with what there is (Whisper looks at up to 30 s)
            full = self.duration > self.cfg.max_buffer_s
            det = self._detect(final=full)
            if not det:
                if full:  # without a clear language: drop the oldest, not counted as covered (the queue does it)
                    self._drop_undecided(self.end_t - self.cfg.max_buffer_s / 2)
                return [Partial("", "")]  # more speech is awaited to know the language
            events.append(det)

        last_speech_t = self.t0 + (speech[-1] + 1) * FRAME / SR
        trailing = self.end_t - last_speech_t

        # almost no new speech after what was committed: Whisper tends to repeat the
        # previous context ("episode.", "day."), so it isn't queried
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

        # the last word of the hypothesis is held back: it may still gain punctuation
        n, limit = 0, min(len(fresh) - 1, len(self.prev))
        while n < limit and _norm(fresh[n]) == _norm(self.prev[n]):
            n += 1
        self._commit(fresh[:n])
        self.prev = fresh[n:]
        events += self._cut()

        if self.duration > self.cfg.max_buffer_s:
            # without cutting the audio of committed words that haven't come out in a sentence yet
            cut = min(self.commit_t, self.open[0].start - 0.05) if self.open else self.commit_t
            if cut > self.t0 + 1.0:
                self._trim_to(cut)
            else:  # nothing committed in 24 s: force a close
                events += self._close(self.prev)
                self._trim_to(self.end_t)
        return events + [Partial(_text(self.open), _text(self.prev))]

    def flush(self) -> list:
        """Closes everything pending (pause, jump, end of the video)."""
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
        # without a language (too little speech to know it) the stretch isn't left covered: recognized on coming back
        self._trim_to(self.end_t)
        return events + [Partial("", "")]

    def abort(self) -> list:
        """User jump: discards the open sentence so it isn't saved truncated.

        `final_t` stays at the end of the last closed sentence, so that stretch is
        transcribed again in full the next time it is played.
        """
        self.open, self.prev = [], []
        return [Partial("", "")]

    # --------------------------------------------------------------- internals
    def _detect(self, final: bool = False) -> Detected | None:
        """Language of the speech in the buffer. Waits until there is enough speech; with low confidence,
        more speech (up to detect_max_s). Measured in tools/lab/langs_asr.py."""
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
        """Whisper's prompt: what was last recognized. Whisper imitates the style of the prompt, so a context without
        punctuation makes it go on without punctuation or capitals, never getting out (in the library, one interview
        stayed like that from minute 5 to the end: 13 s sentences that mixed people). If the last part has no
        punctuation, a well-punctuated example sentence goes in its place (tools/lab/asr_punct.py)."""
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
        # discard words that fall where the VAD heard no speech (hallucinations)
        out = []
        n = len(self.flags)
        for w in words:
            a = max(0, int((w.start - 0.2 - self.t0) * SR / FRAME))
            b = min(n, int((w.end + 0.2 - self.t0) * SR / FRAME) + 1)
            if a < b and self.flags[a:b].any():
                out.append(w)
        return out

    def _refresh(self, hyp: list[Word]):
        """Updates capitalization/punctuation of words already committed.

        A word is committed with the version from an early hypothesis (e.g.
        "guys" without the comma or the preceding "Hey"); later hypotheses, with more
        audio, usually write it better.
        """
        # all or nothing: mixing versions of different hypotheses produces things
        # like "watching, See you"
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
                # Whisper usually omits the period at the edge of the buffer: a pause
                # followed by a capital letter also marks the end of a sentence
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
                last.text += PERIOD.get(self.language, ".")  # a clear pause after speech closes the sentence
            events += self._emit(self.open)
            self.final_t = max(self.final_t, self.open[-1].end)
            self.open = []
        return events

    def _long_enough(self, words: list[Word]) -> bool:
        """A sentence with the body of one? 3 words; without spaces (Japanese), MIN_CHARS characters."""
        if self.language in NO_SPACES:
            return sum(len(_norm(w)) for w in words) >= MIN_CHARS
        return len(words) >= 3

    def _emit(self, words: list[Word]) -> list[Segment]:
        n = _speaker_label(words)
        if n:
            if n == len(words):
                return []
            words[n].start = words[0].start  # Whisper gave the label part of the time of what was actually said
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
        """Only the frames with speech in the buffer (with their neighborhood): silence and noise between
        sentences confuse language detection."""
        n = min(len(self.flags), len(self.audio) // FRAME)
        if not n or not self.flags[:n].any():
            return self.audio
        keep = np.convolve(self.flags[:n].astype(np.int8), np.ones(5, np.int8), mode="same") > 0
        return self.audio[: n * FRAME].reshape(n, FRAME)[keep].reshape(-1)

    def _drop_undecided(self, t: float):
        """Drops the audio before t without a decided language: it wasn't recognized, so the stretch
        isn't left covered (it starts again at t)."""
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
