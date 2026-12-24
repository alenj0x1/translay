"""Error log and diagnostics report.

Each error leaves one line in app.log, with time and context:

  2026-11-25 10:42:07 ERROR denied.lib_register: rejected (guest, library science)

Sources: exceptions from background jobs (exception()), uncaught errors from threads and from the asyncio
loop, requests the server rejects because of permissions, and errors from the interface (the page sends
them over the WebSocket: JavaScript errors and actions it attempted without permission). Passwords and
tokens are never logged: the user's folder becomes "~" and the secrets in addresses (token=, key=,
the last part of a webhook) become "***". The context only allows letters, numbers and "._-" (nobody can
write fake lines), and what arrives from pages has a per-minute cap (a guest cannot fill
the disk or push the real errors out).

The end-to-end tests (tests/e2e/run.py) read this file and fail a suite if an ERROR they did not
expect showed up. The report (report()) gathers version, system, profile and the last lines of each log
into a text file the person can send; nothing is sent on its own.

The log goes in TRANSLAY_LOG_DIR (the desktop app passes its logs/ folder, next to server.log) or in
<data>/logs. It is trimmed to MAX_BYTES (the newer half is kept).
"""

import os
import platform
import re
import sys
import threading
import time
import traceback
from pathlib import Path

from . import i18n

MAX_BYTES = 2 << 20
PAGE_PER_MIN = 60  # lines per minute that can come from pages (ui.*, denied.*)
# the e2e tests turn it off: an error repeated on a suite's retry has to show up again
DEDUP_S = 0 if os.environ.get("TRANSLAY_LOG_ALL") else 10
_SECRET = re.compile(r"((?:token|key|secret|password|pw|sig|vt_s)=)[^&\s\"';]+|(/webhooks?/[^/\s]+/)[^/\s\"']+"
                     r"|(/services/[^/\s]+/[^/\s]+/)[^/\s\"']+|((?:Bearer|Basic) )\S+|()\bvt_[A-Za-z0-9_-]{20,}", re.I)
# the folder of any Windows user, with single or double slashes (repr of a path) or URL slashes
_USERS = re.compile(r"[A-Za-z]:(?:\\{1,2}|/|%5C)+Users(?:\\{1,2}|/|%5C)+[^\\/'\"\s%]+", re.I)
_page_minute = [0.0, 0]  # [start of the minute, lines]
_lock = threading.Lock()
_path: Path | None = None
_recent: dict[str, float] = {}  # the same error repeated in a burst is written once every 10 s


def setup(data_dir: Path) -> Path:
    """Chooses the file and hooks the uncaught errors (threads; asyncio is hooked in hook_loop)."""
    global _path
    folder = Path(os.environ.get("TRANSLAY_LOG_DIR") or (Path(data_dir) / "logs"))
    folder.mkdir(parents=True, exist_ok=True)
    _path = folder / "app.log"
    prev_thread = threading.excepthook

    def on_thread(args):
        if args.exc_type is not SystemExit:
            error(f"thread.{args.thread.name if args.thread else '?'}", _summary(args.exc_type, args.exc_value))
        prev_thread(args)

    threading.excepthook = on_thread
    prev_sys = sys.excepthook

    def on_sys(t, v, tb):
        error("server", _summary(t, v))
        prev_sys(t, v, tb)

    sys.excepthook = on_sys
    return _path


def hook_loop(loop):
    """Errors from asyncio tasks that nobody awaited."""
    def handler(lp, ctx):
        exc = ctx.get("exception")
        if isinstance(exc, ConnectionError):  # a browser that closed or dropped: normal, not an app error
            return
        error("asyncio", _summary(type(exc), exc) if exc else str(ctx.get("message", "?"))[:300])
        lp.default_exception_handler(ctx)

    loop.set_exception_handler(handler)


def path() -> Path | None:
    return _path


def _summary(t, v) -> str:
    return f"{getattr(t, '__name__', t)}: {v}".strip()[:500]


