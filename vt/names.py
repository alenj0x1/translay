"""Names in the video: people, companies, products and nicknames said out loud.

Whisper misspells a name it does not know ("Potato" for poteto, "PSAC" for pstack, "InSpace" for Latent Space), and
the final-pass review (vt/revise.py) can only fix it if it knows how it is spelled. The title and the channel are not
enough: the name is almost always elsewhere. The sources, from most to least reliable:

* the YouTube description, its tags and its chapters (saved at download time, vt/youtube.py);
* the library's glossary (vt/glossary.py), only the capitalized terms;
* the on-screen text (vt/screentext.py): captions with the speaker's name, slides. Only in the final pass
  (it is read in parallel with recognition) and filtered with the transcript, because OCR brings noise.

The summary (vt/summaries.py) is no use: it comes from the transcript and repeats the misheard names.

No model: rules on the shape of words (capital mid-sentence, inner capitals, digits, @) and Whisper's
vocabulary as a list of common words ("Adjunct Professor" is not a name that needs teaching; "Ousterhout" is).
Milliseconds per video. Measured in tools/lab/names.py.

They go only to the review, not to Whisper's prompt: there they corrected more (27 misspelled out of 117 instead of 41),
but Whisper wrote names nobody said ("Matt Pocock, Lauren Tan. So while I…", "LLM AlphaGo series" for "Llama series").
"""

from __future__ import annotations

import json
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path

from . import jsonio

# words capitalized mid-sentence that are not names
_STOP = {
    "i", "i'm", "i've", "i'd", "i'll", "the", "a", "an", "and", "or", "but", "of", "in", "on", "at", "to", "for",
    "with", "by", "from", "as", "is", "are", "was", "be", "this", "that", "these", "those", "it", "its", "we", "you",
    "he", "she", "they", "my", "our", "your", "his", "her", "their", "if", "so", "not", "no", "yes", "do", "how",
    "what", "why", "when", "where", "who", "which", "all", "new", "get", "follow", "watch", "subscribe", "join",
    "check", "visit", "read", "more", "about", "here", "now", "then", "also", "just", "into", "over", "after",
    "before", "chapters", "chapter", "timestamps", "links", "link", "episode", "part", "video", "videos", "podcast",
    "intro", "introduction", "outro", "conclusion", "summary", "q&a", "live", "talk", "talks", "lecture",
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "january", "february", "march",
    "april", "may", "june", "july", "august", "september", "october", "november", "december", "pdf", "faq", "tldr",
    "ok", "okay", "vs", "etc", "eg", "ie", "via", "per", "we're", "it's", "don't", "can't", "let's", "there", "one",
    "two", "three", "first", "second", "next", "last", "some", "many", "most", "every", "each", "any", "other",
}
# the email, with bounds: "\S+@\S+\." on a description full of "@" took minutes and froze the whole app
_URL = re.compile(r"(?:https?://|www\.)\S+|[^\s@]{1,64}@[^\s@]{1,255}\.\w+")
_TIME = re.compile(r"^\s*[•\-*]?\s*\(?\d{1,2}(?::\d{2}){1,2}\)?\s*[-–—:]?\s*")
_TOKEN = re.compile(r"@?[A-Za-z][\w'’.+-]*[\w+]|@?[A-Za-z]")
_CAMEL = re.compile(r"[a-z][A-Z]|[A-Z]{2}[a-z]")      # GraphBot, DeepMind, LLaMA
_DIGIT = re.compile(r"[A-Za-z]\d|\d[A-Za-z]")          # Word2vec, GPT4
_ACRONYM = re.compile(r"^[A-Z][A-Z0-9&]{1,5}$")       # LTAP, DBRX
_SHORT_ACRONYM = re.compile(r"^[A-Z]{1,3}s?$")         # AI, API, PRs, LLMs: Whisper spells them right
_BREAK = re.compile(r"[.!?:;•·|–—]|\s-\s")             # end of sentence (or of a list line)
_JOIN_BREAK = re.compile(r"[,()\"“”/&+\[\]]")          # cuts a multi-word name, not the sentence

REVISE_MAX = 30       # names in the review


