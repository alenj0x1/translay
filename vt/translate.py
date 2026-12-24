"""Translation stage, from a source language to the target one (`vt/langs.py`).

All translators share the `translate(text, context) -> str` interface
and run on CTranslate2 (same GPU as Whisper). Each translator serves a pair
(source → target). Supported families:

* Marian / Opus-MT (Helsinki-NLP): small and very fast. Single-pair (`en-es`) or
  multilingual with a target tag at the start (`>>spa<<`).
* MADLAD-400 (Google, T5): multilingual, target prefix (`<2es>`).
"""

import threading
from pathlib import Path
from typing import Protocol

from . import i18n, langs, modelusage
from .gpu import enable_cuda_dlls
from .glossary import Glossary
from .textproc import match_shape, polish, preedit, split_sentences

ANY = None  # pairs: any source and target from the language registry
_ITC = ("es", "pt", "fr", "it", "ca", "ro", "gl")  # Romance languages of Opus-MT itc-itc

# name → (family, repo, precision, pairs). The precision was chosen by measuring with
# tools/eval_translation.py: quantizing Opus-big to int8 makes the translation worse.
# repo «opus:…» is an official OPUS-MT release that is converted here (vt/opusmt.py);
# it can also be a local folder with a CTranslate2 model.
MODELS = {
    "opus-base": ("marian", "michaelfeil/ct2fast-opus-mt-en-es", "float16", {("en", "es")}),
    "opus-big": ("marian", "ooeoeo/opus-mt-tc-big-en-es-ct2-float16", "float16", {("en", "es")}),
    "opus-itc": ("marian", "opus:itc-itc", "float16", {(a, b) for a in _ITC for b in _ITC if a != b}),
    "opus-big-en-pt": ("marian", "ooeoeo/opus-mt-tc-big-en-pt-ct2-float16", "float16", {("en", "pt")}),
    "opus-roa-en": ("marian", "opus:roa-eng", "float16", {(a, "en") for a in _ITC}),
    "madlad-3b": ("madlad", "Nextcloud-AI/madlad400-3b-mt-ct2-int8", "int8_float16", ANY),
}

# translator for each (source, target) pair, per tools/lab/langs_mt.py:
# «big» for the quality profiles, «base» for the light ones. A language without a route uses
# FALLBACK, which translates any pair.
ROUTES = {
    ("en", "es"): {"big": "opus-big", "base": "opus-base"},
    ("pt", "es"): {"big": "opus-itc", "base": "opus-itc"},  # chrF 54.3, like MADLAD-3B (54.5) and 10× faster
    ("es", "pt"): {"big": "opus-itc", "base": "opus-itc"},
    ("en", "pt"): {"big": "opus-big-en-pt", "base": "opus-big-en-pt"},
    ("es", "en"): {"big": "opus-roa-en", "base": "opus-roa-en"},
    ("pt", "en"): {"big": "opus-roa-en", "base": "opus-roa-en"},
    ("it", "es"): {"big": "opus-itc", "base": "opus-itc"},
    ("it", "pt"): {"big": "opus-itc", "base": "opus-itc"},
    ("it", "en"): {"big": "opus-roa-en", "base": "opus-roa-en"},
    # Japanese and Korean: MADLAD-400 3B beats by 8-10 chrF all Opus-MT measured (the multilingual
    # tc-bible mul-spa doesn't translate Korean: it returns it in Korean)
    ("ja", "es"): {"big": "madlad-3b", "base": "madlad-3b"},
    ("ja", "pt"): {"big": "madlad-3b", "base": "madlad-3b"},
    ("ja", "en"): {"big": "madlad-3b", "base": "madlad-3b"},
    ("ko", "es"): {"big": "madlad-3b", "base": "madlad-3b"},
    ("ko", "pt"): {"big": "madlad-3b", "base": "madlad-3b"},
    ("ko", "en"): {"big": "madlad-3b", "base": "madlad-3b"},
}
FALLBACK = "madlad-3b"  # Apache-2.0


_FILES = ["*.json", "*.bin", "*.spm", "*.model", "*.txt"]  # what CTranslate2 uses from each repo


def model_dir(repo: str, download: bool = True) -> Path | None:
    """Model folder: an OPUS-MT release converted here («opus:…»), a local folder or a
    Hugging Face repo. download=False only checks whether it is already there (None if missing)."""
    if repo.startswith("opus:"):
        from .opusmt import ensure, models_dir
        if download:
            return ensure(repo[5:])
        path = models_dir() / f"opus-{repo[5:]}"
        return path if (path / "model.bin").exists() else None
    if Path(repo).is_dir():
        return Path(repo)
    from huggingface_hub import snapshot_download
    try:
        return Path(snapshot_download(repo, allow_patterns=_FILES, local_files_only=not download))
    except Exception:  # noqa: BLE001 — not downloaded: it isn't in the cache
        if download:
            raise
        return None


