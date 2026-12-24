"""The agent of each video: chatting with everything known about it (what is said and what is seen).

  context(...)        what the model reads about the video: all of it if it fits in its token budget; if not
                      (small computers), the summary, the stretch where the person is and the fragments most
                      similar to the question (our own word search, over the translation and the original)
  messages(...)       the conversation for the model: instructions (with the tone and name the person
                      chooses), the context first (reused between questions: server cache) and at the
                      end the position and the question
  suggestions(...)    suggested questions based on the video (no model: from what it contains)
  stamps(text)        the [m:ss] marks of an answer, to turn them into links to that moment

Times are written as [m:ss] (vt/videocontext.py) and the model cites them the same way.
"""

from __future__ import annotations

import math
import re
from collections import Counter

from . import i18n, langs
from .videocontext import elements, markdown, stamp

CHARS_PER_TOKEN = 3.6     # Spanish and English with the tokenizers of these models (measured in the lab)
CHUNK_S = 45.0            # fragments for the search
DEFAULT_NAME = "Translay"

# in English (models follow instructions better that way) with the order to reply in the app's language;
# measured with tools/lab/lang_adherence.py
SYSTEM = """You are {name}, the assistant for one video inside Translay. You answer questions about THIS video using only the material below (timestamped transcript, translation, text shown on screen, the summary and the person's notes).

Rules:
- Always answer in {language}, whatever the language of the video or of the question; clear and direct, in your own words (don't copy the transcript).
- Every fact taken from the video carries its moment in square brackets, as in the material. Example: "He uses a coffee subscription as an example [1:04] and offers a 30-day trial [1:22]."
- If the video doesn't say it, answer that the video doesn't mention it; never invent facts, names or times.
- Code, commands and links stay exactly as written, in code blocks when it fits.
- If the person asks what's left, tell them what comes after the point they're at, with its moments.{tone}"""

_WORD = re.compile(r"[^\W_]+", re.U)
_STOP = set("""a al algo como con cual cuando de del donde el ella en es esa ese eso esta este esto fue ha hay la las
le lo los me mi muy no o para pero por que qué se ser si sin sobre su sus te tu un una uno y ya the a an and are as at be
by for from has have in is it its of on or that the this to was were what when where which who why will with you your
video dice explica habla qué cómo cuál cuándo dónde quién""".split())


def tokens_estimate(text: str) -> int:
    return int(len(text) / CHARS_PER_TOKEN) + 1


def _terms(text: str) -> list[str]:
    out = []
    for w in _WORD.findall(text.lower()):
        if w in _STOP or len(w) < 3:
            continue
        out.append(w[:6])  # short root: «configuración» and «configurar» match
    return out


def chunks(tr, screen: dict | None = None, size: float = CHUNK_S) -> list[dict]:
    """Fragments of ~45 s: [{start, end, text}] with the original, the translation and the on-screen text
    of that stretch."""
    segs = sorted(tr.segments, key=lambda s: s["start"])
    els = elements(screen)
    out, cur = [], None
    for s in segs:
        if cur is None or s["start"] - cur["start"] >= size:
            cur = {"start": s["start"], "end": s["end"], "lines": []}
            out.append(cur)
        cur["end"] = s["end"]
        line = f"[{stamp(s['start'])}] {s.get('text', '').strip()}"
        if tr.translates and s.get("translation"):
            line += f"\n  → {s['translation'].strip()}"
        cur["lines"].append(line)
    for e in els:
        c = next((c for c in out if c["start"] <= e["start"] <= c["end"] + size), None)
        if c:
            c["lines"].append(f"[{stamp(e['start'])}] (on screen) {e['text']}")
    for c in out:
        c["text"] = "\n".join(c["lines"])
    return out


def search(parts: list[dict], query: str, k: int = 8) -> list[dict]:
    """BM25 over the fragments (original + translation): the k most similar to the question."""
    q = _terms(query)
    if not q or not parts:
        return []
    docs = [Counter(_terms(p["text"])) for p in parts]
    n = len(docs)
    avg = sum(sum(d.values()) for d in docs) / n
    df = Counter(t for d in docs for t in set(d))
    scores = []
    for i, d in enumerate(docs):
        L = sum(d.values()) or 1
        s = 0.0
        for t in set(q):
            if t in d:
                idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
                s += idf * d[t] * 2.2 / (d[t] + 1.2 * (0.25 + 0.75 * L / avg))
        scores.append((s, i))
    best = [i for s, i in sorted(scores, reverse=True)[:k] if s > 0]
    return [parts[i] for i in sorted(best)]


