"""Grabaciones de pantalla que llegan por partes (web/js/capture.js).

El navegador graba con MediaRecorder y guarda cada parte (1 s de WebM) en
IndexedDB antes de subirla; la borra cuando el servidor la confirma. Así, si se
corta la red, se cae el servidor o se cierra la pestaña, lo grabado sigue en el
equipo y se retoma desde lo confirmado.

Subida (PUT /api/capture/<id>/<n>): el servidor solo agrega la parte que sigue.
  n == siguiente   se agrega, se fuerza a disco y responde 200 «next=n+1»
  n <  siguiente   ya estaba (reintento): 200 con la siguiente esperada
  n >  siguiente   falta una anterior: 409 con la siguiente esperada
Terminar (PUT /api/capture/<id>/end?parts=N&q=media&fps=30&crop=x,y,w,h&sizes=WxH,…&title=…):
con las N partes recibidas arma el archivo final en la biblioteca y lo registra.
Repetirlo (la red se cortó mientras convertía) espera la misma conversión o
responde que ya está.

<biblioteca>/library/captures/<id>.webm.part   lo recibido
<biblioteca>/library/captures/<id>.json        {"next": n, "bytes": b, "at": hora, "opts": {...}, "done": archivo}

Nada depende de que la página vuelva: cada parte trae las opciones de la grabación (calidad,
cuadros, zona, tamaños, título, biblioteca) y, si dejan de llegar partes por IDLE_S sin
«terminar» (se cerró el navegador o la app de escritorio, se apagó el equipo, la página
volvió por otra dirección y no ve lo que guardó), el servidor arma el video con lo recibido
y lo agrega a la biblioteca solo (sweep). Lo recibido se guarda KEEP_S más: si la página
vuelve con partes que faltaban, se suman y el video se vuelve a armar completo.
tools/lab/capture.py mide cada forma de corte.

Si lo que se graba cambia de tamaño a mitad (se pasa de compartir un celular a una
pantalla), `sizes` trae los tamaños que tuvo: el video final usa un lienzo que entra a
todos (el alto de la calidad y el ancho del más ancho) y cada parte se ajusta dentro sin
deformarse, con franjas negras donde sobra. La zona elegida se descarta en ese caso (la
interfaz no la manda: ya no corresponde a la nueva fuente).

Sonido de respaldo (vt/sysaudio.py): al grabar una ventana o la pantalla completa en este equipo, el
servidor graba también la salida de cada dispositivo de audio. Al armar el video se mide el audio del
navegador segundo a segundo; en cada tramo mudo de al menos MIN_GAP_S en que el respaldo sí tiene sonido,
se usa el respaldo (alineado por la hora de inicio de la grabación, `t0`). Esos tramos se le pasan a
register() para que la cola los transcriba (en vivo se dieron por revisados, sin voz).

El archivo final se comprime en la CPU según la calidad elegida (QUALITY): H.264
con calidad constante (CRF) y un tope de tasa, recortado a la zona y escalado a
la altura de la calidad; «Solo audio» queda en M4A. El tope es el que usa la
interfaz para estimar el peso: una pantalla con poco movimiento pesa bastante menos.
"""

import asyncio
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from . import i18n, sysaudio
from .clean import FF_IN
from .jsonio import read_json, write_json

