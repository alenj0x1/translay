"""App events, for the webhooks (vt/webhooks.py) and anyone who wants to listen to them.

    from . import events
    events.emit("video.processed", "science", video="yt_…", title="…")

Each event carries the id of its library (or None if it is general: the queue, YouTube).
"""

import threading

from . import i18n

# name → description (the interface builds the list of events to choose from out of this)
CATALOG = {
    "video.added": "Videos added to a library",
    "video.downloaded": "Video downloaded",
    "video.processed": "Video translated and dubbed",
    "video.error": "Video with an error",
    "video.moved": "Videos moved to another library",
    "video.deleted": "Videos deleted",
    "collection.created": "Collection or playlist created",
    "collection.changed": "Collection changed (videos or name)",
    "collection.deleted": "Collection deleted",
    "library.created": "Library created",
    "library.changed": "Library changed (name, access)",
    "library.deleted": "Library deleted",
    "queue.changed": "Changes in the queue (summary, every few seconds)",
    "queue.paused": "Queue stopped (processing and downloads) or resumed",
    "queue.finished": "Queue finished",
    "download.progress": "Download progress (every few seconds)",
    "export.ready": "Export ready (to download, or already in its folder: path)",
    "export.error": "Export with an error",
    "summary.ready": "A video's summary is ready (how many points and with which model)",
    "summary.error": "A video couldn't be summarized",
    "screen_text.ready": "A video's on-screen text was read (how many items and how many were translated)",
    "glossary.changed": "Glossary changed",
    "comment.changed": "Comments on a sentence",
    "youtube.blocked": "YouTube asked for verification (downloads paused)",
}
# the very frequent ones are coalesced: the last one is sent every COALESCE_S seconds
COALESCE = {"queue.changed", "download.progress"}
COALESCE_S = 5

# Webhooks created before 1.20 receive the names they were born with, so what is already connected doesn't break
# (vt/webhooks.py · names)
OLD_NAMES = {
    "video.added": "video.agregado", "video.downloaded": "video.descargado", "video.processed": "video.procesado",
    "video.moved": "video.movido", "video.deleted": "video.eliminado", "collection.created": "coleccion.creada",
    "collection.changed": "coleccion.cambio", "collection.deleted": "coleccion.eliminada",
    "library.created": "biblioteca.creada", "library.changed": "biblioteca.cambio",
    "library.deleted": "biblioteca.eliminada", "queue.changed": "cola.cambio", "queue.paused": "cola.pausa",
    "queue.finished": "cola.terminada", "download.progress": "descarga.progreso", "export.ready": "exportacion.lista",
    "export.error": "exportacion.error", "summary.ready": "resumen.listo", "summary.error": "resumen.error",
    "screen_text.ready": "texto.listo", "glossary.changed": "glosario.cambio", "comment.changed": "comentario.cambio",
    "youtube.blocked": "youtube.bloqueo", "test": "prueba",  # language-guard: ok
}

_sinks: list = []
_lock = threading.Lock()


def catalog() -> dict[str, str]:
    """The events with their description in the app's language."""
    return {k: i18n.t(v) for k, v in CATALOG.items()}


def subscribe(fn):
    """fn(name, library, data)"""
    with _lock:
        _sinks.append(fn)


def emit(event: str, vault: str | None = None, /, **data):
    """Positional only: that way the data can carry any key (e.g. name=…)."""
    for fn in list(_sinks):
        try:
            fn(event, vault, data)
        except Exception as e:  # a listener that fails doesn't cut off the emitter
            print(f"[events] {event}: {e}", flush=True)
