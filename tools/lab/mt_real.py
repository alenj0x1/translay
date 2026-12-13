"""Lab: MADLAD alone vs MADLAD + a local model with context, on real videos with official subtitles.

The material is videos whose channel publishes its own Spanish subtitles (a human translation to compare with):
  data/labs/twice/<id>/audio.m4a + audio.es.vtt (+ en, ja). Downloaded once, never committed (data/ is ignored).

Two steps, as tools/lab/dub_quality.py:
  produce   slow, cached in data/labs/mt_real/<id>.json: Translay's recognition (vt/streaming.py, language detected
            as the queue does), MADLAD with the app's text rules (translate_many) and the local model's revision with
            the two sentences before (tools/lab/mt_context_llm.py › prompt). Records VRAM at each stage (with Whisper
            and MADLAD still loaded, as in the app) and the model's ms per sentence.
  score     seconds: chrF against the official Spanish subtitles in 30 s windows (both texts of a window joined, so
            different sentence cuts don't matter). Lines in brackets are on-screen captions, not speech: left out.
            Also: % of sentences the model changed. Writes grade.json for the blind grading page.

    python tools/lab/mt_real.py                     # every video in data/labs/twice
    python tools/lab/mt_real.py --only-score
"""

import argparse
import json
import random
import re
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from langs_mt import chrf  # noqa: E402

SRC = ROOT / "data" / "labs" / "twice"
OUT = ROOT / "data" / "labs" / "mt_real"
WINDOW_S = 30.0
REVISE = ("ko", "ja")


# ------------------------------------------------------------------ subtitles
def read_vtt(path: Path) -> list[tuple[float, float, str]]:
    """Speech cues (start, end, text). Lines all in brackets are captions of what's on screen."""
    def secs(t):
        h, m, s = t.split(":") if t.count(":") == 2 else ("0", *t.split(":"))
        return int(h) * 3600 + int(m) * 60 + float(s)

    cues = []
    for block in path.read_text(encoding="utf-8").split("\n\n"):
        lines = [x.strip() for x in block.strip().splitlines()]
        tl = next((i for i, x in enumerate(lines) if "-->" in x), None)
        if tl is None:
            continue
        a, b = [secs(x.split()[0]) for x in lines[tl].split("-->")]
        text = re.sub(r"<[^>]+>", "", " ".join(x for x in lines[tl + 1:] if x))
        text = re.sub(r"\s+", " ", re.sub(r"\([^)]*\)", " ", text)).strip()  # captions, also over two lines
        if text and cues and cues[-1][2] == text and a - cues[-1][1] < 1.0:
            cues[-1] = (cues[-1][0], b, text)  # the same line shown again right after: one cue
        elif text:
            cues.append((a, b, text))
    return cues


# ------------------------------------------------------------------ produce
class VramPeak:
    """Highest memory.used (MB) while a stage runs (sampled every 0.25 s)."""

    def __enter__(self):
        self.peak, self._stop = 0, threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()
        return self

    def _run(self):
        while not self._stop.is_set():
            out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                                 capture_output=True, text=True).stdout
            if out.strip():
                self.peak = max(self.peak, int(out.split()[0]))
            self._stop.wait(0.25)

    def __exit__(self, *a):
        self._stop.set()
        self._t.join()


def produce(vid: str, model: str, build: str) -> dict:
    from mt_context_llm import ask, prompt
    from tools.eval_pipeline import stream
    from tools.eval_tts import decode
    from vt import llm
    from vt.asr import WhisperASR
    from vt.streaming import StreamingTranscriber, speech_samples, vote_language
    from vt.translate import load_translator, route

    res = {"id": vid, "model": model, "vram_mb": {}}
    audio = decode(SRC / vid / "audio.m4a", 16000)
    res["dur_s"] = round(len(audio) / 16000, 1)
    with VramPeak() as v:
        asr = WhisperASR()
        asr.warmup()
        # language: as the queue, voting over voice taken from several points of the video
        lang, prob = vote_language([asr.detect_probs(x) for x in speech_samples(audio)])
        res["lang"], res["lang_prob"] = lang, round(prob, 2)
        t = time.perf_counter()
        st = StreamingTranscriber(asr, language=lang)
        segs = [s for s in stream_with(st, audio, stream)]
        res["asr_s"] = round(time.perf_counter() - t, 1)
    res["vram_mb"]["whisper"] = v.peak
    with VramPeak() as v:
        mt = load_translator(route(lang, "big", "es"), src=lang, tgt="es")
        t = time.perf_counter()
        drafts = mt.translate_many([s.text for s in segs])
        res["mt_s"] = round(time.perf_counter() - t, 1)
    res["vram_mb"]["whisper+mt"] = v.peak
    res["mt"] = mt.name
    rows = [{"start": round(s.start, 2), "end": round(s.end, 2), "src": s.text, "mt": d or ""} for s, d in zip(segs, drafts)]
    if lang in REVISE:
        exe = llm.ensure(build, ROOT / "data" / "labs" / "agent")
        with VramPeak() as v:  # Whisper and MADLAD stay loaded: does it fit next to them?
            srv = llm.Server(exe, llm.model_file(model), ctx=4096, gpu_layers=0 if build == "cpu" else 99)
            srv.start()
            try:
                ask(srv, "Hola")
                ms = []
                for i, r in enumerate(rows):
                    ctx = [x["src"] for x in rows[max(0, i - 2):i]]
                    got, t = ask(srv, prompt(lang, ctx, r["src"], r["mt"]))
                    r["llm"] = got or r["mt"]
                    ms.append(t)
            finally:
                srv.stop()
        res["vram_mb"]["whisper+mt+llm"] = v.peak
        res["llm_ms"] = {"median": round(statistics.median(ms)), "p95": round(sorted(ms)[int(0.95 * len(ms)) - 1])}
    res["rows"] = rows
    del mt, asr
    return res


