"""La tarjeta NVIDIA a su velocidad mientras trabaja: reconocer, traducir y la voz (Resources.clock) y el modelo del agente.

El driver elige el reloj según la carga que ve, y las tandas cortas de llama-server por Vulkan no le parecen carga:
una RTX 4060 leía y escribía a ~1.600 MHz pudiendo ir a ~2.700, y nvidia-smi daba «en reposo» como motivo
(tools/lab/revise_speed.py). `with hold():` abre un dispositivo D3D11 mínimo en la tarjeta y pide lo mismo que los
juegos con baja latencia (NvAPI_D3D_SetSleepMode con lowLatencyBoost): no bajar el reloj mientras exista. No guarda nada
en la configuración del driver y termina LINGER_S después del último bloque (la voz se pide frase por frase, y abrirlo
cuesta 0,4 s), o solo si la app se cierra.

A más reloj, más calor: Ajustes › Rendimiento › Uso de la tarjeta gráfica lo decide (LEVELS, `set_level`). Con un tope
de temperatura, se suelta al llegar a él y se vuelve a pedir COOL_BY grados más abajo; si no se puede leer la
temperatura, no se pide.

Solo Windows con NVIDIA; en cualquier otro equipo, o si algo falla, no hace nada: el trabajo sigue a la velocidad que
elija el driver.
"""

from __future__ import annotations

import ctypes
import sys
import threading
import time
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
        try:
            if not self.renew():
                raise OSError("el driver rechazó el pedido")
        except BaseException:
            self.close()
            raise

    def _request(self, on: bool, device=None) -> bool:
        p = _SleepMode(version=ctypes.sizeof(_SleepMode) | 1 << 16, boost=int(on))
        return self._set(device or self.device, ctypes.byref(p)) == 0

    def renew(self) -> bool:
        return self._request(True)

    def close(self):
        device, self.device = self.device, None
        if device:
            try:
                self._request(False, device)
            finally:
                _release(device)


def _thermometer():
    """Una función que da los °C de la tarjeta NVIDIA más caliente, por NVML (el mismo dato de nvidia-smi, sin un proceso)."""
    nvml = ctypes.CDLL("nvml.dll", winmode=_SYSTEM32)
    count = ctypes.c_uint()
    if nvml.nvmlInit_v2() or nvml.nvmlDeviceGetCount_v2(ctypes.byref(count)):
        raise OSError("NVML no disponible")
    cards = []
    for i in range(count.value):
        card = ctypes.c_void_p()
        if nvml.nvmlDeviceGetHandleByIndex_v2(i, ctypes.byref(card)) == 0:
            cards.append(card)

    def read() -> int | None:
        got, temps = ctypes.c_uint(), []
        for card in cards:
            if nvml.nvmlDeviceGetTemperature(card, 0, ctypes.byref(got)) == 0:
                temps.append(got.value)
        return max(temps, default=None)
    return read


# nivel: (tope en °C para pedir el reloj: 0 nunca, None sin tope; descanso de la cola por segundo trabajado)
LEVELS = {1: (0, 1.0), 2: (0, 0.0), 3: (60, 0.0), 4: (65, 0.0), 5: (None, 0.0)}
DEFAULT = 3
COOL_BY = 3
CHECK_S = 1.0  # cada cuánto se mira la temperatura
LINGER_S = 2.0
RENEW_S = 30.0  # cada cuánto se repite el pedido: si el driver se reinició, el anterior ya no existe
RETRY_S = 600.0  # y cuánto se espera para volver a intentar después de un fallo
_cond = threading.Condition()
_holders = 0
_thread: threading.Thread | None = None
_level = DEFAULT
_read = None  # el termómetro, abierto la primera vez que hace falta


def set_level(level: int):
    """Cuánto se le pide a la tarjeta (LEVELS). Rige enseguida, también a mitad de un trabajo."""
    global _level
    with _cond:
        _level = level if level in LEVELS else DEFAULT
        _cond.notify_all()


def rest() -> float:
    """Segundos de descanso por cada segundo que la cola usa la tarjeta (Resources.rest)."""
    return LEVELS[_level][1]


def _temperature() -> int | None:
    global _read
    try:
        if _read is None:
            _read = _thermometer()
        return _read()
    except Exception as e:  # noqa: BLE001
        if _read is None:
            print(f"[reloj] sin la temperatura de la tarjeta: {type(e).__name__} {e}", flush=True)
            _read = lambda: None  # noqa: E731
        return None


def _allowed(hot: bool = False) -> bool:
    """¿Se puede pedir el reloj ahora? `hot`: se acaba de soltar por calor y tiene que enfriarse COOL_BY grados."""
    top = LEVELS[_level][0]
    if not top:
        return top is None
    now = _temperature()
    return now is not None and now < top - (COOL_BY if hot else 0)


def _open():
    """El pedido nuevo, o None si no se pudo (queda en el registro)."""
    try:
        return _Boost()
    except Exception as e:  # noqa: BLE001 — es una mejora de velocidad: sin ella todo sigue igual
        print(f"[reloj] el driver decide la velocidad de la tarjeta: {type(e).__name__} {e}", flush=True)
        return None


def _close(boost):
    try:
        boost.close()
    except Exception as e:  # noqa: BLE001
        print(f"[reloj] al soltarlo: {type(e).__name__} {e}", flush=True)


def _alive(boost) -> bool:
    try:
        return boost.renew()
    except Exception:  # noqa: BLE001
        return False


def _run():
    """Único hilo que habla con el driver: si el driver se cuelga, se detiene él y no el trabajo que pidió el reloj."""
    hot = False  # se soltó por calor: no se pide otra vez hasta que se enfríe
    while True:
        with _cond:
            _cond.wait_for(lambda: _holders and LEVELS[_level][0] != 0)
        if not _allowed(hot):
            hot = True
            time.sleep(CHECK_S)
            continue
        hot = False
        boost = _open()
        if boost is None:
            time.sleep(RETRY_S)
            continue
        renewed = time.monotonic()
        while True:
            with _cond:
                if not _holders and not _cond.wait_for(lambda: _holders, LINGER_S):
                    break  # nadie lo usa hace LINGER_S
                level = _level
                _cond.wait_for(lambda: not _holders or _level != level, CHECK_S)
            if not _allowed():
                hot = _level == level
                break
            if time.monotonic() - renewed >= RENEW_S:
                renewed = time.monotonic()
                if not _alive(boost):
                    break
        _close(boost)


@contextmanager
def hold():
    """La tarjeta no baja su reloj durante el bloque. Varios a la vez, o seguidos, comparten el mismo pedido. Nunca espera
    al driver: el trabajo empieza enseguida y el reloj sube en cuanto responde."""
    global _holders, _thread
    with _cond:
        _holders += 1
        if _thread is None and sys.platform == "win32":
            t = threading.Thread(target=_run, name="reloj", daemon=True)
            try:
                t.start()
                _thread = t
            except RuntimeError as e:  # el sistema no da más hilos: el trabajo sigue sin el reloj, y se intenta la próxima
                print(f"[reloj] {e}", flush=True)
        _cond.notify_all()
    try:
        yield
    finally:
        with _cond:
            _holders -= 1
            _cond.notify_all()