@lru_cache(maxsize=1)
def common_words() -> frozenset[str]:
    """Common words: the ones Whisper's vocabulary has whole and in lowercase (~19 000 in English). A
    name made only of them ("Strange Loop", "Cursor") Whisper already writes; the others ("Zaharia", "Lakebase",
    "Clojure") are the ones it gets wrong. Read from the already downloaded model; without it, an empty set."""
    try:
        from huggingface_hub import try_to_load_from_cache

        from .asr import MODELS
    except ImportError:
        return frozenset()
    for repo in MODELS.values():
        for fname in ("vocabulary.json", "vocabulary.txt"):
            path = try_to_load_from_cache(repo, fname)
            if not isinstance(path, str):
                continue
            try:
                raw = Path(path).read_text(encoding="utf-8")
                toks = json.loads(raw) if fname.endswith(".json") else raw.splitlines()
            except (OSError, ValueError):
                continue
            return frozenset(t[1:] for t in toks if t.startswith("Ġ") and re.fullmatch(r"[a-z]{3,}", t[1:]))
    return frozenset()


def _shaped(tok: str) -> bool:
    """Shaped like a name on its own, wherever it is: inner capitals, digits, acronym, @user."""
    t = tok.lstrip("@")
    return tok.startswith("@") or bool(_CAMEL.search(t) or _DIGIT.search(t) or _ACRONYM.match(t))


def _clean(tok: str) -> str:
    t = tok.lstrip("@").replace("’", "'")
    t = re.sub(r"'s$", "", t)  # "Rich's" → Rich
    return t.rstrip(".'")


def plain(name: str, common: frozenset[str] | None = None) -> bool:
    """Made only of common words, with no name shape: Whisper already knows how to write it."""
    common = common_words() if common is None else common
    if not common:
        return False
    words = [w for w in re.split(r"[\s\-]+", name) if w and not _SHORT_ACRONYM.match(w)]
    if any(_shaped(w) for w in words):
        return False
    return all(len(w) < 3 or w.lower() in common or w.lower() in _STOP for w in words)


def _lower_words(texts: list[str]) -> set[str]:
    """Words that appear in lowercase: common words, not names."""
    out = set()
    for t in texts:
        out.update(re.findall(r"\b[a-z][a-z'-]+\b", _URL.sub(" ", t)))
    return out


def _title_line(line: str) -> bool:
    """A line with every word capitalized (a chapter, a heading), not a sentence."""
    if line.rstrip().endswith((".", "!", "?")):
        return False  # a sentence ("Afshine Amidi is an Adjunct Professor at Stanford University.")
    toks = [t for t in _TOKEN.findall(line) if t.lower() not in _STOP]
    return len(toks) >= 2 and sum(t[0].isupper() for t in toks) >= 0.8 * len(toks)


def from_prose(text: str, lower: set[str] | None = None) -> tuple[list[str], list[str]]:
    """Names in running text (description): capitalized words that do not start a sentence, joined if they come
    in a row ("Matei Zaharia", "Claude Code"), plus the name-shaped ones anywhere. A capitalized word at
    the start of a sentence only counts if another name follows ("Rich Hickey, the author…" yes, "Matei
    explains" no). Returns (names, title-like lines: chapters with their time, headings)."""
    lower = lower if lower is not None else _lower_words([text])
    out: list[str] = []
    titles: list[str] = []
    for raw in text.splitlines():
        line = _URL.sub(" ", raw)
        if _TIME.match(line) or _title_line(line):
            titles.append(_TIME.sub("", line).strip())
            continue
        line = line.strip()
        run: list[str] = []
        doubt = False
        start, last = True, 0

        def flush():
            nonlocal run, doubt
            if run and not (doubt and len(run) == 1):
                out.append(" ".join(run))
            run, doubt = [], False
        for m in _TOKEN.finditer(line):
            between = line[last:m.start()]
            last = m.end()
            if _BREAK.search(between):
                flush()
                start = True
            elif _JOIN_BREAK.search(between):
                flush()
            tok = m.group(0)
            w = _clean(tok)
            low = w.lower()
            if not w or low in _STOP:
                flush()
            elif tok.startswith("@"):  # @user: a separate name
                flush()
                out.append(w)
            elif _shaped(tok) or (w[0].isupper() and not start and low not in lower):
                run.append(w)
            elif w[0].isupper() and start and low not in lower:
                flush()
                run, doubt = [w], True
            else:
                flush()
            start = False
        flush()
    return out, titles