def stream_with(st, audio, stream):
    """The whole file through the transcriber as fast as the GPU allows, as the queue does (eval_pipeline.stream
    paces it like a live recording: a 20 min video took 20 min)."""
    from vt.streaming import Segment
    segs, step, sr = [], 1600, 16000
    for i in range(0, len(audio), step):
        st.feed(i / sr, audio[i:i + step])
        if st.ready():
            segs += [e for e in st.step() if isinstance(e, Segment)]
    segs += [e for e in st.flush() if isinstance(e, Segment)]
    return segs


# ------------------------------------------------------------------ score
def windows(items, end_s):
    """Text of each 30 s window (by the middle of each item)."""
    n = int(end_s // WINDOW_S) + 1
    out = [[] for _ in range(n)]
    for a, b, text in items:
        out[min(n - 1, int(((a + b) / 2) // WINDOW_S))].append(text)
    return [" ".join(x) for x in out]


def score(res: dict) -> dict:
    vtt = SRC / res["id"] / "audio.es.vtt"
    if not vtt.exists():
        return {}
    cues = read_vtt(vtt)
    end = max([c[1] for c in cues] + [r["end"] for r in res["rows"]])
    ref = windows(cues, end)
    keep = [i for i, x in enumerate(ref) if x.strip()]  # windows with official speech
    out = {}
    for k in ("mt", "llm"):
        if all(k in r for r in res["rows"]):
            hyp = windows([(r["start"], r["end"], r[k]) for r in res["rows"]], end)
            out[f"chrf_{k}"] = round(chrf([hyp[i] for i in keep], [ref[i] for i in keep]), 2)
    if "chrf_llm" in out:
        out["changed_pct"] = round(100 * sum(r["llm"] != r["mt"] for r in res["rows"]) / max(1, len(res["rows"])), 1)
    out["windows"] = len(keep)
    return out


def grading(results: list[dict], n: int = 60, seed: int = 7) -> list[dict]:
    """Sentences the model changed, mixed across videos; A/B order hidden and random."""
    rnd = random.Random(seed)
    pool = []
    for res in results:
        cues = read_vtt(SRC / res["id"] / "audio.es.vtt") if (SRC / res["id"] / "audio.es.vtt").exists() else []
        for i, r in enumerate(res["rows"]):
            if "llm" in r and r["llm"] != r["mt"]:
                ref = " ".join(c[2] for c in cues if c[0] < r["end"] + 0.5 and c[1] > r["start"] - 0.5)
                if cues and not ref:  # nobody speaks there in the official subtitles: Whisper made it up
                    continue
                pool.append({"video": res["id"], "lang": res["lang"], "start": r["start"], "end": r["end"], "src": r["src"], "ref": ref,
                             "before": [x["src"] for x in res["rows"][max(0, i - 2):i]], "mt": r["mt"], "llm": r["llm"]})
    rnd.shuffle(pool)
    items = []
    for k, p in enumerate(pool[:n]):
        flip = rnd.random() < 0.5
        title = SRC / p["video"] / "title.txt"
        items.append({**p, "n": k + 1, "a": p["llm"] if flip else p["mt"], "b": p["mt"] if flip else p["llm"],
                      "a_is": "llm" if flip else "mt", "lang": p.get("lang", ""),
                      "title": title.read_text(encoding="utf-8").strip() if title.exists() else p["video"]})
    return items


# ------------------------------------------------------------------ blind grading page
def serve(port: int):
    """http://127.0.0.1:<port>: tools/lab/mt_real_grade.html, one changed sentence at a time, A and B in random
    order. The page never gets which is which (a_is stays here); grades go to data/labs/mt_real/grades.json."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    items = json.loads((OUT / "grade.json").read_text(encoding="utf-8"))
    store = OUT / "grades.json"
    page = Path(__file__).with_name("mt_real_grade.html").read_bytes()
    fonts = ROOT / "web" / "fonts"
    hidden = [{k: v for k, v in it.items() if k not in ("a_is", "mt", "llm")} for it in items]

    def summary():
        g = json.loads(store.read_text(encoding="utf-8")) if store.exists() else {}
        rank = {"bien": 2, "media": 1, "mal": 0}
        s = {"llm_better": 0, "mt_better": 0, "same": 0, "llm_ok": 0, "mt_ok": 0, "graded": 0}
        for it in items:
            x = g.get(str(it["n"])) or {}
            if not (x.get("a") and x.get("b")):
                continue
            llm, mt = (x["a"], x["b"]) if it["a_is"] == "llm" else (x["b"], x["a"])
            s["graded"] += 1
            s["llm_better" if rank[llm] > rank[mt] else "mt_better" if rank[mt] > rank[llm] else "same"] += 1
            s["llm_ok"] += llm == "bien"
            s["mt_ok"] += mt == "bien"
        return s

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, body: bytes, ctype: str, code: int = 200):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj):
            self._send(json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        def do_GET(self):
            p = self.path.split("?")[0]
            if p == "/":
                return self._send(page, "text/html; charset=utf-8")
            if p == "/items":
                return self._json(hidden)
            if p == "/grades":
                return self._json(json.loads(store.read_text(encoding="utf-8")) if store.exists() else {})
            if p == "/summary":
                return self._json(summary())
            m = re.fullmatch(r"/fonts/([\w.-]+\.woff2)", p)
            if m and (fonts / m.group(1)).is_file():
                return self._send((fonts / m.group(1)).read_bytes(), "font/woff2")
            m = re.fullmatch(r"/clip/([\w-]{11})/([\d.]+)/([\d.]+)", p)
            if m and (SRC / m.group(1) / "audio.m4a").is_file():
                a, b = float(m.group(2)), float(m.group(3))
                wav = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0, a - 0.3):.2f}", "-to", f"{b + 0.3:.2f}",
                                      "-i", str(SRC / m.group(1) / "audio.m4a"), "-ac", "1", "-ar", "24000", "-f", "wav", "-"],
                                     capture_output=True).stdout
                return self._send(wav, "audio/wav")
            self._send(b"", "text/plain", 404)

        def do_POST(self):
            if self.path != "/grades":
                return self._send(b"", "text/plain", 404)
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            ok = {str(k): {s: v for s, v in (v or {}).items() if s in ("a", "b") and v in ("bien", "media", "mal")}
                  for k, v in body.items() if str(k).isdigit()}
            tmp = store.with_suffix(".tmp")
            tmp.write_text(json.dumps(ok, indent=1), encoding="utf-8")
            tmp.replace(store)
            self._json({"ok": True})

    srv = ThreadingHTTPServer(("127.0.0.1", port), H)  # only this computer
    print(f"Grading page: http://127.0.0.1:{port}", flush=True)
    srv.serve_forever()


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--videos", nargs="*", help="ids in data/labs/twice (all by default)")
    ap.add_argument("--model", default="gemma4-e4b")
    ap.add_argument("--build", default="cuda", choices=["cuda", "vulkan", "cpu"])
    ap.add_argument("--only-score", action="store_true")
    ap.add_argument("--grade", type=int, nargs="?", const=8790, metavar="PORT",
                    help="serve the blind grading page (after producing) on 127.0.0.1")
    a = ap.parse_args()
    if a.grade:
        return serve(a.grade)

    OUT.mkdir(parents=True, exist_ok=True)
    vids = a.videos or sorted(p.name for p in SRC.iterdir() if (p / "audio.m4a").exists())
    results = []
    for vid in vids:
        cache = OUT / f"{vid}.json"
        if not cache.exists() and not a.only_score:
            print(f"{vid}: producing", flush=True)
            res = produce(vid, a.model, a.build)
            cache.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
        if cache.exists():
            res = json.loads(cache.read_text(encoding="utf-8"))
            res["score"] = score(res)
            results.append(res)
            print(f"{vid} {res['lang']} {len(res['rows'])} sent. {res['score']}  vram {res['vram_mb']}  "
                  f"llm {res.get('llm_ms')}", flush=True)

    md = ["# Real videos: MADLAD vs MADLAD + local model\n",
          "| Video | Lang | Sentences | chrF MADLAD | chrF + model | Changed % | VRAM MB (W / W+MT / +LLM) | ms/sent. model |",
          "|---|---|---|---|---|---|---|---|"]
    for r in results:
        s, v = r["score"], r["vram_mb"]
        md.append(f"| {r['id']} | {r['lang']} | {len(r['rows'])} | {s.get('chrf_mt', '-')} | {s.get('chrf_llm', '-')} | "
                  f"{s.get('changed_pct', '-')} | {v.get('whisper')} / {v.get('whisper+mt')} / {v.get('whisper+mt+llm', '-')} | "
                  f"{(r.get('llm_ms') or {}).get('median', '-')} |")
    (OUT / "report.md").write_text("\n".join(md), encoding="utf-8")
    (OUT / "grade.json").write_text(json.dumps(grading(results), ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"-> {OUT / 'report.md'}")


if __name__ == "__main__":
    main()