ID_RE = re.compile(r"cap_[A-Za-z0-9]{8,64}")
MAX_PART = 32 << 20  # 1 s de video nunca llega a esto
MAX_CAPTURE = 24 << 30  # una grabación: 12 h en calidad alta; más es otra cosa
KEEP_FREE = 1 << 30  # lo que se deja libre en el disco: una grabación nunca lo llena
# altura máxima y tope de video (kbit/s) a 30 cuadros; a 15 cuadros, 2/3 del tope.
# Mismos valores en web/js/capture.js (estimación del peso)
QUALITY = {"alta": (1080, 4000), "media": (720, 2000), "ligera": (480, 900), "audio": (0, 0)}
AUDIO_KBPS = {"audio": 96}  # el resto: 128
# ffmpeg con la mitad del equipo: la app sigue respondiendo mientras comprime
THREADS = max(1, (os.cpu_count() or 2) // 2)
IDLE_S = 60          # sin partes nuevas ni «terminar» por este tiempo: el servidor la termina solo
KEEP_S = 24 * 3600   # lo recibido de una grabación que terminó el servidor (por si la página vuelve)
OPT_KEYS = ("q", "fps", "crop", "sizes", "title", "lib", "t0")
SILENT_DB = -60.0    # un segundo del audio del navegador más bajo que esto: mudo
SOUND_DB = -50.0     # un segundo del respaldo más fuerte que esto: tiene sonido
MIN_GAP_S = 3        # tramo mudo más corto que se completa con el respaldo (una pausa no cuenta)
MAX_RANGES = 200


def parse_crop(s: str) -> tuple[int, int, int, int] | None:
    """«x,y,w,h» en píxeles del video; pares (H.264 lo exige) y de al menos 16 px."""
    try:
        x, y, w, h = (max(0, int(float(v))) for v in s.split(","))
    except ValueError:
        return None
    x, y, w, h = x & ~1, y & ~1, w & ~1, h & ~1
    return (x, y, w, h) if w >= 16 and h >= 16 else None


def parse_sizes(s: str) -> list[tuple[int, int]]:
    """«WxH,WxH…»: los tamaños que tuvo la fuente durante la grabación (sin repetir, hasta 16)."""
    out: list[tuple[int, int]] = []
    for part in (s or "").split(",")[:16]:
        try:
            w, h = (int(float(v)) for v in part.lower().split("x"))
        except ValueError:
            continue
        if 16 <= w <= 16384 and 16 <= h <= 16384 and (w, h) not in out:
            out.append((w, h))
    return out


def canvas(sizes: list[tuple[int, int]], height: int) -> tuple[int, int] | None:
    """Lienzo para una fuente que cambió de tamaño (o None si no cambió de forma): el alto de la
    calidad (sin pasar del más alto) y el ancho que necesita la más ancha a ese alto. Lados pares."""
    if len(sizes) < 2:
        return None
    ratios = [w / h for w, h in sizes]
    if max(ratios) / min(ratios) < 1.05 and max(h for _, h in sizes) / min(h for _, h in sizes) < 1.3:
        return None  # casi lo mismo (una ventana que se acomodó): como siempre
    h = min(height, max(hh for _, hh in sizes)) // 2 * 2
    w = int(h * max(ratios)) // 2 * 2
    return min(w, 7680), h


def parse_opts(query: dict) -> dict:
    q = query.get("q", "media")
    try:
        t0 = float(query.get("t0") or 0) / 1000  # Date.now() de la página al empezar a grabar
    except ValueError:
        t0 = 0.0
    return {"quality": q if q in QUALITY else "media", "fps": 15 if query.get("fps") == "15" else 30,
            "crop": parse_crop(query.get("crop", "")), "sizes": parse_sizes(query.get("sizes", "")), "t0": t0}


def out_ext(quality: str) -> str:
    return "m4a" if quality == "audio" else "mp4"


def video_kbps(quality: str, fps: int) -> int:
    kbps = QUALITY[quality][1]
    return kbps if fps >= 30 else kbps * 2 // 3


def convert_cmd(src: Path, out: Path, quality: str, fps: int, crop, sizes=None, audio: dict | None = None) -> list[str]:
    """audio: el sonido armado con el respaldo (backup_audio): sus archivos y el grafo que da [aout]."""
    cmd = ["ffmpeg", "-y", "-nostdin", "-loglevel", "error", "-threads", str(THREADS), *FF_IN, "-i", str(src)]
    if audio:
        for f in audio["inputs"]:
            cmd += [*FF_IN, "-i", str(f)]
        cmd += ["-filter_complex", audio["graph"]] + ([] if quality == "audio" else ["-map", "0:v:0"])
        cmd += ["-map", "[aout]"] + (["-shortest"] if audio.get("pad") else [])
    akbps = AUDIO_KBPS.get(quality, 128)
    if quality == "audio":
        return cmd + ["-vn", "-c:a", "aac", "-b:a", f"{akbps}k", "-movflags", "+faststart", "-f", "mp4", str(out)]
    height, kbps = QUALITY[quality][0], video_kbps(quality, fps)
    vf = []
    box = canvas(sizes or [], height)
    if box:
        # la fuente cambió de forma: cada tramo, entero y centrado en el mismo lienzo (ffmpeg rearma
        # los filtros con cada tamaño nuevo, así el ajuste se recalcula)
        w, h = box
        vf += [f"scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2",
               f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black", "setsar=1", f"fps={fps}"]
        return cmd + ["-vf", ",".join(vf), "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
                      "-maxrate", f"{kbps}k", "-bufsize", f"{kbps * 2}k", "-pix_fmt", "yuv420p",
                      "-c:a", "aac", "-b:a", f"{akbps}k", "-movflags", "+faststart", "-f", "mp4", str(out)]
    if crop:
        x, y, w, h = crop
        # la fuente puede achicarse a mitad de la grabación (una ventana): la zona se ajusta a lo que hay
        vf.append(f"crop=w='min({w}\\,iw)':h='min({h}\\,ih)':x='min({x}\\,iw-ow)':y='min({y}\\,ih-oh)'")
    # nunca más grande que lo grabado; lados pares (H.264)
    vf += [f"scale=-2:'min({height}\\,trunc(ih/2)*2)'", f"fps={fps}"]
    return cmd + ["-vf", ",".join(vf), "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
                  "-maxrate", f"{kbps}k", "-bufsize", f"{kbps * 2}k", "-pix_fmt", "yuv420p",
                  "-c:a", "aac", "-b:a", f"{akbps}k", "-movflags", "+faststart", "-f", "mp4", str(out)]


def has_audio(path: Path) -> bool:
    try:
        r = subprocess.run(["ffprobe", *FF_IN, "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                            "-of", "csv=p=0", str(path)], capture_output=True, text=True, timeout=120)
        return bool(r.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return False


def db_per_second(args: list[str]) -> list[float]:
    """Volumen (dB, RMS) de cada segundo del audio que da ffmpeg con `args` (entradas y -map/-filter_complex)."""
    import numpy as np

    out: list[float] = []
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", *args, "-ac", "1", "-ar", "8000", "-f", "s16le", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        while True:
            buf = p.stdout.read(16000)  # 1 s
            if len(buf) < 2:
                break
            a = np.frombuffer(buf[: len(buf) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768
            out.append(round(20 * float(np.log10(max(1e-6, float(np.sqrt(np.mean(a * a)))))), 1))
    finally:
        p.stdout.close()
        p.wait()
    return out


def backup_graph(backups: list[tuple[Path, float]], t0: float, first: int = 1) -> str:
    """Los respaldos de cada dispositivo, alineados a la grabación (empezó en t0) y mezclados en [bk]."""
    parts = []
    for i, (_, start) in enumerate(backups):
        off = start - t0
        shift = f"adelay={int(off * 1000)}:all=1" if off > 0 else f"atrim=start={-off:.3f},asetpts=PTS-STARTPTS"
        parts.append(f"[{first + i}:a]aresample=48000,aformat=channel_layouts=stereo,{shift}[b{i}]")
    ins = "".join(f"[b{i}]" for i in range(len(backups)))
    parts.append(f"{ins}amix=inputs={len(backups)}:normalize=0:duration=longest[bk]" if len(backups) > 1
                 else "[b0]anull[bk]")
    return ";".join(parts)


def silent_ranges(browser: list[float], backup: list[float]) -> list[tuple[int, int]]:
    """Tramos (segundos) en que el audio del navegador está mudo al menos MIN_GAP_S y el respaldo tiene
    sonido en algún momento: ahí va el respaldo."""
    out, i = [], 0
    while i < len(browser):
        if browser[i] >= SILENT_DB:
            i += 1
            continue
        j = i
        while j < len(browser) and browser[j] < SILENT_DB:
            j += 1
        if j - i >= MIN_GAP_S and any(x > SOUND_DB for x in backup[i:j]):
            out.append((i, j))
        i = j
    if len(out) > MAX_RANGES:  # muy entrecortado: los más largos
        out = sorted(sorted(out, key=lambda r: r[0] - r[1])[:MAX_RANGES])
    return out


def backup_audio(src: Path, backups: list[tuple[Path, float]], t0: float,
                 video: bool = True) -> tuple[dict | None, list[tuple[int, int]]]:
    """El sonido final con el respaldo donde el del navegador quedó mudo: (para convert_cmd, tramos) o
    (None, []) si el del navegador está bien o el respaldo tampoco tiene nada. video: hay imagen (el sonido
    se estira hasta donde llega ella: una pista de audio que se cortó termina antes que el video)."""
    if not backups or not t0:
        return None, []
    inputs = [f for f, _ in backups]
    graph = backup_graph(backups, t0)
    backup = db_per_second([a for f in inputs for a in (*FF_IN, "-i", str(f))] + ["-filter_complex", backup_graph(backups, t0, 0),
                                                                          "-map", "[bk]"])
    if not any(x > SOUND_DB for x in backup):
        return None, []
    if not has_audio(src):  # la grabación no trajo pista de audio: todo es respaldo
        return {"inputs": inputs, "graph": graph + ";[bk]apad[aout]", "pad": True}, [(0, len(backup))]
    browser = db_per_second([*FF_IN, "-i", str(src), "-map", "0:a:0"])
    if video:  # después de que la pista del navegador terminó, es silencio (hasta donde llega el respaldo)
        browser += [-120.0] * max(0, len(backup) - len(browser))
    ranges = silent_ranges(browser, backup)
    if not ranges:
        mid = sorted(browser)[len(browser) // 2] if browser else None
        print(f"[captura] {src.stem}: el respaldo no hizo falta (audio de la grabación: mediana {mid} dB)", flush=True)
        return None, []
    on = "+".join(f"between(t,{a},{b})" for a, b in ranges)
    pad = ",apad" if video else ""  # con imagen, el sonido dura lo que ella (-shortest)
    graph += (f";[0:a:0]aresample=48000,aformat=channel_layouts=stereo{pad},volume=0:enable='{on}'[ba]"
              f";[bk]volume=0:enable='not({on})'[bb];[ba][bb]amix=inputs=2:normalize=0:duration=first[aout]")
    return {"inputs": inputs, "graph": graph, "pad": video}, ranges


def probe_duration(path: Path) -> float:
    try:
        r = subprocess.run(["ffprobe", *FF_IN, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                           capture_output=True, text=True, timeout=60)
        return float(r.stdout.strip() or 0)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0.0


def probe_sizes(path: Path) -> list[tuple[int, int]]:
    """Tamaños que tiene el video a lo largo del archivo, mirando solo los cuadros clave (rápido
    aun con una hora de grabación). Respaldo de `sizes`: una grabación retomada no lo trae."""
    try:
        r = subprocess.run(["ffprobe", *FF_IN, "-v", "error", "-select_streams", "v:0", "-skip_frame", "nokey",
                            "-show_entries", "frame=width,height", "-of", "csv=p=0", str(path)],
                           capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.SubprocessError):
        return []
    return parse_sizes(",".join(line.strip().strip(",").replace(",", "x") for line in r.stdout.split() if line.strip()))


def make_thumb(media: Path, out: Path, duration: float):
    """Fotograma al 10 % (máx. 30 s), como las miniaturas de los archivos importados."""
    t = min(30.0, duration * 0.1)
    subprocess.run(["ffmpeg", "-y", "-nostdin", "-loglevel", "error", "-ss", f"{t:.2f}", *FF_IN, "-i", str(media),
                    "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "4", str(out)],
                   capture_output=True, timeout=120, check=True)


class Captures:
    def __init__(self, folder_of, backup: "sysaudio.SysAudio | None" = None):
        self.folder_of = folder_of  # (id, biblioteca) → carpeta library/ de esa biblioteca
        self.backup = backup  # el sonido de respaldo en curso (vt/sysaudio.py)
        self._locks: dict[str, asyncio.Lock] = {}
        self._finishing: dict[str, asyncio.Task] = {}

    def _paths(self, cid: str, lib: str | None) -> tuple[Path, Path, Path]:
        d = self.folder_of(cid, lib) / "captures"
        d.mkdir(parents=True, exist_ok=True)
        return d, d / f"{cid}.webm.part", d / f"{cid}.json"

    def _state(self, meta: Path) -> dict:
        return read_json(meta, None) or {"next": 0, "bytes": 0}

    def busy(self, cid: str) -> bool:
        """¿Se está recibiendo o armando? Sus archivos no se mudan mientras tanto."""
        lock = self._locks.get(cid)
        return cid in self._finishing or bool(lock and lock.locked())

    def _closed(self, d: Path, cid: str, st: dict, owner: bool) -> bool:
        """¿Esta grabación no es de quien manda? Para un invitado, la que no empezó un invitado; y sin su estado, un video
        que ya está en la carpeta: empezaría de cero encima de él."""
        if st["next"] and not owner and not st.get("guest"):
            return True
        return not st["next"] and any(f.stem == cid and f.suffix not in (".jpg", ".tmp") for f in d.parent.glob(f"{cid}.*"))

    async def part(self, cid: str, seq: int, body, lib: str | None, query: dict | None = None, owner: bool = True,
                   ours=lambda: True) -> tuple[int, str]:
        """query: las opciones de la grabación (OPT_KEYS), para poder terminarla sin la página. owner: la manda el dueño.
        ours: si el video sigue siendo de esta biblioteca (se mira al terminar de llegar la parte)."""
        data = b""
        async for c in body:
            data += c
            if len(data) > MAX_PART:
                return 413, "parte demasiado grande"
        async with self._locks.setdefault(cid, asyncio.Lock()):
            d, part, meta = self._paths(cid, lib)
            st = self._state(meta)
            if not ours() or self._closed(d, cid, st, owner):
                return 403, "Sin acceso"
            # terminada por la página: no se suma nada; por el servidor: lo que llega se suma y se vuelve a armar
            if st.get("done") and not (st.get("auto") and part.exists()):
                return 200, f"next={st['next']}"
            if seq != st["next"]:
                return (200 if seq < st["next"] else 409), f"next={st['next']}"
            if st["bytes"] + len(data) > MAX_CAPTURE or _free(meta.parent) - len(data) < KEEP_FREE:
                return 507, "sin espacio para seguir grabando"
            await asyncio.to_thread(self._append, part, st["bytes"], data)
            opts = {k: str(v)[:400] for k, v in (query or {}).items() if k in OPT_KEYS} or st.get("opts") or {}
            if seq == 0 and not owner:
                st = {**st, "guest": True}
            st = {**st, "next": seq + 1, "bytes": st["bytes"] + len(data), "at": time.time(), "opts": opts}
            if st.get("done"):
                st["grew"] = True
            await asyncio.to_thread(write_json, meta, st)
            return 200, f"next={st['next']}"

    @staticmethod
    def _append(part: Path, at: int, data: bytes):
        # lo confirmado manda: si el servidor se cayó entre escribir y anotar, se descarta el sobrante
        with part.open("r+b" if part.exists() else "wb") as f:
            f.truncate(at)
            f.seek(at)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())

    async def finish(self, cid: str, parts: int, opts: dict, lib: str | None, register, owner: bool = True) -> tuple[int, str]:
        """opts: quality, fps, crop. register(archivo, miniatura, duración) lo agrega a la biblioteca."""
        async with self._locks.setdefault(cid, asyncio.Lock()):
            d, part, meta = self._paths(cid, lib)
            st = self._state(meta)
            if self._closed(d, cid, st, owner):
                return 403, "Sin acceso"
            if st.get("done") and not st.get("grew"):
                if st.get("auto"):  # la página confirma lo que el servidor ya armó: lo recibido sobra
                    part.unlink(missing_ok=True)
                    sysaudio.drop(d, cid)
                    await asyncio.to_thread(write_json, meta, {k: v for k, v in st.items() if k != "auto"})
                return 200, st["done"]
            if st["next"] < parts:
                return 409, f"next={st['next']}"
            if st["bytes"] == 0:
                return 400, i18n.t("La grabación está vacía")
            task = self._finishing.get(cid)
            if task is None:
                task = self._finishing[cid] = asyncio.create_task(self._convert(d, part, meta, st, cid, opts, register))
        try:
            return await asyncio.shield(task)
        finally:
            if task.done():
                self._finishing.pop(cid, None)

    async def _convert(self, d: Path, part: Path, meta: Path, st: dict, cid: str, opts: dict, register,
                       auto: bool = False) -> tuple[int, str]:
        lib_dir = d.parent
        out = lib_dir / f"{cid}.{out_ext(opts['quality'])}"
        tmp = out.with_name(out.name + ".tmp")
        sizes = list(opts.get("sizes") or [])
        if opts["quality"] != "audio":
            sizes += [x for x in await asyncio.to_thread(probe_sizes, part) if x not in sizes]
        crop = opts["crop"] if not canvas(sizes, QUALITY[opts["quality"]][0]) else None  # otra fuente: la zona ya no vale
        if self.backup and self.backup.recording(cid):  # termina el respaldo antes de usarlo
            await asyncio.to_thread(self.backup.stop, cid)
        audio, replaced = None, []
        backups = sysaudio.files(d, cid)
        if backups:
            try:
                audio, replaced = await asyncio.to_thread(backup_audio, part, backups, opts.get("t0") or 0.0,
                                                          opts["quality"] != "audio")
            except (OSError, subprocess.SubprocessError) as e:  # sin respaldo, el video sale igual
                print(f"[captura] {cid}: respaldo de sonido: {e}", flush=True)
        cmd = convert_cmd(part, tmp, opts["quality"], opts["fps"], crop, sizes, audio)
        try:
            r = await asyncio.to_thread(subprocess.run, cmd, capture_output=True, text=True)
            if r.returncode != 0:
                print(f"[captura] {cid}: {r.stderr.strip()[-400:]}", flush=True)
                return 500, i18n.t("No se pudo armar el video de la grabación")
            tmp.replace(out)
        finally:
            tmp.unlink(missing_ok=True)
        dur = await asyncio.to_thread(probe_duration, out)
        # el respaldo puede seguir unos segundos después del final: lo que cae fuera del video no cuenta
        replaced = [(a, min(b, round(dur, 1))) for a, b in replaced if min(b, dur) - a >= 1]
        if replaced:
            print(f"[captura] {cid}: sonido de respaldo en {round(sum(b - a for a, b in replaced))} s "
                  f"({len(replaced)} tramos)", flush=True)
        thumb = lib_dir / f"{cid}.jpg" if opts["quality"] != "audio" else None
        if thumb:
            try:
                await asyncio.to_thread(make_thumb, out, thumb, dur)
            except (OSError, subprocess.SubprocessError):
                thumb = None
        register(out, thumb, dur, replaced=replaced)
        base = {k: v for k, v in st.items() if k not in ("grew", "auto")}
        await asyncio.to_thread(write_json, meta, {**base, "done": out.name, **({"auto": True} if auto else {})})
        if not auto:
            part.unlink(missing_ok=True)  # lo recibido ya es el video final
            sysaudio.drop(d, cid)
        return 200, out.name

    async def sweep(self, folders, register_for, now: float | None = None) -> list[str]:
        """Termina las grabaciones abandonadas (sin partes por IDLE_S) y borra lo recibido de las que el
        servidor terminó hace más de KEEP_S. folders: las carpetas library/ de cada biblioteca;
        register_for(id, lib, título, calidad) da la función que la agrega a la biblioteca."""
        now = now or time.time()
        finished = []
        for lib_dir in folders:
            d = Path(lib_dir) / "captures"
            if not d.is_dir():
                continue
            for meta in d.glob("cap_*.json"):
                cid = meta.stem
                if not ID_RE.fullmatch(cid) or cid in self._finishing:
                    continue
                part = d / f"{cid}.webm.part"
                st = self._state(meta)
                age = now - (st.get("at") or meta.stat().st_mtime)
                if st.get("done") and not st.get("grew"):
                    if st.get("auto") and age > KEEP_S:
                        part.unlink(missing_ok=True)
                        sysaudio.drop(d, cid)
                        write_json(meta, {k: v for k, v in st.items() if k != "auto"})
                    continue
                if age < IDLE_S or not part.exists():
                    continue
                if not st.get("bytes"):  # nunca llegó nada: no hay video que armar
                    if age > KEEP_S:
                        meta.unlink(missing_ok=True)
                        part.unlink(missing_ok=True)
                        sysaudio.drop(d, cid)
                    continue
                q = st.get("opts") or {}
                opts = parse_opts(q)
                lib = q.get("lib") or None
                async with self._locks.setdefault(cid, asyncio.Lock()):
                    if self._state(meta) != st:
                        continue  # llegó una parte o la página la terminó mientras tanto
                    task = self._finishing[cid] = asyncio.create_task(self._convert(
                        d, part, meta, st, cid, opts, register_for(cid, lib, q.get("title") or "", opts["quality"]), auto=True))
                try:
                    code, _ = await asyncio.shield(task)
                finally:
                    self._finishing.pop(cid, None)
                if code == 200:
                    finished.append(cid)
                    print(f"[captura] {cid}: terminada por el servidor con {st.get('next', 0)} partes", flush=True)
        return finished

    async def watch(self, folders_of, register_for, every: float = 15):
        """sweep() cada `every` segundos mientras corre el servidor (lo que quedó de antes de un cierre se
        termina apenas pasa IDLE_S desde su última parte)."""
        while True:
            try:
                await self.sweep(folders_of(), register_for)
            except Exception as e:  # noqa: BLE001  una grabación rota no frena a las demás ni al servidor
                print(f"[captura] revisión: {e}", flush=True)
            await asyncio.sleep(every)


def _free(folder: Path) -> int:
    try:
        return shutil.disk_usage(folder).free
    except OSError:
        return 1 << 62  # sin poder medirlo, no se corta una grabación
