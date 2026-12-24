"""Lab: is any screen recording lost?

Records for real with Chrome (no window, its own profile) a «LAB source» tab with an animated image and a tone,
against its own Translay server (temporary data folder, CPU, no voice, «When adding: Download only» so as not to
process), and provokes every kind of cut that can happen to the person recording:

  normal           stopped with the button
  source_closed    the recorded tab is closed and then the browser, without coming back
  source_then_stop the recorded tab is closed and then it is stopped with the button
  app_closed       the Translay tab is closed and opened again
  browser_dies     the whole browser is killed and opened again
  server           the server is restarted halfway through the recording
  other_origin     the browser is killed and you come back through 127.0.0.1 instead of localhost
  never_back       the browser is killed and nobody opens Translay again
  audio_only       «Audio only»: the source is closed and then the browser, without coming back
  other_output     the source has no sound and the sound goes out through the computer's output (Zoom on another
                  output): the final video must have the backup's one (vt/sysaudio.py) and the bar must say so. A
                  low tone plays on the speakers for a few seconds. Chrome without a window only shares tabs: the
                  backup that the page asks for with a window or the screen is forced.
  no_frames        like other_output, but the audio track delivers nothing: MediaRecorder waits for all the tracks
                  and did not even record the image (the recording came out empty)
  audio_cut        like other_output, but the audio track carries sound and ends halfway (the output being recorded
                  was disconnected)

Baseline (2026-11-21, 2 rounds): normal, app_closed, browser_dies and server 2/2; source_closed, other_origin,
never_back and audio_only 0/2 (what was received stayed on the server and nobody assembled it). Fix: the server
finishes on its own a recording with no parts for 60 s (vt/capture.py, sweep).

What is measured is what the person sees: the video appears in the library with its file, and lasts as long as what
was recorded (not an internal record). For each scenario it also notes whether a card was left without a file and
what was left half done on the server.

    python tools/lab/capture.py                     # all of them, one round
    python tools/lab/capture.py --only normal,server --rounds 2

Raw data in data/labs/capture/<date>/ (results.json and the server log).

2026-12-10: the sound measurement (audio_db) was added: no cut lost it (all between -41 and -52 dB).
A video without sound came from before: the browser delivered the track silent (other_output).
"""

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
MARK = "vt-lab-capture"  # on the command line of everything the lab launches (to sweep leftovers)
SRC_TITLE = "LAB source"
SRC_HTML = f"""<!doctype html><title>{SRC_TITLE}</title><body style="margin:0;background:#123">
<canvas id=c width=640 height=360></canvas><script>
const c=document.getElementById('c').getContext('2d');let f=0;
(function d(){{f++;c.fillStyle='#'+((f*2654435761)>>>8&0xffffff).toString(16).padStart(6,'0');
c.fillRect(0,0,640,360);c.fillStyle='#fff';c.font='64px sans-serif';c.fillText(String(f),40,200);requestAnimationFrame(d)}})();
const a=new AudioContext(),o=a.createOscillator();o.frequency.value=440;o.connect(a.destination);o.start();
</script>"""

SCENARIOS = ["normal", "source_closed", "source_then_stop", "app_closed", "browser_dies", "server", "other_origin",
             "never_back", "audio_only", "other_output", "no_frames", "audio_cut"]
BACKUP = ("other_output", "no_frames", "audio_cut")  # with the sound backup forced
MUTE_HTML = SRC_HTML.replace("o.start();", "")  # the same source, without sound


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def kill_marked(marker: str):
    """Ends, with their tree, the lab's Chrome instances and servers whose command line contains `marker`.
    Never the lab itself or its parents: the console that launched it may carry the mark in its command
    (the first run killed itself because its output was called vt-lab-capture-base.txt)."""
    ps = ("$all = Get-CimInstance Win32_Process; $skip = @(); $p = %d; "
          "while ($p) { $skip += $p; $p = ($all | Where-Object ProcessId -eq $p).ParentProcessId; if ($skip -contains $p) { break } }; "
          "$all | Where-Object { $_.CommandLine -like '*%s*' -and ($_.Name -eq 'chrome.exe' -or $_.CommandLine -like '*run.py*') "
          "-and $skip -notcontains $_.ProcessId } | ForEach-Object { $_.ProcessId }") % (os.getpid(), marker)
    out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True).stdout
    for pid in out.split():
        subprocess.run(["taskkill", "/T", "/F", "/PID", pid], capture_output=True)