def _short_home() -> str:
    """The short 8.3 form of the user's folder (C:\\Users\\SOMEON~1), which appears in temporary paths."""
    if sys.platform != "win32":
        return ""
    import ctypes

    buf = ctypes.create_unicode_buffer(512)
    n = ctypes.windll.kernel32.GetShortPathNameW(str(Path.home()), buf, len(buf))
    return buf.value if 0 < n < len(buf) else ""


_NAMES = [x for x in {Path.home().name, Path(_short_home()).name if _short_home() else ""} if len(x) >= 3]


def scrub(text: str) -> str:
    """Without the user's folder or name and without secrets (tokens, keys, cookies, webhooks)."""
    text = _USERS.sub("~", text)
    for name in _NAMES:  # the bare name (in a message, lowercased…)
        text = re.sub(re.escape(name), "~", text, flags=re.I)
    return _SECRET.sub(lambda m: next((g for g in m.groups() if g is not None), "") + "***", text)


def error(context: str, message: str):
    """One ERROR line. Short context (module.what, only letters, numbers and "._-"), message on one line."""
    context = "".join(ch for ch in str(context)[:60] if ch.isalnum() or ch in "._-") or "?"
    message = scrub(" ".join(str(message).split()))[:500]
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} ERROR {context}: {message}"
    key = f"{context}|{message}"[:300]
    now = time.time()
    with _lock:
        if now - _recent.get(key, 0) < DEDUP_S:
            return
        if context.startswith(("ui.", "denied.")):  # what arrives from pages is capped
            if now - _page_minute[0] > 60:
                _page_minute[:] = [now, 0]
            _page_minute[1] += 1
            if _page_minute[1] > PAGE_PER_MIN:
                return
        _recent[key] = now
        if len(_recent) > 500:
            _recent.clear()
        print(line, flush=True)
        if _path is None:
            return
        try:
            if _path.exists() and _path.stat().st_size > MAX_BYTES:
                keep = _path.read_bytes()[-MAX_BYTES // 2:]
                _path.write_bytes(keep[keep.find(b"\n") + 1:])
            with _path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


def exception(context: str):
    """Inside an except: prints the traceback (as before) and leaves the ERROR line with its last line."""
    traceback.print_exc()
    t, v, _ = sys.exc_info()
    error(context, _summary(t, v))


def _tail(p: Path, n: int) -> str:
    try:
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as e:
        return "(" + i18n.t("could not be read: {e}", e=e) + ")"
    return "\n".join(lines[-n:]) if lines else "(" + i18n.t("empty") + ")"


def windows_build() -> str:
    if sys.platform != "win32":
        return platform.platform()
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as k:
            name = winreg.QueryValueEx(k, "ProductName")[0]
            build = winreg.QueryValueEx(k, "CurrentBuild")[0]
            ubr = winreg.QueryValueEx(k, "UBR")[0]
            disp = winreg.QueryValueEx(k, "DisplayVersion")[0]
        return f"{name} {disp} (build {build}.{ubr})"
    except OSError:
        return platform.platform()


def report(info: dict, lines: int = 300) -> str:
    """The report as text: version, system, what the app is doing (info) and the last lines of each log, with the
    user's folder and the secrets hidden (scrub). The person reads it before sending it."""
    from . import __version__

    head = [f"{i18n.t("Translay diagnostics report")} · {time.strftime('%Y-%m-%d %H:%M:%S')}",
            f"{i18n.t("Version")}: {__version__}", f"{i18n.t("System")}: {windows_build()}", f"Python: {platform.python_version()}"]
    head += [f"{k}: {scrub(str(v))}" for k, v in info.items()]
    parts = ["\n".join(head)]
    folder = _path.parent if _path else None
    logs = sorted(folder.glob("*.log")) if folder and folder.exists() else []
    for p in logs:
        parts.append(f"===== {p.name} ({i18n.t("last {n} lines", n=lines)})\n{scrub(_tail(p, lines))}")
    if not logs:
        parts.append(f"===== ({i18n.t("no logs")})")
    return "\n\n".join(parts) + "\n"
