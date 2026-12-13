// Data for the docs diagrams (components/Diagram.astro), shared by the English and Spanish pages.
// Layouts are vertical where they would otherwise be wide, so the text keeps its size on a phone.
type Lang = "en" | "es";
const t = (lang: Lang, en: string, es: string) => (lang === "es" ? es : en);

// The page (in the desktop window or a browser) talks to the server over WebSocket; the queue runs
// the models on the GPU and asks the voice process for each line.
export const architecture = (lang: Lang) => ({
  width: 440,
  height: 880,
  label: t(lang,
    "The desktop app opens Translay's web page, which talks to the Python server over HTTP and WebSocket; the server's queue runs Whisper, Opus-MT and WeSpeaker on the GPU and asks the voice process, through pipes, for each line in Spanish.",
    "La app de escritorio abre la página web de Translay, que habla con el servidor en Python por HTTP y WebSocket; la cola del servidor corre Whisper, Opus-MT y WeSpeaker en la GPU y le pide al proceso de voz, por tuberías, cada frase en español."),
  groups: [
    { x: 10, y: 20, w: 420, h: 160, title: t(lang, "Window or browser", "Ventana o navegador"), icon: "app-window" },
    { x: 10, y: 270, w: 420, h: 350, title: t(lang, "Server · Python (vt/)", "Servidor · Python (vt/)"), icon: "server" },
    { x: 10, y: 690, w: 420, h: 170, title: t(lang, "Voice process (.venvs/)", "Proceso de voz (.venvs/)"), icon: "microphone" },
  ],
  nodes: [
    { id: "ui", x: 120, y: 100, icon: "browser", label: t(lang, "Web interface\n(web/)", "Interfaz web\n(web/)") },
    { id: "app", x: 320, y: 100, icon: "device-desktop", label: t(lang, "Desktop app\n(desktop/)", "App de escritorio\n(desktop/)") },
    { id: "http", x: 120, y: 360, icon: "plug-connected", label: t(lang, "HTTP + WebSocket\n(httpws.py)", "HTTP + WebSocket\n(httpws.py)") },
    { id: "queue", x: 120, y: 530, icon: "list-numbers", label: t(lang, "Queue\n(processor.py)", "Cola\n(processor.py)") },
    { id: "models", x: 320, y: 530, icon: "cpu", label: "Whisper · Opus-MT\nWeSpeaker" },
    { id: "voice", x: 120, y: 780, icon: "speakerphone", label: t(lang, "Cloned voice\n(OmniVoice)", "Voz clonada\n(OmniVoice)") },
  ],
  edges: [
    { from: "app", to: "ui", label: t(lang, "opens", "abre"), dashed: true },
    { from: "ui", to: "http", label: "WebSocket /ws" },
    { from: "http", to: "queue", label: t(lang, "session", "sesión") },
    { from: "queue", to: "models", label: "GPU" },
    { from: "queue", to: "voice", label: t(lang, "pipes (ipc.py)", "tuberías (ipc.py)") },
  ],
});

