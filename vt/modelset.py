"""Which models each profile uses, which are missing and how to download them.

  info()                  repo → {label, purpose, profiles}: what each Translay model is for
  repos(profile)          the ones a profile uses (recognition, translator of each language, people, voice)
  on_demand(profile)      its translators downloaded with the first video in their language (Japanese, Korean)
  plan(profile)           what is left to download for that profile and what stops being used
  prefetch(profile)       downloads what is missing, with a progress line «Downloading …: NN%|» (the loading
                          screen of the desktop app shows it as a bar)

From the command line (the desktop app's installer, before there is a server):

  python -m vt.modelset profiles --data-dir D    profiles with the recommended one and how much each downloads (JSON)
  python -m vt.modelset prepare --data-dir D --profile P
                                                 saves the chosen profile and downloads its models; each step
                                                 comes out as «PROGRESS <bytes done> <bytes total> <model>»
"""

import argparse
import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path

from . import i18n
from .modelusage import VOICE_REPOS

VOICE_NAMES = {"omnivoice": "OmniVoice", "voxcpm": "VoxCPM", "chatterbox": "Chatterbox"}
VOICE_ENGINE = "omnivoice"  # the voice engine of the profiles with voice
# how much each model weighs when downloaded (measured in the Hugging Face cache); an unmeasured one counts 500 MB
BYTES = {
    "mobiuslabsgmbh/faster-whisper-large-v3-turbo": 1_620_000_000, "Systran/faster-whisper-large-v3": 3_090_000_000,
    "Systran/faster-whisper-medium.en": 1_530_000_000, "Systran/faster-whisper-small.en": 486_000_000,
    "Systran/faster-whisper-small": 486_000_000, "Systran/faster-whisper-base.en": 145_000_000,
    "michaelfeil/ct2fast-opus-mt-en-es": 160_000_000, "ooeoeo/opus-mt-tc-big-en-es-ct2-float16": 470_000_000,
    "opus:itc-itc": 430_000_000,
    "Nextcloud-AI/madlad400-3b-mt-ct2-int8": 2_980_000_000, "k2-fsa/OmniVoice": 3_270_000_000,
    "openbmb/VoxCPM2": 4_960_000_000, "ResembleAI/chatterbox": 3_210_000_000,
    "onnx-community/wespeaker-voxceleb-resnet34-LM": 27_000_000,
    "jncraton/Qwen3-4B-Instruct-2507-ct2-int8": 4_040_000_000, "jncraton/Qwen3-1.7B-ct2-int8": 1_740_000_000,
    "jncraton/Qwen3-0.6B-ct2-int8": 620_000_000,
    "PaddlePaddle/PP-OCRv5_mobile_det_onnx": 4_830_000, "PaddlePaddle/latin_PP-OCRv5_mobile_rec_onnx": 8_050_000,
}
VOICE_ENV_BYTES = 4_800_000_000  # the voice engine's environment (desktop app, locks/voice.txt)


def size(repo: str) -> int:
    return BYTES.get(repo, 500_000_000)


