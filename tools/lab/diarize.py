"""Lab: who speaks in each sentence, online (as the app does while it listens) vs the final pass over the whole video.

For each video of the library: the original audio (youtube/<id>.m4a) is decoded once, every sentence gets its voice
print (vt/speakers.embed_long, WeSpeaker ResNet34 on CPU; long sentences as the mean of 3 s windows, cached in
<out>/<id>.npz) and is grouped:

  online     vt/speakers.SpeakerTracker fed sentence by sentence, as during processing
  ahc@T      vt/speakers.recluster with the cut threshold T and without the second merge (the final pass up to 1.17)
  final      vt/speakers.recluster as the app runs it now

With the reference labels (people_truth.json, written by reading each group's sentences: who asks and who answers,
names said, topic, time spans) it scores each method: people found vs real, people split in two or more groups
(over-split), groups that mix real people (under-split) and the share of speech time with the right person (best
one-to-one mapping). --show T prints each group of ahc@T with its time span and sample sentences, to build the labels;
--pairs prints, for each pair of groups, their similarity and how much they mix in time (vt/speakers.mixed).

    python tools/lab/diarize.py                       # every video of people_truth.json
    python tools/lab/diarize.py yt_Yp_u1NpbkJg --show 0.5 --pairs
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from vt import speakers  # noqa: E402
from vt.speakers import SR, SpeakerEmbedder, SpeakerTracker, embed_long  # noqa: E402

DATA = Path.home() / "Videos" / "Translay"
# another microphone, simulated on the original audio: (ffmpeg filter, pink noise at so many dB below the voice)
#   phone  phone or headset (300-3400 Hz band)
#   room   room: short echo, no highs and 6 dB lower
#   far    distant microphone at an event: long echo, no highs and background noise at 10 dB
#   noisy  the same microphone with background noise at 5 dB
#   hall   a big hall: longer echo, only up to 3 kHz and noise at 3 dB
CHANNELS = {"phone": ("highpass=f=300,lowpass=f=3400", None),
            "room": ("aecho=0.8:0.7:35|55:0.35|0.25,lowpass=f=5000,volume=-6dB", None),
            "far": ("aecho=0.8:0.8:60|110|170:0.5|0.4|0.3,lowpass=f=4000", 10.0),
            "noisy": (None, 5.0),
            "hall": ("aecho=0.8:0.9:80|150|230|320:0.6|0.5|0.4|0.3,lowpass=f=3000", 3.0)}


def pink(n: int, rng) -> np.ndarray:
    """Pink noise (1/f) by FFT."""
    f = np.fft.rfft(rng.normal(size=n))
    f /= np.sqrt(np.maximum(np.arange(len(f)), 1))
    x = np.fft.irfft(f, n)
    return (x / (np.std(x) + 1e-9)).astype(np.float32)


def with_noise(a: np.ndarray, snr_db: float, rng) -> np.ndarray:
    p = float(np.mean(a ** 2)) + 1e-12
    return a + pink(len(a), rng) * np.sqrt(p / 10 ** (snr_db / 10))


OUT = ROOT / "data" / "labs" / "diarize"
TRUTH = Path(__file__).with_name("people_truth.json")


def decode(path: Path, af: str | None = None) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), *(["-af", af] if af else []), "-ac", "1",
                          "-ar", str(SR), "-f", "f32le", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.float32)


def parse_channel(spec: str) -> tuple[str, float, int | None]:
    """«phone@0.5:1» → (filter, from what fraction of the video, only that reference person or all)."""
    name, _, rest = spec.partition("@")
    frac, _, who = (rest or "0.5").partition(":")
    return name, float(frac), (int(who) if who else None)


def truth_labels(spec: dict, segs: list[dict]) -> np.ndarray:
    """Real person of each sentence. spec["runs"]: [[id of the first sentence, person], ...] in time order; a
    sentence takes the person of the last run that started before or at it. -1 = unlabeled (does not count)."""
    runs = sorted(((int(a), p) for a, p in spec["runs"]), key=lambda r: r[0])
    order = {s["id"]: k for k, s in enumerate(segs)}
    starts = [(order[a], p) for a, p in runs if a in order]
    lab = np.full(len(segs), -1)
    for (k, p), nxt in zip(starts, starts[1:] + [(len(segs), None)]):
        lab[k:nxt[0]] = p
    return lab


def score(pred: np.ndarray, truth: np.ndarray, dur: np.ndarray, crowd: set[int] = frozenset(),
          min_share: float = 0.1) -> dict:
    """People found, split and mixed, and the share of speech time with the right person.

    A person is split if more than one group has them as its majority; a group is mixed if another person has at
    least min_share of its time (a few stray sentences in the wrong place do not mix it). crowd: labels that lump
    together several unidentified people (the audience asking questions): they do not count as a person or as split,
    but they do if they get mixed with another."""
    ok = (truth >= 0) & (pred >= 0)
    p, t, d = pred[ok], truth[ok], dur[ok]
    P, T = sorted(set(p)), sorted(set(t))
    M = np.array([[d[(p == a) & (t == b)].sum() for b in T] for a in P])
    # split: more than one group whose majority is that person (even if the extra one is small: it is one person too many)
    major = [int(np.argmax(M[i])) for i in range(len(P))]
    over = sum(max(major.count(j) - 1, 0) for j in range(len(T)) if T[j] not in crowd)
    under = sum(int((M[i, :] >= min_share * M[i, :].sum()).sum() > 1) for i in range(len(P)))
    # best one-to-one matching (few groups: greedy by shared time)
    used_a, used_b, right = set(), set(), 0.0
    for i, j in sorted(np.ndindex(M.shape), key=lambda ij: -M[ij]):
        if i not in used_a and j not in used_b:
            used_a.add(i), used_b.add(j)
            right += M[i, j]
    # groups that are only audience are not extra people found
    crowd_only = sum(1 for i in range(len(P)) if all(T[j] in crowd or M[i, j] < min_share * M[i].sum()
                                                       for j in range(len(T))))
    return {"found": len(P) - crowd_only, "real": len([x for x in T if x not in crowd]), "over": over, "under": under, "right": round(right / d.sum(), 4)}


def report(name: str, lab, dur, sc: dict | None = None):
    ks = sorted(set(lab[lab >= 0]))
    tail = f"  -> {sc['found']}/{sc['real']} people, split {sc['over']}, mixed {sc['under']}, " \
           f"time right {sc['right'] * 100:.1f}%" if sc else ""
    print(f"  {name:15s} {len(ks)} groups, " + ", ".join(f"{k}={dur[lab == k].sum():.0f}s/{(lab == k).sum()}"
                                                       for k in ks) + tail)


def show(segs, lab, E, dur, n=8):
    for k in sorted(set(lab[lab >= 0])):
        idx = [i for i in range(len(segs)) if lab[i] == k]
        span = f"{segs[idx[0]]['start']:.0f}-{segs[idx[-1]]['end']:.0f}s"
        print(f"    -- group {k}: {len(idx)} sentences, {dur[idx].sum():.0f}s, from {span}")
        pick = sorted(set(idx[:n // 2] + idx[len(idx) // 2:len(idx) // 2 + n // 4] + idx[-n // 4:]))
        for i in pick:
            print(f"       #{segs[i]['id']:<4} {segs[i]['start']:7.1f} {segs[i]['text'][:100]}")


def pairs(segs, lab, E, dur):
    ok = lab >= 0
    t = np.array([s["start"] for s in segs])
    ks = sorted(set(lab[ok]))
    for a in ks:
        for b in ks:
            if b <= a:
                continue
            ca, cb = E[lab == a].mean(0), E[lab == b].mean(0)
            sim = float(ca @ cb / (np.linalg.norm(ca) * np.linalg.norm(cb) + 1e-9))
            mix = speakers.mixed(lab[ok], t[ok], dur[ok], a, b)
            print(f"    {a}-{b}: similarity {sim:.2f}, mixing in time {mix:.2f}")


def old_rules(E: np.ndarray, dur: np.ndarray, th: float) -> np.ndarray:
    """The final pass's grouping up to 1.17: without joining satellites or separate stretches."""
    keep = speakers.SATELLITE_SIM, speakers.SAME_ALWAYS
    speakers.SATELLITE_SIM = speakers.SAME_ALWAYS = 9.0
    try:
        return speakers.recluster(E, dur, th, starts=None)
    finally:
        speakers.SATELLITE_SIM, speakers.SAME_ALWAYS = keep


