"""Modo reposo: los modelos ocupan la GPU solo mientras se procesa un video.

Cada uso de un modelo pasa por `Resources.use(...)`: si estaba dormido se
despierta (carga) y queda marcado como ocupado. Un hilo vigila la inactividad:

  sin uso por `idle_s`  →  Whisper y el traductor pasan a la RAM (vuelven en
                           ~1 s) y el modelo de voz también (~1 s).
  sin uso por `deep_s`  →  (2 min) se cierra el proceso de voz: en la GPU queda solo
                           el contexto mínimo del servidor (~110 MB).

Medido en RTX 4060: Whisper + traductor 2.7 GB → 0.1 GB en reposo; voz
2.1 GB → 0.85 GB (RAM) → 0 GB (proceso cerrado).

Con memoria unificada (DGX Spark) «pasar a la RAM» no libera nada: el servidor
usa `idle_s = deep_s` y se duerme directo al cerrar la voz.
"""

import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext


# lo que la GPU deja libre para Windows (dibujar las ventanas, el navegador) cuando un modelo la toma para sí
DESKTOP_MB = 768
# lo que ocupa cada modelo al cargarse en la GPU (aprox., con su pico al calcular)
LOAD_MB = {"asr": 1800, "mt": 700, "tts": 2800}
ROOM_WAIT_S = 30


class FairLock:
    """Candado por orden de llegada (el de Python no garantiza turnos): el
    reconocimiento pide la GPU en cuanto la suelta y dejaba a la voz esperando
    (una frase llegó a tardar 75 s)."""

    def __init__(self):
        self._cond = threading.Condition()
        self._next = 0
        self._serving = 0

    def __enter__(self):
        with self._cond:
            ticket = self._next
            self._next += 1
            while ticket != self._serving:
                self._cond.wait()

    def __exit__(self, *exc):
        with self._cond:
            self._serving += 1
            self._cond.notify_all()

    def waiting(self) -> int:
        """Cuántos esperan su turno (sin contar a quien lo tiene)."""
        with self._cond:
            return max(0, self._next - self._serving - 1)


class Turn(ThreadPoolExecutor):
    """El hilo de la GPU o el de la voz: un trabajo a la vez. Lo que pide la persona (`Resources.run`) cuenta como en
    espera desde que entra en la fila: si la cola está descansando en este mismo hilo, deja de descansar y lo atiende."""

    def __init__(self, name: str):
        super().__init__(max_workers=1, thread_name_prefix=name)
        self.res: "Resources | None" = None

    def submit(self, fn, /, *args, **kw):
        res = self.res
        if res is None or fn != res.run:
            return super().submit(fn, *args, **kw)
        res.expect(1)
        try:
            job = super().submit(fn, *args, **kw)
        except BaseException:
            res.expect(-1)
            raise
        job.add_done_callback(lambda _: res.expect(-1))
        return job


