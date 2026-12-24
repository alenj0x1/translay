"""Settings stored on the server (data/prefs.json).

A single place: the schema defines each preference (type, options, default
value, text) and the view builds the panel from it. To add a new
preference, just add an entry to SCHEMA and read it in the view.
"""

import threading
from pathlib import Path

from . import jsonio, langs, llm, summarize, values

# [key, title, description, icon, only in mode] — each section is a page of Settings. With the
# fifth value, the page only appears in that app mode (app_mode); ALT_SECTIONS: another title in the other
SECTIONS = [
    ["usage", "Usage", "Translate and dub, or just transcribe and summarize.", "sliders"],
    ["libraries", "Libraries", "Your libraries: each with its videos, collections, glossary and way of importing.", "library"],
    ["appearance", "Appearance", "How Translay looks in this library.", "sun"],
    ["video", "Playback", "Behavior when opening, finishing or adding videos during playback.", "video"],
    ["audio", "Audio and subtitles", "Audio and text shown over the video.", "speaker"],
    ["library", "Add and download", "What to do when adding videos and the YouTube session to download them.", "download"],
    ["agent", "Agent", "Each video's assistant: name, look, response style and model.", "agent"],
    ["export", "Export", "Location of exported files.", "download"],
    ["glossary", "Glossary", "Terms with a fixed translation or that are left as in the original.", "book", "translate"],
    ["access", "Access and API", "Access from other computers, API keys and webhooks.", "lock"],
    ["performance", "Performance", "Your computer, Translay's models and the GPU, RAM and CPU limits.", "spark"],
    ["storage", "Storage", "Space Translay uses and what you can free up.", "drive"],
    ["trash", "Trash", "Items deleted in the last 30 days. You can restore them.", "trash"],
]
SCHEMA = [
    # app mode: translate and dub, or only transcribe and summarize (nothing about translation or voice)
    {"key": "app_mode", "section": "usage", "label": "Use Translay to", "type": "choice", "default": "translate",
     "options": [["translate", "Translate and dub"], ["transcribe", "Transcribe and summarize"]]},
    # language (vt/langs.py): a single one for the interface, translation, agent and summaries; chosen at
    # the start (by default, the system's). "Translate to" separates it for translation and voice
    {"key": "language", "section": "usage", "label": "Language", "type": "choice", "default": "",
     "options": [["", "System@@theme"]] + [[c, langs.NATIVE[c]] for c in langs.TARGETS]},
    {"key": "target_lang", "section": "usage", "label": "Translate to", "type": "choice", "default": "",
     "options": [["", "The app language"]] + [[c, langs.NATIVE[c]] for c in langs.TARGETS]},
    # performance (vt/perf.py, web/js/perf.js): with its own screen, not in rows
    {"key": "perf_profile", "section": "_perf", "label": "Profile", "type": "choice", "default": "auto",
     "options": [["auto", "Automatic"], ["quality", "Maximum quality"], ["balanced", "Balanced"],
                 ["light", "Light"], ["subtitles", "Subtitles only"], ["light-subtitles", "Light subtitles"]]},
    {"key": "limit_vram_mb", "section": "_perf", "label": "VRAM", "type": "choice", "default": 0,
     "options": [[0, "No limit"], [1024, "1 GB"], [2048, "2 GB"], [3072, "3 GB"], [4096, "4 GB"], [5120, "5 GB"], [6144, "6 GB"], [7168, "7 GB"], [8192, "8 GB"], [10240, "10 GB"], [12288, "12 GB"], [16384, "16 GB"], [24576, "24 GB"]]},
    {"key": "limit_ram_mb", "section": "_perf", "label": "RAM", "type": "choice", "default": 0,
     "options": [[0, "No limit"], [2048, "2 GB"], [3072, "3 GB"], [4096, "4 GB"], [6144, "6 GB"], [8192, "8 GB"], [10240, "10 GB"], [12288, "12 GB"], [16384, "16 GB"], [24576, "24 GB"], [32768, "32 GB"], [49152, "48 GB"], [65536, "64 GB"]]},
    # how fast the NVIDIA card runs when processing, and how hot it gets (vt/gpuclock.py)
    {"key": "gpu_level", "section": "_perf", "label": "Graphics card use", "type": "range", "default": 3,
     "min": 1, "max": 5, "step": 1},
    {"key": "models_prune", "section": "_perf", "label": "Delete unused models", "type": "bool", "default": False},
    {"key": "limit_threads", "section": "_perf", "label": "Threads", "type": "choice", "default": 0,
     "options": [[0, "No limit"], [1, "1 thread"], [2, "2 threads"], [3, "3 threads"], [4, "4 threads"], [6, "6 threads"], [8, "8 threads"], [10, "10 threads"], [12, "12 threads"], [16, "16 threads"], [20, "20 threads"], [24, "24 threads"], [32, "32 threads"], [48, "48 threads"], [64, "64 threads"]]},
    # appearance: light or dark (web/css/tokens.css, web/js/theme.js)
    {"key": "theme_mode", "section": "appearance", "label": "Mode", "type": "choice", "default": "system",
     "options": [["system", "Follow system"], ["light", "Light@@color"], ["dark", "Dark"]]},
    {"key": "accent_color", "section": "appearance", "label": "Accent color", "type": "choice", "default": "#7d5ba6",
     "options": [["", "From theme"], ["#e4572e", "Coral"], ["#f3a712", "Amber"], ["#29bf12", "Green"], ["#00a5cf", "Sky blue"],
                 ["#7d5ba6", "Violet"], ["#e84f9b", "Pink"], ["#8d6e63", "Brown"]]},
    # the home background (web/js/home.js › homeLight): an ASCII scene in the theme colors (web/js/scenes.js)
    # or an image of your own
    {"key": "home_bg", "section": "appearance", "label": "Background", "type": "choice", "default": "translay",
     "options": [["translay", "Translay"], ["journey", "Journey"], ["moon", "Moon"], ["earth", "Earth"], ["clouds", "Clouds"],
                 ["sunset", "Sunset"], ["seabed", "Seabed"], ["reef", "Reef"], ["whale", "Whale"], ["jellyfish", "Jellyfish"],
                 ["abyss", "Abyss"], ["shipwreck", "Shipwreck"], ["spiders", "Spiders"], ["spiders and dog", "Spiders, Shade and Manchita"],
                 ["image", "Own image"]]},
    # the background scene (web/js/scenes.js) stops by itself to leave the computer to what matters
    {"key": "bg_pause_video", "section": "appearance", "label": "Pause when playing a video", "type": "bool", "default": True},
    {"key": "bg_pause_blur", "section": "appearance", "label": "Pause when the window is in the background", "type": "bool", "default": True},
    {"key": "home_bg_rev", "section": "_home", "label": "Home image", "type": "text", "default": "", "max": 20},
    # the first-run welcome (web/js/welcome.js) has been seen or skipped: it does not open again
    {"key": "welcomed", "section": "_home", "label": "Welcome", "type": "bool", "default": False},
    {"key": "accent_lib", "section": "appearance", "label": "Color of each library", "type": "bool", "default": False},
    # colors of the code shown in videos (web/js/codetheme.js): the transcript and the agent
    {"key": "code_theme", "section": "appearance", "label": "Code colors", "type": "choice", "default": "vscode-dark",
     "options": [["vscode-dark", "Visual Studio Code Dark"], ["one-dark", "One Dark"], ["catppuccin-mocha", "Catppuccin Mocha"],
                 ["catppuccin-latte", "Catppuccin Latte"], ["dracula", "Dracula"], ["monokai", "Monokai"], ["nord", "Nord"],
                 ["github-light", "GitHub Light"]]},
    {"key": "layout", "section": "video", "label": "Video view", "type": "choice", "default": "expanded",
     "options": [["expanded", "Expanded"], ["split", "Split"]]},
    {"key": "autoplay", "section": "video", "label": "Play when opening a video", "type": "bool", "default": True},
    {"key": "autoplay_next", "section": "video", "label": "Play next when finished", "type": "bool",
     "default": True},
    {"key": "wait_ready", "section": "video", "label": "Pause until ready", "type": "bool",
     "default": True},
    {"key": "add_while_watching", "section": "video", "label": "When adding a video while watching another",
     "type": "choice", "default": "next",
     "options": [["next", "Play next"], ["background", "Process in the background"],
                 ["open", "Open"]]},
    {"key": "ready_chip", "section": "video", "label": "Playback indicator", "type": "choice",
     "default": "auto",
     "options": [["auto", "Paused or with little headroom"], ["always", "Always"], ["never", "Never"]]},
    {"key": "audio", "section": "audio", "label": "Audio when opening a video", "type": "choice", "default": "es",
     "options": [["es", "Dubbed"], ["original", "Original"]]},
    # vt/separation.py: the background (music and effects) separated from the original voice, under the dubbed voice
    {"key": "bg_separate", "section": "audio", "label": "Background without the original voice", "type": "bool", "default": True},
    # vt/fit.py: translations that do not fit in their sentence's time are shortened when the video finishes
    {"key": "dub_fit", "section": "audio", "label": "Timed dubbing", "type": "bool", "default": True},
    {"key": "duck", "section": "audio", "label": "Original audio volume", "type": "choice",
     "default": "low", "options": [["silence", "Silence"], ["low", "Low"], ["medium", "Medium"]]},
    {"key": "sub_es", "section": "audio", "label": "Translated subtitles", "type": "bool", "default": True},
    {"key": "sub_orig", "section": "audio", "label": "Original subtitles@@of the video", "type": "bool", "default": True},
    # on-screen text (vt/screentext.py): what is written in the video, translated on top in the same place
    {"key": "screen_text", "section": "audio", "label": "Translated on-screen text", "type": "bool", "default": True},
    {"key": "import_mode", "section": "library", "label": "When adding", "type": "choice", "default": "translate",
     "options": [["translate", "Download and translate"], ["download", "Download only"]]},
    {"key": "download_what", "section": "library", "label": "What to download", "type": "choice", "default": "video",
     "options": [["video", "Video and audio"], ["audio", "Audio only (faster)"]]},
    {"key": "transcribe_lang", "section": "library", "label": "Only transcribe videos in",
     "type": "choice", "default": "",
     # from the language registry (vt/langs.py); "" = the language being translated to (what is already in it is not translated)
     "options": [["", "The language you translate into"]] + [[c, langs.NATIVE[c]] for c in langs.SOURCES]
                + [["none", "No other"]]},
    {"key": "download_order", "section": "library", "label": "Download order", "type": "choice",
     "default": "queue", "options": [["queue", "In queue order"], ["shuffle", "Shuffle"]]},
    # vt/appmute.py: on Windows 10 a window records the sound of the whole computer
    {"key": "rec_mute_others", "section": "library", "label": "Mute other apps when recording a window",
     "type": "bool", "default": False},
    {"key": "notify", "section": "library", "label": "Browser notifications", "type": "bool", "default": False},
    {"key": "lib_channels", "section": "library", "label": "Channels in the sidebar", "type": "bool",
     "default": True},
    # each video's agent (vt/agentsvc.py): its name, how it looks, how it answers and its model
    {"key": "agent_name", "section": "agent", "label": "Name", "type": "text", "default": "Translay", "max": 32},
    # the agent is a star you build to taste (web/js/star.js): JSON with eyes, mouth, cheeks and accessory
    {"key": "agent_avatar", "section": "agent", "label": "Avatar", "type": "text", "default": "", "max": 400},
    {"key": "agent_color", "section": "agent", "label": "Color", "type": "choice", "default": "",
     "options": [["", "From theme"], ["#e4572e", "Coral"], ["#f3a712", "Amber"], ["#29bf12", "Green"], ["#00a5cf", "Sky blue"],
                 ["#7d5ba6", "Violet"], ["#e84f9b", "Pink"], ["#8d6e63", "Brown"]]},
    {"key": "agent_tone", "section": "agent", "label": "Response style", "type": "text", "default": "", "max": 600,
     "multiline": True},
    {"key": "agent_model", "section": "agent", "label": "Model", "type": "choice", "default": "auto",
     "options": [["auto", "Automatic"]] + [[k, m.name] for k, m in llm.MODELS.items()]},
    {"key": "agent_device", "section": "agent", "label": "Device", "type": "choice", "default": "auto",
     "options": [["auto", "Automatic"], ["gpu", "Graphics card"], ["igpu", "Integrated"], ["cpu", "Processor"]]},
    # how much of the computer the agent uses for what it does on its own (summary, description, prepare): vt/agentsvc.py
    {"key": "agent_usage", "section": "agent", "label": "Computer usage", "type": "range", "default": 50,
     "min": 25, "max": 100, "step": 5, "stops": [25, 50, 75, 100], "unit": "%"},
    # summary (vt/summaries.py): manual with the Summarize button or when each video finishes processing
    {"key": "summary_mode", "section": "agent", "label": "Summarize", "type": "choice", "default": "auto",
     "options": [["manual", "Manually"], ["auto", "When processing each video"]]},
    # export on this computer: ask with the Windows dialog (in the last folder) or a fixed folder;
    # from another computer, the browser decides where it downloads
    {"key": "export_ask", "section": "export", "label": "When exporting", "type": "choice", "default": "ask",
     "options": [["ask", "Ask where to save"], ["folder", "Always save to a folder"]]},
    {"key": "export_dir", "section": "_export", "label": "Folder", "type": "path", "default": ""},
    {"key": "export_last_dir", "section": "_export", "label": "Last folder", "type": "path", "default": ""},
    {"key": "yt_session", "section": "library", "label": "Session for downloading", "type": "choice",
     "default": "none",
     "options": [["none", "None"], ["account", "Connected account"], ["firefox", "Firefox"], ["brave", "Brave"], ["chrome", "Chrome"],
                 ["edge", "Edge"], ["file", "cookies.txt file"]]},
]
# group (within its page) and description of each option
DETAILS = {
    "app_mode": ("", "Transcribe and summarize hides the translation and the voice. You can add or record videos, "
                     "read their transcript and generate summaries. What was already translated is kept."),
    "gpu_level": ("Performance", "From 1 to 5: minimum (with pauses), low, balanced (slows down at 60 °C), high (at "
                                 "65 °C) and maximum. The higher the level, the sooner videos finish and the hotter "
                                 "the card gets. Only on Windows, with a dedicated NVIDIA card."),
    "models_prune": ("Performance", "When restarting with another profile, deletes the models it doesn't use. Turns "
                                    "off after it's applied."),
    "theme_mode": ("Theme", "Light, dark or follow the system. Each library keeps its own mode."),
    "accent_color": ("Theme", "The color of buttons, progress and playback."),
    "home_bg": ("Background", "An animated scene made of characters, or an image of your own. It goes behind all the "
                         "screens."),
    "bg_pause_video": ("Background", "The scene stops while a video plays and resumes when you pause it."),
    "bg_pause_blur": ("Background", "The scene stops when you use another window and resumes when you return to Translay."),
    "accent_lib": ("Theme", "Use the color of the open library instead of the accent color."),
    "code_theme": ("Code", "The colors of the code, commands and comments written in the videos. Each theme "
                             "switches to its light or dark version with the app's mode."),
    "autoplay": ("When opening and finishing", "The video plays automatically when opened."),
    "autoplay_next": ("When opening and finishing", "When it ends, plays the next one in the collection or playlist."),
    "wait_ready": ("When opening and finishing", "If a part isn't dubbed yet, it pauses and resumes when it's ready."),
    "add_while_watching": ("During playback", "What to do with a link you import while watching another video."),
    "layout": ("View", "Expanded: a single large video with the transcript beside it. Split: original and "
                        "translated side by side."),
    "ready_chip": ("View", "The “ready to play” notice over the video."),
    "audio": ("Voice", "The audio each video starts with. You can change it at any time from the player."),
    "bg_separate": ("Voice", "Separates the music and effects from the original voice when a video finishes dubbing, "
                           "so the dubbed voice plays over the whole background without the original language "
                           "underneath. Needs the voice engine."),
    "dub_fit": ("Voice", "Each dubbed sentence goes at its natural pace. When a translation doesn't fit in the time "
                       "of the original sentence, once the video finishes the agent says it with fewer words and "
                       "that sentence is dubbed again, instead of speeding it up. Needs the agent on the graphics "
                       "card."),
    "duck": ("Voice", "Volume of the original audio under the dubbed voice, where the background isn't separated yet."),
    "sub_es": ("Subtitles", "The translation, at the bottom of the video."),
    "sub_orig": ("Subtitles", "The transcript in the original language, at the top of the video."),
    "screen_text": ("Subtitles", "Detects the text in the video (titles, signs, slides) and shows its translation "
                                  "on top, in the same place. Code, commands and links are left as they are; code "
                                  "comments are translated."),
    "transcribe_lang": ("When adding", "A video in this language is transcribed without translating or dubbing, in "
                                      "addition to those already in the language you translate into. Translay "
                                      "detects each video's language; it can be changed on each one."),
    "language": ("Language", "Translay's language: the interface, translation and voice, the agent and the summaries."),
    "target_lang": ("Language", "When you change it, videos are translated and dubbed into this language when you "
                              "open them. What was already translated into other languages is kept and comes back "
                              "if you choose it again."),
    "import_mode": ("When adding", "Translate and dub everything, or just download it (to watch it or export the "
                                  "original)."),
    "download_what": ("When adding", "Downloading only the audio is faster and takes less space. The video can be "
                                    "downloaded later."),
    "download_order": ("Downloads", "In shuffle mode, downloads come from the whole queue in varied order. "
                                    "Prioritized videos always go first."),
    "rec_mute_others": ("Record screen", "On Windows 10 a window records the sound of the whole computer. This "
                                           "mutes the other apps while you record and gives them their sound back "
                                           "when you finish. Windows 11 doesn't need it."),
    "notify": ("Notifications and view", "System notification when a download, a video or an export finishes."),
    "lib_channels": ("Notifications and view", "Show YouTube channels in the library sidebar."),
    "agent_name": ("Appearance", "Name shown on the video's tab and in the responses."),
    "agent_avatar": ("Appearance", "Build your agent: eyes, mouth and an accessory. It takes the color chosen below "
                                   "and thinks and answers with gestures."),
    "agent_color": ("Appearance", "Color of the avatar, the responses and the timestamps. “From theme” uses the "
                                  "app's accent color."),
    "agent_tone": ("Response style", "Free-form instruction about tone, length or audience. For example, "
                                          "“explain it to me like I'm a beginner, with examples” or “short answers "
                                          "in bullet points”."),
    "agent_model": ("Model", "Automatic uses the one that responds best on your computer (measured on GPU, "
                              "integrated graphics and CPU only). The list shows which ones are compatible with "
                              "your computer, how well they did in the lab and which are already downloaded. New "
                              "ones are downloaded here or with the first question. They are deleted in Storage."),
    "agent_device": ("Model", "Automatic uses the graphics card if it has free memory; otherwise, the integrated "
                               "graphics or the processor."),
    "agent_usage": ("Model", "What the agent does on its own (the summary, each video's description, getting ready "
                              "at startup) pauses between batches to leave the graphics card and the processor to "
                              "your other programs. With less, the rest of your computer runs smoother and this "
                              "takes longer. Your questions always run at full speed. Without a graphics card, it "
                              "also limits the processor cores it uses."),
    "summary_mode": ("Summary", "Manually, from “Generate the summary” in the agent's suggestions. When processing, "
                                "it's generated automatically after the transcript finishes (uses the GPU for a few "
                                "minutes per video)."),
    "export_ask": ("Where to save", "Ask opens the Windows dialog in the last folder used. From another computer, "
                                    "exported files are downloaded with the browser."),
    "yt_session": ("Session", "With your session, YouTube lets you download age-restricted videos and asks for fewer "
                             "verifications."),
}
# only in one app mode (the translation and voice ones do not appear when only transcribing)
ONLY = {k: "translate" for k in ("layout", "wait_ready", "ready_chip", "audio", "duck", "bg_separate", "dub_fit", "sub_es", "transcribe_lang",
                                 "screen_text")}