// One line of English becomes one line of Spanish in the speaker's voice.
export const pipeline = (lang: Lang) => ({
  width: 260,
  height: 930,
  label: t(lang,
    "Mono 16 kHz audio goes through voice detection, streaming recognition with Whisper, translation with Opus-MT, speaker diarization and the cloned voice with OmniVoice.",
    "El audio mono a 16 kHz pasa por la detección de voz, el reconocimiento en streaming con Whisper, la traducción con Opus-MT, la diarización y la voz clonada con OmniVoice."),
  nodes: [
    { id: "audio", x: 130, y: 55, icon: "wave-sine", label: t(lang, "Audio\n16 kHz mono", "Audio\n16 kHz mono") },
    { id: "vad", x: 130, y: 220, icon: "ear", label: t(lang, "Voice detection\n(vad.py)", "Detección de voz\n(vad.py)") },
    { id: "asr", x: 130, y: 385, icon: "messages", label: "Whisper\n(streaming.py)" },
    { id: "mt", x: 130, y: 550, icon: "language", label: "Opus-MT\n(translate.py)" },
    { id: "spk", x: 130, y: 715, icon: "users", label: t(lang, "Diarization\n(speakers.py)", "Diarización\n(speakers.py)") },
    { id: "tts", x: 130, y: 875, icon: "speakerphone", label: t(lang, "Cloned voice\n(dub.py)", "Voz clonada\n(dub.py)") },
  ],
  edges: [
    { from: "audio", to: "vad", label: t(lang, "30 ms frames", "tramas de 30 ms") },
    { from: "vad", to: "asr", label: t(lang, "speech", "voz") },
    { from: "asr", to: "mt", label: t(lang, "closed lines", "frases cerradas") },
    { from: "mt", to: "spk", label: t(lang, "Spanish text", "texto en español") },
    { from: "spk", to: "tts", label: t(lang, "voice reference", "referencia de voz") },
  ],
});

// The desktop app: first launch installs the runtime with uv; every launch starts the server and opens its page.
export const desktop = (lang: Lang) => ({
  width: 440,
  height: 620,
  label: t(lang,
    "On first launch the window installs Python environments with the bundled uv from pinned locks; on every launch it starts the hidden server, which prints its address, and the window opens Translay's page.",
    "La primera vez, la ventana instala los entornos de Python con el uv incluido a partir de locks fijados; cada vez, inicia el servidor oculto, que avisa su dirección, y la ventana abre la página de Translay."),
  groups: [
    { x: 10, y: 20, w: 420, h: 160, title: t(lang, "Desktop app · Tauri 2", "App de escritorio · Tauri 2"), icon: "app-window" },
    { x: 10, y: 260, w: 420, h: 170, title: t(lang, "App data (AppData)", "Datos de la app (AppData)"), icon: "folder" },
  ],
  nodes: [
    { id: "win", x: 120, y: 100, icon: "device-desktop", label: t(lang, "Window", "Ventana") },
    { id: "setup", x: 320, y: 100, icon: "download", label: t(lang, "Setup\n(uv + locks)", "Instalación\n(uv + locks)") },
    { id: "server", x: 120, y: 350, icon: "server", label: t(lang, "Server\n(run.py)", "Servidor\n(run.py)") },
    { id: "envs", x: 320, y: 350, icon: "brand-python", label: t(lang, "Python\nenvironments", "Entornos\nde Python") },
    { id: "page", x: 120, y: 550, icon: "browser", label: t(lang, "Translay page", "Página de Translay") },
  ],
  edges: [
    { from: "win", to: "setup", label: t(lang, "first time", "primera vez") },
    { from: "setup", to: "envs", label: t(lang, "creates", "crea") },
    { from: "envs", to: "server", label: t(lang, "runs", "corre") },
    { from: "win", to: "server", label: t(lang, "starts", "inicia") },
    { from: "server", to: "page", label: "127.0.0.1" },
  ],
});