class Resources:
    def __init__(self, asr, translator, tts=None, idle_s: float = 45, deep_s: float = 120, on_change=None):
        self.asr = asr
        self.translator = translator
        self.tts = tts
        self.idle_s = idle_s
        self.deep_s = deep_s
        self.on_change = on_change or (lambda state: None)
        self._lock = threading.RLock()
        self._busy = 0
        self._last = time.monotonic()
        self.state = "reposo"  # reposo | cargando | activo
        self._loaded = {"asr": False, "mt": False, "tts": False}
        self._part_locks = {p: threading.Lock() for p in self._loaded}
        self._compute = FairLock()  # un cálculo en la GPU a la vez, por orden de llegada
        self._shared = threading.Event()  # sin marcar: el resumen tiene la GPU (exclusive) y no se carga nada
        self._shared.set()
        self._loading_wait = 0  # cuántos esperan para cargar un modelo mientras alguien tiene la GPU para sí
        # red de seguridad de la VRAM: antes de cargar un modelo, si lo libre no alcanza para él y DESKTOP_MB para
        # Windows, se le pide al agente que suelte la suya (vt/app.py conecta gpu_free y make_room). Sin esto, el agente
        # que conversa y la voz juntos podían pasar los 8 GB y congelar la PC.
        self.gpu_free = None
        self.make_room = lambda force=False: False
        # el reloj de la tarjeta mientras se calcula: vt/app.py lo sostiene en una NVIDIA dedicada (vt/gpuclock.py)
        self.clock = nullcontext
        self.rest = lambda: 0.0  # y cuánto descansa la cola por segundo trabajado (gpuclock.rest)
        self._waiting = 0  # pedidos de la persona (run) esperando la GPU: con uno, la cola no descansa
        # últimos cálculos (parte, segundos, momento): Rendimiento muestra si algo va lento (vt/perf.py)
        self.recent: deque = deque(maxlen=200)
        threading.Thread(target=self._watch, daemon=True).start()

    # ------------------------------------------------------------------ uso
    @contextmanager
    def use(self, *parts: str):
        """`with res.use("asr"):` garantiza el modelo cargado durante el bloque."""
        with self._lock:
            self._busy += 1
            self._last = time.monotonic()
        try:
            self._wake(parts)
            yield
        finally:
            with self._lock:
                self._busy -= 1
                self._last = time.monotonic()

    def expect(self, n: int):
        """La persona espera (1) o ya no (-1) algo de la GPU: mientras tanto, la cola no descansa."""
        with self._lock:
            self._waiting += n

    def run_queued(self, parts: tuple, fn, *args):
        """Como `run`, para lo que nadie está esperando (la cola, la pasada final): después de calcular deja la GPU
        quieta lo que pida `rest`, sin soltar el turno, salvo que la persona necesite la GPU."""
        return self._run(parts, fn, args, rest=True)

    def run(self, parts: tuple, fn, *args):
        """Ejecuta `fn(*args)` con esos modelos cargados (para run_in_executor).

        Los cálculos van por turnos: en 8 GB, el pico de memoria del reconocimiento
        sumado al de la voz desbordaba la GPU a memoria compartida (cada paso pasaba
        de 0.3 s a decenas de segundos). La GPU ya trabaja al ~97 %: turnar no le
        resta velocidad. El reloj se sostiene (self.clock): con tandas cortas y turnos, el driver no las toma por carga."""
        return self._run(parts, fn, args)

    def _run(self, parts, fn, args, rest: bool = False):
        with self.clock(), self.use(*parts):
            if not rest:
                self.expect(1)
            with self._compute:
                if not rest:
                    self.expect(-1)
                t = time.perf_counter()
                try:
                    return fn(*args)
                finally:
                    took = time.perf_counter() - t
                    self.recent.append((parts[0] if parts else "", took, time.time()))
                    end = time.perf_counter() + (min(10.0, took * self.rest()) if rest else 0)
                    while time.perf_counter() < end and not self._waiting:
                        time.sleep(0.02)

    def exclusive(self, need_mb: int, free_mb, fn, release=None, cancelled=lambda: False, wait_s: float = 20):
        """Ejecuta `fn()` con la GPU para sí (el resumen, vt/summaries.py): nada más calcula mientras
        tanto. Si no hay `need_mb` libres (`free_mb()`), duerme los modelos cargados y los vuelve a
        cargar al terminar: el resumen no cabe junto a la voz en 8 GB, y si no cabe, la GPU desborda a
        memoria compartida (lo medido en tools/lab/summary.py pasó de 33 s a minutos por tramo).
        `release()` suelta el modelo propio al terminar, siempre: si se quedaba cargado (había lugar al empezar), la voz
        se cargaba a su lado, la VRAM se pasaba de 8 GB, el driver desbordaba a la memoria compartida y Windows se
        quedaba sin gráfica para dibujar las ventanas (la PC congelada, solo el cursor se movía).
        Siempre deja DESKTOP_MB libres para Windows, y si ni durmiendo a los demás hay lugar (otro programa ocupa la
        gráfica), espera hasta wait_s y devuelve None sin cargar nada."""
        need_mb += DESKTOP_MB

        def short() -> bool:  # sin dato de nvidia-smi (None) se toma como falta de lugar: se duerme a los demás
            f = free_mb()
            return f is None or f < need_mb

        with self.use():
            self.expect(1)
            with self._compute:
                self.expect(-1)
                was: list[str] = []
                self._shared.clear()
                try:  # pase lo que pase (una voz caída al dormirla), la GPU vuelve a quedar compartida al salir
                    # un modelo que ya empezó a cargarse (pasó _shared.wait antes del clear) termina antes de medir
                    for lk in self._part_locks.values():
                        lk.acquire()
                    try:
                        if short():
                            was = [p for p, on in self._loaded.items() if on]
                            if "asr" in was:
                                self.asr.unload()
                            if "mt" in was:
                                self.translator.unload()
                            if "tts" in was and self.tts:
                                self.tts.offload()
                            self._loaded = {p: False for p in self._loaded}
                    finally:
                        for lk in self._part_locks.values():
                            lk.release()
                    if short() and self.tts:
                        # la voz dormida conserva su contexto de CUDA (~900 MB): si eso falta, se cierra el proceso
                        # (el próximo uso lo abre de nuevo)
                        self.tts.offload(deep=True)
                    t0 = time.monotonic()
                    while (f := free_mb()) is not None and f < need_mb:
                        # otro programa ocupa la gráfica: nunca cargar por encima de lo que hay. Se espera poco (lo
                        # que tarda el driver en liberar): quien llama reintenta más tarde sin frenar a la cola
                        if cancelled() or time.monotonic() - t0 > wait_s:
                            return None
                        time.sleep(1)
                    t = time.perf_counter()
                    try:
                        return fn()
                    finally:
                        self.recent.append(("sum", time.perf_counter() - t, time.time()))
                        if release:
                            release()
                finally:
                    self._shared.set()
                    if was:  # quien los tenía cargados los espera así
                        self._wake(was)

    def contended(self) -> bool:
        """¿Alguien espera la GPU? (un cálculo en la fila del FairLock o un modelo que no puede cargarse mientras
        otro la tiene para sí). Quien la tiene para sí la suelta al terminar lo que está haciendo (Fitter._ask)."""
        return self._compute.waiting() > 0 or self._loading_wait > 0

    def info(self) -> dict:
        return {"state": self.state, "busy": self._busy, "idle_s": round(time.monotonic() - self._last, 1),
                "loaded": dict(self._loaded)}

    def touch(self):
        """Actividad sin modelo (p. ej. audio llegando): posterga el reposo."""
        self._last = time.monotonic()

    def _room(self, part: str):
        if self.gpu_free is None or part == "tts" and not self.tts:
            return
        need = LOAD_MB.get(part, 0) + DESKTOP_MB
        try:
            if self.gpu_free() >= need:
                return
            # el driver libera la memoria de un proceso cerrado (el modelo del agente, la voz) con algo de demora:
            # cargar enseguida juntaba los dos un instante (el vigilante vio 154 MB libres). Si el agente está
            # respondiendo, se le pide de nuevo; pasada la mitad de la espera se corta su respuesta: lo que se
            # pierde es una respuesta, no la gráfica de Windows
            t0 = time.monotonic()
            while self.gpu_free() < need and time.monotonic() - t0 < ROOM_WAIT_S:
                self.make_room(force=time.monotonic() - t0 > ROOM_WAIT_S / 2)
                time.sleep(0.5)
            if self.gpu_free() < need:
                print(f"[recursos] {part}: se carga con {self.gpu_free()} MB libres (otro programa ocupa la gráfica)",
                      flush=True)
        except Exception:
            pass  # sin nvidia-smi: se carga como siempre

    def _wake(self, parts):
        if any(not self._loaded[p] for p in parts):
            self._wait_shared()  # el resumen tiene la GPU: se carga cuando la suelte
        # un candado por modelo: cargar la voz (~20 s la primera vez) no frena a Whisper
        for p in parts:
            with self._part_locks[p]:
                while not self._loaded[p] and not self._shared.is_set():
                    # el resumen tomó la GPU entre el wait de arriba y este candado: se espera a que la suelte
                    self._part_locks[p].release()
                    try:
                        self._wait_shared()
                    finally:
                        self._part_locks[p].acquire()
                if self._loaded[p]:
                    continue
                before = self.state
                self._set("cargando")
                self._room(p)
                try:
                    if p == "asr":
                        self.asr.load()
                    elif p == "mt":
                        self.translator.load()
                    elif p == "tts" and self.tts:
                        self.tts.onload()
                except Exception:
                    self._set(before if before != "cargando" else "reposo")  # no queda «cargando» para siempre
                    raise
                self._loaded[p] = True
        if all(self._loaded[p] for p in parts):
            self._set("activo")

    def _wait_shared(self):
        if self._shared.is_set():
            return
        with self._lock:
            self._loading_wait += 1
        try:
            self._shared.wait()
        finally:
            with self._lock:
                self._loading_wait -= 1

    # ---------------------------------------------------------------- reposo
    def sleep(self, deep: bool = False):
        for lk in self._part_locks.values():
            lk.acquire()
        try:
            with self._lock:
                if self._busy:
                    return
            if self._loaded["asr"]:
                self.asr.unload()
            if self._loaded["mt"]:
                self.translator.unload()
            if self.tts and (self._loaded["tts"] or deep):
                self.tts.offload(deep=deep)
            self._loaded = {"asr": False, "mt": False, "tts": False}
            self._set("reposo")
        finally:
            for lk in self._part_locks.values():
                lk.release()

    def _watch(self):
        deep_done = True
        while True:
            time.sleep(2)
            idle = time.monotonic() - self._last
            if self._busy:
                deep_done = False
                continue
            try:  # un error al dormir un modelo no puede matar al vigía (no volverían a dormir)
                if any(self._loaded.values()) and idle > self.idle_s:
                    self.sleep()
                if not deep_done and idle > self.deep_s:
                    self.sleep(deep=True)
                    deep_done = True
            except Exception as e:  # noqa: BLE001
                print(f"[recursos] reposo: {e}", flush=True)
                self._loaded = {"asr": False, "mt": False, "tts": False}

    def _set(self, state: str):
        if state != self.state:
            print(f"[recursos] {self.state} → {state}", flush=True)
            self.state = state
            try:
                self.on_change(state)
            except Exception:
                pass
