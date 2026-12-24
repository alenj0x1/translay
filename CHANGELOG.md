# Changelog

All notable changes to Translay. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow [Semantic Versioning](https://semver.org/).

The same entries in Spanish: [CHANGELOG.es.md](https://github.com/alenj0x1/translay/blob/main/CHANGELOG.es.md). Changes waiting for the next version sit under **Unreleased** at the top (this section only exists while there are some, and the docs site doesn't show it); `scripts/release.py` turns it into the new version.

## 1.20.0 · 2026-12-24

### Added

- The API reports states in English in `status`, what a collection is in `type` and who can enter a library in `visibility`. `mode` and `quality` accept `translate`, `download`, `high`, `medium` and `low`. The fields and values from before still work.
- New webhooks receive event names and values in English. The ones you already had keep the Spanish names until you check **Receive event names in English** when editing them.
- The documentation shows the app in the language of each page.

### Changed

- The desktop app's folder is now `%LOCALAPPDATA%\dev.alenj0x1.translay`. The one you had is renamed the first time you open this version, with your settings and what was installed, so nothing is downloaded again.
- The addresses of the queue and Settings are now `#/queue` and `#/settings/…`.
- All the code is in English, with its texts in language catalogs, so anyone can read it and collaborate. Your settings, queue, conversations, access and API keys are converted when Translay opens. A check stops Spanish from coming back in, and the [contributing guide](https://github.com/alenj0x1/translay/blob/main/CONTRIBUTING.md) explains it.

### Security

- The installer no longer carries any personal data of whoever builds it: neither in the app's identifier nor in the paths the compiler leaves inside.

### Fixed

- Changing the app's language updates everything at once: the hints in search and link fields, the YouTube buttons, the diagnostics report, the main library's name and the first-run wizard kept the previous language.
- The short description under a video's title is written again in the app's language when you change it. It stayed in the one it was first written in.
- With the app in English and no other language chosen under Translate to, Translay downloaded and loaded a 3 GB translator it never used, which could fill an 8 GB graphics card when it opened. It now prepares only translators it uses.
- Letters such as p and g were cut at the bottom in the library's name and in some titles.
- Searching transcripts underlines what you searched for. It colored other words of each sentence instead.
- The queue showed the title of another section after changing the language, and the name of the language you listen in stayed as it was.
- Some messages came out in Spanish whatever the language: an unsupported file format, a page without permission, a video that wasn't found and an export waiting for a dub.
- The notice shown when you drag files over the window appeared in English in every language.
- In the first-run wizard, the address to open Translay from a phone appears as soon as it is known.

## 1.19.1 · 2026-12-24

### Fixed

- The profiles in Performance take the graphics card use into account: whether they can be watched live, how they perform and how long they take to start. If the level you chose isn't enough to watch live, a warning says which one is.
- The Graphics card use slider keeps the keyboard focus when the page refreshes its data.
- The graphics card's temperature no longer splits into two lines.

## 1.19.0 · 2026-12-24

### Added

- You choose how hard your graphics card works, in Settings › Performance › Graphics card use. The slider goes from Minimum to Maximum, and as you move it you see how much of the card is in use, how long a video takes and the temperature to expect. It applies at once, even halfway through a video. On Windows, with a dedicated NVIDIA card.
- Performance shows the graphics card's temperature.
- In every settings slider, the Home and End keys jump to its lowest and highest value.

### Changed

- The card now works at Balanced unless you choose otherwise: it slows down on reaching 60 °C, so it runs cooler than in 1.18.7 and takes a bit longer. 4 minutes of an interview take 150 s, against 118 at Maximum and 197 before the card's speed was raised (RTX 4060).

### Fixed

- Letters such as g, p and q were cut off at the bottom in the dropdown lists.

## 1.18.7 · 2026-12-23

### Performance

- The queue finishes a video in a third to half less time on a dedicated NVIDIA card: 45 s of an interview went from 27.3 to 18.2 s and of a live session, from 29.6 to 15.4 s (RTX 4060). The driver took the work for idle time and left the card at half speed; now it keeps its speed while it recognizes, translates and makes the voice, also for a video you watch while it is processed. The card gets warmer while it works.

## 1.18.6 · 2026-12-23

### Security

- A guest who can import in one library could change videos of another one they can only view, or use the computer to process them. The same could happen with a playlist or an uploaded file, which could even replace a video's file. The server now always checks the library the action is for.
- A guest no longer receives notices about videos of libraries they can't see, and any request the server doesn't know is denied to guests.
- A guest with import permission can't replace the file of a video that already has one, rename it when opening it or add to your collections. Nor can they continue or start again a screen recording of yours.
- A guest who can only view could leave a video with an impossible position, and the library stopped loading for everyone. Those values are ignored, and a library that already has one opens again.
- A library folder made by someone else can no longer make Translay read, move or delete files outside it. Its trash could name any folder of the computer, and that folder was deleted the next time the app opened. Everything such a folder brings is now checked when it is opened, and a file posing as a video can't make the app open others.
- A library you open with "Open folder" comes in private: the folder no longer decides who can see it. It is kept on your computer, so two computers that share a folder each choose theirs. The first time you open this version your libraries keep the access they had, except one whose disk is away or whose folder another computer already updated: those come in private.
- A new library with the name of one you removed no longer inherits its API keys or sessions.
- A web address could make Windows connect to a shared folder on another computer, even from a page open in the browser and without signing in. Those addresses are now refused before touching the disk.

### Fixed

- A translation corrected by hand is kept in four more cases: after switching to another target language and back (also if the sentence was recognized again meanwhile), when the video's spoken language is changed (like your comments, it moves to the new sentences), when a sentence is recognized again on top of it (if the new one says quite a bit more, your text stays there as a comment), and when an earlier version had already lost its mark.
- Correcting a sentence while its voice was being generated could leave the previous voice for good. It is now dubbed again, also if you close the tab.
- Switching the target language while sentences were being translated could save them in the previous language.
- Exported video and audio say the last sentence whole even if the video ends first, and a voice more than 5 s late hurries more. A sentence with a damaged voice file no longer stops the export.
- Player: a sentence redone while it was playing no longer makes the previous ones play again.
- Correcting a sentence no longer waits for a save in progress, and if it couldn't be saved because the sentence was redone meanwhile, it says so.
- Moving a video to another library, or sending it to the trash and bringing it back, while a tab had it open could leave an empty transcript that later replaced the good one. A correction made after the move is saved, and one made in the middle of it says it wasn't.
- Moving, deleting and bringing back the same video at the same time could split its files between two libraries. Only the first one goes ahead, and the others say the video is being moved.
- One damaged or strange library no longer stops the app from opening: the others open, and that one stays in the list.
- Strange voice data in a video no longer leaves the dubbing waiting forever.
- Bringing a video back from the trash keeps its files when one of them can't go back to its place.
- The queue no longer processes a video while it is being moved, which lost the work.
- A screen recording is moved, deleted and brought back with everything it had received: a deleted one could come back by itself.
- Two video ids that differ only in upper or lower case no longer share a file on Windows.
- Comments stay when their sentence is recognized again.
- Deleting a video while it was being saved could leave its transcript behind.

## 1.18.5 · 2026-12-23

### Performance

- Final pass: dubbing the sentences again takes about a fifth less time on NVIDIA cards (24 sentences, from 21.0 to 16.9 s on an RTX 4060). The card's clock now stays up for the voice too, not only for the model.

## 1.18.4 · 2026-12-23

### Fixed

- A translation corrected by hand is no longer lost. If you corrected a sentence while the app was translating it again (a video opened after changing the translator, or a glossary being applied), the automatic translation arrived later and replaced yours.

## 1.18.3 · 2026-12-23

### Performance

- Final pass: reviewing the translations takes about a third less time on NVIDIA cards (from 155 to 102 s over 115 sentences on an RTX 4060). The driver left the card at little more than half its speed while the model worked; now its clock stays up during that work, and the desktop stays smoother too.

## 1.18.2 · 2026-12-23

### Fixed

- Player: in a quick exchange between people, every dubbed reply is heard whole. When the voice fell more than 1.5 s behind, a short reply or the first words of a sentence were skipped.
- Player: the end of a sentence is no longer heard twice. It happened after a sentence said faster to catch up with the picture, in most dubbed videos.
- Player: changing the speed while the voice is behind continues the sentence from where it was.

## 1.18.1 · 2026-12-23

### Fixed

- Export: the voice of an exported video or audio catches up after a quick exchange between people, like the player does. It used to stay behind the picture until the next long pause: in an interview, up to 4.9 s and half of the sentences more than a second late; now 2.0 s and 4 of 116. No sentence is skipped.

## 1.18.0 · 2026-12-23

### Added

- Translation: the final pass knows the names of the video. It takes them from its description, tags and chapters, the glossary and the text on screen, and corrects the ones the recognition misheard ("Omnigens" → Omnigent). Of 117 names said in seven videos, the misspelled ones went from 59 to 41.
- Library: **Transcribe again**, in a video's menu. It redoes a video from its audio, useful for the ones processed when the transcription lost its punctuation and cut the sentences halfway. Comments, names and voices are kept, and a translation corrected by hand comes back if its sentence says the same; otherwise it stays as a comment.
- Library: **Improve dubbing**. The videos dubbed before the final pass existed get it too, without processing them again: on opening one, or for many at once from the selection and the menu of a video or a collection. It brings back the full translation of the sentences an earlier version had cut too short and reviews them all.

### Fixed

- Translation: each person keeps one way of addressing people. A general "you" ("if you want to use TypeScript…") stays as "tú", and only what is said to several people ("you guys", "those of you", the audience) uses "ustedes". Before, the same person switched between both within a video: the form each one uses most went from covering 69% of their sentences to 88%.
- Dubbing: a sentence the recognition cut halfway no longer says what the next one says too. The final pass completed it with what came after, the idea was heard twice and the voice fell behind the picture, up to 50 seconds in a long interview.
- Dubbing: a sentence shortened to fit its time loses fewer ideas. The final pass now has to name what the short version leaves out, tries another version if something is missing, and keeps the full translation when none says it all. Amounts said in words ("miles de millones") no longer change.
- Transcription: a speaker label nobody said ("MATTHEW RENOVSKY- Thanks…"), which the recognition invents imitating subtitles, no longer appears in the text or is read by the voice.
- People: someone who changes microphone or room halfway through a video no longer ends up as two people with two voices. With a simulated change, the right people came out in 24 of 31 cases instead of 17. The name and voice chosen in "People" are kept.
- Data: a power cut or a forced restart no longer leaves the library, the settings or a transcript empty. Each file is written safely, a damaged one is restored from its copy, and the library is rebuilt from its folder if both are lost. A file held by another program is never written over.

### Security

- A video whose description is full of "@" no longer freezes the app while its names are read.
- A library's old access no longer reaches the disk when its file is restored from the copy, so an interrupted repair can't leave it public.
- A library file lost together with its copy is now reported to the owner, and deleting a video for good also deletes its damaged copies.

### Removed

- Translation: the NLLB-200 translator (`--translator nllb-1.3b`), whose weights don't allow commercial use. No language used it by default; a setup that still asks for it starts with the default translator of each language.

### Performance

- Dubbing: the review of a finished video takes a third less time (1.5 to 1.0 s per sentence, same video memory), and the model is no longer loaded again every minute when nobody else needs the graphics card.

### Documentation

- The README says that dubbing is for non-commercial use: the weights of the voice engine (OmniVoice) are CC-BY-NC.

## 1.17.0 · 2026-12-13

### Added

- Dubbing: timed dubbing. Each sentence is said at the voice's natural pace, and the translations too long for their time are said with fewer words instead of faster: when a video finishes processing, the agent's model writes shorter versions of those sentences, the voice engine estimates how long each would last with that person's voice, the translator scores how faithful it is, and the most faithful one that fits is dubbed again. On two English talks, rushed sentences went from 85% to 28% (fast speaker) and from 35% to 16% (calm speaker), and naturalness rose. Needs the agent on the graphics card; it can be turned off in Settings › Audio and subtitles › **Timed dubbing**.
- Translation: when a video finishes, the agent's model reviews every translation with the video's title and the sentences around it, in neutral Latin American Spanish, and fixes only what changes the meaning (a nickname translated as a word, "PRs" as public relations, a lost negation, a word the recognition misheard). On 112 sentences of five videos graded blind, translations with a meaning error went from 22-26% to 7%.
- People: when a video finishes, the people are grouped again with the whole video in view, and each one gets one voice for the whole video. A podcast with three people that showed one now shows three, and a stream with two that showed three now shows two.
- Transcript: right-click a shortened sentence › **Use the full translation** brings back the full one and dubs it again.

### Fixed

- Dubbing: a shortened sentence keeps the whole meaning. Only fillers and repetitions are removed, a version is used only if it fits and stays almost as faithful as the full translation, and among those, one that fills its time; otherwise the full translation stays. On 80 sentences graded blind, those with the whole meaning went from 49% to 85%, and those that left a silence after them (under 80% of their time) from 61% to 4%.
- Dubbing: when a sentence runs a little past its time, the next one starts whole right after it and a little faster until it catches up, instead of starting from the middle.
- Dubbing: a person's voice no longer changes as the video advances (one person's reference changed 203 times in a stream).
- People: an interviewer who only asks short questions is no longer merged with the person interviewed (on a loud trade-show booth, two people showed as one).
- Recognition: it no longer loses the punctuation for the rest of a video. After a short fragment without a period, Whisper went on in lowercase without periods (a podcast from minute 4 to the end), the sentences were cut every 12 s, mixed two people and left silences in the dub; from that same moment, sentences ending in punctuation went from 37% to 97%. The video's title also helps it write the names right.
- Dubbing: the final pass of a finished video no longer holds up the video being processed: it waits while the queue is processing and takes the graphics card in turns of at most a minute. Before, a sentence of the video being processed waited 86 minutes for its voice.
- Translation: a sentence said to the audience of a live stream or a show ("if you're watching this", "let us take you to a game") is translated with "ustedes"; the final pass asks the model who each "you" is for. On 70 real sentences, the right plural went from 18 to 23 of 30 without changing any said to one person or in the first person. "Vosotros" forms like "contaros" no longer slip in.
- Dubbing: a person who speaks slowly no longer leaves the dub silent while they keep talking: when a sentence has time to spare, the voice speaks up to 45% slower, never longer than the original sentence. On the 40 sentences with the most silence of two videos, the speech left without dub went from 35% to 19%, and naturalness didn't drop.
- Graphics card: the PC no longer freezes (windows stopped, only the cursor moving) while a video's final pass runs. The language model stayed loaded while the voice loaded next to it, the two went past 8 GB and the driver spilled into shared memory, leaving Windows without the GPU. Now the model is released after every turn, 768 MB are always left free for Windows (the idle voice process is closed if that is what's missing), and the agent lets go of the card when another model needs room. The voice no longer keeps 2.8 GB it doesn't use after creating a voice from a noisy recording, and it can never take more than half the card. Each cached voice no longer keeps hundreds of MB of the audio encoder's work: with seven people the voice used to run out of memory.
- Dubbing: if the app closes during the final pass, or before it starts, it is done when the app opens again.
- Queue: a video no longer fails with "Access is denied" when another program (an antivirus, the indexer) has its transcript open just as it is saved: saving tries again for up to 2 s.
- Dubbing: "lingüístico" and other words with "ü" no longer come out with question marks, the voice no longer reads asterisks or backticks, and "Llama2" is said as "Llama 2".
- Dubbing: sentences no longer end with a breath, a piece of a syllable or a second of room noise. The voice engine was asked to stretch short sentences to the length of the original and filled the extra time with noises; now it is never asked to stretch a sentence to the original's length (16% of a calm speaker's sentences were stretched; now none). And the room noise a cloned voice leaves after the last word is cut: on a one-hour talk, sentences with sound after the last word went from 7.5% to 2.5%.