class Server:
    def __init__(self, data: Path, port: int, log: Path):
        self.data, self.port, self.log, self.p = data, port, log, None

    def start(self):
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "HF_HUB_DISABLE_SYMLINKS_WARNING": "1", "VT_LAB": MARK}
        f = self.log.open("a", encoding="utf-8")
        f.write(f"\n===== start {time.strftime('%H:%M:%S')}\n")
        f.flush()
        self.p = subprocess.Popen([sys.executable, str(ROOT / "run.py"), "--no-browser", "--port", str(self.port),
                                   "--data-dir", str(self.data), "--device", "cpu", "--voice", "none", "--translator", "none"] ,
                                  cwd=ROOT, env=env, stdout=f, stderr=subprocess.STDOUT)
        t0 = time.time()
        while time.time() - t0 < 120:
            if self.p.poll() is not None:
                raise RuntimeError(f"the server closed on startup (see {self.log})")
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{self.port}/", timeout=2).read(64)
                return time.time() - t0
            except OSError:
                time.sleep(0.3)
        raise RuntimeError("the server did not respond within 2 min")

    def stop(self):
        if self.p and self.p.poll() is None:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.p.pid)], capture_output=True)
            self.p.wait(10)


def library(data: Path) -> dict:
    try:
        return json.loads((data / "library.json").read_text(encoding="utf-8")).get("videos", {})
    except (OSError, ValueError):
        return {}


def probe(path: Path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                       capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def audio_db(path: Path, start: float = 0) -> float | None:
    """Mean volume (dB) of the file's audio track, or None if it has none. The recorded source tone gives between
    -41 and -52 dB (measured 2026-12-10); digital silence, -91."""
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                        "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    if not r.stdout.strip():
        return None
    r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-ss", str(start), "-i", str(path), "-vn", "-af", "volumedetect",
                        "-f", "null", "-"], capture_output=True, text=True)
    for line in r.stderr.splitlines():
        if "mean_volume:" in line:
            return float(line.split("mean_volume:")[1].split()[0])
    return None


