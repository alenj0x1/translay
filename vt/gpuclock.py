"""The NVIDIA card at its speed while it works: recognizing, translating and voice (Resources.clock) and the agent's model.

The driver picks the clock from the load it sees, and llama-server's short batches over Vulkan don't look like load:
an RTX 4060 read and wrote at ~1,600 MHz when it could go at ~2,700, and nvidia-smi gave «idle» as the reason
(tools/lab/revise_speed.py). `with hold():` opens a minimal D3D11 device on the card and asks for the same as
low-latency games do (NvAPI_D3D_SetSleepMode with lowLatencyBoost): don't lower the clock while it exists. It saves
nothing in the driver configuration and ends LINGER_S after the last block (the voice is requested sentence by
sentence, and opening it costs 0.4 s), or on its own if the app closes.

More clock, more heat: Settings › Performance › Graphics card use decides it (LEVELS, `set_level`). With a temperature
cap, it is released on reaching it and requested again COOL_BY degrees below; if the temperature can't be read, it
is not requested.

Only Windows with NVIDIA; on any other computer, or if something fails, it does nothing: the work continues at the
speed the driver chooses.
"""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from contextlib import contextmanager

NVIDIA = 0x10DE
_INITIALIZE, _SET_SLEEP_MODE = 0x0150E828, 0xAC1CA9E0  # nvapi_interface.h
_SYSTEM32 = 0x00000800  # LOAD_LIBRARY_SEARCH_SYSTEM32: never a copy sitting next to the app


class _SleepMode(ctypes.Structure):  # NV_SET_SLEEP_MODE_PARAMS_V1 (nvapi.h)
    _fields_ = [("version", ctypes.c_uint32), ("low_latency", ctypes.c_uint8), ("boost", ctypes.c_uint8),
                ("interval_us", ctypes.c_uint32), ("markers", ctypes.c_uint8), ("reserved", ctypes.c_uint8 * 31)]


class _AdapterDesc(ctypes.Structure):  # DXGI_ADAPTER_DESC1
    _fields_ = [("name", ctypes.c_wchar * 128), ("vendor", ctypes.c_uint), ("device", ctypes.c_uint),
                ("subsys", ctypes.c_uint), ("revision", ctypes.c_uint), ("vram", ctypes.c_size_t),
                ("ram", ctypes.c_size_t), ("shared", ctypes.c_size_t), ("luid", ctypes.c_int64), ("flags", ctypes.c_uint)]


def _call(obj, index: int, *args, types=(), res=ctypes.c_long):
    """A method of a COM object by its slot in the table."""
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
            if ok and desc.vendor == NVIDIA and not desc.flags & 2:  # 2: software
                return adapter
            _release(adapter)
    finally:
        _release(factory)
    return None


class _Boost:
    """The live request: a D3D11 device on the NVIDIA card with lowLatencyBoost."""

    def __init__(self):
        self.device = None
        nvapi = ctypes.CDLL("nvapi64.dll", winmode=_SYSTEM32)  # OSError without an NVIDIA driver
        query = nvapi.nvapi_QueryInterface
        query.restype, query.argtypes = ctypes.c_void_p, [ctypes.c_uint]
        init, set_mode = query(_INITIALIZE), query(_SET_SLEEP_MODE)
        if not init or not set_mode or ctypes.CFUNCTYPE(ctypes.c_int)(init)() != 0:
            raise OSError("NVAPI is not available")
        self._set = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)(set_mode)
        adapter = _nvidia_adapter()
        if not adapter:
            raise OSError("no NVIDIA card")
        try:
            create = ctypes.WinDLL("d3d11.dll", winmode=_SYSTEM32).D3D11CreateDevice
            create.restype = ctypes.c_long
            create.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p,
                               ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
            device = ctypes.c_void_p()
            if create(adapter, 0, None, 0, None, 0, 7, ctypes.byref(device), None, None) < 0:
                raise OSError("no D3D11 device")
        finally:
            _release(adapter)
        self.device = device
        try:
            if not self.renew():
                raise OSError("the driver rejected the request")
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
    """A function that gives the °C of the hottest NVIDIA card, via NVML (the same data as nvidia-smi, without a process)."""
    nvml = ctypes.CDLL("nvml.dll", winmode=_SYSTEM32)
    count = ctypes.c_uint()
    if nvml.nvmlInit_v2() or nvml.nvmlDeviceGetCount_v2(ctypes.byref(count)):
        raise OSError("NVML is not available")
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


# level: (cap in °C to request the clock: 0 never, None no cap; queue rest per second worked)
LEVELS = {1: (0, 1.0), 2: (0, 0.0), 3: (60, 0.0), 4: (65, 0.0), 5: (None, 0.0)}
DEFAULT = 3
COOL_BY = 3
CHECK_S = 1.0  # how often the temperature is checked
LINGER_S = 2.0
RENEW_S = 30.0  # how often the request is repeated: if the driver restarted, the previous one no longer exists
RETRY_S = 600.0  # and how long to wait before trying again after a failure
_cond = threading.Condition()
_holders = 0
_thread: threading.Thread | None = None
_level = DEFAULT
_read = None  # the thermometer, opened the first time it is needed


def set_level(level: int):
    """How much is asked of the card (LEVELS). Takes effect right away, even in the middle of a job."""
    global _level
    with _cond:
        _level = level if level in LEVELS else DEFAULT
        _cond.notify_all()


def rest() -> float:
    """Seconds of rest for each second the queue uses the card (Resources.rest)."""
    return LEVELS[_level][1]


def _temperature() -> int | None:
    global _read
    try:
        if _read is None:
            _read = _thermometer()
        return _read()
    except Exception as e:  # noqa: BLE001
        if _read is None:
            print(f"[clock] no card temperature: {type(e).__name__} {e}", flush=True)
            _read = lambda: None  # noqa: E731
        return None


def _allowed(hot: bool = False) -> bool:
    """Can the clock be requested now? `hot`: it was just released due to heat and has to cool COOL_BY degrees."""
    top = LEVELS[_level][0]
    if not top:
        return top is None
    now = _temperature()
    return now is not None and now < top - (COOL_BY if hot else 0)


def _open():
    """The new request, or None if it couldn't be done (it goes to the log)."""
    try:
        return _Boost()
    except Exception as e:  # noqa: BLE001 — it's a speed improvement: without it everything works the same
        print(f"[clock] the driver decides the card's speed: {type(e).__name__} {e}", flush=True)
        return None


def _close(boost):
    try:
        boost.close()
    except Exception as e:  # noqa: BLE001
        print(f"[clock] on release: {type(e).__name__} {e}", flush=True)


def _alive(boost) -> bool:
    try:
        return boost.renew()
    except Exception:  # noqa: BLE001
        return False


def _run():
    """The only thread that talks to the driver: if the driver hangs, it stops and not the job that asked for the clock."""
    hot = False  # released due to heat: not requested again until it cools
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
                    break  # nobody has used it for LINGER_S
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
    """The card doesn't lower its clock during the block. Several at once, or in a row, share the same request. It never
    waits for the driver: the work starts right away and the clock rises as soon as it responds."""
    global _holders, _thread
    with _cond:
        _holders += 1
        if _thread is None and sys.platform == "win32":
            t = threading.Thread(target=_run, name="clock", daemon=True)
            try:
                t.start()
                _thread = t
            except RuntimeError as e:  # the system gives no more threads: the work continues without the clock, and the next one tries
                print(f"[clock] {e}", flush=True)
        _cond.notify_all()
    try:
        yield
    finally:
        with _cond:
            _holders -= 1
            _cond.notify_all()