def context(info: dict, tr, screen: dict | None, question: str = "", position: float | None = None,
            budget: int = 6000) -> tuple[str, str]:
    """(text, mode): "full" if the whole video fits in `budget` tokens; if not, "fragments"."""
    full = markdown(info, tr, screen, None)
    if tokens_estimate(full) <= budget:
        return full, "full"
    parts = chunks(tr, screen)
    head = [f"# {info.get('title') or tr.data.get('name') or ''}".strip()]
    if info.get("duration"):
        head.append(f"Duration: {stamp(info['duration'])}")
    summary = tr.data.get("summary")
    if summary:
        head += ["", "## Summary", summary.get("overview", "").strip()]
        head += [f"- [{stamp(p.get('t', 0))}] {p.get('text', '').strip()}" for p in summary.get("points", [])]
    text = "\n".join(head)
    left = budget - tokens_estimate(text) - 50
    chosen: list[dict] = []
    near = [p for p in parts if position is not None and p["start"] - 60 <= position <= p["end"] + 30]
    q = set(_terms(question))
    for p in near + search(parts, question, k=12):
        if p in chosen:
            continue
        cost = tokens_estimate(p["text"])
        if cost > left:
            # it doesn't fit whole (computers with little memory): its lines most similar to the question
            lines = sorted(p["lines"], key=lambda ln: -len(q & set(_terms(ln))))
            keep = []
            for ln in lines:
                c = tokens_estimate(ln)
                if c <= left and (q & set(_terms(ln)) or not keep):
                    keep.append(ln)
                    left -= c
            if keep:
                chosen.append({"start": p["start"], "text": "\n".join(ln for ln in p["lines"] if ln in keep)})
            continue
        chosen.append(p)
        left -= cost
    chosen.sort(key=lambda p: p["start"])
    body = "\n\n".join(p["text"] for p in chosen)
    return (f"{text}\n\n## Related parts of the video (not the full transcript)\n\n{body}\n",
            "fragments")


def messages(info: dict, tr, screen: dict | None, question: str, history: list[dict] | None = None,
             position: float | None = None, budget: int = 6000, name: str = "", tone: str = "",
             lang: str | None = None) -> tuple[list, str]:
    """Messages for the model. The context goes first and without the position (so the server reuses what
    was already processed between questions); the position and the question, at the end. lang: language of
    the answer (by default, the app's)."""
    ctx, mode = context(info, tr, screen, question + " " + " ".join(h["content"] for h in (history or [])[-2:]),
                        position, budget)
    tone = tone.strip()
    system = SYSTEM.format(name=name.strip() or DEFAULT_NAME, language=langs.PROMPT[lang or langs.ui()],
                           tone=f"\n\nHow to answer (the person asked for this): {tone}" if tone else "")
    msgs = [{"role": "system", "content": f"{system}\n\n---\n\n{ctx}"}]
    msgs += [{"role": h["role"], "content": h["content"]} for h in (history or [])[-6:]]
    # no square brackets: with them the model copied it at the start of the answer as if it were a citation
    where = f"(The person is at minute {stamp(position)} of the video.)\n" if position is not None else ""
    # the language, also at the end: small models follow the question's language more than the instructions'
    # (tools/lab/lang_adherence.py: asking for English with the question in Spanish, 0 of 5 without this reminder)
    msgs.append({"role": "user", "content": f"{where}{question}\n\n(Answer in {langs.PROMPT[lang or langs.ui()]}.)"})
    return msgs, mode


_THINK = re.compile(r"<think>.*?</think>\s*", re.S)


def clean(text: str) -> str:
    """The answer without the hidden reasoning that some models write (<think>…</think>)."""
    return _THINK.sub("", text).strip()


_SENT = re.compile(r"[^.!?\n]+[.!?]*", re.U)


