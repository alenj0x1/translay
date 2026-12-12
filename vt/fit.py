"""Doblaje a tiempo: las frases que no caben en su tiempo se dicen con menos palabras, no más rápido.

Al doblar, cada frase va a su ritmo natural (vt/dub.py); la que no cabe hasta la frase siguiente se acelera y
queda marcada en su voz (`dub.natural` > `dub.slot`). Cuando el video termina de procesarse (Processor.on_done),
el modelo del agente (vt/agentsvc.py) propone versiones más cortas de esas traducciones, con las frases anteriores
como contexto, y se elige una:

  1. presupuesto   el espacio de la frase (hasta la siguiente) y cuántas sílabas caben a ese ritmo
                   (vt/syllables.py, en proporción a lo que duraría el borrador).
  2. candidatos    N versiones en una sola respuesta, con ejemplos de cómo acortar (pedir un largo en palabras no
                   basta: Javorský et al., IWSLT 2025, arXiv 2506.04855; lo que funciona son ejemplos cortos y
                   varias muestras elegidas por largo y calidad).
  3. elección      el motor de voz estima cuánto duraría cada una con esa voz (sin generar audio); el traductor
                   puntúa qué tan fiel es al original (Translator.score). Gana la más fiel de las que caben; si
                   ninguna cabe, la más corta que mejore de verdad. Se descartan las que pierden un nombre, un número
                   o un término que el borrador conserva tal cual del original (código, marcas).
  4. voz           la frase se vuelve a doblar con la versión elegida (las demás siguen como estaban).

La traducción original queda en `fit.draft` («Ver traducción completa» la vuelve a poner) y una frase corregida a
mano (vt/session_edit.py) nunca se reescribe. Cualquier traducción nueva (glosario, otro traductor) borra el ajuste.
"""

import re
import threading
from functools import partial
import time
import queue as _queue

from . import diag, hardware
from .syllables import count as syllables

TIGHT = 1.08        # a su ritmo dura más que esto × su espacio: se acorta (hasta ~8 % más rápido no se nota)
BUDGET = 1.05       # lo que puede durar una versión, a ritmo natural, respecto del espacio
MIN_GAIN = 0.9      # si ninguna cabe: la más corta, solo si dura al menos un 10 % menos que el borrador
MIN_SCORE = -2.4    # fidelidad mínima (log-prob media del traductor; el borrador da ~-0,4, una frase sin relación ~-3,8 y
                    # en tools/lab/timed_fit.py las que cambiaban el sentido quedaron por debajo de -2,4)
CLOSE = 0.8         # si ninguna cabe: «casi tan fiel» = hasta esto por debajo de la más fiel
CANDIDATES = 4
CONTEXT = 2         # frases anteriores que ve el modelo
MAX_PER_VIDEO = 400
BATCH = 60          # frases por tanda del modelo (~1,3 s cada una en una RTX 4060)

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
    """¿La voz de esta frase tuvo que acelerarse para caber? (y se puede acortar)"""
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
    # la instrucción va al final (tools/lab/lang_adherence.py: los modelos la siguen mejor ahí)
    text = (f"A video is being dubbed into {name}. Each dubbed line must be spoken in the same time as the original "
            f"line, so long translations have to be said with fewer words while keeping the meaning.\n\n"
            f"Examples (in Spanish):\n\n{shots}\n\n{ctx}"
            f"Original: {src}\nDraft ({n} syllables): {draft}\n\n"
            f"Write {CANDIDATES} different {name} versions of the draft with at most {target} syllables each. Keep "
            f"names, numbers and technical terms exactly as in the draft; drop filler words, use shorter words and "
            f"rephrase freely, as a dubbing writer would. One version per line, numbered 1-{CANDIDATES}, nothing else.")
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


_TERM = r"[\w+#](?:[\w.+#-]*[\w+#])?"  # palabras y términos de código («Node.js», «C#», «npm»), sin el punto final


def _keep(src: str, draft: str) -> set[str]:
    """Lo que el borrador conserva tal cual del original (nombres, código, marcas) y los números: debe seguir."""
    s = {w.lower() for w in re.findall(_TERM, src)}
    keep = {w.lower() for w in re.findall(_TERM, draft) if len(w) > 1 and w.lower() in s and not w.isdigit()}
    keep |= set(re.findall(r"\d+", draft))
    return keep


def keeps(src: str, draft: str, cand: str) -> bool:
    c = cand.lower()
    return all(re.search(rf"(?<![\w]){re.escape(k)}(?![\w])", c) for k in _keep(src, draft))


def choose(draft: str, cands: list[str], secs: list[float], scores: list[float] | None, draft_secs: float,
           slot: float, src: str = "") -> tuple[str, dict] | None:
    """La mejor versión: la más fiel de las que caben; si ninguna cabe, la más corta que mejore de verdad."""
    rows = []
    for i, (c, s) in enumerate(zip(cands, secs)):
        sc = scores[i] if scores else 0.0
        if not keeps(src, draft, c) or (scores and sc < MIN_SCORE) or s >= draft_secs:
            continue
        rows.append((c, s, sc))
    if not rows:
        return None
    fits = [r for r in rows if r[1] <= slot * BUDGET]
    if fits:
        c, s, sc = max(fits, key=lambda r: r[2])
    else:  # ninguna cabe: la más corta entre las casi tan fieles como la mejor (la más corta a secas cambiaba el sentido)
        best = max(r[2] for r in rows)
        c, s, sc = min((r for r in rows if r[2] >= best - CLOSE), key=lambda r: r[1])
        if s > draft_secs * MIN_GAIN:
            return None
    return c, {"natural": round(s, 3), "score": sc, "fits": bool(fits)}


