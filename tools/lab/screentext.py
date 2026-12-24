"""On-screen text lab (vt/screentext.py, vt/textkind.py) with real videos.

  python tools/lab/screentext.py                 downloads the missing stretches and reads them all
  python tools/lab/screentext.py --only fire-py  only those (by name)
  python tools/lab/screentext.py --sheets 8      also, 8 review sheets per video

Scenarios: programming (code, commands, comments), talks with slides, classes, marketing with lots of text that
changes fast (kinetic typography) and animated explainers.
Only a stretch of each video is downloaded (720p, H.264) to data/labs/screentext/videos/.

Output in data/labs/screentext/out/<name>/:
  items.json     each element with its type, time, box and reading
  kinds.txt      the lines grouped by type, to review by eye what was translated and what was not
  sheet-NN.png   frames with the boxes painted by type (blue text, green comment, red code,
                 orange command, violet link) and their number in kinds.txt
  stats.json     CPU time against video time, frames read and reused
"""

import argparse
import json
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from vt import screentext, textkind  # noqa: E402
from vt.ocr import OCR  # noqa: E402

LAB = ROOT / "data" / "labs" / "screentext"
# name → (YouTube id, from, to, scenario)
VIDEOS = {
    "talk-agents": ("pz74r-4dGfQ", 240, 480, "technical talk with slides and code"),
    "fire-py": ("x7X9w_GIm1s", 0, 144, "fast programming: code and text (Fireship)"),
    "fire-docker": ("Gjnup-PuquQ", 0, 127, "commands and code (Fireship)"),
    "vscode-py": ("6i3e-j3wSf0", 150, 330, "VS Code editor, Python course"),
    "linux-cmds": ("gd7BXuUQ91w", 60, 240, "terminal: many commands"),
    "slides-mck": ("HnlWiVs9P5o", 60, 240, "consulting slides with lots of text"),
    "econ": ("o6UXRZ2XwgU", 300, 480, "economics explainer class"),
    "mit-lecture": ("_OkTw766oCs", 600, 780, "class with a blackboard (MIT)"),
    "funnel": ("jQjOD579jhI", 0, 149, "marketing: funnel explained"),
    "kinetic-grow": ("VpTlfD5gqlg", 0, 25, "marketing in kinetic typography (fast text)"),
    "kinetic-brand": ("TDC7eVrkduY", 0, 37, "brand in kinetic typography"),
    "explainer-16": ("k0OmnkE6f4E", 0, 185, "16 explainer video styles (marketing)"),
    "ted-vitamins": ("ISZLTJH5lYg", 0, 150, "educational animation (TED-Ed)"),
    # challenges: mixed text and code, syntax that looks like prose, prose that looks like code
    "jupyter-md": ("uVLzL5E-YBM", 60, 240, "challenge: Jupyter with Markdown cells (#, *, lists) and code"),
    "regex": ("sXQxhojSdZM", 0, 142, "challenge: regular expressions (symbols without words)"),
    "html": ("salY_Sm6mv4", 30, 210, "challenge: HTML with text inside tags"),
    "compose": ("Qw9zlE3t8Ko", 120, 300, "challenge: Docker Compose YAML (key: value looks like text)"),
    "traceback": ("g9O9j34Vxww", 60, 240, "challenge: error traces (prose inside the terminal)"),
    "excel": ("xIynD1gFOLo", 60, 240, "challenge: Excel formulas and cells with text"),
    "sql": ("kbKty5ZVKMY", 120, 300, "challenge: SQL (keywords in everyday English)"),
    "git": ("rE2zRhZdjFU", 120, 300, "challenge: git in the terminal (output with prose messages)"),
    "3b1b": ("fNk_zzaMoSs", 60, 240, "challenge: animated math (formulas and loose words)"),
    # round 7: news, presentations, product demos
    "news-gfx": ("1mqz2tOI2tY", 0, 107, "challenge: news graphics (lower thirds, ticker, clock)"),
    "slides-dos": ("tEF2vNP3S9A", 0, 180, "class over slides (bullets, good and bad examples)"),
    "saas-demo": ("NqfVmc8wrlU", 30, 210, "demo of a SaaS product (a web app's interface)"),
    "bullets-ppt": ("Ksvrn0VqOOY", 60, 240, "challenge: building bullets in PowerPoint (Office interface and text)"),
}
COLORS = {"text": (40, 120, 255), "comment": (30, 170, 60), "code": (230, 40, 40), "command": (245, 140, 0),
          "link": (150, 60, 220), "email": (150, 60, 220)}


