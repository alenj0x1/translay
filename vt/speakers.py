"""Online diarization: who speaks in each sentence, and their reference voice.

* `fbank`: Kaldi-like mel filter bank (80 bands, 25/10 ms), our own.
* `SpeakerEmbedder`: 256-dimension voiceprint with WeSpeaker ResNet34
  (ONNX, CPU, ~10 ms per sentence).
* `SpeakerTracker`: groups sentences by person incrementally (cosine
  similarity against centroids) and gathers, per person, the best fragments of their
  original voice — the longest and cleanest — to clone it in Spanish.
"""

import numpy as np

from . import modelusage
from .audiofx import denoise, snr_estimate, trim_silence

SR = 16000


def _mel_banks(n_mels=80, n_fft=512, sr=SR, low=20.0, high=None):
    high = high or sr / 2
    mel = lambda f: 1127.0 * np.log(1 + f / 700.0)  # noqa: E731
    m_lo, m_hi = mel(low), mel(high)
    centers = np.linspace(m_lo, m_hi, n_mels + 2)
    fft_mel = mel(np.arange(n_fft // 2 + 1) * sr / n_fft)
    banks = np.zeros((n_mels, n_fft // 2 + 1))
    for i in range(n_mels):
        l, c, r = centers[i], centers[i + 1], centers[i + 2]
        up = (fft_mel - l) / (c - l)
        down = (r - fft_mel) / (r - c)
        banks[i] = np.maximum(0, np.minimum(up, down))
    return banks


_BANKS = _mel_banks()


def fbank(x: np.ndarray) -> np.ndarray:
    """Kaldi Fbank (snip_edges, hamming, preemphasis 0.97, power, log)."""
    x = x.astype(np.float64) * 32768.0
    win, hop, n_fft = 400, 160, 512
    if len(x) < win:
        return np.zeros((0, 80), np.float32)
    k = 1 + (len(x) - win) // hop
    idx = np.arange(win)[None, :] + hop * np.arange(k)[:, None]
    fr = x[idx]
    fr = fr - fr.mean(axis=1, keepdims=True)
    fr = np.concatenate([fr[:, :1] * (1 - 0.97), fr[:, 1:] - 0.97 * fr[:, :-1]], axis=1)
    fr = fr * np.hamming(win)
    spec = np.abs(np.fft.rfft(fr, n=n_fft, axis=1)) ** 2
    feats = np.log(np.maximum(spec @ _BANKS.T, np.finfo(np.float32).eps))
    feats -= feats.mean(axis=0, keepdims=True)  # CMN
    return feats.astype(np.float32)


# A long voice reference makes cloning very slow when Whisper also
# occupies the GPU (measured: 15 s → 61 s per sentence; 9 s → 4 s). OmniVoice recommends 3–10 s.
MAX_CLIP_S = 8.0


# A reference is never trimmed: if the text doesn't match the audio exactly, the
# engine "continues" the reference and the generated voice drags the leftover words along (you
# could hear "and so" or "stands" in every dubbed sentence). Only complete sentences of up to
# MAX_CLIP_S are used; a longer one (up to MAX_FALLBACK_S) only if the person has no other yet.
MAX_FALLBACK_S = 12.0


class SpeakerEmbedder:
    REPO = "onnx-community/wespeaker-voxceleb-resnet34-LM"

    def __init__(self):
        import onnxruntime as ort
        from huggingface_hub import hf_hub_download

        path = hf_hub_download(self.REPO, "onnx/model.onnx")
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        self.sess = ort.InferenceSession(path, opts, providers=["CPUExecutionProvider"])

    def embed(self, x: np.ndarray) -> np.ndarray | None:
        modelusage.mark(self.REPO)
        if len(x) < SR * 0.6:
            return None
        f = fbank(x)
        e = self.sess.run(None, {"input_features": f[None]})[0][0]
        return e / (np.linalg.norm(e) + 1e-9)


class SpeakerTracker:
    """Incremental clustering. Serializable state to persist it per video."""

    def __init__(self, threshold: float = 0.30, min_new_s: float = 1.6, short_new: float = 0.15,
                 max_ref_s: float = 9.0, state: dict | None = None):
        self.threshold = threshold
        self.short_new = short_new
        self.merge_th = 0.5
        self.alias: dict[int, int] = {}
        self.min_new_s = min_new_s
        self.max_ref_s = max_ref_s
        self.speakers: list[dict] = []  # {id, sum, n}
        if state:
            self.alias = {int(k): v for k, v in state.get("alias", {}).items()}
            for s in state.get("speakers", []):
                self.speakers.append({"id": s["id"], "sum": np.array(s["sum"], np.float32), "n": s["n"],
                                      "long": s.get("long", 1)})
        self.refs: dict[int, list[tuple[float, np.ndarray, str]]] = {}
        self._next = (state or {}).get("next", len(self.speakers))

    def state(self) -> dict:
        return {"speakers": [{"id": s["id"], "sum": s["sum"].round(5).tolist(), "n": s["n"],
                              "long": int(s.get("long", 0))}
                             for s in self.speakers],
                "alias": {str(k): v for k, v in self.alias.items()},
                "next": self._next}

    def assign(self, emb: np.ndarray | None, dur: float = 3.0) -> tuple[int | None, float]:
        """Returns (person id, similarity). Without a reliable voiceprint: (None, 0).

        Short sentences (< `min_new_s`) give unreliable voiceprints: they never create
        a new person unless they don't resemble anyone (< `short_new`), and
        they never modify centroids: they are assigned to the most similar one.
        Centroids are weighted by duration (long sentences weigh more).
        """
        if emb is None:
            return None, 0.0
        best, sim = None, -1.0
        for s in self.speakers:
            c = s["sum"] / (np.linalg.norm(s["sum"]) + 1e-9)
            v = float(c @ emb)
            if v > sim:
                best, sim = s, v
        short = dur < self.min_new_s
        if short and best is not None and sim >= self.short_new:
            return best["id"], sim  # doesn't touch the centroid
        if best is None or sim < (self.short_new if short else self.threshold):
            best = {"id": self._next, "sum": np.zeros_like(emb), "n": 0}
            self._next += 1
            self.speakers.append(best)
            sim = 1.0
        best["sum"] = best["sum"] + emb * min(dur, 6.0)
        best["n"] += 1
        best["long"] = int(best.get("long", 0)) + int(dur >= self.min_new_s)
        return self._merge(best)["id"], sim

    def confirmed(self) -> list[tuple[int, np.ndarray]]:
        """(id, centroid) of the people with at least one long sentence."""
        return [(s["id"], self._centroid(s)) for s in self.speakers if s.get("long", 0) > 0]

    def _centroid(self, s: dict) -> np.ndarray:
        return s["sum"] / (np.linalg.norm(s["sum"]) + 1e-9)

    def _merge(self, s: dict) -> dict:
        """Joins `s` with another person if their voiceprints are already almost the same."""
        c = self._centroid(s)
        for o in self.speakers:
            if o is not s and float(self._centroid(o) @ c) > self.merge_th:
                keep, drop = (o, s) if o["id"] < s["id"] else (s, o)
                keep["sum"] = keep["sum"] + drop["sum"]
                keep["n"] += drop["n"]
                keep["long"] = keep.get("long", 0) + drop.get("long", 0)
                self.speakers.remove(drop)
                self.alias[drop["id"]] = keep["id"]
                self.refs.setdefault(keep["id"], []).extend(self.refs.pop(drop["id"], []))
                return keep
        return s

    def resolve(self, spk: int | None) -> int | None:
        while spk in self.alias:
            spk = self.alias[spk]
        return spk

    def voice_for(self, spk: int | None) -> int | None:
        """Person whose reference to use: their own, or the most similar one that has a reference."""
        spk = self.resolve(spk)
        if spk is None or self.refs.get(spk):
            return spk
        me = next((s for s in self.speakers if s["id"] == spk), None)
        cands = [s for s in self.speakers if self.refs.get(s["id"])]
        if me is None or not cands:
            return None
        c = self._centroid(me)
        return max(cands, key=lambda o: float(self._centroid(o) @ c))["id"]

    def add_reference(self, spk: int, x: np.ndarray, text: str = "") -> bool:
        """Keeps the fragment if it improves the reference. True if the reference changed."""
        x = trim_silence(x, SR)
        dur = len(x) / SR
        if dur < 1.0:
            return False
        refs = self.refs.setdefault(spk, [])
        if dur > MAX_CLIP_S:  # long sentence: only as a last resort, whole
            if refs or dur > MAX_FALLBACK_S:
                return False
        else:  # a sentence of normal length replaces the last-resort one
            refs[:] = [r for r in refs if len(r[1]) / SR <= MAX_CLIP_S]
        score = min(dur, 6.0) * float(np.clip(snr_estimate(x, SR) / 30.0, 0.2, 1.0))
        total = sum(len(r[1]) for r in refs) / SR
        # with the reference already full it is only swapped for a clearly
        # better fragment: each change forces the engine to recompute the voice (1–2 s of GPU)
        # (with 0.75 the reference fell below it on removing the extra fragment and changed again: 203 versions
        # in one video; from half the cap on, a clearly better fragment is already required)
        if total >= self.max_ref_s * 0.5 and score <= min(r[0] for r in refs) * 1.3:
            return False
        refs.append((score, x, text))
        refs.sort(key=lambda r: -r[0])
        while sum(len(r[1]) for r in refs) / SR > self.max_ref_s and len(refs) > 1:
            refs.pop()
        return True

    def reference(self, spk: int, clean: bool = False) -> tuple[np.ndarray, str] | None:
        """(reference audio, its transcript) of the person."""
        refs = self.refs.get(spk)
        if not refs:
            return None
        gap = np.zeros(int(SR * 0.15), np.float32)
        parts = []
        for r in refs:
            parts += [r[1], gap]
        x = np.concatenate(parts[:-1])
        text = " ".join(r[2] for r in refs if r[2])
        # the fine cleanup (DeepFilterNet) is done by the voice process; our own
        # gate takes away identity, so it is disabled by default
        return (denoise(x, SR) if clean and snr_estimate(x, SR) < 25 else x), text


# --------------------------------------------------------------- second pass
# When a video ends, people are grouped again with all the sentences in view (tools/lab/diarize.py):
# online, a person who starts with short sentences or a mixed voiceprint lumps everyone into one (Databricks: 3
# people → 1) or invents one with a single sentence (poteto: 2 → 3). Average linkage on cosine distance, cut at
# RECLUSTER_TH (0.5-0.7 gave the same on 3 of 4 videos; 0.6 merged two guests in Databricks), and groups with
# less than MIN_PERSON_S of voice go to the most similar large group.
RECLUSTER_TH = 0.5
MIN_PERSON_S = 20.0
# or at least this many sentences and seconds: an interviewer who only asks («And the price?») talks little, but in
# several sentences; an extra person by mistake is usually a single sentence (tools/lab/diarize.py)
MIN_PERSON_N, MIN_PERSON_N_S, MIN_PERSON_SIM = 3, 8.0, 0.5
# a group with less than SATELLITE_SHARE of another's time that resembles it SATELLITE_SIM or more is not another
# person: it's that person's sentences degraded by another microphone, echo or noise (tools/lab/diarize.py --channel)
SATELLITE_SIM, SATELLITE_SHARE = 0.7, 0.15


def embed_long(emb: SpeakerEmbedder, a: np.ndarray) -> np.ndarray | None:
    """Voiceprint of a sentence: long ones, as an average of 3 s windows (a single voiceprint mixes more)."""
    if len(a) <= 4.5 * SR:
        return emb.embed(a)
    w = [emb.embed(a[i:i + 3 * SR]) for i in range(0, len(a) - 2 * SR, 3 * SR)]
    w = [e for e in w if e is not None]
    if not w:
        return None
    e = np.mean(w, axis=0)
    return e / (np.linalg.norm(e) + 1e-9)


# The same person with another microphone (or in another room, or with background noise) can end up as two groups:
# their voiceprint changes from one stretch of the video to another. Two people in conversation take turns; the same
# person on two microphones doesn't alternate with themselves: one stretch ends and the other begins. So two groups
# are joined if they are at least SAME_SIM alike and their stretches barely mix (MAX_MIXED, see mixed). With a very
# degraded voice (echo and noise), its sentences resemble each other little (average linkage doesn't join them) even
# though their averages are almost the same: two groups that are SAME_ALWAYS or more alike are the same person even if
# they mix (two different people in conversation, in the library, reach 0.61; tools/lab/diarize.py --channels).
SAME_SIM = 0.5
MAX_MIXED = 0.15
SAME_ALWAYS = 0.75


def mixed(lab: np.ndarray, starts: np.ndarray, dur: np.ndarray, a: int, b: int) -> float:
    """How much groups a and b mix in time: with the best "one before, the other after" cut, the voice that
    ends up on the wrong side, over that of the smaller group. 0 = one stretch and then the other; two people who
    converse, close to 1. A few stray misassigned sentences barely move it (one isn't enough to "alternate")."""
    idx = [i for i in np.argsort(starts, kind="stable") if lab[i] in (a, b)]
    da = np.array([dur[i] if lab[i] == a else 0.0 for i in idx])
    db = np.array([dur[i] if lab[i] == b else 0.0 for i in idx])
    ca = np.concatenate([[0], np.cumsum(da)])
    cb = np.concatenate([[0], np.cumsum(db)])
    # cut after k sentences: a before and b after (a too much after the cut, b too much before), or the reverse
    wrong = np.minimum((ca[-1] - ca) + cb, (cb[-1] - cb) + ca)
    return float(wrong.min() / (min(ca[-1], cb[-1]) + 1e-9))


def merge_apart(lab: np.ndarray, E: np.ndarray, dur: np.ndarray, starts: np.ndarray | None) -> np.ndarray:
    """Joins the groups that are the same person with another microphone: almost identical, or similar and in
    different stretches of the video (if the times are known). One pair at a time, the most similar first: after
    each join it measures again (the joined group already alternates with whoever it was conversing with)."""
    lab = lab.copy()
    while True:
        ks = sorted(set(int(x) for x in lab))
        cent = {k: E[lab == k].mean(0) for k in ks}
        cent = {k: c / (np.linalg.norm(c) + 1e-9) for k, c in cent.items()}
        best = None
        for x, a in enumerate(ks):
            for b in ks[x + 1:]:
                s = float(cent[a] @ cent[b])
                if (best is None or s > best[0]) and (s >= SAME_ALWAYS or s >= SAME_SIM and starts is not None
                                                      and mixed(lab, starts, dur, a, b) <= MAX_MIXED):
                    best = (s, a, b)
        if best is None:
            break
        lab[lab == best[2]] = best[1]
    # consecutive numbers, the first person to speak first
    first = {int(k): int(np.flatnonzero(lab == k)[0]) for k in set(lab)}  # the voiceprints are in time order
    order = {k: n for n, k in enumerate(sorted(first, key=first.get))}
    return np.array([order[int(x)] for x in lab])


def recluster(E: np.ndarray, dur: np.ndarray, th: float = RECLUSTER_TH, min_s: float = MIN_PERSON_S,
              starts: np.ndarray | None = None) -> np.ndarray:
    """Group of each voiceprint (normalized rows of E, in time order). Average-linkage agglomerative clustering
    and then the same person with another microphone becomes one again (merge_apart); with starts (start of each
    sentence, in seconds) also the similar groups that talk in different stretches."""
    n = len(E)
    if n == 0:
        return np.zeros(0, int)
    groups = [[i] for i in range(n)]
    sim = (E @ E.T).astype(np.float64)
    np.fill_diagonal(sim, -9)
    size = np.ones(n)
    alive = np.ones(n, bool)
    while alive.sum() > 1:
        m = np.where(alive[:, None] & alive[None, :], sim, -9)
        i, j = np.unravel_index(np.argmax(m), m.shape)
        if 1 - m[i, j] >= th:
            break
        sim[i, :] = (sim[i, :] * size[i] + sim[j, :] * size[j]) / (size[i] + size[j])
        sim[:, i] = sim[i, :]
        sim[i, i] = -9
        size[i] += size[j]
        groups[i] += groups[j]
        alive[j] = False
        sim[j, :] = -9
        sim[:, j] = -9
    gs = [groups[k] for k in range(n) if alive[k]]
    secs = [float(dur[g].sum()) for g in gs]
    def unit(g):
        c = E[g].mean(0)
        return c / (np.linalg.norm(c) + 1e-9)
    big = [g for g, s in zip(gs, secs) if s >= min_s] or [gs[int(np.argmax(secs))]]
    # a small group that closely resembles a large one is that same person with a degraded voice (another microphone,
    # echo, noise): their sentences go back, one by one, to the most similar person
    sec = {id(g): s for g, s in zip(gs, secs)}
    for g in sorted(big, key=lambda g: sec[id(g)]):
        if any(b is not g and sec[id(g)] <= SATELLITE_SHARE * sec[id(b)] and float(unit(g) @ unit(b)) >= SATELLITE_SIM
               for b in big):
            big.remove(g)
    # few sentences, but a voice clearly different from all the large ones: also a person (the CES
    # interviewer: 0.04 similarity; stray pieces of one same person are 0.65 to 0.76 similar to them)
    for g, s in zip(gs, secs):
        if g not in big and len(g) >= MIN_PERSON_N and s >= MIN_PERSON_N_S and \
                max(float(unit(g) @ unit(b)) for b in big) < MIN_PERSON_SIM:
            big.append(g)
    big.sort(key=lambda g: min(g))  # the first person to speak stays first
    cents = [E[g].mean(0) / (np.linalg.norm(E[g].mean(0)) + 1e-9) for g in big]
    lab = np.zeros(n, int)
    for k, g in enumerate(big):
        lab[g] = k
    for g in gs:
        if g not in big:
            for i in g:
                lab[i] = int(np.argmax([float(c @ E[i]) for c in cents]))
    return merge_apart(lab, E, dur, starts) if len(big) > 1 else lab


def pick_reference(clips: list[tuple[np.ndarray, str, np.ndarray | None]], centroid: np.ndarray,
                   max_s: float = 9.0) -> tuple[list[tuple[float, np.ndarray, str]], float]:
    """The fixed reference of a person, chosen with the whole video in view: complete sentences of 3-8 s (the
    text matches the audio exactly), the cleanest and most similar to their average voiceprint, up to ~max_s.
    clips: (audio, text, voiceprint). Returns (fragments as in SpeakerTracker.refs, score)."""
    scored = []
    for x, text, e in clips:
        x = trim_silence(x, SR)
        d = len(x) / SR
        if d < 3.0 or d > MAX_CLIP_S or e is None or not text:
            continue
        snr = snr_estimate(x, SR)
        sim = float(e @ centroid)
        score = sim * 2 + min(snr, 35) / 35 + min(d, 6) / 6
        scored.append((score, x, text))
    scored.sort(key=lambda r: -r[0])
    out, total = [], 0.0
    for r in scored:
        if total + len(r[1]) / SR > max_s and out:
            continue
        out.append(r)
        total += len(r[1]) / SR
        if total >= max_s * 0.7:
            break
    return out, (out[0][0] if out else 0.0)