def from_titles(items: list[str], known: set[str]) -> list[str]:
    """Chapters and headings (they usually have every word capitalized): only what is shaped like a name, what
    is already a name in the description, or the capitalized words of a line written in lowercase ("Databricks vs
    Snowflake")."""
    out = []
    for it in items:
        it = _URL.sub(" ", it).strip()
        toks = _TOKEN.findall(it)
        rest = toks[1:]
        sentence_case = bool(rest) and sum(t[0].islower() for t in rest) >= len(rest) / 2
        for part in re.split(r"[,()\"“”/&+:;|–—\[\]]|\s-\s", it):
            run: list[str] = []
            for tok in _TOKEN.findall(part):
                w = _clean(tok)
                first = toks and tok == toks[0]
                ok = bool(w) and w.lower() not in _STOP and (
                    _shaped(tok) or w.lower() in known or (sentence_case and not first and w[:1].isupper()))
                if ok:
                    run.append(w)
                elif run:
                    out.append(" ".join(run))
                    run = []
            if run:
                out.append(" ".join(run))
    return out


_SCREEN_TOKEN = re.compile(r"^[A-Za-z][A-Za-z'-]*\d?[A-Za-z]*$")


def _fragment(word: str, pool: set[str]) -> bool:
    """A piece of another word (the OCR box cut it: "tabricks", "xceptions", "Univers") or the same one with one
    letter misread ("Googe", "Starford")."""
    from difflib import SequenceMatcher

    w = word.lower()
    if len(w) < 3:
        return True
    for p in pool:
        if p == w:
            continue
        if (word[0].islower() or word.isupper()) and len(p) > len(w) and p.endswith(w):
            return True  # cut off on the left: starts in lowercase ("tabricks", "RESS")
        if len(w) >= 5 and len(p) >= len(w) + 2 and p.startswith(w):
            return True  # cut off on the right
        if abs(len(p) - len(w)) <= 1 and len(w) >= 5 and SequenceMatcher(None, p, w).ratio() >= 0.85:
            return True
    return False