def fetch(name: str) -> Path:
    vid, a, b, _ = VIDEOS[name]
    out = LAB / "videos" / f"{name}.mp4"
    if out.exists():
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "yt_dlp", "-q", "--no-warnings", "-f",
           "bv*[height<=720][vcodec^=avc1]+ba[ext=m4a]/b[height<=720]", "--merge-output-format", "mp4",
           "--download-sections", f"*{a}-{b}", "-o", str(out),
           f"https://www.youtube.com/watch?v={vid}"]
    subprocess.run(cmd, check=True, timeout=900)
    return out


def sheets(path: Path, items: list[dict], out: Path, n: int):
    """Frames with the boxes of what was on screen, painted by type and numbered."""
    import av
    from PIL import Image, ImageDraw

    if not items or n <= 0:
        return
    ends = max(it["end"] for it in items)
    # the moments with the most elements at once, spread over the video
    marks = sorted({round(it["start"] + min(1.0, (it["end"] - it["start"]) / 2), 1) for it in items})
    step = max(1, len(marks) // n)
    times = marks[::step][:n]
    with av.open(str(path)) as c:
        s = c.streams.video[0]
        for k, t in enumerate(times):
            c.seek(int(max(0, t - 2) / s.time_base), stream=s)
            fr = next((f for f in c.decode(s) if f.time is not None and f.time >= t), None)
            if fr is None or t > ends:
                continue
            img = fr.to_image()
            d = ImageDraw.Draw(img)
            for it in items:
                if it["start"] <= t < it["end"]:
                    x, y, w, h = it["box"]
                    W, H = img.size
                    col = COLORS.get(it["kind"], (128, 128, 128))
                    d.rectangle([x * W, y * H, (x + w) * W, (y + h) * H], outline=col, width=3)
                    d.text((x * W + 2, max(0, y * H - 12)), f"{it['id']}", fill=col)
            img.save(out / f"sheet-{k:02d}.png")


def run(name: str, ocr, n_sheets: int) -> dict:
    path = fetch(name)
    out = LAB / "out" / name
    out.mkdir(parents=True, exist_ok=True)
    items: list[dict] = []
    t0 = time.perf_counter()
    cpu0 = time.process_time()

    def emit(found, upto):
        items.extend(found)
    screentext.scan(path, ocr, emit=emit)
    wall, cpu = time.perf_counter() - t0, time.process_time() - cpu0
    for i, it in enumerate(sorted(items, key=lambda x: (x["start"], x["box"][1]))):
        it["id"] = i
    items.sort(key=lambda x: x["id"])
    import av

    with av.open(str(path)) as c:
        dur = float(c.duration or 0) / 1e6
    kinds = Counter(it["kind"] for it in items)
    stats = {"name": name, "scenario": VIDEOS[name][3], "video_s": round(dur, 1), "wall_s": round(wall, 1),
             "cpu_s": round(cpu, 1), "x_realtime": round(dur / wall, 2) if wall else None,
             "items": len(items), "kinds": dict(kinds)}
    (out / "items.json").write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "stats.json").write_text(json.dumps(stats, ensure_ascii=False, indent=1), encoding="utf-8")
    lines = []
    for k in [k for k in textkind.KINDS if k != "noise"]:
        sel = [it for it in items if it["kind"] == k]
        if not sel:
            continue
        lines.append(f"== {textkind.KINDS[k].label} ({len(sel)})")
        for it in sel:
            txt = it["text"].replace("\n", " ⏎ ")
            lines.append(f"  #{it['id']:<4} {it['start']:7.2f}-{it['end']:7.2f} [{it['conf']:.2f}] {txt}")
    (out / "kinds.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    sheets(path, items, out, n_sheets)
    return stats


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--only", nargs="*", help="names from VIDEOS")
    ap.add_argument("--sheets", type=int, default=6, help="review sheets per video")
    ap.add_argument("--threads", type=int, default=3, help="OCR threads (in the app: a quarter of the computer)")
    a = ap.parse_args()
    ocr = OCR(a.threads)
    rows = []
    for name in a.only or VIDEOS:
        try:
            st = run(name, ocr, a.sheets)
        except Exception as e:  # noqa: BLE001 — one failing video does not stop the others
            print(f"{name}: failed ({e})", flush=True)
            continue
        rows.append(st)
        print(f"{name:14} {st['video_s']:6.0f} s of video in {st['wall_s']:5.0f} s ({st['x_realtime']}x) · "
              f"{st['items']} elements {st['kinds']}", flush=True)
    (LAB / "out" / "summary.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
