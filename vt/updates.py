"""Is there a new version of Translay? It looks for it in the latest release published on GitHub.

It only notifies: the browser opens the download and the person runs the installer. The app doesn't
download or run anything on its own (a program that downloads and runs another one is what Windows
Defender mistakes for a trojan).

  check() → {"available", "current", "version", "notes", "url", "download"} (query cached for 1 h)
"""

import json
import re
import threading
import time
import urllib.request

from . import __version__, i18n, langs

API = "https://api.github.com/repos/alenj0x1/translay/releases/latest"
RELEASES = "https://github.com/alenj0x1/translay/releases/"
_cache: dict = {"at": 0.0, "data": None}
_lock = threading.Lock()


def _parse(v: str) -> tuple:
    """1.7.0 → (1, 7, 0, 1); 1.7.0-beta.1 → (1, 7, 0, 0, …): a prerelease comes before the final one."""
    main, _, pre = v.lstrip("v").partition("-")
    nums = tuple(int(x) for x in re.findall(r"\d+", main)[:3])
    return nums + ((1,) if not pre else (0, pre))


def newer(remote: str, current: str = __version__) -> bool:
    try:
        return _parse(remote) > _parse(current)
    except ValueError:
        return False


def notes(body: str) -> str:
    """The notes bring English and, under «### Español», Spanish: the app shows those of its language."""
    english, _, spanish = body.partition("### Español")  # language-guard: ok
    return (spanish if spanish and langs.ui() == "es" else english).strip()


def check(force: bool = False) -> dict:
    with _lock:
        if not force and _cache["data"] and time.time() - _cache["at"] < 3600:
            return _cache["data"]
    req = urllib.request.Request(API, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": f"Translay/{__version__}"})
    with urllib.request.urlopen(req, timeout=15) as r:
        rel = json.load(r)
    version = str(rel.get("tag_name", "")).lstrip("v")
    url = str(rel.get("html_url", ""))
    installer = next((a["browser_download_url"] for a in rel.get("assets", [])
                      if str(a.get("name", "")).endswith("_x64-setup.exe")), url)
    if not url.startswith(RELEASES) or not str(installer).startswith(RELEASES):
        raise ValueError(i18n.t("unexpected response from GitHub"))
    data = {"available": newer(version), "current": __version__, "version": version,
            "notes": notes(str(rel.get("body", ""))), "url": url, "download": installer}
    with _lock:
        _cache.update(at=time.time(), data=data)
    return data