## 1.16.0 · 2026-12-10

### Added

- Screen recording: the sound is no longer lost. The browser only records the sound of Windows' default output, so a Zoom class in headphones chosen inside Zoom (or set as the communications device), or an output that disconnects halfway, left the video whole and silent. While a window or the whole screen is recorded on the computer where Translay runs, the server also records every audio output, and when the video is put together, every stretch where the browser's sound went silent for 3 seconds or more gets that backup, lined up with the recording; the queue transcribes those stretches again. A tab doesn't get a backup (it brings only its own sound).
- Screen recording: the bar says when no sound is arriving: **No sound from the source: recording the computer's** when the backup covers it, **No sound for…** when nothing sounds anywhere (with a notice after a minute), and **The source's sound was lost** when the audio track ends.

### Changed

- Queue: it only shows what is left to do, like a browser's downloads in progress. A video leaves it as soon as it finishes (processed, or downloaded with **Download only**) and stays in the library with a notice; what failed stays with its reason and a **Try again** button. Before, finished videos piled up at the bottom of the list and new ones were added below them.

### Fixed

- Screen recording: a recording whose audio track delivers nothing is no longer empty. The browser waits for every track before recording anything; now, if no second has arrived after 3 s, it goes on with the picture alone and the backup puts in the sound.
- Queue: adding again something already downloaded with **Download only** no longer leaves it waiting in the queue forever.
- Phone: while the queue is busy, the header's buttons stay on one row on 375-414 px screens (the settings gear used to drop to a second row).

