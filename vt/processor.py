"""Cola de procesamiento: el único lugar donde se procesan los videos guardados.

Procesa videos completos desde el disco (YouTube: data/youtube/<id>.m4a;
archivos: data/library/<id>.*) con el mismo pipeline de siempre
(reconocimiento → traducción → personas → voz) y guarda todo en la
transcripción del video. Lo ya procesado se salta.

Foco: el video que alguien está viendo va primero, empieza desde su punto de
reproducción y, si salta a una parte sin procesar, el procesamiento salta con
él. Al dejar de verlo sigue en la cola como cualquier otro (igual que una
descarga del navegador). Detener la cola frena los trabajos de fondo y las
descargas; el video que se está viendo se sigue procesando. Cada video también se
puede detener solo («held»): queda en su lugar sin descargarse ni procesarse.

Reconocimiento y voz comparten la GPU: el reconocimiento no se adelanta más de
unas pocas frases a la voz. Estado en data/queue.json.

La cola muestra solo lo que falta: un video que termina (procesado, o descargado con «Solo
descargar») sale de ella en el mismo aviso que lo da por terminado (`done` del mensaje «queue»,
para avisar a la persona) y sigue en la biblioteca. Lo que falló se queda, con su error, hasta
que se reintente o se quite.

Descargas: los videos de una playlist entran a la cola sin descargar. Un hilo
aparte los baja en orden (sin GPU), a lo sumo MAX_DOWNLOADED_AHEAD por delante
de lo procesado para no llenar el disco; la cola procesa solo lo descargado.
"""

import random
import threading
import time
from functools import partial
from pathlib import Path

import numpy as np

from . import clean, events, i18n, jsonio
from .streaming import Segment, StreamingTranscriber, speech_samples, vote_language
from . import diag

SR = 16000
CHUNK_S = 3.0
MAX_PENDING_DUBS = 3
MAX_AHEAD_OF_VOICE_S = 30  # el reconocimiento no se aleja más de esto de la última frase con voz
MAX_DOWNLOADED_AHEAD = 3   # videos descargados que esperan su turno (no llenar el disco)
# YouTube marca las ráfagas de descargas de una misma sesión: se espacian, y si pide
# verificar que no eres un bot, las descargas se pausan un rato en vez de reintentar
DOWNLOAD_GAP_S = (1, 3)       # pausa al azar entre descargas (modo normal: ~5 s por video)
CAREFUL_GAP_S = (8, 15)       # modo cuidadoso: tras una verificación de YouTube, hasta renovar cookies
BLOCK_PAUSE_S = 20 * 60       # pausa tras la verificación de YouTube
RETRY_AFTER_S = 10 * 60       # un video que falla espera antes de reintentar…
MAX_ATTEMPTS = 3              # …y tras 3 intentos queda en error
AUDIO_EXT = {".m4a", ".mp3", ".opus", ".ogg", ".wav", ".flac", ".aac", ".weba"}  # sin imagen


def finished(job: dict) -> bool:
    """¿Ya no le queda nada a este trabajo? Procesado, o descargado con «Solo descargar» (y sin el video
    completo pendiente de bajar). Un error no cuenta: se queda a la vista para reintentarlo o quitarlo."""
    return job["state"] in ("listo", "descargado") and not job.get("fetch_video") and not job.get("dl")


class Stopped(Exception):
    """Se detuvo la cola o ese video mientras se descargaba: no es un error (se retoma luego)."""


def decode_audio(path: Path) -> np.ndarray:
    import av

    out = []
    with av.open(str(path), options=dict(clean.AV_OPTIONS)) as c:
        res = av.AudioResampler(format="s16", layout="mono", rate=SR)
        for frame in c.decode(audio=0):
            for f in res.resample(frame):
                out.append(f.to_ndarray().reshape(-1))
        for f in res.resample(None):
            out.append(f.to_ndarray().reshape(-1))
    return np.concatenate(out).astype(np.float32) / 32768.0 if out else np.zeros(0, np.float32)


