"""Test data for the end-to-end tests: a new data folder, built with the server's own code (vt.vaults, vt.store),
without depending on private videos or on the network.

  Main    3 videos (one with two people), private
  Public  2 videos, public with the "view" permission (View only)
  Open    1 video, public with the "import" permission (View and import)

Each video is a short clip made with ffmpeg (a test picture and a tone), with its thumbnail and a translated transcript
(fully processed, except the second one of each library, which is left half done). The dubbed sentences have no audio of
their own: the player uses the original (what matters here is the interface and the permissions, not the voice).

The app runs in English and translates into Spanish.

    python tests/e2e/fixture.py <folder>
"""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

LINES = [
    ("Welcome to the kitchen.", "Bienvenido a la cocina."),
    ("Today we make bread at home.", "Hoy hacemos pan en casa."),
    ("First, mix the flour and the water.", "Primero, mezcla la harina y el agua."),
    ("Let it rest for one hour.", "Déjalo reposar una hora."),
    ("Then bake it until it is golden.", "Luego hornéalo hasta que esté dorado."),
]
LIBRARIES = [
    # (expected id, name, access, permission, videos); the access and permission values are the stored ones
    ("principal", "Main", "private", "view", [("e2emain0001", "Homemade bread"), ("e2emain0002", "Quick sauces"),
                                             ("e2emain0003", "A talk between two people")]),
    ("public", "Public", "public", "view", [("e2epub00001", "Public video one"), ("e2epub00002", "Public video two")]),
    ("open", "Open", "public", "import", [("e2eopen0001", "Video to import")]),
]
SECONDS = 12


def clip(out: Path, seconds: int, freq: int):
    if out.exists():
        return
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=25:d={seconds}",
                    "-f", "lavfi", "-i", f"sine=frequency={freq}:duration={seconds}", "-c:v", "libx264", "-preset",
                    "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(out)], check=True)


def thumb(src: Path, out: Path):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", "2", "-i", str(src), "-frames:v", "1", "-vf", "scale=480:-2",
                    str(out)], check=True)


def build(data: Path, cache: Path | None = None) -> dict:
    """cache: folder where the generated clips stay for the next time (they are copied to the library)."""
    import shutil

    from vt import langs
    from vt.vaults import Vaults

    data.mkdir(parents=True, exist_ok=True)
    (data / "prefs.json").write_text(json.dumps({"welcomed": True, "import_mode": "download", "theme_mode": "light",
                                                 "language": "en", "target_lang": "es"}), encoding="utf-8")
    langs.set_ui("en")  # as the server will do with those preferences
    langs.set_target("es")
    vaults = Vaults(data)
    made = {}
    for n, (want, name, mode, perm, videos) in enumerate(LIBRARIES):
        v = vaults.main if want == "principal" else vaults.create(name)
        assert v.id == want, (v.id, want)
        if mode != "private":
            v.meta["access"] = {"mode": mode, "perm": perm}
            v.save_meta()
            vaults._save()  # the access is stored on this computer, not in the folder
        lib_dir = v.root / "library"
        lib_dir.mkdir(parents=True, exist_ok=True)
        for k, (vid, title) in enumerate(videos):
            media = lib_dir / f"{vid}.mp4"
            src = (cache or lib_dir) / f"{vid}.mp4"
            src.parent.mkdir(parents=True, exist_ok=True)
            clip(src, SECONDS, 300 + 80 * (n * 3 + k))
            if src != media:
                shutil.copyfile(src, media)
            thumb(media, lib_dir / f"{vid}.jpg")
            v.library.register(vid, title=title, duration=float(SECONDS), source="file", media=f"/media/lib/{vid}.mp4",
                               thumb=f"/media/lib/{vid}.jpg")
            tr = v.store.open(vid, f"{vid}.mp4")
            tr.set_lang("en")
            for i, (en, es) in enumerate(LINES):
                seg, _ = tr.add_segment(i * 2.2 + 0.3, i * 2.2 + 2.1, en, es, "fixture")
                seg["speaker"] = i % 2 if "two people" in title else 0
            if k != 1:
                tr.add_covered(0.0, float(SECONDS))  # fully processed (the second one of each library is left half done)
            else:
                tr.add_covered(0.0, 4.0)  # half done: only the owner's queue processes what is missing
            tr.save()
            if vid == "e2emain0001":  # a separated background (vt/separation.py): what the player plays when dubbed
                bg = v.root / "audio" / vid / "fondo.m4a"
                bg.parent.mkdir(parents=True, exist_ok=True)
                subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"sine=frequency=180:duration={SECONDS}",
                                "-ac", "2", "-c:a", "aac", str(bg)], check=True)
                v.library.set_field(vid, bg=f"/audio/{vid}/fondo.m4a")
                # and its dubbed voice in each sentence: without it the original isn't muted (a voice is missing there)
                for seg in tr.segments:
                    name = f"{seg['id']}.{tr.target}.wav"
                    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=520:duration=1.6",
                                    "-ar", "24000", "-ac", "1", str(bg.parent / name)], check=True)
                    seg["dub"] = {"file": f"{vid}/{name}", "dur": 1.6, "rate": 1.0, "voice": seg.get("speaker")}
                tr.save()
            made.setdefault(v.id, []).append(vid)
    return made


if __name__ == "__main__":
    print(json.dumps(build(Path(sys.argv[1])), indent=1))
