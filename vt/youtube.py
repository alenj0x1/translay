"""Videos de YouTube: descarga local con yt-dlp para procesarlos como un archivo.

Se guardan en data/youtube/<id>.mp4 (H.264 + AAC, hasta 720p, reproducible en
cualquier navegador) y <id>.m4a (solo audio, liviano: es lo que el navegador
decodifica para procesar por delante de la reproducción). Si ya existen, no se
vuelve a descargar.
"""

import re
import subprocess
import threading
import urllib.error
from collections import defaultdict
from pathlib import Path

from . import clean, i18n, jsonio, ytsession
from .clean import FF_IN

_ID = re.compile(r"(?:v=|youtu\.be/|shorts/|embed/|live/)([A-Za-z0-9_-]{11})")
_LIST = re.compile(r"[?&]list=([A-Za-z0-9_-]{10,})")


def playlist_id(url: str) -> str | None:
    """Id de la playlist del enlace. Los mix automáticos (RD…) son infinitos: no cuentan."""
    m = _LIST.search(url.strip())
    return m.group(1) if m and not m.group(1).startswith(("RD", "UL")) else None


def video_id(url: str) -> str | None:
    url = url.strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", url):
        return url
    m = _ID.search(url)
    return m.group(1) if m else None


class _Log:
    """Logger de yt-dlp en silencio; solo atiende el aviso de cookies vencidas."""

    def __init__(self, session):
        self.session = session

    def debug(self, msg):
        pass

    info = debug

    def warning(self, msg):
        if "cookies are no longer valid" in msg:
            self.session.mark_stale()

    def error(self, msg):
        pass