class Processor:
    def __init__(self, root: Path, store, library, asr, translator, dubber, res, gpu, tts_exec, notify,
                 youtube=None, session=lambda: "ninguna", vaults=None, order=lambda: "orden",
                 own_lang=lambda: None, translating=lambda: True):
        self.root = root
        self.own_lang = own_lang  # idioma propio (Ajustes): lo que se habla en él solo se transcribe
        self.translating = translating  # Ajustes › Uso: con «Transcribir y resumir», sin traductor ni voz
        self.on_done = lambda vid: None  # un video terminó (el resumen automático, vt/summaries.py)
        self.screen = None  # texto en pantalla (vt/screentext.py): se lee en paralelo, en la CPU
        self.vaults = vaults  # bibliotecas (vt/vaults.py): cada video se ubica en la suya
        self.order = order    # orden de descarga: "orden" (el de la cola) o "aleatorio"
        self.youtube, self.session = youtube, session
        self.path = root / "queue.json"
        self.store, self.library, self.asr = store, library, asr
        self.translator, self.dubber, self.res = translator, dubber, res
        self.gpu, self.tts_exec, self.notify = gpu, tts_exec, notify
        # dañada y sin copia buena (un apagón): queda aparte y la cola empieza vacía (vt/jsonio.py)
        # tomada por otro programa: la app no arranca (vt/jsonio.py · Unreadable) en vez de vaciarla
        self.data = jsonio.load_or_fail(self.path, None, check=lambda d: isinstance(d, dict) and isinstance(d.get("jobs"), list))[0] \
            or {"jobs": [], "paused": False}
        if self.data["jobs"]:
            for j in self.data["jobs"]:
                if j["state"] == "procesando":
                    j["state"] = "en cola"  # se cortó al cerrar el servidor: se retoma
            # lo que terminó con una versión anterior (que lo dejaba en la cola) sale ahora
            self.data["jobs"] = [j for j in self.data["jobs"] if not finished(j)]
        self.current: str | None = None
        self.blocked_until = 0.0  # YouTube pidió verificación: sin descargas hasta entonces
        self.careful = False      # y desde entonces, descargas más espaciadas
        self.focus = {"vid": None, "t": 0.0}
        self._audio = (None, None)  # último audio decodificado (para saltos sin redecodificar)
        self._cond = threading.Condition()
        self._last_note = 0.0
        self._titles_wake = threading.Event()
        threading.Thread(target=self._loop, daemon=True).start()
        if youtube:
            threading.Thread(target=self._download_loop, daemon=True).start()
            threading.Thread(target=self._titles_loop, daemon=True).start()

    # ------------------------------------------------------------------ API
    def _job(self, vid):
        return next((j for j in self.data["jobs"] if j["id"] == vid), None)

    def add(self, vid: str, front: bool = False):
        self.add_many([vid], front)

    def add_many(self, vids: list[str], front: bool = False, download_only: bool = False, audio_only: bool = False):
        """download_only: solo se descarga (sin GPU); queda "descargado" hasta que se pida procesarlo."""
        with self._cond:
            for vid in vids:
                job = self._job(vid)
                if job is None and download_only and self._has_media(vid):
                    continue  # ya está descargado: no hay nada que hacer (y no queda esperando en la cola)
                if job is None:
                    job = {"id": vid, "state": "en cola", "added": time.time(), "error": ""}
                    if download_only:
                        job["download_only"] = True
                    if audio_only:
                        job["audio_only"] = True  # se descarga solo el audio original
                    self.data["jobs"].append(job)
                elif download_only:
                    pass  # ya estaba: se deja como está (con «front», solo pasa adelante para bajarse ya)
                elif job["state"] in ("listo", "error", "descargado"):
                    job.update(state="en cola", error="")
                    job.pop("download_only", None)  # ahora sí se procesa
                elif job.get("download_only"):
                    job.pop("download_only", None)
                if front:  # prioridad: primero en la cola y deja atrás al trabajo de fondo en curso
                    job.pop("held", None)  # «Hacer primero» de algo detenido: sigue
                    self.data["jobs"].remove(job)
                    self.data["jobs"].insert(0, job)
                    job["prio"] = True
            self._save()
            self._cond.notify_all()
        self._broadcast()

    def remove_many(self, vids):
        vids = set(vids)
        with self._cond:
            self.data["jobs"] = [j for j in self.data["jobs"] if j["id"] not in vids]
            self._save()
            self._cond.notify_all()
        self._broadcast()

    def remove(self, vid: str):
        with self._cond:
            self.data["jobs"] = [j for j in self.data["jobs"] if j["id"] != vid]
            if self.focus["vid"] == vid:
                self.focus = {"vid": None, "t": 0.0}
            self._save()
            self._cond.notify_all()
        self._broadcast()

    def fetch_videos(self, vids) -> int:
        """«Bajar video»: de lo que se descargó solo con el audio, se baja el video completo
        (sin volver a traducir: la transcripción y las voces ya están)."""
        n = 0
        with self._cond:
            for vid in vids:
                v = self.library.data["videos"].get(vid) or {}
                if v.get("source") not in ("youtube", "link") or not v.get("audio_only"):
                    continue
                job = self._job(vid)
                if job is None:
                    done = self.progress(vid)["dub"] >= 0.99
                    job = {"id": vid, "state": "listo" if done else "descargado", "added": time.time(), "error": ""}
                    self.data["jobs"].append(job)
                elif job["state"] == "error":
                    job.update(state="descargado", error="")
                job["fetch_video"] = True
                job.pop("retry_at", None)
                job.pop("attempts", None)
                n += 1
            self._save()
            self._cond.notify_all()
        self._broadcast()
        return n

    def clear_done(self):
        with self._cond:
            self.data["jobs"] = [j for j in self.data["jobs"]
                                 if j["state"] not in ("listo", "error", "descargado") or j.get("fetch_video")]
            self._save()
        self._broadcast()

    def set_held(self, vid: str, held: bool):
        """Detiene (o deja seguir) un video de la cola: no se descarga ni se procesa hasta
        reanudarlo; lo avanzado queda guardado. Lo que se está viendo sigue igual."""
        with self._cond:
            job = self._job(vid)
            if job is None:
                return
            if held:
                job["held"] = True
                job.pop("prio", None)
            else:
                job.pop("held", None)
            self._save()
            self._cond.notify_all()
        self._broadcast()

    def _stopped(self, job) -> bool:
        """¿Hay que dejar este trabajo de fondo? (la cola o el video se detuvieron)"""
        return job["id"] != self.focus["vid"] and (self.data["paused"] or bool(job.get("held")))

    def set_paused(self, paused: bool):
        with self._cond:
            self.data["paused"] = paused
            self._save()
            self._cond.notify_all()
        events.emit("cola.pausa", paused=paused)
        self._broadcast()

    def _vid_event(self, name: str, vid: str, **extra):
        v = self._vault(vid)
        info = self.library.data["videos"].get(vid) or {}
        events.emit(name, v.id if v else None, video=vid, title=info.get("title", ""), **extra)

    def watch(self, vid: str, t: float):
        """Alguien empezó a ver `vid` en el segundo `t`: pasa primero."""
        if self.screen:
            self.screen.request(vid, front=True)
        if self.progress(vid)["dub"] >= 0.995:
            return  # ya está todo listo: no hace falta tocar la cola
        with self._cond:
            self.focus = {"vid": vid, "t": float(t)}
        self.add(vid, front=True)
        # los modelos empiezan a cargar ya (la voz tarda ~15 s desde el reposo profundo)
        kinds = ("asr", "mt", "tts") if self.translating() else ("asr",)
        threading.Thread(target=self.res.run, args=(kinds, lambda: None), daemon=True).start()

    def position(self, vid: str, t: float):
        """Punto de reproducción del video que se está viendo (para seguir los saltos)."""
        if self.focus["vid"] == vid:
            self.focus["t"] = float(t)
            with self._cond:
                self._cond.notify_all()

    def unwatch(self, vid: str):
        with self._cond:
            if self.focus["vid"] == vid:
                self.focus = {"vid": None, "t": 0.0}
                self._cond.notify_all()
        self._broadcast()

    def progress(self, vid: str) -> dict:
        """Fracción reconocida (tiempo cubierto) y doblada, sobre el video completo."""
        v = self.library.data["videos"].get(vid, {})
        if not v.get("media"):  # sin descargar: nada procesado (y sin abrir su transcripción)
            return {"asr": 0.0, "dub": 0.0}
        dur = v.get("duration") or 0
        tr = self.store.open(vid, v.get("title", ""))
        covered = sum(b - a for a, b in tr.covered)
        segs = [s for s in tr.segments if s.get("translation")]
        dubbed = sum(1 for s in segs if s.get("dub"))
        asr = min(1.0, covered / dur) if dur else 0.0
        dub = asr * (dubbed / len(segs)) if segs else 0.0
        return {"asr": round(asr, 3), "dub": round(dub if self.dubber and tr.translates else asr, 3)}

    def _vault(self, vid: str):
        return self.vaults.of(vid) if self.vaults else None

    def _url(self, vid: str, u: str) -> str:
        v = self._vault(vid)
        return v.url(u) if v else u

    def pending(self, vid: str) -> bool:
        j = self._job(vid)
        return bool(j and j["state"] in ("en cola", "procesando"))

    def busy(self, vid: str) -> bool:
        """¿Se está descargando o procesando? (para no moverlo a otra biblioteca a medias)"""
        j = self._job(vid)
        return self.current == vid or bool(j and j.get("dl"))

    def public(self) -> dict:
        jobs = []
        for j in self.data["jobs"]:
            try:
                p = self.progress(j["id"])
            except Exception:
                p = {"asr": 0, "dub": 0}
            v = self._vault(j["id"])
            jobs.append({**j, **p, "watching": j["id"] == self.focus["vid"], "downloaded": self._has_media(j["id"]),
                         "lib": v.id if v else ""})
        return {"type": "queue", "paused": self.data["paused"], "current": self.current, "jobs": jobs, "careful": self.careful,
                "blocked_until": self.blocked_until if self.blocked_until > time.time() else 0}

    # ---------------------------------------------------------------- bucle
    def _next(self):
        fv = self.focus["vid"]
        job = self._job(fv) if fv else None
        if job and job["state"] not in ("listo", "error") and not self._away(fv):
            return job
        if self.data["paused"]:
            return None
        return next((j for j in self.data["jobs"] if j["state"] == "en cola" and not j.get("held")
                     and not j.get("download_only") and self._has_media(j["id"]) and not self._away(j["id"])), None)

    def _away(self, vid: str) -> bool:
        """¿Se está mudando o borrando? Se toma cuando termine: ahora no tiene dónde guardar."""
        v = self._vault(vid)
        return bool(v and v.store.away(vid))

    def _has_media(self, vid: str) -> bool:
        return bool((self.library.data["videos"].get(vid) or {}).get("media"))

    # ------------------------------------------------------------- títulos
    def kick_titles(self):
        """Videos recién importados: sus títulos se buscan ya (sin esperar la próxima vuelta)."""
        self._titles_wake.set()

    def _pending_titles(self, skip: set) -> list[tuple]:
        """(biblioteca, video) de YouTube que todavía se llaman por su id, en todas las bibliotecas."""
        libs = [v.library for v in self.vaults.all()] if self.vaults else [self.library]
        return [(lib, vid) for lib in libs for vid, v in list(lib.data["videos"].items())
                if vid.startswith("yt_") and vid not in skip and v.get("title") == vid[3:] and not v.get("renamed")]

    def _titles_loop(self):
        """Título y canal de los videos que se importaron solo con su enlace.

        Al importar miles de enlaces aparecen al instante con su id; acá se completan de
        a poco (3 consultas a la vez, con pausas: miles juntas son la ráfaga que YouTube
        marca). Como recorre la biblioteca, lo que quedó a medias (servidor cerrado,
        YouTube que no respondió) se retoma al volver a abrir y se reintenta cada hora."""
        from concurrent.futures import ThreadPoolExecutor

        failed: dict[str, float] = {}  # video → cuándo reintentar
        pool = ThreadPoolExecutor(3)

        def one(vid):
            info = self.youtube.quick_info(vid[3:])
            time.sleep(0.3)
            return info

        while True:
            now = time.time()
            for vid in [v for v, t in failed.items() if t <= now]:
                failed.pop(vid)
            pending = self._pending_titles(set(failed))
            if not pending:
                self._titles_wake.wait(timeout=min([t - now for t in failed.values()] + [3600]))
                self._titles_wake.clear()
                continue
            for k in range(0, len(pending), 30):  # se guarda y se avisa cada 30
                chunk = pending[k:k + 30]
                infos = pool.map(lambda p: one(p[1]), chunk)
                changes: dict = {}
                for (lib, vid), info in zip(chunk, infos):
                    if info.get("title") and info["title"] != vid[3:]:
                        changes.setdefault(lib, {})[vid] = {"title": info["title"], "channel": info.get("channel", "")}
                    else:
                        failed[vid] = time.time() + 3600
                for lib, ch in changes.items():
                    # solo si sigue con el id (se pudo descargar o renombrar mientras tanto)
                    lib.set_fields({v: f for v, f in ch.items() if (lib.data["videos"].get(v) or {}).get("title") == v[3:]})
                if changes:
                    self.notify({"type": "library_changed"})

    # ------------------------------------------------------------- descargas
    def unblock(self):
        """Cookies nuevas: las descargas siguen sin esperar el fin de la pausa."""
        with self._cond:
            self.blocked_until = 0.0
            self.careful = False  # sesión nueva: vuelve el modo normal
            for j in self.data["jobs"]:
                j.pop("retry_at", None)
            self._cond.notify_all()
        self._broadcast()

    def _account(self):
        from . import ytsession

        return ytsession.get(self.youtube.cookies.parent)

    def _account_changed(self):
        from . import cookies

        self.notify(cookies.message(self.youtube.cookies))

    def _next_download(self):
        if time.time() < self.blocked_until:
            return None
        # detenida la cola, tampoco se descarga (salvo lo que se está viendo)
        fv = self.focus["vid"]
        if self.data["paused"]:
            job = self._job(fv) if fv else None
            v = self.library.data["videos"].get(fv) or {} if fv else {}
            if job and job["state"] == "en cola" and not self._away(fv) and not v.get("media") and v.get("source") in ("youtube", "link"):
                return job
            return None
        now = time.time()
        # pocas descargas por delante de lo procesado (con miles importados, el disco se
        # llenaría); lo que se hace primero o se pide abrir se descarga enseguida
        waiting, capped = 0, None
        shuffle = self.order() == "aleatorio"
        pending = []
        for j in self.data["jobs"]:
            if j.get("retry_at", 0) > now or j.get("held") or self._away(j["id"]):
                continue
            if j.get("fetch_video"):  # «Bajar video»: no cuenta para el límite (no espera a la GPU)
                if shuffle:
                    pending.append(j)
                elif capped is None:
                    capped = j
                continue
            if j["state"] != "en cola":
                continue
            v = self.library.data["videos"].get(j["id"]) or {}
            if v.get("media"):
                waiting += 0 if j.get("download_only") else 1
            elif v.get("source") in ("youtube", "link"):
                if j.get("prio"):
                    return j
                if shuffle:
                    pending.append(j)
                elif capped is None and (waiting < MAX_DOWNLOADED_AHEAD or j.get("download_only")):
                    capped = j
        if shuffle and pending:
            # aleatorio: lo que se hace primero sigue primero; del resto, cualquiera (así se descarga variado)
            ok = [j for j in pending if waiting < MAX_DOWNLOADED_AHEAD or j.get("download_only") or j.get("fetch_video")]
            return random.choice(ok) if ok else None
        return capped

    def _download_loop(self):
        while True:
            with self._cond:
                while (job := self._next_download()) is None:
                    self._cond.wait(timeout=30)
            vid = job["id"]
            last = [0.0]

            def progress(stage, frac, title=None, stats=None, job=job):
                if self._stopped(job) or self._job(vid) is not job:
                    raise Stopped()  # yt-dlp deja el .part y la próxima vez sigue desde ahí
                job["dl"] = {"stage": stage, "pct": round(frac * 100), **(stats or {})}
                v = self._vault(vid)
                events.emit("descarga.progreso", v.id if v else None, video=vid, **job["dl"])
                if time.time() - last[0] > 1 or stage == "listo":
                    last[0] = time.time()
                    self._broadcast()

            try:
                if self.session() == "cuenta":  # cuenta conectada: se renueva si pasó una semana
                    try:
                        self._account().ensure_fresh(self._account_changed)
                    except OSError as e:  # no es culpa del video: se descarga con las que hay
                        print(f"[youtube] no se pudo renovar la sesión: {e}", flush=True)
                audio_only = bool(job.get("audio_only")) and not job.get("fetch_video")
                vault = self._vault(vid)  # se descarga en la carpeta de su biblioteca
                if vault:
                    info = vault.download(vid, progress, self.session(), audio_only=audio_only, careful=self.careful)
                else:
                    info = self.youtube.fetch(vid[3:], progress, self.session(), audio_only=audio_only,
                                              careful=self.careful)
                self.library.set_field(vid, media=info["video"] or info["audio"], audio=info["audio"],
                                       audio_only=bool(info.get("audio_only")),
                                       **{k: info[k] for k in ("title", "duration", "thumb", "channel", "categories")
                                          if info.get(k)})
                job.pop("dl", None)
                job.pop("attempts", None)
                job.pop("retry_at", None)
                if job.pop("fetch_video", None):  # ya tiene el video: queda en el estado que tenía
                    job.pop("audio_only", None)
                elif job.get("download_only"):  # «Solo descargar»: listo para ver o exportar el original
                    job["state"] = "descargado"
                self._vid_event("video.descargado", vid, audio_only=bool(info.get("audio_only")))
            except Exception as e:
                from .youtube import friendly_error, permanent_error

                job.pop("dl", None)
                msg = str(e)
                if isinstance(e, Stopped) or self._stopped(job) or self._job(vid) is not job:
                    print(f"[descarga] {vid}: detenida", flush=True)  # se retoma al reanudar
                elif "confirm you" in msg and "bot" in msg:
                    print(f"[descarga] {vid}: {e}", flush=True)
                    self.careful = True
                    # con la cuenta conectada se renueva la sesión y se sigue sin la pausa
                    if self.session() == "cuenta" and self._account().renew(self._account_changed):
                        job["retry_at"] = time.time() + random.uniform(*CAREFUL_GAP_S)
                    else:
                        # verificación de YouTube: todas las descargas esperan; el video no queda en error
                        self.blocked_until = time.time() + BLOCK_PAUSE_S
                        self.notify({"type": "yt_blocked", "until": self.blocked_until,
                                     "error": friendly_error(e, self.session()), "session": self.session(),
                                     "account": self._account().status()})
                        events.emit("youtube.bloqueo", until=self.blocked_until)
                else:
                    print(f"[descarga] {vid}: {e}", flush=True)
                    if "confirm your age" in msg and self.session() != "cuenta":
                        self.notify({"type": "yt_need_account", "reason": "edad",
                                     "account": self._account().status()})
                    job["attempts"] = job.get("attempts", 0) + 1
                    if job["attempts"] >= MAX_ATTEMPTS or permanent_error(e):
                        job.pop("fetch_video", None)
                        job.update(state="error", error=friendly_error(e, self.session()))
                        self._vid_event("video.error", vid, error=job["error"])
                    else:
                        job["retry_at"] = time.time() + RETRY_AFTER_S
            with self._cond:
                self._save()
                self._cond.notify_all()
            self._broadcast()
            self.notify({"type": "library_changed"})
            # espacio entre descargas (se interrumpe si hay que parar)
            with self._cond:
                self._cond.wait(timeout=random.uniform(*(CAREFUL_GAP_S if self.careful else DOWNLOAD_GAP_S)))

    def _loop(self):
        while True:
            with self._cond:
                while (job := self._next()) is None:
                    # uno que se está mudando no avisa al terminar: con algo pendiente, se vuelve a mirar
                    self._cond.wait(timeout=2 if any(j["state"] == "en cola" for j in self.data["jobs"]) else None)
                job["state"] = "procesando"
                self.current = job["id"]
                start = self.focus["t"] if self.focus["vid"] == job["id"] else 0.0
                self._save()
            self._broadcast()
            began = time.time()
            try:
                done = self._process(job["id"], start)
                if done:
                    self._audio = (None, None)  # terminado: el audio decodificado no se queda en memoria
                if self._job(job["id"]) is job:
                    job["state"] = "listo" if done else "en cola"
                    if done:
                        job.pop("prio", None)
                        self._vid_event("video.procesado", job["id"])
                        self.on_done(job["id"])
                        if not any(j["state"] in ("en cola", "procesando") for j in self.data["jobs"]):
                            events.emit("cola.terminada")
            except Exception as e:
                
                diag.exception("cola.video")
                job.update(state="error", error=str(e)[:200])
                self._vid_event("video.error", job["id"], error=job["error"])
            with self._cond:
                self.current = None
                self._save()
                # resguardo: un trabajo que se corta al instante no se reintenta en ráfaga
                if self._job(job["id"]) is job and job["state"] == "en cola" and time.time() - began < 0.5:
                    self._cond.wait(timeout=1.0)
            self._broadcast()

    def _interrupt(self, vid: str, span_start: float, pos: float) -> bool:
        """¿Hay que dejar este trabajo? (se quitó, se pausó, se mira otro video o se saltó)."""
        cur = self._job(vid)
        if cur is None:
            return True
        fv = self.focus["vid"]
        # un trabajo con prioridad (ya descargado) pasa delante del de fondo en curso;
        # lo avanzado queda guardado y se retoma después
        if fv != vid and not cur.get("prio"):
            first = next((j for j in self.data["jobs"] if j["state"] == "en cola" and self._has_media(j["id"])), None)
            if first and first.get("prio"):
                return True
        fj = self._job(fv) if fv else None
        # el video que se está viendo pasa primero, solo si le falta algo: si ya está
        # terminado, cederle el turno dejaba este trabajo empezando y cortándose sin fin
        if fv and fv != vid and fj and fj["state"] not in ("listo", "error"):
            return True
        if (self.data["paused"] or cur.get("held")) and fv != vid:
            return True
        if fv == vid:
            t = self.focus["t"]
            if not self._ready_at(vid, t) and (t < span_start - 1 or t > pos + 2):
                return True  # salto a una parte sin terminar: se retoma desde ahí
        return False

    def _ready_at(self, vid: str, t: float) -> bool:
        """¿Está listo lo que se va a escuchar en t? (reconocido y con voz los próximos 10 s)"""
        tr = self.store.open(vid)
        if not any(a - 0.5 <= t < b for a, b in tr.covered):
            return False
        return all(x.get("dub") or not x.get("translation") or not self.dubber or tr.transcribe_only
                   for x in tr.segments if t - 0.5 <= x["start"] < t + 10)

    def _media(self, vid: str) -> Path:
        v = self.library.data["videos"].get(vid) or {}
        src = v.get("audio") or v.get("media") or ""
        vault = self._vault(vid)
        if vault:
            f = vault.file(src)
            if f:
                return f
        if f := self._own_file(src):
            return f
        raise FileNotFoundError(i18n.t("el video no tiene copia en el servidor"))

    def video_file(self, vid: str) -> Path | None:
        """El archivo con imagen del video (None si solo se descargó el audio)."""
        v = self.library.data["videos"].get(vid) or {}
        src = v.get("media") or ""
        if v.get("audio_only") or not src or Path(src.split("?")[0]).suffix.lower() in AUDIO_EXT:
            return None
        vault = self._vault(vid)
        f = vault.file(src) if vault else None
        if f and f.exists():
            return f
        f = self._own_file(src)
        return f if f and f.exists() else None

    def _own_file(self, src: str) -> Path | None:
        """El archivo de una ruta /media/… en la carpeta de Principal."""
        for prefix, folder in (("/media/yt/", "youtube"), ("/media/lib/", "library")):
            if src.startswith(prefix):
                return jsonio.inside(self.root / folder, src.rsplit("/", 1)[-1].split("?")[0])
        return None

    def _load_audio(self, vid: str) -> np.ndarray:
        if self._audio[0] != vid:
            self._audio = (vid, decode_audio(self._media(vid)))
        return self._audio[1]

    def _process(self, vid: str, start: float) -> bool:
        print(f"[cola] {vid} desde {start:.0f}s", flush=True)
        audio = self._load_audio(vid)
        dur = len(audio) / SR
        title = (self.library.data["videos"].get(vid) or {}).get("title", "")
        if dur and not (self.library.data["videos"].get(vid) or {}).get("duration"):
            self.library.set_field(vid, duration=round(dur, 2))
        tr = self.store.open(vid, title)
        vault = self._vault(vid)
        if tr.detecting:
            self._detect(vid, tr, audio)
        elif tr.lang_unconfirmed:
            self._verify_lang(vid, tr, audio)
        if tr.translates:
            self.translator.prepare(tr.lang)  # la primera vez en este idioma: se descarga aquí, no en la GPU
            if self.screen:  # con el idioma ya decidido: el texto en pantalla se lee mientras tanto
                self.screen.request(vid)
        # del idioma del video, con su glosario
        tx = partial(self.translator.translate, glossary=vault.glossary if vault else None, src=tr.lang)
        mt_name = self.translator.name_for(tr.lang)
        # el título orienta a Whisper con los nombres propios (los agregados en lote solo lo tienen en la biblioteca)
        lib = vault.library if vault else self.library
        hint = tr.data.get("name") or (lib.data["videos"].get(vid) or {}).get("title") or ""
        st = StreamingTranscriber(self.asr, language=tr.lang, hint=hint)
        # solo transcribir (lo eligió la persona o ya está en español): sin traducción, personas ni voz
        dubber = self.dubber if tr.translates else None
        key = (tr.lang, tr.mode, tr.run, tr.target)

        def moved() -> bool:
            # cambió el idioma, el modo o el idioma de destino, o se pidió volver a transcribir: lo de este trabajo no vale
            # ni si el video se mudó o se borró: ya no se guarda en ningún lado
            return tr.deleted or (tr.lang, tr.mode, tr.run, tr.target) != key

        def stop(span_start: float, pos: float) -> bool:
            return moved() or self._interrupt(vid, span_start, pos)
        dubs = []
        inflight: set[int] = set()  # frases con voz en camino
        voice_end = [start]  # fin de la última frase con voz de este trabajo
        step = int(CHUNK_S * SR)

        def needs_dub(seg) -> bool:
            if not dubber or seg["id"] in inflight:
                return False
            d = seg.get("dub")
            return not (d and d.get("text") == seg.get("translation") and d.get("engine") == self.dubber.tts.engine
                        and d.get("voice") == seg.get("speaker"))

        def complete(lo: float, hi: float) -> bool:
            """Frases ya reconocidas en [lo, hi) a las que les falta traducción o voz
            (de procesamientos que se cortaron): se completan en orden. False si hay
            que dejar el trabajo."""
            todo = [x for x in tr.segments if lo - 0.5 <= x["start"] < hi
                    and ((tr.translates and not x.get("translation")) or needs_dub(x))]
            if todo:
                print(f"[cola] completar {lo:.0f}-{hi:.0f}s: {len(todo)} frases", flush=True)
            for seg in sorted((x for x in tr.segments if lo - 0.5 <= x["start"] < hi), key=lambda x: x["start"]):
                if stop(lo, seg["start"]):
                    return False  # se saltó a otra parte: se retoma desde ahí
                if not seg.get("translation") and tr.translates:
                    es = self.gpu.submit(self._turn(vid), ("mt",), tx, seg["text"]).result()
                    tr.set_translation(seg["id"], es, mt_name, key[3])  # si la escribiste a mano mientras tanto, queda la tuya
                    if not seg.get("translation"):
                        continue  # la frase ya no existe (se rehizo mientras se traducía)
                    self._bg(vid, {"type": "translations", "items": [{"id": seg["id"], "translation": seg["translation"]}]})
                if needs_dub(seg):
                    while sum(not f.done() for f in dubs) > MAX_PENDING_DUBS:
                        time.sleep(0.1)
                        if stop(lo, seg["start"]):
                            return False
                    dubs.append(self._dub(tr, vid, seg, seg.get("orig_db"), inflight, voice_end))
            return True

        def handle(events):
            if moved():
                return
            for ev in events:
                if not isinstance(ev, Segment):
                    continue
                es = self.gpu.submit(self._turn(vid), ("mt",), tx, ev.text).result() if tr.translates else None
                if moved():  # cambió mientras se traducía: ni la frase ni su tramo valen
                    return
                seg, removed = tr.add_segment(ev.start, ev.end, ev.text, es, mt_name)
                if seg is None:  # ahí hay una frase corregida a mano
                    continue
                fixed = []
                if dubber:
                    seg["speaker"] = self.dubber.identify(tr, seg, ev.audio)
                    fixed = self.dubber.relabel(tr)
                    dubs.append(self._dub(tr, vid, seg, self.dubber.loudness(ev.audio), inflight, voice_end))
                    for s in fixed:
                        dubs.append(self._dub(tr, vid, s, s.get("orig_db"), inflight, voice_end))
                        self._bg(vid, {"type": "speaker", "id": s["id"], "speaker": s["speaker"]})
                self._bg(vid, {"type": "segment", "segment": seg, "removed": removed})
                if removed and tr.comments:  # los de las frases reemplazadas pasaron a la nueva
                    self.notify({"type": "comments", "video": vid, "comments": tr.comments})
            if st.final_t > st.start_t:
                tr.add_covered(st.start_t, st.final_t)
                self._bg(vid, {"type": "covered", "ranges": tr.covered})
            tr.save()

        def drop_pending():
            # al saltar o dejar el trabajo: las voces encargadas que aún no empezaron se
            # cancelan (si no, la voz de lo que se va a escuchar espera detrás de ellas)
            for f in dubs:
                f.cancel()
            inflight.clear()

        def end_span(abort=False):
            if st._started:
                fn = st.abort if abort else st.flush
                handle(self.gpu.submit(self._turn(vid), ("asr",), fn).result())
            st.reset(0.0)

        # primero desde `start` hasta el final; después lo que quedó antes de `start`
        for lo, hi in ((start, dur), (0.0, start)):
            pos, span_start = lo, lo
            while pos < hi - 0.05:
                if stop(span_start, pos):
                    end_span(abort=True)
                    drop_pending()
                    return False
                span = next(((a, b) for a, b in tr.covered if a - 0.05 <= pos < b - 0.25), None)
                if span:  # ya reconocido (antes, o por otra pestaña): completar lo que falte y seguir
                    end_span()
                    if not complete(pos, span[1]):
                        drop_pending()
                        return False
                    pos = span_start = span[1]
                    continue
                # la voz va detrás del reconocimiento: no dejar que se aleje (ni en
                # cantidad de frases pendientes ni en tiempo de video)
                while (sum(not f.done() for f in dubs) > MAX_PENDING_DUBS
                       or (inflight and pos - voice_end[0] > MAX_AHEAD_OF_VOICE_S)):
                    time.sleep(0.1)
                    if stop(span_start, pos):
                        end_span(abort=True)
                        drop_pending()
                        return False
                # nunca más allá del siguiente tramo ya reconocido (ni del final de esta pasada):
                # volver a transcribir un trozo de algo hecho lo reemplazaría por una frase cortada
                lim = min([hi] + [ca for ca, _ in tr.covered if ca > pos + 0.05])
                a = int(pos * SR)
                b = min(a + step, int(lim * SR))
                st.feed(pos, audio[a:b])
                pos = min(lim, b / SR)
                if st.ready():
                    handle(self.gpu.submit(self._turn(vid), ("asr",), st.step).result())
                self.res.touch()
                if time.time() - self._last_note > 2:
                    self._last_note = time.time()
                    self._broadcast()
            end_span()
        for f in dubs:  # esperar la voz pendiente
            if not f.cancelled():
                f.result()
        covered = sum(b - a for a, b in tr.covered)
        done = covered >= dur - 2 and not moved()  # si cambió mientras se esperaba la última voz, falta rehacerlo
        if done:
            self._settle(vid, tr)
        return done

    def _settle(self, vid: str, tr):
        """Terminó de volver a transcribirse: los comentarios a sus frases nuevas, y las voces de las frases que ya no
        existen se borran (una entrevista de una hora deja ~200 MB)."""
        placed = tr.settle()
        if placed:
            self.notify({"type": "comments", "video": vid, "comments": tr.comments})
        last = tr.data.pop("old_audio", None)
        if placed or last is not None:
            tr.save()
        if last is None:
            return
        for f in (tr.path.parent.parent / "audio" / vid).glob("*.wav"):
            n = f.name.split(".")[0]
            if n.isdigit() and int(n) <= last:
                try:
                    f.unlink()
                except OSError:  # sonando en una pestaña: queda para la próxima limpieza
                    pass

    def _language(self, audio: np.ndarray) -> tuple[str, float]:
        """Idioma del archivo completo: voz de varios puntos (no solo del inicio, que puede ser
        música o una sala de espera), por votación. ~250 ms por punto (tools/lab/langs_asr.py)."""
        def run():
            return vote_language([self.asr.detect_probs(s) for s in speech_samples(audio)])
        return self.gpu.submit(self.res.run, ("asr",), run).result()

    def _detect(self, vid: str, tr, audio: np.ndarray):
        """Idioma de un video que no lo tiene (el audio completo ya está decodificado)."""
        code, prob = self._language(audio)
        print(f"[cola] {vid}: idioma detectado {code} ({prob:.2f})", flush=True)
        if tr.set_detected(code, self.own_lang()):
            tr.save()
        self.lang_changed(vid, tr)

    def _verify_lang(self, vid: str, tr, audio: np.ndarray):
        """El idioma se decidió en vivo con unos segundos (una grabación, un video que se vio
        antes de procesarse): se confirma con el archivo completo. Si era otro, lo reconocido se
        rehace en el correcto (Whisper con el idioma equivocado traduce en vez de transcribir)."""
        code, prob = self._language(audio)
        if code != tr.lang and prob >= 0.5 and tr.redetect(code):
            print(f"[cola] {vid}: el idioma era {code} ({prob:.2f}), no {tr.data.get('lang')}: se rehace", flush=True)
            own = self.own_lang()
            if code == own and "mode" not in tr.data:
                tr.data.update(mode="transcribe", mode_auto=True)
            tr.save()
            self.lang_changed(vid, tr, reset=True)
        else:
            tr.redetect(tr.lang)  # confirmado: no se vuelve a revisar
            tr.save()

    def lang_changed(self, vid: str, tr, reset: bool = False):
        """Idioma o modo nuevo de un video: a la biblioteca y a las pestañas que lo tienen abierto.
        reset: lo reconocido se borró (era otro idioma) y las pestañas vacían su transcripción."""
        vault = self._vault(vid)
        lib = vault.library if vault else self.library
        if vid in lib.data["videos"]:
            lib.set_field(vid, lang=tr.lang, mode=tr.mode)
        self._bg(vid, {"type": "lang", "lang": tr.lang, "mode": tr.mode, "translates": tr.translates,
                       **({"reset": True} if reset else {})})
        self.notify({"type": "library_changed"})

    def _turn(self, vid: str):
        """Cómo usa la GPU un video de la cola: con los descansos que pida Rendimiento, salvo el que se está viendo."""
        return self.res.run if self.focus["vid"] == vid else self.res.run_queued

    def _dub(self, tr, vid, seg, orig_db, inflight: set, voice_end: list | None = None):
        if orig_db is not None:
            seg["orig_db"] = round(orig_db, 1)
        inflight.add(seg["id"])

        def job():
            t0 = time.perf_counter()
            try:
                info = self._turn(vid)(("tts",), self.dubber.synthesize, tr, seg, seg.get("orig_db"))
            except Exception as e:  # una frase que falla no tumba el video: queda sin voz y se reintenta
                print(f"[cola] voz {seg['start']:.0f}s falló: {e}", flush=True)
                return
            finally:
                inflight.discard(seg["id"])
            if time.perf_counter() - t0 > 5:  # aviso solo si algo anda lento (p. ej. GPU desbordada)
                print(f"[cola] voz {seg['start']:.0f}s tardó {time.perf_counter() - t0:.1f}s", flush=True)
            if info:
                seg["dub"] = info
                tr.save()
                if voice_end is not None:
                    voice_end[0] = max(voice_end[0], seg["end"])
                self._bg(vid, {"type": "dub", "id": seg["id"], "speaker": seg.get("speaker"),
                               "url": self._url(vid, "/audio/" + info["file"]) + f"?v={int(time.time() * 1000)}",
                               "dur": info["dur"], "live": False})

        return self.tts_exec.submit(job)

    def _bg(self, vid, msg):
        self.notify({"type": "bg", "video": vid, "msg": msg})

    def _save(self):
        jsonio.write_json(self.path, self.data)

    def _broadcast(self):
        try:
            msg = self.public()
            # lo que terminó sale de la cola en este mismo aviso: `done` le dice a la página qué terminó
            # y cómo (para avisar), y ya no está en `jobs`
            if any(finished(j) for j in msg["jobs"]):
                with self._cond:
                    gone = {j["id"]: j["state"] for j in self.data["jobs"] if finished(j)}
                    self.data["jobs"] = [j for j in self.data["jobs"] if j["id"] not in gone]
                    self._save()
                libs = {j["id"]: j["lib"] for j in msg["jobs"]}
                msg["done"] = [{"id": vid, "state": st, "lib": libs.get(vid, "")} for vid, st in gone.items()]
                msg["jobs"] = [j for j in msg["jobs"] if j["id"] not in gone]
            self.notify(msg)
        except Exception:
            return
        # resumen para los webhooks (se agrupa: llega cada pocos segundos)
        counts: dict = {}
        for j in msg["jobs"]:
            k = "descargando" if j.get("dl") else j["state"]
            counts[k] = counts.get(k, 0) + 1
        events.emit("cola.cambio", paused=msg["paused"], current=msg["current"], counts=counts,
                    total=len(msg["jobs"]), blocked_until=msg["blocked_until"])
