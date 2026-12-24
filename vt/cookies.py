"""YouTube session for yt-dlp: import it from a browser or from a cookies.txt.

Only the YouTube and Google cookies are saved (the ones yt-dlp needs), in
data/cookies.txt, Netscape format. Nothing leaves the computer.
"""

import http.cookiejar
import os
import time
from pathlib import Path

from . import i18n

_LOCAL = os.environ.get("LOCALAPPDATA", "")
_ROAM = os.environ.get("APPDATA", "")
# browser (yt-dlp name) → (display name, profile folder)
BROWSERS = {
    "brave": ("Brave", Path(_LOCAL, "BraveSoftware", "Brave-Browser", "User Data")),
    "chrome": ("Chrome", Path(_LOCAL, "Google", "Chrome", "User Data")),
    "edge": ("Edge", Path(_LOCAL, "Microsoft", "Edge", "User Data")),
    "firefox": ("Firefox", Path(_ROAM, "Mozilla", "Firefox", "Profiles")),
    "opera": ("Opera", Path(_ROAM, "Opera Software", "Opera Stable")),
    "vivaldi": ("Vivaldi", Path(_LOCAL, "Vivaldi", "User Data")),
    "chromium": ("Chromium", Path(_LOCAL, "Chromium", "User Data")),
}
CHROMIUM = {"brave", "chrome", "edge", "opera", "vivaldi", "chromium"}
_KEEP = ("youtube.com", "google.com")          # domains that are kept
_LOGIN = {"SID", "__Secure-1PSID", "__Secure-3PSID", "LOGIN_INFO", "SAPISID"}  # signs of a signed-in session


def detect() -> list[dict]:
    return [{"key": k, "name": name} for k, (name, path) in BROWSERS.items() if path.exists()]


def _keep(domain: str) -> bool:
    d = domain.lstrip(".").lower()
    return any(d == k or d.endswith("." + k) for k in _KEEP)


class NoCookies(ValueError):
    """The browser has no YouTube cookies (or they can't be read)."""


def _save(cookies, out: Path) -> dict:
    jar = http.cookiejar.MozillaCookieJar(str(out))
    n, names = 0, set()
    for c in cookies:
        if _keep(c.domain):
            jar.set_cookie(c)
            n += 1
            names.add(c.name)
    if not n:
        raise NoCookies("no YouTube cookies")
    tmp = out.with_suffix(".tmp")
    jar.filename = str(tmp)
    jar.save(ignore_discard=True, ignore_expires=True)
    tmp.replace(out)
    return {"count": n, "logged_in": bool(names & _LOGIN)}


def import_browser(key: str, out: Path) -> dict:
    """Reads the YouTube cookies from the browser (once) and saves them in `out`."""
    from yt_dlp.cookies import extract_cookies_from_browser

    if key not in BROWSERS:
        raise ValueError(i18n.t("unknown browser"))
    jar = extract_cookies_from_browser(key)
    info = _save(jar, out)
    return {**info, "source": BROWSERS[key][0]}


def import_file(data: bytes, out: Path) -> dict:
    """Validates a cookies.txt (Netscape format) and saves only the YouTube/Google part."""
    text = data.decode("utf-8-sig", errors="replace")
    if "youtube.com" not in text:
        raise ValueError(i18n.t("the file has no youtube.com cookies"))
    tmp = out.with_suffix(".import")
    # MozillaCookieJar requires this header; some extensions don't write it
    if not text.lstrip().startswith("# Netscape HTTP Cookie File"):
        text = "# Netscape HTTP Cookie File\n" + text
    tmp.write_text(text, encoding="utf-8")
    try:
        jar = http.cookiejar.MozillaCookieJar(str(tmp))
        jar.load(ignore_discard=True, ignore_expires=True)
    except (http.cookiejar.LoadError, OSError) as e:
        raise ValueError(i18n.t("not a valid cookies.txt ({e})", e=e))
    finally:
        tmp.unlink(missing_ok=True)
    return {**_save(jar, out), "source": "file"}


def status(out: Path) -> dict:
    if not out.exists():
        return {"present": False}
    jar = http.cookiejar.MozillaCookieJar(str(out))
    try:
        jar.load(ignore_discard=True, ignore_expires=True)
    except (http.cookiejar.LoadError, OSError):
        return {"present": False}
    names = {c.name for c in jar}
    return {"present": True, "count": len(jar), "logged_in": bool(names & _LOGIN),
            "updated": time.strftime("%d/%m %H:%M", time.localtime(out.stat().st_mtime))}


def message(out: Path) -> dict:
    """State of the YouTube session for the interface: the cookies.txt and the connected account."""
    from . import ytsession

    return {"type": "cookies", "browsers": detect(), "status": status(out),
            "account": ytsession.get(out.parent).status()}


def friendly(e: Exception, key: str) -> str:
    msg = str(e)
    name = BROWSERS.get(key, (key,))[0]
    if "Could not copy" in msg:
        return i18n.t("{name} locks its cookies while it’s open. Close it, import the session, and reopen it.", name=name)
    if isinstance(e, NoCookies):
        return i18n.t("No YouTube cookies found in {name}. If you signed in there, it may encrypt them (recent "
                      "versions). Use “Upload cookies.txt”.", name=name)
    if "decrypt" in msg.lower() or "app-bound" in msg.lower():
        return i18n.t("{name} encrypts its cookies and they can’t be read. Use “Upload cookies.txt”.", name=name)
    return msg[:300]
