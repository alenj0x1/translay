"""System dialogs to choose a folder or where to save, and showing a file in its folder (on this computer)."""

import threading
from pathlib import Path

from . import i18n

_has_dialogs: list[bool] = []  # are there system dialogs on this computer? (found out once)
_dialog_lock = threading.Lock()


def reveal(path: Path):
    """Opens Explorer (or the file manager) with the file selected."""
    import subprocess
    import sys

    if sys.platform == "win32":
        subprocess.Popen(["explorer", "/select,", str(path)])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path.parent)])


def _dialog(ask):
    """A native tkinter dialog in front of the browser (the server runs on this same computer).
    "" if canceled or there is no display (Docker, remote server)."""
    try:
        import tkinter as tk
        from tkinter import filedialog
    except ImportError:
        return ""
    with _dialog_lock:  # two tabs at once: Tk is not thread-safe
        try:
            root = tk.Tk()
        except Exception:
            return ""
        root.withdraw()
        root.attributes("-topmost", True)  # in front of the browser
        try:
            return ask(root, filedialog) or ""
        finally:
            root.destroy()


def _dialog_available() -> bool:
    """Are there native dialogs? (not in Docker nor on a server without a display)"""
    if not _has_dialogs:
        _has_dialogs.append(_dialog(lambda root, fd: "1") == "1")
    return _has_dialogs[0]


def downloads() -> Path:
    """The real Downloads folder (it may have been moved to another disk or to OneDrive)."""
    import sys

    if sys.platform == "win32":
        import ctypes
        import uuid
        from ctypes import wintypes

        guid = uuid.UUID("{374DE290-123F-4565-9164-39C4925E467B}")  # FOLDERID_Downloads
        buf = (ctypes.c_byte * 16).from_buffer_copy(guid.bytes_le)
        out = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(buf), 0, None, ctypes.byref(out)) == 0:
            try:
                return Path(out.value)
            finally:
                ctypes.windll.ole32.CoTaskMemFree(ctypes.cast(out, wintypes.LPVOID))
    return Path.home() / "Downloads"


def _start_dir(initial: str = "") -> str:
    d = Path(initial) if initial else downloads()
    return str(d) if d.is_dir() else str(Path.home())


def pick_folder(title: str = "", initial: str = "") -> str:
    """Native dialog to choose a folder."""
    title = title or i18n.t("Library folder")
    return _dialog(lambda root, filedialog: filedialog.askdirectory(parent=root, title=title, mustexist=False,
                                                        initialdir=_start_dir(initial)))


def pick_save(filename: str, initial: str = "", title: str = "") -> str:
    """Native «Save as» dialog with the proposed name; asks before replacing."""
    title = title or i18n.t("Save as")
    ext = Path(filename).suffix
    types = [(f"{ext[1:].upper()}", f"*{ext}")] if ext else []
    return _dialog(lambda root, filedialog: filedialog.asksaveasfilename(
        parent=root, title=title, initialdir=_start_dir(initial), initialfile=filename,
        defaultextension=ext, filetypes=types + [(i18n.t("All files"), "*.*")]))
