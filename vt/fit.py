"""Timed dubbing: sentences that don't fit in their time are said with fewer words, not faster.

When dubbing, each sentence goes at its natural pace (vt/dub.py); one that doesn't fit before the next one is sped up
and marked in its voice (`dub.natural` > `dub.slot`). When the video finishes processing (Processor.on_done),
the agent's model (vt/agentsvc.py) proposes shorter versions of those translations, with the previous sentences
as context, and one is chosen:

  1. budget        the sentence's room (up to the next one) and how many syllables fit at that pace
                   (vt/syllables.py, in proportion to how long the draft would last).
  2. candidates    N versions in a single reply, with examples of how to shorten (asking for a length in words isn't
                   enough: Javorský et al., IWSLT 2025, arXiv 2506.04855; what works is short examples and
                   several samples chosen by length and quality).
  3. choice        the voice engine estimates how long each one would last with that voice (without generating audio);
                   the translator scores how faithful it is to the original (Translator.score). The most faithful of
                   those that fit and fill their room wins, and the model confirms it says everything the full one does;
                   if none fits or an idea is missing, the full one stays. Those that lose a name, a number or a term
                   the draft keeps verbatim from the original (code, brands) are discarded.
  4. voice         the sentence is dubbed again with the chosen version (the others stay as they were).

The original translation stays in `fit.draft` («Use the full translation» puts it back) and a sentence corrected by
hand (vt/session_edit.py) is never rewritten. Any new translation (glossary, another translator) erases the adjustment.
"""

import re
import contextlib
import threading
from functools import partial
import time
import queue as _queue
from pathlib import Path

from . import diag, hardware
from .syllables import count as syllables

TIGHT = 1.15       # at its pace it lasts more than this × its room: it gets shortened. Up to ×1.15 the engine says it a bit faster
                    # (dub.MAX_SPEEDUP) without it being noticeable; whoever dubs would rather rush a little than change the text
BUDGET = 1.05       # how long a version may last, at natural pace, relative to the room
MIN_SCORE = -2.4    # absolute minimum fidelity (translator's mean log-prob; an unrelated sentence gives ~-3.8)
MAX_DROP = 0.9      # and relative: at most this much below the draft (tools/lab/fit_fidelity.py)
FILL = 0.8          # a version «fills its room» if it lasts at least this much of it
CLOSE = 0.5         # «almost as faithful» = up to this much below the most faithful one
CANDIDATES = 4
VERIFY_ROUNDS = 3   # versions of a sentence that are verified before settling for the full one
CONTEXT = 2         # previous sentences the model sees
MAX_PER_VIDEO = 400
BATCH = 60          # sentences per model batch (~1.3 s each on an RTX 4060)
SLICE_S = 60.0      # consecutive seconds with the GPU to itself: then it's the queue's turn (Fitter._ask)
MEASURE_ROWS = 16   # sentences per call when estimating and scoring their versions (Fitter._measure)

_EXAMPLES = [
    ("And what I want to talk about today is basically how we went about building this thing.",
     "Y de lo que quiero hablar hoy es básicamente de cómo hicimos para construir esta cosa.", 28,
     "Hoy les cuento cómo construimos esto.", 11),
    ("You know, I think that's actually a really, really important point that people tend to miss.",
     "Sabes, creo que en realidad ese es un punto muy, muy importante que la gente tiende a pasar por alto.", 31,
     "Creo que es un punto clave que muchos pasan por alto.", 16),
    ("So if you run the tests again, you're going to see that they all pass now.",
     "Así que si vuelves a ejecutar las pruebas, vas a ver que ahora todas pasan.", 22,
     "Si corres las pruebas otra vez, ahora pasan todas.", 14),
]

_NAMES = {"es": "Latin American Spanish", "pt": "Brazilian Portuguese", "en": "English"}


def tight(seg: dict) -> bool:
    """Did this sentence's voice have to speed up to fit? (and can it be shortened)"""
    d = seg.get("dub") or {}
    nat, slot = d.get("natural"), d.get("slot")
    return bool(nat and slot and nat > slot * TIGHT and seg.get("translation") and not seg.get("manual")
                and not seg.get("fit") and d.get("text") == seg.get("translation"))


def target_syllables(draft: str, natural: float, slot: float, lang: str) -> int:
    n = syllables(draft, lang)
    return max(3, int(n * slot * BUDGET / max(natural, 0.1)))


def prompt(src: str, draft: str, target: int, before: list[tuple[str, str]], lang: str) -> list[dict]:
    name = _NAMES.get(lang, lang)
    shots = "\n\n".join(f"Original: {e}\nDraft ({a} syllables): {d}\nShorter ({b} syllables): {s}"
                        for e, d, a, s, b in _EXAMPLES)
    ctx = ""
    if before:
        ctx = "Previous lines of the video:\n" + "\n".join(f"- {o} → {t}" for o, t in before) + "\n\n"
    n = syllables(draft, lang)
    # the instruction goes at the end (tools/lab/lang_adherence.py: models follow it better there)
    text = (f"A video is being dubbed into {name}. Each dubbed line must be spoken in about the same time as the "
            f"original line, so a translation that is too long has to be said with a few words less. The meaning comes "
            f"first: the viewer must understand exactly what the speaker said.\n\n"
            f"Examples (in Spanish):\n\n{shots}\n\n{ctx}"
            f"Original: {src}\nDraft ({n} syllables): {draft}\n\n"
            f"Write {CANDIDATES} different {name} versions of the draft of about {target} syllables each (not much "
            f"shorter). Remove only what adds no meaning: filler words (like, you know, sort of, basically, actually, "
            f"so), repetitions and long phrasings that have a shorter equivalent. Keep every idea, who does what, "
            f"negations, names, numbers and technical terms exactly. One version per line, numbered 1-{CANDIDATES}, "
            f"nothing else.")
    return [{"role": "user", "content": text}]