def cite(answer: str, tr, screen: dict | None = None, min_score: float = 4.0) -> str:
    """Our own citations: each sentence of the answer that doesn't carry its moment gets the [m:ss] of the
    stretch of the video most similar to it (word search over the translation and the original).
    This way even a small model cites well, though it almost never writes the times on its own. A sentence
    that resembles nothing in the video (a greeting, a conclusion of its own) stays uncited."""
    segs = sorted(tr.segments, key=lambda s: s["start"])
    if not segs or not answer.strip():
        return answer
    # units of two consecutive sentences: an idea often crosses a sentence boundary
    units = [{"start": a["start"], "pair": (a, b), "text": f"{a.get('text', '')} {a.get('translation') or ''} "
                                                          f"{b.get('text', '')} {b.get('translation') or ''}"}
             for a, b in zip(segs, segs[1:] + segs[-1:])]
    for e in elements(screen):
        units.append({"start": e["start"], "text": e["text"] + " " + (e.get("translation") or "")})
    docs = [Counter(_terms(u["text"])) for u in units]
    n = len(docs)
    avg = sum(sum(d.values()) for d in docs) / n or 1
    df = Counter(t for d in docs for t in set(d))
    out, in_code = [], False
    for line in answer.split("\n"):
        if line.strip().startswith("```"):
            in_code = not in_code
        if in_code or line.strip().startswith("```") or _STAMP.search(line):
            out.append(line)
            continue
        pieces = []
        for m in _SENT.finditer(line):
            s = m.group(0)
            q = set(_terms(s))
            if len(q) < 3:
                pieces.append(s)
                continue
            def score(d):
                L = sum(d.values()) or 1
                return sum(math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5)) * d[t] * 2.2 / (d[t] + 1.2 * (0.25 + 0.75 * L / avg))
                           for t in q if t in d)
            best, at, win = 0.0, None, None
            for d, u in zip(docs, units):
                sc = score(d)
                if sc > best:
                    best, at, win = sc, u["start"], u
            if win and win.get("pair"):  # of the pair, the most similar sentence (what was said may be in the second one)
                a, b = win["pair"]
                sa, sb = (score(Counter(_terms(f"{x.get('text', '')} {x.get('translation') or ''}"))) for x in (a, b))
                at = b["start"] if sb > sa else a["start"]
            if at is not None and best >= min_score:
                end = len(s.rstrip()) - len(s.rstrip().rstrip(".!?"))
                core = s.rstrip()[:len(s.rstrip()) - end] if end else s.rstrip()
                s = f"{core} [{stamp(at)}]{s.rstrip()[len(core):]}{s[len(s.rstrip()):]}"
            pieces.append(s)
        out.append("".join(pieces) if pieces else line)
    return "\n".join(out)


_STAMP = re.compile(r"\[(\d{1,2}):(\d{2})(?::(\d{2}))?\]")


def stamps(text: str) -> list[float]:
    out = []
    for m in _STAMP.finditer(text):
        a, b, c = m.groups()
        out.append(int(a) * 3600 + int(b) * 60 + int(c) if c else int(a) * 60 + int(b))
    return out


def suggestions(info: dict, tr, screen: dict | None, position: float | None = None, n: int = 4) -> list[dict]:
    """Suggestions based on what the video has (no model: instant): [{q, action?}]. «summary» requests
    the app's summary (vt/summaries.py), with its points and minutes."""
    els = elements(screen)
    kinds = Counter(e["kind"] for e in els)
    dur = float(info.get("duration") or 0)
    out = []
    lead = []
    if not tr.data.get("summary") and tr.segments:
        lead.append({"q": i18n.t("Generate the video summary"), "action": "summary"})
    if position and dur and 0.1 < position / dur < 0.9:
        out.append(i18n.t("What do I still have left to watch from here?"))
    if kinds["command"]:
        out.append(i18n.t("Which commands are used and what does each one do?"))
    if kinds["code"]:
        e = next(e for e in els if e["kind"] == "code")
        out.append(i18n.t("Explain the code shown at [{time}]", time=stamp(e["start"])))
    if kinds["link"]:
        out.append(i18n.t("Which links or resources does the video mention?"))
    speakers = {s.get("speaker") for s in tr.segments if s.get("speaker") is not None}
    if len(speakers) > 1:
        out.append(i18n.t("What does each speaker think?"))
    out += [i18n.t("What are the main ideas?"), i18n.t("Give me 3 questions to review what I watched"),
            i18n.t("Which technical terms are used and what do they mean?")]
    seen, final = set(), []
    for q in out:
        if q not in seen:
            seen.add(q)
            final.append({"q": q})
    return (lead + final)[:n]


