"""Respaldo del sonido del equipo mientras se graba la pantalla (Windows).

Al grabar una ventana o la pantalla completa, el navegador trae el sonido de todo el equipo, pero solo
el de la salida predeterminada de Windows (la captura «loopback» de ese dispositivo). Lo que suena en
otra salida no llega: una clase de Zoom con audífonos elegidos en Zoom (o como dispositivo de
comunicaciones), unos parlantes que se conectan a mitad, un dispositivo que se desconecta y deja la pista
de audio muerta. El video queda entero y sin sonido.

Por eso, mientras dura esa grabación, el servidor graba también la salida de **cada** dispositivo activo
(uno por archivo, con su hora de inicio) y revisa cada 2 s si aparece otro. Al armar el video
(vt/capture.py) se compara segundo a segundo: donde el audio del navegador está mudo y el respaldo tiene
sonido, se usa el respaldo. Una pestaña no lleva respaldo: trae solo su propio sonido y el respaldo
metería el de otras aplicaciones.

Cada dispositivo: WASAPI en modo loopback (Core Audio por ctypes, como vt/appmute.py) → los bytes tal
cual a ffmpeg, que los comprime en Opus (Ogg: si el servidor se cae, lo escrito sigue sirviendo). Sin
nada sonando, loopback no entrega paquetes: se rellena con silencio según el reloj para que el tiempo del
archivo siga al real.

<carpeta captures>/<id>.sys<n>.ogg    el sonido de un dispositivo
<carpeta captures>/<id>.sys<n>.json   {"start": hora de inicio (time.time()), "device": id, "rate": Hz}
"""

import ctypes
import json
import subprocess
import sys
import threading
import time
from ctypes import POINTER, byref, c_int64, c_uint, c_uint16, c_uint32, c_uint64, c_void_p, wintypes
from pathlib import Path

import numpy as np

from . import jsonio
from .appmute import (CLSCTX_ALL, CLSID_MMDeviceEnumerator, DEVICE_STATE_ACTIVE, E_RENDER, GUID,
                      IID_IMMDeviceEnumerator, _call, _release, _with_com)

AVAILABLE = sys.platform == "win32"
IID_IAudioClient = "1CB9AD4C-DBFA-4C32-B178-C2F568A703B2"
IID_IAudioCaptureClient = "C8ADBD64-E71E-48A0-A4DE-185C395CD317"
AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
AUDCLNT_BUFFERFLAGS_SILENT = 0x2
SCAN_S = 2.0          # cada cuánto se buscan dispositivos nuevos
GAP_S = 0.25          # sin paquetes por este tiempo: nada suena, se rellena con silencio
SOUND_DB = -50.0      # más fuerte que esto cuenta como «hay sonido» (para el aviso de la página)


class WAVEFORMATEX(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("wFormatTag", c_uint16), ("nChannels", c_uint16), ("nSamplesPerSec", c_uint32),
                ("nAvgBytesPerSec", c_uint32), ("nBlockAlign", c_uint16), ("wBitsPerSample", c_uint16),
                ("cbSize", c_uint16)]


class WAVEFORMATEXTENSIBLE(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("Format", WAVEFORMATEX), ("wValidBitsPerSample", c_uint16), ("dwChannelMask", c_uint32),
                ("SubFormat", GUID)]


def _sample_fmt(fmt_ptr) -> tuple[str, int, int, int] | None:
    """(formato de ffmpeg, canales, Hz, bytes por cuadro) del formato de mezcla, o None si no se conoce."""
    f = ctypes.cast(fmt_ptr, POINTER(WAVEFORMATEX)).contents
    tag = f.wFormatTag
    if tag == 0xFFFE and f.cbSize >= 22:
        tag = ctypes.cast(fmt_ptr, POINTER(WAVEFORMATEXTENSIBLE)).contents.SubFormat.Data1
    name = {(3, 32): "f32le", (1, 16): "s16le", (1, 32): "s32le", (1, 24): "s24le"}.get((tag, f.wBitsPerSample))
    if not name or not f.nChannels or not f.nSamplesPerSec:
        return None
    return name, f.nChannels, f.nSamplesPerSec, f.nBlockAlign


def _devices() -> list[str]:
    """Ids de las salidas de audio activas."""
    out: list[str] = []
    enum, coll = c_void_p(), c_void_p()
    try:
        ctypes.oledll.ole32.CoCreateInstance(byref(GUID(CLSID_MMDeviceEnumerator)), None, CLSCTX_ALL,
                                             byref(GUID(IID_IMMDeviceEnumerator)), byref(enum))
        _call(enum, 3, E_RENDER, DEVICE_STATE_ACTIVE, byref(coll), argtypes=(c_uint, wintypes.DWORD, POINTER(c_void_p)))
        n = c_uint()
        _call(coll, 3, byref(n), argtypes=(POINTER(c_uint),))
        for i in range(n.value):
            dev, pid = c_void_p(), wintypes.LPWSTR()
            try:
                _call(coll, 4, i, byref(dev), argtypes=(c_uint, POINTER(c_void_p)))
                _call(dev, 5, byref(pid), argtypes=(POINTER(wintypes.LPWSTR),))  # GetId
                out.append(pid.value)
            except OSError:
                pass
            finally:
                if pid:
                    ctypes.windll.ole32.CoTaskMemFree(pid)
                _release(dev)
    except OSError:
        pass
    finally:
        _release(coll)
        _release(enum)
    return out