def parse(text: str) -> list[str]:
    out = []
    for line in (text or "").splitlines():
        m = re.match(r"\s*(?:\d+[.)\-:]|[-*•])\s*(.+)", line)
        s = (m.group(1) if m else "").strip()
        s = re.sub(r"\s*\(\s*\d+\s*(?:syllables|sílabas)\s*\)\s*$", "", s, flags=re.I).strip()
        s = s.strip('"“”«»').strip()
        if s and s not in out:
            out.append(s)
    return out[:CANDIDATES + 2]


_TERM = r"[\w+#](?:[\w.+#-]*[\w+#])?"  # words and code terms («Node.js», «C#», «npm»), without the final period


def _keep(src: str, draft: str) -> set[str]:
    """What the draft keeps verbatim from the original (names, code, brands) and the numbers: it must remain."""
    s = {w.lower() for w in re.findall(_TERM, src)}
    keep = {w.lower() for w in re.findall(_TERM, draft) if len(w) > 1 and w.lower() in s and not w.isdigit()}
    keep |= set(re.findall(r"\d+", draft))
    return keep


def verify_prompt(src: str, full: str, short: str, lang: str) -> list[dict]:
    name = _NAMES.get(lang, lang)
    text = (f"Original: {src}\nFull {name} translation: {full}\nShorter version: {short}\n\nDoes the shorter version "
            f"keep every idea of the original (it may drop only fillers, repetitions and hedges like «you know», "
            f"«basically», «really»)? Answer YES or NO.")
    return [{"role": "user", "content": text}]


def verified(answer: str) -> bool:
    return (answer or "").strip().upper().startswith(("YES", "SÍ", "SI"))


def missing_prompt(src: str, full: str, short: str) -> list[dict]:
    """Which idea is missing. To a yes-or-no question the model almost always says yes; when asked to write the missing
    one it finds losses it used to let through («todo profesional siempre lo ha soñado»), although it also flags nuances:
    that's why a rejection tries another version before going back to the full one (tools/lab/verify_short.py)."""
    text = (f"Original: {src}\nFull translation: {full}\nShorter version: {short}\n\nThe shorter version replaces the "
            f"full translation in a dub. Fillers, repetitions, hedges and wording don't matter. Is there an idea of the "
            f"full translation (a statement, reason, condition, example, who does it, a negation, a number, a name) that "
            f"the shorter version leaves out or changes? Write that idea in a few words, or NONE.")
    return [{"role": "user", "content": text}]


def nothing_missing(answer: str) -> bool:
    return (answer or "").strip(" *\"«").upper().startswith("NONE")


# quantities written in words: «miles de millones en ingresos» ended up as «mil millones»
_QTY = re.compile(r"\b(?:(?:miles|cientos|decenas) de (?:millones|miles)|mil millones|mil milhões|bilhões|bilhão|milhões|"
                  r"milhão|millones|millón|billones|billón|miles|milhares|mil|cientos|centenares|centenas|decenas|dezenas|"
                  r"docenas|dúzias)\b", re.I)


def quantities(text: str) -> list[str]:
    return sorted(m.lower() for m in _QTY.findall(text))


def keeps(src: str, draft: str, cand: str) -> bool:
    c = cand.lower()
    return quantities(draft) == quantities(cand) and all(re.search(rf"(?<![\w]){re.escape(k)}(?![\w])", c) for k in _keep(src, draft))


def choose(draft: str, cands: list[str], secs: list[float], scores: list[float] | None, draft_secs: float,
           slot: float, src: str = "", draft_score: float | None = None,
           skip: set[str] | None = None) -> tuple[str, dict] | None:
    """The version that says the same in the sentence's time, or None (the full translation stays).

    Only those that keep names, numbers and terms and are almost as faithful as the draft count (translator's
    score). Of those that fit, the most faithful among those that fill their room: the minimum is removed (before, the
    plain most faithful one won and the model cut too much: shortened ones lasted 73% of their room and left silences).
    If none fits, the full one stays: cutting without managing to fit removed nuances («Thank you so much» → «Gracias»;
    tools/lab/final_check.py) and the full one fits anyway a bit faster, with the next sentence coming in right after.
    skip: versions the verification already rejected."""
    rows = []
    for i, (c, s) in enumerate(zip(cands, secs)):
        sc = scores[i] if scores else 0.0
        if c in (skip or ()) or not keeps(src, draft, c) or s >= draft_secs:
            continue
        if scores and (sc < MIN_SCORE or (draft_score is not None and sc < draft_score - MAX_DROP)):
            continue
        rows.append((c, s, sc))
    if not rows:
        return None
    fits = [r for r in rows if r[1] <= slot * BUDGET]
    if not fits:  # none fits: meaning comes first
        return None
    # of those that fit, the ones almost as faithful as the best; of those, the most faithful of the ones that fill their room
    best = max(r[2] for r in fits)
    pool = [r for r in fits if r[2] >= best - CLOSE]
    full = [r for r in pool if r[1] >= slot * FILL] or pool
    c, s, sc = max(full, key=lambda r: r[2])
    return c, {"natural": round(s, 3), "score": sc, "fits": True}


