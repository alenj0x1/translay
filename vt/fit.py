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
                   puntúa qué tan fiel es al original (Translator.score). Gana la más fiel de las que caben y
                   llenan su espacio, y el modelo confirma que dice todo lo de la completa; si ninguna cabe o falta
                   una idea, queda la completa. Se descartan las que pierden un nombre, un número o un término que el
                   borrador conserva tal cual del original (código, marcas).
  4. voz           la frase se vuelve a doblar con la versión elegida (las demás siguen como estaban).

La traducción original queda en `fit.draft` («Ver traducción completa» la vuelve a poner) y una frase corregida a
mano (vt/session_edit.py) nunca se reescribe. Cualquier traducción nueva (glosario, otro traductor) borra el ajuste.
"""

import re
import contextlib
import threading
from functools import partial
import time
import queue as _queue
from pathlib import Path

from . import diag, gpuclock, hardware
from .syllables import count as syllables

TIGHT = 1.15       # a su ritmo dura más que esto × su espacio: se acorta. Hasta ×1,15 el motor la dice algo más rápido
                    # (dub.MAX_SPEEDUP) sin que se note; quien dobla prefiere apurar un poco antes que cambiar el texto
BUDGET = 1.05       # lo que puede durar una versión, a ritmo natural, respecto del espacio
MIN_SCORE = -2.4    # fidelidad mínima absoluta (log-prob media del traductor; una frase sin relación da ~-3,8)
MAX_DROP = 0.9      # y relativa: a lo sumo esto por debajo del borrador (tools/lab/fit_fidelity.py)
FILL = 0.8          # una versión «llena su espacio» si dura al menos esto de él
CLOSE = 0.5         # «casi tan fiel» = hasta esto por debajo de la más fiel
CANDIDATES = 4
VERIFY_ROUNDS = 3   # versiones de una frase que se verifican antes de quedarse con la completa
CONTEXT = 2         # frases anteriores que ve el modelo
MAX_PER_VIDEO = 400
BATCH = 60          # frases por tanda del modelo (~1,3 s cada una en una RTX 4060)
SLICE_S = 60.0      # segundos seguidos con la GPU para sí: luego le toca a la cola (Fitter._ask)
MEASURE_ROWS = 16   # frases por llamada al estimar y puntuar sus versiones (Fitter._measure)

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


_TERM = r"[\w+#](?:[\w.+#-]*[\w+#])?"  # palabras y términos de código («Node.js», «C#», «npm»), sin el punto final


def _keep(src: str, draft: str) -> set[str]:
    """Lo que el borrador conserva tal cual del original (nombres, código, marcas) y los números: debe seguir."""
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
    """Qué idea falta. A la pregunta de sí o no el modelo casi siempre dice que sí; al pedirle que escriba la que falta
    encuentra pérdidas que dejaba pasar («todo profesional siempre lo ha soñado»), aunque también señala matices: por
    eso un rechazo prueba otra versión antes de volver a la completa (tools/lab/verify_short.py)."""
    text = (f"Original: {src}\nFull translation: {full}\nShorter version: {short}\n\nThe shorter version replaces the "
            f"full translation in a dub. Fillers, repetitions, hedges and wording don't matter. Is there an idea of the "
            f"full translation (a statement, reason, condition, example, who does it, a negation, a number, a name) that "
            f"the shorter version leaves out or changes? Write that idea in a few words, or NONE.")
    return [{"role": "user", "content": text}]


def nothing_missing(answer: str) -> bool:
    return (answer or "").strip(" *\"«").upper().startswith("NONE")


# cantidades escritas con palabras: «miles de millones en ingresos» quedaba «mil millones»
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
    """La versión que dice lo mismo en el tiempo de la frase, o None (queda la traducción completa).

    Solo cuentan las que conservan nombres, números y términos y son casi tan fieles como el borrador (puntaje del
    traductor). De las que caben, la más fiel entre las que llenan su espacio: se quita lo mínimo (antes ganaba la
    más fiel a secas y el modelo recortaba de más: las acortadas duraban el 73 % de su espacio y dejaban silencios).
    Si ninguna cabe, queda la completa: recortar sin llegar a caber quitaba matices («Thank you so much» → «Gracias»;
    tools/lab/final_check.py) y la completa cabe igual algo más rápida, con la siguiente frase entrando justo después.
    skip: versiones que la verificación ya rechazó."""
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
    if not fits:  # ninguna cabe: el sentido va primero
        return None
    # de las que caben, las casi tan fieles como la mejor; de esas, la más fiel de las que llenan su espacio
    best = max(r[2] for r in fits)
    pool = [r for r in fits if r[2] >= best - CLOSE]
    full = [r for r in pool if r[1] >= slot * FILL] or pool
    c, s, sc = max(full, key=lambda r: r[2])
    return c, {"natural": round(s, 3), "score": sc, "fits": True}


def _vram_free() -> int:
    g = hardware._nvidia_smi()
    return g[0]["vram_free_mb"] if g and g[0].get("vram_free_mb") is not None else None  # None: sin dato


ROOM_TRIES = 5  # turnos sin lugar en la gráfica (uno por minuto) antes de dejar la pasada para el próximo inicio


class NoRoom(RuntimeError):
    """Otro programa ocupa la gráfica: la pasada queda pendiente (final_pending) y se retoma al abrir la app."""


FINAL_PASS = 1  # la pasada final terminó (si la app se cierra en medio, resume() la retoma)
MAX_OFFER = 5000  # videos por pedido de «Mejorar doblaje» (vt/session_library.py); más es un pedido equivocado


def needs_final(tr) -> bool:
    """¿Le falta la pasada final, o la tiene de una versión anterior (FINAL_PASS)? Solo lo que se traduce y dobla."""
    try:
        done = int(tr.data.get("final_pass") or 0)
    except (TypeError, ValueError):
        done = 0
    return bool(tr.translates) and done < FINAL_PASS


FAIL_WAIT_S = 24 * 3600  # una pasada que falló no se repite sola (al abrir el video o la app) antes de esto
FAIL_MAX = 3             # ni después de tantos fallos: queda para «Mejorar doblaje»
ROOM_WAIT_S = 3600       # sin lugar en la gráfica (NoRoom) no es un fallo: solo espera


def _locked(tr):
    """El candado de la transcripción (vt/store.py), para cambiar `data` mientras otro hilo la guarda."""
    return getattr(tr, "_lock", None) or contextlib.nullcontext()


def held_back(tr, now: float | None = None) -> bool:
    """¿La pasada automática espera? Falló hace menos de FAIL_WAIT_S o FAIL_MAX veces (`final_fail`), o se quedó sin
    lugar en la gráfica hace menos de ROOM_WAIT_S (`final_room`). «Mejorar doblaje» no espera."""
    now = time.time() if now is None else now
    fail = tr.data.get("final_fail")
    try:
        if isinstance(fail, dict) and (int(fail.get("n") or 0) >= FAIL_MAX or now - float(fail.get("t") or 0) < FAIL_WAIT_S):
            return True
        return now - float(tr.data.get("final_room") or 0) < ROOM_WAIT_S
    except (TypeError, ValueError):
        return False


class Fitter:
    """Acorta, al terminar cada video, las frases que no cupieron (una cola, de a un video)."""

    _lock = threading.Lock()  # quién entra a la cola (request): una sola pasada final por app

    def __init__(self, vaults, prefs, notify, agent, translator, dubber, res, gpu, tts_exec, url=lambda vid, u: u,
                 media=None):
        self.vaults, self.prefs, self.notify, self.agent = vaults, prefs, notify, agent
        self.media = media  # vid → archivo con el audio original (para reagrupar las personas)
        self.translator, self.dubber, self.res, self.url = translator, dubber, res, url
        self.gpu, self.tts_exec = gpu, tts_exec  # los mismos hilos que la cola: un solo uso de la GPU y de la voz a la vez
        self._q: _queue.Queue = _queue.Queue()
        self._pending: set[str] = set()
        self._drop: set[str] = set()  # las que hay que dejar: su video se vuelve a transcribir (drop)
        # vid → ¿la cola está procesando otro video? (vt/app.py: processor.current). La pasada final es trabajo de
        # fondo: mientras la cola trabaja, espera antes de cada uso de la GPU (_wait)
        self.queue_busy = lambda vid: False
        # vid → ¿ya está doblado entero y fuera de la cola? (vt/app.py). Un video que la cola procesa la pide al terminar
        self.ready = lambda vid, busy=None, dub=None: True
        self.queue_ids = lambda: set()  # (vt/app.py) los ids en la cola, una vez para toda la biblioteca
        self.describe = None  # (vt/app.py) id de YouTube → completa su descripción si falta (vt/youtube.py)
        self._vid = ""
        threading.Thread(target=self._loop, daemon=True, name="ajuste").start()

    def resume(self):
        """Las pasadas que quedaron a medias o sin empezar (la app se cerró antes) vuelven a la cola. Se reconocen por
        el texto del archivo, sin abrir cada transcripción: un video terminado queda con `final_pending` (request)."""
        for v in self.vaults.all():
            for p in v.root.joinpath("transcripts").glob("*.json"):
                try:
                    raw = p.read_text(encoding="utf-8")
                except OSError:
                    continue
                if ('"final_pending"' in raw or '"people_pass"' in raw) and '"final_pass"' not in raw:
                    if ('"final_fail"' in raw or '"final_room"' in raw) and self._held(p.stem):
                        continue  # falló hace poco (o muchas veces): no se repite en cada inicio
                    self.request(p.stem, mark=False)

    def _held(self, vid: str) -> bool:
        v = self.vaults.of(vid)
        try:
            return bool(v) and held_back(v.store.open(vid))
        except (ValueError, OSError):
            return True

    def _wait(self, cancelled=lambda: False):
        """Espera a que la cola termine el video que está procesando. Turnarse con ella no alcanza: cada paso de la
        cola (reconocer, traducir, doblar) esperaba un turno entero más el cambio de modelos, y la primera voz de un
        video nuevo llegaba a los 3 minutos."""
        while self.queue_busy(self._vid) and not cancelled():
            time.sleep(1.0)

    def _voice(self, fn, *a, **kw):
        self._wait()
        # la voz también rinde más con el reloj sostenido: 24 frases, de 21,0 a 16,9 s (vt/gpuclock.py)
        cuda = getattr(getattr(self.dubber, "tts", None), "device", "") == "cuda"
        with gpuclock.hold() if cuda else contextlib.nullcontext():
            return self.tts_exec.submit(self.res.run, ("tts",), partial(fn, *a, **kw)).result()

    def enabled(self) -> bool:
        return bool(self.prefs.values.get("dub_fit", True)) and self.dubber is not None

    def drop(self, vid: str):
        """El video se vuelve a transcribir: su pasada en curso o en espera ya no vale y se detiene en la frase que
        esté haciendo. Al terminar el video se pide otra."""
        if vid in self._pending:
            self._drop.add(vid)

    def request(self, vid: str, mark: bool = True, fresh: bool = True) -> bool:
        """fresh: el video se procesó de nuevo (Processor.on_done): sus fallos anteriores ya no cuentan (held_back).
        offer() pide sin fresh: forzarla no borra los fallos hasta que una pasada termine."""
        with self._lock:  # al abrir un video, «Mejorar doblaje» y el fin de la cola pueden pedirla a la vez
            if not self.enabled() or vid in self._pending:
                return False
            self._pending.add(vid)
        try:
            if mark:  # queda anotada en la transcripción: si la app se cierra antes de empezarla, resume() la encuentra
                v = self.vaults.of(vid)
                tr = v.store.open(vid) if v else None
                if tr:
                    old = ("final_fail", "final_room") if fresh else ()
                    if not tr.data.get("final_pending") or "final_pass" in tr.data or any(k in tr.data for k in old):
                        with _locked(tr):  # Transcript.save() de otro hilo recorre este mismo dict
                            tr.data["final_pending"] = 1
                            tr.data.pop("final_pass", None)  # un video vuelto a procesar: su pasada anterior ya no vale
                            for k in old:
                                tr.data.pop(k, None)
                        tr.save()
        except Exception:
            self._pending.discard(vid)  # sin anotarla no queda «en espera» para siempre
            raise
        self._q.put(vid)
        return True

    def state(self, vid: str, busy: set | None = None, dub: float | None = None) -> str:
        """Para la biblioteca: "need" (le falta la pasada final y se puede pedir), "queued" (en espera o en curso) o "".
        busy: los ids que la cola tiene en espera o procesando, calculados una vez para toda la biblioteca; dub: el
        avance doblado que la biblioteca ya calculó (así no se calcula dos veces)."""
        if vid in self._pending:
            return "queued"
        return "need" if self.wanted(vid, busy=busy, dub=dub) else ""

    def reason(self, vid: str, busy: set | None = None) -> str:
        """Por qué no quedó en la cola (para el aviso de «Mejorar doblaje»): "waiting" (ya espera o se está
        mejorando), "queue" (la cola lo procesa y la pide al terminar), "done" (ya la tiene o no se dobla) o
        "unfinished" (le falta doblarse entero)."""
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
        """¿Un video ya doblado necesita la pasada final? Los procesados antes de que existiera, con «Doblaje a tiempo»
        apagado o con una pasada de una versión anterior. No los de solo transcribir ni los que la cola procesa.
        auto (al abrir el video): tampoco los que fallaron hace poco o muchas veces (held_back).
        Primero lo barato (biblioteca, cola, avance): nunca abre la transcripción de un video sin descargar (las
        playlists importadas de miles quedarían todas en la caché del Store)."""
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
        """Un video ya doblado que se abre (auto) o se elige en la biblioteca («Mejorar doblaje», que no espera a los
        que fallaron): a la pasada final si le falta. Devuelve si quedó en la cola. busy: queue_ids una vez por pedido."""
        if not self.wanted(vid, auto=auto, busy=busy):
            return False
        return bool(self.request(vid, fresh=False))

    def _loop(self):
        while True:
            self._one(self._q.get())

    def _one(self, vid: str):
        """Una pasada de la cola de pasadas: cómo terminó queda anotado (_outcome) y la biblioteca se entera."""
        try:
            self.run(vid, cancelled=lambda: vid in self._drop)
            self._outcome(vid, None)
        except NoRoom:
            self._outcome(vid, "final_room")  # queda con final_pending: se retoma más tarde (ya se avisó en la consola)
        except Exception:  # noqa: BLE001 — un video que falla no frena a los demás; queda en app.log
            diag.exception("ajuste.video")
            if vid not in self._drop:  # la que se detuvo porque el video se rehace no cuenta como fallo del nuevo
                self._outcome(vid, "final_fail")
        finally:
            self._pending.discard(vid)
            if vid in self._drop:
                self._drop.discard(vid)
                try:  # se rehízo más rápido de lo que esta tardó en detenerse: su aviso se perdió
                    if self.wanted(vid):
                        self.request(vid)
                except Exception:  # noqa: BLE001
                    diag.exception("ajuste.pedir")
            try:  # la biblioteca deja de mostrarla en curso (o la ofrece de nuevo si quedó a medias)
                self.notify({"type": "final_state", "videos": {vid: self.state(vid)}})
            except Exception:  # noqa: BLE001
                diag.exception("ajuste.estado")

    def _outcome(self, vid: str, fail: str | None):
        """Anota en la transcripción cómo terminó: un fallo (`final_fail` {n, t}) o sin lugar en la gráfica
        (`final_room`) hacen esperar a la pasada automática (held_back); una pasada terminada borra los dos."""
        try:
            v = self.vaults.of(vid)
            tr = v.store.open(vid) if v else None
            if tr is None:
                return
            if fail is None and ("final_pass" not in tr.data or not ({"final_fail", "final_room"} & tr.data.keys())):
                return
            with _locked(tr):  # Transcript.save() de otro hilo recorre este mismo dict (el candado no es reentrante)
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
        except Exception:  # noqa: BLE001 — anotarlo no debe frenar la cola de pasadas
            diag.exception("ajuste.anotar")

    def run(self, vid: str, cancelled=lambda: False) -> dict:
        """La pasada final del video: personas y voces fijas → traducción revisada → frases a tiempo → voz."""
        v = self.vaults.of(vid)
        if not v:
            return {}
        tr = v.store.open(vid)
        if cancelled():
            return {}
        if not tr.translates:  # solo transcribir: no hay nada que ajustar
            if tr.data.pop("final_pending", None):
                tr.save()
            return {}
        # el canal ayuda a corregir nombres mal oídos («InSpace» por Latent Space)
        entry = (v.library.data.get("videos") or {}).get(vid) or {}
        self._channel = entry.get("channel") or ""
        self._vid = vid
        self._title = tr.data.get("name") or entry.get("title") or ""  # los agregados en lote no lo guardan en la transcripción
        t0 = time.time()
        out: dict = {"t": {}}
        lap = [t0]

        def mark(stage):  # cuánto tardó cada etapa
            now = time.time()
            out["t"][stage] = round(now - lap[0], 1)
            lap[0] = now
        if not tr.data.get("people_pass") and self.media:
            out["people"] = self._people(vid, tr, cancelled)
            if cancelled():  # agrupó las frases de antes: las nuevas necesitan su propia pasada
                tr.data.pop("people_pass", None)
                tr.save()
                return out
        mark("people")
        plan = self.agent.final_plan() if self.agent.can_fit() else None
        if plan is None:
            print(f"[final] {vid}: el modelo de este equipo no revisa ni acorta traducciones", flush=True)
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

    # ------------------------------------------------------------ 1. personas
    def _people(self, vid: str, tr, cancelled=lambda: False) -> dict:
        from .finish import regroup
        from .processor import decode_audio

        try:
            path = self.media(vid)
        except FileNotFoundError:  # sin el audio original (se borró la copia): las personas quedan como están
            return {}
        if not path or not path.exists():
            return {}
        audio = decode_audio(path)
        with self.dubber._lock:
            vv = self.dubber.voices(tr)
            res = regroup(tr, vv, self.dubber.embedder, audio)
        if cancelled():  # el video se rehace: estas personas son de frases que ya no existen
            return {}
        tr.save()
        by_id = {s["id"]: s for s in tr.segments}
        for sid in res["changed"]:
            self.notify({"type": "bg", "video": vid, "msg": {"type": "speaker", "id": sid,
                                                              "speaker": by_id[sid]["speaker"]}})
        # la pestaña «Personas» se rehace con la lista final y sus voces nuevas
        refs = {k: self.url(vid, f"/voices/{vid}/{m['file']}") for k, m in vv.meta.items() if m.get("file")}
        self.notify({"type": "bg", "video": vid, "msg": {
            "type": "people", "speaker_names": tr.data.get("speaker_names") or {},
            "voice_map": tr.data.get("voice_map") or {}, "voice_refs": refs, "redub": 0}})
        print(f"[final] {vid}: {res['people']} personas, {len(res['changed'])} frases cambiaron de persona", flush=True)
        return {"people": res["people"], "changed": len(res["changed"])}

    # ------------------------------------------------------- 2. traducción fiel
    def _revise(self, vid: str, tr, plan: dict, cancelled) -> int:
        from . import revise

        order = sorted(tr.segments, key=lambda s: s["start"])
        todo = [(i, s) for i, s in enumerate(order) if s.get("translation") and not s.get("manual") and not s.get("rev")]
        if not todo:
            return 0
        title = getattr(self, "_title", "") or tr.data.get("name", "")
        if getattr(self, "_channel", ""):
            title += f" ({self._channel})"
        # los nombres del video (descripción, etiquetas, glosario, texto en pantalla): «Omnigens» → Omnigent (vt/names.py)
        from . import names as video_names

        vaults = getattr(self, "vaults", None)
        if vid.startswith("yt_") and getattr(self, "describe", None):
            self.describe(vid[3:])  # los descargados antes de guardar la descripción
        listed = video_names.video_names(vaults.of(vid) if vaults else None, vid, " ".join(s["text"] for s in order))
        prompts, asked = [], []
        for i, s in todo:
            draft = (s.get("fit") or {}).get("draft") or s["translation"]  # lo ya acortado se revisa completo
            asked.append((draft, s["translation"]))
            before = [x["text"] for x in order[max(0, i - revise.CONTEXT):i]]
            after = [] if revise.is_cut(s["text"]) else [x["text"] for x in order[i + 1:i + 1 + revise.AFTER]]
            prompts.append(revise.prompt(title, before, s["text"], draft, tr.lang, tr.target, after=after, names=listed))
        print(f"[final] {vid}: revisando {len(todo)} traducciones", flush=True)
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
                        continue  # la editaste o se volvió a traducir mientras se revisaba: queda la de ahora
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
        """El trato: una frase revisada que le habla a varios pasa a plural sin cambiar nada más. Lo dice el inglés
        («you guys», «those of you») o, si puede ser al público («if you're watching this»), se le pregunta al modelo
        (revise.several, tools/lab/address.py). El «you» general queda en «tú»: un solo trato por persona. Queda anotado
        en rev["addr"] para no pedirlo de nuevo."""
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
                # sin respuesta (se acabó el turno) o la frase cambió mientras tanto: se pregunta la próxima vez
                if w.strip() and s.get("rev") and s["translation"] == asked[s["id"]]:
                    s["rev"]["addr"] = "group" if revise.is_group(w) else "one"
            for s, ans in zip(group, fixed):
                if s.get("manual") or s["translation"] != asked[s["id"]]:
                    continue
                new = revise.clean(ans, s["translation"])
                # solo si cambió lo que le habla al oyente: «estaba creando» → «estaban creando» cambiaba quién hace qué
                if new and new != s["translation"] and not s.get("manual") and revise.plural_only(s["translation"], new):
                    s["translation"] = new
                    items.append({"id": s["id"], "translation": new})
                    done += 1
        tr.save()
        if items:
            self.notify({"type": "bg", "video": vid, "msg": {"type": "translations", "items": items}})
        print(f"[final] {vid}: {len(group)} frases le hablan a varios, {done} pasadas a plural", flush=True)
        return done

    def _ask(self, vid, prompts, plan, cancelled, **kw) -> list[str]:
        # el modelo no cabe junto a Whisper, el traductor y la voz: corre con la GPU para sí (los demás duermen y
        # vuelven al terminar) en turnos de SLICE_S como mucho. Entre turno y turno la GPU pasa por orden de llegada
        # (FairLock) a la cola: el video que estás viendo no espera la pasada final de otro. Pasado el turno, sigue
        # mientras nadie más espere la GPU (Resources.contended): cada turno cargaba y soltaba el modelo.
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
            if got is None:  # la gráfica no tiene lugar (otro programa): se reintenta sin frenar a la cola
                misses += 1
                if misses > ROOM_TRIES:
                    print(f"[final] {vid}: la gráfica no tiene lugar; la pasada queda para después", flush=True)
                    raise NoRoom(vid)
                t0 = time.monotonic()
                while time.monotonic() - t0 < 60 and not cancelled():
                    time.sleep(1)
                continue
            if not got:
                break
            out += got
        return out + [""] * (len(prompts) - len(out))

    # ------------------------------------------------- duración a ritmo natural
    def _natural(self, tr, cancelled) -> dict[int, float]:
        """Cuánto duraría cada frase con su voz y su texto de ahora (la del doblaje si no cambió; si no, la estima
        el motor de voz sin generar audio)."""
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

    # --------------------------------------------------------- 3. frases a tiempo
    def _fit(self, vid: str, tr, plan: dict, nat: dict[int, float], cancelled) -> dict:
        slot = {s["id"]: self.dubber.slot(tr, s) for s in tr.segments}
        todo = [s for s in tr.segments if s.get("translation") and not s.get("manual") and not s.get("fit")
                and nat.get(s["id"]) and nat[s["id"]] > slot[s["id"]] * TIGHT][:MAX_PER_VIDEO]
        if not todo:
            return {"tight": 0, "fitted": 0}
        print(f"[final] {vid}: {len(todo)} frases no caben en su tiempo", flush=True)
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
        # el puntaje del traductor no ve una idea entera que falta («still under patent so we can't tell you much»):
        # el modelo confirma que la versión corta dice todo lo de la completa. Si no, se prueba la siguiente que quepa, y
        # si ninguna pasa queda la completa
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
            # las dos preguntas de cada versión en un solo turno: el modelo se carga una vez por ronda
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
                    continue  # la editaste (o cambió) mientras se acortaba: queda la tuya
                s["fit"] = {"draft": s["translation"], **info}
                s["translation"] = text
            nat[s["id"]] = info["natural"]
            done += 1
            self.notify({"type": "bg", "video": vid, "msg": {"type": "translations", "items": [
                {"id": s["id"], "translation": text, "fit": s["fit"]}]}})
        tr.save()
        return {"tight": len(todo), "fitted": done}

    def _measure(self, tr, vv, rows: list[tuple[dict, list[str]]], cancelled) -> tuple[dict, dict]:
        """Cuánto duraría cada versión con su voz y qué tan fiel es, en pocas llamadas: las versiones de cada persona
        van juntas al motor de voz y los pares (original, versión) en tandas al traductor. De a una frase eran dos
        llamadas por frase, cada una con su turno en la GPU. Devuelve {fila: [segundos]} y {fila: [puntaje del
        borrador, puntajes de las versiones]}."""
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
            got = self.gpu.submit(self.res.run, ("mt",), partial(self.translator.score, src, tgt, src=tr.lang)).result()
            if not got or len(got) != len(tgt):
                continue
            i = 0
            for k in part:
                n = len(rows[k][1]) + 1
                scores[k] = got[i:i + n]
                i += n
        return secs, scores

    # ------------------------------------------------------------- 4. voz final
    def _redub(self, vid: str, tr, cancelled) -> int:
        """Vuelve a doblar lo que cambió: el texto, la persona o la referencia de su voz."""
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
                continue  # la que corregiste suena con la toma que elegiste
            if str(s.get("speaker")) in chosen:  # una voz elegida a mano en «Personas»: su referencia es otra
                stale = d.get("text") != s["translation"] or d.get("voice") != s.get("speaker")
            else:
                stale = (d.get("text") != s["translation"] or d.get("voice") != s.get("speaker")
                         or d.get("ref") != want[s["id"]])
            if stale:
                todo.append(s)
        if todo:
            print(f"[final] {vid}: doblando de nuevo {len(todo)} frases", flush=True)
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