class _Device(threading.Thread):
    """La salida de un dispositivo, a un archivo, hasta que se detiene la grabación o el dispositivo se va."""

    def __init__(self, rec: "Recorder", device: str, n: int):
        super().__init__(name=f"sysaudio-{n}", daemon=True)
        self.rec, self.device, self.n = rec, device, n
        self.loud_at = 0.0   # última vez que tuvo sonido (time.monotonic())
        self.error = ""

    def run(self):
        try:
            _with_com(self._capture)
        except Exception as e:  # noqa: BLE001  un dispositivo que falla no frena a los demás ni a la grabación
            self.error = str(e)[:200]

    def _capture(self):
        enum, dev, client, cap, fmt = c_void_p(), c_void_p(), c_void_p(), c_void_p(), c_void_p()
        proc = None
        try:
            ctypes.oledll.ole32.CoCreateInstance(byref(GUID(CLSID_MMDeviceEnumerator)), None, CLSCTX_ALL,
                                                 byref(GUID(IID_IMMDeviceEnumerator)), byref(enum))
            _call(enum, 5, self.device, byref(dev), argtypes=(wintypes.LPCWSTR, POINTER(c_void_p)))  # GetDevice
            _call(dev, 3, byref(GUID(IID_IAudioClient)), CLSCTX_ALL, None, byref(client),
                  argtypes=(POINTER(GUID), wintypes.DWORD, c_void_p, POINTER(c_void_p)))  # Activate
            _call(client, 8, byref(fmt), argtypes=(POINTER(c_void_p),))  # GetMixFormat
            sf = _sample_fmt(fmt)
            if not sf:
                raise OSError("formato de audio no compatible")
            name, channels, rate, block = sf
            _call(client, 3, 0, AUDCLNT_STREAMFLAGS_LOOPBACK, 2_000_000, 0, fmt, None,
                  argtypes=(c_uint, wintypes.DWORD, c_int64, c_int64, c_void_p, c_void_p))  # Initialize (200 ms)
            _call(client, 14, byref(GUID(IID_IAudioCaptureClient)), byref(cap),
                  argtypes=(POINTER(GUID), POINTER(c_void_p)))  # GetService
            base = self.rec.folder / f"{self.rec.cid}.sys{self.n}"
            proc = subprocess.Popen(
                ["ffmpeg", "-y", "-nostdin", "-loglevel", "error", "-f", name, "-ar", str(rate), "-ac", str(channels),
                 "-i", "-", "-ac", "2", "-c:a", "libopus", "-b:a", "96k", "-f", "ogg", str(base) + ".ogg"],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            _call(client, 10)  # Start
            start, t0 = time.time(), time.monotonic()
            Path(str(base) + ".json").write_text(json.dumps({"start": start, "device": self.device, "rate": rate}),
                                                 encoding="utf-8")
            written, last = 0, t0
            size, data, frames, flags = c_uint(), ctypes.POINTER(ctypes.c_ubyte)(), c_uint(), wintypes.DWORD()
            while not self.rec.stopped.is_set():
                _call(cap, 5, byref(size), argtypes=(POINTER(c_uint),))  # GetNextPacketSize
                while size.value:
                    _call(cap, 3, byref(data), byref(frames), byref(flags), None, None,
                          argtypes=(POINTER(POINTER(ctypes.c_ubyte)), POINTER(c_uint), POINTER(wintypes.DWORD),
                                    POINTER(c_uint64), POINTER(c_uint64)))  # GetBuffer
                    n = frames.value
                    if flags.value & AUDCLNT_BUFFERFLAGS_SILENT or not data:
                        chunk = bytes(n * block)
                    else:
                        chunk = ctypes.string_at(data, n * block)
                        if _loud(chunk, name):
                            self.loud_at = time.monotonic()
                    _call(cap, 4, n, argtypes=(c_uint,))  # ReleaseBuffer
                    proc.stdin.write(chunk)
                    written += n
                    last = time.monotonic()
                    _call(cap, 5, byref(size), argtypes=(POINTER(c_uint),))
                # nada suena: loopback calla y el archivo se quedaría atrás del reloj (100 ms de margen)
                now = time.monotonic()
                if now - last > GAP_S:
                    target = int((now - t0) * rate)
                    if target > written + rate // 10:
                        pad = target - written - rate // 10
                        proc.stdin.write(bytes(pad * block))
                        written += pad
                time.sleep(0.01)
            _call(client, 11)  # Stop
        finally:
            if proc:
                try:
                    proc.stdin.close()
                    proc.wait(timeout=30)
                except (OSError, subprocess.TimeoutExpired):
                    proc.kill()
            if fmt:
                ctypes.windll.ole32.CoTaskMemFree(fmt)
            for o in (cap, client, dev, enum):
                _release(o)


def _loud(chunk: bytes, name: str) -> bool:
    """¿Este paquete tiene sonido (más que SOUND_DB)? Una muestra cada 64, para no gastar CPU."""
    dt = {"f32le": np.float32, "s16le": np.int16, "s32le": np.int32}.get(name)
    if dt is None:
        return True
    a = np.frombuffer(chunk, dtype=dt)[::64].astype(np.float32)
    if not a.size:
        return False
    if dt is not np.float32:
        a /= float(np.iinfo(dt).max)
    return float(np.sqrt(np.mean(a * a))) > 10 ** (SOUND_DB / 20)


class Recorder:
    """El respaldo de una grabación: un hilo que busca salidas y uno por cada salida."""

    def __init__(self, folder: Path, cid: str):
        self.folder, self.cid = folder, cid
        folder.mkdir(parents=True, exist_ok=True)
        self.stopped = threading.Event()
        self.devices: dict[str, _Device] = {}
        # numeración de los archivos: sigue la de un respaldo anterior de la misma grabación (el servidor se
        # reinició y la página lo pidió de nuevo)
        nums = [int(f.name[len(cid) + 4:].split(".")[0]) for f in folder.glob(f"{cid}.sys*.*")
                if f.name[len(cid) + 4:].split(".")[0].isdigit()]
        self._n = max(nums, default=-1) + 1
        self._scan = threading.Thread(target=self._loop, name="sysaudio-scan", daemon=True)

    def start(self):
        self._scan.start()

    def _loop(self):
        while not self.stopped.is_set():
            for dev in _with_com(_devices):
                cur = self.devices.get(dev)
                if cur is None or not cur.is_alive():  # nuevo, o volvió tras desconectarse: otro archivo
                    t = self.devices[dev] = _Device(self, dev, self._n)
                    self._n += 1
                    t.start()
            self.stopped.wait(SCAN_S)

    def stop(self):
        self.stopped.set()
        for t in list(self.devices.values()):
            t.join(timeout=35)

    def sound(self, within: float = 5.0) -> bool:
        """¿Alguna salida tuvo sonido en los últimos `within` segundos?"""
        now = time.monotonic()
        return any(now - d.loud_at < within for d in self.devices.values() if d.loud_at)


class SysAudio:
    """Los respaldos en curso (uno por grabación) y quién pidió cada uno (la pestaña que graba)."""

    def __init__(self, folder_of):
        self.folder_of = folder_of  # (id, biblioteca) → carpeta captures/ de esa grabación
        self._recs: dict[str, tuple[Recorder, object]] = {}
        self._lock = threading.Lock()

    def start(self, cid: str, lib: str | None, owner) -> bool:
        if not AVAILABLE:
            return False
        with self._lock:
            if cid in self._recs:
                self._recs[cid] = (self._recs[cid][0], owner)
                return True
            rec = Recorder(self.folder_of(cid, lib), cid)
            self._recs[cid] = (rec, owner)
        rec.start()
        return True

    def stop(self, cid: str | None = None, owner=None) -> int:
        """Detiene el respaldo de `cid`, o todos los de `owner` (la pestaña se cerró)."""
        with self._lock:
            ids = [k for k, (_, o) in self._recs.items() if (cid is None or k == cid) and (owner is None or o is owner)]
            recs = [self._recs.pop(k)[0] for k in ids]
        for r in recs:
            r.stop()
        return len(recs)

    def sound(self, cid: str) -> bool | None:
        rec = self._recs.get(cid)
        return rec[0].sound() if rec else None

    def recording(self, cid: str) -> bool:
        return cid in self._recs


def files(folder: Path, cid: str) -> list[tuple[Path, float]]:
    """(archivo, hora de inicio) de cada respaldo de una grabación, con algo grabado."""
    out = []
    for meta in sorted(folder.glob(f"{cid}.sys*.json")):
        ogg = meta.with_suffix(".ogg")
        try:
            start = float(jsonio.parse(meta.read_text(encoding="utf-8"))["start"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if ogg.exists() and ogg.stat().st_size > 0:
            out.append((ogg, start))
    return out


def drop(folder: Path, cid: str):
    for f in list(folder.glob(f"{cid}.sys*.ogg")) + list(folder.glob(f"{cid}.sys*.json")):
        f.unlink(missing_ok=True)