class YouTube:
    def __init__(self, root: Path, cookies: Path | None = None):
        self.root = root
        self.cookies = cookies or root.parent / "cookies.txt"  # global (data/), no de cada biblioteca
        self.root.mkdir(parents=True, exist_ok=True)
        # un mismo video no se descarga dos veces a la vez (la cola y quien lo abre)
        self._locks: dict[str, threading.Lock] = defaultdict(threading.Lock)

    def paths(self, vid: str) -> tuple[Path, Path]:
        return self.root / f"{vid}.mp4", self.root / f"{vid}.m4a"

    def fetch(self, url: str, progress=None, session: str = "ninguna", audio_only: bool = False,
              careful: bool = False) -> dict:
        """Descarga (si hace falta) y devuelve {id, title, duration, video, audio}.

        `progress(etapa, fracción)` se llama desde este hilo durante la descarga."""

        vid = video_id(url)
        if not vid:
            raise ValueError("no es un enlace de YouTube")
        self.careful = careful  # pausas entre peticiones solo en modo cuidadoso (8 s vs 3 s por video)
        with self._locks[vid]:
            return self._fetch(vid, progress, session, audio_only)

    def describe(self, vid: str, session: str = "ninguna") -> bool:
        """La descripción, las etiquetas y los capítulos de un video descargado antes de que se guardaran: de ahí salen
        los nombres para la revisión de la pasada final (vt/names.py). Sin conexión o con YouTube bloqueado, la
        revisión sigue sin ellos."""
        import json

        meta = self.root / f"{vid}.json"
        with self._locks[vid]:
            try:
                data = jsonio.parse(meta.read_bytes().decode("utf-8-sig"))
                if "description" in data:
                    return False
                data.update(self._extras(vid, download=False, session=session))
                jsonio.write_atomic(meta, json.dumps(data, ensure_ascii=False))
                return True
            except FileNotFoundError:  # de otra biblioteca, o un archivo del equipo
                return False
            except Exception as e:  # noqa: BLE001 — los nombres ayudan; nunca frenan la pasada
                print(f"[youtube] {vid}: sin descripción ({e})", flush=True)
                return False

    def _fetch(self, vid: str, progress, session: str, audio_only: bool = False) -> dict:
        """audio_only: solo la pista de audio original (.m4a): mucho más rápido; el video
        completo se baja después si hace falta (al exportarlo)."""
        import json

        mp4, m4a = self.paths(vid)
        meta = self.root / f"{vid}.json"
        if m4a.exists() and meta.exists() and (mp4.exists() or audio_only):
            try:
                data = jsonio.parse(meta.read_bytes().decode("utf-8-sig"))
            except ValueError:  # dañado (un apagón con una versión anterior): sus datos se vuelven a pedir
                jsonio.note(meta, "broken", jsonio.set_aside([meta]), kind="youtube")
                data = {"id": vid, "video": f"/media/yt/{vid}.mp4" if mp4.exists() else "",
                        "audio": f"/media/yt/{vid}.m4a"}
            if "categories" not in data or not (self.root / f"{vid}.jpg").exists():
                data.update(self._extras(vid, download=False))  # descargado antes de tener miniaturas
                jsonio.write_atomic(meta, json.dumps(data, ensure_ascii=False))
            if not mp4.exists():
                data.update(video="", audio_only=True)
            return clean.fetched(data, vid)

        # etapas visibles: buscando → video → audio → uniendo → preparando → listo
        def hook(d):
            if not progress:
                return
            title = (d.get("info_dict") or {}).get("title")
            # yt-dlp baja video y audio por separado: se distinguen por el archivo
            kind = "audio" if str(d.get("filename", "")).endswith((".m4a", ".webm.part", ".m4a.part")) else "video"
            if d.get("status") == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                progress(kind, d.get("downloaded_bytes", 0) / total if total else 0.0, title,
                         {"speed": d.get("speed") or 0, "eta": d.get("eta"), "done": d.get("downloaded_bytes", 0), "total": total})
            elif d.get("status") == "finished":
                progress(kind, 1.0, title)

        def pp_hook(d):
            if progress and d.get("postprocessor") == "Merger":
                progress("uniendo", 0.0 if d.get("status") == "started" else 1.0, None)

        if audio_only:
            info = self._extras(vid, download=True, hook=hook, session=session, audio_only=True)
            data = {"id": vid, "video": "", "audio": f"/media/yt/{vid}.m4a", "audio_only": True, **info}
            jsonio.write_atomic(meta, json.dumps(data, ensure_ascii=False))
            if progress:
                progress("listo", 1.0, info["title"])
            return data

        info = self._extras(vid, download=True, hook=hook, pp_hook=pp_hook, session=session)
        if progress:
            progress("preparando", 0.0, info["title"])
        # pista de audio aparte, sin recodificar
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *FF_IN, "-i", str(mp4), "-vn", "-c:a", "copy", str(m4a)],
                       check=True)
        data = {"id": vid, "video": f"/media/yt/{vid}.mp4", "audio": f"/media/yt/{vid}.m4a", **info}
        jsonio.write_atomic(meta, json.dumps(data, ensure_ascii=False))
        if progress:
            progress("listo", 1.0, info["title"])
        return data

    @staticmethod
    def quick_info(vid: str) -> dict:
        """Título y canal al instante (oEmbed público de YouTube), sin descargar."""
        import json
        import urllib.parse
        import urllib.request

        url = "https://www.youtube.com/oembed?format=json&url=" + urllib.parse.quote(
            f"https://www.youtube.com/watch?v={vid}")
        try:
            with urllib.request.urlopen(url, timeout=8) as r:
                d = json.loads(r.read().decode("utf-8"))
            return {"id": vid, "title": d.get("title") or vid, "channel": d.get("author_name") or ""}
        except Exception:
            return {"id": vid, "title": vid, "channel": ""}

    def playlist(self, url: str, session: str = "ninguna") -> dict:
        """Título, canal y videos de una playlist (sin descargar nada)."""
        import yt_dlp

        pid = playlist_id(url)
        if not pid:
            raise ValueError("no es un enlace de playlist")
        opts = {"extract_flat": "in_playlist", "quiet": True, "no_warnings": True,
                "js_runtimes": {"node": {}}, **self._session_opts(session)}
        with self._ydl(opts, session) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/playlist?list={pid}", download=False)
        entries, seen = [], set()
        for e in info.get("entries") or []:
            vid = (e or {}).get("id") or ""
            if len(vid) != 11 or vid in seen or (e.get("title") or "").startswith(("[Private", "[Deleted")):
                continue
            seen.add(vid)
            entries.append({"id": vid, "title": e.get("title") or vid, "duration": e.get("duration") or 0,
                            "channel": e.get("channel") or e.get("uploader") or "",
                            "thumb": f"/thumb/yt/{vid}.jpg"})
        if not entries:
            raise ValueError(i18n.t("la playlist está vacía o es privada"))
        return {"id": pid, "title": info.get("title") or "Playlist",
                "channel": info.get("channel") or info.get("uploader") or "",
                "url": f"https://www.youtube.com/playlist?list={pid}", "entries": entries}

    def channel_art(self, vid: str, out: Path, session: str = "ninguna") -> dict:
        """Avatar y banner del canal de un video → out/<nombre>_avatar.jpg y _banner.jpg.

        Dos consultas (el video, para saber su canal, y la página del canal); se llama
        una sola vez por canal y queda en el equipo."""
        import urllib.request
        import yt_dlp

        base = {"quiet": True, "no_warnings": True, "skip_download": True, "js_runtimes": {"node": {}},
                **self._session_opts(session)}
        with self._ydl({**base, "noplaylist": True}, session) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={vid}", download=False, process=False)
        url = info.get("channel_url") or (f"https://www.youtube.com/channel/{info['channel_id']}" if info.get("channel_id") else "")
        if not url:
            raise ValueError(i18n.t("el video no dice de qué canal es"))
        with self._ydl({**base, "extract_flat": True, "playlist_items": "0"}, session) as ydl:
            ch = ydl.extract_info(url, download=False)
        thumbs = {t.get("id"): t.get("url") for t in ch.get("thumbnails") or [] if t.get("url")}
        got = {}
        for kind, keys in (("avatar", ("avatar_uncropped",)), ("banner", ("banner_uncropped",))):
            src = next((thumbs[k] for k in keys if k in thumbs), None)
            if not src:
                continue
            raw = out.with_name(f"{out.name}_{kind}.part")
            with urllib.request.urlopen(src, timeout=15) as r:
                raw.write_bytes(r.read(8 << 20))
            dst = out.with_name(f"{out.name}_{kind}.jpg")
            # a JPG y de tamaño razonable (el banner original llega a 2560 px; el avatar, a 900)
            scale = "scale='min(1600,iw)':-2" if kind == "banner" else "scale='min(256,iw)':-2"
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *FF_IN, "-i", str(raw), "-vf", scale, "-q:v", "3", str(dst)], check=False)
            raw.unlink(missing_ok=True)
            if dst.exists():
                got[kind] = dst
        return got

    def _session_opts(self, session: str) -> dict:
        """Sesión de YouTube de la persona, solo si la eligió en Ajustes: la cuenta
        conectada (vt/ytsession.py, sus cookies se cargan en memoria en _ydl), su
        navegador (Firefox se puede leer abierto; los de tipo Chrome bloquean sus
        cookies mientras están abiertos) o un cookies.txt exportado en data/."""
        if session == "cuenta":
            if not ytsession.get(self.cookies.parent).connected():
                raise FileNotFoundError("cuenta de YouTube")
            # yt-dlp avisa (warning) si YouTube dio las cookies por vencidas: se renuevan antes de la próxima
            return {"no_warnings": False, "logger": _Log(ytsession.get(self.cookies.parent))}
        if session == "archivo":
            path = self.cookies
            if not path.exists():
                raise FileNotFoundError("cookies.txt")
            return {"cookiefile": str(path)}
        if session in ("firefox", "brave", "chrome", "edge"):
            return {"cookiesfrombrowser": (session,)}
        return {}

    def _ydl(self, opts: dict, session: str):
        """yt_dlp.YoutubeDL con la cuenta conectada, si es la sesión elegida."""
        import yt_dlp

        ydl = yt_dlp.YoutubeDL(opts)
        if session == "cuenta":
            for c in ytsession.get(self.cookies.parent).jar():
                ydl.cookiejar.set_cookie(c)
        return ydl

    def _extras(self, vid: str, download: bool, hook=None, pp_hook=None, session: str = "ninguna",
                audio_only: bool = False) -> dict:
        """Título, canal, categorías, duración, miniatura (JPG), descripción, etiquetas y capítulos del video."""
        import yt_dlp

        opts = {
            # H.264 + AAC: se reproduce en el navegador sin recodificar
            # video: H.264 + AAC hasta 720p · solo audio: la pista original (m4a; si no, se convierte)
            "format": "ba[ext=m4a]/ba" if audio_only else "bv*[height<=720][vcodec^=avc1]+ba[ext=m4a]/b[ext=mp4][height<=720]/b",
            **({} if audio_only else {"merge_output_format": "mp4"}),
            "outtmpl": str(self.root / "%(id)s.%(ext)s"),
            "js_runtimes": {"node": {}},
            "progress_hooks": [hook] if hook else [],
            "postprocessor_hooks": [pp_hook] if pp_hook else [],
            "writethumbnail": True,
            "postprocessors": [{"key": "FFmpegThumbnailsConvertor", "format": "jpg"}]
            + ([{"key": "FFmpegExtractAudio", "preferredcodec": "m4a"}] if audio_only else []),
            "skip_download": not download,
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "sleep_interval_requests": 1 if getattr(self, "careful", False) else 0,  # cuidadoso: sin ráfagas
            **self._session_opts(session),
        }
        with self._ydl(opts, session) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={vid}", download=True)
        thumb = self.root / f"{vid}.jpg"
        if not thumb.exists():  # sin descarga, yt-dlp no convierte la miniatura (queda webp/png)
            for src in self.root.glob(f"{vid}.*"):
                if src.suffix.lower() in (".webp", ".png", ".jpeg"):
                    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *FF_IN, "-i", str(src), str(thumb)], check=False)
                    if thumb.exists():
                        src.unlink(missing_ok=True)
                    break
        return {"title": info.get("title") or vid, "channel": info.get("channel") or "",
                "categories": info.get("categories") or [], "duration": info.get("duration") or 0,
                "thumb": f"/media/yt/{vid}.jpg" if thumb.exists() else "", **names_info(info)}


