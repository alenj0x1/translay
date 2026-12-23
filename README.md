<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/translay-logo-oscuro.png">
    <img src="assets/translay-logo.png" alt="Translay" height="48">
  </picture>
</h1>

English | [Español](README.es.md)

Translate and dub videos between English, Spanish and Portuguese, and from Italian, Japanese and Korean, **in each person's own voice**, on your own machine and with your own GPU. Paste a YouTube link (or open a file) and watch it in your language: subtitles, an aligned transcript with the original and the translation, and a cloned voice synced to the picture. Or only transcribe it, in any language. Nothing leaves your machine except the YouTube downloads.

[![Version](https://img.shields.io/github/v/release/alenj0x1/translay?label=version)](https://github.com/alenj0x1/translay/releases/latest)
[![Documentation](https://img.shields.io/badge/docs-translay.alenj.dev-7d5ba6)](https://translay.alenj.dev/)
[![Windows](https://img.shields.io/badge/Windows-10%20%7C%2011-2a2d32)](https://github.com/alenj0x1/translay/releases/latest)
[![License: MIT](https://img.shields.io/badge/license-MIT-2f9e6a)](LICENSE)

**[Download for Windows](https://github.com/alenj0x1/translay/releases/latest)** · [Documentation](https://translay.alenj.dev/) · [Changelog](CHANGELOG.md)

<picture>
  <source media="(prefers-color-scheme: light)" srcset="docs/src/assets/capturas/reproductor-claro.webp">
  <img src="docs/src/assets/capturas/reproductor.webp" alt="Translay: a video dubbed into Spanish with subtitles and the aligned transcript">
</picture>

## Contents

- [What it does](#what-it-does)
- [Performance: what hardware you need](#performance-what-hardware-you-need)
- [How it works](#how-it-works)
- [Screenshots](#screenshots)
- [Install](#install)
- [Access, API and webhooks](#access-api-and-webhooks)
- [Your data](#your-data)
- [Documentation](#documentation) · [Development](#development) · [Structure](#structure)

## What it does

### Translation and dubbing

- **Two modes** (Ajustes › Uso, Settings › Use): **Traducir y doblar** (Translate and dub), or **Transcribir y resumir** (Transcribe and summarize) to record or upload classes and meetings and use their transcript and summaries, with nothing about translation or voice (those models aren't loaded either).
- **Recognition** with Whisper large-v3-turbo in streaming mode: the video is processed while you watch, starting from your playback position, and if you skip ahead, processing skips with you.
- **Languages**: English, Portuguese, Italian, Japanese, Korean and Spanish, **detected automatically** from the first seconds of speech. Any video can be **only transcribed**, in its own language, and a preference decides which language is only transcribed when detected (Spanish by default). One **language** choice sets the interface, the translation and the voice, the agent and the summaries (the system's by default), and «Translate a» can set the translation apart.
- **Translation** with a translator per language pair, chosen in the lab: Opus-MT big for English → Spanish, itc-itc for Portuguese ↔ Spanish (as good as MADLAD-3B and ten times faster) and Italian → Spanish and Portuguese, tc-big for English → Portuguese and tc-bible for Spanish, Portuguese and Italian → English, MADLAD-400 3B (Apache-2.0) for Japanese, Korean and the rest. Each video keeps its translation and voice per language. Custom layers for **Latin American Spanish**: it splits sentences, rewrites idioms before translating («call it a day», «pisou na bola») and fixes Peninsular Spanish («vídeo» → «video», «ordenador» → «computadora», «vosotros» → «ustedes»).
- **Who is speaking**: custom diarization (WeSpeaker voiceprint in ONNX + online clustering). 97.6% of sentences assigned to the right person across 12 test videos with 2 to 4 people, with and without noise.
- **Dubbing in each person's voice**: OmniVoice clones their voice from their best sentences (up to 8 s, cleaned with DeepFilterNet if noisy). Each sentence fits its slot (duration requested from the engine with WSOLA as a fallback, without changing pitch) and plays at the same volume as the original.
- **In sync**: median offset of 0.08 s between voice and picture.
- **Background without the original voice**: when a video finishes dubbing, its music and effects are separated from the voice (CDX23 on the GPU), and the dubbed voice plays over them: the original language is no longer heard underneath (from about −17 dB to between −34 and −59 dB in the test dialogues).
- **Final pass**: when a video finishes, the agent's model reads every translation again with what was said before and after, fixes misheard names and how each person addresses others, and shortens only the sentences that don't fit, without losing ideas. What changes is dubbed again (it needs the agent on the graphics card).
- **Finished work is never redone**: each video is identified by a fingerprint of its content. If the translation, the person or the voice engine changes, only those sentences are dubbed again.

### Player

- **Expanded** view (Spanish subtitle below, the original's above) or **split** view (original and translated side by side).
- **ES / EN** (or PT…) to switch from the Spanish voice to the original; the original stays in the background under the voice at the volume you choose.
- Speed from 0.75× to 2× without changing pitch, fullscreen, keyboard shortcuts.
- **«Preparando NN %» / «Listo para reproducir»** (Preparing NN% / Ready to play) indicator, computed from the real dubbing speed; it can pause by itself until there is voice ahead and resume on its own.
- **Aligned transcript** (original | Spanish) showing who speaks each sentence, per-sentence **comments** (marked on the progress bar) and click to jump.
- **Fix a sentence** right in the transcript (double-click): the new translation is kept even if the glossary or the translator changes, and **Rehacer voz** (Redo voice) dubs it in three takes to choose from.
- **Chapters** on the progress line, taken from the summary, with the current one next to the time.
- **Summary** of what the video was about, with all its important points and their minute (click to jump), made on your computer with Qwen3 (4B, 1.7B or 0.6B, chosen for your hardware); on demand or for every video.
- **People**: name each one, choose their voice (their own, another person's from the video, or a **saved person** from the library) and listen to their reference.
- **Up next** (the collection or playlist you opened it from) with autoplay of the next video, and a **floating thumbnail** when you go back to the library.

### Add and queue

- **YouTube**: videos, `shorts/`, `live/`, playlists (imported as a collection and updated when you paste them again), several links mixed with text, or a **CSV with thousands of links**. Paste a link anywhere on the page.
- **Files from your machine**: videos and audio, by dragging them onto the page.
- **Record the screen**: a tab, a window or the whole screen. On Windows 11 a window brings only its app's sound (on Windows 10 the other apps can be muted while it records). A recording is never lost: if the page or the app closes, the server puts together what it received.
- **One «Agregar» (Add) button** that learns what you use most in this browser (paste a link, upload files, record the screen or paste several links); its ▾ always shows every way to add.
- Add **straight into a collection or category**, **«Solo descargar»** (Download only; doesn't use the GPU) or **«Solo el audio»** (Audio only; faster, and the video is downloaded later if needed).
- **A single server-side queue** that survives reloading or closing the tab: first the video you are watching, then prioritized items, then the rest. Pause, **«Priorizar»** (Prioritize), and a dedicated screen with states (Descargando, Procesando, En cola, Con error, Listos… — Downloading, Processing, Queued, Failed, Done).
- **Careful downloads**: one at a time, spaced out, in order or at random; if YouTube asks you to verify you're not a bot, it pauses for 20 min without flagging errors and continues in careful mode. Connect your YouTube account once (its own browser profile, encrypted cookies, renewed automatically), or use `cookies.txt` or the installed browser.
- **Browser notifications** when a download, a video, the queue or an export finishes.

### Library

- **Home page** with **«Seguir viendo»** (Continue watching) and a row per collection; custom and automatic **collections** (Recientes, Todos, one per channel and per YouTube category — Recent, All) with each channel's real avatar and banner.
- **Multiple libraries**, each in its own folder (another drive, for example), with its own videos, collections, glossary, people, theme and import settings. **«Mover a…»** (Move to…) moves the files; **«Abrir carpeta»** (Open folder) adds an existing library.
- **Search** videos by title or channel, collections and channels by name, and everything that is said (original, translation and comments, ignoring accents), in separate groups.
- **Glossary** per library: terms that are not translated or are always translated the same way; when you change it, what is already done is re-translated and the voice is redone.
- **Multi-select** to open, process, export, move or delete; context menu everywhere.
- **Videos already processed**: **«Mejorar doblaje»** (Improve dubbing) gives them the final pass without processing them again, and **«Volver a transcribir»** (Transcribe again) redoes one from its audio, keeping your comments, corrections, names and voices.
- **30-day trash**: deleting videos, or emptying or deleting a library, can be undone right away or restored later, with their translations, voices, downloads and collections. Emptying and deleting a library require typing its name.
- Banners and badges with a **dot field** in its own color per collection and library; light and dark mode (per library); phone-friendly interface.

### Desktop app

- **Windows installer**, no administrator rights needed. The first time you open it, the app installs the server and the voice engine by itself (packages pinned with their SHA-256 hash) and shows progress on the button; then it opens Translay in its own window. It tells you when there is a new version on GitHub and opens its download (automatic checking can be turned off).
- **Custom title bar** that follows the light or dark theme, with Settings and the theme switch as icons.
- **Live subtitles over any window**: a strip at the bottom of the screen with the live translation of whatever the computer is playing (video calls, games, streams). Clicks go through it; a handle that appears on hover moves it, and nothing it hears is saved.
- Optional **system tray** so the queue keeps working with the window closed (when it finishes, Translay quits); a single instance; the server, its models and everything it launches close with the app, so nothing keeps using the GPU or RAM.
- **Your library wherever you want** (by default `Videos\Translay`), chosen at install time and changeable later.
- **Save report** (Settings › Performance): every error leaves one line in the app's log, and one button writes a diagnostics report to Downloads, without your user name, tokens or keys, to attach to a bug report.

### Export

| Option | Format |
|---|---|
| Translated video | MP4 with the Spanish voice as the main track, the original as the second track (tagged with its language), and Spanish and original subtitles |
| Translated / original audio | M4A, MP3 or Opus |
| Original video | MP4 |
| Spanish / original subtitles | SRT |
| Spanish / original text, in paragraphs | TXT |
| Bilingual transcript with people and comments | TXT |
| Summary | TXT |

From the player, a card, an entire collection or a selection. On your computer it asks where to save (it remembers the last folder) or uses a fixed folder; from another device, several files go in a `.zip`. If the video isn't ready yet, the export waits (and sends it to the queue if needed).

## Performance: what hardware you need

Translay adapts to your machine. On startup it detects the NVIDIA GPU (with `nvidia-smi`), VRAM, RAM and CPU, and picks the most complete **profile** that can be watched live. Everything is shown and changed in **Ajustes › Rendimiento** (Settings › Performance). On machines with unified memory, such as NVIDIA DGX Spark, GPU memory is the system RAM ([details](https://translay.alenj.dev/how-it-works/gpu-and-idle/#unified-memory-dgx-spark)).

### Profiles

| Profile | Recognition | Translator | Voice | Peak VRAM | Committed RAM | For |
|---|---|---|---|---|---|---|
| **Máxima calidad** (Maximum quality) | large-v3-turbo fp16, beam 5 | opus-big | Cloned, 16 steps | ~4.6 GB | ~12 GB | 8 GB GPU or more |
| **Equilibrado** (Balanced) | large-v3-turbo int8 | opus-big int8 | Cloned, 8 steps | ~3.5 GB | ~11 GB | 6 GB GPU |
| **Ligero** (Light) | small int8, beam 3 | opus-base int8 | Cloned, 8 steps | ~3.3 GB | ~10.7 GB | 4 GB GPU |
| **Solo subtítulos** (Subtitles only) | large-v3-turbo int8 | opus-big | No voice | ~1.9 GB | ~3.5 GB | 2 GB GPU |
| **Subtítulos ligeros** (Light subtitles) | small int8, beam 3 | opus-base int8 | No voice | ~0.6 GB | ~2.2 GB | No GPU |

The translator shown is the one for English; Portuguese and Italian use Opus-MT itc-itc in every profile and only one translator is on the GPU at a time. The light profiles (Whisper `small`) lose more accuracy in Portuguese than in English.

The cloned voice needs a GPU: on the CPU it runs at 0.01× to 0.04× (unusable). Without a GPU, Translay produces subtitles and transcripts.

### Measured speed

These are not estimates: they were measured through the same path as the queue, on emulated machines with real VRAM, RAM and CPU limits ([hardware labs](tools/lab/)), over 90 s of a podcast with cafeteria noise. "2.2×" = it processes 2.2 seconds of video per second of wall-clock time; 1× or more is enough to watch live. In bold, what automatic mode picks.

| Machine | Quality | Balanced | Light | Subtitles | Light subtitles |
|---|---|---|---|---|---|
| 8 GB GPU | **2.2×** | 2.7× | 2.5× | 7.3× | 6.7× |
| 6 GB GPU | 0.94× | **2.5×** | 2.3× | 7.2× | 6.2× |
| 4 GB GPU | 0.54× | 0.89× | **1.3×** | 7.2× | 6.1× |
| 2 GB GPU | 0.25× | 0.46× | 0.47× | **3.4×** | 5.2× |
| No GPU, 8 threads | 0.02× | 0.03× | 0.04× | 0.3× | **1.2×** |

Each profile's card says whether it **runs well** (1.5× or more), is **borderline** (live with a few seconds of waiting) or is **strained** (fine for leaving in the queue, not for watching live), how long a video of the length you choose takes ("10 min of video → ~5 min") and whether it has voice. Switching profiles restarts Translay by itself in a few seconds and whatever was being processed resumes. The `--model`, `--compute-type`, `--beam`, `--translator`, `--voice` and `--device` options take precedence over the profile.

### VRAM, RAM and CPU limits

To leave room for other programs (a game, a video editor):

- **VRAM**: the automatic profile picks models that fit within that limit.
- **RAM**: a cap for Translay and its voice process together; whatever doesn't fit goes to disk (slower, but it doesn't crash).
- **CPU threads**: how many it can use.

RAM and threads apply **immediately, without restarting**. On Windows they use a *Job Object* and a per-process memory cap, without administrator rights; in Docker, the container's `--memory` and `--cpus` (Translay reads the cgroup limits).

### Warnings

Performance explains why something is slow and what to do: the chosen profile is strained on this machine (and which one would be better); it doesn't fit entirely in VRAM and the driver spills into shared memory (some sentences go from 0.3 s to 15–40 s); not enough RAM; a limit that is too low; and, live, voice sentences taking much longer than normal, little free RAM, or another program using almost all the VRAM.

### Memory and idle

The models occupy the GPU only while something is being processed. Measured on an 8 GB RTX 4060 with "Máxima calidad":

| Situation | VRAM |
|---|---|
| Processing (recognition, translation and voice) | ~5.6 GB |
| After 45 s idle: models move to RAM, back in ~1 s | ~1 GB |
| After 2 min: the voice process shuts down | ~110 MB |

Recognition, translation and voice take turns on the GPU in order of arrival (adding up their peaks overflowed 8 GB), and the CTranslate2 (400 MB) and torch (2.5 GB) caches have caps so memory doesn't grow out of control.

## How it works

```text
16 kHz audio → voice detection → streaming Whisper (detects the language) → translator for that language + glossary → who speaks → OmniVoice → voice in place
```

- **Server** in Python (`vt/`) with its own HTTP + WebSocket on asyncio, no framework. Whisper and the translator run on CTranslate2; the voice runs in its own process with torch (`.venvs/omnivoice`).
- **Interface** in HTML, CSS and JavaScript with no framework (`web/`): the browser sends the audio that is playing and instantly receives sentences, translations and voices; the server queue processes the rest.
- **Data** in JSON and WAV in each library's folder, written atomically with a backup copy.

The details (VAD, streaming local agreement, anti-hallucination rules, voice references, duration, loudness, re-dubbing) are in [Pipeline](https://translay.alenj.dev/how-it-works/pipeline/) and [Voice and cloning](https://translay.alenj.dev/how-it-works/voice/).

## Screenshots

| | |
|---|---|
| ![Home page of a library](docs/src/assets/capturas/inicio.webp) | ![The Libraries screen: the open library featured with its character pattern and the others as cards](docs/src/assets/capturas/bibliotecas.webp) |
| ![A YouTube channel's collection](docs/src/assets/capturas/coleccion.webp) | ![Split view: original and translated](docs/src/assets/capturas/dividido.webp) |
| ![The video's people with their voice](docs/src/assets/capturas/personas.webp) | ![Queue with states and downloads](docs/src/assets/capturas/cola.webp) |
| ![Adding several links](docs/src/assets/capturas/importar.webp) | ![Exporting video, audio and subtitles](docs/src/assets/capturas/exportar.webp) |
| ![Search across transcripts](docs/src/assets/capturas/busqueda.webp) | ![Light mode](docs/src/assets/capturas/inicio-claro.webp) |

Screenshots from a test instance with public-domain videos from NASA and NOAA.

## Install

### Windows: the desktop app

1. Download `Translay_<version>_x64-setup.exe` from the [latest release](https://github.com/alenj0x1/translay/releases/latest) and open it.
2. Open **Translay**, choose where to store your library and click **Instalar** (Install).

The app ships with Python, ffmpeg, Node.js and uv, and installs the rest by itself (about 7.5 GB, plus 6 GB of models the first time it opens; the Portuguese and Italian translator, about 0.8 GB, is downloaded the first time a Portuguese or Italian video is translated, and the Japanese and Korean one, MADLAD-400 3B, about 3 GB, with the first Japanese or Korean video). Details: [Installation](https://translay.alenj.dev/getting-started/install/).

| | |
|---|---|
| System | 64-bit Windows 10 or 11. |
| GPU | NVIDIA. With 8 GB, everything at maximum quality; with 6 or 4 GB, cloned voice with lighter models; with 2 GB or no GPU, subtitles only (see [Performance](#performance-what-hardware-you-need)). |
| RAM | ~12 GB free for dubbing with voice; ~4 GB for subtitles only. |
| Disk | ~15 GB for environments and models, plus whatever your videos take up. |

### With Docker (NVIDIA GPU)

```sh
git clone https://github.com/alenj0x1/translay.git && cd translay
cp .env.example .env          # y cambia TRANSLAY_OWNER_PASSWORD
docker compose up -d --build
```

Open http://localhost:8765. The first time it downloads the models (~6 GB). Details: [Docker](https://translay.alenj.dev/getting-started/docker/).

### From source (Windows or Linux)

You need Python 3.11+, [uv](https://docs.astral.sh/uv/), ffmpeg and Node.js 20+ on your `PATH`.

```sh
git clone https://github.com/alenj0x1/translay.git && cd translay
pip install -r requirements.txt
uv venv -p 3.11 .venvs/omnivoice
uv pip install -p .venvs/omnivoice/Scripts/python.exe --torch-backend=cu128 omnivoice deepfilternet soundfile
python run.py
```

On Linux, the engine's Python is at `.venvs/omnivoice/bin/python`. It opens http://127.0.0.1:8765. Options: `python run.py --help` ([Command line](https://translay.alenj.dev/reference/cli/)). Details: [From source](https://translay.alenj.dev/getting-started/from-source/) and [Your first video](https://translay.alenj.dev/getting-started/first-video/).

## Access, API and webhooks

- **Owner and guests**: from the same machine you are the owner without a password; from other machines on the network you sign in with the owner's password. Each library can be private, password-protected or public, with view or import permission, and has its own `/b/<library>` link.
- **REST API** at `/api/v1` with read or write keys, for one library or all: libraries, videos, search, queue, import and export. See [API](https://translay.alenj.dev/integrations/api/).
- **Webhooks** signed with HMAC-SHA256, with retries, filtered by library and event (`video.procesado`, `exportacion.lista`, `cola.terminada`, `youtube.bloqueo`…). See [Webhooks](https://translay.alenj.dev/integrations/webhooks/).
- **Security**: passwords hashed with scrypt and hashed tokens; the WebSocket and anything that changes state require the `Origin` to be the app itself; protection against *DNS rebinding*; a new token on every sign-in and a maximum of 10 failed attempts every 10 minutes; library files are never served as pages. See [Access](https://translay.alenj.dev/integrations/access/).

## Your data

Everything stays on your machine: the data folder (`data/` from source, or the one you chose in the app; queue, preferences, YouTube session, list of libraries) and each library's folder (`library.json`, transcripts, downloads, voices, people, glossary and its trash). None of it goes into git. See [Data on disk](https://translay.alenj.dev/how-it-works/data/).

## Documentation

All of how it works (usage guide, desktop app, performance, architecture, pipeline, GPU, data, API, webhooks and development) is at **https://translay.alenj.dev/** (also in Spanish), a Starlight site that lives in [`docs/`](docs/) and is published automatically on every change. To view it locally:

```sh
cd docs
npm install
npm run dev        # http://localhost:4321
```

The reference tables (startup options, preferences, events and API routes) are generated from the code at build time, and the changelog page comes from [CHANGELOG.md](CHANGELOG.md) (and [CHANGELOG.es.md](CHANGELOG.es.md) in Spanish).

## Development

```sh
git config core.hooksPath .githooks     # validates the commit convention
python -m pytest tests                  # tests without a GPU
npm --prefix desktop ci && npm --prefix desktop run build   # installer (Node.js + Rust)
```

- Commits use [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/) in English, with a body that details every change: `feat(queue): prioritize from the card`. See [CONTRIBUTING.md](CONTRIBUTING.md).
- Every change updates its documentation page (in English and Spanish) and "Unreleased" / «Sin publicar» in both changelogs.
- Versions with `python scripts/release.py X.Y.Z` ([Releases](https://translay.alenj.dev/development/releases/)).
- Measurement: `tools/eval_pipeline.py` (recognition and who speaks), `tools/eval_translation.py`, `tools/eval_tts.py` and the hardware labs in `tools/lab/` (`TRANSLAY_EMULATE` emulates a smaller machine). See [Testing and evaluation](https://translay.alenj.dev/development/testing/).

## Structure

| | |
|---|---|
| `vt/` | Server: its own HTTP + WebSocket, recognition, translation, voice, queue, library, trash, performance, API |
| `web/` | Interface (HTML, layered CSS and framework-free JS) |
| `desktop/` | Windows desktop app (Tauri 2) and installer |
| `tools/` | Evaluation, command-line dubbing and hardware labs |
| `tests/` | Tests without a GPU |
| `docs/` | Documentation (Astro + Starlight) |
| `scripts/` | Version releases |
| `data/` | Your library, voices and preferences (not in git) |

## Credits

> **Dubbing is for non-commercial use.** Translay's code is MIT, but the weights of the voice engine ([OmniVoice](https://huggingface.co/k2-fsa/OmniVoice)) are CC-BY-NC: they can't be used to dub videos for a monetized channel, for clients or inside a paid service. The app downloads them from Hugging Face; they are not part of this repository.

Translay uses third-party models and tools as its engines, each under its own license: [faster-whisper](https://github.com/SYSTRAN/faster-whisper) and Whisper, [Opus-MT](https://github.com/Helsinki-NLP/Opus-MT) (the Portuguese and Italian model, [OPUS-MT itc-itc](https://github.com/Helsinki-NLP/Tatoeba-Challenge) by Helsinki-NLP, is CC-BY-4.0), [OmniVoice](https://github.com/k2-fsa/OmniVoice), [WeSpeaker](https://github.com/wenet-e2e/wespeaker), [DeepFilterNet](https://github.com/Rikorose/DeepFilterNet) and [yt-dlp](https://github.com/yt-dlp/yt-dlp). The installer includes [uv](https://github.com/astral-sh/uv) (MIT or Apache-2.0), Python from [python-build-standalone](https://github.com/astral-sh/python-build-standalone) (PSF), [FFmpeg](https://ffmpeg.org/) (build by [Gyan Doshi](https://www.gyan.dev/ffmpeg/builds/), GPL-3.0) and [Node.js](https://nodejs.org/) (MIT), with their licenses in the installation's `tools` folder. The app uses [Tauri](https://tauri.app/) and the [Plus Jakarta Sans](https://github.com/tokotype/PlusJakartaSans) font (SIL OFL 1.1).

## License

[MIT](LICENSE). Third-party models and tools keep their own licenses.
