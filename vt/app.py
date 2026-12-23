"""Punto de entrada del servidor: carga el modelo y sirve la vista."""

import argparse
import asyncio
import os
import re
import threading
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path

from . import __version__, capture
from .capture import Captures
from .appmute import AppMute
from .sysaudio import SysAudio
from .asr import WhisperASR
from .httpws import AppServer
from .session import Session
from . import langs
from .translate import MODELS as MT_MODELS, Translators
from .prefs import Prefs
from .processor import Processor
from .exporter import Exporter
from .resources import Resources
from .vaults import Vaults

ROOT = Path(__file__).resolve().parent.parent


def queue_ids(processor) -> set[str]:
    """Los videos que la cola tiene en espera o procesando (una vez por mensaje de la biblioteca, vt/session_library.py)."""
    return {j["id"] for j in processor.data["jobs"] if j.get("state") in ("en cola", "procesando")}


def final_ready(processor, vid: str, busy: set | None = None, dub: float | None = None) -> bool:
    """¿Listo para la pasada final (vt/fit.py)? Doblado entero y fuera de la cola: la cola la pide al terminarlo
    (on_done). busy: queue_ids ya calculado (si no, se calcula); dub: el avance doblado ya calculado."""
    if vid in (queue_ids(processor) if busy is None else busy):
        return False
    return (processor.progress(vid)["dub"] if dub is None else dub) >= 0.99


def main():
    """Arranca el servidor. Un archivo de datos tomado por otro programa (vt/jsonio.py · Unreadable) no arranca con
    un traceback: deja una sola línea clara, la que muestra la pantalla de inicio de la app de escritorio."""
    from . import diag, jsonio

    try:
        _main()
    except jsonio.Unreadable as e:
        diag.error("arranque.datos", str(e))
        print(f"Error: {e}", flush=True)
        raise SystemExit(1)