def names_info(info: dict) -> dict:
    """Lo que vt/names.py lee para saber qué nombres se dicen en el video: la descripción, las etiquetas y los
    capítulos (recortados: la descripción puede ser muy larga)."""
    return {"description": (info.get("description") or "")[:5000],
            "tags": [str(t)[:60] for t in (info.get("tags") or [])[:40]],
            "chapters": [{"t": round(float(c.get("start_time") or 0), 2), "title": str(c.get("title") or "")[:120]}
                         for c in (info.get("chapters") or [])[:80]]}


def friendly_error(e: Exception, session: str = "ninguna") -> str:
    """Mensaje claro (y qué hacer) en vez del error crudo de yt-dlp."""
    msg = str(e)
    browser = {"brave": "Brave", "chrome": "Chrome", "edge": "Edge", "firefox": "Firefox"}.get(session, session)
    if "confirm you" in msg and "bot" in msg:
        if session == "ninguna":
            return i18n.t("YouTube pidió verificar que no eres un bot. Conecta tu cuenta de YouTube en Ajustes → YouTube, o espera unas horas.")
        if session == "cuenta":
            return i18n.t("YouTube sigue solicitando verificación con tu cuenta conectada. Espera unas horas o vuelve a conectarla en Ajustes → YouTube.")
        return i18n.t("YouTube sigue solicitando verificación con la sesión de {browser}. Verifica que hayas iniciado sesión en YouTube en ese navegador.", browser=browser)
    if "Could not copy" in msg and "cookie" in msg:
        return i18n.t("No se pudo leer la sesión de {browser}. Los navegadores basados en Chromium bloquean sus cookies mientras están abiertos. Ciérralo durante la descarga, usa Firefox o exporta un cookies.txt.",
                      browser=browser)
    if "decrypt" in msg.lower() or "app-bound" in msg.lower():
        return i18n.t("{browser} cifra sus cookies y no se pueden leer desde aquí. Usa Firefox o exporta un cookies.txt (Ajustes → «Archivo cookies.txt»).", browser=browser)
    if "confirm your age" in msg:
        return (i18n.t("El video tiene restricción de edad. Conecta tu cuenta de YouTube (Ajustes → YouTube).")
                if session != "cuenta" else i18n.t("El video tiene restricción de edad y tu cuenta no puede verlo."))
    if isinstance(e, FileNotFoundError) and "cuenta de YouTube" in msg:
        return i18n.t("La cuenta de YouTube no está conectada. Conéctala en Ajustes → YouTube.")
    if isinstance(e, FileNotFoundError) and "cookies.txt" in msg:
        return i18n.t("Falta el archivo data/cookies.txt (expórtalo desde tu navegador con la sesión de YouTube iniciada).")
    if "playlist" in msg.lower() and ("does not exist" in msg or "private" in msg.lower()):
        return i18n.t("La playlist no existe o es privada.")
    if "Private video" in msg:
        return i18n.t("El video es privado: solo lo puede ver quien lo subió.")
    if _MEMBERS in msg.lower() or "join this channel" in msg.lower():
        return i18n.t("El video es solo para miembros del canal.")
    if "Video unavailable" in msg:
        return i18n.t("El video no está disponible (eliminado o restringido).")
    if isinstance(e, urllib.error.HTTPError) and e.code in (401, 403, 404, 410):
        return i18n.t("No se pudo abrir el enlace. Puede ser privado, requerir una cuenta o haber sido eliminado.")
    return msg[:300]


_MEMBERS = "members-only"
_PERMANENT = ("Private video", "Video unavailable", "confirm your age", "members-only", "join this channel",
              "revisa que el enlace sea público", "no corresponde a este video")


def permanent_error(e: Exception) -> bool:
    """Un error que no se arregla reintentando (privado, borrado, solo para miembros, con restricción de
    edad, un enlace que pide cuenta): el video queda en error al instante y se avisa, en vez de reintentar
    3 veces en silencio."""
    if isinstance(e, urllib.error.HTTPError):
        return e.code in (401, 403, 404, 410)
    msg = str(e).lower()
    return any(k.lower() in msg for k in _PERMANENT)