def voiceprints(emb_box: list, out: Path, vid: str, segs, media: Path, channel: str | None, tl, dur, t0):
    """Voiceprints of each sentence (cached); with channel, those of the sentences that go through the other
    microphone."""
    cache = out / f"{vid}.npz"
    E = np.load(cache)["E"] if cache.exists() else None
    if E is None or len(E) != len(segs):
        emb_box[0] = emb_box[0] or SpeakerEmbedder()
        x = decode(media)
        es = [embed_long(emb_box[0], x[int(s["start"] * SR):int(s["end"] * SR)]) for s in segs]
        E = np.array([e if e is not None else np.zeros(256, np.float32) for e in es], np.float32)
        np.savez(cache, E=E)
    if not channel:
        return E
    name, frac, who = parse_channel(channel)  # from a certain moment on, one person (or all of them) sounds through another microphone
    moved = (t0 >= frac * segs[-1]["end"]) & ((tl == who) if who is not None and tl is not None else True)
    ccache = out / f"{vid}.{channel.replace(':', '-')}.npz"
    if ccache.exists():
        E = np.load(ccache)["E"]
    else:
        emb_box[0] = emb_box[0] or SpeakerEmbedder()
        af, snr = CHANNELS[name]
        x = decode(media, af)
        rng = np.random.default_rng(0)
        E = E.copy()
        for k in np.flatnonzero(moved):
            seg = x[int(segs[k]["start"] * SR):int(segs[k]["end"] * SR)]
            e = embed_long(emb_box[0], with_noise(seg, snr, rng) if snr is not None else seg)
            E[k] = e if e is not None else 0
        np.savez(ccache, E=E)
    print(f"  channel {name} from {frac:.0%} of the video for {'everyone' if who is None else f'person {who}'}: "
          f"{moved.sum()} sentences, {dur[moved].sum():.0f}s")
    return E


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("videos", nargs="*", help="video ids (default: every video of the reference labels)")
    ap.add_argument("--thresholds", nargs="+", type=float, default=[speakers.RECLUSTER_TH],
                    help="cut thresholds for the rules up to 1.17")
    ap.add_argument("--data", type=Path, default=None, help="library folder (default: ~/Videos/Translay)")
    ap.add_argument("--out", type=Path, default=OUT, help="where the voiceprints and results go")
    ap.add_argument("--truth", type=Path, default=TRUTH, help="reference labels (default: people_truth.json)")
    ap.add_argument("--show", type=float, default=None, help="threshold whose groups are printed with sentences")
    ap.add_argument("--pairs", action="store_true",
                    help="similarity and mixing in time of each pair of groups before the second merge")
    ap.add_argument("--channel", default=None,
                    help="another microphone from some point on: NAME@FRACTION[:PERSON], e.g. hall@0.5:1 "
                         f"(names: {', '.join(CHANNELS)}; person from the reference labels; all if omitted)")
    ap.add_argument("--channels", action="store_true",
                    help="also run each video with the microphone changes listed for it in the reference labels")
    a = ap.parse_args()
    data = a.data or DATA
    a.out.mkdir(parents=True, exist_ok=True)
    truth = json.loads(a.truth.read_text(encoding="utf-8")) if a.truth.exists() else {}
    vids = a.videos or [v for v in truth if not v.startswith("_")]
    emb_box = [None]
    total: dict[str, list[dict]] = {}
    for vid in vids:
        tr = json.loads((data / "transcripts" / f"{vid}.json").read_text(encoding="utf-8"))
        segs = sorted(tr["segments"], key=lambda s: s["start"])
        media = data / "youtube" / f"{vid.removeprefix('yt_')}.m4a"
        dur = np.array([s["end"] - s["start"] for s in segs])
        t0 = np.array([s["start"] for s in segs])
        tl = truth_labels(truth[vid], segs) if vid in truth else None
        crowd = set(truth.get(vid, {}).get("crowd", []))
        sc = (lambda lab: score(lab, tl, dur, crowd)) if tl is not None else (lambda lab: None)
        variants = [a.channel] if a.channel else [None] + (truth.get(vid, {}).get("channels", []) if a.channels else [])
        for channel in variants:
            print(f"{vid}  {tr.get('name', '')[:70]}" + (f"  [{channel}]" if channel else ""))
            E = voiceprints(emb_box, a.out, vid, segs, media, channel, tl, dur, t0)
            ok = np.linalg.norm(E, axis=1) > 0
            res = {}
            if tl is not None:
                res["truth"] = tl.tolist()
                report("reference", tl, dur)
            t = SpeakerTracker()
            on = np.array([t.assign(e, d)[0] if o else -1 for e, o, d in zip(E, ok, dur)])
            on = np.array([t.resolve(v) if v >= 0 else -1 for v in on])
            res["online"] = on.tolist()
            report("online", on, dur, sc(on))
            Ek, dk = E[ok], dur[ok]
            for th in a.thresholds:
                name = "1.17" if th == speakers.RECLUSTER_TH else f"1.17@{th}"
                lab = np.full(len(segs), -1)
                lab[ok] = old_rules(Ek, dk, th)
                res[name] = lab.tolist()
                total.setdefault(name, []).append(sc(lab))
                report(name, lab, dur, sc(lab))
                if a.show == th:
                    show(segs, lab, E, dur)
                if a.pairs:  # the groups before joining satellites and separate stretches: why they are joined or not
                    pairs(segs, lab, E, dur)
            lab = np.full(len(segs), -1)
            lab[ok] = speakers.recluster(Ek, dk, starts=t0[ok])
            res["final"] = lab.tolist()
            total.setdefault("final", []).append(sc(lab))
            report("final", lab, dur, sc(lab))
            tag = f".{channel.replace(':', '-')}" if channel else ""
            (a.out / f"{vid}{tag}.json").write_text(json.dumps(res), encoding="utf-8")
    for name, rows in total.items():
        rows = [r for r in rows if r]
        if rows:
            print(f"TOTAL {name:8s} exact people {sum(r['found'] == r['real'] for r in rows)}/{len(rows)}, "
                  f"split {sum(r['over'] for r in rows)}, mixed {sum(r['under'] for r in rows)}, "
                  f"time right {np.mean([r['right'] for r in rows]) * 100:.1f}%")


if __name__ == "__main__":
    main()