def info() -> dict[str, dict]:
    """repo → {label, purpose, profiles}: what each model is for and which profiles use it."""
    from . import langs
    from .asr import MODELS as ASR
    from .profiles import PROFILES
    from .speakers import SpeakerEmbedder
    from .translate import MODELS as MT

    def purpose(name):
        p = MT[name][3]
        if p is None:
            return i18n.t("Translates between any pair of languages")
        known = sorted((a, b) for a, b in p if a in langs.SOURCES and b in langs.TARGETS)
        return i18n.t("Translates {pairs}", pairs=", ".join(
            i18n.t("from {a} to {b}", a=langs.name(a, langs.ui()), b=langs.name(b, langs.ui())) for a, b in known))

    out = {repo: {"label": i18n.t("Recognition · Whisper {name}", name=name), "purpose": i18n.t("Transcribes the video’s audio")}
           for name, repo in ASR.items()}
    out |= {m[1]: {"label": i18n.t("Translation · {name}", name=name), "purpose": purpose(name)} for name, m in MT.items()}
    out |= {repo: {"label": i18n.t("Voice · {name}", name=VOICE_NAMES[name]),
                   "purpose": i18n.t("Dubs into the chosen language with each person’s voice")}
            for name, repo in VOICE_REPOS.items()}
    out[SpeakerEmbedder.REPO] = {"label": i18n.t("People · speaker identification"),
                                 "purpose": i18n.t("Tells who is speaking in each phrase")}
    from .ocr import DET, REC
    out[DET[0]] = {"label": i18n.t("On-screen text · PP-OCRv5 detection"),
                   "purpose": i18n.t("Finds what’s written in the video")}
    out[REC[0]] = {"label": i18n.t("On-screen text · PP-OCRv5 reading"),
                   "purpose": i18n.t("Reads the video’s text to translate it on screen")}
    from .summarize import MODELS as SUM
    out |= {m.repo: {"label": i18n.t("Summary · {name}", name=m.name), "purpose": i18n.t("Summarizes each video’s content")}
            for m in SUM.values()}
    from .llm import MODELS as AGENT  # each video's agent (vt/agentsvc.py): it also writes the summary
    out |= {m.repo: {"label": i18n.t("Agent · {name}", name=m.name),
                     "purpose": i18n.t("Answers about each video and writes its summary")}
            for m in AGENT.values()}
    for i in out.values():
        i["profiles"] = []
    for pid, prof in PROFILES.items():
        for repo in repos(pid):
            if repo in out:
                out[repo]["profiles"].append(i18n.t(prof["name"]))
    return out


def repos(profile: str) -> list[str]:
    """The models a profile uses, in the order they are used."""
    from . import langs
    from .asr import MODELS as ASR
    from .profiles import PROFILES
    from .speakers import SpeakerEmbedder
    from .translate import MODELS as MT, route

    prof = PROFILES[profile]
    out = [ASR[prof["asr"]]]
    for src in langs.SOURCES:  # the ON_DEMAND ones, with the first video in that language (Translators.prepare)
        if src != langs.target() and src not in langs.ON_DEMAND and MT[route(src, prof["mt"])][1] not in out:
            out.append(MT[route(src, prof["mt"])][1])
    out.append(SpeakerEmbedder.REPO)
    from .ocr import REPOS as OCR_REPOS
    out += list(OCR_REPOS)  # on-screen text (vt/screentext.py): 13 MB, on the CPU
    if prof["voice"]:
        out.append(VOICE_REPOS[VOICE_ENGINE])
    return out


def on_demand(profile: str) -> list[str]:
    """The profile's translators that are downloaded with the first video in their language (langs.ON_DEMAND)."""
    from . import langs
    from .profiles import PROFILES
    from .translate import MODELS as MT, route

    tier = PROFILES[profile]["mt"]
    return list(dict.fromkeys(MT[route(src, tier)][1] for src in langs.ON_DEMAND if src != langs.target()))


def path(repo: str) -> Path:
    if repo.startswith("opus:"):
        from .opusmt import models_dir
        return models_dir() / f"opus-{repo[5:]}"
    from huggingface_hub import constants
    return Path(constants.HF_HUB_CACHE) / ("models--" + repo.replace("/", "--"))


def have(repo: str) -> bool:
    """Is it already downloaded? (a folder with the weights, not halfway)."""
    if repo.startswith("opus:"):
        return (path(repo) / "model.bin").exists()
    snaps = path(repo) / "snapshots"
    return snaps.is_dir() and any(any(s.iterdir()) for s in snaps.iterdir() if s.is_dir()) \
        and not any((path(repo) / "blobs").glob("*.incomplete"))


def voice_env_ok() -> bool:
    from .tts import venv_python
    return venv_python(VOICE_ENGINE).exists()


