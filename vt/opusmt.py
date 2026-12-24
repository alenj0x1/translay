"""Opus-MT translators prepared here, from the official Helsinki-NLP release.

Some pairs (Portuguese → Spanish, with the multilingual itc-itc model) have no published
CTranslate2 version. Instead of depending on a third-party conversion,
Translay downloads the official OPUS-MT file (pinned version, SHA-256 verified), converts it
with the CTranslate2 converter (numpy only, no torch: ~3 s) and leaves the
model in float16 next to the other downloaded models. The intermediates are deleted.

  PUBLISHED  name → (URL, SHA-256, bytes) of each model
  ensure(name) → folder of the ready model (prepares it the first time)

Model license: CC-BY-4.0 or Apache-2.0 (Helsinki-NLP / Tatoeba Challenge); the original LICENSE and
README stay in the model's folder.
"""

import hashlib
import os
import shutil
import tempfile
import threading
import urllib.request
import zipfile
from pathlib import Path

from . import i18n

PUBLISHED = {
    "itc-itc": (
        "https://object.pouta.csc.fi/Tatoeba-MT-models/itc-itc/opusTCv20210807_transformer-big_2022-08-10.zip",
        "c2546351ab204a161f6a8dc5afe16438c654870c5b0b1bd96c9cf02999d537eb",
        789084111,
    ),
    # Spanish, Portuguese and other Romance languages → English (tc-bible, 2024; Apache-2.0)
    "roa-eng": (
        "https://object.pouta.csc.fi/Tatoeba-MT-models/roa-eng/opusTCv20230926max50+bt+jhubc_transformer-big_2024-08-17.zip",
        "4278d8688812e5f8eada1404c1496a96217a77bf7f4de06b763590fa443edf0c",
        866476470,
    ),
}
_KEEP = ("decoder.yml", "source.spm", "target.spm", "LICENSE", "README.md")
_lock = threading.Lock()


def models_dir() -> Path:
    """Next to the Hugging Face cache (the other models are there)."""
    from huggingface_hub import constants
    return Path(os.environ.get("TRANSLAY_MODELS") or Path(constants.HF_HUB_CACHE) / "translay")


def _download(url: str, sha: str, size: int, dest: Path, log):
    h = hashlib.sha256()
    done, step = 0, size // 10
    with urllib.request.urlopen(url, timeout=60) as r, open(dest, "wb") as f:
        while chunk := r.read(1 << 20):
            f.write(chunk)
            h.update(chunk)
            done += len(chunk)
            if done // step != (done - len(chunk)) // step:
                log(f"downloading translator: {min(100, round(100 * done / size))} %")
    if h.hexdigest() != sha:
        raise RuntimeError(i18n.t("the downloaded translator doesn't match the published version; it was discarded"))


def ensure(name: str, log=print) -> Path:
    """CTranslate2 folder of model `name` (from PUBLISHED); prepares it if missing."""
    out = models_dir() / f"opus-{name}"
    if (out / "model.bin").exists():
        return out
    url, sha, size = PUBLISHED[name]
    with _lock:
        if (out / "model.bin").exists():
            return out
        import ctranslate2.converters as conv
        import yaml

        out.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
            tmp = Path(tmp)
            log(f"preparing translator Opus-MT {name} (only once)")
            _download(url, sha, size, tmp / "model.zip", log)
            raw = tmp / "raw"
            with zipfile.ZipFile(tmp / "model.zip") as z:
                z.extract("decoder.yml", raw)
                cfg = yaml.safe_load((raw / "decoder.yml").read_text(encoding="utf-8"))
                for member in {*cfg["models"], *cfg["vocabs"], *_KEEP}:
                    if "/" in member or "\\" in member or member.startswith("."):
                        raise RuntimeError(f"unexpected file in the model: {member}")
                    z.extract(member, raw)
            (tmp / "model.zip").unlink()
            built = tmp / "ct2"
            conv.OpusMTConverter(str(raw)).convert(str(built), quantization="float16")
            for f in ("source.spm", "target.spm", "LICENSE", "README.md"):
                shutil.copy(raw / f, built / f)
            shutil.rmtree(raw)
            if out.exists():
                shutil.rmtree(out)
            built.replace(out)  # atomic: it is either complete or not there
        log(f"translator Opus-MT {name} ready")
    return out
