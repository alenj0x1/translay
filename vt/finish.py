"""Final pass of each video: fixed people and voices, with the whole video in view.

While the video is processed, each sentence is assigned to a person on the spot (vt/speakers.SpeakerTracker) and their
reference voice keeps improving with what arrives: fast enough to watch right away, but (measured in
tools/lab/diarize.py)
  · people miscounted: Databricks (3 people) ended up as 1; poteto's stream (2) as 3, one with a single sentence;
  · the voice changes along the video: one person's reference was replaced 203 times in one video, and the
    first sentences were dubbed with the one from the first seconds.

On finishing (vt/fit.Fitter, before fitting the sentences to time):
  1. voiceprints  each sentence with its original audio (WeSpeaker, CPU; long ones in 3 s windows)
  2. groups       agglomerative clustering of the whole video (speakers.recluster); small groups go to the most
                  similar one, and the same person with another microphone becomes one again (a small group very
                  similar to a large one, or two similar groups that talk in different stretches without
                  alternating). Each group keeps the number of the person it overlaps most with, and the number that
                  disappears hands over its name and its voice chosen in «People» (carry_choices).
  3. fixed voice  each person's reference is chosen among all their sentences (speakers.pick_reference): complete,
                  3-8 s, clean, without another person stuck to them and similar to their average voiceprint.
  4. re-dubbing   done by the caller: every sentence whose person or reference changed (a different dub["ref"]).
"""

from __future__ import annotations

import numpy as np

from .jsonio import write_json
from .speakers import SR, embed_long, pick_reference, recluster

FINAL = 1  # version of the people pass (tr.data["people_pass"]): raising it runs it again


