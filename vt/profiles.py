"""Performance profiles: which models and parameters Translay uses depending on the hardware.

The numbers come from the labs (tools/lab, data/labs/matriz-2-ruido): the same pipeline
as the queue, with real limits on VRAM, RAM and CPU, on 8, 6, 4 and 2 GB GPUs and without a GPU.
«speed» is how many seconds of video are processed per second of wall clock: above 1×
it can be watched live (with the voice in sync, if the profile has voice).

«mt» is the translator tier («big» or «base»): the model of each source language comes
from `vt/translate.py` (ROUTES).

  recommend(hw, limits)        the best profile that runs well on that hardware
  evaluate(hw, limits, level)  each profile with its status, speed, wait and times (level: chosen use of the card)
  effective(hw, limits)        the hardware left with the limits the person set
"""

import sys

from . import i18n

PROFILES = {
    "quality": {
        "name": "Maximum quality", "voice": True,
        "desc": "Large recognition in fp16 and cloned voice with 16 steps.",
        "asr": "large-v3-turbo", "asr_ct": "float16", "beam": 5, "mt": "big", "mt_ct": None, "steps": 16,
    },
    "balanced": {
        "name": "Balanced", "voice": True,
        "desc": "The same recognition in int8 and cloned voice with 8 steps: half the memory and time.",
        "asr": "large-v3-turbo", "asr_ct": "int8_float16", "beam": 5, "mt": "big", "mt_ct": "int8_float16",
        "steps": 8,
    },
    "light": {
        "name": "Light", "voice": True,
        "desc": "Small recognition and base translator, with an 8-step cloned voice. Somewhat less accurate with "
                "noise.",
        "asr": "small", "asr_ct": "int8_float16", "beam": 3, "mt": "base", "mt_ct": "int8", "steps": 8,
    },
    "subtitles": {
        "name": "Subtitles only", "voice": False,
        "desc": "Large recognition and translation, without dubbed voice.",
        "asr": "large-v3-turbo", "asr_ct": "int8_float16", "beam": 5, "mt": "big", "mt_ct": "int8_float16",
        "steps": 0,
    },
    "light-subtitles": {
        "name": "Light subtitles", "voice": False,
        "desc": "Small recognition and base translator, without voice. Works even without a GPU.",
        "asr": "small", "asr_ct": "int8", "beam": 3, "mt": "base", "mt_ct": "int8", "steps": 0,
    },
}
ORDER = list(PROFILES)  # from most to least demanding

# measured speed (× real time) by the card's VRAM (GB); 0 = no GPU (8 threads)
SPEED = {
    "quality":      {8: 2.19, 6: 0.94, 4: 0.54, 2: 0.25, 0: 0.02},
    "balanced":  {8: 2.69, 6: 2.45, 4: 0.89, 2: 0.46, 0: 0.03},
    "light":       {8: 2.45, 6: 2.33, 4: 1.30, 2: 0.47, 0: 0.04},
    "subtitles":        {8: 7.33, 6: 7.16, 4: 7.19, 2: 3.42, 0: 0.34},
    "light-subtitles": {8: 6.73, 6: 6.17, 4: 6.13, 2: 5.17, 0: 1.16},
}
# wait before playing so the voice doesn't fall behind (s), with the speed above
WAIT = {
    "quality":      {8: 4.3, 6: 24.4, 4: 67.4, 2: 211.6},
    "balanced":  {8: 3.5, 6: 2.3, 4: 16.8, 2: 83.6},
    "light":       {8: 2.0, 6: 3.7, 4: 2.2, 2: 79.9},
    "subtitles":        {8: 0.7, 6: 0.7, 4: 0.7, 2: 0.9},
    "light-subtitles": {8: 0.7, 6: 0.7, 4: 0.8, 2: 0.9},
}
# measured memory: Translay's peak VRAM (MB) and committed RAM (MB)
VRAM_MB = {"quality": 4600, "balanced": 3500, "light": 3300, "subtitles": 1950, "light-subtitles": 650}
RAM_MB = {"quality": 12200, "balanced": 10950, "light": 10700, "subtitles": 3550, "light-subtitles": 2250}
RAM_CPU_MB = {"subtitles": 4980, "light-subtitles": 3780}
LOAD_S = {"quality": 25, "balanced": 20, "light": 17, "subtitles": 6, "light-subtitles": 3}

# Card use (vt/gpuclock.py · LEVELS): speed relative to maximum, which is the SPEED one; how much of the card is
# used (occupancy × clock, %) and usual and highest °C. Measured with the real queue
# on an RTX 4060 (tools/lab/queue_speed.py).
GPU_LEVELS = {1: {"speed": 0.28, "load": 28, "temp": 49, "peak": 60}, 2: {"speed": 0.6, "load": 49, "temp": 55, "peak": 61},
              3: {"speed": 0.79, "load": 62, "temp": 58, "peak": 67}, 4: {"speed": 0.91, "load": 72, "temp": 63, "peak": 68},
              5: {"speed": 1.0, "load": 78, "temp": 66, "peak": 72}}


def gpu_level(hw: dict, value: int | None) -> int | None:
    """The chosen use of the card, or None where it can't be changed (vt/gpuclock.py)."""
    g = hw.get("gpu")
    return value if g and not g.get("unified") and sys.platform == "win32" else None