def run_scenario(pw, name: str, work: Path, rec_s: float, wait_s: float) -> dict:
    data, prof = work / f"{name}-data", work / f"{name}-profile"
    data.mkdir(parents=True)
    (data / "prefs.json").write_text(json.dumps({"import_mode": "download", "welcomed": True}), encoding="utf-8")
    port = free_port()
    srv = Server(data, port, work / f"{name}-server.log")
    res = {"scenario": name, "recorded_s": rec_s, "events": []}

    def ev(msg):
        res["events"].append(f"{time.strftime('%H:%M:%S')} {msg}")
        print(f"  [{name}] {msg}", flush=True)

    res["server_start_s"] = round(srv.start(), 1)
    args = [f"--auto-select-tab-capture-source-by-title={SRC_TITLE}", "--use-fake-ui-for-media-stream",
            "--autoplay-policy=no-user-gesture-required", f"--{MARK}"]

    def launch():
        return pw.chromium.launch_persistent_context(str(prof), executable_path=CHROME, headless=True, args=args,
                                                     viewport={"width": 1280, "height": 800})

    def open_app(ctx, host="localhost"):
        page = ctx.new_page()
        page.goto(f"http://{host}:{port}/")
        page.wait_for_function("typeof openCapture === 'function' && typeof capRec === 'object'", timeout=30000)
        return page

    ctx = launch()
    try:
        src = ctx.new_page()
        src.set_content(MUTE_HTML if name == "other_output" else SRC_HTML)
        app = open_app(ctx)
        time.sleep(2)  # wait for the server's «ready» to arrive
        if name == "audio_only":
            app.evaluate("capOpts.q = 'audio'")
        if name in BACKUP:  # as if it were a window or the screen (capture.js, capBackupStart)
            # (with «; 0»: Playwright would call the function that the assignment returns)
            app.evaluate("""capBackupStart = (stream, record) => { capRec.backup = true;
                send({ type: 'rec_backup', on: true, id: record.id, lib: record.lib }); }; 0""")
        app.evaluate("openCapture()")
        app.wait_for_function("capDlg.open && capUI.stream", timeout=15000)
        if name in ("other_output", "no_frames"):
            # Chrome without a window does not deliver the tab's sound but its own test beep (measured
            # 2026-12-10: -52 dB at ~1 kHz, with or without sound in the source). The silent track of the real case is
            # simulated with one of digital silence. With frames: a destination with nothing connected delivers none and
            # MediaRecorder, which waits for all the tracks, records nothing (the recording comes out empty)
            app.evaluate("""(() => { const s = capUI.stream, ac = new AudioContext();
                const dst = ac.createMediaStreamDestination(), o = ac.createOscillator(), g = ac.createGain();
                g.gain.value = 0; o.connect(g); if ('""" + name + """' === 'other_output') g.connect(dst); o.start();
                const silent = dst.stream.getAudioTracks()[0];
                for (const t of s.getAudioTracks()) { s.removeTrack(t); t.stop(); }
                s.addTrack(silent); })()""")
        app.evaluate("capDlg.close('ok')")
        app.wait_for_function("capRec.rec && capRec.rec.state === 'recording'", timeout=15000)
        cid = app.evaluate("capRec.id")
        res["id"] = cid
        t0 = time.time()
        ev(f"recording {cid}")

        if name == "server":
            time.sleep(rec_s / 3)
            srv.stop()
            ev("server stopped")
            time.sleep(3)
            srv.start()
            ev("server back")
            time.sleep(max(0, rec_s - (time.time() - t0)))
            app.evaluate("stopRecording()")
        elif name in BACKUP:
            import winsound
            tone = work / "tone.wav"
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"sine=f=440:d={rec_s - 2}",
                            "-af", "volume=0.15", "-ac", "2", str(tone)], check=True)
            time.sleep(1)
            winsound.PlaySound(str(tone), winsound.SND_FILENAME | winsound.SND_ASYNC)
            if name == "audio_cut":
                time.sleep(rec_s / 2 - 1)
                app.evaluate("(() => { const a = capRec.rec.stream.getAudioTracks()[0]; a.stop(); a.dispatchEvent(new Event('ended')); })()")
                ev("audio track ended")
                time.sleep(rec_s / 2)
            else:
                time.sleep(rec_s - 1)
            res["bar"] = app.evaluate("$('#cap-meta').textContent")
            ev(f"bar: {res['bar']}")
            app.evaluate("stopRecording()")
        else:
            time.sleep(rec_s)
            if name == "normal":
                app.evaluate("stopRecording()")
            elif name in ("source_closed", "audio_only", "source_then_stop"):
                # Chrome does not report that the recorded tab was closed (the tracks stay «live», with no ended or
                # mute: measured 2026-11-21): the recording goes on until the person stops it or closes everything
                src.close()
                ev("source closed")
                time.sleep(5)
                if name == "source_then_stop":
                    app.evaluate("stopRecording()")
                    ev("stopped with the button")
                else:
                    kill_marked(str(prof.name))
                    ev("browser closed without coming back")
                    try:
                        ctx.close()
                    except Exception:  # noqa: BLE001  it no longer exists
                        pass
                    ctx = None
            elif name == "app_closed":
                app.close(run_before_unload=False)
                ev("Translay closed")
                time.sleep(3)
                app = open_app(ctx)
                ev("Translay opened again")
            elif name in ("browser_dies", "other_origin", "never_back"):
                kill_marked(str(prof.name))
                ev("browser killed")
                try:
                    ctx.close()
                except Exception:  # it no longer exists
                    pass
                ctx = None
                time.sleep(3)
                if name != "never_back":
                    ctx = launch()
                    app = open_app(ctx, "127.0.0.1" if name == "other_origin" else "localhost")
                    ev("browser opened again")
        res["real_s"] = round(time.time() - t0, 1)

        # what the person sees: the video in the library, with a file
        deadline = time.time() + wait_s
        v = {}
        while time.time() < deadline:
            v = library(data).get(cid, {})
            if v.get("media"):
                break
            time.sleep(1)
        media = v.get("media", "")
        f = data / "library" / media.rsplit("/", 1)[-1] if media else None
        res["in_library"] = bool(v)
        res["has_file"] = bool(f and f.exists())
        res["card_without_file"] = bool(v) and not res["has_file"]
        res["duration_s"] = round(probe(f), 1) if res["has_file"] else 0.0
        res["audio_db"] = audio_db(f) if res["has_file"] else None
        # the last third: where a track that was cut halfway no longer carries anything
        res["audio_final_db"] = audio_db(f, res["duration_s"] * 2 / 3) if res["has_file"] else None
        if res["has_file"] and os.environ.get("LAB_KEEP"):  # the final file, to listen to it or measure it
            shutil.copy(f, Path(os.environ["LAB_KEEP"]) / f"{name}{f.suffix}")
        res["waited_s"] = round(wait_s - max(0, deadline - time.time()), 1)
        part = data / "library" / "captures" / f"{cid}.webm.part"
        res["left_on_server_mb"] = round(part.stat().st_size / 1e6, 2) if part.exists() else 0.0
        if ctx:
            try:
                res["left_in_browser"] = app.evaluate("capGetAll().then(l => l.length)")
            except Exception as e:  # noqa: BLE001
                res["left_in_browser"] = f"? {e.__class__.__name__}"
        # that it can be heard: a video without sound is a recording lost for whoever was recording a class
        # no_frames loses the 3 s waited for the stuck recorder (capture.js, CAP_NO_DATA_MS)
        ok = (res["has_file"] and res["duration_s"] >= rec_s - 2.5 - (3 if name == "no_frames" else 0)
              and (res["audio_db"] or -99) > -70 and (res["audio_final_db"] or -99) > -70)
        res["ok"] = ok
        ev(("OK" if ok else "FAIL") + f": library={res['in_library']} file={res['has_file']} "
           f"lasts={res['duration_s']}s of {rec_s}s, audio={res['audio_db']} dB (final {res['audio_final_db']}), server keeps {res['left_on_server_mb']} MB")
    finally:
        if ctx:
            try:
                ctx.close()
            except Exception:  # noqa: BLE001
                pass
        kill_marked(str(prof.name))
        srv.stop()
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="comma-separated scenarios (by default, all)")
    ap.add_argument("--rounds", type=int, default=1)
    ap.add_argument("--seconds", type=float, default=12, help="seconds that are recorded")
    ap.add_argument("--wait", type=float, default=150, help="seconds to wait for it to appear in the library")
    ap.add_argument("--label", default="", help="run name (e.g. base or fix)")
    ap.add_argument("--keep", action="store_true", help="keep each scenario's final file with the data")
    a = ap.parse_args()
    from playwright.sync_api import sync_playwright

    names = [n for n in a.only.split(",") if n] or SCENARIOS
    bad = [n for n in names if n not in SCENARIOS]
    if bad:
        sys.exit(f"unknown scenarios: {bad}")
    if not Path(CHROME).exists() or not shutil.which("ffprobe"):
        sys.exit("Chrome and ffprobe are required")
    kill_marked(MARK)  # leftovers from an earlier run
    out = ROOT / "data" / "labs" / "capture" / (time.strftime("%Y%m%d-%H%M%S") + (f"-{a.label}" if a.label else ""))
    out.mkdir(parents=True)
    if a.keep:
        os.environ["LAB_KEEP"] = str(out)
    work = Path(tempfile.mkdtemp(prefix=MARK + "-"))
    results = []
    try:
        with sync_playwright() as pw:
            for rnd in range(a.rounds):
                for n in names:
                    print(f"round {rnd + 1} · {n}", flush=True)
                    try:
                        r = run_scenario(pw, n, work / f"r{rnd}", a.seconds, a.wait)
                    except Exception as e:  # noqa: BLE001  the lab goes on with the next one
                        r = {"scenario": n, "ok": False, "error": f"{e.__class__.__name__}: {e}"[:400]}
                        print(f"  [{n}] ERROR {r['error']}", flush=True)
                    r["vuelta"] = rnd + 1
                    results.append(r)
                    (out / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    finally:
        kill_marked(MARK)
        for log in work.rglob("*-server.log"):
            shutil.copy(log, out / f"{log.parent.name}-{log.name}")
        shutil.rmtree(work, ignore_errors=True)
    print("\nresumen")
    for n in names:
        rs = [r for r in results if r["scenario"] == n]
        print(f"  {n:16s} {sum(r['ok'] for r in rs)}/{len(rs)}  "
              + "  ".join(f"{r.get('duration_s', 0)}s {r.get('audio_db')}dB" + ("" if r.get("ok") else " FAIL") for r in rs))
    print(f"data: {out}")


if __name__ == "__main__":
    main()