def plan(profile: str) -> dict:
    """What is missing to use `profile` and what stops being used when switching to it."""
    from .profiles import PROFILES

    names = info()
    need = repos(profile)
    missing = [{"repo": r, "label": names.get(r, {}).get("label", r), "purpose": names.get(r, {}).get("purpose", ""),
                "bytes": size(r)} for r in need if not have(r)]
    voice = PROFILES[profile]["voice"]
    keep = set(need) | set(on_demand(profile))  # what was downloaded for a video in Japanese or Korean stays in use
    unused = [{"repo": r, "label": i["label"], "bytes": _dir_size(path(r))}
              for r, i in names.items() if r not in keep and path(r).exists()]
    return {"profile": profile, "name": PROFILES[profile]["name"], "missing": missing,
            "missing_bytes": sum(m["bytes"] for m in missing), "voice": voice,
            "voice_env": bool(voice and not voice_env_ok()), "voice_env_bytes": VOICE_ENV_BYTES,
            "unused": unused, "unused_bytes": sum(u["bytes"] for u in unused)}


def _dir_size(p: Path) -> int:
    total = 0
    for root, _, files in os.walk(p):
        for f in files:
            try:
                total += os.stat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


def download(repo: str, tqdm_class=None):
    """Only the files that are used, as each engine downloads them when using it. tqdm_class receives the progress
    in Hugging Face bytes (see _byte_counter)."""
    from huggingface_hub import hf_hub_download, snapshot_download

    from .asr import MODELS as ASR
    from .speakers import SpeakerEmbedder
    from .translate import _FILES as MT_FILES, MODELS as MT, model_dir

    from . import ocr

    if repo == SpeakerEmbedder.REPO:
        hf_hub_download(repo, "onnx/model.onnx", tqdm_class=tqdm_class)
    elif repo in ocr.REPOS:  # with the pinned revision (vt/ocr.py)
        rev = dict((ocr.DET, ocr.REC))[repo]
        for f in ("inference.yml", "inference.onnx"):
            hf_hub_download(repo, f, revision=rev, tqdm_class=tqdm_class)
    elif repo.startswith("opus:"):
        model_dir(repo)
    elif repo in {m[1] for m in MT.values()}:  # the same as translate.model_dir
        snapshot_download(repo, allow_patterns=MT_FILES, tqdm_class=tqdm_class)
    elif repo in ASR.values():  # what faster-whisper does (download_model)
        snapshot_download(repo, allow_patterns=["config.json", "preprocessor_config.json", "model.bin",
                                                "tokenizer.json", "vocabulary.*"], tqdm_class=tqdm_class)
    else:
        snapshot_download(repo, tqdm_class=tqdm_class)


def _byte_counter():
    """(tqdm class, function that gives the bytes downloaded so far). With Xet (hf_xet) the file is assembled at
    the end: the folder stays at 0 MB for almost the whole download and the progress arrived all at once on finishing
    (measured: 145 MB in 5 s with the folder at 0 MB). The Hugging Face bars do advance: «Downloading
    bytes» (the network, with Xet) is up to date and «Reconstructing…» (the file) lags behind; without Xet there is a
    bar per file. Network and file are counted separately and the larger wins (adding them would count twice)."""
    from tqdm.auto import tqdm

    got, lock = {"net": 0, "file": 0}, threading.Lock()

    class Bytes(tqdm):
        def __init__(self, *a, **k):
            desc = str(k.get("desc") or "")
            self._kind = None if k.get("unit") != "B" else "net" if desc.startswith("Downloading bytes") else "file"
            k["disable"] = True
            super().__init__(*a, **k)

        def update(self, n=1):
            if self._kind and n:
                with lock:
                    got[self._kind] += n
            return super().update(n)

    return Bytes, lambda: max(got.values())


