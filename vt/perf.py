"""Performance: the computer, the profile, the limits and how it is going right now.

Settings → Performance (web/js/perf.js) requests `perf_get` and changes with `perf_set`.
The profile (vt/profiles.py) decides the models at startup: changing it requires restarting the
server (`server_restart`); the RAM and CPU limits are applied right away (vt/limits.py).

Alerts (what explains why something is slow):
  · the computer isn't enough for the chosen profile (forced / heavily forced), or would be with more card use
  · a limit too low, or lower than what the profile asks for
  · right now: voice sentences that take much longer than normal (the GPU spills into
    shared memory), little free RAM in the system, the GPU used by another program
"""

import os
import statistics
import subprocess
import sys
import threading
import time

from . import gpuclock, hardware, i18n, langs, limits, profiles

KEYS = {"perf_profile": "profile", "limit_vram_mb": "vram_mb", "limit_ram_mb": "ram_mb", "limit_threads": "threads"}

LEVEL_NAMES = {1: "Minimum", 2: "Low", 3: "Balanced", 4: "High", 5: "Maximum"}  # those of web/js/perf.js


class Perf:
    def __init__(self, prefs, res=None, active: str = "", cli: dict | None = None, device: str = "cuda"):
        self.prefs = prefs
        self.res = res  # vt/resources.py: recent times of each computation
        self.active = active  # profile the server started with
        self.cli = cli or {}  # what was forced on the command line (overrides the profile)
        self.device = device  # on CPU (due to --device or no CUDA), the profile is evaluated as without a GPU
        self.started = time.time()
        self._hw = None
        self._hw_t = 0.0

    # ------------------------------------------------------------------ state
    def hw(self) -> dict:
        if self._hw is None or time.time() - self._hw_t > 10:
            self._hw = hardware.detect()
            if self.device != "cuda":
                self._hw = dict(self._hw, gpu=None)
            self._hw_t = time.time()
        return self._hw

    def limits(self) -> dict:
        v = self.prefs.values
        return {k2: int(v.get(k1) or 0) or None for k1, k2 in KEYS.items() if k1 != "perf_profile"}

    def gpu_level(self) -> int | None:
        """The use chosen for the card, or None where it can't be changed (vt/gpuclock.py)."""
        return profiles.gpu_level(self.hw(), self.prefs.values.get("gpu_level"))

    def choice(self) -> str:
        return self.prefs.values.get("perf_profile", "auto")

    def wanted(self) -> str:
        """The profile that would be used if starting now."""
        return profiles.resolve(self.choice(), self.hw(), self.limits())

    # ------------------------------------------------------------------ live
    def live(self) -> dict:
        now = time.time()
        recent = [x for x in (list(self.res.recent) if self.res else []) if now - x[2] < 600]
        tts = [d for p, d, _ in recent if p == "tts"]
        med = statistics.median(tts) if len(tts) >= 4 else None
        slow = [d for d in tts if med and d > max(6.0, med * 6)]
        g = self.hw().get("gpu")
        return {"tts_count": len(tts), "tts_p50": round(med, 2) if med else None,
                "tts_slow": len(slow), "tts_max": round(max(tts), 1) if tts else None,
                "vram_free_mb": g.get("vram_free_mb") if g else None,
                "ram_available_mb": (self.hw().get("ram") or {}).get("available_mb"),
                "state": self.res.state if self.res else None}

    def alerts(self, rows: list[dict], live: dict) -> list[dict]:
        out = []
        hw, lim = self.hw(), self.limits()
        eff = profiles.effective(hw, lim)
        act = next((r for r in rows if r["id"] == self.active), None)
        if not hw.get("gpu"):
            out.append({"level": "warn", "text": i18n.t("There’s no NVIDIA GPU: Translay runs on the CPU, with "
                                                        "subtitles only (the {language} voice would take tens of "
                                                        "minutes per minute of video).",
                                       language=langs.name(langs.target(), langs.ui()))})
        level = self.gpu_level()
        # with the use chosen for the card it isn't enough, but with a higher one it is: say which
        up = next((n for n in profiles.GPU_LEVELS if act and level and n > level and
                   act["speed"] * profiles.live_rate(n) >= 1), None) if act and not act["live"] else None
        if up:
            out.append({"level": "warn", "text": i18n.t("“{name}” processes at {speed}× real time with the graphics "
                                                        "card use at {level}, not enough to watch live. Raise it to "
                                                        "{up}.",
                                                        name=act["name"], speed=act["live_speed"],
                                                        level=i18n.t(LEVEL_NAMES[level]), up=i18n.t(LEVEL_NAMES[up]))})
        elif act and act["state"] in ("strained", "very-strained"):
            out.append({"level": "bad" if act["state"] == "very-strained" else "warn",
                        "text": i18n.t("“{name}” is running {state} on this computer: it processes at {speed}× real "
                                       "time, not enough to watch live. Try “{best}”.",
                                       name=act["name"], state=act["state_label"].lower(), speed=act["live_speed"],
                                       best=i18n.t(profiles.PROFILES[profiles.recommend(hw, lim, level)]["name"]))})
        for n in (act or {}).get("notes", []):
            out.append({"level": "warn", "text": n})
        if (hw.get("gpu") or {}).get("unified"):
            out.append({"level": "info", "text": i18n.t("Unified memory: the GPU uses system RAM (as on DGX Spark).")})
        if lim.get("vram_mb") and lim["vram_mb"] < 2048:
            out.append({"level": "warn", "text": i18n.t("With less than 2 GB of VRAM, only the Light subtitles "
                                                        "profile is supported.")})
        if lim.get("ram_mb") and lim["ram_mb"] < 3072:
            out.append({"level": "bad", "text": i18n.t("With less than 3 GB of RAM, Translay will page almost "
                                                       "everything to disk. Even subtitles will be very slow.")})
        if lim.get("threads") == 1:
            out.append({"level": "warn", "text": i18n.t("With a single thread, preparing audio and downloading "
                                                        "compete with recognition.")})
        if self.wanted() != self.active:
            out.append({"level": "info", "text": i18n.t("Some profile changes apply when Translay restarts."),
                        "action": "restart"})
        if live.get("tts_slow"):
            out.append({"level": "bad", "text": i18n.t("{n} voice phrases took much longer than usual in the last "
                                                       "few minutes (up to {max} s): the GPU is running out of "
                                                       "memory and spilling into shared memory. Use a lighter "
                                                       "profile or close other programs that use the GPU.",
                                       n=live["tts_slow"], max=live["tts_max"])})
        ram_av = live.get("ram_available_mb")
        if ram_av is not None and ram_av < 1024:
            out.append({"level": "warn", "text": i18n.t("The system has only {mb} MB of free RAM: Windows is using "
                                                        "the disk and performance drops. Close heavy programs.", mb=ram_av)})
        if eff["gpu"] and live.get("vram_free_mb") is not None and live["vram_free_mb"] < 600 and self.res and \
                self.res.state == "idle":
            out.append({"level": "warn", "text": i18n.t("Another program is using almost all the VRAM. When "
                                                        "Translay wakes up, it won’t have enough memory and will "
                                                        "run under heavy strain.")})
        return out

    def public(self) -> dict:
        hw, lim = self.hw(), self.limits()
        rows = profiles.evaluate(hw, lim, self.gpu_level())
        live = self.live()
        return {"type": "perf", "hardware": hw, "effective": profiles.effective(hw, lim), "limits": lim,
                "choice": self.choice(), "active": self.active, "wanted": self.wanted(),
                "recommended": profiles.recommend(hw, lim), "profiles": rows, "live": live,
                "gpu_level": self.gpu_level(),
                "gpu_levels": {n: {**x, "top": gpuclock.LEVELS[n][0]} for n, x in profiles.GPU_LEVELS.items()},
                "alerts": self.alerts(rows, live), "cli": self.cli, "uptime_s": round(time.time() - self.started)}

    # ------------------------------------------------------------------ changes
    def set(self, m: dict) -> str | None:
        """Saves profile and limits; the limits apply right away. Returns an error, if there was one."""
        if "profile" in m:
            self.prefs.set("perf_profile", str(m["profile"]))
        for k1, k2 in KEYS.items():
            if k1 != "perf_profile" and k2 in m:
                self.prefs.set(k1, int(m[k2] or 0))
        lim = self.limits()
        err = limits.apply_self(lim.get("ram_mb"), lim.get("threads"))
        self._hw = None  # the usable threads change with the limit
        return err

    def restart(self, before=None):
        """Restarts the server with the same arguments (the new profile loads its models)."""
        def go():
            time.sleep(0.4)  # let the response reach the page
            try:
                if before:
                    before()
            finally:
                cmd = [sys.executable] + sys.argv
                try:  # outside the limits' job: the new one sets its own (otherwise they would pile up)
                    subprocess.Popen(cmd, cwd=os.getcwd(), creationflags=getattr(limits, "CREATE_BREAKAWAY_FROM_JOB", 0))
                except OSError:
                    subprocess.Popen(cmd, cwd=os.getcwd())
                os._exit(0)

        threading.Thread(target=go, daemon=True).start()
