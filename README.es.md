<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/translay-logo-dark.png">
    <img src="assets/translay-logo.png" alt="Translay" height="48">
  </picture>
</h1>

[English](README.md) | Español

Traduce y dobla videos entre inglés, español y portugués, y desde el italiano, el japonés y el coreano, **con la voz de cada persona**, en tu propio equipo y con tu GPU. Pega un enlace de YouTube (o abre un archivo) y míralo en tu idioma: subtítulos, transcripción alineada con el original y la traducción, y voz clonada sincronizada con la imagen. O solo transcríbelo, en cualquier idioma. Nada sale de tu equipo salvo las descargas de YouTube.

[![Versión](https://img.shields.io/github/v/release/alenj0x1/translay?label=versi%C3%B3n)](https://github.com/alenj0x1/translay/releases/latest)
[![Documentación](https://img.shields.io/badge/docs-translay.alenj.dev-7d5ba6)](https://translay.alenj.dev/es/)
[![Windows](https://img.shields.io/badge/Windows-10%20%7C%2011-2a2d32)](https://github.com/alenj0x1/translay/releases/latest)
[![Licencia: MIT](https://img.shields.io/badge/licencia-MIT-2f9e6a)](LICENSE)

**[Descargar para Windows](https://github.com/alenj0x1/translay/releases/latest)** · [Documentación](https://translay.alenj.dev/es/) · [Cambios](CHANGELOG.es.md)

<picture>
  <source media="(prefers-color-scheme: light)" srcset="docs/src/assets/screenshots/es/player-light.webp">
  <img src="docs/src/assets/screenshots/es/player.webp" alt="Translay: video doblado al español con subtítulos y la transcripción alineada">
</picture>

## Contenido

- [Qué hace](#qué-hace)
- [Rendimiento: qué equipo necesitas](#rendimiento-qué-equipo-necesitas)
- [Cómo funciona](#cómo-funciona)
- [Capturas](#capturas)
- [Instalar](#instalar)
- [Acceso, API y webhooks](#acceso-api-y-webhooks)
- [Tus datos](#tus-datos)
- [Documentación](#documentación) · [Desarrollo](#desarrollo) · [Estructura](#estructura)

## Qué hace

### Traducción y doblaje

- **Dos modos** (Ajustes › Uso): **Traducir y doblar**, o **Transcribir y resumir** para grabar o subir clases y reuniones y usar su transcripción y sus resúmenes, sin nada de traducción ni voz (tampoco se cargan esos modelos).
- **Reconocimiento** con Whisper large-v3-turbo en streaming: el video se procesa mientras lo ves, desde tu punto de reproducción, y si saltas, el procesamiento salta contigo.
- **Idiomas**: inglés, portugués, italiano, japonés, coreano y español, **detectados solos** con los primeros segundos de voz. Cualquier video se puede **solo transcribir**, en su idioma, y una preferencia decide qué idioma solo se transcribe al detectarlo (español, si no la cambias). Una sola elección de **idioma** define la interfaz, la traducción y la voz, el agente y los resúmenes (el del sistema, por defecto), y «Traducir a» puede separar la traducción.
- **Traducción** con un traductor por par de idiomas, elegido en el laboratorio: Opus-MT big para inglés → español, itc-itc para portugués ↔ español (tan bueno como MADLAD-3B y diez veces más rápido) e italiano → español y portugués, tc-big para inglés → portugués y tc-bible para español, portugués e italiano → inglés, MADLAD-400 3B (Apache-2.0) para el japonés, el coreano y el resto. Cada video guarda su traducción y su voz por idioma. Capas propias para **español latinoamericano**: separa oraciones, reescribe modismos antes de traducir («call it a day», «pisou na bola») y corrige lo peninsular («vídeo» → «video», «ordenador» → «computadora», «vosotros» → «ustedes»).
- **Quién habla**: diarización propia (huella de voz WeSpeaker en ONNX + agrupamiento en línea). 97,6 % de frases con la persona correcta en 12 videos de prueba con 2 a 4 personas, con y sin ruido.
- **Doblaje con la voz de cada persona**: OmniVoice clona su voz a partir de sus mejores frases (hasta 8 s, limpiadas con DeepFilterNet si tienen ruido). Cada frase calza en su espacio (duración pedida al motor y WSOLA de respaldo, sin cambiar el tono) y suena al mismo volumen que el original.
- **Sincronizada**: desfase mediano de 0,08 s entre la voz y la imagen.
- **Fondo sin la voz original**: al terminar de doblar un video, su música y sus efectos se separan de la voz (CDX23 en la GPU) y la voz doblada suena sobre ellos: ya no se oye el idioma original debajo (de unos −17 dB a entre −34 y −59 dB en los diálogos de prueba).
- **Pasada final**: al terminar un video, el modelo del agente relee todas las traducciones con lo que se dijo antes y después, corrige los nombres mal oídos y el trato de cada persona, y acorta solo las frases que no caben, sin perder ideas. Lo que cambia se vuelve a doblar (necesita el agente en la tarjeta gráfica).
- **Lo hecho no se rehace**: cada video se reconoce por una huella de su contenido. Si cambia la traducción, la persona o el motor de voz, solo esas frases se vuelven a doblar.

### Reproductor

- Vista **ampliada** (subtítulo en español abajo, el del original arriba) o **dividida** (original y traducido lado a lado).
- **ES / EN** (o PT…) para pasar de la voz en español al original; el original queda de fondo bajo la voz al volumen que elijas.
- Velocidad de 0,75× a 2× sin cambiar el tono, pantalla completa, atajos de teclado.
- Indicador **«Preparando NN %» / «Listo para reproducir»** calculado con la velocidad real del doblaje; puede pausar solo hasta que haya voz por delante y seguir solo.
- **Transcripción alineada** (original | español) con quién habla cada frase, **comentarios** por frase (marcados en la línea de avance) y clic para saltar.
- **Corregir una frase** ahí mismo en la transcripción (doble clic): la traducción nueva se conserva aunque cambien el glosario o el traductor, y **Rehacer voz** la dobla en tres tomas para elegir.
- **Capítulos** en la línea de avance, tomados del resumen, con el actual junto a la hora.
- **Resumen** de qué se trató el video, con todos sus puntos importantes y su minuto (clic para saltar), hecho en tu equipo con Qwen3 (4B, 1.7B o 0.6B, según tu equipo); al pedirlo o para cada video.
- **Personas**: ponle nombre a cada una, elige su voz (la suya, la de otra persona del video o una **persona guardada** en la biblioteca) y escucha su referencia.
- **Siguientes** (la colección o playlist desde donde abriste) con reproducción automática del próximo, y **miniatura flotante** al volver a la biblioteca.

### Agregar y cola

- **YouTube**: videos, `shorts/`, `live/`, playlists (se importan como colección y se actualizan al volver a pegarlas), varios enlaces mezclados con texto o un **CSV con miles de enlaces**. Pega un enlace en cualquier parte de la página.
- **Archivos de tu equipo**: videos y audios, arrastrándolos a la página.
- **Grabar la pantalla**: una pestaña, una ventana o toda la pantalla. En Windows 11 una ventana trae solo el sonido de su app (en Windows 10 se pueden silenciar las demás apps mientras graba). Una grabación nunca se pierde: si la página o la app se cierran, el servidor arma lo que recibió.
- **Un solo botón «Agregar»** que aprende lo que más usas en este navegador (pegar un enlace, subir archivos, grabar la pantalla o pegar varios enlaces); su ▾ siempre muestra todas las formas de agregar.
- Agregar **directo a una colección o categoría**, «Solo descargar» (sin usar la GPU) o «Solo el audio» (más rápido; el video se baja después si hace falta).
- **Una sola cola en el servidor** que sobrevive a recargar o cerrar la pestaña: primero el video que ves, después lo priorizado, después el resto. Pausa, «Priorizar», pantalla propia con estados (Descargando, Procesando, En cola, Con error, Listos…).
- **Descargas cuidadosas**: una a la vez, espaciadas, en orden o al azar; si YouTube pide verificar que no eres un bot, pausa 20 min sin marcar errores y sigue en modo cuidadoso. Conecta tu cuenta de YouTube una vez (perfil de navegador propio, cookies cifradas, se renueva sola), o usa `cookies.txt` o el navegador instalado.
- **Avisos del navegador** al terminar una descarga, un video, la cola o una exportación.

### Biblioteca

- **Portada** con «Seguir viendo» y filas por colección; **colecciones** propias y automáticas (Recientes, Todos, una por canal y por categoría de YouTube) con avatar y banner reales de cada canal.
- **Varias bibliotecas**, cada una en su carpeta (otro disco, por ejemplo), con sus videos, colecciones, glosario, personas, tema y forma de importar. «Mover a…» lleva los archivos; «Abrir carpeta» agrega una biblioteca existente.
- **Búsqueda** de videos por título o canal, de colecciones y canales por nombre, y de todo lo que se dice (original, traducción y comentarios, sin importar tildes), en grupos separados.
- **Glosario** por biblioteca: términos que no se traducen o que siempre se traducen igual; al cambiarlo, se re-traduce lo ya hecho y se rehace la voz.
- **Selección múltiple** para abrir, procesar, exportar, mover o eliminar; menú contextual en todo.
- **Videos ya procesados**: «Mejorar doblaje» les da la pasada final sin procesarlos de nuevo, y «Volver a transcribir» rehace uno desde su audio conservando tus comentarios, correcciones, nombres y voces.
- **Papelera de 30 días**: eliminar videos, vaciar o eliminar una biblioteca se puede deshacer al momento o restaurar después, con sus traducciones, voces, descargas y colecciones. Vaciar y eliminar una biblioteca piden escribir su nombre.
- Banners y distintivos con un **campo de puntos** de su color por colección y biblioteca; modo claro y oscuro (por biblioteca); interfaz adaptada al celular.

### App de escritorio

- **Instalador para Windows**, sin permisos de administrador. Al abrir por primera vez, la app instala sola el servidor y el motor de voz (paquetes fijados con su huella SHA-256) y muestra el avance en el botón; luego abre Translay en su propia ventana. Te avisa cuando hay una versión nueva en GitHub y abre su descarga (la búsqueda automática se puede apagar).
- **Barra de título propia** que sigue el tema claro u oscuro, con Ajustes y el cambio de tema como íconos.
- **Subtítulos en vivo sobre cualquier ventana**: una franja abajo de la pantalla con la traducción en vivo de lo que suena en el equipo (videollamadas, juegos, transmisiones). Los clics la atraviesan; una manija que aparece al pasar el mouse la mueve, y nada de lo que escucha se guarda.
- **Bandeja del sistema** opcional para que la cola siga trabajando con la ventana cerrada (al terminar, Translay se cierra); una sola instancia; el servidor, sus modelos y todo lo que lanza se cierran con la app, así nada sigue usando la GPU ni la RAM.
- **Tu biblioteca donde quieras** (por defecto `Videos\Translay`), elegida al instalar y cambiable después.
- **Guardar informe** (Ajustes › Rendimiento): cada error deja una línea en el registro de la app, y un botón escribe un informe de diagnóstico en Descargas, sin tu nombre de usuario, tokens ni claves, para adjuntarlo al reportar un problema.

### Exportar

| Opción | Formato |
|---|---|
| Video traducido | MP4 con la voz en español como pista principal, el original como segunda pista (marcado con su idioma) y subtítulos en español y del original |
| Audio traducido / original | M4A, MP3 u Opus |
| Video original | MP4 |
| Subtítulos en español / del original | SRT |
| Texto en español / del original, en párrafos | TXT |
| Transcripción bilingüe con personas y comentarios | TXT |
| Resumen | TXT |

Desde el reproductor, una tarjeta, una colección entera o una selección. En tu equipo pregunta dónde guardar (recuerda la última carpeta) o usa una carpeta fija; desde otro equipo, varios archivos van en un `.zip`. Si el video aún no está listo, la exportación espera (y lo manda a la cola si hace falta).

## Rendimiento: qué equipo necesitas

Translay se adapta al equipo. Al arrancar detecta la GPU NVIDIA (con `nvidia-smi`), la VRAM, la RAM y la CPU, y elige el **perfil** más completo que se puede ver en vivo. Todo se ve y se cambia en **Ajustes › Rendimiento**. En equipos con memoria unificada, como NVIDIA DGX Spark, la memoria de la GPU es la RAM del sistema ([detalle](https://translay.alenj.dev/es/how-it-works/gpu-and-idle/#memoria-unificada-dgx-spark)).

### Perfiles

| Perfil | Reconocimiento | Traductor | Voz | VRAM pico | RAM comprometida | Para |
|---|---|---|---|---|---|---|
| **Máxima calidad** | large-v3-turbo fp16, beam 5 | opus-big | Clonada, 16 pasos | ~4,6 GB | ~12 GB | GPU de 8 GB o más |
| **Equilibrado** | large-v3-turbo int8 | opus-big int8 | Clonada, 8 pasos | ~3,5 GB | ~11 GB | GPU de 6 GB |
| **Ligero** | small int8, beam 3 | opus-base int8 | Clonada, 8 pasos | ~3,3 GB | ~10,7 GB | GPU de 4 GB |
| **Solo subtítulos** | large-v3-turbo int8 | opus-big | Sin voz | ~1,9 GB | ~3,5 GB | GPU de 2 GB |
| **Subtítulos ligeros** | small int8, beam 3 | opus-base int8 | Sin voz | ~0,6 GB | ~2,2 GB | Sin GPU |

El traductor que se muestra es el del inglés; el portugués y el italiano usan Opus-MT itc-itc en todos los perfiles y solo un traductor está en la GPU a la vez. Los perfiles ligeros (Whisper `small`) pierden más precisión en portugués que en inglés.

La voz clonada necesita GPU: en la CPU va de 0,01× a 0,04× (inviable). Sin GPU, Translay hace subtítulos y transcripción.

### Velocidad medida

No son estimaciones: se midieron con el mismo camino que la cola, en equipos emulados con límites reales de VRAM, RAM y CPU ([labs de hardware](tools/lab/)), sobre 90 s de un podcast con ruido de cafetería. «2,2×» = procesa 2,2 segundos de video por segundo de reloj; 1× o más alcanza para verlo en vivo. En negrita, lo que elige el modo automático.

| Equipo | Calidad | Equilibrado | Ligero | Subtítulos | Subtítulos ligeros |
|---|---|---|---|---|---|
| GPU de 8 GB | **2,2×** | 2,7× | 2,5× | 7,3× | 6,7× |
| GPU de 6 GB | 0,94× | **2,5×** | 2,3× | 7,2× | 6,2× |
| GPU de 4 GB | 0,54× | 0,89× | **1,3×** | 7,2× | 6,1× |
| GPU de 2 GB | 0,25× | 0,46× | 0,47× | **3,4×** | 5,2× |
| Sin GPU, 8 hilos | 0,02× | 0,03× | 0,04× | 0,3× | **1,2×** |

Cada perfil dice en su tarjeta si **va bien** (1,5× o más), está **al límite** (en vivo con unos segundos de espera) o va **forzado** (sirve para dejarlo en la cola, no para verlo en vivo), cuánto tarda un video del largo que elijas («10 min de video → ~5 min») y si tiene voz. Cambiar de perfil reinicia Translay solo en unos segundos y lo que se procesaba se retoma. Las opciones `--model`, `--compute-type`, `--beam`, `--translator`, `--voice` y `--device` ganan sobre el perfil.

### Límites de VRAM, RAM y CPU

Para dejarle espacio a otros programas (un juego, un editor de video):

- **VRAM**: el perfil automático elige modelos que entren en ese límite.
- **RAM**: tope para Translay y su proceso de voz juntos; lo que no entra pasa al disco (más lento, pero no se cae).
- **Hilos de la CPU**: cuántos puede usar.

La RAM y los hilos se aplican **al momento, sin reiniciar**. En Windows usan un *Job Object* y un tope de memoria por proceso, sin permisos de administrador; en Docker, `--memory` y `--cpus` del contenedor (Translay lee los límites de cgroups).

### Avisos

Rendimiento explica por qué algo va lento y qué hacer: el perfil elegido va forzado en este equipo (y cuál conviene); no entra entero en la VRAM y el driver desborda a la memoria compartida (algunas frases pasan de 0,3 s a 15–40 s); falta RAM; un límite demasiado bajo; y en vivo, frases de voz que tardan mucho más de lo normal, poca RAM libre u otro programa usando casi toda la VRAM.

### Memoria y reposo

Los modelos ocupan la GPU solo mientras se procesa algo. Medido en una RTX 4060 de 8 GB con «Máxima calidad»:

| Situación | VRAM |
|---|---|
| Procesando (reconocimiento, traducción y voz) | ~5,6 GB |
| Tras 45 s sin uso: modelos a la RAM, vuelven en ~1 s | ~1 GB |
| Tras 2 min: se cierra el proceso de voz | ~110 MB |

Reconocimiento, traducción y voz se turnan en la GPU por orden de llegada (sumar sus picos desbordaba 8 GB), y los cachés de CTranslate2 (400 MB) y torch (2,5 GB) tienen tope para que la memoria no crezca sin control.

## Cómo funciona

```text
audio 16 kHz → detección de voz → Whisper en streaming (detecta el idioma) → traductor de ese idioma + glosario → quién habla → OmniVoice → voz en su lugar
```

- **Servidor** en Python (`vt/`) con HTTP + WebSocket propios sobre asyncio, sin framework. Whisper y el traductor corren sobre CTranslate2; la voz, en su propio proceso con torch (`.venvs/omnivoice`).
- **Interfaz** en HTML, CSS y JavaScript sin framework (`web/`): el navegador manda el audio que suena y recibe frases, traducciones y voces al instante; la cola del servidor procesa lo demás.
- **Datos** en JSON y WAV en la carpeta de cada biblioteca, escritos de forma atómica con copia de respaldo.

El detalle (VAD, acuerdo local del streaming, reglas contra alucinaciones, referencias de voz, duración, sonoridad, re-doblaje) está en [Pipeline](https://translay.alenj.dev/es/how-it-works/pipeline/) y [Voz y clonación](https://translay.alenj.dev/es/how-it-works/voice/).

## Capturas

| | |
|---|---|
| ![Portada de una biblioteca](docs/src/assets/screenshots/es/home.webp) | ![La pantalla de Bibliotecas: la abierta destacada con su patrón de caracteres y las demás en tarjetas](docs/src/assets/screenshots/es/libraries.webp) |
| ![Colección de un canal de YouTube](docs/src/assets/screenshots/es/collection.webp) | ![Vista dividida: original y traducido](docs/src/assets/screenshots/es/split.webp) |
| ![Personas del video con su voz](docs/src/assets/screenshots/es/people.webp) | ![Cola con estados y descargas](docs/src/assets/screenshots/es/queue.webp) |
| ![Agregar varios enlaces](docs/src/assets/screenshots/es/import.webp) | ![Exportar video, audio y subtítulos](docs/src/assets/screenshots/es/export.webp) |
| ![Búsqueda en las transcripciones](docs/src/assets/screenshots/es/search.webp) | ![Modo claro](docs/src/assets/screenshots/es/home-light.webp) |

Capturas de una instancia de prueba con videos de dominio público de la NASA y la NOAA.

## Instalar

### Windows: la app de escritorio

1. Descarga `Translay_<versión>_x64-setup.exe` de la [última versión](https://github.com/alenj0x1/translay/releases/latest) y ábrelo.
2. Abre **Translay**, elige dónde guardar tu biblioteca y pulsa **Instalar**.

La app trae Python, ffmpeg, Node.js y uv, e instala sola el resto (unos 7,5 GB, más 6 GB de modelos la primera vez que abre; el traductor del portugués y el italiano, unos 0,8 GB, se descarga la primera vez que se traduce un video en portugués o italiano, y el del japonés y el coreano, MADLAD-400 3B, unos 3 GB, con el primer video en japonés o coreano). Detalle: [Instalación](https://translay.alenj.dev/es/getting-started/install/).

| | |
|---|---|
| Sistema | Windows 10 u 11 de 64 bits. |
| GPU | NVIDIA. Con 8 GB, todo en máxima calidad; con 6 o 4 GB, voz clonada con modelos más livianos; con 2 GB o sin GPU, solo subtítulos (ver [Rendimiento](#rendimiento-qué-equipo-necesitas)). |
| RAM | ~12 GB libres para el doblaje con voz; ~4 GB para solo subtítulos. |
| Disco | ~15 GB para entornos y modelos, más lo que ocupen tus videos. |

### Con Docker (GPU NVIDIA)

```sh
git clone https://github.com/alenj0x1/translay.git && cd translay
cp .env.example .env          # y cambia TRANSLAY_OWNER_PASSWORD
docker compose up -d --build
```

Abre http://localhost:8765. La primera vez descarga los modelos (~6 GB). Detalle: [Docker](https://translay.alenj.dev/es/getting-started/docker/).

### Desde el código (Windows o Linux)

Necesitas Python 3.11+, [uv](https://docs.astral.sh/uv/), ffmpeg y Node.js 20+ en el `PATH`.

```sh
git clone https://github.com/alenj0x1/translay.git && cd translay
pip install -r requirements.txt
uv venv -p 3.11 .venvs/omnivoice
uv pip install -p .venvs/omnivoice/Scripts/python.exe --torch-backend=cu128 omnivoice deepfilternet soundfile
python run.py
```

En Linux, el Python del motor está en `.venvs/omnivoice/bin/python`. Se abre http://127.0.0.1:8765. Opciones: `python run.py --help` ([Línea de comandos](https://translay.alenj.dev/es/reference/cli/)). Detalle: [Desde el código](https://translay.alenj.dev/es/getting-started/from-source/) y [Tu primer video](https://translay.alenj.dev/es/getting-started/first-video/).

## Acceso, API y webhooks

- **Dueño e invitados**: desde el mismo equipo eres el dueño sin contraseña; desde otros equipos de la red se entra con la contraseña del dueño. Cada biblioteca puede ser privada, con contraseña o pública, con permiso de ver o de importar, y tiene su enlace `/b/<biblioteca>`.
- **API REST** en `/api/v1` con claves de lectura o escritura, para una biblioteca o todas: bibliotecas, videos, búsqueda, cola, importar y exportar. Ver [API](https://translay.alenj.dev/es/integrations/api/).
- **Webhooks** firmados con HMAC-SHA256, con reintentos, filtrados por biblioteca y evento (`video.procesado`, `exportacion.lista`, `cola.terminada`, `youtube.bloqueo`…). Ver [Webhooks](https://translay.alenj.dev/es/integrations/webhooks/).
- **Seguridad**: contraseñas con scrypt y tokens con hash; el WebSocket y lo que cambia algo exigen que el `Origin` sea la propia app; protección contra *DNS rebinding*; token nuevo en cada inicio de sesión y máximo de 10 intentos fallidos cada 10 minutos; los archivos de las bibliotecas nunca se sirven como páginas. Ver [Acceso](https://translay.alenj.dev/es/integrations/access/).

## Tus datos

Todo queda en tu equipo: la carpeta de datos (`data/` desde el código, la que elegiste en la app; cola, preferencias, sesión de YouTube, lista de bibliotecas) y la carpeta de cada biblioteca (`library.json`, transcripciones, descargas, voces, personas, glosario y su papelera). Nada de eso entra en git. Ver [Datos en disco](https://translay.alenj.dev/es/how-it-works/data/).

## Documentación

Todo el funcionamiento (guía de uso, app de escritorio, rendimiento, arquitectura, pipeline, GPU, datos, API, webhooks y desarrollo) está en **https://translay.alenj.dev/es/** (también en inglés), un sitio Starlight que vive en [`docs/`](docs/) y se publica solo en cada cambio. Para verlo en local:

```sh
cd docs
npm install
npm run dev        # http://localhost:4321
```

Las tablas de referencia (opciones de arranque, preferencias, eventos y rutas de la API) se generan desde el código al compilar, y la página de cambios sale de [CHANGELOG.es.md](CHANGELOG.es.md) (y de [CHANGELOG.md](CHANGELOG.md) en inglés).

## Desarrollo

```sh
git config core.hooksPath .githooks     # valida la convención de commits
python -m pytest tests                  # pruebas sin GPU
npm --prefix desktop ci && npm --prefix desktop run build   # instalador (Node.js + Rust)
```

- Commits con [Conventional Commits](https://www.conventionalcommits.org/es/v1.0.0/) en inglés, con un cuerpo que detalla cada cambio: `feat(queue): prioritize from the card`. Ver [CONTRIBUTING.md](CONTRIBUTING.md).
- Cada cambio actualiza su página de la documentación (en inglés y español) y «Sin publicar» / «Unreleased» en los dos changelogs.
- Versiones con `python scripts/release.py X.Y.Z` ([Versiones](https://translay.alenj.dev/es/development/releases/)).
- Medición: `tools/eval_pipeline.py` (reconocimiento y quién habla), `tools/eval_translation.py`, `tools/eval_tts.py` y los labs de hardware de `tools/lab/` (`TRANSLAY_EMULATE` emula un equipo menor). Ver [Pruebas y evaluación](https://translay.alenj.dev/es/development/testing/).

## Estructura

| | |
|---|---|
| `vt/` | Servidor: HTTP + WebSocket propios, reconocimiento, traducción, voz, cola, biblioteca, papelera, rendimiento, API |
| `web/` | Interfaz (HTML, CSS por capas y JS sin framework) |
| `desktop/` | App de escritorio para Windows (Tauri 2) e instalador |
| `tools/` | Evaluación, doblaje por línea de comandos y labs de hardware |
| `tests/` | Pruebas sin GPU |
| `docs/` | Documentación (Astro + Starlight) |
| `scripts/` | Liberar versiones |
| `data/` | Tu biblioteca, voces y preferencias (no va a git) |

## Créditos

> **El doblaje es para uso no comercial.** El código de Translay es MIT, pero los pesos del motor de voz ([OmniVoice](https://huggingface.co/k2-fsa/OmniVoice)) son CC-BY-NC: no se pueden usar para doblar videos de un canal monetizado, para clientes ni dentro de un servicio de pago. La app los descarga de Hugging Face; no son parte de este repositorio.

Translay usa como motores modelos y herramientas de terceros, cada uno con su licencia: [faster-whisper](https://github.com/SYSTRAN/faster-whisper) y Whisper, [Opus-MT](https://github.com/Helsinki-NLP/Opus-MT) (el modelo del portugués y el italiano, [OPUS-MT itc-itc](https://github.com/Helsinki-NLP/Tatoeba-Challenge) de Helsinki-NLP, es CC-BY-4.0), [OmniVoice](https://github.com/k2-fsa/OmniVoice), [WeSpeaker](https://github.com/wenet-e2e/wespeaker), [DeepFilterNet](https://github.com/Rikorose/DeepFilterNet) y [yt-dlp](https://github.com/yt-dlp/yt-dlp). El instalador incluye [uv](https://github.com/astral-sh/uv) (MIT o Apache-2.0), Python de [python-build-standalone](https://github.com/astral-sh/python-build-standalone) (PSF), [FFmpeg](https://ffmpeg.org/) (compilación de [Gyan Doshi](https://www.gyan.dev/ffmpeg/builds/), GPL-3.0) y [Node.js](https://nodejs.org/) (MIT), con sus licencias en la carpeta `tools` de la instalación. La app usa [Tauri](https://tauri.app/) y la fuente [Plus Jakarta Sans](https://github.com/tokotype/PlusJakartaSans) (SIL OFL 1.1).

## Licencia

[MIT](LICENSE). Los modelos y herramientas de terceros conservan sus propias licencias.