def _glued(word: str, common: frozenset[str]) -> bool:
    """Common words glued together by OCR ("LoginTry", "CodeAbout", "AllYou")."""
    parts = [p.lower() for p in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", word)]
    return len(parts) >= 2 and all(len(p) < 3 or p in common for p in parts)


def from_screen(screen: dict | None, transcript: str = "", common: frozenset[str] | None = None,
                known: set[str] | None = None) -> list[str]:
    """On-screen text: the short captions seen for a long time (the speaker's name, the product's) and
    the name-shaped words on slides seen several times. OCR brings noise, so we
    discard what appears in lowercase in the transcript (a common word: "Easy", "Demo", "trust"), pieces
    of words, glued words and what looks like code."""
    if not screen:
        return []
    common = common_words() if common is None else common
    lower = Counter(re.findall(r"\b[a-z][a-z'-]+\b", transcript))
    shown: Counter = Counter()
    seen: Counter = Counter()
    for it in screen.get("items") or []:
        if it.get("kind") != "text" or (it.get("conf") or 0) < 0.9:
            continue
        text = " ".join((it.get("text") or "").split())
        toks = [_clean(t) for t in _TOKEN.findall(text)]
        if 1 <= len(toks) <= 3 and len(text) <= 30:
            shown[" ".join(toks)] += float(it.get("end", 0)) - float(it.get("start", 0))
        for tok in _TOKEN.findall(text):
            if _CAMEL.search(tok) or _DIGIT.search(tok):
                seen[_clean(tok)] += 1
    from difflib import SequenceMatcher

    cands = [n for n, secs in shown.most_common() if secs >= 20] + [w for w, n in seen.most_common() if n >= 3]
    pool = set(common) | {k.lower() for k in known or ()} | {w.lower() for n in cands for w in n.split()}
    out: list[str] = []
    for name in dict.fromkeys(cands):
        if any(o.lower() != name.lower() and SequenceMatcher(None, o.lower(), name.lower()).ratio() >= 0.85
               for o in out + list(known or ())):
            continue  # the same caption misread ("Lauren Tar" next to Lauren Tan, which is seen more)
        words = name.split()
        if len(name) < 3 or len(name) > 24 or (len(words) == 1 and len(name) > 16) or any(not _SCREEN_TOKEN.match(w) or (w[0].islower() and "-" in w)
                                                   or (w.isupper() and len(w) > 6) for w in words):
            continue  # code, paths, keyboard shortcuts, glued lines
        if len(words) > 1 and not all(w[0].isupper() or w.lower() in _STOP for w in words):
            continue  # a phrase from the slide, not a name
        if any(lower[w.lower()] >= 2 or w.lower() in _STOP or _glued(w, common) or
               _fragment(w, pool - {w.lower()}) for w in words if len(w) > 1):
            continue
        out.append(name)
    return out


def gather(meta: dict | None = None, glossary=None, screen: dict | None = None, transcript: str = "",
           common: frozenset[str] | None = None) -> list[str]:
    """Names in the video, the ones Whisper does not know and the most repeated first. `meta`: the YouTube file
    (`youtube/<id>.json`: description, tags, chapters, channel)."""
    meta = meta or {}
    common = common_words() if common is None else common
    score: Counter = Counter()
    first: dict[str, str] = {}
    weak: set[str] = set()  # from on-screen text: only if it is not a common word

    def add(found, w, strict=False):
        for n in found:
            n = n.strip(" -–—,.:;!?\"'()[]")
            if len(n) < 2 or len(n) > 40 or n.lower() in _STOP or _SHORT_ACRONYM.match(n) or n.isdigit():
                continue
            if strict and plain(n, common):
                continue
            key = n.lower()
            first.setdefault(key, n)
            score[key] += w
            if strict:
                weak.add(key)

    desc = meta.get("description") or ""
    prose, title_lines = from_prose(desc, _lower_words([desc]))
    add(prose, 2)
    known = {n.lower() for n in prose} | {w.lower() for n in prose for w in n.split()}
    chapters = [c.get("title", "") if isinstance(c, dict) else str(c) for c in meta.get("chapters") or []]
    add(from_titles(chapters + title_lines, known), 1, strict=True)
    # tags: the capitalized ones (lowercase ones are topics: "programming languages")
    add([t for t in meta.get("tags") or [] if any(ch.isupper() for ch in t) and len(t.split()) <= 3], 2, strict=True)
    if meta.get("channel"):
        add([meta["channel"]], 3)
    if glossary is not None:
        entries = getattr(glossary, "entries", glossary) or []
        add([e["src"] for e in entries if any(ch.isupper() for ch in e["src"])], 1)
    add(from_screen(screen, transcript, common, set(score)), 1, strict=True)
    # one wholly contained in another with at least as many points is redundant ("Matei" with "Matei Zaharia")
    keys = [k for k in score if not any(k != o and re.search(rf"\b{re.escape(k)}\b", o) and score[o] >= score[k]
                                        for o in score)]
    keys.sort(key=lambda k: (plain(first[k], common), -score[k], -len(k)))
    return [first[k] for k in keys]


def load_meta(root: Path | None, vid: str) -> dict:
    """The video's YouTube file (`<library>/youtube/<id>.json`), or {}."""
    if not root or not vid.startswith("yt_"):
        return {}
    try:
        return jsonio.parse((Path(root) / f"{vid[3:]}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def video_names(vault, vid: str, transcript: str = "") -> list[str]:
    """The names for the final-pass review, up to REVISE_MAX. [] if there are none or if something fails."""
    if not vault:
        return []
    try:
        screen = None
        f = vault.root / "transcripts" / f"{vid}.screen.json"
        if f.exists():
            screen = jsonio.parse(f.read_text(encoding="utf-8"))
        return gather(load_meta(vault.root / "youtube", vid), vault.glossary, screen, transcript)[:REVISE_MAX]
    except Exception:  # noqa: BLE001
        return []
