"""Server entry point: loads the model and serves the view."""

import argparse
import asyncio
import os
import re
import threading
import webbrowser
from functools import partial
from pathlib import Path

from . import __version__, i18n
from .appmute import AppMute
from .sysaudio import SysAudio
from .uploads import Uploads
from .asr import WhisperASR
from .httpws import AppServer
from .session import Session
from . import langs
from .translate import MODELS as MT_MODELS, Translators
from .prefs import Prefs
from .processor import Processor
from .exporter import Exporter
from .resources import Resources, Turn
from .vaults import Vaults

ROOT = Path(__file__).resolve().parent.parent


def queue_ids(processor) -> set[str]:
    """The videos the queue has waiting or processing (once per library message, vt/session_library.py)."""
    return {j["id"] for j in processor.data["jobs"] if j.get("state") in ("queued", "processing")}


def final_ready(processor, vid: str, busy: set | None = None, dub: float | None = None) -> bool:
    """Ready for the final pass (vt/fit.py)? Fully dubbed and out of the queue: the queue requests it when it
    finishes it (on_done). busy: queue_ids already computed (else computed); dub: dubbed progress already computed."""
    if vid in (queue_ids(processor) if busy is None else busy):
        return False
    return (processor.progress(vid)["dub"] if dub is None else dub) >= 0.99


def main():
    """Starts the server. A data file held by another program (vt/jsonio.py · Unreadable) does not make startup
    fail with a traceback: it leaves a single clear line, the one the desktop app's home screen shows."""
    from . import diag, jsonio

    try:
        _main()
    except jsonio.Unreadable as e:
        diag.error("startup.data", str(e))
        print(f"Error: {e}", flush=True)
        raise SystemExit(1)