// Languages: a new video has no language until Whisper detects it; then its mode decides whether it is
// translated (with the translator for that language) and dubbed, or only transcribed in its own language.
export const languages = (lang: Lang) => ({
  width: 440,
  height: 800,
  label: t(lang,
    "A new video has no language: Whisper detects it from the first seconds of speech. If the video is only transcribed, its transcript stays in its own language; if it is translated, the translator for its language pair turns it into text in the target language and the voice process dubs it.",
    "Un video nuevo no tiene idioma: Whisper lo detecta con los primeros segundos de voz. Si el video solo se transcribe, su transcripción queda en su idioma; si se traduce, el traductor de su par de idiomas lo pasa a texto en el idioma de destino y el proceso de voz lo dobla."),
  nodes: [
    { id: "new", x: 120, y: 60, icon: "movie", label: t(lang, "New video\n(no language)", "Video nuevo\n(sin idioma)") },
    { id: "detect", x: 120, y: 230, icon: "ear", label: t(lang, "Whisper detects\nthe language", "Whisper detecta\nel idioma") },
    { id: "mode", x: 120, y: 400, icon: "arrows-split", label: t(lang, "Translate or\nonly transcribe", "Traducir o\nsolo transcribir") },
    { id: "only", x: 340, y: 400, icon: "file-text", label: t(lang, "Transcript in\nits language", "Transcripción\nen su idioma") },
    { id: "mt", x: 120, y: 570, icon: "language", label: t(lang, "Translator for\nthe language pair", "Traductor del\npar de idiomas") },
    { id: "voice", x: 120, y: 740, icon: "speakerphone", label: t(lang, "Voice in the\ntarget language\n(dub.py)", "Voz en el idioma\nde destino\n(dub.py)") },
  ],
  edges: [
    { from: "new", to: "detect", label: t(lang, "first seconds of speech", "primeros segundos de voz") },
    { from: "detect", to: "mode", label: t(lang, "en · pt · it · ja · ko · es…", "en · pt · it · ja · ko · es…") },
    { from: "mode", to: "only", label: t(lang, "transcribe", "transcribir") },
    { from: "mode", to: "mt", label: t(lang, "translate", "traducir") },
    { from: "mt", to: "voice", label: t(lang, "target text", "texto traducido") },
  ],
});

// The summary: the transcript cut into chunks, the points of each chunk with their minute, and the overview.
export const summary = (lang: Lang) => ({
  width: 260,
  height: 765,
  label: t(lang,
    "The transcript is grouped into timed lines and cut into chunks; the summary model writes the important points of each chunk with their minute, and with all the points it writes what the video was about.",
    "La transcripción se agrupa en líneas con su minuto y se corta en tramos; el modelo de resumen escribe los puntos importantes de cada tramo con su minuto y, con todos los puntos, escribe de qué se trató el video."),
  nodes: [
    { id: "tr", x: 130, y: 55, icon: "messages", label: t(lang, "Transcript\n(original language)", "Transcripción\n(idioma original)") },
    { id: "chunks", x: 130, y: 220, icon: "layout-rows", label: t(lang, "Timed lines\nin chunks", "Líneas con minuto\nen tramos") },
    { id: "points", x: 130, y: 385, icon: "list-details", label: t(lang, "Points of\neach chunk", "Puntos de\ncada tramo") },
    { id: "overview", x: 130, y: 550, icon: "align-left", label: t(lang, "What it\nwas about", "De qué\nse trató") },
    { id: "saved", x: 130, y: 710, icon: "device-floppy", label: t(lang, "Saved with\nthe video", "Guardado con\nel video") },
  ],
  edges: [
    { from: "tr", to: "chunks", label: t(lang, "~1000 tokens", "~1000 tokens") },
    { from: "chunks", to: "points", label: t(lang, "Qwen3 · GPU or CPU", "Qwen3 · GPU o CPU") },
    { from: "points", to: "overview", label: t(lang, "all the points", "todos los puntos") },
    { from: "overview", to: "saved", label: "summary" },
  ],
});