def _vram_free() -> int:
    g = hardware._nvidia_smi()
    return g[0]["vram_free_mb"] if g and g[0].get("vram_free_mb") is not None else 0


class Fitter:
    """Acorta, al terminar cada video, las frases que no cupieron (una cola, de a un video)."""

    def __init__(self, vaults, prefs, notify, agent, translator, dubber, res, gpu, tts_exec, url=lambda vid, u: u):
        self.vaults, self.prefs, self.notify, self.agent = vaults, prefs, notify, agent
        self.translator, self.dubber, self.res, self.url = translator, dubber, res, url
        self.gpu, self.tts_exec = gpu, tts_exec  # los mismos hilos que la cola: un solo uso de la GPU y de la voz a la vez
        self._q: _queue.Queue = _queue.Queue()
        self._pending: set[str] = set()
        threading.Thread(target=self._loop, daemon=True, name="ajuste").start()

    def _voice(self, fn, *a, **kw):
        return self.tts_exec.submit(self.res.run, ("tts",), partial(fn, *a, **kw)).result()

    def enabled(self) -> bool:
        return bool(self.prefs.values.get("dub_fit", True)) and self.dubber is not None

    def request(self, vid: str):
        if not self.enabled() or vid in self._pending:
            return
        self._pending.add(vid)
        self._q.put(vid)

    def _loop(self):
        while True:
            vid = self._q.get()
            try:
                self.run(vid)
            except Exception:  # noqa: BLE001 — un video que falla no frena a los demás; queda en app.log
                diag.exception("ajuste.video")
            finally:
                self._pending.discard(vid)

    def run(self, vid: str, cancelled=lambda: False) -> dict:
        v = self.vaults.of(vid)
        if not v:
            return {}
        tr = v.store.open(vid)
        if not tr.translates:
            return {}
        todo = [s for s in tr.segments if tight(s)][:MAX_PER_VIDEO]
        if not todo:
            return {"tight": 0}
        if not self.agent.can_fit():
            print(f"[ajuste] {vid}: {len(todo)} frases no caben; el modelo de este equipo no las acorta", flush=True)
            return {"tight": len(todo), "skipped": True}
        print(f"[ajuste] {vid}: {len(todo)} frases no caben en su tiempo", flush=True)
        t0 = time.time()
        order = sorted(tr.segments, key=lambda s: s["start"])
        pos = {s["id"]: i for i, s in enumerate(order)}
        lang = tr.target
        prompts = []
        for s in todo:
            i = pos[s["id"]]
            before = [(x["text"], x.get("translation") or "") for x in order[max(0, i - CONTEXT):i]]
            d = s["dub"]
            prompts.append(prompt(s["text"], s["translation"], target_syllables(s["translation"], d["natural"],
                                                                                  d["slot"], lang), before, lang))
        # el modelo del agente no cabe junto a Whisper, el traductor y la voz en la GPU: cada tanda corre con la GPU
        # para sí (los demás duermen y vuelven al terminar, como el resumen). Tandas cortas, para que la cola y lo que
        # estás viendo no esperen todo el video.
        need = self.agent.fit_need_mb()
        answers = []
        for k in range(0, len(prompts), BATCH):
            if cancelled():
                break
            answers += self.res.exclusive(need, _vram_free, partial(self.agent.complete, vid, prompts[k:k + BATCH],
                                                                    max_tokens=320, temperature=0.7,
                                                                    cancelled=cancelled), release=self.agent.unload)
        done = 0
        for s, ans in zip(todo, answers):
            if cancelled():
                break
            cands = parse(ans)
            if not cands or s.get("translation") != s["dub"].get("text"):
                continue  # sin propuestas, o la frase cambió mientras tanto
            ref, ref_text = self.dubber.voices(tr).ref_for(s.get("speaker"))
            secs = self._voice(self.dubber.tts.estimate, cands, ref, ref_text, clean_ref="auto")
            if not secs:
                continue
            scores = self.gpu.submit(self.res.run, ("mt",), partial(self.translator.score, [s["text"]] * len(cands),
                                                                    cands, src=tr.lang)).result()
            pick = choose(s["translation"], cands, secs, scores, s["dub"]["natural"], s["dub"]["slot"], s["text"])
            if not pick:
                continue
            text, info = pick
            with tr._lock:
                draft = s["translation"]
                s["fit"] = {"draft": draft, **info}
                s["translation"] = text
            info2 = self._voice(self.dubber.synthesize, tr, s, s.get("orig_db"))
            if not info2:
                with tr._lock:  # sin voz nueva: vuelve el borrador (su voz sigue siendo la de antes)
                    s["translation"] = draft
                    s.pop("fit", None)
                continue
            info2["text"] = text
            s["dub"] = info2
            tr.save()
            done += 1
            self.notify({"type": "bg", "video": vid, "msg": {"type": "translations", "items": [
                {"id": s["id"], "translation": text, "fit": s["fit"]}]}})
            self.notify({"type": "bg", "video": vid, "msg": {
                "type": "dub", "id": s["id"], "speaker": s.get("speaker"),
                "url": self.url(vid, "/audio/" + info2["file"]) + f"?v={int(time.time() * 1000)}",
                "dur": info2["dur"], "live": False}})
        print(f"[ajuste] {vid}: {done}/{len(todo)} frases acortadas en {time.time() - t0:.0f}s", flush=True)
        return {"tight": len(todo), "fitted": done, "seconds": round(time.time() - t0, 1)}
