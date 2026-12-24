"""Persistence of transcripts per video.

Each video is identified by a fingerprint of its content (computed in the
browser). One JSON is saved per video with:

* `segments`: sentences with start/end time, text and translation.
* `covered`: ranges of the video already processed (includes silences), so as
  not to transcribe them again when seeking back or reopening the video.
* `lang`: language spoken (code from `vt/langs.py`; "en" if absent, as
  before languages). Empty with `detect`: detected when recognition starts.
* `summary`: the summary (vt/summarize.py): what it was about and its points with their minute.
* `mode`: "translate" (translate and dub) or "transcribe" (only transcribe, in its
  language and without voice). The person chooses it; if missing, a video in the target language
  is only transcribed. Changing mode deletes nothing: the translations stay saved.
* `run`, `carry`, `old_audio`: «Transcribe again» (`restart`): how many times it was requested, what was written by
  the person that waits for its new sentences and up to which sentence the previous voices are surplus.
* `target`: language of the translation and dubbing of each sentence (`translation`,
  `tr_model`, `dub`). Those of other languages are stored in `seg["alt"][language]` and come back
  when choosing that language in Settings (`use_target`): what is missing is translated and dubbed, what
  was already there isn't redone. Without `target` (before languages) it is Spanish.
"""

import difflib
import re
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from . import clean, i18n, jsonio, langs

_SAFE_ID = clean.SAFE_ID
_LANG_CODE = re.compile(r"^[a-z]{2,3}$")  # Whisper code (a detected language may not be in the registry)
MODES = ("translate", "transcribe")
SAME_SPOT_S = 1.5  # how much longer a new sentence may last than a hand-corrected one and still be the same
SAME_SENTENCE = 0.85  # similarity of the words of two sentences from which a hand correction serves for the other
_PER_TARGET = ("translation", "tr_model", "dub", "manual", "takes", "fit", "rev")  # fields of each sentence that depend on the target language


def merge_ranges(ranges: list[list[float]], tol: float = 0.25) -> list[list[float]]:
    out: list[list[float]] = []
    for a, b in sorted(ranges):
        if out and a <= out[-1][1] + tol:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [[round(a, 3), round(b, 3)] for a, b in out]


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


def _alike(a: str, b: str) -> bool:
    return difflib.SequenceMatcher(None, _words(a), _words(b)).ratio() >= SAME_SENTENCE


