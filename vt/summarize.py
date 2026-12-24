"""Summary of a video: what it was about and all its important points, in Spanish.

It runs on CTranslate2, the same engine as Whisper and the translator (no new
dependencies), with a small language model. The model is chosen according to the hardware
(`recommend`) or in Settings › Summary; the numbers come from tools/lab/summary.py.

How it is assembled (own pieces):

1. The sentences are joined into lines with their minute («[12:34] …»).
2. The transcript is cut into chunks of ~1000 tokens of the model itself; from each chunk
   come its important points, each with the minute where it is said. There is no
   fixed number of points: a long video has more chunks and, therefore, more points.
3. With all the points the overview is written: what the video was about. If the points
   don't fit in one chunk (a video hours long), first each group is told in a paragraph and
   the overview comes from those paragraphs: that way no call to the model exceeds ~1000 tokens.

Chunks are measured in tokens and not in words: Portuguese uses more tokens per word, and
attention grows with the square of the length. With 1500 words in Portuguese the 4B reached
6.8 GB and overflowed the 8 GB GPU (356 s); with chunks of 1000 tokens, 6.3 GB and half the
time per chunk, with the same number of points.

The minute of each point is snapped to that of a real sentence in the chunk (a small model
may invent one). The summary is made from what is said in the original language: the
models understand it better than a translation, and write in Spanish.

The result is saved in the video's transcript (`summary`), with the model and the
date; it is redone only if asked.
"""

import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from . import i18n, langs
from .gpu import enable_cuda_dlls


@dataclass(frozen=True)
class Model:
    name: str        # for the interface
    family: str      # chat template: «qwen» or «gemma»
    repo: str        # Hugging Face (CTranslate2 int8)
    think: bool      # model with "thinking": it is asked to answer without thinking
    vram_mb: int     # measured peak on the GPU (tools/lab/summary.py)
    ram_mb: int      # measured peak on the CPU
    license: str


# from best to lightest; the peak on the GPU (and in RAM, on the CPU) measured with tools/lab/summary.py
MODELS: dict[str, Model] = {
    "qwen3-4b": Model("Qwen3 4B", "qwen", "jncraton/Qwen3-4B-Instruct-2507-ct2-int8", False, 6900, 5400, "Apache 2.0"),
    "qwen3-1.7b": Model("Qwen3 1.7B", "qwen", "jncraton/Qwen3-1.7B-ct2-int8", True, 3000, 2600, "Apache 2.0"),
    "qwen3-0.6b": Model("Qwen3 0.6B", "qwen", "jncraton/Qwen3-0.6B-ct2-int8", True, 1800, 1100, "Apache 2.0"),
}
ORDER = list(MODELS)
FILES = ["*.json", "*.bin"]

MARGIN_MB = 500      # on top of the measured peak of each model (what the system uses on the GPU)
LINE_S = 30           # sentences are joined into lines of up to ~30 s
CHUNK_TOKENS = 1000   # per chunk: with 1400 the 4B reached 6.9 GB and took twice as long; with 1000, 6.3 GB
MAX_POINT_TOKENS = 700
MAX_OVERVIEW_TOKENS = 500
MAX_PART_TOKENS = 300

_TIME = re.compile(r"^\s*(?:[-*•]\s*)?\[?(\d{1,2}):(\d{2})(?::(\d{2}))?\]?\s*[-–—:.)]?\s*(.+)$")


def recommend(hw: dict, limits: dict | None = None) -> str:
    """The best model that fits the hardware: on the GPU if its peak fits there (while summarizing
    it has the GPU to itself, `Resources.exclusive`); otherwise, the 1.7B on the CPU (43 min of video in
    11 min with 6 threads) and, only if that doesn't fit either, the lightest, which summarizes without detail."""
    limits = limits or {}
    gpu = hw.get("gpu") or {}
    vram = gpu.get("vram_total_mb") or 0
    if limits.get("vram_mb"):
        vram = min(vram, limits["vram_mb"]) if vram else 0
    ram = (hw.get("ram") or {}).get("total_mb") or 0
    if limits.get("ram_mb"):
        ram = min(ram, limits["ram_mb"]) if ram else limits["ram_mb"]
    for key in ORDER[:-1]:
        if vram and MODELS[key].vram_mb + MARGIN_MB <= vram:
            return key
    for key in ORDER[1:-1]:  # on the CPU, the 4B one is too slow
        if ram and MODELS[key].ram_mb * 3 <= ram:
            return key
    return ORDER[-1]


def stamp(t: float) -> str:
    t = int(t)
    return f"{t // 3600}:{t // 60 % 60:02}:{t % 60:02}" if t >= 3600 else f"{t // 60}:{t % 60:02}"


def lines(segments: list[dict]) -> list[tuple[float, str]]:
    """Sentences joined into lines of up to LINE_S seconds: (start, text)."""
    out: list[tuple[float, str]] = []
    start, buf = None, []
    for s in segments:
        text = (s.get("text") or "").strip()
        if not text:
            continue
        if start is not None and s["start"] - start >= LINE_S:
            out.append((start, " ".join(buf)))
            start, buf = None, []
        if start is None:
            start = s["start"]
        buf.append(text)
    if buf:
        out.append((start, " ".join(buf)))
    return out