# other text in "transcribe" mode: {key: {"label", "desc", "options"}}
ALT = {
    "sub_orig": {"label": "Subtitles", "desc": "The transcript, over the video."},
    "import_mode": {"desc": "Transcribe everything you add, or just download it (to watch it or export the original).",
                    "options": [["translate", "Download and transcribe"], ["download", "Download only"]]},
}
ALT_SECTIONS = {"audio": ["Subtitles", "Text shown over the video."]}
# blocks of the Settings start page and of its sidebar (web/js/app.js › renderPrefsHome); "desktop" is the page
# that the desktop app adds (web/js/desktop.js)
SECTION_GROUPS = [
    ["General", ["usage", "appearance", "desktop"]],
    ["Watch", ["video", "audio", "agent"]],
    ["Videos", ["library", "export", "glossary"]],
    ["Libraries and access", ["libraries", "access"]],
    ["Computer", ["performance", "storage", "trash"]],
]
for _p in SCHEMA:
    _p["group"], _p["desc"] = DETAILS.get(_p["key"], ("", ""))
    if _p["key"] in ONLY:
        _p["only"] = ONLY[_p["key"]]
    if _p["key"] in ALT:
        _p["alt"] = ALT[_p["key"]]
_BY_KEY = {p["key"]: p for p in SCHEMA}