## 1.15.0 · 2026-11-25

### Added

- Desktop app: live subtitles over any window. A strip at the bottom of the screen shows the live translation of whatever the computer is playing (a video call, a game, a stream), above every window, without taking the keyboard and letting clicks through to the window behind. It opens from the title bar or Settings › Desktop app, moves with a handle that appears on hover, remembers where it was left and closes with Translay. Nothing it hears is saved: the server uses an ephemeral session that only the owner on this computer can open, with an id of its own that never points at a library video.

- Player: the progress line shows the video's chapters (from its summary) as stretches with a small gap between them; hovering shows the chapter's name over the time, the current chapter appears next to the time, and a summary that arrives while watching adds them without reloading.
- Italian videos: detected, transcribed, translated into Spanish and Portuguese with Opus-MT itc-itc and into English with roa-eng (the models Portuguese already uses, so nothing new to download) and dubbed; with Italian abbreviations and the subtitle credits Whisper makes up on silence ("Sottotitoli creati dalla comunità Amara.org", "Sottotitoli a cura di QTSS").
- Japanese and Korean videos: detected, transcribed, translated into Spanish, Portuguese and English with MADLAD-400 3B (8 to 10 chrF points above every Opus-MT measured on FLEURS) and dubbed. Its ~3 GB are downloaded with the first Japanese or Korean video, not with the profile. Japanese sentences are split after 。！？ and joined without spaces live, a pause closes them with 。, Korean ones split without needing a capital, and the phrases Whisper writes on silence in each language ("ご視聴ありがとうございました", "다음 영상에서 만나요") are dropped.
- Screen recording: "Mute other apps when recording a window" (Settings › Add and download, off by default) mutes every other application while a window is recorded on Windows 10, where a window brings the whole computer's sound, and gives them their sound back when the recording stops or its tab closes.
- Settings › Performance › **Save report** writes a diagnostics report (version, Windows build, profile and the last lines of the logs) to Downloads, or downloads it from another computer; every error now leaves one line in `app.log`, with time and context.
- Dubbing: **Background without the original voice** (Settings › Audio and subtitles, on by default): when a video finishes dubbing (or the owner opens one dubbed earlier), its music and effects are separated from the original voice (CDX23, on the voice engine), and the player and the export put the dubbed voice over that background instead of the original turned down, so the original language is no longer heard underneath.
- Transcript: edit a sentence's translation right there (double-click or right-click › **Edit translation**). **Redo voice** dubs it again in three takes to listen to and choose from; a sentence fixed by hand keeps its text when the glossary or the translator changes.

### Changed

- Sign-in: **Back** moved to the top left of the card, with an arrow, instead of sitting between the password and the public libraries.
- Screen recording: on Windows 11 a recorded window brings only the sound of its application, not the whole computer's (Windows 10 can't separate it, so there it stays as before and the dialog says so).

### Fixed