def prefetch(profile: str, report=None, voice: bool = True) -> list[str]:
    """Downloads the profile's missing models (without voice, except the voice one). report(done, total, name)
    receives the progress in bytes (what the Hugging Face bars count, or the folder size if it is
    larger); without report, it prints
    «Downloading …: NN%|»."""
    names = info()
    todo = [r for r in repos(profile) if not have(r) and (voice or r not in VOICE_REPOS.values())]
    total = sum(size(r) for r in todo)
    done = 0
    for repo in todo:
        label = names.get(repo, {}).get("label", repo)
        stop = threading.Event()
        bar, counted = _byte_counter()

        def watch(repo=repo, label=label, base=done, counted=counted):
            while not stop.wait(1.0):
                now = min(base + max(_dir_size(path(repo)), counted()), total)
                if report:
                    report(now, total, label)
                else:
                    print(f"Downloading {label}: {round(now * 100 / max(total, 1))}%|", flush=True)

        t = threading.Thread(target=watch, daemon=True)
        t.start()
        try:
            download(repo, bar)
        finally:
            stop.set()
            t.join()
        done += max(size(repo), _dir_size(path(repo)))  # the progress never goes backwards
        total = max(total, done)
        if report:
            report(min(done, total), total, label)
    return todo


def remove(repo: str) -> int:
    p = path(repo)
    if not p.exists():
        return 0
    n = _dir_size(p)
    shutil.rmtree(p, ignore_errors=True)
    return n


# ----------------------------------------------------------------------- command line
def _set_target(prefs):
    """The same target the app will start with (Prefs.target): it decides which translators are downloaded."""
    from . import langs

    v = prefs.values
    langs.set_target(v.get("target_lang") or v.get("language") or os.environ.get("TRANSLAY_LANG") or prefs.ui_lang)


def _profiles(data: Path) -> dict:
    from . import hardware, langs, profiles
    from .prefs import Prefs

    prefs = Prefs(data / "prefs.json")
    langs.set_ui(i18n.SOURCE)  # the texts as in the code: the setup screen translates them
    _set_target(prefs)
    hw = hardware.detect()
    rows = profiles.evaluate(hw, level=profiles.gpu_level(hw, prefs.values.get("gpu_level")))
    for r in rows:
        p = plan(r["id"])
        r["download_bytes"] = p["missing_bytes"]
        r["voice_env"] = p["voice_env"]
    return {"recommended": profiles.recommend(hw), "choice": prefs.values.get("perf_profile", "auto"),
            "voice_env_bytes": VOICE_ENV_BYTES, "profiles": rows}


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m vt.modelset", description="Models of each profile (desktop app)")
    p.add_argument("cmd", choices=("profiles", "prepare"))
    p.add_argument("--data-dir", required=True, help="Data folder of the main library")
    p.add_argument("--profile", default="", help="Chosen profile (prepare): auto or one from vt/profiles.py")
    a = p.parse_args(argv)
    data = Path(a.data_dir)
    data.mkdir(parents=True, exist_ok=True)
    if a.cmd == "profiles":
        print(json.dumps(_profiles(data), ensure_ascii=False))
        return
    from . import hardware, langs, profiles
    from .prefs import Prefs

    prefs = Prefs(data / "prefs.json")
    langs.set_ui(os.environ.get("TRANSLAY_LANG") or prefs.ui_lang)
    _set_target(prefs)
    if a.profile:
        prefs.set("perf_profile", a.profile)
    active = profiles.resolve(prefs.values.get("perf_profile", "auto"), hardware.detect())
    last = [0.0]

    def report(done, total, label):
        if time.time() - last[0] > 0.5 or done >= total:
            last[0] = time.time()
            print(f"PROGRESS {done} {total} {label}", flush=True)

    prefetch(active, report, voice=voice_env_ok())
    print("PROGRESS 1 1 done", flush=True)


if __name__ == "__main__":
    sys.exit(main())
