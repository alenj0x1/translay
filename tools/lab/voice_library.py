"""Builds a Translay library with what tools/lab/dub_quality.py left, to compare engines by watching the videos.

Each sample appears once per engine («OmniVoice · Course», «Qwen3-TTS · Course») in a collection, with the video, the
text in both languages and each sentence's voice. It is a separate folder: it does not touch anyone's library.

  python tools/lab/voice_library.py --results data/labs/voice_real --samples samples --out data/labs/voice_library
  python run.py --no-browser --port 8812 --data-dir data/labs/voice_library --device cpu --voice omnivoice --translator opus-big

--source sample=video.mp4@start takes the image from that stretch of the original video (samples may carry only audio).
--whole Title=data/id=video.mp4 adds an already processed video, with its dubbing, from another data folder (someone's
library, or a final_speed.py run): this way the earlier dubbing and the final pass's one are seen side by side. With
@N it takes only the first N sentences (id@250). It reads from that folder without touching it.
It can be repeated as more samples finish: it rebuilds those that changed and keeps the rest.
"""

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from vt.jsonio import write_json  # noqa: E402

ENGINES = {"base": ("OmniVoice", "omnivoice"), "qwen3tts": ("Qwen3-TTS", "qwen3tts")}


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *map(str, args)], check=True)


def clip(sample: str, samples: Path, sources: dict, dest: Path):
    """The sample with its image: that of the original stretch if given, with the sample's audio."""
    own = samples / f"{sample}.mp4"
    if sample not in sources:
        shutil.copyfile(own, dest)
        return
    video, start = sources[sample]
    ffmpeg("-ss", start, "-i", video, "-i", own, "-map", "0:v:0", "-map", "1:a:0", "-shortest", "-vf", "scale=-2:720",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
           "-movflags", "+faststart", dest)


def seconds(media: Path) -> float:
    """How long the whole video lasts, which can exceed how long its audio lasts."""
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(media)],
                       capture_output=True, text=True, check=True)
    return round(float(r.stdout), 2)


def add(out: Path, vid: str, title: str, engine: str, meta: dict, src: Path, media: Path):
    """Copies a result: the video, its thumbnail, the transcript and each sentence's voice. Returns its record."""
    lib, audio = out / "library", out / "audio" / vid
    shutil.copyfile(media, lib / f"{vid}.mp4")
    ffmpeg("-ss", min(4, meta["duration"] / 2), "-i", media, "-frames:v", 1, "-vf", "scale=640:-2", lib / f"{vid}.jpg")
    shutil.rmtree(audio, ignore_errors=True)
    audio.mkdir(parents=True)
    segments, duration = [], seconds(media)
    for i, f in enumerate(meta["sentences"]):
        name = f"{i + 1}.es.wav"
        shutil.copyfile(src / f["dub"], audio / name)
        segments.append({"id": i + 1, "start": f["start"], "end": f["end"], "text": f["text"], "translation": f["es"],
                         "speaker": f["speaker"], "tr_model": "opus-big",
                         "dub": {"file": f"{vid}/{name}", "dur": round(f["placed_end"] - f["placed_start"], 3),
                                 "rate": f["rate"], "gpu": f["gpu"], "engine": engine, "voice": f["speaker"], "text": f["es"]}})
    now = time.time()
    write_json(out / "transcripts" / f"{vid}.json", {
        "id": vid, "name": title, "segments": segments, "covered": [[0.0, duration + 1]], "next_id": len(segments) + 1,
        "created": now, "updated": now, "target": "es", "lang": "en"})
    return {"id": vid, "title": title, "renamed": True, "source": "file", "duration": duration, "added": now,
            "opened": now, "position": 0, "lang": "en", "mode": "translate", "media": f"/media/lib/{vid}.mp4",
            "thumb": f"/media/lib/{vid}.jpg", "progress": {"asr": 1.0, "dub": 1.0}}