# ------------------------------------------------------------------ short description (under the title)
DESCRIBE_CHARS = 6000  # what the small model reads: the beginning and stretches spread across the whole video


# words that give a short text's language away (the ones the three languages share don't count)
_GIVEAWAY = {
    "en": {"the", "and", "of", "to", "is", "in", "how", "with", "for", "its", "an", "on", "that", "from", "about"},
    "es": {"el", "los", "las", "y", "del", "en", "con", "una", "un", "cómo", "su", "sus", "es", "al", "sobre", "más"},  # language-guard: ok
    "pt": {"o", "os", "as", "e", "do", "da", "dos", "das", "em", "no", "na", "com", "uma", "um", "são", "ao", "não"},  # language-guard: ok
}


def language_of(text: str) -> str:
    """The language of a short text the agent wrote (en, es or pt), or "" when it can't be told."""
    words = re.findall(r"[^\W\d_]+", text.lower())
    hits = sorted(((sum(w in g for w in words), code) for code, g in _GIVEAWAY.items()), reverse=True)
    return hits[0][1] if hits[0][0] > hits[1][0] else ""


def describe_messages(info: dict, tr, lang: str | None = None) -> list[dict]:
    """The request for the short description: one or two sentences saying what the video is about, in the
    app's language (or `lang`)."""
    lines = [(s.get("translation") or s.get("text") or "").strip() for s in tr.segments]
    lines = [x for x in lines if x]
    body = " ".join(lines)
    if len(body) > DESCRIBE_CHARS:  # half from the beginning (what it is about) and half spread out (where it is heading)
        head, rest, picked = [], [], 0
        for x in lines:
            if picked > DESCRIBE_CHARS // 2:
                break
            head.append(x)
            picked += len(x) + 1
        tail = lines[len(head):]
        step = max(1, len(tail) * 120 // (DESCRIBE_CHARS // 2) or 1)
        rest = tail[::step]
        body = " ".join(head) + " […] " + " ".join(rest)
        body = body[:DESCRIBE_CHARS + 400]
    language = langs.PROMPT[lang or langs.ui()]
    system = (f"You write the description of a video for a library: one or two sentences in {language}, no longer "
              "than 220 characters, saying what it is about and what the viewer learns. Third person, neutral and "
              "professional tone. No quotation marks, no emojis, don't start with \"In this video\" or \"The video\" "
              "(in any language), don't invent facts that are not in the transcript. Reply only with the "
              f"description, written in {language}.")
    user = (f"Title: {info.get('title') or tr.data.get('name') or ''}\n\nTranscript:\n{body}\n\n"
            f"Write the description in {language}.")
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


_LEAD = re.compile(r"^\s*(descripci[oó]n|resumen|description|summary|descri[cç][aã]o|resumo)\s*:\s*", re.I)
_VIDEO_START = re.compile(r"^((en )?(este|el) video|(in )?this video|the video|(neste|este|o) v[ií]deo),?\s+", re.I)


def clean_description(text: str, limit: int = 260) -> str:
    """The description ready to show: no reasoning, labels or quotes, and cut at a sentence."""
    t = " ".join(clean(text).split())
    t = _LEAD.sub("", t).strip(" \"'«»“”")
    t = _VIDEO_START.sub("", t)
    t = t[:1].upper() + t[1:]
    if len(t) > limit:
        cut = max(t.rfind(". ", 0, limit), t.rfind("? ", 0, limit), t.rfind("! ", 0, limit))
        t = t[:cut + 1] if cut > 60 else t[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    if t and t[-1] not in ".!?…":
        t += "."
    return t


def first_sentences(text: str, limit: int = 240) -> str:
    """The first sentences of a long text (the summary's overview) that fit within limit."""
    out = ""
    for s in re.findall(r"[^.!?]+[.!?]+", " ".join(text.split())):
        if out and len(out) + len(s) > limit:
            break
        out += s
    return clean_description(out.strip() or text, limit)