def supports(model: str, src: str, tgt: str) -> bool:
    # a repo that isn't in MODELS (--translator) is taken as Marian English → Spanish; a
    # local folder (labs) may be of any pair
    if model not in MODELS and Path(model).is_dir():
        return True
    pairs = MODELS[model][3] if model in MODELS else {("en", langs.target())}
    return pairs is ANY or (src, tgt) in pairs


def route(src: str, tier: str = "big", tgt: str | None = None) -> str:
    """Translator for a language pair (target: the one chosen in Settings)."""
    tgt = tgt or langs.target()
    name = ROUTES.get((src, tgt), {}).get(tier) or FALLBACK
    return name if supports(name, src, tgt) else FALLBACK


class Translator(Protocol):
    name: str

    def translate(self, text: str, context: str = "") -> str | None: ...


class NullTranslator:
    name = "none"

    def load(self):
        pass

    def unload(self):
        pass

    def translate(self, text: str, context: str = "", glossary=None) -> str | None:
        return None

    def translate_many(self, texts: list[str], glossary=None) -> list[str | None]:
        return [None] * len(texts)


class CT2Translator:
    """Seq2seq translator on CTranslate2."""

    def __init__(self, model: str = "opus-big", device: str = "cuda",
                 compute_type: str | None = None, beam_size: int = 4, src: str = "en", tgt: str | None = None):
        enable_cuda_dlls()
        import ctranslate2

        family, repo, default_ct, _ = MODELS.get(model, ("marian", model, "float16", ANY))
        if not supports(model, src, tgt):
            raise ValueError(i18n.t("the {model} translator doesn't translate {pair}", model=model, pair=f"{src}→{tgt}"))
        compute_type = compute_type or default_ct
        self.name = model
        self.repo = repo
        self.family = family
        self.beam_size = beam_size
        self.src, self.tgt = langs.get(src), langs.get(tgt or langs.target())
        path = model_dir(repo)
        self.model = ctranslate2.Translator(str(path), device=device, compute_type=compute_type)
        self._lock = threading.Lock()

        if family == "marian":
            import sentencepiece as spm
            self._src = spm.SentencePieceProcessor(model_file=str(path / "source.spm"))
            self._tgt = spm.SentencePieceProcessor(model_file=str(path / "target.spm"))
            # multilingual: the sentence starts with the target tag (>>spa<<)
            vocab = path / "shared_vocabulary.json"
            self._vocab = vocab.read_text(encoding="utf-8") if vocab.exists() else ""
            self.set_pair(src, self.tgt.code)
        elif family == "madlad":
            import sentencepiece as spm
            self._src = self._tgt = spm.SentencePieceProcessor(model_file=str(path / "spiece.model"))
        else:
            raise ValueError(f"unknown family: {family}")

    def set_pair(self, src: str, tgt: str):
        """Same model, another pair (opus-itc translates pt→es and es→pt): text rules and
        target tag of the multilingual Marians."""
        self.src, self.tgt = langs.get(src), langs.get(tgt)
        if self.family == "marian":
            tag = f">>{self.tgt.iso3}<<"
            self._tag = [tag] if f'"{tag}"' in self._vocab else []

    # idle: the weights move to RAM and come back in ~1 s (see vt/resources.py)
    def load(self):
        if not self.model.model_is_loaded:
            self.model.load_model()

    def unload(self):
        if self.model.model_is_loaded:
            self.model.unload_model(to_cpu=True)

    # ----------------------------------------------------------- tokenization
    def _encode(self, text: str) -> list[str]:
        if self.family == "marian":
            return self._tag + self._src.encode(text, out_type=str) + ["</s>"]
        return self._src.encode(f"<2{self.tgt.code}> " + text, out_type=str) + ["</s>"]  # madlad

    def _decode(self, tokens: list[str]) -> str:
        return self._tgt.decode(tokens)

    # ------------------------------------------------------------- translation
    def translate_batch(self, texts: list[str]) -> list[str]:
        if not texts:
            return []
        src = [self._encode(t) for t in texts]
        with self._lock:
            res = self.model.translate_batch(
                src, beam_size=self.beam_size,
                max_decoding_length=256, repetition_penalty=1.1, no_repeat_ngram_size=4,
            )
        return [self._decode(r.hypotheses[0]) for r in res]

    def score(self, sources: list[str], targets: list[str]) -> list[float] | None:
        """How likely the model finds each translation for its original (mean log-probability per token):
        the higher, the more faithful. vt/fit.py uses it to choose, among shorter versions, the one that keeps the
        meaning."""
        if not sources:
            return None
        src = [self._encode(s) for s in sources]
        tgt = [self._tgt.encode(t, out_type=str) for t in targets]
        with self._lock:
            res = self.model.score_batch(src, tgt)
        return [round(sum(r.log_probs) / max(1, len(r.log_probs)), 4) for r in res]

    def translate_many(self, texts: list[str], batch: int = 24, glossary=None) -> list[str | None]:
        """Translates several sentences; each one is split into clauses and reassembled."""
        modelusage.mark(self.repo)
        sents, owner = [], []
        for i, t in enumerate(texts):
            for s in split_sentences(t or "", self.src.code):
                sents.append(s)
                owner.append(i)
        # own glossary (vt/glossary.py): terms pass through as intact placeholders
        # that of the video's library (each library has its own)
        gl = glossary if glossary is not None else getattr(self, "glossary", None)
        guarded = [gl.protect(preedit(s, self.src.code)) if gl else (preedit(s, self.src.code), []) for s in sents]
        outs: list[str] = []
        for k in range(0, len(sents), batch):
            outs += self.translate_batch([g[0] for g in guarded[k:k + batch]])
        pieces: list[list[str]] = [[] for _ in texts]
        for i, s, es, (_, repl) in zip(owner, sents, outs, guarded):
            pieces[i].append(match_shape(s, polish(Glossary.restore(es, repl), self.tgt.code)))
        return [" ".join(p) if p else None for p in pieces]

    def translate(self, text: str, context: str = "", glossary=None) -> str | None:
        return self.translate_many([text], glossary=glossary)[0]