def _vram_free() -> int:
    g = hardware._nvidia_smi()
    return g[0]["vram_free_mb"] if g and g[0].get("vram_free_mb") is not None else None  # None: no data


ROOM_TRIES = 5  # turns without room on the graphics card (one per minute) before leaving the pass for the next start


class NoRoom(RuntimeError):
    """Another program is taking the graphics card: the pass stays pending (final_pending) and resumes when the app opens."""


FINAL_PASS = 1  # the final pass finished (if the app closes midway, resume() picks it up again)
MAX_OFFER = 5000  # videos per «Improve dubbing» request (vt/session_library.py); more is a wrong request


def needs_final(tr) -> bool:
    """Is it missing the final pass, or does it have one from an earlier version (FINAL_PASS)? Only what gets translated and dubbed."""
    try:
        done = int(tr.data.get("final_pass") or 0)
    except (TypeError, ValueError):
        done = 0
    return bool(tr.translates) and done < FINAL_PASS


FAIL_WAIT_S = 24 * 3600  # a pass that failed doesn't repeat on its own (on opening the video or the app) before this
FAIL_MAX = 3             # nor after this many failures: it's left for «Improve dubbing»
ROOM_WAIT_S = 3600       # no room on the graphics card (NoRoom) isn't a failure: it just waits


def _locked(tr):
    """The transcript's lock (vt/store.py), for changing `data` while another thread saves it."""
    return getattr(tr, "_lock", None) or contextlib.nullcontext()


def held_back(tr, now: float | None = None) -> bool:
    """Does the automatic pass wait? It failed less than FAIL_WAIT_S ago or FAIL_MAX times (`final_fail`), or it ran out
    of room on the graphics card less than ROOM_WAIT_S ago (`final_room`). «Improve dubbing» doesn't wait."""
    now = time.time() if now is None else now
    fail = tr.data.get("final_fail")
    try:
        if isinstance(fail, dict) and (int(fail.get("n") or 0) >= FAIL_MAX or now - float(fail.get("t") or 0) < FAIL_WAIT_S):
            return True
        return now - float(tr.data.get("final_room") or 0) < ROOM_WAIT_S
    except (TypeError, ValueError):
        return False


