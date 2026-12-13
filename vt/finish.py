"""Pasada final de cada video: personas y voces fijas, con el video completo a la vista.

Mientras el video se procesa, cada frase se asigna a una persona en el momento (vt/speakers.SpeakerTracker) y su
voz de referencia va mejorando con lo que llega: rápido para verlo ya, pero (medido en tools/lab/diarize.py)
  · personas mal contadas: Databricks (3 personas) quedó en 1; el stream de poteto (2) en 3, una de una sola frase;
  · la voz cambia a lo largo del video: la referencia de una persona se reemplazó 203 veces en un video, y las
    primeras frases se doblaron con la de los primeros segundos.

Al terminar (vt/fit.Fitter, antes de ajustar las frases a tiempo):
  1. huellas    cada frase con su audio original (WeSpeaker, CPU; las largas en ventanas de 3 s)
  2. grupos     agrupamiento aglomerativo de todo el video (speakers.recluster); los grupos chicos van al más
                parecido. Cada grupo conserva el número de la persona con la que más coincide (las voces elegidas
                en «Personas» siguen apuntando a la misma persona).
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
    people: cuántas, refs: {persona: archivo}}. No dobla nada."""
    segs = sorted(tr.segments, key=lambda s: s["start"])
    emb, keep = [], []
    for s in segs:
        a = audio[int(s["start"] * SR):int(s["end"] * SR)]
        e = embed_long(embedder, a) if len(a) else None
        emb.append(e)
        if e is not None:
            keep.append(len(emb) - 1)
    if not keep:
        return {"changed": [], "people": 0, "refs": {}}
    E = np.array([emb[i] for i in keep], np.float32)
    dur = np.array([segs[i]["end"] - segs[i]["start"] for i in keep])
    lab = recluster(E, dur)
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
    new = {segs[i]["id"]: ids[int(g)] for i, g in zip(keep, lab)}
    changed = []
    for i, s in enumerate(segs):  # sin huella (muy corta): la persona de la frase anterior
        p = new.get(s["id"])
        if p is None:
            prev = next((new[x["id"]] for x in reversed(segs[:i]) if x["id"] in new), None)
            p = prev if prev is not None else s.get("speaker")
        if p != s.get("speaker"):
            changed.append(s["id"])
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
    return {"changed": changed, "people": len(by_person), "refs": refs}