class Transcript:
    ephemeral = False  # LiveTranscript: in memory only

    def __init__(self, path: Path, data: dict):
        self.path = path
        self.data = data
        self._lock = threading.Lock()  # the view and the background queue may write at the same time
        self._disk = threading.Lock()  # one save at a time, and always the newest last
        self.deleted = False  # video removed: whatever keeps processing is no longer saved

    @property
    def lang(self) -> str:
        return self.data.get("lang") or ("" if self.detecting else langs.DEFAULT_SOURCE)

    @property
    def detecting(self) -> bool:
        """Is the language still to be detected? (detected with the first thing recognized)"""
        return bool(self.data.get("detect")) and not self.data.get("lang")

    @property
    def target(self) -> str:
        """Language of the translation and dubbing saved in each sentence."""
        return self.data.get("target") or langs.DEFAULT_TARGET

    def use_target(self, code: str) -> bool:
        """Switches the sentences to the target language `code`: the previous language's is stored in
        `alt` and whatever there already was in `code` comes back. True if it changed."""
        if code == self.target or not langs.is_target(code):
            return False
        with self._lock:
            old = self.target
            for s in self.data["segments"]:
                alt = s.setdefault("alt", {})
                kept = {k: s.pop(k) for k in _PER_TARGET if s.get(k) is not None}
                if kept:
                    alt[old] = kept
                back = alt.pop(code, {})
                s.update({"translation": None, "tr_model": None, **back})  # whole: also if you corrected it by hand
                self._still_manual(s)
                if not alt:
                    s.pop("alt", None)
            self.data["target"] = code
            if self.data.pop("mode_auto", None):
                self.data.pop("mode", None)  # decided by the previous target language
        return True

    @staticmethod
    def _still_manual(s: dict):
        """Up to 1.18.5, going to another target language and back removed the «corrected by hand» mark, and the final
        pass could change the text afterwards: the mark comes back and, if present, what the person wrote (its voice is redone)."""
        if s.get("tr_model") != "manual" or s.get("manual") or not s.get("translation"):
            return
        s["manual"] = True
        mine = (s.pop("rev", None) or {}).get("draft") or (s.get("fit") or {}).get("draft")
        s.pop("fit", None)
        if mine and mine != s["translation"]:
            s["translation"] = mine
            s.pop("dub", None)

    def repair(self):
        with self._lock:
            for s in self.data["segments"]:
                self._still_manual(s)
                for x in (s.get("alt") or {}).values():  # what was done for other target languages, too
                    self._still_manual(x)

    @property
    def mode(self) -> str:
        m = self.data.get("mode")
        if m in MODES:
            return m
        return "transcribe" if self.lang == self.target else "translate"

    @property
    def translates(self) -> bool:
        """Is it translated and dubbed? No if the person chose only to transcribe, if it is already in the
        target language or if it is a language that isn't translated yet."""
        return (self.mode == "translate" and self.lang != self.target and langs.is_source(self.lang)
                and TRANSLATION())

    @property
    def transcribe_only(self) -> bool:
        return not self.translates

    def set_lang(self, lang: str, mode: str | None = None, detected: bool = False) -> bool:
        """Changes the video's language. What was recognized in another language is no good: it is deleted (sentences and
        covered stretches) to process it again; comments and hand corrections move to the new sentences (_clear). True if changed.

        detected: Whisper detected it in the first thing recognized; nothing is deleted
        (it was already recognized in that language) and it may be one outside the registry."""
        ok = _LANG_CODE.fullmatch(lang or "") if detected else langs.is_source(lang)
        changed = False
        with self._lock:
            if ok and lang != self.lang:  # while detecting, lang is ""
                if not detected:
                    self._clear()
                    self.data.pop("detected", None)  # chosen by the person: not reviewed again
                self.data.update(lang=lang)
                self.data.pop("detect", None)
                changed = True
            if mode in MODES and mode != self.data.get("mode"):
                self.data["mode"] = mode
                changed = True
        return changed

    def set_detected(self, code: str, own: str | None = None, live: bool = False, prob: float | None = None) -> bool:
        """Language that Whisper detected. If the person didn't choose the mode, what is in their
        language (`own`, from Settings) is only transcribed. True if something changed.
        Only valid while detecting: the queue and a tab can detect at the same time and the
        second must not change an already decided language."""
        if not self.detecting:
            return False
        changed = self.set_lang(code, detected=True)
        if not TRANSLATION() and "mode" not in self.data:
            self.data["mode"] = "transcribe"  # added while only transcribing: doesn't start translating when coming back
            changed = True
        if changed and live:
            # live it is decided with a few seconds: the queue confirms it with the whole file (Processor._verify_lang)
            self.data["detected"] = {"by": "live", "prob": round(float(prob or 0), 3)}
        if code == own and "mode" not in self.data:
            self.data["mode"] = "transcribe"
            self.data["mode_auto"] = True  # due to the language, not chosen: if the language changes, it is decided again
            changed = True
        return changed

    @property
    def lang_unconfirmed(self) -> bool:
        """Did the language come from a few seconds live and isn't yet confirmed with the complete file?"""
        return (self.data.get("detected") or {}).get("by") in ("live", "vivo")  # language-guard: ok

    def redetect(self, code: str) -> bool:
        """The queue, with the complete file, found a language different from the one detected live: what was
        recognized is no good (it is deleted) and is redone in the right one. True if it changed."""
        with self._lock:
            self.data.pop("detected", None)
            if code == self.lang or not _LANG_CODE.fullmatch(code or ""):
                return False
            self._clear()
            self.data["lang"] = code
            if self.data.pop("mode_auto", None):
                self.data.pop("mode", None)  # the mode had been decided by the wrong language
            return True

    def _clear(self):
        """Deletes what was recognized (with the lock held). What the person wrote stays in `carry` until the
        new sentences exist (_corrected, settle)."""
        carry = list(self.data.get("carry") or [])  # deleted again before finishing: what isn't placed yet stays
        for s in self.segments:
            carry += self._written(s)
        self.data.update(segments=[], covered=[], comments={})
        if carry:
            self.data["carry"] = carry

    def _written(self, s: dict) -> list[dict]:
        """What the person wrote in a sentence that is going away: comments and corrections, in each target language."""
        out = []
        notes = self.comments.get(str(s["id"])) or []
        fixed = s.get("translation") if s.get("manual") else None
        if notes or fixed:
            out.append({"start": s["start"], "end": s["end"], "text": s["text"], "comments": notes,
                        "manual": fixed, "target": self.target})
        for code, x in (s.get("alt") or {}).items():  # those made with another target language (use_target)
            if x.get("tr_model") == "manual" and x.get("translation"):
                out.append({"start": s["start"], "end": s["end"], "text": s["text"], "comments": [],
                            "manual": x["translation"], "target": code})
        return out

    def restart(self):
        """«Transcribe again»: the video is processed again from its audio. What the person wrote is kept:
        names and voices from «People» follow by number, and comments and hand-corrected translations stay
        in `carry` until the new sentences exist (_corrected, settle)."""
        with self._lock:
            self._clear()
            self.data.update(run=self.run + 1, old_audio=self.data["next_id"])  # the voices up to this sentence are surplus (Processor)
            for k in ("people_pass", "final_pass", "final_pending", "final_fail", "final_room"):
                self.data.pop(k, None)

    @property
    def run(self) -> int:
        """How many times it was transcribed again: what was still in progress from the previous time is discarded."""
        return int(self.data.get("run") or 0)

    def _corrected(self, seg: dict, carry: list[dict]):
        """A hand-corrected translation goes back to the new sentence if it says almost the same as the corrected one (if
        it now says more, the correction would lose a part): before its voice, so it is dubbed with it."""
        for c in carry:
            if (c.get("manual") and c.get("target") == self.target and self.translates
                    and min(c["end"], seg["end"]) > max(c["start"], seg["start"])
                    and _alike(c["text"], seg["text"])):
                seg.update(translation=c["manual"], tr_model="manual", manual=True)
                c["manual"] = None
                return

    def _place(self, c: dict, seg_id: int):
        """What was left of a previous sentence, as comments of the new one."""
        notes = list(c.get("comments") or [])
        if c.get("manual"):
            notes.append({"id": uuid.uuid4().hex[:8], "created": time.time(), "updated": None,
                          "text": i18n.t("Previous correction: {es}", es=c["manual"])})
        if notes:
            self.comments.setdefault(str(seg_id), []).extend(notes)

    def settle(self) -> bool:
        """The video finished being redone: each comment moves to the new sentence of that moment, and a correction whose
        sentence changed stays there as a comment. True if something was placed."""
        with self._lock:
            carry = self.data.get("carry")
            if not carry or not self.segments:
                return False
            for c in carry:
                mid = (c["start"] + c["end"]) / 2
                near = min(self.segments, key=lambda s: max(s["start"] - mid, mid - s["end"], 0))
                self._place(c, near["id"])
            self.data.pop("carry")
        return True

    def set_mode(self, mode: str) -> bool:
        """Translate or only transcribe. Deletes nothing: what was recognized serves both modes."""
        if mode not in MODES or mode == self.data.get("mode"):
            return False
        with self._lock:
            self.data["mode"] = mode
            self.data.pop("mode_auto", None)
        return True

    @property
    def segments(self) -> list[dict]:
        return self.data["segments"]

    @property
    def covered(self) -> list[list[float]]:
        return self.data["covered"]

    def add_segment(self, start: float, end: float, text: str,
                    translation: str | None, tr_model: str | None = None) -> tuple[dict | None, list[int]]:
        """Inserts a sentence; replaces those that overlap. Returns (new, deleted ids), or (None, []) if it is again what
        a hand-corrected one says: that one stays («Transcribe again» is what redoes it). If the new one says quite a bit
        more, it goes in (the rest would never be heard) and what the person wrote moves to it."""
        if self.transcribe_only:
            translation, tr_model = None, None
        keep, gone = [], []
        with self._lock:
            for s in self.segments:
                overlap = min(end, s["end"]) - max(start, s["start"])
                shorter = max(1e-3, min(end - start, s["end"] - s["start"]))
                (gone if overlap / shorter > 0.5 else keep).append(s)
            fixed = [[max(start, s["start"]), min(end, s["end"])] for s in gone if s.get("manual")]
            if fixed and (end - start) - sum(b - a for a, b in merge_ranges(fixed, 0)) <= SAME_SPOT_S:
                return None, []
            self.data["next_id"] += 1
            seg = {"id": self.data["next_id"], "start": start, "end": end,
                   "text": text, "translation": translation, "tr_model": tr_model}
            for s in gone:  # the same sentence: what was corrected for other target languages keeps waiting in it
                if _alike(s["text"], text):
                    for code in [c for c, x in (s.get("alt") or {}).items() if x.get("tr_model") == "manual"]:
                        x = s["alt"].pop(code)
                        seg.setdefault("alt", {}).setdefault(
                            code, {"translation": x.get("translation"), "tr_model": "manual", "manual": True})
            old = [c for s in gone for c in self._written(s)]
            self._corrected(seg, old + (self.data.get("carry") or []))
            for s in gone:
                self.comments.pop(str(s["id"]), None)
            for c in old:
                self._place(c, seg["id"])
            keep.append(seg)
            keep.sort(key=lambda s: s["start"])
            self.data["segments"] = keep
        return seg, [s["id"] for s in gone]

    def stale(self, tr_model: str) -> list[dict]:
        """Sentences untranslated or translated with another model (none if only transcribing). Those corrected by hand in
        the sentence editor (`manual`) never: their translation is the person's."""
        if self.transcribe_only:
            return []
        return [s for s in self.segments if s.get("tr_model") != tr_model and not s.get("manual")]

    def set_translation(self, seg_id: int, translation: str | None, tr_model: str, target: str | None = None) -> bool:
        """Saves the sentence's translation. tr_model "manual": the person corrected it. An automatic one never overwrites
        a hand-corrected one (False): the batch may have been requested before the correction and answered after. target:
        the language it was requested in; if another was chosen meanwhile, it isn't saved as if it were of that one."""
        with self._lock:
            if target and target != self.target:
                return False
            for s in self.segments:
                if s["id"] == seg_id:
                    if s.get("manual") and tr_model != "manual":
                        return False
                    s["translation"], s["tr_model"] = translation, tr_model
                    if tr_model == "manual":
                        s["manual"] = True
                    s.pop("fit", None)  # the shortened one (vt/fit.py) and the revision (vt/revise.py) were of the previous translation
                    s.pop("rev", None)
                    return True
        return False

    def add_covered(self, a: float, b: float):
        if b - a > 0.05:
            with self._lock:
                self.data["covered"] = merge_ranges(self.covered + [[a, b]])

    def uncover(self, a: float, b: float):
        """Removes [a, b] from what was reviewed: the queue transcribes it again (a recording whose sound was completed
        with the backup: live that stretch arrived silent and was taken as reviewed with no voice)."""
        out = []
        for x, y in self.covered:
            if y <= a or x >= b:
                out.append([x, y])
                continue
            if x < a:
                out.append([x, a])
            if y > b:
                out.append([b, y])
        self.data["covered"] = [r for r in out if r[1] - r[0] > 0.05]

    def save(self) -> bool:
        """False: its file no longer belongs here (retire) and it wasn't saved."""
        # the disk has its own lock: correcting a sentence doesn't wait for the previous save to finish
        with self._disk:
            return self._write()

    def _write(self) -> bool:
        with self._lock:
            self.data["updated"] = time.time()
            # it can be saved from another thread while the loop changes it: dumps retries (vt/jsonio.py)
            text = jsonio.dumps(self.data, 1)
        if self.deleted:
            return False
        # whole or nothing, also if the power goes out (vt/jsonio.py); no .bak: the fsync is enough and it doesn't duplicate 1 MB
        jsonio.write_atomic(self.path, text)
        return True

    def retire(self, save: bool = False):
        """Its file is going away (deleted, to the trash or to another library): from here on nobody writes it again.
        Waits for the save in progress, which would otherwise create it again. save: first, the latest changes."""
        with self._disk:
            if save and not self._saved():
                self._write()
            self.deleted = True

    def _saved(self) -> bool:
        """Does its file already say the same? (saving again waits for the disk: with thousands of videos it shows)"""
        try:
            with self._lock:
                return self.path.read_bytes() == jsonio.dumps(self.data, 1).encode("utf-8")
        except OSError:
            return False

    def public(self) -> dict:
        segs = [{k: v for k, v in x.items() if k != "alt"} for x in self.segments]  # other languages: they don't travel
        return {"id": self.data["id"], "segments": segs, "covered": self.covered, "target": self.target,
                "comments": self.comments, "lang": self.lang, "mode": self.mode, "translates": self.translates,
                "detecting": self.detecting, "speaker_names": self.data.get("speaker_names") or {},
                "voice_map": self.data.get("voice_map") or {}, "summary": self.data.get("summary")}

    # ------------------------------------------------- comments per sentence
    @property
    def comments(self) -> dict:
        """sentence id (text) → [{id, text, created, updated}]"""
        return self.data.setdefault("comments", {})

    def add_comment(self, seg_id: int, text: str) -> dict:
        c = {"id": uuid.uuid4().hex[:8], "text": text.strip()[:4000], "created": time.time(), "updated": None}
        self.comments.setdefault(str(seg_id), []).append(c)
        return c

    def edit_comment(self, seg_id: int, cid: str, text: str):
        for c in self.comments.get(str(seg_id), []):
            if c["id"] == cid:
                c.update(text=text.strip()[:4000], updated=time.time())

    def delete_comment(self, seg_id: int, cid: str):
        key = str(seg_id)
        items = [c for c in self.comments.get(key, []) if c["id"] != cid]
        if items:
            self.comments[key] = items
        else:
            self.comments.pop(key, None)