def live_rate(level: int | None) -> float:
    """What share of the SPEED speed is left for the video being watched. The minimum only pauses in the queue
    (Resources.run_queued): when watching a video it runs like low."""
    return GPU_LEVELS[max(level, 2)]["speed"] if level else 1.0


STATES = {
    "good": "Runs well",
    "limit": "At the limit",
    "strained": "Strained",
    "very-strained": "Very strained",
}


def effective(hw: dict, limits: dict | None = None) -> dict:
    """VRAM (MB), RAM (MB) and threads Translay can use: the hardware, trimmed by the limits."""
    limits = limits or {}
    g = hw.get("gpu")
    vram = (g.get("vram_total_mb") or 0) if g else 0  # «[N/A]» on some GPUs: as without known VRAM
    if limits.get("vram_mb"):
        vram = min(vram, limits["vram_mb"]) if vram else 0
    r = hw.get("ram") or {}
    ram = r.get("limit_mb") or r.get("total_mb") or 0
    if limits.get("ram_mb"):
        ram = min(ram, limits["ram_mb"]) if ram else limits["ram_mb"]
    c = hw.get("cpu") or {}
    threads = c.get("usable_threads") or c.get("threads") or 1
    if limits.get("threads"):
        threads = min(threads, limits["threads"])
    return {"gpu": bool(g) and vram > 0, "vram_mb": vram, "ram_mb": ram, "threads": threads}


def _interp(table: dict, gb: float) -> float:
    """Measured value for a given VRAM (interpolates between the labs; more than 8 GB = like 8)."""
    pts = sorted((k, v) for k, v in table.items() if k > 0)
    if gb >= pts[-1][0]:
        return pts[-1][1]
    if gb <= pts[0][0]:
        return pts[0][1] * max(0.2, gb / pts[0][0])  # less than 2 GB: even worse
    for (a, va), (b, vb) in zip(pts, pts[1:]):
        if a <= gb <= b:
            return va + (vb - va) * (gb - a) / (b - a)
    return pts[-1][1]


def estimate(profile: str, eff: dict, level: int | None = None) -> dict:
    """Speed, wait to watch live and status of a profile on that hardware.

    «speed» and «minutes_per_10» are with the card at maximum; «live_speed» and what comes from it (live, wait and
    status), with the chosen use."""
    p = PROFILES[profile]
    notes = []
    rate = live_rate(level) if eff["gpu"] else 1.0
    if eff["gpu"]:
        gb = eff["vram_mb"] / 1024
        speed = _interp(SPEED[profile], gb)
        wait = _interp(WAIT[profile], gb) / rate
        if gb < VRAM_MB[profile] / 1024 + 1.0:  # + ~1 GB for the desktop
            notes.append(i18n.t("It doesn't fully fit in VRAM. The driver uses shared memory and some sentences "
                                "take much longer."))
    else:
        # without a GPU: measured with 8 threads; with fewer, proportionally slower (4 threads ≈ 0.85×)
        speed = SPEED[profile][0] * min(1.0, 0.7 + 0.3 * eff["threads"] / 8)
        wait = 8.0
        if p["voice"]:
            notes.append(i18n.t("Without a GPU, the cloned voice takes tens of minutes per minute of video."))
    ram_need = (RAM_CPU_MB.get(profile) if not eff["gpu"] else None) or RAM_MB[profile]
    # the 4 and 2 GB labs already ran with 8 GB of RAM (the voice commits ~11 GB and it worked):
    # penalized only with quite a bit less RAM than that
    ram_short = bool(eff["ram_mb"]) and ram_need > eff["ram_mb"] * 1.6
    if ram_short:
        notes.append(i18n.t("Needs ~{need} GB of RAM and Translay has {have} GB: Windows will use the disk and "
                            "everything will be slower.",
                            need=round(ram_need / 1024), have=round(eff["ram_mb"] / 1024)))
        speed *= 0.8
    live = speed * rate
    state = "good" if live >= 1.5 else "limit" if live >= 1.0 else "strained" if live >= 0.5 else "very-strained"
    if ram_short and state == "good":
        state = "limit"
    return {"id": profile, "name": i18n.t(p["name"]), "desc": i18n.t(p["desc"]), "voice": p["voice"], "speed": round(speed, 2),
            "live_speed": round(live, 2), "live": live >= 1.0, "wait_s": round(wait, 1) if live >= 1.0 else None,
            "state": state, "state_label": i18n.t(STATES[state]), "notes": notes,
            "minutes_per_10": round(10 / speed + LOAD_S[profile] / 60, 1) if speed else None,
            "vram_mb": VRAM_MB[profile] if eff["gpu"] else 0, "ram_mb": ram_need}


def evaluate(hw: dict, limits: dict | None = None, level: int | None = None) -> list[dict]:
    eff = effective(hw, limits)
    return [estimate(k, eff, level) for k in ORDER]


def recommend(hw: dict, limits: dict | None = None, level: int | None = None) -> str:
    """The most complete profile that can be watched live (runs well or at the limit); if none, light subtitles.

    The automatic one (`resolve`) doesn't look at the chosen use of the card: lowering it doesn't change models or
    remove the voice."""
    for r in evaluate(hw, limits, level):
        if r["state"] in ("good", "limit"):
            return r["id"]
    return "light-subtitles"


def resolve(choice: str, hw: dict, limits: dict | None = None) -> str:
    """The profile that is used: the chosen one, or the recommended one if it is «auto»."""
    return choice if choice in PROFILES else recommend(hw, limits)