class Prefs:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self.listeners = []  # f(key, value) after each saved change
        self.values = {p["key"]: p["default"] for p in SCHEMA}
        # damaged and with no good copy (a power cut): it is set aside and the default values return (vt/jsonio.py)
        # held by another program: the app does not start (vt/jsonio.py · Unreadable) instead of saving on top
        saved = jsonio.load_or_fail(path, None, check=lambda d: isinstance(d, dict))[0]
        if saved is not None:
            saved.update(self._migrate(saved))
            for k, v in values.prefs(saved).items():
                if self._valid(k, v):
                    self.values[k] = v

    @staticmethod
    def _migrate(saved: dict) -> dict:
        """Old settings under another name: "theme" (a single value) becomes the light or
        dark mode; "sub_en" (English subtitles), "sub_orig" (those in the video's language); without
        "language", Spanish as always."""
        out = {}
        if isinstance(saved.get("agent_avatar"), str) and not saved["agent_avatar"].startswith("{"):
            out["agent_avatar"] = ""  # the old icon ("agent", "star"…): becomes the default star
        if saved and "language" not in saved:
            out["language"] = "es"  # from before languages: everything was in Spanish, even if the system is not
        if "sub_en" in saved and "sub_orig" not in saved:
            out["sub_orig"] = saved["sub_en"]
        old = saved.get("theme")
        if old and "theme_mode" not in saved:
            dark = old in ("oscuro", "claude-oscuro", "pink-noche", "cyberpunk", "cyberpunk-electrico", "matrix",
                           "matrix-ambar", "code", "contraste")
            out["theme_mode"] = "dark" if dark else "light"
        return out

    @staticmethod
    def _valid(key, value) -> bool:
        p = _BY_KEY.get(key)
        if p is None:
            return False
        if p["type"] == "bool":
            return isinstance(value, bool)
        if p["type"] == "path":  # a folder on this computer (chosen with the Windows dialog)
            return isinstance(value, str) and len(value) < 1000
        if p["type"] == "text":  # free text (the agent's name and tone)
            return isinstance(value, str) and len(value) <= p.get("max", 200)
        if p["type"] == "range":  # an amount (slider)
            return isinstance(value, (int, float)) and not isinstance(value, bool) and p["min"] <= value <= p["max"]
        return value in [o[0] for o in p["options"]]

    def set(self, key: str, value) -> bool:
        if not self._valid(key, value):
            return False
        with self._lock:
            self.values[key] = value
            jsonio.write_json(self.path, self.values)
        for f in self.listeners:
            f(key, value)
        return True

    @staticmethod
    def kind(key: str) -> str:
        return (_BY_KEY.get(key) or {}).get("type", "")

    def public(self) -> dict:
        """Schema and values for the view; the texts, in the app's language (vt/i18n.py)."""
        from . import i18n

        ui = self.ui_lang
        schema = [{**p, **{k: i18n.tree(p[k], ui) for k in ("label", "group", "desc", "alt") if k in p},
                   **({"options": [[o[0], i18n.t(o[1], ui)] + o[2:] for o in p["options"]]} if "options" in p else {})}
                  for p in SCHEMA]
        return {"type": "prefs", "sections": [s[:1] + i18n.tree(s[1:3], ui) + s[3:] for s in SECTIONS],
                "schema": schema, "values": dict(self.values), "alt_sections": i18n.tree(ALT_SECTIONS, ui),
                "groups": [[i18n.t(n, ui), keys] for n, keys in SECTION_GROUPS], "lang": ui}

    @property
    def ui_lang(self) -> str:
        """Language of the interface, the agent and the summaries: the chosen one or the system's."""
        return self.values.get("language") or langs.system()

    @property
    def target(self) -> str:
        """Language translated and dubbed to: "Translate to" or, otherwise, the app's."""
        return self.values.get("target_lang") or self.ui_lang

    @property
    def own_lang(self) -> str | None:
        """Besides the target, the language that is only transcribed ("Only transcribe videos in")."""
        v = self.values.get("transcribe_lang")
        return v if langs.is_source(v) else None

    @property
    def translating(self) -> bool:
        """Does the app translate and dub? In "Transcribe and summarize" there is no translation or voice."""
        return self.values.get("app_mode") != "transcribe"