// Screen recording sound: the browser brings only Windows' default output; while a window or the screen is
// recorded, the server records every output too and uses it wherever the browser's sound went silent.
export const captureSound = (lang: Lang) => ({
  width: 520,
  height: 720,
  label: t(lang,
    "The browser records the window or screen with the sound of Windows' default output, one part per second; the server records every audio output at the same time, one file each. When the video is put together, the stretches where the browser's sound is silent for 3 seconds or more get the backup's sound.",
    "El navegador graba la ventana o la pantalla con el sonido de la salida predeterminada de Windows, una parte por segundo; el servidor graba a la vez cada salida de audio, un archivo por salida. Al armar el video, los tramos en que el sonido del navegador está mudo 3 segundos o más llevan el sonido del respaldo."),
  nodes: [
    { id: "src", x: 130, y: 70, icon: "screen-share", label: t(lang, "Window or screen\n(default output)", "Ventana o pantalla\n(salida predeterminada)") },
    { id: "outs", x: 390, y: 70, icon: "headphones", label: t(lang, "Every output\n(speakers, headphones)", "Cada salida\n(parlantes, audífonos)") },
    { id: "rec", x: 130, y: 260, icon: "player-record", label: t(lang, "MediaRecorder\n(capture.js)", "MediaRecorder\n(capture.js)") },
    { id: "build", x: 130, y: 450, icon: "stack-2", label: t(lang, "Put together\n(capture.py)", "Armado\n(capture.py)") },
    { id: "sys", x: 390, y: 450, icon: "wave-sine", label: t(lang, "Backup sound\n(sysaudio.py)", "Sonido de respaldo\n(sysaudio.py)") },
    { id: "lib", x: 130, y: 650, icon: "movie", label: t(lang, "Video with sound\n+ queue", "Video con sonido\n+ cola") },
  ],
  edges: [
    { from: "src", to: "rec", label: t(lang, "picture + sound", "imagen + sonido") },
    { from: "rec", to: "build", label: t(lang, "1 s parts", "partes de 1 s") },
    { from: "outs", to: "sys", label: "WASAPI loopback" },
    { from: "sys", to: "build", label: "Opus" },
    { from: "build", to: "lib", label: t(lang, "silent ≥ 3 s → backup", "mudo ≥ 3 s → respaldo") },
  ],
});

// Timed dubbing (vt/dub.py + vt/fit.py): each line at its natural pace; the ones that don't fit are said with
// fewer words once the video finishes, and dubbed again.
export const timedDub = (lang: Lang) => ({
  width: 520,
  height: 900,
  label: t(lang,
    "While the video is processed, each sentence is translated sentence by sentence and dubbed at the voice's natural pace, so it can be watched at once. When it finishes, a final pass: the people are grouped again with the whole video in view and each gets one fixed voice; the agent's model reviews every translation with the sentences before it; the sentences that don't fit get versions that only drop filler, and one is used only if it keeps the meaning; whatever changed is dubbed again.",
    "Mientras el video se procesa, cada frase se traduce sola y se dobla al ritmo natural de la voz, para verlo ya. Al terminar, una pasada final: las personas se agrupan de nuevo con todo el video a la vista y cada una queda con una voz fija; el modelo del agente revisa cada traducción con las frases anteriores; para las que no caben escribe versiones que solo quitan relleno, y se usa una solo si conserva el sentido; lo que cambió se vuelve a doblar."),
  nodes: [
    { id: "draft", x: 260, y: 70, icon: "language", label: t(lang, "Draft while processing\n(translate.py, dub.py)", "Borrador mientras procesa\n(translate.py, dub.py)") },
    { id: "people", x: 260, y: 240, icon: "users", label: t(lang, "People and fixed voices\n(finish.py)", "Personas y voces fijas\n(finish.py)") },
    { id: "rev", x: 260, y: 410, icon: "sparkles", label: t(lang, "Faithful translation\n(agent, revise.py)", "Traducción fiel\n(agente, revise.py)") },
    { id: "fit", x: 260, y: 580, icon: "scale", label: t(lang, "On time, same meaning\n(fit.py)", "A tiempo, mismo sentido\n(fit.py)") },
    { id: "redub", x: 260, y: 790, icon: "player-play", label: t(lang, "What changed is dubbed again", "Se vuelve a doblar lo que cambió") },
  ],
  edges: [
    { from: "draft", to: "people", label: t(lang, "video done", "video terminado") },
    { from: "people", to: "rev" },
    { from: "rev", to: "fit", label: t(lang, "doesn't fit", "no cabe") },
    { from: "fit", to: "redub" },
  ],
});
