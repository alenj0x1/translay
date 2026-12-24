"""What versions before 1.20 saved in Spanish, read as today's value.

Until 1.20 the code stored its states, access modes and preference values in Spanish. What each person already has
(preferences, queue, exports, access to the libraries, API keys, conversations, trash) is converted here when it is
opened, and saved in English from then on. The words of the interface are not here: those are in web/i18n.

It also goes the other way: the API's `state`, `kind` and `access`, and the webhooks created before 1.20, keep the old
word (`old`), so what is already connected doesn't break. Today's goes in a field of its own.
"""

import json

STATES = {
    "en cola": "queued", "en espera": "queued", "procesando": "processing", "descargando": "downloading",
    "descargado": "downloaded", "exportando": "exporting", "resumiendo": "summarizing", "esperando": "waiting",
    "listo": "done",
}
ACCESS = {"privada": "private", "clave": "password", "publica": "public"}
PERMS = {"ver": "view", "importar": "import", "lectura": "read", "escritura": "write"}
KINDS = {"propia": "own", "canal": "channel", "categoría": "category",
         "biblioteca": "library", "biblioteca-vaciada": "library-cleared"}
QUALITY = {"alta": "high", "media": "medium", "ligera": "low", "liviana": "low"}
IMPORT = {"traducir": "translate", "descargar": "download"}

SCENES = {
    "recorrido": "journey", "luna": "moon", "tierra": "earth", "nubes": "clouds", "atardecer": "sunset", "mar": "seabed",
    "arrecife": "reef", "ballena": "whale", "medusas": "jellyfish", "abismo": "abyss", "naufragio": "shipwreck",
    "arañas": "spiders", "arañas y perro": "spiders and dog", "imagen": "image",
}
# preference → {saved value: today's}
PREFS = {
    "app_mode": {"traducir": "translate", "transcribir": "transcribe"},
    "perf_profile": {"calidad": "quality", "equilibrado": "balanced", "ligero": "light", "texto": "subtitles",
                     "texto-ligero": "light-subtitles"},
    "theme_mode": {"sistema": "system", "claro": "light", "oscuro": "dark"},
    "home_bg": SCENES,
    "layout": {"ampliada": "expanded", "dividida": "split"},
    "add_while_watching": {"siguiente": "next", "fondo": "background", "abrir": "open"},
    "ready_chip": {"siempre": "always", "nunca": "never"},
    "duck": {"silencio": "silence", "bajo": "low", "medio": "medium"},
    "import_mode": IMPORT,
    "transcribe_lang": {"ninguno": "none"},
    "download_order": {"orden": "queue", "aleatorio": "shuffle"},
    "export_ask": {"preguntar": "ask", "carpeta": "folder"},
    "yt_session": {"ninguna": "none", "cuenta": "account", "archivo": "file"},
}
# the parts of the agent's star (web/js/star.js), saved as JSON in the agent_avatar preference
AVATAR = {
    "shape": {"cinco": "five", "cuatro": "four", "seis": "six", "siete": "seven", "suave": "soft", "nube": "cloud"},
    "eyes": {"brillo": "sparkle", "felices": "happy", "grandes": "big", "guiño": "wink", "tranquilos": "calm"},
    "mouth": {"sonrisa": "smile", "risa": "laugh", "gatito": "kitty", "asombro": "surprised", "serena": "serene"},
    "cheeks": {"ninguna": "none", "rosadas": "rosy", "pecas": "freckles", "corazones": "hearts"},
    "acc": {"ninguno": "none", "corona": "crown", "gorra": "cap", "moño": "bow", "lentes": "glasses",
            "audífonos": "headphones", "flor": "flower", "mago": "wizard"},
}
# ids of the collections made from YouTube's categories: the ones saved in a script or an address
CATEGORIES = {
    "cat-cine-y-animaci-n": "cat-film-animation", "cat-autos-y-veh-culos": "cat-autos-vehicles", "cat-m-sica": "cat-music",
    "cat-mascotas-y-animales": "cat-pets-animals", "cat-deportes": "cat-sports", "cat-viajes-y-eventos": "cat-travel-events",
    "cat-videojuegos": "cat-gaming", "cat-personas-y-blogs": "cat-people-blogs", "cat-comedia": "cat-comedy",
    "cat-entretenimiento": "cat-entertainment", "cat-noticias-y-pol-tica": "cat-news-politics",
    "cat-tutoriales-y-estilo": "cat-howto-style", "cat-educaci-n": "cat-education",
    "cat-ciencia-y-tecnolog-a": "cat-science-technology", "cat-ong-y-activismo": "cat-nonprofits-activism",
}
MAIN_NAME = "Principal"  # the name Main was born with

_OLD = {new: old for table in (STATES, ACCESS, PERMS, KINDS) for old, new in reversed(table.items())}


def of(table: dict, value):
    """Today's value; what isn't in the table stays as it is."""
    return table.get(value, value) if isinstance(value, str) else value


def old(value):
    """The word this value had before 1.20."""
    return _OLD.get(value, value) if isinstance(value, str) else value


def old_export(value):
    """The same for an export, whose first state had its own word."""
    return "en espera" if value == "queued" else old(value)


def state(value):
    """A job's state (waiting for a dubbing had its own words)."""
    if isinstance(value, str) and value.startswith("esperando"):
        return "waiting"
    return of(STATES, value)


def jobs(items) -> list:
    """The queue's or the exports' jobs, with their state in English."""
    for j in items:
        if isinstance(j, dict) and "state" in j:
            j["state"] = state(j["state"])
    return items


def access(acc):
    """Who gets into a library. It changes nothing else: vt/clean.py decides whether it is valid."""
    if not isinstance(acc, dict):
        return acc
    return {**acc, **{k: of(t, acc[k]) for k, t in (("mode", ACCESS), ("perm", PERMS)) if k in acc}}


def _avatar(text):
    try:
        look = json.loads(text)
    except (TypeError, ValueError):
        return text
    if not isinstance(look, dict):
        return text
    new = {k: of(AVATAR.get(k, {}), v) for k, v in look.items()}
    return text if new == look else json.dumps(new, ensure_ascii=False, separators=(",", ":"))


def prefs(saved: dict) -> dict:
    """The preferences (the app's or a library's), with today's values."""
    out = {k: of(PREFS.get(k, {}), v) for k, v in saved.items()}
    if out.get("agent_avatar"):
        out["agent_avatar"] = _avatar(out["agent_avatar"])
    return out
