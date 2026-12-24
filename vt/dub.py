"""Dubbing: voice in Spanish with the voice of each person in the video.

Per sentence:
  1. voiceprint → person (SpeakerTracker); their audio improves their reference
  2. TTS cloning that person's reference (or the most similar one)
  3. at its natural pace; if it doesn't fit before the next sentence, a bit faster and then WSOLA (up to ×1.25)
  4. loudness matched to the original voice
  5. WAV in data/audio/<video>/<sentence>.wav — on replay, it plays in sync

The references are saved in <library>/voices/<video>/ so the video can be reopened and
continue with the same voices (the folder comes from the transcript: <library>/transcripts/).
"""

import re
import threading
from pathlib import Path

import numpy as np

from . import clean, jsonio
from .jsonio import write_json
from .audiofx import active_rms_db, fade, match_loudness, read_wav, time_stretch, trim_silence, trim_tail, write_wav
from .speakers import SR, SpeakerEmbedder, SpeakerTracker

# how much the engine can speed up a sentence that doesn't fit (any faster sounds rushed; what's still missing is
# compressed by WSOLA up to Dubber.max_rate). Those that don't fit at natural pace are shortened by vt/fit.py after the video.
MAX_SPEEDUP = 1.15


def speakable(text: str) -> str:
    """The text as it's spoken: without formatting marks (the model sometimes writes *prompt* or `code`: the voice read
    the asterisks or stumbled) and with digits stuck to letters split apart («Llama2» → «Llama 2»)."""
    t = re.sub(r"(?<=\w)_(?=\w)", " ", text)  # snake_case is said «snake case»
    t = re.sub(r"[*_`]+", "", t)
    t = re.sub(r"(?<=[A-Za-zÁÉÍÓÚáéíóúñ])(?=\d)", " ", t)
    return re.sub(r"\s+", " ", t).strip()


class VideoVoices:
    """A video's people and references, persisted to disk."""

    def __init__(self, root: Path, vid: str, state: dict | None):
        self.dir = root / vid
        self.dir.mkdir(parents=True, exist_ok=True)
        self.tracker = SpeakerTracker(state=state)
        self.short: list[tuple[int, np.ndarray]] = []
        self.meta_path = self.dir / "voices.json"
        self.meta: dict[str, dict] = {}
        # damaged and with no good copy: it's set aside and the voices are chosen again (vt/jsonio.py)
        # held by another program: Unreadable (this video's voice waits) instead of choosing new voices on top
        self.meta = clean.voices(jsonio.load_or_fail(self.meta_path, {}, check=lambda d: isinstance(d, dict))[0])
        if self.meta:
            for k, v in self.meta.items():
                wav = jsonio.inside(self.dir, v["file"])
                if wav and wav.exists():  # the saved reference comes back as a single fragment
                    try:
                        x, _ = read_wav(wav)
                    except Exception as e:  # noqa: BLE001  damaged: that person picks their voice again when they're heard
                        print(f"[voice] {vid}: could not read {wav.name} ({type(e).__name__})", flush=True)
                        continue
                    self.tracker.refs[self.tracker.resolve(int(k))] = [(v.get("score", 3.0), x, v.get("text", ""))]

    def add(self, spk: int, audio: np.ndarray, text: str) -> bool:
        if not self.tracker.add_reference(spk, audio, text):
            return False
        self.save_reference(spk)
        return True

    def save_reference(self, spk: int) -> str:
        """Writes the person's current reference to a new file (the engine doesn't reuse the old voice)."""
        spk = int(spk)  # it goes in the file name, and merged people come from the transcript
        x, ref_text = self.tracker.reference(spk)
        version = int(self.meta.get(str(spk), {}).get("version", 0)) + 1
        name = f"spk{spk}_v{version}.wav"  # new name: the engine doesn't reuse the old voice
        write_wav(self.dir / name, x, SR)
        # the previous version is kept: the voice process may be reading it right now
        keep = {name, f"spk{spk}_v{version - 1}.wav"}
        for old in self.dir.glob(f"spk{spk}_v*.wav"):
            if old.name not in keep:
                try:
                    old.unlink(missing_ok=True)
                except OSError:  # in use (Windows): deleted on the next version
                    pass
        self.meta[str(spk)] = {"file": name, "version": version, "text": ref_text,
                               "score": float(max(r[0] for r in self.tracker.refs[spk]))}
        write_json(self.meta_path, self.meta)
        return name

    def ref_for(self, spk: int | None) -> tuple[str | None, str | None]:
        v = self.tracker.voice_for(spk)
        m = self.meta.get(str(v)) if v is not None else None
        if not m and v is not None:  # merged people: the reference may be under the absorbed id
            m = next((x for k, x in self.meta.items() if k.isdigit() and self.tracker.voice_for(int(k)) == v), None)
        wav = jsonio.inside(self.dir, m["file"]) if m else None
        if not wav:
            return None, None
        return str(wav), m["text"]


