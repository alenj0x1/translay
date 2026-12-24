"""Language registry: everything that changes from one language to another, as data.

Each language says what the engines call it (Whisper, Opus-MT, FFmpeg) and how
it's named in the interface. Adding a language means adding an entry here (and its
text rules in `vt/textproc.py`, if it has any); the rest of the code doesn't name
languages.

  SOURCES   languages recognized in a video (what's spoken)
  TARGETS   languages translated and dubbed into (and in which the interface is shown)
  target()  the target chosen in Settings («Translate to»; by default, the app's language)

It translates when the video's language isn't the target and the person didn't choose «transcribe
only» (see `vt/store.py`).
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Lang:
    code: str   # ISO 639-1: the one used by Whisper, the API and the saved data
    name: str   # in Spanish («inglés»); for other interface languages, see NAMES
    iso3: str   # ISO 639-2/B: FFmpeg metadata and the multilingual Opus-MT tag (>>spa<<)
    tts: str    # name the voice engines expect


LANGS: dict[str, Lang] = {
    "en": Lang("en", "inglés", "eng", "English"),
    "es": Lang("es", "español", "spa", "Spanish"),
    "pt": Lang("pt", "portugués", "por", "Portuguese"),
    "it": Lang("it", "italiano", "ita", "Italian"),
    "ja": Lang("ja", "japonés", "jpn", "Japanese"),
    "ko": Lang("ko", "coreano", "kor", "Korean"),
}
SOURCES = ("en", "pt", "it", "ja", "ko", "es")
# their translator isn't downloaded with the profile (vt/modelset.py) but with the first video in that language:
# Japanese and Korean use MADLAD-400 3B (~3 GB), which nobody else needs
ON_DEMAND = ("ja", "ko")
TARGETS = ("es", "en", "pt")
DEFAULT_TARGET = "es"  # the one from before languages: what was saved without a target language is in Spanish
DEFAULT_SOURCE = "en"  # a video's language when it's unknown (data from before languages)

# each language's name in each interface language: NAMES[interface][language]
NAMES = {
    "es": {"en": "inglés", "es": "español", "pt": "portugués", "it": "italiano", "ja": "japonés", "ko": "coreano"},
    "en": {"en": "English", "es": "Spanish", "pt": "Portuguese", "it": "Italian", "ja": "Japanese", "ko": "Korean"},
    "pt": {"en": "inglês", "es": "espanhol", "pt": "português", "it": "italiano", "ja": "japonês", "ko": "coreano"},
}
# what each language calls itself (so it can be chosen without understanding the current one)
NATIVE = {"es": "Español", "en": "English", "pt": "Português", "it": "Italiano", "ja": "日本語", "ko": "한국어"}

# how a language model is asked to answer in each language (the prompts are in English)
PROMPT = {"es": "Latin American Spanish", "en": "English", "pt": "Brazilian Portuguese"}

_target = DEFAULT_TARGET
_ui = DEFAULT_TARGET


def ui() -> str:
    """The app's language (Settings › Language): the interface, the agent and the summaries."""
    return _ui


def set_ui(code: str) -> bool:
    global _ui
    if code not in TARGETS or code == _ui:
        return False
    _ui = code
    return True


def target() -> str:
    """Language currently translated and dubbed into (Settings › «Translate to»)."""
    return _target


def set_target(code: str) -> bool:
    """Changes the target. True if it changed."""
    global _target
    if code not in TARGETS or code == _target:
        return False
    _target = code
    return True


def is_target(code) -> bool:
    return code in TARGETS


def get(code: str | None) -> Lang:
    return LANGS[code if code in LANGS else DEFAULT_SOURCE]


def is_source(code) -> bool:
    return code in SOURCES


def name(code: str | None, ui: str = "es") -> str:
    """Name of the language in the interface language `ui` (lowercase where it's written that way)."""
    return NAMES.get(ui, NAMES["es"]).get(code) or get(code).name


def system() -> str:
    """The system's language, if it's one of the interface's (else English). On Windows, its display language."""
    import locale
    import sys

    code = ""
    if sys.platform == "win32":
        try:
            import ctypes

            buf = ctypes.create_unicode_buffer(85)
            if ctypes.windll.kernel32.GetUserDefaultLocaleName(buf, 85):
                code = buf.value
        except Exception:  # noqa: BLE001
            code = ""
    if not code:
        code = (locale.getlocale()[0] or "")
    code = code.replace("_", "-").split("-")[0].lower()
    return code if code in TARGETS else "en"