def _main():
    _t = i18n.t
    langs.set_ui(langs.system())  # until the preferences are read: the help and a startup error, in the system's language
    p = argparse.ArgumentParser(description=_t("Translay: translate and dub videos on your computer"))
    p.add_argument("--version", action="version", version=f"Translay {__version__}")
    p.add_argument("--host", default="127.0.0.1",
                   help=_t("Address the server listens on (0.0.0.0 for all, e.g. in Docker)"))
    p.add_argument("--port", type=int, default=8765, help=_t("HTTP and WebSocket port"))
    # without these arguments, the models come from the performance profile (Settings → Performance,
    # vt/profiles.py), chosen according to the computer; if given, they override the profile
    p.add_argument("--model", default=None, help=_t("Whisper model (by default, the performance profile's)"))
    p.add_argument("--device", default=None, help=_t("cuda (NVIDIA GPU) or cpu (by default, cuda if there is a GPU)"))
    p.add_argument("--compute-type", default=None, help=_t("Whisper precision in CTranslate2: float16, "
                                                           "int8_float16, int8…"))
    p.add_argument("--beam", type=int, default=None, help=_t("Whisper beam size (5 splits sentences better than 1)"))
    p.add_argument("--translator", default=None,
                   help=_t("none | {models} | HF repo (Marian CT2): one for every language it translates (by "
                           "default, each language's own, by profile)", models=" | ".join(MT_MODELS)))
    p.add_argument("--voice", default=None, help=_t("none | omnivoice | chatterbox (by default, by profile)"))
    p.add_argument("--owner-password", default=os.environ.get("TRANSLAY_OWNER_PASSWORD", ""),
                   help=_t("Owner password at startup (or TRANSLAY_OWNER_PASSWORD); needed when nobody connects "
                           "from 127.0.0.1, as in Docker"))
    p.add_argument("--allow-origin", action="append",
                   default=[o for o in os.environ.get("TRANSLAY_ORIGINS", "").split(",") if o.strip()],
                   help=_t("Another origin the app can be used from (e.g. https://translay.example.com behind a "
                           "proxy that changes the Host); repeatable, or TRANSLAY_ORIGINS separated by commas"))
    p.add_argument("--no-browser", action="store_true", help=_t("Don't open the browser at startup"))
    p.add_argument("--data-dir", default=os.environ.get("TRANSLAY_DATA", ""),
                   help=_t("Data folder of the Main library (or TRANSLAY_DATA; by default, data/ next to the code). "
                           "The desktop app uses the one you chose when installing"))
    a = p.parse_args()
    DATA = Path(a.data_dir).expanduser().resolve() if a.data_dir else ROOT / "data"
    DATA.mkdir(parents=True, exist_ok=True)
    from . import diag

    diag.setup(DATA)  # error log (vt/diag.py): app.log, read by the e2e tests and the report

    # computer, limits and performance profile (vt/hardware.py, vt/limits.py, vt/profiles.py)
    from . import hardware, profiles
    from .limits import apply_self

    prefs = Prefs(DATA / "prefs.json")
    langs.set_ui(prefs.ui_lang)  # from here on, the app's
    from . import modelusage

    modelusage.configure(DATA / "models.json")  # when each model was used (Storage)
    hw, gpu_problem = hardware.gpu_at_start()
    if gpu_problem:  # the computer has an NVIDIA but it couldn't be used this time: keep it in the log
        diag.error("startup.gpu", f"{gpu_problem}: Translay starts without GPU (and without voice)")
    lim = {"vram_mb": int(prefs.values.get("limit_vram_mb") or 0) or None,
           "ram_mb": int(prefs.values.get("limit_ram_mb") or 0) or None,
           "threads": int(prefs.values.get("limit_threads") or 0) or None}
    err = apply_self(lim["ram_mb"], lim["threads"])
    if err:
        print(f"[performance] {err}", flush=True)
    if a.translator and a.translator != "none" and a.translator not in MT_MODELS and "/" not in a.translator \
            and not Path(a.translator).exists():  # a name that no longer exists can't leave the app unable to start
        print(f"[translator] {a.translator} does not exist: using each language's own, by profile", flush=True)
        a.translator = None
    cli = {k: v for k, v in vars(a).items() if k in ("model", "device", "compute_type", "beam", "translator", "voice")
           and v is not None}
    # the real device decides the profile: with --device cpu (or no usable CUDA) it's like having no GPU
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

        if not venv_python(a.voice).exists():  # voice profile without its engine installed: subtitles only
            print(f"[voice] the {a.voice} engine is not installed: Translay starts without voice", flush=True)
            a.voice = "none"
    g = hw.get("gpu")
    unified = bool(g and g.get("unified"))  # unified memory, like DGX Spark (vt/hardware.py)
    mem = " of unified memory" if unified else ""
    print(f"Hardware: {g['name'] + ' ' + str(round((g.get('vram_total_mb') or 0) / 1024)) + ' GB' + mem if g else 'no GPU'} · "
          f"{round((hw['ram']['total_mb'] or 0) / 1024)} GB of RAM · {hw['cpu']['usable_threads']} threads · "
          f"profile {active}" + (f" (with {', '.join(cli)} from the command line)" if cli else ""), flush=True)

    # the profile's missing models are downloaded now, with their progress (the loading screen shows it);
    # with models fixed on the command line, each one is downloaded when used
    if not cli:
        from . import modelset

        try:
            modelset.prefetch(active, voice=a.voice != "none")
        except Exception as e:  # offline: whatever is missing is attempted when used
            print(f"[models] could not be downloaded: {e}", flush=True)
    print(f"Preparing {a.model} on {a.device} ({a.compute_type})…", flush=True)
    asr = WhisperASR(a.model, a.device, a.compute_type, a.beam)
    asr.warmup()
    # one translator per source language (vt/translate.py): the English one is prepared now,
    # the others the first time a video in that language arrives
    translator = Translators(prof["mt"], a.device, mt_ct, force=a.translator)
    from . import store as _store

    _store.TRANSLATION = lambda: prefs.translating  # Settings › Usage: «Transcribe and summarize» neither translates nor dubs
    langs.set_ui(prefs.ui_lang)  # Settings › Usage › Language: interface, agent and summaries
    langs.set_target(prefs.target)  # … and Translate to
    if prefs.translating:  # when only transcribing, the translator isn't loaded (it is prepared when translating again)
        print(f"Preparing translator {translator.name}…", flush=True)
        translator.translate("Warm up.")
    gpu = Turn("gpu")  # a single thread uses the GPU
    # libraries (vt/vaults.py): Main is data/; the others, each in its own folder
    vaults = Vaults(DATA)
    for vault in vaults.all():
        try:
            vault.library.import_youtube(vault.root / "youtube")
        except Exception as e:  # noqa: BLE001  a folder with something odd doesn't stop the others from opening
            print(f"[libraries] {vault.name}: {type(e).__name__}: {e}", flush=True)
    store, library, youtube = vaults.store, vaults.library, vaults.main.youtube

    def backfill_youtube():
        """Thumbnail, channel and categories of ALREADY downloaded videos that lack them.

        Only what is on the computer (the queue completes what is pending when it downloads it),
        never downloads, and with pauses: thousands of queries in a row at startup made
        YouTube block the session ("confirm you're not a bot")."""
        import time as _time

        for vid, v in list(library.data["videos"].items()):
            if v.get("source") == "youtube" and v.get("media") and (not v.get("thumb") or "categories" not in v):
                try:
                    vault = vaults.of(vid) or vaults.main  # already downloaded: downloads nothing
                    info = vault.youtube.fetch(vid[3:], audio_only=bool(v.get("audio_only")))
                    library.set_field(vid, **{k: info[k] for k in ("thumb", "channel", "categories", "title")
                                              if info.get(k) is not None})
                except Exception as e:
                    print(f"[library] {vid}: {e}", flush=True)
                _time.sleep(3)

    threading.Thread(target=backfill_youtube, daemon=True).start()
    lib_dir = DATA / "library"
    lib_dir.mkdir(parents=True, exist_ok=True)

    # backup audio while a window or the screen is being recorded on this computer (vt/sysaudio.py)
    backup_audio = SysAudio(lambda cid, lib: vaults.home(cid, lib).root / "library" / "captures")
    uploads = Uploads(vaults, prefs, lambda m: notify(m), backup=backup_audio)
    ui_dir = DATA / "ui"  # the interface's own stuff: the home background image
    ui_dir.mkdir(parents=True, exist_ok=True)

    async def put_home_bg(rest, req, body):
        """Settings › Appearance › Home background › Own image: a JPEG (already shrunk by the browser)."""
        data = b""
        async for c in body:  # 4 MB at most: the rest is not kept in memory
            data += c[: (4 << 20) - len(data)]
        if not data.startswith(b"\xff\xd8"):
            return 400, i18n.t("not a JPEG image")
        tmp = ui_dir / "home-bg.tmp"
        tmp.write_bytes(data)
        tmp.replace(ui_dir / "home-bg.jpg")
        return 200, "OK"
    thumbs_dir = DATA / "youtube" / "thumbs"
    thumbs_dir.mkdir(parents=True, exist_ok=True)
    thumb_locks: dict = {}

    async def get_thumb(rest):
        """Thumbnail of a YouTube video: downloaded only once and kept on the computer
        (with thousands imported, asking YouTube for them every time they are shown is wasteful)."""
        hd = rest.endswith("_hd.jpg")  # large (the library cover)
        vid = rest.removesuffix(".jpg").removesuffix("_hd")
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
            return None
        for f in [v.root / "youtube" / f"{vid}.jpg" for v in vaults.all()] + [thumbs_dir / f"{vid}{'_hd' if hd else ''}.jpg"]:
            if f.exists():  # the downloaded video's one (in its library) will do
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
                        raise OSError("no thumbnail")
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
    chan_locks: dict = {}  # channels already requested in this session
    chan_sem = asyncio.Semaphore(1)  # one at a time with YouTube

    async def get_channel_art(rest):
        """/chan/<avatar|banner>/<channel>: avatar or banner of the YouTube channel, downloaded only
        once (if the channel has none, it is remembered and the view uses its pattern)."""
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
        # downloaded separately, one at a time: waiting here for yt-dlp would leave the browser's
        # connections busy (with many channels, the video never loads) and YouTube throttles bursts.
        # Meanwhile the view uses the pattern; next time it's already there.
        if slug not in chan_locks:
            chan_locks[slug] = True

            async def fetch():
                async with chan_sem:
                    if f.exists() or miss.exists():
                        return
                    try:
                        got = await asyncio.get_running_loop().run_in_executor(
                            None, youtube.channel_art, vid[3:], out, prefs.values.get("yt_session", "none"))
                        if not got:
                            miss.write_text("", encoding="utf-8")
                    except Exception as e:
                        print(f"[channel] {name}: {e}", flush=True)
                        if "rate-limited" not in str(e):  # throttled by YouTube: retried another day
                            miss.write_text(str(e)[:300], encoding="utf-8")
                        await asyncio.sleep(60)

            asyncio.ensure_future(fetch())
        return None

    async def get_vault_file(rest):
        """Files of the other libraries: /v/<library>/media/yt/…, /audio/…, /voices/…, /people/…"""
        vid, _, sub = rest.partition("/")
        v = vaults.get(vid)
        f = v.file("/" + sub) if v else None
        return f if f and f.is_file() else None

    async def get_main_people(rest):
        f = vaults.main.file("/people/" + rest)
        return f if f and f.is_file() else None

    async def put_cookies(rest, req, body):
        """cookies.txt exported from the browser: it is validated and only the YouTube part is saved."""
        from . import cookies

        data = b"".join([c async for c in body])[: 5 << 20]
        try:
            info = cookies.import_file(data, DATA / "cookies.txt")
        except ValueError as e:
            return 400, str(e)
        if prefs.set("yt_session", "file"):
            notify(prefs.public())
        processor.unblock()  # new cookies: paused downloads resume
        notify({**cookies.message(DATA / "cookies.txt"), "imported": info})
        return 200, "OK"

    dubber, tts = None, None
    if a.voice != "none":
        from .dub import Dubber
        from .tts import TTSClient

        tts = TTSClient(a.voice, a.device, lazy=True)  # the voice process starts on first use
        dubber = Dubber(tts, DATA)
        dubber.tts_params = {"num_step": prof["steps"] or 16}
    tts_exec = Turn("tts")
    info = {"model": a.model, "device": "GPU" if a.device == "cuda" else a.device.upper(),
            "translator": translator.name, "voice": a.voice, "profile": active,
            "langs": {c: langs.name(c) for c in langs.SOURCES}}  # languages that are recognized (the view names them)

    # notices for all open tabs (queue, idle, background progress)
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

    # with unified memory «moving to RAM» frees nothing: it goes straight to sleep when closing the voice (2 min)
    res = Resources(asr, translator, tts, on_change=lambda st: notify({"type": "power", "state": st}),
                    idle_s=120 if unified else 45)
    from . import gpuclock

    gpuclock.set_level(prefs.values["gpu_level"])
    prefs.listeners.append(lambda key, value: gpuclock.set_level(value) if key == "gpu_level" else None)
    res.rest = gpuclock.rest
    gpu.res = tts_exec.res = res
    if a.device == "cuda" and not unified:
        res.clock = gpuclock.hold  # recognize, translate and give voice, in the queue and while watching a video
    # starts idle: the preparation loaded the models to verify them; they go back to RAM
    asr.unload()
    translator.unload()
    from .perf import Perf

    perf = Perf(prefs, res, active, cli, device=a.device)

    def on_pref(key, value):
        """Another target language: the open transcripts switch to it (what is missing is translated and dubbed
        when watching them or in the queue) and each tab reloads the open video."""
        if key == "language":
            langs.set_ui(prefs.ui_lang)
            notify({"type": "vaults_changed"})  # Main, Recent, All and the categories are named in the app's language
            notify({"type": "library_changed"})
        if key in ("language", "target_lang") and langs.set_target(prefs.target):
            changed = store.retarget(langs.target())
            notify({"type": "target", "lang": langs.target(), "videos": changed})

    prefs.listeners.append(on_pref)
    processor = Processor(DATA, store, library, asr, translator, dubber, res, gpu, tts_exec, notify,
                          translating=lambda: prefs.translating,
                          youtube=youtube, session=lambda: prefs.values.get("yt_session", "none"), vaults=vaults,
                          order=lambda: prefs.values.get("download_order", "queue"),
                          own_lang=lambda: prefs.own_lang)
    # summary (vt/summaries.py): its queue, the automatic summary on finish and the one export requests
    uploads.processor = processor
    from . import summarize
    from .summaries import Summaries

    summaries = Summaries(store, library, res, prefs, notify, hw=lambda: hw, limits=lambda: lim, device=a.device,
                          vaults=vaults, threads=lim["threads"] or max(1, (hw["cpu"]["usable_threads"] or 2) // 2))
    processor.on_done = summaries.auto
    # on-screen text (vt/screentext.py): what is written in the video, on the CPU with a quarter of the threads
    from .screentext import ScreenText

    # the agent of each video (vt/agentsvc.py): llama.cpp with the model that fits on this computer
    from .agentsvc import AgentService

    processor.agent = AgentService(DATA, vaults, prefs, notify, hw=lambda: hardware.detect())
    processor.screen = ScreenText(store, library, res, gpu, translator, prefs, notify, processor.video_file,
                                  vaults=vaults, threads=max(1, (lim["threads"] or hw["cpu"]["usable_threads"] or 4) // 4))
    processor.agent.screen = processor.screen  # the agent also reads what is written on screen
    summaries.agent = processor.agent  # the full summary comes from the same model (vt/digest.py)

    # background without the original voice (vt/separation.py): when a video finishes dubbing
    from .separation import Separator

    separator = Separator(DATA, vaults, prefs, notify, processor._media, library, enabled=dubber is not None)

    # timed dubbing (vt/fit.py): sentences that didn't fit are said with fewer words, when the video finishes
    from .fit import Fitter, _vram_free

    fitter = Fitter(vaults, prefs, notify, processor.agent, translator, dubber, res, gpu, tts_exec, url=processor._url,
                    media=processor._media)
    processor.fitter = fitter
    fitter.queue_busy = lambda vid: processor.current not in (None, vid)  # the queue goes first
    fitter.ready = partial(final_ready, processor)
    fitter.queue_ids = partial(queue_ids, processor)
    fitter.describe = lambda yid: getattr(vaults.of(f"yt_{yid}"), "youtube", youtube).describe(yid)
    if hw.get("gpu"):  # no room on the graphics card for Whisper or the voice: the agent frees its own (vt/resources.py)
        res.gpu_free, res.make_room = _vram_free, processor.agent.yield_gpu
    resume = threading.Timer(30, fitter.resume)  # final passes left unfinished
    resume.daemon = True
    resume.start()

    def on_done(vid: str):  # a video finished: its timed sentences, its summary (if automatic), the description and its background
        fitter.request(vid)
        summaries.auto(vid)
        processor.agent.describe(vid)
        separator.request(vid)
    processor.on_done = on_done
    processor.separator = separator  # also when opening a video dubbed before it existed (vt/session.py)
    info["summary"] = {"recommended": summarize.recommend(hw, lim)}
    exporter = Exporter(DATA, store, library, processor, youtube, prefs, notify, vaults=vaults, summaries=summaries)

    def models_in_use() -> set[str]:
        """Hugging Face repos used by what is running (they can't be deleted from Storage)."""
        from .asr import MODELS as ASR_MODELS
        from .speakers import SpeakerEmbedder
        from .storage import VOICE_REPOS

        out = {ASR_MODELS.get(a.model, a.model), SpeakerEmbedder.REPO, VOICE_REPOS.get(a.voice, "")}
        if summaries._model is not None:  # the summary one, while it is loaded
            out.add(summaries._model.model.repo)
        if processor.agent:
            out.update(processor.agent.in_use())  # the agent's model, while it is loaded
        if processor.screen and processor.screen._ocr is not None:  # the on-screen text one, while it reads
            from .ocr import REPOS as OCR_REPOS
            out.update(OCR_REPOS)
        for src in langs.SOURCES:
            if src != langs.target() and translator.name_for(src) in MT_MODELS:
                out.add(MT_MODELS[translator.name_for(src)][1])
        return out - {""}

    from .storage import Storage

    storage = Storage(DATA, vaults, processor, exporter, models_in_use)
    # «Mute other apps when recording a window» (vt/appmute.py); whatever stayed muted if Translay
    # was closed abruptly in the middle of a recording gets its sound back at startup
    appmute = AppMute(DATA / "cache" / "muted.json")
    threading.Thread(target=appmute.restore, daemon=True).start()
    storage.sweep_tmp()
    if prefs.values.get("models_prune"):  # requested when changing profile: whatever the new one doesn't use, out
        print(f"[models] freed {round(storage.free('unused_models') / 1e9, 1)} GB of unused models", flush=True)
        prefs.set("models_prune", False)

    # access (vt/auth.py), webhooks (vt/webhooks.py) and API (vt/api.py)
    from .api import Admin, Api, CollectorWS, make_guard
    from .auth import Auth, check_pw, same_origin
    from .webhooks import Webhooks

    auth = Auth(DATA / "auth.json", vaults)
    if a.owner_password and not check_pw(a.owner_password, auth.data.get("owner")):
        auth.set_owner_password(a.owner_password)  # Docker: from the container nobody arrives through 127.0.0.1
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
        return ROOT / "web" / "index.html"  # /b/<library>: the same page, with that library

    async def get_i18n(rest):
        """The app language's catalogue as a script (vt/i18n.py), before the rest of the page."""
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
                       {"/ws": ws_handler}, {**uploads.routes(), "/api/cookies": put_cookies, "/api/home-bg": put_home_bg},
                       {"/thumb/yt/": get_thumb, "/chan/": get_channel_art,"/v/": get_vault_file, "/people/": get_main_people, "/b/": get_app_page,
                        "/i18n.js": get_i18n},
                       {"/api/v1": api.route, "/api/auth/": api.auth_route}, make_guard(auth, vaults),
                       origin_ok=lambda h: same_origin(h, origins), app_files=(DATA / "cache" / "i18n",),
                       page_extra=lambda: prefs.ui_lang)
    admin.server = server
    url = f"http://{a.host}:{a.port}"
    print(f"Ready: {url}", flush=True)
    if not a.no_browser:
        threading.Timer(0.5, webbrowser.open, (url,)).start()
    try:
        async def run_all():
            loop_ref["loop"] = asyncio.get_running_loop()
            diag.hook_loop(loop_ref["loop"])
            if admin.network:  # «Access from other computers» (Settings → Access and API)
                await admin.set_network(True)
                print("On the network: " + ", ".join(f"http://{ip}:{a.port}" for ip in admin.lan_ips()), flush=True)
            # recordings whose page never came back: they finish on their own (vt/capture.py)
            uploads.captures.task = asyncio.create_task(uploads.captures.watch(  # kept: asyncio does not retain its tasks
                lambda: [v.root / "library" for v in vaults.all()],
                lambda cid, lib, title, quality: uploads.register(cid, lib, title, quality, auto=True)))
            await server.serve(a.host, a.port)

        asyncio.run(run_all())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
