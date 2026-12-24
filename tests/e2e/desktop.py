"""The INSTALLED desktop app, the way a person opens it: the window, the server it launches, the interface and the
live subtitles strip. Read-only: it uses this computer's real library and settings, so it doesn't open videos, change
settings or write anything; it looks, goes through the pages and closes what it opened.

    python tests/e2e/run.py --installed

  · Before: the app must not be open (it is single-instance; if it is open, the suite is skipped and says so).
  · It opens %LOCALAPPDATA%/Translay/translay.exe and waits until its server says "Ready" in logs/server.log (the first
    time after an update, the app installs what is new in the voice environment: up to 15 min).
  · The window, through UI Automation (tests/e2e/uia.ps1): it is visible, has a picture (not a flat box) and its buttons.
    WebView2 doesn't open the debugging port in the published app (Tauri passes its own arguments and the variable
    WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS is ignored), and none is opened for the tests: the app's security isn't lowered.
  · Live subtitles: a real click on its title bar button opens the strip, which lets clicks through
    (WindowFromPoint at its center gives another window); another click closes it.
  · The same page of the same server, with Chrome: owner on this computer, home and every Settings page.
  · It fails on any new ERROR in logs/app.log (vt/diag.py), console error or rejected request.
  · At the end it closes the app with everything it launched and leaves the cursor where it was.
"""

import ctypes
import json
import os
import re
import subprocess
import time
from pathlib import Path

LOCAL = Path(os.environ.get("LOCALAPPDATA", ""))
EXE = LOCAL / "Translay" / "translay.exe"
LOGS = LOCAL / "dev.alenj0x1.translay" / "logs"
UIA = Path(__file__).with_name("uia.ps1")
PAGES = ["usage", "appearance", "video", "audio", "agent", "library", "export", "glossary", "libraries", "access",
         "performance", "storage", "trash"]  # "desktop" only exists inside the app's window
user32 = ctypes.windll.user32


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def running() -> str:
    """The path of the open Translay (the app is single-instance: with another one open, the installed one doesn't start), or ""."""
    return subprocess.run(["powershell", "-NoProfile", "-Command",
                           "(Get-Process translay -ErrorAction SilentlyContinue | Select-Object -First 1).Path"],
                          capture_output=True, text=True).stdout.strip()


def close_app():
    subprocess.run(["taskkill", "/T", "/F", "/IM", "translay.exe"], capture_output=True)


def uia(mode: str, pid: int, target: str = ""):
    out = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(UIA), mode, str(pid), target],
                         capture_output=True, text=True, timeout=60).stdout.strip()
    try:
        return json.loads(out or "null")
    except ValueError:
        return None


def root_at(x: int, y: int) -> int:
    """The top-level window at that point of the screen (what would receive a click)."""
    h = user32.WindowFromPoint(POINT(x, y))
    return user32.GetAncestor(h, 2) or 0  # GA_ROOT


def real_click(t, pid: int, target: str, what: str):
    """A real click at the center of an element that is still and on top in its own window (otherwise it isn't made)."""
    last = None
    for _ in range(20):
        e = uia("find", pid, target)
        if e and e["w"] > 0 and e == last:
            break
        last = e
        time.sleep(0.3)
    t.check(f"{what}: the button is in the window", bool(last and last["w"] > 0), str(last))
    if not last:
        return False
    x, y = last["x"] + last["w"] // 2, last["y"] + last["h"] // 2
    owner = root_at(x, y)
    t.check(f"{what}: nothing covers it", owner == last["main"], f"at ({x}, {y}) is the window {owner}, not {last['main']}")
    if owner != last["main"]:
        return False
    user32.SetCursorPos(x, y)
    time.sleep(0.15)
    user32.mouse_event(0x0002, 0, 0, 0, 0)  # left button down
    user32.mouse_event(0x0004, 0, 0, 0, 0)  # and up
    return True


def picture(x: int, y: int, w: int, h: int) -> float:
    """How much the picture of that area of the screen varies (0 = a flat box)."""
    from PIL import ImageGrab, ImageStat

    im = ImageGrab.grab(bbox=(x, y, x + w, y + h), all_screens=True).convert("L")
    return ImageStat.Stat(im).stddev[0]