class Fitter:
    """Shortens, when each video finishes, the sentences that didn't fit (a queue, one video at a time)."""

    _lock = threading.Lock()  # who enters the queue (request): a single final pass per app

    def __init__(self, vaults, prefs, notify, agent, translator, dubber, res, gpu, tts_exec, url=lambda vid, u: u,
                 media=None):
        self.vaults, self.prefs, self.notify, self.agent = vaults, prefs, notify, agent
        self.media = media  # vid → file with the original audio (to regroup the people)
        self.translator, self.dubber, self.res, self.url = translator, dubber, res, url
        self.gpu, self.tts_exec = gpu, tts_exec  # the same threads as the queue: a single use of the GPU and the voice at a time
        self._q: _queue.Queue = _queue.Queue()
        self._pending: set[str] = set()
        self._drop: set[str] = set()  # the ones to abandon: their video is being transcribed again (drop)
        # vid → is the queue processing another video? (vt/app.py: processor.current). The final pass is background
        # work: while the queue works, it waits before each use of the GPU (_wait)
        self.queue_busy = lambda vid: False
        # vid → is it already fully dubbed and out of the queue? (vt/app.py). A video the queue processes requests it on finishing
        self.ready = lambda vid, busy=None, dub=None: True
        self.queue_ids = lambda: set()  # (vt/app.py) the ids in the queue, once for the whole library
        self.describe = None  # (vt/app.py) YouTube id → fills in its description if it's missing (vt/youtube.py)
        self._vid = ""
        threading.Thread(target=self._loop, daemon=True, name="ajuste").start()

    def resume(self):
        """The passes left half done or not started (the app was closed before) go back to the queue. They're recognized
        by the file's text, without opening each transcript: a finished video keeps `final_pending` (request)."""
        for v in self.vaults.all():
            for p in v.root.joinpath("transcripts").glob("*.json"):
                try:
                    raw = p.read_text(encoding="utf-8")
                except OSError:
                    continue
                if ('"final_pending"' in raw or '"people_pass"' in raw) and '"final_pass"' not in raw:
                    if ('"final_fail"' in raw or '"final_room"' in raw) and self._held(p.stem):
                        continue  # failed recently (or many times): it isn't repeated on every start
                    self.request(p.stem, mark=False)

    def _held(self, vid: str) -> bool:
        v = self.vaults.of(vid)
        try:
            return bool(v) and held_back(v.store.open(vid))
        except (ValueError, OSError):
            return True

    def _wait(self, cancelled=lambda: False):
        """Waits for the queue to finish the video it's processing. Taking turns with it isn't enough: each step of the
        queue (recognize, translate, dub) waited a whole turn plus the model swap, and the first voice of a
        new video arrived after 3 minutes."""
        while self.queue_busy(self._vid) and not cancelled():
            time.sleep(1.0)

    def _voice(self, fn, *a, **kw):
        self._wait()
        return self.tts_exec.submit(self.res.run_queued, ("tts",), partial(fn, *a, **kw)).result()

    def enabled(self) -> bool:
        return bool(self.prefs.values.get("dub_fit", True)) and self.dubber is not None

    def drop(self, vid: str):
        """The video is being transcribed again: its pass in progress or waiting no longer applies and stops at the
        sentence it's working on. When the video finishes, another one is requested."""
        if vid in self._pending:
            self._drop.add(vid)

    def request(self, vid: str, mark: bool = True, fresh: bool = True) -> bool:
        """fresh: the video was processed again (Processor.on_done): its previous failures no longer count (held_back).
        offer() requests without fresh: forcing it doesn't erase the failures until a pass finishes."""
        with self._lock:  # when a video is opened, «Improve dubbing» and the end of the queue can request it at the same time
            if not self.enabled() or vid in self._pending:
                return False
            self._pending.add(vid)
        try:
            if mark:  # it stays noted in the transcript: if the app closes before starting it, resume() finds it
                v = self.vaults.of(vid)
                tr = v.store.open(vid) if v else None
                if tr:
                    old = ("final_fail", "final_room") if fresh else ()
                    if not tr.data.get("final_pending") or "final_pass" in tr.data or any(k in tr.data for k in old):
                        with _locked(tr):  # another thread's Transcript.save() iterates over this same dict
                            tr.data["final_pending"] = 1
                            tr.data.pop("final_pass", None)  # a video processed again: its previous pass no longer applies
                            for k in old:
                                tr.data.pop(k, None)
                        tr.save()
        except Exception:
            self._pending.discard(vid)  # without noting it, it doesn't stay «waiting» forever
            raise
        self._q.put(vid)
        return True

    def state(self, vid: str, busy: set | None = None, dub: float | None = None) -> str:
        """For the library: "need" (it's missing the final pass and it can be requested), "queued" (waiting or in
        progress) or "". busy: the ids the queue has waiting or processing, computed once for the whole library; dub: the
        dubbed progress the library already computed (so it isn't computed twice)."""
        if vid in self._pending:
            return "queued"
        return "need" if self.wanted(vid, busy=busy, dub=dub) else ""

    def reason(self, vid: str, busy: set | None = None) -> str:
        """Why it didn't end up in the queue (for the «Improve dubbing» notice): "waiting" (it's already waiting or being
        improved), "queue" (the queue is processing it and requests it on finishing), "done" (it already has it or
        isn't dubbed) or "unfinished" (it isn't fully dubbed yet)."""
        if vid in self._pending:
            return "waiting"
        if vid in (self.queue_ids() if busy is None else busy):
            return "queue"
        v = self.vaults.of(vid)
        entry = (v.library.data.get("videos") or {}).get(vid) if v else None
        if not entry or not entry.get("media"):
            return "unfinished"
        try:
            tr = v.store.open(vid)
        except (ValueError, OSError):
            return "unfinished"
        return "unfinished" if needs_final(tr) else "done"

    def wanted(self, vid: str, auto: bool = False, busy: set | None = None, dub: float | None = None) -> bool:
        """Does an already dubbed video need the final pass? Those processed before it existed, with «Timed dubbing»
        turned off or with a pass from an earlier version. Not transcribe-only ones, nor those the queue is processing.
        auto (on opening the video): nor those that failed recently or many times (held_back).
        The cheap checks first (library, queue, progress): it never opens the transcript of a video that isn't downloaded
        (imported playlists with thousands would all end up in the Store's cache)."""
        if not self.enabled() or vid in self._pending:
            return False
        v = self.vaults.of(vid)
        entry = (v.library.data.get("videos") or {}).get(vid) if v else None
        if not entry or not entry.get("media") or not self.ready(vid, busy, dub):
            return False
        try:
            tr = v.store.open(vid)
        except (ValueError, OSError):
            return False
        return needs_final(tr) and not (auto and held_back(tr))

    def offer(self, vid: str, auto: bool = False, busy: set | None = None) -> bool:
        """An already dubbed video that gets opened (auto) or chosen in the library («Improve dubbing», which doesn't wait
        for those that failed): to the final pass if it's missing it. Returns whether it was queued. busy: queue_ids once
        per request."""
        if not self.wanted(vid, auto=auto, busy=busy):
            return False
        return bool(self.request(vid, fresh=False))

    def _loop(self):
        while True:
            self._one(self._q.get())

    def _one(self, vid: str):
        """One pass of the pass queue: how it ended gets noted (_outcome) and the library finds out."""
        try:
            self.run(vid, cancelled=lambda: vid in self._drop)
            self._outcome(vid, None)
        except NoRoom:
            self._outcome(vid, "final_room")  # stays with final_pending: resumed later (already reported in the console)
        except Exception:  # noqa: BLE001 — a video that fails doesn't stop the rest; it's recorded in app.log
            diag.exception("fit.video")
            if vid not in self._drop:  # the one stopped because the video is being redone doesn't count as a failure of the new one
                self._outcome(vid, "final_fail")
        finally:
            self._pending.discard(vid)
            if vid in self._drop:
                self._drop.discard(vid)
                try:  # it was redone faster than this one took to stop: its notice got lost
                    if self.wanted(vid):
                        self.request(vid)
                except Exception:  # noqa: BLE001
                    diag.exception("fit.request")
            try:  # the library stops showing it as in progress (or offers it again if it was left half done)
                self.notify({"type": "final_state", "videos": {vid: self.state(vid)}})
            except Exception:  # noqa: BLE001
                diag.exception("fit.state")

    def _outcome(self, vid: str, fail: str | None):
        """Notes in the transcript how it ended: a failure (`final_fail` {n, t}) or no room on the graphics card
        (`final_room`) make the automatic pass wait (held_back); a finished pass erases both."""
        try:
            v = self.vaults.of(vid)
            tr = v.store.open(vid) if v else None
            if tr is None:
                return
            if fail is None and ("final_pass" not in tr.data or not ({"final_fail", "final_room"} & tr.data.keys())):
                return
            with _locked(tr):  # another thread's Transcript.save() iterates over this same dict (the lock isn't reentrant)
                if fail is None:
                    tr.data.pop("final_fail", None)
                    tr.data.pop("final_room", None)
                elif fail == "final_room":
                    tr.data["final_room"] = round(time.time())
                else:
                    old = tr.data.get("final_fail") if isinstance(tr.data.get("final_fail"), dict) else {}
                    try:
                        n = int(old.get("n") or 0) + 1
                    except (TypeError, ValueError):
                        n = 1
                    tr.data["final_fail"] = {"n": n, "t": round(time.time())}
            tr.save()
        except Exception:  # noqa: BLE001 — noting it must not stop the pass queue
            diag.exception("fit.note")

    def run(self, vid: str, cancelled=lambda: False) -> dict:
        """The video's final pass: fixed people and voices → reviewed translation → sentences on time → voice."""
        v = self.vaults.of(vid)
        if not v:
            return {}
        tr = v.store.open(vid)
        if cancelled():
            return {}
        if not tr.translates:  # transcribe only: there's nothing to adjust
            if tr.data.pop("final_pending", None):
                tr.save()
            return {}
        # the channel helps fix misheard names («InSpace» for Latent Space)
        entry = (v.library.data.get("videos") or {}).get(vid) or {}
        self._channel = entry.get("channel") or ""
        self._vid = vid
        self._title = tr.data.get("name") or entry.get("title") or ""  # the ones added in bulk don't save it in the transcript
        t0 = time.time()
        out: dict = {"t": {}}
        lap = [t0]

        def mark(stage):  # how long each stage took
            now = time.time()
            out["t"][stage] = round(now - lap[0], 1)
            lap[0] = now
        if not tr.data.get("people_pass") and self.media:
            out["people"] = self._people(vid, tr, cancelled)
            if cancelled():  # it regrouped the earlier sentences: the new ones need their own pass
                tr.data.pop("people_pass", None)
                tr.save()
                return out
        mark("people")
        plan = self.agent.final_plan() if self.agent.can_fit() else None
        if plan is None:
            print(f"[final] {vid}: this computer's model does not review or shorten translations", flush=True)
        else:
            out["revised"] = self._revise(vid, tr, plan, cancelled)
            out["plural"] = self._address(vid, tr, plan, cancelled)
        mark("revise")
        nat = self._natural(tr, cancelled)
        mark("natural")
        if plan is not None and not cancelled():
            out.update(self._fit(vid, tr, plan, nat, cancelled))
        mark("fit")
        out["dubbed"] = self._redub(vid, tr, cancelled)
        mark("redub")
        out["seconds"] = round(time.time() - t0, 1)
        if not cancelled():
            tr.data["final_pass"] = FINAL_PASS
            tr.data.pop("final_pending", None)
            tr.save()
        print(f"[final] {vid}: {out}", flush=True)
        return out

    # ------------------------------------------------------------ 1. people
    def _people(self, vid: str, tr, cancelled=lambda: False) -> dict:
        from .finish import regroup
        from .processor import decode_audio

        try:
            path = self.media(vid)
        except FileNotFoundError:  # without the original audio (the copy was deleted): the people stay as they are
            return {}
        if not path or not path.exists():
            return {}
        audio = decode_audio(path)
        with self.dubber._lock:
            vv = self.dubber.voices(tr)
            res = regroup(tr, vv, self.dubber.embedder, audio)
        if cancelled():  # the video is being redone: these people are from sentences that no longer exist
            return {}
        tr.save()
        by_id = {s["id"]: s for s in tr.segments}
        for sid in res["changed"]:
            self.notify({"type": "bg", "video": vid, "msg": {"type": "speaker", "id": sid,
                                                              "speaker": by_id[sid]["speaker"]}})
        # the «People» tab is rebuilt with the final list and their new voices
        refs = {k: self.url(vid, f"/voices/{vid}/{m['file']}") for k, m in vv.meta.items() if m.get("file")}
        self.notify({"type": "bg", "video": vid, "msg": {
            "type": "people", "speaker_names": tr.data.get("speaker_names") or {},
            "voice_map": tr.data.get("voice_map") or {}, "voice_refs": refs, "redub": 0}})
        print(f"[final] {vid}: {res['people']} people, {len(res['changed'])} sentences changed person", flush=True)
        return {"people": res["people"], "changed": len(res["changed"])}

    # ------------------------------------------------------- 2. faithful translation
    def _revise(self, vid: str, tr, plan: dict, cancelled) -> int:
        from . import revise

        order = sorted(tr.segments, key=lambda s: s["start"])
        todo = [(i, s) for i, s in enumerate(order) if s.get("translation") and not s.get("manual") and not s.get("rev")]
        if not todo:
            return 0
        title = getattr(self, "_title", "") or tr.data.get("name", "")
        if getattr(self, "_channel", ""):
            title += f" ({self._channel})"
        # the video's names (description, tags, glossary, on-screen text): «Omnigens» → Omnigent (vt/names.py)
        from . import names as video_names

        vaults = getattr(self, "vaults", None)
        if vid.startswith("yt_") and getattr(self, "describe", None):
            self.describe(vid[3:])  # those downloaded before the description was saved
        listed = video_names.video_names(vaults.of(vid) if vaults else None, vid, " ".join(s["text"] for s in order))
        prompts, asked = [], []
        for i, s in todo:
            draft = (s.get("fit") or {}).get("draft") or s["translation"]  # what was already shortened is reviewed in full
            asked.append((draft, s["translation"]))
            before = [x["text"] for x in order[max(0, i - revise.CONTEXT):i]]
            after = [] if revise.is_cut(s["text"]) else [x["text"] for x in order[i + 1:i + 1 + revise.AFTER]]
            prompts.append(revise.prompt(title, before, s["text"], draft, tr.lang, tr.target, after=after, names=listed))
        print(f"[final] {vid}: reviewing {len(todo)} translations", flush=True)
        done = 0
        for k in range(0, len(prompts), BATCH):
            if cancelled():
                break
            answers = self._ask(vid, prompts[k:k + BATCH], plan, cancelled, max_tokens=320, temperature=0.0)
            items = []
            for (_, s), ans, (draft, now) in zip(todo[k:k + BATCH], answers, asked[k:k + BATCH]):
                new = revise.clean(ans, draft)
                if not new:
                    continue
                with tr._lock:
                    if s.get("manual") or s["translation"] != now:
                        continue  # you edited it or it was translated again while it was being reviewed: the current one stays
                    s["rev"] = {"draft": draft}
                    s.pop("fit", None)
                    s["translation"] = new
                items.append({"id": s["id"], "translation": new})
                done += int(new != draft)
            tr.save()
            if items:
                self.notify({"type": "bg", "video": vid, "msg": {"type": "translations", "items": items}})
        return done

    def _address(self, vid: str, tr, plan: dict, cancelled) -> int:
        """Form of address: a reviewed sentence that speaks to several people moves to the plural without changing
        anything else. The English says so («you guys», «those of you») or, if it may be to the audience («if you're
        watching this»), the model is asked (revise.several, tools/lab/address.py). The generic «you» stays as «tú»: one
        form of address per person. It's noted in rev["addr"] so it isn't requested again."""
        from . import revise

        title = getattr(self, "_title", "") or tr.data.get("name", "")
        order = sorted(tr.segments, key=lambda s: s["start"])
        todo = [(i, s) for i, s in enumerate(order) if s.get("rev") and not s.get("manual") and "addr" not in s["rev"]
                and revise.several(s["text"])]
        if not todo or cancelled() or tr.lang != "en" or tr.target not in revise.PLURAL:
            return 0
        doubt = [(i, s) for i, s in todo if revise.several(s["text"]) == "ask"]
        prompts = [revise.address_prompt(title, [x["text"] for x in order[max(0, i - revise.CONTEXT):i]], s["text"],
                                         [x["text"] for x in order[i + 1:i + 1 + revise.AFTER]]) for i, s in doubt]
        said = self._ask(vid, prompts, plan, cancelled, max_tokens=4, temperature=0.0) if prompts else []
        if cancelled():
            return 0
        told = {s["id"]: w for (_, s), w in zip(doubt, said)}
        who = [told.get(s["id"], "") if revise.several(s["text"]) == "ask" else "GROUP" for _, s in todo]
        asked = {s["id"]: s["translation"] for _, s in todo}
        group = [s for (_, s), w in zip(todo, who) if revise.is_group(w)]
        fixed = self._ask(vid, [revise.plural_prompt(s["text"], s["translation"], tr.target) for s in group], plan,
                          cancelled, max_tokens=200, temperature=0.0) if group else []
        if cancelled():
            return 0
        items, done = [], 0
        with tr._lock:
            for (_, s), w in zip(todo, who):
                # no answer (the turn ran out) or the sentence changed in the meantime: asked again next time
                if w.strip() and s.get("rev") and s["translation"] == asked[s["id"]]:
                    s["rev"]["addr"] = "group" if revise.is_group(w) else "one"
            for s, ans in zip(group, fixed):
                if s.get("manual") or s["translation"] != asked[s["id"]]:
                    continue
                new = revise.clean(ans, s["translation"])
                # only if what speaks to the listener changed: «estaba creando» → «estaban creando» changed who does what
                if new and new != s["translation"] and not s.get("manual") and revise.plural_only(s["translation"], new):
                    s["translation"] = new
                    items.append({"id": s["id"], "translation": new})
                    done += 1
        tr.save()
        if items:
            self.notify({"type": "bg", "video": vid, "msg": {"type": "translations", "items": items}})
        print(f"[final] {vid}: {len(group)} sentences address several people, {done} made plural", flush=True)
        return done

    def _ask(self, vid, prompts, plan, cancelled, **kw) -> list[str]:
        # the model doesn't fit alongside Whisper, the translator and the voice: it runs with the GPU to itself (the others
        # sleep and come back when it finishes) in turns of SLICE_S at most. Between turns the GPU goes in arrival order
        # (FairLock) to the queue: the video you're watching doesn't wait for another one's final pass. Once the turn is over, it
        # keeps going while nobody else is waiting for the GPU (Resources.contended): each turn loaded and released the model.
        out: list[str] = []
        contended = getattr(self.res, "contended", None)
        misses = 0
        while len(out) < len(prompts) and not cancelled():
            self._wait(cancelled)
            if cancelled():
                break
            got = self.res.exclusive(self.agent.fit_need_mb(), _vram_free,
                                     partial(self.agent.complete, vid, prompts[len(out):], cancelled=cancelled,
                                             plan=plan, budget_s=SLICE_S, yield_now=contended, **kw),
                                     release=self.agent.unload, cancelled=cancelled)
            if got is None:  # the graphics card has no room (another program): retried without stopping the queue
                misses += 1
                if misses > ROOM_TRIES:
                    print(f"[final] {vid}: no room on the graphics card; the pass waits", flush=True)
                    raise NoRoom(vid)
                t0 = time.monotonic()
                while time.monotonic() - t0 < 60 and not cancelled():
                    time.sleep(1)
                continue
            if not got:
                break
            out += got
        return out + [""] * (len(prompts) - len(out))

    # ------------------------------------------------- duration at natural pace
    def _natural(self, tr, cancelled) -> dict[int, float]:
        """How long each sentence would last with its current voice and text (the dubbed one's if it didn't change; if it
        did, the voice engine estimates it without generating audio)."""
        nat: dict[int, float] = {}
        todo: dict[int, list[dict]] = {}
        for s in tr.segments:
            d = s.get("dub") or {}
            if not s.get("translation"):
                continue
            if d.get("text") == s["translation"] and d.get("natural") and d.get("voice") == s.get("speaker"):
                nat[s["id"]] = d["natural"]
            else:
                todo.setdefault(s.get("speaker"), []).append(s)
        vv = self.dubber.voices(tr)
        for spk, segs in todo.items():
            ref, ref_text = vv.ref_for(spk)
            for k in range(0, len(segs), 40):
                if cancelled():
                    return nat
                part = segs[k:k + 40]
                secs = self._voice(self.dubber.tts.estimate, [s["translation"] for s in part], ref, ref_text,
                                   clean_ref="auto") or []
                for s, x in zip(part, secs):
                    nat[s["id"]] = x
        return nat

    # --------------------------------------------------------- 3. sentences on time
    def _fit(self, vid: str, tr, plan: dict, nat: dict[int, float], cancelled) -> dict:
        slot = {s["id"]: self.dubber.slot(tr, s) for s in tr.segments}
        todo = [s for s in tr.segments if s.get("translation") and not s.get("manual") and not s.get("fit")
                and nat.get(s["id"]) and nat[s["id"]] > slot[s["id"]] * TIGHT][:MAX_PER_VIDEO]
        if not todo:
            return {"tight": 0, "fitted": 0}
        print(f"[final] {vid}: {len(todo)} sentences do not fit their time", flush=True)
        asked = {s["id"]: s["translation"] for s in todo}
        order = sorted(tr.segments, key=lambda s: s["start"])
        pos = {s["id"]: i for i, s in enumerate(order)}
        lang = tr.target
        prompts = []
        for s in todo:
            i = pos[s["id"]]
            before = [(x["text"], x.get("translation") or "") for x in order[max(0, i - CONTEXT):i]]
            prompts.append(prompt(s["text"], s["translation"], target_syllables(s["translation"], nat[s["id"]],
                                                                                  slot[s["id"]], lang), before, lang))
        answers = []
        for k in range(0, len(prompts), BATCH):
            if cancelled():
                break
            answers += self._ask(vid, prompts[k:k + BATCH], plan, cancelled, max_tokens=320, temperature=0.7)
        vv = self.dubber.voices(tr)
        done = 0
        rows = [(s, c) for s, c in ((s, parse(ans)) for s, ans in zip(todo, answers)) if c]
        secs, scores = self._measure(tr, vv, rows, cancelled)
        # the translator's score doesn't see a whole missing idea («still under patent so we can't tell you much»):
        # the model confirms the short version says everything the full one does. If not, the next one that fits is tried, and
        # if none passes, the full one stays
        picks: dict[int, tuple[str, dict]] = {}
        out: dict[int, set[str]] = {}
        left = [k for k in range(len(rows)) if secs.get(k)]
        for _ in range(VERIFY_ROUNDS):
            batch = []
            for k in left:
                s, cands = rows[k]
                allsc = scores.get(k)
                dsc, sc = (allsc[0], allsc[1:]) if allsc else (None, None)
                pick = choose(s["translation"], cands, secs[k], sc, nat[s["id"]], slot[s["id"]], s["text"],
                              draft_score=dsc, skip=out.get(k))
                if pick:
                    batch.append((k, *pick))
            if not batch or cancelled():
                break
            asks = [(rows[k][0], text) for k, text, _ in batch]
            # the two questions for each version in a single turn: the model is loaded once per round
            got = self._ask(vid, [q for s, text in asks for q in (
                verify_prompt(s["text"], s["translation"], text, lang), missing_prompt(s["text"], s["translation"], text))],
                plan, cancelled, max_tokens=40, temperature=0.0)
            left = []
            for (k, text, info), v, m in zip(batch, got[::2], got[1::2]):
                if verified(v) and nothing_missing(m):
                    picks[k] = (text, info)
                else:
                    out.setdefault(k, set()).add(text)
                    left.append(k)
        for k, (text, info) in sorted(picks.items()):
            if cancelled():
                break
            s = rows[k][0]
            with tr._lock:
                if s.get("manual") or s["translation"] != asked[s["id"]]:
                    continue  # you edited it (or it changed) while it was being shortened: yours stays
                s["fit"] = {"draft": s["translation"], **info}
                s["translation"] = text
            nat[s["id"]] = info["natural"]
            done += 1
            self.notify({"type": "bg", "video": vid, "msg": {"type": "translations", "items": [
                {"id": s["id"], "translation": text, "fit": s["fit"]}]}})
        tr.save()
        return {"tight": len(todo), "fitted": done}

    def _measure(self, tr, vv, rows: list[tuple[dict, list[str]]], cancelled) -> tuple[dict, dict]:
        """How long each version would last with its voice and how faithful it is, in few calls: each person's versions go
        together to the voice engine and the (original, version) pairs in batches to the translator. One sentence at a
        time was two calls per sentence, each with its own turn on the GPU. Returns {row: [seconds]} and
        {row: [draft score, version scores]}."""
        secs: dict[int, list[float]] = {}
        by_spk: dict = {}
        for k, (s, cands) in enumerate(rows):
            by_spk.setdefault(s.get("speaker"), []).append(k)
        for spk, ks in by_spk.items():
            ref, ref_text = vv.ref_for(spk)
            for j in range(0, len(ks), MEASURE_ROWS):
                if cancelled():
                    return secs, {}
                part = ks[j:j + MEASURE_ROWS]
                flat = [c for k in part for c in rows[k][1]]
                got = self._voice(self.dubber.tts.estimate, flat, ref, ref_text, clean_ref="auto") or []
                if len(got) != len(flat):
                    continue
                i = 0
                for k in part:
                    n = len(rows[k][1])
                    secs[k] = got[i:i + n]
                    i += n
        scores: dict[int, list[float]] = {}
        ks = [k for k in range(len(rows)) if secs.get(k)]
        for j in range(0, len(ks), MEASURE_ROWS):
            if cancelled():
                break
            part = ks[j:j + MEASURE_ROWS]
            src = [rows[k][0]["text"] for k in part for _ in range(len(rows[k][1]) + 1)]
            tgt = [t for k in part for t in [rows[k][0]["translation"]] + rows[k][1]]
            self._wait(cancelled)
            got = self.gpu.submit(self.res.run_queued, ("mt",), partial(self.translator.score, src, tgt, src=tr.lang)).result()
            if not got or len(got) != len(tgt):
                continue
            i = 0
            for k in part:
                n = len(rows[k][1]) + 1
                scores[k] = got[i:i + n]
                i += n
        return secs, scores

    # ------------------------------------------------------------- 4. final voice
    def _redub(self, vid: str, tr, cancelled) -> int:
        """Dubs again what changed: the text, the person or their voice's reference."""
        vv = self.dubber.voices(tr)
        want = {}
        for s in tr.segments:
            ref, _ = vv.ref_for(s.get("speaker"))
            want[s["id"]] = Path(ref).name if ref else None
        chosen = tr.data.get("voice_map") or {}
        todo = []
        for s in tr.segments:
            d = s.get("dub") or {}
            if not s.get("translation") or s.get("manual") and d.get("text") == s["translation"]:
                continue  # the one you corrected sounds with the take you chose
            if str(s.get("speaker")) in chosen:  # a voice chosen by hand in «People»: its reference is another one
                stale = d.get("text") != s["translation"] or d.get("voice") != s.get("speaker")
            else:
                stale = (d.get("text") != s["translation"] or d.get("voice") != s.get("speaker")
                         or d.get("ref") != want[s["id"]])
            if stale:
                todo.append(s)
        if todo:
            print(f"[final] {vid}: dubbing {len(todo)} sentences again", flush=True)
        done = 0
        for s in sorted(todo, key=lambda x: x["start"]):
            if cancelled():
                break
            info = self._voice(self.dubber.synthesize, tr, s, s.get("orig_db"))
            if not info:
                continue
            s["dub"] = info
            done += 1
            if done % 20 == 0:
                tr.save()
            self.notify({"type": "bg", "video": vid, "msg": {
                "type": "dub", "id": s["id"], "speaker": s.get("speaker"),
                "url": self.url(vid, "/audio/" + info["file"]) + f"?v={int(time.time() * 1000)}",
                "dur": info["dur"], "live": False}})
        tr.save()
        return done