_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")


def words(text: str) -> int:
    # without the tokenizer: ~1.4 tokens per word in English; Japanese has no spaces and each
    # kana, kanji or Korean syllable counts as ~1 token
    cjk = len(_CJK.findall(text))
    return round(len(text.split()) * 1.4) if not cjk else round(len(_CJK.sub(" ", text).split()) * 1.4 + cjk)


def chunks(ls: list[tuple[float, str]], limit: int = CHUNK_TOKENS, count=words) -> list[list[tuple[float, str]]]:
    """Lines in chunks of up to `limit` tokens (`count` counts them: the model's tokenizer)."""
    out, cur, n = [], [], 0
    for t, text in ls:
        w = count(text)
        if cur and n + w > limit:
            out.append(cur)
            cur, n = [], 0
        cur.append((t, text))
        n += w
    if cur:
        out.append(cur)
    # a very short last chunk is added to the previous one (not enough for points of its own)
    if len(out) > 1 and sum(count(x) for _, x in out[-1]) < limit // 4:
        out[-2].extend(out.pop())
    return out


def parse_points(text: str, chunk: list[tuple[float, str]]) -> list[dict]:
    """Lines «[mm:ss] point» → [{t, text}], with the minute snapped to a real line of the chunk."""
    starts = [t for t, _ in chunk]
    lo, hi = starts[0], starts[-1] + LINE_S
    out = []
    for raw in text.splitlines():
        m = _TIME.match(raw)
        if not m:
            continue
        a, b, c, body = m.groups()
        t = int(a) * 3600 + int(b) * 60 + int(c) if c else int(a) * 60 + int(b)
        body = body.strip().strip("*").strip()
        if len(body) < 8:
            continue
        # outside the chunk (an invented minute): after the end, the last line; before the
        # beginning, where the previous point of the list went (the list comes in order)
        if t > hi:
            t = starts[-1]
        elif t < lo - 5:
            t = out[-1]["t"] if out else lo
        t = max(s for s in starts if s <= max(t, lo))  # the line where it starts
        out.append({"t": round(t, 2), "text": body})
    # without exact duplicates and in order
    seen, uniq = set(), []
    for p in sorted(out, key=lambda p: p["t"]):
        k = p["text"].lower()
        if k not in seen:
            seen.add(k)
            uniq.append(p)
    return uniq


def _target() -> str:
    """How the app's language is named to the model (the requests are in English)."""
    return langs.PROMPT[langs.ui()]


_SYSTEM = "You are an assistant that summarizes videos. You always write in {language}, clearly and faithfully to what is said, without inventing anything."


def points_prompt(chunk: list[tuple[float, str]], lang: str, part: int, parts: int) -> tuple[str, str]:
    where = f" (part {part} of {parts})" if parts > 1 else ""
    body = "\n".join(f"[{stamp(t)}] {x}" for t, x in chunk)
    user = (f"This is the transcript of a video{where}, in {langs.name(lang, 'en')}. Each line starts with its minute.\n\n"
            f"{body}\n\n"
            f"Write in {_target()} the list of the important points covered in this fragment: all of them, "
            "without repeating and without filler. Don't translate or copy sentences: summarize in your own words "
            "what is said. Each point is one short sentence (30 words at most) that stands on its own. One point "
            "per line, in the format:\n"
            "[mm:ss] point\n"
            "where mm:ss is the minute where it starts. Reply only with the list.")
    return _SYSTEM.format(language=_target()), user


def part_prompt(items: list[str], part: int, parts: int) -> tuple[str, str]:
    body = "\n".join(f"- {x}" for x in items)
    user = (f"These are the important points of part {part} of {parts} of a video, in order:\n\n{body}\n\n"
            f"Write in {_target()} a single paragraph telling what this part covers, without lists or titles. "
            "Reply only with the paragraph.")
    return _SYSTEM.format(language=_target()), user


def overview_prompt(title: str, items: list[str], lang: str, parts: bool = False) -> tuple[str, str]:
    body = "\n".join(f"- {x}" for x in items)
    what = "what each part of the video covers" if parts else "the important points covered in the video"
    user = ((f"Video: \"{title}\"\n\n" if title else "") +
            f"These are {what}, in order:\n\n{body}\n\n"
            f"Write in {_target()} a summary of what the video was about: the topic, how it unfolds and what "
            "conclusions it reaches. One to three paragraphs depending on how much it covered, without lists, "
            "without titles and without starting with \"In this video\". Reply only with the summary.")
    return _SYSTEM.format(language=_target()), user