def regroup(tr, vv, embedder, audio: np.ndarray) -> dict:
    """Regroups the people of the video and fixes each one's voice. Returns {changed: ids that changed person,
    people: how many, refs: {person: file}, moved: {number merged into another: the one that stays}}. Dubs nothing."""
    run = getattr(tr, "run", 0)
    segs = sorted(tr.segments, key=lambda s: s["start"])
    emb, keep = [], []
    for s in segs:
        a = audio[int(s["start"] * SR):int(s["end"] * SR)]
        e = embed_long(embedder, a) if len(a) else None
        emb.append(e)
        if e is not None:
            keep.append(len(emb) - 1)
    if not keep or getattr(tr, "run", 0) != run:  # "Transcribe again" while listening: these sentences are gone
        return {"changed": [], "people": 0, "refs": {}, "moved": {}}
    E = np.array([emb[i] for i in keep], np.float32)
    dur = np.array([segs[i]["end"] - segs[i]["start"] for i in keep])
    lab = recluster(E, dur, starts=np.array([segs[i]["start"] for i in keep]))
    old = [vv.tracker.resolve(segs[i].get("speaker")) for i in keep]
    # each new group takes the old number it shares the most time with (no repeats)
    share: dict[tuple[int, int], float] = {}
    for g, o, d in zip(lab, old, dur):
        if o is not None:
            share[(int(g), int(o))] = share.get((int(g), int(o)), 0.0) + float(d)
    ids: dict[int, int] = {}
    used: set[int] = set()
    for (g, o), _ in sorted(share.items(), key=lambda kv: -kv[1]):
        if g not in ids and o not in used:
            ids[g] = o
            used.add(o)
    nxt = max([int(x) for x in used] + [vv.tracker._next - 1, -1]) + 1
    for g in sorted(set(int(x) for x in lab)):
        if g not in ids:
            ids[g], nxt = nxt, nxt + 1
    moved, revoiced = carry_choices(tr, share, ids)
    new = {segs[i]["id"]: ids[int(g)] for i, g in zip(keep, lab)}
    changed = []
    for i, s in enumerate(segs):  # no voiceprint (very short): the person of the previous sentence
        p = new.get(s["id"])
        if p is None:
            prev = next((new[x["id"]] for x in reversed(segs[:i]) if x["id"] in new), None)
            p = prev if prev is not None else s.get("speaker")
        if p != s.get("speaker"):
            changed.append(s["id"])
        elif p in revoiced and s.get("dub"):  # same person, but now with the chosen voice of the one merged into them
            s["dub"]["voice"] = None  # fit._redub dubs it again (it compares dub["voice"] with the person)
        s["speaker"] = p
    # new voiceprints and references
    tk = vv.tracker
    tk.speakers, tk.alias, tk.refs = [], {}, {}
    refs = {}
    by_person: dict[int, list[int]] = {}
    for k, i in enumerate(keep):
        by_person.setdefault(segs[i]["speaker"], []).append(k)
    for p, ks in sorted(by_person.items()):
        w = np.array([min(dur[k], 6.0) for k in ks])[:, None]
        tk.speakers.append({"id": p, "sum": (E[ks] * w).sum(0), "n": len(ks),
                            "long": int((dur[ks] >= tk.min_new_s).sum())})
        cent = E[ks].mean(0)
        cent /= np.linalg.norm(cent) + 1e-9
        clips = []
        for k in ks:
            i = keep[k]
            s = segs[i]
            # without another person stuck to it (the reference would drag their voice along)
            if any(abs(x["start"] - s["end"]) < 0.25 or abs(s["start"] - x["end"]) < 0.25
                   for x in segs[max(0, i - 1):i + 2] if x is not s and x["speaker"] != p):
                continue
            clips.append((audio[int(s["start"] * SR):int(s["end"] * SR)], s["text"], E[k]))
        chosen, score = pick_reference(clips, cent)
        if chosen:
            tk.refs[p] = [(score, x, t) for _, x, t in chosen]
            refs[p] = vv.save_reference(p)
    tk._next = max([s["id"] for s in tk.speakers] + [tk._next - 1]) + 1
    # the old references of people who no longer exist are left unused
    vv.meta = {k: v for k, v in vv.meta.items() if not k.isdigit() or int(k) in by_person}
    write_json(vv.meta_path, vv.meta)
    vv.short = []
    tr.data["speakers"] = tk.state()
    tr.data["people_pass"] = FINAL
    return {"changed": changed, "people": len(by_person), "refs": refs, "moved": moved}


def carry_choices(tr, share: dict[tuple[int, int], float], ids: dict[int, int]) -> tuple[dict[int, int], set[int]]:
    """A person who is merged into another (the same one with another microphone) takes along what was chosen in
    «People»: their name and voice move to the number that stays if it didn't have them, and the voices that pointed
    to them point to the one that stays.

    share: seconds of each (new group, old number); ids: the number each new group takes. Returns ({old number
    that disappears: number it moved to}, numbers whose chosen voice changed)."""
    kept = set(ids.values())
    best: dict[int, tuple[float, int]] = {}
    for (g, o), d in share.items():
        if o not in kept and d > best.get(o, (0.0, -1))[0]:
            best[o] = (d, ids[g])
    moved = {o: n for o, (_, n) in best.items()}
    if not moved:
        return moved, set()
    names = tr.data.get("speaker_names") or {}
    vmap = tr.data.get("voice_map") or {}
    before = dict(vmap)
    for o, n in moved.items():
        for d in (names, vmap):
            if str(o) in d:
                v = d.pop(str(o))
                d.setdefault(str(n), v)
    for k, v in list(vmap.items()):  # "use the voice of" a merged person: use that of the one who stays
        if isinstance(v, str) and v.isdigit() and int(v) in moved:
            vmap[k] = str(moved[int(v)])
        if vmap[k] == k:
            vmap.pop(k)
    if names:
        tr.data["speaker_names"] = names
    if vmap or before:
        tr.data["voice_map"] = vmap
    return moved, {int(k) for k in set(vmap) | set(before) if vmap.get(k) != before.get(k) and k.isdigit()}