def _main():
    p = argparse.ArgumentParser(description="Translay: traduce y dobla videos al español (inglés, portugués…)")
    p.add_argument("--version", action="version", version=f"Translay {__version__}")
    p.add_argument("--host", default="127.0.0.1",
                   help="Dirección donde escucha el servidor (0.0.0.0 para todas, p. ej. en Docker)")
    p.add_argument("--port", type=int, default=8765, help="Puerto HTTP y WebSocket")
    # sin estos argumentos, los modelos salen del perfil de rendimiento (Ajustes → Rendimiento,
    # vt/profiles.py), elegido según el equipo; si se pasan, ganan sobre el perfil
    p.add_argument("--model", default=None, help="Modelo de Whisper (por defecto, el del perfil de rendimiento)")
    p.add_argument("--device", default=None, help="cuda (GPU NVIDIA) o cpu (por defecto, cuda si hay GPU)")
    p.add_argument("--compute-type", default=None, help="Precisión de Whisper en CTranslate2: float16, int8_float16, int8…")
    p.add_argument("--beam", type=int, default=None, help="Ancho de búsqueda de Whisper (5 segmenta mejor que 1)")
    p.add_argument("--translator", default=None,
                   help="none | " + " | ".join(MT_MODELS) + " | repo de HF (Marian CT2): uno para todos los "
                        "idiomas que traduce (por defecto, el de cada idioma según el perfil)")
    p.add_argument("--voice", default=None, help="none | omnivoice | chatterbox (por defecto, según el perfil)")
    p.add_argument("--owner-password", default=os.environ.get("TRANSLAY_OWNER_PASSWORD", ""),
                   help="Contraseña del dueño al arrancar (o TRANSLAY_OWNER_PASSWORD); hace falta cuando "
                        "nadie entra desde 127.0.0.1, como en Docker")
    p.add_argument("--allow-origin", action="append",
                   default=[o for o in os.environ.get("TRANSLAY_ORIGINS", "").split(",") if o.strip()],
                   help="Otro origen desde el que se puede usar la app (p. ej. https://translay.midominio.com "
                        "detrás de un proxy que cambia el Host); se repite, o TRANSLAY_ORIGINS separados por comas")
    p.add_argument("--no-browser", action="store_true", help="No abrir el navegador al arrancar")
    p.add_argument("--data-dir", default=os.environ.get("TRANSLAY_DATA", ""),
                   help="Carpeta de datos de la biblioteca Principal (o TRANSLAY_DATA; por defecto, data/ junto "
                        "al código). La app de escritorio usa la que elegiste al instalar")
    a = p.parse_args()
    DATA = Path(a.data_dir).expanduser().resolve() if a.data_dir else ROOT / "data"
    DATA.mkdir(parents=True, exist_ok=True)
    from . import diag

    diag.setup(DATA)  # registro de errores (vt/diag.py): app.log, que leen las pruebas e2e y el informe

    # equipo, límites y perfil de rendimiento (vt/hardware.py, vt/limits.py, vt/profiles.py)
    from . import hardware, profiles
    from .limits import apply_self

    prefs = Prefs(DATA / "prefs.json")
    from . import modelusage

    modelusage.configure(DATA / "models.json")  # cuándo se usó cada modelo (Almacenamiento)
    hw, gpu_problem = hardware.gpu_at_start()
    if gpu_problem:  # el equipo tiene NVIDIA pero esta vez no se pudo usar: que quede en el registro
        diag.error("arranque.gpu", f"{gpu_problem}: Translay arranca sin GPU (y sin voz)")
    lim = {"vram_mb": int(prefs.values.get("limit_vram_mb") or 0) or None,
           "ram_mb": int(prefs.values.get("limit_ram_mb") or 0) or None,
           "threads": int(prefs.values.get("limit_threads") or 0) or None}
    err = apply_self(lim["ram_mb"], lim["threads"])
    if err:
        print(f"[rendimiento] {err}", flush=True)
    if a.translator and a.translator != "none" and a.translator not in MT_MODELS and "/" not in a.translator \
            and not Path(a.translator).exists():  # un nombre que ya no existe no puede dejar la app sin arrancar
        print(f"[traductor] «{a.translator}» no existe: se usa el de cada idioma según el perfil", flush=True)
        a.translator = None
    cli = {k: v for k, v in vars(a).items() if k in ("model", "device", "compute_type", "beam", "translator", "voice")
           and v is not None}
    # el dispositivo real decide el perfil: con --device cpu (o sin CUDA usable) es como no tener GPU
    a.device = a.device or ("cuda" if hw.get("gpu") and not gpu_problem and hardware.cuda_usable() else "cpu")
    if a.device != "cuda":
        hw = dict(hw, gpu=None)
    active = profiles.resolve(prefs.values.get("perf_profile", "auto"), hw, lim)
    prof = profiles.PROFILES[active]
    a.model = a.model or prof["asr"]
    a.compute_type = a.compute_type or (prof["asr_ct"] if a.device == "cuda" else "int8")
    a.beam = a.beam or prof["beam"]
    mt_ct = None if a.translator else prof["mt_ct"]
    a.voice = a.voice or ("omnivoice" if prof["voice"] else "none")
    if a.voice != "none":
        from .tts import venv_python

        if not venv_python(a.voice).exists():  # perfil con voz sin su motor instalado: solo subtítulos
            print(f"[voz] el motor {a.voice} no está instalado: Translay arranca sin voz", flush=True)
            a.voice = "none"
    g = hw.get("gpu")
    unified = bool(g and g.get("unified"))  # memoria unificada, como DGX Spark (vt/hardware.py)
    mem = " de memoria unificada" if unified else ""
    print(f"Equipo: {g['name'] + ' ' + str(round((g.get('vram_total_mb') or 0) / 1024)) + ' GB' + mem if g else 'sin GPU'} · "
          f"{round((hw['ram']['total_mb'] or 0) / 1024)} GB de RAM · {hw['cpu']['usable_threads']} hilos · "
          f"perfil «{prof['name']}»" + (f" (con {', '.join(cli)} por línea de comandos)" if cli else ""), flush=True)

    # los modelos del perfil que falten se bajan ahora, con su avance (la pantalla de carga lo muestra);
    # con modelos fijados por línea de comandos, cada uno se baja al usarlo
    if not cli:
        from . import modelset

        try:
            modelset.prefetch(active, voice=a.voice != "none")
        except Exception as e:  # sin conexión: lo que falte se intenta al usarlo
            print(f"[modelos] no se pudieron bajar: {e}", flush=True)
    print(f"Preparando {a.model} en {a.device} ({a.compute_type})…", flush=True)
    asr = WhisperASR(a.model, a.device, a.compute_type, a.beam)
    asr.warmup()
    # un traductor por idioma de origen (vt/translate.py): el del inglés se prepara ahora,
    # los demás la primera vez que llega un video en ese idioma
    translator = Translators(prof["mt"], a.device, mt_ct, force=a.translator)
    from . import store as _store

    _store.TRANSLATION = lambda: prefs.translating  # Ajustes › Uso: «Transcribir y resumir» no traduce ni dobla
    langs.set_ui(prefs.ui_lang)  # Ajustes › Uso › Idioma: interfaz, agente y resúmenes
    langs.set_target(prefs.target)  # … y Traducir a
    if prefs.translating:  # al solo transcribir, el traductor no se carga (se prepara al volver a traducir)
        print(f"Preparando traductor {translator.name}…", flush=True)
        translator.translate("Warm up.")
    gpu = ThreadPoolExecutor(max_workers=1, thread_name_prefix="gpu")  # un solo hilo usa la GPU
    # bibliotecas (vt/vaults.py): Principal es data/; las demás, cada una en su carpeta
    vaults = Vaults(DATA)
    for vault in vaults.all():
        vault.library.import_youtube(vault.root / "youtube")
    store, library, youtube = vaults.store, vaults.library, vaults.main.youtube

    def backfill_youtube():
        """Miniatura, canal y categorías de videos YA descargados que no los tengan.

        Solo lo que está en el equipo (lo pendiente lo completa la cola al descargarlo),
        nunca descarga, y con pausas: miles de consultas seguidas al arrancar hacían que
        YouTube bloqueara la sesión ("confirma que no eres un bot")."""
        import time as _time

        for vid, v in list(library.data["videos"].items()):
            if v.get("source") == "youtube" and v.get("media") and (not v.get("thumb") or "categories" not in v):
                try:
                    vault = vaults.of(vid) or vaults.main  # ya descargado: no baja nada
                    info = vault.youtube.fetch(vid[3:], audio_only=bool(v.get("audio_only")))
                    library.set_field(vid, **{k: info[k] for k in ("thumb", "channel", "categories", "title")
                                              if info.get(k) is not None})
                except Exception as e:
                    print(f"[biblioteca] {vid}: {e}", flush=True)
                _time.sleep(3)

    threading.Thread(target=backfill_youtube, daemon=True).start()
    lib_dir = DATA / "library"
    lib_dir.mkdir(parents=True, exist_ok=True)

    def vault_dir(vid: str, query: dict) -> Path:
        """Carpeta de archivos importados de la biblioteca del video (o de la indicada)."""
        v = vaults.of(vid) or vaults.get(query.get("lib")) or vaults.main
        d = v.root / "library"
        d.mkdir(parents=True, exist_ok=True)
        return d

    MEDIA_EXTS = {"mp4", "m4v", "webm", "mkv", "mov", "avi", "ts", "flv", "wmv", "3gp", "mpg", "mpeg", "mp3", "m4a", "wav", "ogg", "opus", "flac", "aac"}

    async def put_media(rest, query, headers, body):
        """Copia de un archivo local, para volver a verlo desde la biblioteca."""
        vid = rest.strip("/")
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", vid):
            return 400, "id invalido"
        ext = re.sub(r"[^a-z0-9]", "", Path(query.get("name", "video.mp4")).suffix.lower())[:5] or "mp4"
        if ext not in MEDIA_EXTS:  # solo video o audio: nada que el navegador abra como página
            return 400, "formato no admitido"
        out = vault_dir(vid, query) / f"{vid}.{ext}"
        tmp = out.with_suffix(".part")
        try:
            with tmp.open("wb") as f:
                async for chunk in body:
                    f.write(chunk)
            tmp.replace(out)
        finally:
            tmp.unlink(missing_ok=True)  # subida cortada: no queda el archivo a medias
        library.set_field(vid, media=f"/media/lib/{out.name}")
        return 200, "OK"

    # sonido de respaldo mientras se graba una ventana o la pantalla en este equipo (vt/sysaudio.py)
    backup_audio = SysAudio(lambda cid, lib: vault_dir(cid, {"lib": lib}) / "captures")
    captures = Captures(lambda vid, lib: vault_dir(vid, {"lib": lib}), backup=backup_audio)

    async def put_capture(rest, query, headers, body):
        """Grabación de pantalla por partes, reanudable (vt/capture.py)."""
        cid, _, seq = rest.strip("/").partition("/")
        if not capture.ID_RE.fullmatch(cid):
            return 400, "id invalido"
        lib = query.get("lib")
        if seq != "end":
            if not seq.isdigit():
                return 400, "parte invalida"
            return await captures.part(cid, int(seq), body, lib, query)
        async for _ in body:
            pass
        opts = capture.parse_opts(query)
        parts = int(query.get("parts", "0") or 0)
        return await captures.finish(cid, parts, opts, lib, capture_register(cid, lib, query.get("title"), opts["quality"]))

    def capture_register(cid, lib, title, quality, auto=False):
        """La función que agrega la grabación terminada a su biblioteca. auto: la terminó el servidor (la
        página no volvió), así que también la pone en la cola como haría la página y avisa a las pestañas."""
        title = (title or "Grabación de pantalla")[:200]

        def register(out, thumb, duration, replaced=()):
            v = vaults.get(lib) or vaults.main
            if replaced:  # tramos con el sonido del respaldo: en vivo llegaron mudos, la cola los transcribe
                tr = store.open(cid)
                for a, b in replaced:
                    tr.uncover(a, b)
                tr.save()
            v.library.register(cid, title=title, duration=duration, source="file", media=f"/media/lib/{out.name}",
                               thumb=f"/media/lib/{thumb.name}" if thumb else "")
            if quality == "audio":
                v.library.set_field(cid, audio=f"/media/lib/{out.name}", audio_only=True)
            if auto:
                own = v.meta.get("prefs") or {}  # «Al agregar» propio de la biblioteca, o el general
                if own.get("import_mode", prefs.values.get("import_mode")) != "descargar":
                    processor.add_many([cid])
                notify({"type": "library_changed"})
        return register

    async def put_thumb(rest, query, headers, body):
        vid = rest.strip("/")
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", vid):
            return 400, "id invalido"
        out = vault_dir(vid, query) / f"{vid}.jpg"
        data = b""
        async for c in body:  # como mucho 2 MB: lo demás no se guarda en memoria
            data += c[: (2 << 20) - len(data)]
        if not data.startswith(b"\xff\xd8"):
            return 400, "no es una imagen JPEG"
        out.write_bytes(data)
        library.set_field(vid, thumb=f"/media/lib/{out.name}")
        return 200, "OK"
    ui_dir = DATA / "ui"  # lo propio de la interfaz: la imagen de fondo del inicio
    ui_dir.mkdir(parents=True, exist_ok=True)

    async def put_home_bg(rest, query, headers, body):
        """Ajustes › Apariencia › Fondo del inicio › Imagen propia: un JPEG (ya reducido por el navegador)."""
        data = b""
        async for c in body:  # como mucho 4 MB: lo demás no se guarda en memoria
            data += c[: (4 << 20) - len(data)]
        if not data.startswith(b"\xff\xd8"):
            return 400, "no es una imagen JPEG"
        tmp = ui_dir / "home-bg.tmp"
        tmp.write_bytes(data)
        tmp.replace(ui_dir / "home-bg.jpg")
        return 200, "OK"
    thumbs_dir = DATA / "youtube" / "thumbs"
    thumbs_dir.mkdir(parents=True, exist_ok=True)
    thumb_locks: dict = {}

    async def get_thumb(rest):
        """Miniatura de un video de YouTube: se baja una sola vez y queda en el equipo
        (con miles importados, pedirlas a YouTube cada vez que se muestran sobra)."""
        hd = rest.endswith("_hd.jpg")  # grande (la portada de la biblioteca)
        vid = rest.removesuffix(".jpg").removesuffix("_hd")
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
            return None
        for f in [v.root / "youtube" / f"{vid}.jpg" for v in vaults.all()] + [thumbs_dir / f"{vid}{'_hd' if hd else ''}.jpg"]:
            if f.exists():  # la del video descargado (en su biblioteca) vale
                return f
        lock = thumb_locks.setdefault(vid, asyncio.Lock())
        async with lock:
            out = thumbs_dir / f"{vid}{'_hd' if hd else ''}.jpg"
            if not out.exists():
                def fetch():
                    import urllib.request

                    for size in (("maxresdefault", "hqdefault") if hd else ("mqdefault",)):
                        try:
                            with urllib.request.urlopen(f"https://i.ytimg.com/vi/{vid}/{size}.jpg", timeout=8) as r:
                                data = r.read(4 << 20)
                            break
                        except Exception:
                            data = None
                    if not data:
                        raise OSError("sin miniatura")
                    tmp = out.with_suffix(".part")
                    tmp.write_bytes(data)
                    tmp.replace(out)
                try:
                    await asyncio.get_running_loop().run_in_executor(None, fetch)
                except Exception:
                    return None
        thumb_locks.pop(vid, None)
        return out if out.exists() else None

    chan_dir = DATA / "youtube" / "channels"
    chan_dir.mkdir(parents=True, exist_ok=True)
    chan_locks: dict = {}  # canales ya pedidos en esta sesión
    chan_sem = asyncio.Semaphore(1)  # de a uno con YouTube

    async def get_channel_art(rest):
        """/chan/<avatar|banner>/<canal>: avatar o banner del canal de YouTube, bajado una
        sola vez (si el canal no tiene, se recuerda y la vista usa su patrón)."""
        from urllib.parse import unquote

        kind, _, name = rest.partition("/")
        name = unquote(name).strip()
        if kind not in ("avatar", "banner") or not name:
            return None
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "x"
        out = chan_dir / slug
        f = chan_dir / f"{slug}_{kind}.jpg"
        miss = chan_dir / f"{slug}.none"
        if f.exists() or miss.exists():
            return f if f.exists() else None
        vid = next((i for vault in vaults.all() for i, v in vault.library.data["videos"].items()
                    if v.get("source") == "youtube" and v.get("channel") == name), None)
        if not vid:
            return None
        # se baja aparte, de a uno: esperar aquí a yt-dlp dejaría ocupadas las conexiones del
        # navegador (con muchos canales, el video no llega a cargar) y YouTube frena las ráfagas.
        # Mientras tanto la vista usa el patrón; la próxima vez ya está.
        if slug not in chan_locks:
            chan_locks[slug] = True

            async def fetch():
                async with chan_sem:
                    if f.exists() or miss.exists():
                        return
                    try:
                        got = await asyncio.get_running_loop().run_in_executor(
                            None, youtube.channel_art, vid[3:], out, prefs.values.get("yt_session", "ninguna"))
                        if not got:
                            miss.write_text("", encoding="utf-8")
                    except Exception as e:
                        print(f"[canal] {name}: {e}", flush=True)
                        if "rate-limited" not in str(e):  # frenado por YouTube: se reintenta otro día
                            miss.write_text(str(e)[:300], encoding="utf-8")
                        await asyncio.sleep(60)

            asyncio.ensure_future(fetch())
        return None

    async def get_vault_file(rest):
        """Archivos de las demás bibliotecas: /v/<biblioteca>/media/yt/…, /audio/…, /voices/…, /people/…"""
        vid, _, sub = rest.partition("/")
        v = vaults.get(vid)
        f = v.file("/" + sub) if v else None
        return f if f and f.is_file() else None

    async def get_main_people(rest):
        f = vaults.main.file("/people/" + rest)
        return f if f and f.is_file() else None

    async def put_cookies(rest, query, headers, body):
        """cookies.txt exportado desde el navegador: se valida y se guarda solo lo de YouTube."""
        from . import cookies

        data = b"".join([c async for c in body])[: 5 << 20]
        try:
            info = cookies.import_file(data, DATA / "cookies.txt")
        except ValueError as e:
            return 400, str(e)
        if prefs.set("yt_session", "archivo"):
            notify(prefs.public())
        processor.unblock()  # cookies nuevas: las descargas en pausa siguen
        notify({**cookies.message(DATA / "cookies.txt"), "imported": info})
        return 200, "OK"

    dubber, tts = None, None
    if a.voice != "none":
        from .dub import Dubber
        from .tts import TTSClient

        tts = TTSClient(a.voice, a.device, lazy=True)  # el proceso de voz arranca al primer uso
        dubber = Dubber(tts, DATA)
        dubber.tts_params = {"num_step": prof["steps"] or 16}
    tts_exec = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tts")
    info = {"model": a.model, "device": "GPU" if a.device == "cuda" else a.device.upper(),
            "translator": translator.name, "voice": a.voice, "profile": active,
            "langs": {c: langs.name(c) for c in langs.SOURCES}}  # idiomas que se reconocen (la vista los nombra)

    # avisos para todas las pestañas abiertas (cola, reposo, avance en segundo plano)
    sessions: set = set()
    loop_ref: dict = {}

    def notify(msg: dict):
        loop = loop_ref.get("loop")
        if not loop:
            return

        def send_all():
            for sess in list(sessions):
                out = sess.forward_bg(msg)
                if out is not None:
                    asyncio.ensure_future(sess.ws.send_json(out))

        loop.call_soon_threadsafe(send_all)

    # con memoria unificada «pasar a la RAM» no libera nada: se duerme directo al cerrar la voz (2 min)
    res = Resources(asr, translator, tts, on_change=lambda st: notify({"type": "power", "state": st}),
                    idle_s=120 if unified else 45)
    # arranca en reposo: la preparación cargó los modelos para verificarlos; vuelven a la RAM
    asr.unload()
    translator.unload()
    from .perf import Perf

    perf = Perf(prefs, res, active, cli, device=a.device)

    def on_pref(key, value):
        """Otro idioma de destino: las transcripciones abiertas pasan a él (lo que falte se traduce y dobla al
        verlas o en la cola) y cada pestaña recarga el video abierto."""
        if key == "language":
            langs.set_ui(prefs.ui_lang)
        if key in ("language", "target_lang") and langs.set_target(prefs.target):
            changed = store.retarget(langs.target())
            notify({"type": "target", "lang": langs.target(), "videos": changed})

    prefs.listeners.append(on_pref)
    processor = Processor(DATA, store, library, asr, translator, dubber, res, gpu, tts_exec, notify,
                          translating=lambda: prefs.translating,
                          youtube=youtube, session=lambda: prefs.values.get("yt_session", "ninguna"), vaults=vaults,
                          order=lambda: prefs.values.get("download_order", "orden"),
                          own_lang=lambda: prefs.own_lang)
    # resumen (vt/summaries.py): su cola, el resumen automático al terminar y el que pide exportar
    from . import summarize
    from .summaries import Summaries

    summaries = Summaries(store, library, res, prefs, notify, hw=lambda: hw, limits=lambda: lim, device=a.device,
                          vaults=vaults, threads=lim["threads"] or max(1, (hw["cpu"]["usable_threads"] or 2) // 2))
    processor.on_done = summaries.auto
    # texto en pantalla (vt/screentext.py): lo escrito en el video, en la CPU con un cuarto de los hilos
    from .screentext import ScreenText

    # el agente de cada video (vt/agentsvc.py): llama.cpp con el modelo que entra en este equipo
    from .agentsvc import AgentService

    processor.agent = AgentService(DATA, vaults, prefs, notify, hw=lambda: hardware.detect())
    processor.screen = ScreenText(store, library, res, gpu, translator, prefs, notify, processor.video_file,
                                  vaults=vaults, threads=max(1, (lim["threads"] or hw["cpu"]["usable_threads"] or 4) // 4))
    processor.agent.screen = processor.screen  # el agente también lee lo escrito en pantalla
    summaries.agent = processor.agent  # el resumen completo sale del mismo modelo (vt/digest.py)

    # fondo sin la voz original (vt/separation.py): al terminar de doblar un video
    from .separation import Separator

    separator = Separator(DATA, vaults, prefs, notify, processor._media, library, enabled=dubber is not None)

    # doblaje a tiempo (vt/fit.py): las frases que no cupieron se dicen con menos palabras, al terminar el video
    from .fit import Fitter, _vram_free

    fitter = Fitter(vaults, prefs, notify, processor.agent, translator, dubber, res, gpu, tts_exec, url=processor._url,
                    media=processor._media)
    processor.fitter = fitter
    fitter.queue_busy = lambda vid: processor.current not in (None, vid)  # la cola va primero
    fitter.ready = partial(final_ready, processor)
    fitter.queue_ids = partial(queue_ids, processor)
    fitter.describe = lambda yid: getattr(vaults.of(f"yt_{yid}"), "youtube", youtube).describe(yid)
    if hw.get("gpu"):  # sin lugar en la gráfica para Whisper o la voz: el agente suelta la suya (vt/resources.py)
        res.gpu_free, res.make_room = _vram_free, processor.agent.yield_gpu
    resume = threading.Timer(30, fitter.resume)  # las pasadas finales que quedaron a medias
    resume.daemon = True
    resume.start()

    def on_done(vid: str):  # un video terminó: sus frases a tiempo, su resumen (si es automático), la descripción y su fondo
        fitter.request(vid)
        summaries.auto(vid)
        processor.agent.describe(vid)
        separator.request(vid)
    processor.on_done = on_done
    processor.separator = separator  # también al abrir un video doblado antes de existir (vt/session.py)
    info["summary"] = {"recommended": summarize.recommend(hw, lim)}
    exporter = Exporter(DATA, store, library, processor, youtube, prefs, notify, vaults=vaults, summaries=summaries)

    def models_in_use() -> set[str]:
        """Repos de Hugging Face que usa lo que está corriendo (no se pueden borrar desde Almacenamiento)."""
        from .asr import MODELS as ASR_MODELS
        from .speakers import SpeakerEmbedder
        from .storage import VOICE_REPOS

        out = {ASR_MODELS.get(a.model, a.model), SpeakerEmbedder.REPO, VOICE_REPOS.get(a.voice, "")}
        if summaries._model is not None:  # el del resumen, mientras está cargado
            out.add(summaries._model.model.repo)
        if processor.agent:
            out.update(processor.agent.in_use())  # el modelo del agente, mientras está cargado
        if processor.screen and processor.screen._ocr is not None:  # el del texto en pantalla, mientras lee
            from .ocr import REPOS as OCR_REPOS
            out.update(OCR_REPOS)
        for src in langs.SOURCES:
            if src != langs.target() and translator.name_for(src) in MT_MODELS:
                out.add(MT_MODELS[translator.name_for(src)][1])
        return out - {""}

    from .storage import Storage

    storage = Storage(DATA, vaults, processor, exporter, models_in_use)
    # «Silenciar las otras apps al grabar una ventana» (vt/appmute.py); lo que quedó silenciado si Translay
    # se cerró de golpe en medio de una grabación recupera el sonido al arrancar
    appmute = AppMute(DATA / "cache" / "muted.json")
    threading.Thread(target=appmute.restore, daemon=True).start()
    storage.sweep_tmp()
    if prefs.values.get("models_prune"):  # se pidió al cambiar de perfil: lo que el nuevo no usa, fuera
        print(f"[modelos] se liberaron {round(storage.free('unused_models') / 1e9, 1)} GB de modelos que no se usan", flush=True)
        prefs.set("models_prune", False)

    # acceso (vt/auth.py), webhooks (vt/webhooks.py) y API (vt/api.py)
    from .api import Admin, Api, CollectorWS, make_guard
    from .auth import Auth, check_pw, same_origin
    from .webhooks import Webhooks

    auth = Auth(DATA / "auth.json", vaults)
    if a.owner_password and not check_pw(a.owner_password, auth.data.get("owner")):
        auth.set_owner_password(a.owner_password)  # Docker: desde el contenedor nadie llega por 127.0.0.1
    origins = tuple(o.strip().rstrip("/").lower() for o in a.allow_origin)
    hooks = Webhooks(DATA / "webhooks.json", notify)
    admin = Admin(auth, hooks, a.port)

    def make_session(vault, access):
        s = Session(CollectorWS(), asr, gpu, store, translator, info, dubber, tts_exec, youtube, library, res,
                    processor, prefs, notify, exporter, vaults=vaults, access=access, admin=admin, perf=perf,
                    storage=storage)
        s.vault = vault
        return s

    api = Api(vaults, auth, processor, exporter, make_session)

    async def get_app_page(rest):
        return ROOT / "web" / "index.html"  # /b/<biblioteca>: la misma página, con esa biblioteca

    async def get_i18n(rest):
        """El catálogo del idioma de la app como script (vt/i18n.py), antes que el resto de la página."""
        from . import i18n
        return i18n.script(prefs.ui_lang, DATA / "cache" / "i18n")

    async def ws_handler(ws):
        loop_ref["loop"] = asyncio.get_running_loop()
        session = Session(ws, asr, gpu, store, translator, info, dubber, tts_exec, youtube, library, res,
                          processor, prefs, notify, exporter, vaults=vaults, access=auth.access(ws.request),
                          admin=admin, perf=perf, storage=storage, appmute=appmute, backup_audio=backup_audio)
        sessions.add(session)
        try:
            await session.run()
        finally:
            sessions.discard(session)

    (DATA / "audio").mkdir(parents=True, exist_ok=True)
    server = AppServer({"/samples/": ROOT / "samples", "/audio/": DATA / "audio",
                        "/media/yt/": DATA / "youtube", "/media/lib/": lib_dir,
                        "/exports/": DATA / "exports", "/voices/": DATA / "voices", "/ui/": ui_dir,
                        "/": ROOT / "web"},
                       {"/ws": ws_handler}, {"/api/upload/": put_media, "/api/thumb/": put_thumb, "/api/capture/": put_capture,
                                             "/api/cookies": put_cookies, "/api/home-bg": put_home_bg},
                       {"/thumb/yt/": get_thumb, "/chan/": get_channel_art,"/v/": get_vault_file, "/people/": get_main_people, "/b/": get_app_page,
                        "/i18n.js": get_i18n},
                       {"/api/v1": api.route, "/api/auth/": api.auth_route}, make_guard(auth, vaults),
                       origin_ok=lambda h: same_origin(h, origins), app_files=(DATA / "cache" / "i18n",),
                       page_extra=lambda: prefs.ui_lang)
    admin.server = server
    url = f"http://{a.host}:{a.port}"
    print(f"Listo: {url}", flush=True)
    if not a.no_browser:
        threading.Timer(0.5, webbrowser.open, (url,)).start()
    try:
        async def run_all():
            loop_ref["loop"] = asyncio.get_running_loop()
            diag.hook_loop(loop_ref["loop"])
            if admin.network:  # «Acceso desde otros equipos» (Ajustes → Acceso y API)
                await admin.set_network(True)
                print("En la red: " + ", ".join(f"http://{ip}:{a.port}" for ip in admin.lan_ips()), flush=True)
            # grabaciones cuya página no volvió: se terminan solas (vt/capture.py)
            captures.task = asyncio.create_task(captures.watch(  # guardada: asyncio no retiene sus tareas
                lambda: [v.root / "library" for v in vaults.all()],
                lambda cid, lib, title, quality: capture_register(cid, lib, title, quality, auto=True)))
            await server.serve(a.host, a.port)

        asyncio.run(run_all())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