class Summarizer:
    """A model loaded on demand. `summarize()` makes the full summary of a video."""

    def __init__(self, key: str, device: str = "cuda", threads: int = 0):
        if key not in MODELS:
            key = ORDER[0]
        self.key = key
        self.model = MODELS[key]
        self.device = device
        self.threads = threads
        self._gen = None
        self._tok = None
        self._lock = threading.Lock()

    @property
    def loaded(self) -> bool:
        return self._gen is not None

    def model_dir(self, download: bool = True) -> Path | None:
        from huggingface_hub import snapshot_download
        try:
            return Path(snapshot_download(self.model.repo, allow_patterns=FILES, local_files_only=not download))
        except Exception:  # noqa: BLE001 — not downloaded: it isn't in the cache
            if download:
                raise
            return None

    def load(self):
        with self._lock:
            if self._gen is not None:
                return
            import ctranslate2
            from tokenizers import Tokenizer

            path = self.model_dir()
            if self.device == "cuda":
                enable_cuda_dlls()
            ct = "int8_float16" if self.device == "cuda" else "int8"
            kw = {"intra_threads": self.threads} if self.device == "cpu" and self.threads else {}
            self._gen = ctranslate2.Generator(str(path), device=self.device, compute_type=ct, **kw)
            self._tok = Tokenizer.from_file(str(path / "tokenizer.json"))

    def unload(self):
        with self._lock:
            self._gen = None
            self._tok = None

    # ------------------------------------------------------------ generation
    def _prompt(self, system: str, user: str) -> str:
        if self.model.family == "gemma":
            return f"<bos><start_of_turn>user\n{system}\n\n{user}<end_of_turn>\n<start_of_turn>model\n"
        p = f"<|im_start|>system\n{system}<|im_end|>\n<|im_start|>user\n{user}<|im_end|>\n<|im_start|>assistant\n"
        return p + ("<think>\n\n</think>\n\n" if self.model.think else "")

    def _end(self) -> list[str]:
        return ["<end_of_turn>", "<eos>"] if self.model.family == "gemma" else ["<|im_end|>", "<|endoftext|>"]

    def tokens(self, text: str) -> int:
        return len(self._tok.encode(text, add_special_tokens=False).ids) if self._tok else words(text)

    def generate(self, system: str, user: str, max_tokens: int) -> str:
        self.load()
        enc = self._tok.encode(self._prompt(system, user), add_special_tokens=False)
        r = self._gen.generate_batch([enc.tokens], max_length=max_tokens, sampling_topk=1,
                                     repetition_penalty=1.1, no_repeat_ngram_size=6,
                                     end_token=self._end(), include_prompt_in_result=False)
        text = self._tok.decode(r[0].sequences_ids[0], skip_special_tokens=True)
        return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()

    def summarize(self, segments: list[dict], lang: str, title: str = "", progress=None,
                  cancelled=lambda: False, run=None) -> dict | None:
        """{overview, points: [{t, text}], model, lang, created, seconds}. None if canceled.

        progress(done, total): progress by steps (one per chunk, one per group of points if there are
        many and one for the overview).
        run(fn): how each call to the model is run (the queue takes turns with the GPU)."""
        run = run or (lambda fn: fn())
        t0 = time.perf_counter()
        self.load()
        cs = chunks(lines(segments), count=self.tokens)
        if not cs:
            return {"overview": "", "points": [], "model": self.key, "lang": langs.ui(),
                    "created": time.time(), "seconds": 0.0, "empty": True}
        total = len(cs) + 1
        points: list[dict] = []
        for i, c in enumerate(cs):
            if cancelled():
                return None
            if progress:
                progress(i, total)
            system, user = points_prompt(c, lang, i + 1, len(cs))
            out = run(lambda: self.generate(system, user, MAX_POINT_TOKENS))
            points.extend(parse_points(out, c))
        # the overview: from all the points or, if they don't fit in one chunk, from one paragraph per group
        items = [p["text"] for p in points] or [x for c in cs for _, x in c[:3]]
        groups = [[x for _, x in g] for g in chunks([(0.0, x) for x in items], count=self.tokens)]
        total += len(groups) if len(groups) > 1 else 0
        if len(groups) > 1:
            items = []
            for i, g in enumerate(groups):
                if cancelled():
                    return None
                if progress:
                    progress(len(cs) + i, total)
                system, user = part_prompt(g, i + 1, len(groups))
                items.append(run(lambda: self.generate(system, user, MAX_PART_TOKENS)).strip())
        if cancelled():
            return None
        if progress:
            progress(total - 1, total)
        system, user = overview_prompt(title, items, lang, parts=len(groups) > 1)
        overview = run(lambda: self.generate(system, user, MAX_OVERVIEW_TOKENS))
        if progress:
            progress(total, total)
        return {"overview": overview.strip(), "points": points, "model": self.key, "lang": langs.ui(),
                "created": time.time(), "seconds": round(time.perf_counter() - t0, 1)}


def as_text(title: str, summary: dict) -> str:
    """The summary as text: title, what it was about and the points with their minute."""
    lang = summary.get("lang")
    out = [title, "", i18n.t("Summary", lang), "", (summary.get("overview") or "").strip(), ""]
    if summary.get("points"):
        out += [i18n.t("Key points", lang), ""] + [f"[{stamp(p['t'])}] {p['text']}" for p in summary["points"]] + [""]
    m = MODELS.get(summary.get("model", ""))
    if m:
        out.append(i18n.t("Made with {name} in Translay.", lang, name=m.name))
    return "\n".join(out) + "\n"
