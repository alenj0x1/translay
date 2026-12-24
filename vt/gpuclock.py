"""La tarjeta NVIDIA a su velocidad mientras trabaja la pasada final (el modelo del agente y la voz).

El driver elige el reloj según la carga que ve, y las tandas cortas de llama-server por Vulkan no le parecen carga:
una RTX 4060 leía y escribía a ~1.600 MHz pudiendo ir a ~2.700, y nvidia-smi daba «en reposo» como motivo
(tools/lab/revise_speed.py). `with hold():` abre un dispositivo D3D11 mínimo en la tarjeta y pide lo mismo que los
juegos con baja latencia (NvAPI_D3D_SetSleepMode con lowLatencyBoost): no bajar el reloj mientras exista. No guarda nada
en la configuración del driver y termina LINGER_S después del último bloque (la voz se pide frase por frase, y abrirlo
cuesta 0,4 s), o solo si la app se cierra.

Solo Windows con NVIDIA; en cualquier otro equipo, o si algo falla, no hace nada: el trabajo sigue a la velocidad que
elija el driver.
"""

from __future__ import annotations

import ctypes
import sys
import threading
from contextlib import contextmanager

NVIDIA = 0x10DE
_INITIALIZE, _SET_SLEEP_MODE = 0x0150E828, 0xAC1CA9E0  # nvapi_interface.h
_SYSTEM32 = 0x00000800  # LOAD_LIBRARY_SEARCH_SYSTEM32: nunca una copia que esté junto a la app


class _SleepMode(ctypes.Structure):  # NV_SET_SLEEP_MODE_PARAMS_V1 (nvapi.h)
    _fields_ = [("version", ctypes.c_uint32), ("low_latency", ctypes.c_uint8), ("boost", ctypes.c_uint8),
                ("interval_us", ctypes.c_uint32), ("markers", ctypes.c_uint8), ("reserved", ctypes.c_uint8 * 31)]


class _AdapterDesc(ctypes.Structure):  # DXGI_ADAPTER_DESC1
    _fields_ = [("name", ctypes.c_wchar * 128), ("vendor", ctypes.c_uint), ("device", ctypes.c_uint),
                ("subsys", ctypes.c_uint), ("revision", ctypes.c_uint), ("vram", ctypes.c_size_t),
                ("ram", ctypes.c_size_t), ("shared", ctypes.c_size_t), ("luid", ctypes.c_int64), ("flags", ctypes.c_uint)]


def _call(obj, index: int, *args, types=(), res=ctypes.c_long):
    """Un método de un objeto COM por su lugar en la tabla."""
    table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(res, ctypes.c_void_p, *types)(table[index])(obj, *args)


def _release(obj):
    if obj:
        _call(obj, 2, res=ctypes.c_ulong)


def _nvidia_adapter():
    dxgi = ctypes.WinDLL("dxgi.dll", winmode=_SYSTEM32)
    iid = (ctypes.c_ubyte * 16).from_buffer_copy(  # IID_IDXGIFactory1
        bytes.fromhex("78ae0a776ff2ba4da829253c83d1b387"))
    factory = ctypes.c_void_p()
    if dxgi.CreateDXGIFactory1(iid, ctypes.byref(factory)) < 0:
        return None
    try:
        for i in range(16):
            adapter = ctypes.c_void_p()
            if _call(factory, 12, i, ctypes.byref(adapter), types=(ctypes.c_uint, ctypes.c_void_p)) < 0:  # EnumAdapters1
                return None
            desc = _AdapterDesc()
            ok = _call(adapter, 10, ctypes.byref(desc), types=(ctypes.c_void_p,)) >= 0  # GetDesc1
            if ok and desc.vendor == NVIDIA and not desc.flags & 2:  # 2: por software
                return adapter
            _release(adapter)
    finally:
        _release(factory)
    return None


class _Boost:
    """El pedido vivo: un dispositivo D3D11 en la tarjeta NVIDIA con lowLatencyBoost."""

    def __init__(self):
        self.device = None
        nvapi = ctypes.CDLL("nvapi64.dll", winmode=_SYSTEM32)  # OSError sin driver de NVIDIA
        query = nvapi.nvapi_QueryInterface
        query.restype, query.argtypes = ctypes.c_void_p, [ctypes.c_uint]
        init, set_mode = query(_INITIALIZE), query(_SET_SLEEP_MODE)
        if not init or not set_mode or ctypes.CFUNCTYPE(ctypes.c_int)(init)() != 0:
            raise OSError("NVAPI no disponible")
        self._set = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)(set_mode)
        adapter = _nvidia_adapter()
        if not adapter:
            raise OSError("sin tarjeta NVIDIA")
        try:
            create = ctypes.WinDLL("d3d11.dll", winmode=_SYSTEM32).D3D11CreateDevice
            create.restype = ctypes.c_long
            create.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p,
                               ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
            device = ctypes.c_void_p()
            if create(adapter, 0, None, 0, None, 0, 7, ctypes.byref(device), None, None) < 0:
                raise OSError("sin dispositivo D3D11")
        finally:
            _release(adapter)
        self.device = device
        if not self._request(True):
            self.close()
            raise OSError("el driver rechazó el pedido")

    def _request(self, on: bool) -> bool:
        p = _SleepMode(version=ctypes.sizeof(_SleepMode) | 1 << 16, boost=int(on))
        return self._set(self.device, ctypes.byref(p)) == 0

    def close(self):
        if self.device:
            self._request(False)
            _release(self.device)
            self.device = None


LINGER_S = 2.0
_lock = threading.Lock()
_holders = 0
_boost: _Boost | None = None
_timer: threading.Timer | None = None
_unavailable = False  # este equipo no puede (sin NVIDIA, otro sistema): no se vuelve a intentar


def _expire():
    """Suelta el pedido si nadie lo está usando."""
    global _boost
    with _lock:
        if _holders or not _boost:
            return
        done, _boost = _boost, None
        try:
            done.close()
        except Exception:  # noqa: BLE001
            pass


@contextmanager
def hold():
    """La tarjeta no baja su reloj durante el bloque. Varios a la vez, o seguidos, comparten el mismo pedido."""
    global _holders, _boost, _unavailable, _timer
    with _lock:
        _holders += 1
        if _timer:
            _timer.cancel()
            _timer = None
        if _boost is None and not _unavailable:
            try:
                if sys.platform != "win32":
                    raise OSError("solo Windows")
                _boost = _Boost()
            except Exception:  # noqa: BLE001 — es una mejora de velocidad: sin ella todo sigue igual
                _unavailable = True
    try:
        yield
    finally:
        with _lock:
            _holders -= 1
            if not _holders and _boost:
                _timer = threading.Timer(LINGER_S, _expire)
                _timer.daemon = True
                _timer.start()