class LiveTranscript(Transcript):
    """Live subtitles over any window (desktop app): what plays on the computer is recognized and
    translated, but nothing is saved. It has no file, enters no library nor the Store cache, and only
    keeps the latest sentences (a session can last hours)."""

    ephemeral = True
    KEEP = 40

    def __init__(self, vid: str):
        super().__init__(None, {"id": vid, "name": "", "segments": [], "covered": [], "next_id": 0,
                                "created": time.time(), "detect": True, "target": langs.target()})

    def add_segment(self, start, end, text, translation, tr_model=None):
        seg, removed = super().add_segment(start, end, text, translation, tr_model)
        self.data["segments"] = self.data["segments"][-self.KEEP:]
        return seg, removed

    def add_covered(self, a: float, b: float):
        super().add_covered(a, b)
        self.data["covered"] = self.data["covered"][-self.KEEP:]

    def save(self) -> bool:
        return True  # never written to disk


# Does the app translate? (Settings › Usage; vt/app.py connects it to the preference). With «Transcribe and summarize»,
# no video is translated or dubbed, even if it had that chosen: what was done is kept and resumes when switching back.
TRANSLATION = lambda: True  # noqa: E731


class Store:
    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self._cache: dict[str, Transcript] = {}
        # the queue, the downloads and the tabs open at the same time: a single object per video
        self._open_lock = threading.RLock()
        self._leaving: dict[str, Transcript | None] = {}  # their files are moving (leaving)

    def open(self, vid: str, name: str = "") -> Transcript:
        if not _SAFE_ID.fullmatch(vid):
            raise ValueError("invalid video id")
        t = self._cache.get(vid)
        if t is not None:
            return t
        with self._open_lock:
            if vid in self._cache:
                return self._cache[vid]
            if vid in self._leaving:  # it can be viewed, not saved: a new one would stay in the folder it is leaving
                t = self._leaving[vid]
                if t is None:
                    t = self._leaving[vid] = Transcript(self.root / f"{vid}.json", self._blank(vid, name))
                    t.deleted = True
                return t
            path = self.root / f"{vid}.json"
            data = None
            if path.exists():
                try:
                    raw = jsonio.parse(path.read_bytes().decode("utf-8-sig"))
                    data = clean.transcript(raw, vid)
                    own = str(raw.get("id") or vid)
                except ValueError:  # damaged (a power cut with an earlier version): set aside and started over
                    jsonio.note(path, "broken", jsonio.set_aside([path]), kind="transcript", video=vid,
                                detail="the transcript is redone in the queue")
            if data is None:
                data = self._blank(vid, name)
            elif own != vid and own.lower() == vid.lower():
                # on Windows «A.json» and «a.json» are the same file: opened both ways, one would overwrite the other
                raise ValueError("invalid video id")
            t = Transcript(path, data)
            t.repair()
            t.use_target(langs.target())
            self._cache[vid] = t
            return t

    @staticmethod
    def _blank(vid: str, name: str) -> dict:
        # the language is detected with the first thing recognized (or chosen by whoever imports)
        return {"id": vid, "name": name, "segments": [], "covered": [],
                "next_id": 0, "created": time.time(), "detect": True, "target": langs.target()}

    @contextmanager
    def leaving(self, vids: list[str], save: bool | str = False, busy=lambda vid: False):
        """Reserves those videos while their files are moved (to another library, to the trash or back) and returns the
        ones it got: one already reserved by another operation, or in use (busy), isn't touched. Until the end nobody
        opens a new transcript in its place: it would be empty and would later overwrite the good one.
        save: the latest is saved first; with "must", one that couldn't be saved (disk full) stays where it is."""
        with self._open_lock:
            mine = {v: self._cache.pop(v, None) for v in dict.fromkeys(vids) if v not in self._leaving}
            self._leaving.update(mine)

        def leave(v):
            with self._open_lock:
                self._leaving.pop(v, None)
                if (t := mine.pop(v)) and not t.deleted:  # it didn't leave: it is still the open one
                    self._cache[v] = t
        try:
            for v, t in list(mine.items()):
                if busy(v):  # with the video already reserved: whoever starts now sees it busy
                    leave(v)
                elif t:
                    try:
                        t.retire(bool(save))
                    except OSError as e:
                        print(f"[transcript] {v}: could not be saved before moving it: {e}", flush=True)
                        leave(v) if save == "must" else t.retire()
            yield set(mine)
        finally:
            for v in list(mine):
                leave(v)

    def away(self, vid: str | None = None) -> bool:
        """Are its files being moved? Without vid: those of any video."""
        return vid in self._leaving if vid else bool(self._leaving)

    def retarget(self, code: str) -> list[str]:
        """The target language changed: the open transcripts switch to it in memory (they are saved with the
        next change; opening one from disk also switches it). Those not open switch when opened.
        Returns the ids that changed. Without saving here: with thousands of videos open (the cards read their
        progress) it would be thousands of files written at once."""
        return [vid for vid, t in list(self._cache.items()) if t.use_target(code)]

    def forget(self, vid: str):
        """Releases the open transcript."""
        with self._open_lock:
            t = self._cache.pop(vid, None)
        if t:
            t.retire()

    def delete(self, vid: str):
        if not _SAFE_ID.fullmatch(vid):
            return
        with self._open_lock:
            t = self._cache.pop(vid, None)
        if t:
            t.retire()
        (self.root / f"{vid}.json").unlink(missing_ok=True)
        (self.root / f"{vid}.screen.json").unlink(missing_ok=True)  # on-screen text (vt/screentext.py)
        (self.root / f"{vid}.agent.json").unlink(missing_ok=True)   # conversation with the agent (vt/agentsvc.py)