def whole(out: Path, vid: str, title: str, data: Path, src_id: str, limit: int, media: Path):
    """A whole video (or its first sentences) just as it was left in another data folder."""
    tr = json.loads((data / "transcripts" / f"{src_id}.json").read_text(encoding="utf-8"))
    segs = sorted(tr["segments"], key=lambda x: x["start"])
    dest = out / "library" / f"{vid}.mp4"
    dest.unlink(missing_ok=True)
    if limit and limit <= len(segs):
        segs = segs[:limit]
        ffmpeg("-i", media, "-t", round(segs[-1]["end"] + 2, 2), "-c", "copy", "-movflags", "+faststart", dest)
    else:
        try:
            dest.hardlink_to(media)  # same disk: takes no space
        except OSError:
            shutil.copyfile(media, dest)
    ffmpeg("-ss", 30, "-i", dest, "-frames:v", 1, "-vf", "scale=640:-2", out / "library" / f"{vid}.jpg")
    audio = out / "audio" / vid
    shutil.rmtree(audio, ignore_errors=True)
    audio.mkdir(parents=True)
    for x in segs:
        d = x.get("dub")
        wav = data / "audio" / d["file"] if d else None
        if not wav or not wav.exists():
            x.pop("dub", None)
            continue
        shutil.copyfile(wav, audio / wav.name)
        d["file"] = f"{vid}/{wav.name}"
    now, duration = time.time(), seconds(dest)
    write_json(out / "transcripts" / f"{vid}.json", {
        "id": vid, "name": title, "segments": segs, "covered": [[0.0, duration + 1]], "next_id": max(x["id"] for x in segs) + 1,
        "created": now, "updated": now, "target": tr.get("target", "es"), "lang": tr.get("lang", "en"),
        "speakers": tr.get("speakers", {}), "people_pass": 1, "final_pass": 1})
    return {"id": vid, "title": title, "renamed": True, "source": "file", "duration": duration, "added": now,
            "opened": now, "position": 0, "lang": "en", "mode": "translate", "media": f"/media/lib/{vid}.mp4",
            "thumb": f"/media/lib/{vid}.jpg", "progress": {"asr": 1.0, "dub": 1.0}}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--results", nargs="+", default=[], help="dub_quality.py results folders")
    p.add_argument("--samples", default=str(ROOT / "samples"), help="folder with the samples (<sample>.mp4)")
    p.add_argument("--source", action="append", default=[], help="sample=video.mp4@start (the original's image)")
    p.add_argument("--title", action="append", default=[], help="sample=Title")
    p.add_argument("--whole", action="append", default=[], help="Title=data/id[@sentences]=video.mp4")
    p.add_argument("--name", default="Voice comparison", help="name of the library and of the collection")
    p.add_argument("--out", required=True)
    a = p.parse_args()
    out, samples = Path(a.out), Path(a.samples)
    sources = {k: (v.rsplit("@", 1)[0], float(v.rsplit("@", 1)[1])) for k, v in (s.split("=", 1) for s in a.source)}
    titles = dict(s.split("=", 1) for s in a.title)
    for d in ("library", "transcripts", "audio", "clips"):
        (out / d).mkdir(parents=True, exist_ok=True)
    path = out / "library.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"videos": {}, "collections": []}
    found = {}
    for res in map(Path, a.results):
        for f in res.glob("*/*/sentences.json"):
            found[f.parent.name, f.parent.parent.name] = f
    order = list(titles) + sorted({s for s, _ in found} - set(titles))
    new, items = 0, []
    for w in a.whole:
        title, where, media = w.split("=", 2)
        where, _, limit = where.partition("@")
        data_dir, src_id = Path(where).parent, Path(where).name
        vid = "cmp_" + "".join(c if c.isalnum() and c.isascii() else "_" for c in title.lower())
        items.append(vid)
        tr = data_dir / "transcripts" / f"{src_id}.json"
        v = data["videos"].get(vid)
        if v and v["added"] > tr.stat().st_mtime:
            continue
        data["videos"][vid] = whole(out, vid, title, data_dir, src_id, int(limit or 0), Path(media))
        new += 1
    for sample in order:
        for variant, (label, engine) in ENGINES.items():
            f = found.get((sample, variant))
            if f is None:
                continue
            vid = f"cmp_{sample}_{engine}"
            items.append(vid)
            v = data["videos"].get(vid)
            if v and v["added"] > f.stat().st_mtime:
                continue
            media = out / "clips" / f"{sample}.mp4"
            if not media.exists():
                clip(sample, samples, sources, media)
            data["videos"][vid] = add(out, vid, f"{label} · {titles.get(sample, sample.capitalize())}", engine,
                                      json.loads(f.read_text(encoding="utf-8")), f.parent, media)
            new += 1
    # the app sorts them from last added to first: the first sample, on top
    now = time.time()
    for n, vid in enumerate(items):
        data["videos"][vid]["added"] = data["videos"][vid]["opened"] = now - n
    data["collections"] = [c for c in data["collections"] if c["id"] != "comparacion"] + [
        {"id": "comparacion", "name": a.name, "items": items, "created": now}]
    write_json(path, data)
    write_json(out / "vault.json", {"name": a.name, "color": "#00a5cf", "icon": "flask", "prefs": {}})
    if not (out / "prefs.json").exists():  # only for viewing: without redoing anything when opening a video
        write_json(out / "prefs.json", {"welcomed": True, "language": "es", "bg_separate": False, "dub_fit": False,
                                        "summary_mode": "manual", "autoplay_next": False})
    print(f"{out}: {len(items)} videos ({new} new)")


if __name__ == "__main__":
    main()