def load_translator(name: str, device: str = "cuda", compute_type: str | None = None,
                    src: str = "en", tgt: str | None = None) -> Translator:
    """compute_type: None = the model's; on CPU, int8 (float16 doesn't run on CPU)."""
    if name in ("", "none"):
        return NullTranslator()
    if device == "cpu" and compute_type in (None, "float16", "int8_float16"):
        compute_type = "int8"
    return CT2Translator(name, device=device, compute_type=compute_type, src=src, tgt=tgt)


class Translators:
    """One translator per source language, created the first time it is needed.

    Only one occupies the GPU at a time: when switching to another language, the previous one goes to RAM
    (back in ~1 s), so the memory measured in the profiles doesn't grow with the languages.
    `load`/`unload` are those of vt/resources.py (idle). Used from the GPU thread.

    tier: «big» or «base» (from ROUTES). force: one model for all the languages it translates
    (--translator); «none» doesn't translate.
    """

    def __init__(self, tier: str = "big", device: str = "cuda", compute_type: str | None = None,
                 force: str | None = None, tgt: str | None = None):
        self.tier, self.device, self.compute_type, self.force, self._tgt = tier, device, compute_type, force, tgt
        self._by_lang: dict[str, Translator] = {}
        self._active: str | None = None
        self._ready: set[str] = set()  # models already downloaded
        self._lock = threading.RLock()
        self._sleeping = False

    @property
    def tgt(self) -> str:
        """Target: the one fixed on creation or, if none, the one chosen in Settings at this moment."""
        return self._tgt or langs.target()

    @property
    def first(self) -> str:
        """The language whose translator is prepared at startup: English or, when translating to it, the next one.
        A language into itself would take FALLBACK, 3 GB that nobody uses."""
        return next(src for src in langs.SOURCES if src != self.tgt)

    @property
    def name(self) -> str:
        """The one prepared at startup (compatibility: server status and information)."""
        return self.name_for(self.first)

    def name_for(self, src: str) -> str:
        if self.force == "none":
            return "none"
        if self.force and supports(self.force, src, self.tgt):
            return self.force
        return route(src, self.tier, self.tgt)

    def prepare(self, src: str):
        """Downloads (or converts) a language's translator, if missing. Off the GPU
        thread: downloading ~0.8-1.4 GB can't slow down the recognition or voice of another video."""
        name = self.name_for(src)
        if name in self._ready or name == "none" or name not in MODELS:
            return
        model_dir(MODELS[name][1])
        self._ready.add(name)

    def ready(self, src: str) -> bool:
        """Is this language's translator downloaded? (without downloading anything)"""
        name = self.name_for(src)
        if name in self._ready or name in self._by_lang or name == "none" or name not in MODELS:
            return True
        if model_dir(MODELS[name][1], download=False) is None:
            return False
        self._ready.add(name)
        return True

    def get(self, src: str) -> Translator:
        with self._lock:
            name = self.name_for(src)
            t = self._by_lang.get(name)
            if t is None:
                # models that serve several languages are shared (opus-itc, madlad)
                t = load_translator(name, self.device, self.compute_type, src=src, tgt=self.tgt)
                self._by_lang[name] = t
                self._ready.add(name)
            if isinstance(t, CT2Translator):
                t.set_pair(src, self.tgt)  # same model, another pair
            if self._active != name:
                if self._active in self._by_lang:
                    self._by_lang[self._active].unload()
                if not self._sleeping:
                    t.load()
                self._active = name
            return t

    def translate(self, text: str, context: str = "", glossary=None, src: str = "en") -> str | None:
        return self.get(src).translate(text, context, glossary=glossary)

    def translate_many(self, texts: list[str], glossary=None, src: str = "en") -> list[str | None]:
        return self.get(src).translate_many(texts, glossary=glossary)

    def score(self, sources: list[str], targets: list[str], src: str = "en") -> list[float] | None:
        t = self.get(src)
        return t.score(sources, targets) if hasattr(t, "score") else None

    def load(self):
        with self._lock:
            self._sleeping = False
            if self._active in self._by_lang:
                self._by_lang[self._active].load()

    def unload(self):
        with self._lock:
            self._sleeping = True
            for t in self._by_lang.values():
                t.unload()