def run(t):
    if not EXE.exists():
        t.check("the app is installed", False, str(EXE))
        return
    other = running()
    if other:
        print(f"    INFO Translay is open ({other}): the desktop suite doesn't touch it (close it to test it)", flush=True)
        t.skipped = True
        return
    log, slog = LOGS / "app.log", LOGS / "server.log"
    offset = log.stat().st_size if log.exists() else 0
    cursor = POINT()
    user32.GetCursorPos(ctypes.byref(cursor))
    t.cleanup(lambda: user32.SetCursorPos(cursor.x, cursor.y))
    t0 = time.time()
    proc = subprocess.Popen([str(EXE)], creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
    t.cleanup(close_app)

    # the server: server.log is rewritten at every start; "Ready: <url>" when it can be used
    def ready():
        try:
            if slog.stat().st_mtime < t0 - 1:
                return None
            m = re.search(r"Ready: (http://127\.0\.0\.1:\d+)", slog.read_text(encoding="utf-8", errors="replace"))
            return m.group(1) if m else None
        except OSError:
            return None
    t.wait(lambda: ready() is not None, 900, "the app's server ready")  # after an update: the voice environment
    url = ready()
    print(f"    INFO the app opened in {time.time() - t0:.0f} s · {url}", flush=True)
    pid = proc.pid

    # the window: visible, the size of an app, with a picture and with its buttons
    def main_window():
        ws = uia("windows", pid) or []
        big = [w for w in ws if w["visible"] and w["h"] > 300]
        return big[0] if big else None
    t.wait(lambda: main_window() is not None, 60, "the window visible")
    t.wait(lambda: len(uia("names", pid) or []) >= 5, 60, "the page inside the window")
    win = main_window()
    names = uia("names", pid) or []
    t.check("the window has the app's buttons", len(names) >= 5, ", ".join(names[:12]))
    user32.SetForegroundWindow(win["hwnd"])
    time.sleep(0.6)
    var = picture(win["x"], win["y"], win["w"], win["h"])
    t.check("the window shows the app (not a flat box)", var > 8, f"variation {var:.1f}")

    # live subtitles: a real click on their button; the strip appears, lets clicks through; another click closes it
    if real_click(t, pid, "live-btn", "live subtitles"):
        def strip():
            ws = uia("windows", pid) or []
            # the strip (128 logical px), not the small 16 px helper windows (single instance, tray)
            low = [w for w in ws if w["visible"] and 60 <= w["h"] <= 300 and w["title"] == "Translay"]
            return low[0] if low else None
        t.wait(lambda: strip() is not None, 20, "the live subtitles strip")
        s = strip()
        cx, cy = s["x"] + s["w"] // 2, s["y"] + s["h"] // 2
        t.check("the strip lets clicks through", root_at(cx, cy) != s["hwnd"], f"at its center is {root_at(cx, cy)}")
        t.check("the strip doesn't take the focus", user32.GetForegroundWindow() != s["hwnd"])
        if real_click(t, pid, "live-btn", "hide the subtitles"):
            t.wait(lambda: strip() is None, 20, "the strip closes")

    # the same page, with Chrome on the same server: local owner, home and every Settings page
    from types import SimpleNamespace

    from playwright.sync_api import sync_playwright

    from harness import CHROME, PERMISSION_TOAST
    from vt import i18n, langs

    pw = sync_playwright().start()
    t.cleanup(pw.stop)
    t.browser = pw.chromium.launch(executable_path=CHROME, headless=True)
    t.cleanup(t.browser.close)
    t.server = SimpleNamespace(url=url)
    page = t.page()
    t.check("owner on this computer", page.evaluate("state.access.owner === true && state.access.local === true"))
    for sec in PAGES:
        page.evaluate(f"openPrefs('{sec}')")
        t.wait(lambda: page.evaluate("document.querySelector('#prefs-body')?.dataset.sec") == sec, 8, f"Settings › {sec}")
        page.wait_for_timeout(150)
    t.check(f"the {len(PAGES)} Settings pages open", True)
    page.evaluate("setView('library')")
    page.wait_for_timeout(500)
    # the installed app shows the person's language, not the English of the other suites
    notices = [i18n.t(PERMISSION_TOAST + " for this action in this library", lang) for lang in langs.TARGETS]
    t.check("no permission notice", not [x for x in t.toasts(page) if any(n in x for n in notices)])
    # the desktop app's log (TRANSLAY_LOG_DIR): no new errors
    if log.exists():
        with log.open("rb") as f:
            f.seek(offset)
            t.extra_errors = [x for x in f.read().decode("utf-8", errors="replace").splitlines() if " ERROR " in x]
    t.check("server.log in the app's logs folder", slog.exists())


if __name__ == "__main__":
    print(json.dumps({"exe": str(EXE), "logs": str(LOGS)}))
