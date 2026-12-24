"""Lab: talking to a Chrome-like browser through a private channel (without a network port).

Tries that on Windows you can open Brave/Chrome/Edge with its own profile and `--remote-debugging-pipe`, passing the
two ends of the channel with `--remote-debugging-io-pipes=<read>,<write>`, and ask it for the cookies with
Storage.getCookies. Measures how long each step takes.

    python tools/lab/cdp_pipe.py --browser brave --headless

Results (2026-11-01, i5-12400, Windows 10):
- Brave 156 and Chrome 156: connect in 0.2-0.5 s; close in ~3.5 s in total.
- Edge 156: closes on startup, even without the channel or the windowless mode
  (it had a half-done update); the app reports it and offers another browser.
- Google refuses to sign in on a window opened with the channel («This browser
  or app may not be secure»): the sign-in window goes without a channel and the
  cookies are read afterwards, without a window. It worked this way with Brave.
- With the session: only the .youtube.com cookies (20) are enough for yt-dlp (the
  private WL list is recognized); renewing without a window takes ~9 s and keeps the session.
"""

import argparse
import json
import msvcrt
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

EXES = {
    "brave": [r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe"],
    "chrome": [r"C:\Program Files\Google\Chrome\Application\chrome.exe"],
    "edge": [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"],
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--browser", default="brave", choices=EXES)
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--exe", help="path of the executable (by default, the installed one)")
    ap.add_argument("--url", default="https://www.youtube.com/robots.txt")
    a = ap.parse_args()
    exe = a.exe or next(p for p in EXES[a.browser] if Path(p).exists())
    prof = Path(tempfile.mkdtemp(prefix="vt-lab-"))
    # browser reads from r_in and writes to w_out
    r_in, w_in = os.pipe()
    r_out, w_out = os.pipe()
    h_read, h_write = msvcrt.get_osfhandle(r_in), msvcrt.get_osfhandle(w_out)
    os.set_handle_inheritable(h_read, True)
    os.set_handle_inheritable(h_write, True)
    si = subprocess.STARTUPINFO()
    si.lpAttributeList = {"handle_list": [h_read, h_write]}
    args = [exe, f"--user-data-dir={prof}", "--remote-debugging-pipe",
            f"--remote-debugging-io-pipes={h_read},{h_write}", "--no-first-run", "--no-default-browser-check",
            *(["--headless=new"] if a.headless else []), a.url]
    t0 = time.time()
    p = subprocess.Popen(args, startupinfo=si, close_fds=True)
    os.close(r_in)
    os.close(w_out)
    out, buf = os.fdopen(w_in, "wb", buffering=0), b""

    def call(i, method, params=None):
        nonlocal buf
        out.write(json.dumps({"id": i, "method": method, "params": params or {}}).encode() + b"\0")
        while True:
            while b"\0" not in buf:
                chunk = os.read(r_out, 65536)
                if not chunk:
                    raise EOFError("the browser closed the channel")
                buf += chunk
            msg, buf = buf.split(b"\0", 1)
            m = json.loads(msg)
            if m.get("id") == i:
                return m

    try:
        v = call(1, "Browser.getVersion")
        print(f"connected in {time.time() - t0:.2f}s: {v['result']['product']}")
        time.sleep(3)
        c = call(2, "Storage.getCookies")
        cookies = c["result"]["cookies"]
        print(f"cookies: {len(cookies)} ({sorted({x['domain'] for x in cookies})}) in {time.time() - t0:.2f}s")
        call(3, "Browser.close")
    finally:
        p.wait(timeout=15)
        shutil.rmtree(prof, ignore_errors=True)
    print(f"closed in {time.time() - t0:.2f}s")


if __name__ == "__main__":
    sys.exit(main())