class Dubber:
    def __init__(self, tts, data_root: Path, max_rate: float = 1.25):
        self.tts = tts
        self.embedder = SpeakerEmbedder()
        self.audio_root = data_root / "audio"
        self.voice_root = data_root / "voices"
        self.max_rate = max_rate
        # a person who speaks slowly: a sentence with time to spare is asked for up to 45% more (without exceeding what
        # the person speaks). In the 40 sentences with the most silence from two videos, original undubbed voice dropped from
        # 35% to 19% and naturalness didn't drop (UTMOS 2.97 → 3.08; Whisper with no extra words; tools/lab/follow_pauses.py)
        self.max_slowdown = 1.45
        # voice parameters (performance profiles lower the steps on small computers)
        self.tts_params = {"num_step": 16}
        self.timing = "natural"  # "fixed": the duration of the original sentence (the previous policy, for the lab)
        self._videos: dict[str, VideoVoices] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _root(tr) -> Path:
        """The video's library folder (that of its transcript)."""
        return Path(tr.path).parent.parent

    def voices(self, tr) -> VideoVoices:
        vid = tr.data["id"]
        if vid not in self._videos:
            self._videos[vid] = VideoVoices(self._root(tr) / "voices", vid, tr.data.get("speakers"))
        return self._videos[vid]

    def forget(self, vid: str):
        """The video changed library (its voices are in another folder)."""
        self._videos.pop(vid, None)

    def _person(self, tr, pid: str) -> tuple[str | None, str | None]:
        """A person's voice saved in the library (vt/vaults.py)."""
        d = self._root(tr) / "people"
        try:
            items = jsonio.parse((d / "people.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None, None
        p = next((x for x in items if x.get("id") == pid), None)
        f = jsonio.inside(d, p.get("file")) if p else None
        return (str(f), p.get("text", "")) if f and f.exists() else (None, None)

    def identify(self, tr, seg: dict, audio: np.ndarray | None) -> int | None:
        """Assigns a person to the sentence (CPU, ~10 ms) and improves their reference."""
        with self._lock:
            vv = self.voices(tr)
            if audio is None:
                return seg.get("speaker")
            dur = seg["end"] - seg["start"]
            emb = self.embedder.embed(audio)
            spk, _ = vv.tracker.assign(emb, dur)
            if emb is not None and dur < vv.tracker.min_new_s:
                vv.short.append((seg["id"], emb))  # it's reviewed once the voiceprints mature
                vv.short = vv.short[-40:]
            if spk is None:  # too short for a voiceprint: same person as before
                prev = [x for x in tr.segments if x["start"] < seg["start"] and x.get("speaker") is not None]
                return prev[-1]["speaker"] if prev else None
            if spk is not None and dur >= vv.tracker.min_new_s and not tr.data.get("people_pass"):
                vv.add(spk, audio, seg["text"])  # after the final pass (vt/finish.py) each person's voice stays fixed
            tr.data["speakers"] = vv.tracker.state()
            return vv.tracker.resolve(spk)

    def relabel(self, tr) -> list[dict]:
        """Checks the recent short sentences against the current voiceprints.

        A person who starts with short sentences ("Good evening.") stays assigned
        to another one until they say something long; then their short sentences get corrected.
        Returns the sentences that changed person (they need to be dubbed again)."""
        with self._lock:
            vv = self.voices(tr)
            tk = vv.tracker
            cents = tk.confirmed()  # people with only short sentences are provisional
            if not cents or not vv.short:
                return []
            by_id = {x["id"]: x for x in tr.segments}
            changed = []
            for sid, e in vv.short:
                seg = by_id.get(sid)
                if seg is None:
                    continue
                sims = sorted(((float(c @ e), i) for i, c in cents), reverse=True)
                best, cur = sims[0][1], tk.resolve(seg.get("speaker"))
                cur_sim = next((v for v, i in sims if i == cur), -1.0)
                if best != cur and sims[0][0] - cur_sim > 0.08:
                    seg["speaker"] = best
                    changed.append(seg)
            return changed

    def slot(self, tr, seg: dict) -> float:
        """Available room: up to the start of the next sentence (if it already exists)."""
        nxt = min((x["start"] for x in tr.segments if x["start"] > seg["start"] + 0.05), default=None)
        if nxt is not None:
            return max(0.4, nxt - seg["start"] - 0.08)
        return (seg["end"] - seg["start"]) + 0.3

    def target_duration(self, seg: dict, slot: float) -> float:
        """Previous policy (timing="fixed", only for comparing in tools/lab/timed_dub.py): the duration of the
        original sentence (+5%), without exceeding ~20 characters/s and without going past the available room."""
        text = seg.get("translation") or ""
        base = (seg["end"] - seg["start"]) * 1.05
        need = len(text) / 20.0
        return round(float(np.clip(max(base, need), 0.5, max(slot, 0.5))), 2)

    def max_duration(self, slot: float) -> float:
        """Limit given to the engine: the room up to the next sentence. At its natural pace, if it fits; otherwise it speaks
        faster up to MAX_SPEEDUP and whatever is still missing is compressed by WSOLA (up to max_rate)."""
        return round(max(slot, 0.4), 2)

    def synthesize(self, tr, seg: dict, orig_db: float | None = None, slot: float | None = None,
                   ref_override: tuple[str, str] | None = None, name_suffix: str = "") -> dict | None:
        """Generates the sentence's audio in the target language. Returns the info to save, with the text it said: if the
        sentence changed in the meantime, it doesn't match its own and is dubbed again.
        ref_override: (wav, text) that replaces the person's reference (e.g. the original sentence itself, to
        carry over its intonation; tools/lab/dub_quality.py measures it). name_suffix: another file for the same sentence
        (the sentence editor's takes, «.t1», «.t2»…), without overwriting the voice that's playing."""
        text = seg.get("translation")
        if not text:
            return None
        vv = self.voices(tr)
        spk, target = seg.get("speaker"), tr.target  # like the text: they can change while it's being generated
        chosen = (tr.data.get("voice_map") or {}).get(str(spk))  # «People»: use another person's voice
        ref = None
        if isinstance(chosen, str) and chosen.startswith("p:"):  # a person saved in the library
            ref, ref_text = self._person(tr, chosen[2:])
        if ref_override:
            ref, ref_text = ref_override
        if ref is None:
            ref, ref_text = vv.ref_for(int(chosen) if chosen not in (None, "") and str(chosen).isdigit() else spk)
        slot = slot or self.slot(tr, seg)
        timing = {}
        if self.timing == "fixed":
            timing["duration"] = self.target_duration(seg, slot)
        elif self.tts.engine == "omnivoice":
            timing = {"max_duration": self.max_duration(slot), "max_speedup": MAX_SPEEDUP}
            if self.max_slowdown > 1:
                timing["max_slowdown"] = self.max_slowdown
                timing["speech"] = round(seg["end"] - seg["start"], 2)
        else:  # engines without a duration estimator: the old limit
            timing["duration"] = self.target_duration(seg, slot)
        y, sr, gpu = self.tts.synth(speakable(text), ref=ref, ref_text=ref_text, lang=target, clean_ref="auto",
                                    **timing, **self.tts_params)
        natural = (getattr(self.tts, "last", None) or {}).get("natural")
        y = trim_tail(trim_silence(y, sr, pad_s=0.03), sr)  # and the room noise the cloned voice leaves at the end
        room = slot
        dur = len(y) / sr
        rate = 1.0
        if dur > room * 1.02:  # the translation didn't fit: it's compressed without changing the pitch
            rate = min(dur / room, self.max_rate)
            y = time_stretch(y, sr, rate)
        level = float(np.clip(orig_db if orig_db is not None else -20.0, -26.0, -14.0))
        y = fade(match_loudness(y, sr, level), sr)
        out = self._root(tr) / "audio" / tr.data["id"]
        out.mkdir(parents=True, exist_ok=True)
        name = f"{int(seg['id'])}.{target}{name_suffix}.wav"  # one per target language (those of other languages are kept)
        write_wav(out / name, y, sr)
        info = {"file": f"{tr.data['id']}/{name}", "dur": round(len(y) / sr, 3), "rate": round(rate, 3),
                "gpu": round(gpu, 2), "engine": self.tts.engine, "text": text, "voice": spk, "slot": round(slot, 2),
                "ref": Path(ref).name if ref else None}  # the final pass redubs what was done with a different reference
        if natural:  # at its pace it would have lasted this: >1 = it was sped up to fit (vt/fit.py shortens those sentences)
            info["natural"] = natural
        return info

    @staticmethod
    def loudness(audio: np.ndarray | None) -> float | None:
        return active_rms_db(audio, SR) if audio is not None and len(audio) > SR * 0.3 else None
