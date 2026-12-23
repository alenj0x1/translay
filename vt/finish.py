"""Pasada final de cada video: personas y voces fijas, con el video completo a la vista.

Mientras el video se procesa, cada frase se asigna a una persona en el momento (vt/speakers.SpeakerTracker) y su
voz de referencia va mejorando con lo que llega: rápido para verlo ya, pero (medido en tools/lab/diarize.py)
  · personas mal contadas: Databricks (3 personas) quedó en 1; el stream de poteto (2) en 3, una de una sola frase;
  · la voz cambia a lo largo del video: la referencia de una persona se reemplazó 203 veces en un video, y las
    primeras frases se doblaron con la de los primeros segundos.

Al terminar (vt/fit.Fitter, antes de ajustar las frases a tiempo):
  1. huellas    cada frase con su audio original (WeSpeaker, CPU; las largas en ventanas de 3 s)
  2. grupos     agrupamiento aglomerativo de todo el video (speakers.recluster); los grupos chicos van al más
                parecido, y la misma persona con otro micrófono vuelve a ser una (un grupo chico muy parecido a uno
                grande, o dos grupos parecidos que hablan en tramos distintos sin alternarse). Cada grupo conserva el
                número de la persona con la que más coincide, y el número que desaparece le pasa su nombre y su voz
                elegida en «Personas» (carry_choices).
  3. voz fija   la referencia de cada persona se elige entre todas sus frases (speakers.pick_reference): completas,
                de 3-8 s, limpias, sin otra persona pegada y parecidas a su huella promedio.
  4. redoblar   lo hace el que llama: toda frase cuya persona o referencia cambió (dub["ref"] distinto).
"""

from __future__ import annotations

import numpy as np

from .jsonio import write_json
from .speakers import SR, embed_long, pick_reference, recluster

FINAL = 1  # versión de la pasada de personas (tr.data["people_pass"]): subirla vuelve a correrla


def regroup(tr, vv, embedder, audio: np.ndarray) -> dict:
    """Reagrupa las personas del video y fija la voz de cada una. Devuelve {changed: ids que cambiaron de persona,
    people: cuántas, refs: {persona: archivo}, moved: {número que se unió a otro: el que queda}}. No dobla nada."""
    run = getattr(tr, "run", 0)
    segs = sorted(tr.segments, key=lambda s: s["start"])
    emb, keep = [], []
    for s in segs:
        a = audio[int(s["start"] * SR):int(s["end"] * SR)]
        e = embed_long(embedder, a) if len(a) else None
        emb.append(e)
        if e is not None:
            keep.append(len(emb) - 1)
    if not keep or getattr(tr, "run", 0) != run:  # «Volver a transcribir» mientras se oía el audio: estas frases ya no están
        return {"changed": [], "people": 0, "refs": {}, "moved": {}}
    E = np.array([emb[i] for i in keep], np.float32)
    dur = np.array([segs[i]["end"] - segs[i]["start"] for i in keep])
    lab = recluster(E, dur, starts=np.array([segs[i]["start"] for i in keep]))
    old = [vv.tracker.resolve(segs[i].get("speaker")) for i in keep]
    # cada grupo nuevo toma el número viejo con el que más tiempo comparte (sin repetir)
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
    for i, s in enumerate(segs):  # sin huella (muy corta): la persona de la frase anterior
        p = new.get(s["id"])
        if p is None:
            prev = next((new[x["id"]] for x in reversed(segs[:i]) if x["id"] in new), None)
            p = prev if prev is not None else s.get("speaker")
        if p != s.get("speaker"):
            changed.append(s["id"])
        elif p in revoiced and s.get("dub"):  # misma persona, pero ahora con la voz elegida de la que se le unió
            s["dub"]["voice"] = None  # fit._redub la dobla de nuevo (compara dub["voice"] con la persona)
        s["speaker"] = p
    # huellas y referencias nuevas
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
            # sin otra persona pegada (la referencia arrastraría su voz)
            if any(abs(x["start"] - s["end"]) < 0.25 or abs(s["start"] - x["end"]) < 0.25
                   for x in segs[max(0, i - 1):i + 2] if x is not s and x["speaker"] != p):
                continue
            clips.append((audio[int(s["start"] * SR):int(s["end"] * SR)], s["text"], E[k]))
        chosen, score = pick_reference(clips, cent)
        if chosen:
            tk.refs[p] = [(score, x, t) for _, x, t in chosen]
            refs[p] = vv.save_reference(p)
    tk._next = max([s["id"] for s in tk.speakers] + [tk._next - 1]) + 1
    # las referencias viejas de personas que ya no existen quedan sin uso
    vv.meta = {k: v for k, v in vv.meta.items() if not k.isdigit() or int(k) in by_person}
    write_json(vv.meta_path, vv.meta)
    vv.short = []
    tr.data["speakers"] = tk.state()
    tr.data["people_pass"] = FINAL
    return {"changed": changed, "people": len(by_person), "refs": refs, "moved": moved}


def carry_choices(tr, share: dict[tuple[int, int], float], ids: dict[int, int]) -> tuple[dict[int, int], set[int]]:
    """Una persona que se une a otra (la misma con otro micrófono) se lleva lo elegido en «Personas»: su nombre y su
    voz pasan al número que queda si ese no tenía, y las voces que apuntaban a ella apuntan al que queda.

    share: segundos de cada (grupo nuevo, número viejo); ids: número que toma cada grupo nuevo. Devuelve ({número viejo
    que desaparece: número al que pasó}, números cuya voz elegida cambió)."""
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
    for k, v in list(vmap.items()):  # «usar la voz de» una persona que se unió a otra: la de la que queda
        if isinstance(v, str) and v.isdigit() and int(v) in moved:
            vmap[k] = str(moved[int(v)])
        if vmap[k] == k:
            vmap.pop(k)
    if names:
        tr.data["speaker_names"] = names
    if vmap or before:
        tr.data["voice_map"] = vmap
    return moved, {int(k) for k in set(vmap) | set(before) if vmap.get(k) != before.get(k) and k.isdigit()}