- Updates reach everyone at once behind a proxy that caches `.js` and `.css` (such as Nginx Proxy Manager's "Cache Assets"): the page asks for its styles and scripts with `?v=` and a fingerprint of the interface files and the language (the scene worker and the `scenes.js` it loads too). Before, the proxy kept serving the previous version for hours.
- Agent: a "View only" guest no longer sees the chat, the suggestions, **Turn on** or "Ask Lumi", which the server refuses to them; the agent tab explains that asking it is for whoever can import. The agent's bar no longer shows a stray "null" to whoever isn't the owner.
- Guests who can only view no longer get "You don't have permission for this action in this library" every time they open a video: the player only asks the queue to prioritize the open video (`watch`) when the library allows importing, and the agent's "Summarize" suggestion is hidden from them.
- Agent on Linux and in Docker: the summary, the short descriptions and the questions no longer fail trying to download the Windows `llama-server`. The Docker image builds `llama-server` with CUDA from the same llama.cpp version, and outside Windows Translay uses the one in `TRANSLAY_LLAMA_SERVER` or in the `PATH` (`LLAMA_CUDA_IMAGE` and `LLAMA_CUDA_ARCHITECTURES` build it for a single GPU, e.g. GB10).
- Screen recording: a recording is no longer lost when its page never comes back. Each second carries the recording's options, and if the server receives nothing for a minute (the recorded tab or window was closed and then the browser, the app was closed, or Translay was opened at another address) it puts together what it has and adds it to the library; if the page comes back with the missing seconds, the video is completed.
- Desktop app: closing the window while recording stops and saves the recording first, and Translay no longer quits from the tray in the middle of a recording or its upload.
- Guests: a "View only" guest no longer gets "You don't have permission for this action in this library" when opening a video (the page asked to register it in the library). The page now only asks the server for what the viewer may do.
- Guests: a video that isn't fully dubbed no longer stays paused for a "View only" guest at "Resumes when ready 0 %". Nothing is processed for them, so they hear the original where the voice is missing and the bar says so.
- The page shows Translay's icon in the browser tab (it asked for `/favicon.ico` and got an error).
- Screen recording: a recording no longer fills the disk. The server stops taking it with 1 GB left free (or at 24 GB per recording); the rest waits on this device under **Disk full** and is uploaded once there is room.
- Korean videos: subtitle credits Whisper writes over music with other wording ("한글자막 제공 및 자막 제공 및…") and, in any language, sentences that end in the same few words repeated three times are no longer shown or dubbed (only with low confidence, like the other made-up phrases).
- Glossary: a term no longer shows up as "ZQX J2" (written and dubbed) when MADLAD splits its marker, and the sentences a glossary change retranslates in the open video get their new voice right away instead of when the queue finishes that video.
- Glossary: in Korean and Japanese videos a term also applies with a particle attached ("투둥이의", "트와이스를", "東京で"). Before, only the bare word matched, so names like the game in a TWICE video came out as "Tuoni" or "tucanes".
- Korean videos: "파이팅" and "짠" are translated as "¡Vamos!" and "¡Ta-da!" (and their Portuguese and English equivalents) instead of "¡Lucha!" and "¡Azúcar!".
- Startup: a busy NVIDIA driver (`nvidia-smi` slow or failing, as with the GPU at 100 %) no longer makes Translay run the whole session without GPU and without voice. It asks again twice before giving up, and if it does, `app.log` says why.
- Desktop app: the window only opens the address of the server it started (loopback and the port it chose), read from the server's own output, never from its errors.

## 1.14.0 · 2026-11-14

### Added

- Desktop app: **Show the welcome** (Settings › Desktop app) shows the first-run wizard again without reinstalling; only what is changed there is applied.
- Languages: Translay in Spanish, English and Portuguese. One choice of language (Settings › Usage › Language, the system's by default; existing installs stay in Spanish) for the interface, translation and voice, the agent and summaries; **Translate to** separates it for translation and dubbing. Changing the language applies at once, without reloading the app.
- Languages: each video keeps its translation and dubbed voice per language. Choosing another language brings back what was already done in it, and what's missing is translated and dubbed when the video is opened.
- Translation routes measured on FLEURS: English → Portuguese with Opus-MT tc-big en-pt, Spanish → Portuguese with Opus-MT itc-itc, and Spanish/Portuguese → English with Opus-MT tc-bible roa-eng, prepared from the official release like itc-itc.
- Interface catalogs (web/i18n/*.json, keyed by the Spanish text) for the whole app and the server's messages; `tools/i18n.py` lists what's missing and a test requires complete catalogs.
- Agent: a character you build — a rounded star with its shape, eyes, mouth, cheeks and an accessory (Settings › Agent › Avatar, with "Random"). It sleeps while its model is off, wakes up while it loads, thinks and talks while answering, and hops with hearts when you tap it. In an empty chat it sits in the middle with what it can do below; with the first question it flies into its answer.
- Agent: quick actions (export, jump to a moment, subtitles, save, alerts) understand Spanish, English and Portuguese and answer in the app's language.
- Libraries screen: the open library highlighted with its character scene, the others in compact cards with their pattern in the corner; the libraries menu shows each pattern too.
- Export: a new dialog with the video's thumbnail and three cards (Video, Audio, Text) holding their options; the button says how many files will be saved.
- A carousel component for option rows (four per page, arrows on the sides), first used by the agent's creator.
- Lab `tools/lab/lang_adherence.py`: how often each agent model answers in the requested language.
- Settings: a home page with a card for each section, in five blocks (General, Watching, Videos, Libraries and access, Computer), and a search that also finds the options inside each section; the sidebar uses the same blocks.
- Look: animated scenes made of characters as the app's background (Translay, the default, with the logo's wave speaking; seabed, sunset, jellyfish and spiders) in the theme's colors, a new logo (a voice wave and "translay") and JetBrains Mono for code and technical data. Code blocks follow light and dark mode: each code theme has its light and dark version. Menu icons tilt slightly on hover, and the main content has a rounded top-left corner where the header and the sidebar meet. The header and the panels are slightly see-through, so the background scene shows behind them. Selected text takes the theme's color.
- Backgrounds: a journey in new scenes, each one also a background of its own — **Moon** (Translay's icons orbiting the Moon), **Earth** (the Earth turning with its continents and clouds), **Clouds**, **Reef** (a coral reef with a sea turtle), **Whale** (a whale crossing the open sea), **Abyss** (the deep, with an anglerfish and its glowing lure) and **Shipwreck** (a shipwreck on the seabed) — and **Journey**, which travels through all of them by itself, from the logo to the Moon, down to the Earth, the sunset and the bottom of the sea. In the welcome, the backgrounds are shown in two columns.
- Agent: **Computer usage** (Settings › Agent) sets how much of the computer the summary and descriptions take: they rest between requests, and on CPU-only computers it also limits the cores. Questions keep full speed.
- Player: a short description under the video's title (one or two sentences), written by the agent's smallest model when the video finishes processing, or taken from its summary.
- Agent: **Continue** picks up a stopped answer from where it was left.
- Text in the video: titles, signs, slides and code comments written in a video are read on the CPU (PP-OCRv5), translated and shown on top of the original in the same place and colors; the translated video carries them burned into the image. Code, commands and links are left as they are, and new kinds of elements are added with one function in `vt/textkind.py`. On by default (Settings › Audio and subtitles › "Video text in Spanish"), also at `GET /api/v1/videos/{id}/screen-text`.
- Transcript: code, commands, links and code comments written in the video show in their place among the sentences, with a button to copy them and a click to jump there.
- "Copy for an agent" (right click on the video, a sentence or a card) copies the whole video as Markdown for any agent: transcript with times, people and translation, summary, what's on screen and how far you watched; also at `GET /api/v1/videos/{id}/context`.
- Agent: the "Summary" tab becomes the video's agent. Ask it anything about the video (what is said, what's on screen, in which minute something happens, what you still have to watch) and it answers on your computer, without internet, with each moment as a button that jumps there and suggestions that follow the video. It runs with llama.cpp on the graphics card, integrated graphics or the processor, with the model chosen for your machine; name, avatar, color, tone and model in Settings › Agent. The summary is its first card.
- Code colors: code, commands and comments in the transcript and the agent are highlighted with the theme chosen in Settings › Appearance (Visual Studio Code Dark by default; One Dark, Catppuccin, Dracula, Monokai, Nord and GitHub Light).
- Player: a subtitles button (CC) and the <kbd>C</kbd> key to choose or turn off the subtitles and the video's text, also from the right-click menu.
- Summary: much more complete, written by the agent's model from what is said and what is on screen: overview, ideas to take away, chapters with their points and moments, key terms, and links, commands and code from the video as resources. Generated automatically when the video is ready (Settings › Agent).
- Agent: customize its name, avatar, color and tone from its own tab (brush button) without leaving the video; its answers come in a bubble tinted with its color, each moment is a button with ▶ in that color, and a sample video (summary with chapters, terms and resources, and a few questions) stays beside the options to show how it will look, also in Settings.
- Player: code, commands, links and translated text in the video can be copied or sent to the agent from the video itself (hover, click or right-click), with a highlight box that glides from one to the next; the transcript's code and commands have "Ask Lumi" too.
- Agent: actions with their own card, instant and also while it is off: export the video for Claude or another agent (copy or download .md), jump to a moment or to where something is explained, change the subtitles, save the video to a collection, and notices while watching (marked on the progress bar, with a notice when you reach each one).
- Agent: right-click a moment on the progress bar to ask about it; it appears as a mention above the question box.
- Agent: shows each step while it answers (loading the model, reading the video, writing), and every message shows its time and a copy button; finished answers end with a green check, and questions asked while it answers wait in a queue.
- Agent: before the first question it shows what it can do as chips that ask or start the question for you.
- Agent: dictate questions with the microphone button; Translay's Whisper writes what you said in the box so you can review it before sending.
- Settings › Agent: the model list shows which models are compatible with your computer, which one is recommended, how well each answered in the lab and which are downloaded; the chosen model can be downloaded ahead with its progress on the button. Agent models appear in Settings › Storage, are deleted one at a time and "Delete those your profile doesn't use" no longer deletes them.
- Settings › Agent: a "From theme" color, marked with its own icon, that follows the app's accent color.
- Agent: turn it on or off from its tab (off, the model leaves memory; it also sleeps after 5 minutes without questions). Question suggestions come from the summary, so they work while it is off and clicking one turns it on. Default models chosen with the lab: Qwen3.5 4B or Gemma 4 E2B on graphics cards, Qwen3.5 0.8B on integrated graphics and Qwen3.5 2B or 0.8B on the processor.
- Welcome on first launch (in the browser, with `run.py` or Docker): four steps to choose the language (Windows' by default), name and style the library, pick mode, background scene and accent color (they change behind the dialog as you choose) and build the agent's star. Each choice is saved at once; "Skip" closes it.
- Desktop app: a first-run wizard in the window while the voice engine and the models download, with the download's progress in its bottom strip. Steps on the left and, for each, its options next to a live preview: language (the wizard switches at once) and which language is only transcribed, how you'll use Translay, the main library (name, color, avatar and pattern, with its banner), appearance (the window itself changes), the agent's star, YouTube and access from your phone (both optional), and short demos of the app with a cursor that clicks. Translay opens with all of it applied once the wizard ends and the server is ready.
- Desktop app: the startup screen shows the background scene you chose (the "Translay" scene the first time), what is loading in words with its percentage and tips about the app, in your accent color and language.

### Changed

- Desktop app, first-run wizard › Appearance: the mode is chosen from three little windows (system, light, dark) and the background from a thumbnail of each scene, instead of rows with icons; the Export demo shows the export dialog as it is now (aligned rows).
- Player: play as a bare icon, the current time stronger than the total, a progress line without a handle that grows on hover, controls that only show with the mouse over the video, speed as a number that rolls like a wheel, and a language picker that opens inside the bar with the original and every dubbing language (one the video isn't in yet is marked and prepared right there). Text in the video: Copy and Ask go in one pill that appears where the mouse is, Ask with the agent's own star. The mouse wheel works on the progress line (5 s), the volume (5 %) and the speed.
- Agent, summary and description prompts are in English with an instruction to answer in the app's language, repeated at the end of each request: answers in the requested language went from 0–93 % to 93–100 % across the four default models and three languages.
- Fallback translator: MADLAD-400 3B (Apache-2.0) instead of NLLB-200 (CC-BY-NC); it ties or beats NLLB on the measured pairs.
- Video cards open with a click anywhere (no "View"/"Continue" button and no play button over the thumbnail); "⋯" opens the right-click menu, which replaces the lone "X" to remove from a collection.
- The video's title, description and buttons sit below the video. Dialogs close when clicking outside.
- Dark theme: no borders and no greys lighter than the active one; chosen options use the accent color; dialogs, fields, tabs, the transcript panel, code blocks and every Settings page follow it. Library avatars are solid; the create/edit library dialog shows the library's scene with "Another pattern" and "Random". Settings › Access lists one row per library with its access in a dropdown.
- Banner light behind collection and channel headers is softer.
- The accent color is remembered in the browser and applied before the page paints (no white buttons and logo while loading).
- Settings: the YouTube session moved into Add and download, and Usage now says what it is for.
- Accent color: soft pastels in light mode with text in a deep tone of the same color (no more black text on green); each swatch in Settings shows its light and dark versions, split by a wavy diagonal.
- Background (formerly "Home background"): the thumbnail and color lights and the gallery are replaced by the scenes; your own image stays.
- Interface texts reviewed across the app so they read like a finished product: a more standard word for "Download" in Spanish, "Sign in" and "owner", "Prioritize", "Notifications", "Response style", "Device", "Key ideas", "Subtitles on" and short notices without colons or a trailing period.
- The chosen option in tabs, option groups, ES / EN and active buttons is marked by its tone alone, without a ring or shadow.
- Home: what you are watching comes first, large, with the light of its thumbnail behind; the add box left the home page (adding and recording are in the top bar). The background is chosen in Settings › Appearance › "Home background": the video's light, the accent color's, plain or your own image, with the real home page as a preview. Eight more backgrounds in a gallery (Aurora, Sunset, Ocean, Forest, Ember, Midnight, Sand, Mist), and the featured text switches between light and dark to stay readable over any background. On large screens the featured video grows with the window and shows its summary's key ideas and first chapters, each one a button to that moment.
- The sidebar and the video's panel change width by dragging their edge; past the minimum the sidebar turns into icons and the panel hides (drag its edge back to show it). The "Transcript" button above the video is gone: the panel holds more than the transcript.
- Header: the buttons are always the same and in the same place (Record, Add, Queue, Library, Settings), with the open screen's one highlighted; "Library" no longer turns into "Back to the video". An open video stays in the thumbnail at the bottom right also when paused, to go back to it.
- Library: hovering over a downloaded video plays a silent preview in its thumbnail, like YouTube.
- Collections, playlists, channels and categories open with a header (badge, name, videos and actions) with the light of their banner or thumbnails behind, like YouTube's ambient mode. The dot pattern is gone from banners, cards and libraries.
- Dark theme: pure neutral grays without the bluish tint (background #161616, panels #181818, fields #1f1f1f, menus #1a1a1a).
- Desktop app: new icon (the voice wave in violet on a dark square) in the window, taskbar, Start menu and installer, and the new logo on the setup and startup screens.
- Desktop app: the setup and startup screens and the installer are in Spanish, English and Portuguese.
- Website: a new home page with the app's design (dark neutral, no borders, violet accent) and its character scenes running live: the page's whole background is a journey through those scenes as you scroll: Translay's icons orbit the Moon, you descend to the Earth, through the clouds to the sunset, and dive past the reef, a whale, jellyfish and the abyss to a shipwreck on the seabed in the footer, live demos of each feature (a player with transcript, people and how each sentence fits, the on-screen text translated with Copy and Ask Lumi, a chat with Lumi and its star builder, libraries with their patterns and search, add, queue and export, and the pipeline), a tour of current screenshots, a playground where the scene, accent color and mode change the whole page, and updated facts about languages. The documentation uses the new logo, colors and JetBrains Mono.
- Documentation: screenshots retaken with the new design, with new ones of the agent and the text in the video; "Your first video" explains how the language is chosen (Settings › Usage › Language and "Translate to"), and the Library guide explains that dialogs close when clicking outside.
- Export: one aligned row per type (Video, Audio, Subtitles and Text) with its format next to its name, its options and the quality or format at the right, and shorter option names; the chosen card takes only a hint of the accent color and the chosen quality or folder option uses the accent's selection tone.
- Documentation: screenshots follow the page's light or dark theme, retaken with the default violet accent; the previous and next page links are smaller and without a border. The README uses the new logo.

### Fixed

- Desktop app: when the download is done and the packages are being unpacked, the install says "Finishing the install" with a waiting bar instead of standing still at 97 %.
- Libraries: "New library" and "Edit" open on top of the Libraries screen instead of closing it first (no flash), and "Cancel" goes back to it.
- The rounded corner where the header meets the sidebar follows the sidebar while it opens or closes, instead of jumping ahead of it.
- Header on phones: the library button no longer sits under the add button, and on very narrow screens (320 px) every button stays in the first row.
- Demo library: cards no longer show "Dubbed 2 %" (the covered time is stretched with the sentences), and each demo video has its own dubbed audio.
- The player no longer requests a missing dubbed audio over and over (thousands of requests); a missing file isn't requested again and a network error retries after a few seconds.
- The agent's chat no longer jitters when scrolling while it writes: only the answer being written is updated.
- Look: the background scenes use at most 15 % of one processor core on any computer (larger cells on big screens, a usage cap and positions computed once per frame), and stop while a video plays and while another window is in front (both can be turned off in Settings › Appearance).
- Look: the background scene is drawn in its own thread, from pre-drawn characters and only where something changed, so navigating no longer slows down (it took up to half of the interface's time on a full-screen window).
- Settings: the chosen option's pill now slides to the new one in every option group (redrawing the page used to make it jump).
- Agent: stopping an answer works at once, also while it is still reading the video, and keeps what it wrote so far.
- Release script: it no longer fails in a Windows console when printing the notes; it writes its output in UTF-8.
- Settings › Agent: the "Accent color" swatch was invisible.
- Agent: if Translay is closed abruptly, the model server closes with it instead of staying in memory.

## 1.13.0 · 2026-11-13

### Added

- Transcript and "People": each person in a video has their own muted color (blue, violet, teal, gold, pink), on their name in the transcript and on their P1, P2…, so you can follow who speaks at a glance.
- Home: the add box comes in with a soft animation when you arrive, and its title changes with a short animation when you pick "Translate and dub" or "Transcribe only".
- Documentation site: a new home page that presents Translay, with a playable sample of the player and its aligned transcript, the five steps of dubbing, every feature, real screenshots, the profile picked for each GPU, access and API, installation, what's new in the latest version and frequent questions, in English and Spanish and in light and dark.

### Changed

- Option groups (Translate and dub / Transcribe only, light or dark, export formats…): the chosen option is a pill that slides softly to the new one; so do the player's side tabs (Transcript, Summary, People) and the ES / EN switch.
- Dialogs fade in softly and notices rise when they appear and fade out when they leave, instead of popping in.
- Dark theme: dialogs, menus, fields and the chosen option use the new darker grays, just above the bars, instead of the old lighter gray; text fields and dropdowns have no gray fill, only a thin line.
- Collections, channels and categories without their own banner always get a color: the gray dot field is gone.
- Documentation and README: every screenshot was retaken with the current version, in dark and light.

### Fixed

- Library: with videos selected, the title, how many and the actions stay on one row; when the actions don't fit, they show only their icon instead of overlapping or spilling out.
- Player: "Ready to play" no longer covers the English subtitle at the top of the expanded view, and in the split view the transcript shows the original small above the Spanish instead of two very narrow columns.

## 1.12.0 · 2026-11-12

### Added

- Queue: **Stop** and **Continue** on each job stop a single video's download and processing without losing its place; **Stop all** now stops downloads too, not only processing (the video you watch keeps going).
- Transcript: stretches not transcribed yet appear among the sentences as "Not transcribed yet", or "Transcribing this part" while they are processed, so jumping ahead doesn't look like an error; a click goes there.
- Desktop app: on Windows 11, resting the mouse on maximize or holding it opens the snap layouts.
- Record the screen: if the source changes shape halfway (from a phone to a desktop screen), the final video fits both in one frame without stretching; before, everything was squeezed into the first source's shape.
- Settings › Usage: **Transcribe and summarize**, a mode to record or add videos and use their transcript and summaries; nothing about translation or voice appears and the server doesn't load the translator or the voice. What was translated is kept, and what you add in this mode stays as only transcribed.
- Home: the add box ("Translate a video") stays at the top of Home even when there are videos, with the link field, "Upload files", "Record screen" and "Several links"; the big featured video below it is gone (what you're watching stays in its "Continue watching" row). Dragging files onto the window shows "Drop to add".

### Changed

- Queue: "Prioritize" left the library (it read like sorting the library) and is **Do first** in the Queue; jobs no longer show "paused" or a play button (they read like resuming the queue): the title opens the video and right-click has **Open the video**.
- Settings › Desktop app: "Keep running in the tray" says Translay still quits when the queue is stopped or has nothing in process.
- Header: "Record" and "Add" as two separate buttons; no more split buttons (Add ▾, View ▾, Connect ▾), nor the button that changed its action with use (its preference "Add button" is gone). The Add panel chooses "Translate and dub" or "Transcribe only" and each source says what it accepts.
- "Preferences" is now "Settings", with a gear icon.
- The header logo goes first, on the left, in its own colors (coral with the white mark) instead of the theme's accent; the sidebar button moves to its right.
- Dark theme: bars and cards are darker, just above the page background. Light theme: the page is almost the white of the bars, a little dimmer, instead of gray.
- The header no longer shows "Idle" or the queue's work: the Queue panel says it, and the header only shows a status without connection or for something specific (looking up a video).
- Collection and library patterns: a solid color with an even dot field instead of Bauhaus shapes (circles, triangles and squares).

### Fixed

- A Spanish video (a Zoom class recorded live) was recognized as English: with noise or a waiting room Whisper said "English" with little confidence and translated everything into English and back. Live detection no longer decides below 50 %, the queue detects from three points of the file, and it confirms a language decided live with the whole file, redoing it if it was wrong.
- A video that isn't translated (already in Spanish) always plays instead of staying in "Preparing" (it waited for a translation that never comes), and when a subtitle's original and translation say the same, only one is shown.
- Record the screen: "Offline" no longer stays forever when only the live transcription didn't connect; a source that stops sending picture says so, one that disappears ends and saves the recording, and a recording the server rejects says why instead of retrying forever.

## 1.11.0 · 2026-11-08

### Added

- Preferences › Appearance: "Accent color" picks the color of buttons, progress and playback (the theme's or one of seven); "Color of each library" now overrides it only when turned on.

### Fixed

- Adding a link: pressing Enter with something that isn't a YouTube or Dropbox link shows a notice instead of doing nothing, and a video that can't be downloaded (private, deleted, members-only, age-restricted or a link that needs an account) goes to "With errors" at once with a notice saying which one and why, instead of retrying silently for 20 minutes.
- Desktop app: the install and model download percentages follow what is written and downloaded as it happens; before, Hugging Face's Xet downloads kept the folder at 0 MB until the end and Windows listed files still being written with their old size, so the bar stayed still and then jumped.
- Queue and "Add" panels close when you tap anything outside them, the other button included (some elements stopped the click and the panel stayed open).
- Record the screen: after picking a window or a tab, Translay stays in front instead of hiding behind it, and the dialog warns that a window or the whole screen records the whole computer's sound (a call included).
- Summary: "Summarize" appears as soon as the transcription finishes, without leaving the video and coming back; if the open video already has sentences on the server that the tab didn't get, it asks for the transcript again.
- Library: selecting videos on the home page shows the selection actions (they were missing), and on a phone they stay under the header however far down you scroll; right-clicking a card's checkbox opens the video's menu.
- Preferences › Performance: a long processor name ("AMD Ryzen 7 7730U with Radeon Graphics") wraps to two lines instead of spilling out of its card.

## 1.10.0 · 2026-11-08

### Added

- Video summary: the "Summary" tab tells what the video was about and lists all its important points, each with its minute (a click jumps there); there is no fixed number of points, a long video has more. It is made on your computer with a small language model (Qwen3 4B, 1.7B or 0.6B, chosen for your machine or in Preferences › Summary) and comes out in Spanish whatever the video's language. "Summarize" makes it when you ask, or every video is summarized when the queue finishes it. The API has `GET` and `POST /api/v1/videos/{id}/summary`, and webhooks get `resumen.listo` and `resumen.error`.
- Export: "Spanish text", "Original text" and "Summary" as TXT files.
- Export: on this computer, Translay asks where to save with the Windows dialog ("Save as" with the proposed name, or a folder for several files), starting in the last folder you used; Preferences › Export can set a fixed folder instead. Each export in the Queue list shows where it was saved, its context menu has "Show in Explorer" and "Copy the path", and what was saved to a folder stays in the list after a restart.
- Library: each card shows the language spoken in the video (EN, PT, ES…) next to its duration.

### Fixed

- Phone header: the library button no longer overlaps the logo, "Add" shows only its icon on narrow screens (the rule pointed at old markup) and no button drops to a second row at 320 px; the grey line under the header is gone.
- Player: the rounded corners no longer show a thin black line under the light controls.

## 1.9.0 · 2026-11-02

### Added

- Export: choose the audio quality ("High", "Medium" or "Lightweight", the light one in mono) and Opus as a third format, besides M4A and MP3; the dialog shows the approximate size. Videos can be exported at 480p or 360p. The API takes `"quality"` and `"video"`.
- Export: "Save to" saves straight to a folder of this computer, another drive included, without going through the data drive or leaving a second copy, and several files go loose in folders instead of a `.zip` (ready for a USB drive); "Show in folder" opens it in the Explorer. The API takes `"dest"` (only the owner, from this computer).
- Preferences › Storage: how much downloads, models, the Spanish voice, the trash and the rest take, with the free space of each drive; it frees downloads never translated, the largest ones one by one, models (each one with what it's for, which profiles use it and when it was last used), loose files, the trash, exports and the desktop installer cache.
- Profiles and models: the desktop app installer asks for the profile after installing the server (with the recommended one marked and what each one downloads), installs the voice engine only if the profile uses it and downloads its models, so Translay opens ready. Choosing another profile says which models are missing and how much they weigh before restarting, downloads them on restart (and installs the voice engine in the app if needed), and can delete the ones the new profile doesn't use.

### Fixed

- Exports to download no longer stay on disk until the next restart: they're deleted when removed from the Queue panel, after 24 hours while the server runs, and right away if they fail. `.tmp` files left by an interrupted write are deleted on startup.

## 1.8.0 · 2026-11-02

### Added

- Exporting several videos: the `.zip` uses folders like the sidebar. From a channel, collection, playlist or category everything goes in one folder with its name; from "All", "Recent" or a search, "Folders" chooses one folder per channel (the default), collection or playlist, or none. The API takes `"layout"` and `"folder"`.

## 1.7.1 · 2026-11-01

### Changed

- Desktop app: new versions are announced instead of installed by the app: "Download" opens the installer in your browser and you run it as usual. Windows Defender's machine-learning scan took the release build that downloaded and ran its own installer for a trojan and deleted it.

### Fixed

- Docs site: the menu button only shows on phones, with one icon (three lines closed, X open) and room next to the language selector; the page outline on the right is narrower.
- Docs site: code blocks with a terminal or title bar join it without rounded corners in between, and two-column tables without titles no longer show an empty first row.

## 1.7.0 · 2026-11-01

### Added

- Desktop app: Translay updates itself. It looks for new versions on GitHub when it opens and every 6 hours (Preferences › Desktop app › "Check for updates": automatically or only manually), shows the notes and installs with "Update to" and the new version, then opens again. It waits for the queue, downloads and exports to finish, and only installs updates signed with Translay's key.
- Portuguese → Spanish: Portuguese videos are translated and dubbed like English ones, with Opus-MT itc-itc (as good as MADLAD-3B in the lab and ten times faster) and rules that rewrite Brazilian idioms and colloquial forms ("pisou na bola", "pra", "tá") before translating.
- Automatic language detection: new videos (links, files and screen recordings) have no language to choose; Whisper detects it from the first seconds of speech (100 % correct in the lab in English, Portuguese and Spanish, also with background noise). A language Translay can't translate yet is only transcribed, in that language.
- "Transcribe only" for any language: "Add ▾" › "Add and only transcribe", or "Language and translation" in the video's menu; switching between translating and transcribing deletes nothing. The new preference "Only transcribe what is in" (Spanish by default) decides which detected language is only transcribed. The API takes `"lang": "auto|en|pt|es"` and `"task": "translate|transcribe"` when importing.
- Search finds more than what is said: the box ("Search videos and what is said") groups results into "Videos" (title or channel of the library's videos, as normal cards), "Collections and channels" (collections, playlists, categories and channels by name; a click opens it) and "In what is said" (transcripts, translation and comments, as before), with a count such as "2 videos · 5 phrases · 1 collection".
- A translator per source language: each one loads the first time a video in its language arrives and only one is on the GPU at a time, so memory doesn't grow with languages. The Portuguese one is prepared from the official OPUS-MT release (pinned and SHA-256 verified) the first time it is needed, without stopping other videos.

### Changed

- "English subtitles" is now "Original subtitles", in Preferences and in Export: the SRT is named with the video's language (`.pt.srt`) and the MP4 tags the original track with its real language. Your preference carries over and the API still accepts `srt_en`.
- Performance profiles say the translator tier (`big` or `base`) instead of a model name, since each language has its own.
- "Add ▾" offers "Add and translate" and "Add and only transcribe" in place of "It's in Spanish: only transcribe"; the language is always detected.
- "Import" is now "Add", a split button whose main part does what you use most in this browser (from 3 uses; otherwise "Add"): paste a link, "Upload" files, "Capture" the screen or "Paste links". Its ▾ always opens the full panel: the link field with "Add and translate" / "Add and only transcribe" and the cards "Files", "Record screen" and "Several links". The new preference "Add button" (Preferences › Add and download, formerly "Import and downloads") can keep it always as "Add". Everything that adds content says "Add" too (collection headers, empty library, context menus, "Add several links"); "Import session" and the API's `import` route and `import_mode` key don't change.

### Fixed

- Desktop app: the window buttons (minimize, maximize, close) no longer get cut off on narrower windows; the title bar switches to icons earlier and the search box gives up its space.
- Live recognition has rules for each language (words a sentence rarely ends with, and the phrases Whisper makes up on silence, such as "Subtítulos realizados por la comunidad de Amara.org"): before, only English ones existed, so Spanish videos now get cleaner sentences too.

## 1.6.0 · 2026-11-01

### Added

- Record the screen ("Import › Record screen"): a tab, a window or the whole screen, all of it or a zone. Hovering the preview highlights the boxes it detects (a playing video, even inside part of a page, windows and panels); click to pick one, scroll to the box around it or drag to mark one by hand. Quality High, Medium, Light or Audio only and 30 or 15 fps, with the estimated size per minute and per hour. It is transcribed and translated live while recording, then compressed (H.264 + AAC) and added to the queue. Nothing is lost if the connection drops, the server restarts or the tab closes: each second stays in the browser until the server confirms it and the upload resumes on its own.

- Empty lists explain themselves with an icon, a title and what will appear there (Queue sections, Exports and other screens) instead of an empty box or a bare "Nothing here".

- Export audio as MP3: when you check translated or original audio, "Audio format" lets you choose M4A or MP3 (192 kbps); the browser remembers it. The API takes `"audio": "mp3"`.

### Fixed

- A batch export no longer fails entirely because of one video: if one can't be exported (for example, it was removed from YouTube and was never downloaded), it is skipped, the rest continue and the `.zip` includes `omitidos.txt` with the reason. Errors are shown in plain words instead of yt-dlp's raw text.
- When part of a collection isn't downloaded, its header button is "Export downloaded (N)" and exports only what is on your computer; before, "Export" exported the whole collection and tried to download from YouTube what was missing.
- Exporting audio shows progress while each file is converted (a two-hour mix takes over a minute) and large batches show the percentage with one decimal and before the title, so the panel no longer looks stuck at 0 %.

### Performance

- Exports convert and mix several videos at once (up to six, half the processor's threads): about three times faster on a large batch, e.g. 8.6 hours of audio to MP3 in under two minutes. Each file goes into the `.zip` as soon as it's ready and its loose copy is deleted, so a batch takes up its size once on disk instead of twice; a cancelled export deletes what it had made.

## 1.5.0 · 2026-11-01

### Added

- "Select downloaded (N)" in a collection's header selects only the videos already on your computer, leaving out the ones still in the queue, so you can export them (for example, only the audio) or move them.
- Connect your YouTube account: "Connect with Brave" (or your default browser) opens a window with Translay's own browser profile; you sign in once, close it, and downloads use that session. It renews itself before downloading if it's more than a week old and whenever YouTube asks to verify you are not a bot (the download is retried without the 20-minute pause). No extensions, no `cookies.txt` to export, and your everyday browser can stay open.
- When YouTube asks to verify you are not a bot or a video is age-restricted, the notice offers "Connect YouTube".

### Fixed

- Videos imported by link that kept their YouTube id as the name get their title and channel: the lookup now runs in the background over every library, resumes after a restart and retries every hour (before, it ran once and was lost if Translay closed or YouTube didn't answer).
- On a phone, a group of options that didn't fit on one line became a misshapen pill: it now shows one option per row, and preferences with more than four options ("Session for downloading") use a dropdown list.
- On a phone, the header buttons stay on one row (the "Library" button no longer drops alone to a second row), and the header and the side pills no longer stretch on pages with little content.
- In dark mode, switches use the same gray as the selected option instead of an almost white tone.
- The notice with a button ("Undo", "Connect YouTube") no longer squeezes its text into half of a phone's width.

### Security

- The connected account keeps only the youtube.com cookies, encrypted with DPAPI and handed to yt-dlp in memory (no plain-text file). Translay talks to the browser over a private pipe, not a network port, only asks for cookies, never touches your everyday profile and stores nothing about the account. "Disconnect" signs out in Google and deletes the profile.

## 1.4.0 · 2026-10-28

### Added

- Dropbox links: paste a shared link to a video (also from a folder, like `dropbox.com/scl/fo/…/video.mp4`) in "Import", in the several-links dialog, in a CSV or through the API. It enters the queue, downloads with progress like a YouTube video and its card says "Dropbox".
- Videos that are already in Spanish: "Import ▾ › It's in Spanish: only transcribe", or "Video language" in the context menu. They are transcribed in Spanish without translation or dubbing, play with the original audio and a single subtitle, and the transcript shows one column.
- "Rename…" in a video's context menu gives it your own name (for example, instead of `21_10`); it stays even if the video is downloaded again. Also `PATCH /api/v1/videos/{id}` with `{"title"}`.
- The import API takes `"lang": "es"`, and a video's data includes its `lang` and the shared `url`.

### Changed

- The light profiles ("Light" and "Light subtitles") use Whisper `small` instead of `small.en`, so they also recognize Spanish.

### Fixed

- On a phone, the player's video had no width and didn't show.

## 1.3.1 · 2026-10-27

### Changed

- Translay is now licensed under MIT (`LICENSE`); the installer ships it.
- Commit messages follow Conventional Commits in English, with a body that details every change.

### Fixed

- The docs changelog no longer shows an empty "Unreleased" section above the latest version, which made it look unreleased: the site only lists released versions.

## 1.3.0 · 2026-10-27

### Added

- Desktop app for Windows with an installer (`Translay_<version>_x64-setup.exe`): it installs without administrator rights, sets up the server and the voice engine by itself, and opens Translay in its own window.
- "Set up Translay" screen: your GPU, whether you'll get Spanish voice or subtitles only, where to store the library, and installation progress on the button itself. New versions automatically update the packages that changed.
- The installer ships Python 3.12 and 3.11, ffmpeg, Node.js and uv verified by SHA-256; Python packages are installed pinned with their hash (`desktop/locks/`).
- Custom title bar that follows the theme, with Preferences and the light/dark switch as icons next to minimize, maximize and close. The start screen opens with the last theme used.
- Preferences › Desktop app: keep running in the tray when the window is closed (the queue continues and, when it finishes, Translay quits and frees everything), change the Main library's folder, and open the logs.
- Closing the app also closes the server and everything it launched (models, voice, downloads, ffmpeg), even if it is closed abruptly: nothing is left using the GPU or RAM.
- `--data-dir` (or `TRANSLAY_DATA`) sets the data folder, and `TRANSLAY_VENVS` the voice environments folder.
- Documentation in English and Spanish, with diagrams; README and changelog in both languages.

### Changed

- The Plus Jakarta Sans font is served by Translay itself: the interface looks the same without internet.

### Fixed

- When switching between light and dark, the gray buttons no longer flicker.

## 1.2.0 · 2026-10-26

### Added

- Support for machines with unified memory, such as NVIDIA DGX Spark (GB10): the GPU is detected with the system RAM as its memory, so Performance no longer treats it as "no GPU" (it showed "Very strained" at 0.02×) and the automatic profile picks "Maximum quality". Machines with a dedicated GPU are unchanged.
- With unified memory, light idle is done together with deep idle: moving the models to RAM freed nothing.

## 1.1.0 · 2026-10-26

### Fixed

- Creating, renaming or deleting a library failed when notifying webhooks and the tab didn't update.
- The id (and the `/b/<id>` link) of a library with accents or ñ no longer breaks: "Océanos" is `oceanos`, not `oc-anos`.
- "Edit" and "Another pattern" on a library work right there, without going back to the home page.
- Menus no longer close by themselves when something scrolls on its own, and options that open another panel no longer close it on the same click.
- On reload, "Translate your first video" and a channel's broken banner no longer flash briefly.
- The "Ready to play" notice no longer covers the English subtitle.
- The queue no longer replaces already-dubbed sentences with fragments when resuming a video from another point, nor loses text in the second pass.
- Two parts of Translay opening the same transcript at once could end up with different copies and lose saved sentences.
- A sentence whose voice fails no longer leaves the whole video in "error": it is left without voice and retried.
- If the voice process hangs, it is shut down after 5 min instead of locking the GPU forever; if it fails to load, it restarts cleanly.
- Light idle also frees VRAM with Chatterbox and VoxCPM, and an error while putting the models to sleep no longer leaves the state stuck at "loading".
- When merging two people, the cloned voice is no longer lost (especially when reopening the video).
- Very long sentences without punctuation no longer cut off the audio of their voice reference.
- The audio of a finished video no longer stays in memory.
- Library, voices and people are saved without being able to end up half-written, with a backup copy (`.bak`) that is used if the file is damaged.
- "Move to…" another library gives the files back if any is in use, instead of leaving the video split.
- From another machine on the network (http) you can now play with voice and import files.
- The first server messages are no longer lost on slow connections (the guest saw the owner's interface).
- On reconnecting (or after "Restart now"), the video you are watching has queue priority again.
- Enter in the text boxes of dialogs confirms instead of canceling.
- In Queue → Exports, "Download" and "Cancel" work; in the panel, the button to remove an export is visible.
- Deleting the video playing in the thumbnail closes the thumbnail.
- Switching quickly between videos no longer applies one's position or duration to the other.
- Canceling "Import" from a collection no longer leaves that collection selected for the next import.
- A guest can no longer open Preferences via the URL (permission warnings appeared in a loop).
- Playing at another speed no longer accumulates audio in memory.
- What you type in Preferences (a password, a URL) is no longer erased if a notice arrives from another tab.
- On phones there is a button to create a collection.
- Deleting the open library closes the video being watched from it.
- The Access toasts no longer say "Copied copied".
- Channel avatars and banners are downloaded separately and one at a time: they no longer take up the browser's connections (the video wouldn't load) nor trigger YouTube's limit.

### Security

- Another site open in the browser can no longer use Translay as the owner: the WebSocket and requests that change something require the `Origin` to be the app itself (`--allow-origin` / `TRANSLAY_ORIGINS` for proxies that change the Host).
- `GET /api/v1/exports/{id}` only shows exports of videos that can be seen.
- When a library goes back to "password-protected", earlier sessions no longer come back to life.
- Review of the whole codebase: videos can no longer register file paths (only title, duration and origin); video file paths never leave their folder.
- Uploads only accept video or audio (and the thumbnail, JPEG up to 2 MB); an interrupted upload doesn't leave the file half-written.
- Library files are always served as media or downloads, never as pages, with `X-Content-Type-Options: nosniff`.
- "From this machine" only applies if the request arrives at `localhost`/`127.0.0.1` (protection against *DNS rebinding*).
- Signing in always gives a new token (session fixation), with a maximum of 10 failed attempts every 10 minutes per machine; password hashing no longer stalls the server.
- Importing or viewing a video requires permission on that video's library, not on the open one.
- WebSocket: unmasked frames, control frames that are too long, or messages exceeding 16 MB across fragments close the connection; HTTP headers have a maximum of 100 and 15 s to arrive.
- Channel avatars (`/chan/`) require access like the rest of the thumbnails.

### Added

- **Performance** (in Preferences): detects GPU, VRAM, RAM and CPU and picks a model profile (Maximum quality, Balanced, Light, Subtitles only, Light subtitles) with speeds measured on 8, 6, 4 and 2 GB machines and with no GPU. It shows whether each profile runs well, is borderline or strained, how long a video takes and whether it can be watched live; switching profiles restarts Translay by itself.
- VRAM, RAM and CPU thread limits for Translay; RAM and CPU apply immediately (Windows Job Object, no administrator).
- Warnings about why something is slow: strained profile, VRAM spilling into shared memory, low RAM, limits that are too low, another program on the GPU.
- **Trash**: deleting videos, or emptying or deleting a library, keeps them for 30 days; "Undo" in the notice and Preferences › Trash to restore or delete forever.
- Hardware labs (`tools/lab/`) that emulate smaller machines with real VRAM, RAM and CPU limits, and `vt/hardware.py` to detect the machine.
- Sidebar in the player too (it collapses to icons with the button next to the logo).
- "Download video" in the player bar and in the right-click menu for audio-only videos.
- Buttons that are working show their progress: "Downloading video 42 %", "Exporting 63 %".

### Changed

- Emptying and deleting a library require typing its name; "Empty…" moved from the "All" header to the library's "⋯" menu.
- `--model`, `--compute-type`, `--beam`, `--translator`, `--voice` and `--device` no longer have a fixed value: without them, the performance profile decides.
- What you edit (libraries, collections, comments, people) shows up instantly everywhere, without waiting for the server.
- The arrows on the home page rows stay inside the row and only appear if there are more videos in that direction.

## 1.0.0 · 2026-10-25

First public release.

### Translation and dubbing

- Recognition with Whisper large-v3-turbo in streaming mode, with custom VAD and local agreement.
- Translation with Opus-MT big (fp16) and custom layers for Latin American Spanish: sentence splitting, idioms and literal phrasings. NLLB-1.3B and MADLAD-3B as alternatives (`--translator`).
- Custom diarization (WeSpeaker in ONNX + incremental clustering): 97.6% of sentences with the right person across 12 test videos.
- Dubbing with each person's cloned voice (OmniVoice), references of up to 8 s cleaned with DeepFilterNet if noisy, duration fitted to each sentence's slot and WSOLA as a fallback.
- Look-ahead processing: the voice plays in sync with the picture (median offset 0.08 s; 0.25 s on a 28-min video).
- Persistence by video fingerprint: what is processed is not processed again; if the text, the person or the engine changes, the sentence is dubbed again automatically.

### Library

- Home page with "Continue watching" and a row per collection; automatic collections (Recent, All, YouTube channels and categories) and custom ones.
- Multiple libraries, each in its own folder (another drive, for example), with its own videos, collections, glossary, people, theme and import mode; "Move to…" moves the files.
- Banners and badges with Bauhaus patterns per collection and library; real avatar and banner of the channels.
- Search across all transcripts (English, Spanish and comments, ignoring accents).
- Multi-select to open, process, export, move or delete.

### Import and queue

- YouTube links, playlists, several links at once, CSV with thousands of links, and files from the machine; import straight into a collection.
- A single server-side queue that survives reloading: the video you are watching goes first and follows your jumps; "Prioritize", pause and a dedicated screen with states.
- Spaced-out downloads, in order or at random, audio only or video, "Download only"; automatic pause if YouTube asks for verification, and spaced-out retries.
- YouTube session with cookies.txt or from the installed browser.
- Idle mode: the models leave the GPU after 45 s idle and the voice process shuts down after 2 min.

### Player

- Expanded and split view, custom controls, speed from 0.75× to 2× without changing pitch, ES/EN subtitles.
- "Preparing NN % / Ready to play" indicator based on the real dubbing speed; pauses until ready and autoplays the next one.
- Aligned EN | ES transcript with the person speaking, per-sentence comments and marks on the progress bar.
- People: name and voice for each one (their own cloned voice or another person's from the video).
- Glossary per library: fixed or untranslated terms; changing it re-translates and redoes the voice.

### Export

- Translated video (Spanish voice + English as a second track + subtitles), translated audio, original video and audio, SRT subtitles in both languages and TXT transcript; several in a .zip.

### Access and integrations

- Owner without a session from the same machine and with a password from others; each library private, password-protected or public, view-only or view and import.
- Access from other machines on the local network.
- REST API `/api/v1` with per-library keys (read or write).
- Webhooks signed with HMAC-SHA256, with retries and 21 events.

### Interface

- "Translay" design: a single font, light and graphite dark, custom menus, lists and checkboxes, per-area context menu, collapsible sidebar and loading skeleton.
- The address keeps track of where you are: reloading doesn't go back to the home page and back/forward work.

### Installation and documentation

- Docker image with CUDA 12.8, server and voice engine; `docker-compose.yml` and `--owner-password` / `TRANSLAY_OWNER_PASSWORD` for owner access in the container.
- Documentation in Starlight (`docs/`) with reference generated from the code.
- Commit convention (Conventional Commits) with validation in `.githooks/commit-msg`.
