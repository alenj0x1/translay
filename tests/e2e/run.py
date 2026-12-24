"""End-to-end tests of Translay: the whole app as a person (or an agent) uses it.

It builds new test data (tests/e2e/fixture.py), starts its own server on it and goes through the interface, in English,
with Chrome: the owner on this computer, guests of each kind of library, mobile and dark mode.
Each suite fails on its own checks and also, without asking for it, on any new ERROR in the app's log,
console error, rejected request or permission notice (harness.py).

    python tests/e2e/run.py                    # all of them
    python tests/e2e/run.py --suite guest,settings
    python tests/e2e/run.py --changed          # only the ones covering what changed since the last full pass
    python tests/e2e/run.py --failed           # again the ones that failed last time
    python tests/e2e/run.py --headed           # with a window, to watch it
    python tests/e2e/run.py --installed        # the installed desktop app (read-only, tests/e2e/desktop.py)

A failing suite is repeated once from the start; the second run counts. Everything a run creates (data, server,
browser, files in Downloads) is deleted when it ends, and whatever an earlier run left behind is swept at the start.
A full pass, with no uncommitted changes, is recorded in tests/e2e/.record.json.
"""

import argparse
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
sys.path.insert(0, str(HERE))

from harness import CHROME, MARK, ROOT, Run, Server, SuiteFailed, git_state, load_json, sweep, untouched  # noqa: E402

SUITES = ["home", "player", "guest", "settings", "mobile", "languages"]
RECORD = HERE / ".record.json"
LAST = HERE / ".last-run.json"
CACHE = Path(tempfile.gettempdir()) / "translay-e2e-cache"  # generated clips, reused between runs (a few MB)
# which suites cover each part (--changed): the first rule that matches; shared test code or
# app code without a rule → all of them; documentation → none
RULES = [
    (("docs/", "README", "CHANGELOG", "tools/lab/", "desktop/"), []),
    (("tests/e2e/suites/",), "suite"),  # the changed suite itself
    (("web/js/i18n.js", "web/i18n/", "web/index.html", "vt/i18n.py"), ["languages", "mobile"]),
    (("web/js/access.js", "vt/auth.py", "vt/api.py"), ["guest", "settings"]),
    (("web/js/prefs.js", "vt/prefs.py", "vt/diag.py"), ["settings", "languages"]),
    (("web/js/player.js", "web/js/dubaudio.js", "web/js/comments.js", "web/js/people.js", "web/js/screentext.js"),
     ["player", "guest"]),
    (("web/css/",), ["home", "player", "mobile"]),
    (("web/js/home.js", "web/js/library.js", "web/js/vaults.js"), ["home", "guest", "mobile"]),
]


def changed_suites() -> list[str]:
    rec = load_json(RECORD, {})
    base = rec.get("commit")
    if not base:
        return SUITES
    files = subprocess.run(["git", "diff", "--name-only", base], cwd=ROOT, capture_output=True, text=True).stdout.split()
    files += subprocess.run(["git", "ls-files", "--others", "--exclude-standard"], cwd=ROOT, capture_output=True,
                            text=True).stdout.split()
    out = set()
    for f in files:
        for prefixes, suites in RULES:
            if f.startswith(prefixes):
                if suites == "suite":
                    out.add(Path(f).stem)
                else:
                    out.update(suites)
                break
        else:
            if f.startswith(("vt/", "web/", "tests/e2e/", "run.py")):
                return SUITES
    return [s for s in SUITES if s in out]


def run_suite(name: str, server: Server, browser, shots: Path) -> dict:
    mod = importlib.import_module(f"suites.{name}")
    t = Run(name, server, browser, shots)
    offset = server.log_size()
    t0 = time.time()
    crashed = ""
    try:
        mod.run(t)
    except SuiteFailed as e:
        crashed = str(e)
    except Exception as e:  # noqa: BLE001  an error in the test code fails it too, with its trace
        crashed = f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=4)}"
    finally:
        for ctx in t.contexts:
            for p in ctx.pages:
                if crashed:
                    t.screenshot(p, "failure")
        time.sleep(0.5)  # the last thing the page sent reaches the log
        t.close()
    extra = t.unexpected(server.errors_since(offset))
    failed = [c for c in t.checks if not c[1]]
    ok = not crashed and not failed and not any(extra.values())
    for k, items in extra.items():
        for x in items[:8]:
            print(f"    FAIL {k}: {x}", flush=True)
    if crashed:
        print(f"    FAIL stopped: {crashed}", flush=True)
    return {"suite": name, "ok": ok, "checks": len(t.checks), "failed": [c[0] for c in failed], "crashed": crashed,
            "unexpected": extra, "seconds": round(time.time() - t0, 1)}


def run_installed(shots: Path) -> dict:
    """The installed desktop app (tests/e2e/desktop.py): its own log, no test server."""
    import desktop

    t = Run("desktop", None, None, shots)
    t.skipped, t.extra_errors = False, []
    t0, crashed = time.time(), ""
    try:
        desktop.run(t)
    except SuiteFailed as e:
        crashed = str(e)
    except Exception as e:  # noqa: BLE001
        crashed = f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=4)}"
    finally:
        t.close()
    extra = t.unexpected(t.extra_errors)
    failed = [c for c in t.checks if not c[1]]
    ok = not crashed and not failed and not any(extra.values())
    for k, items in extra.items():
        for x in items[:8]:
            print(f"    FAIL {k}: {x}", flush=True)
    if crashed:
        print(f"    FAIL stopped: {crashed}", flush=True)
    return {"suite": "desktop", "ok": ok, "skipped": t.skipped, "checks": len(t.checks), "failed": [c[0] for c in failed],
            "crashed": crashed, "unexpected": extra, "seconds": round(time.time() - t0, 1)}


def _alive(pid: int) -> bool:
    """Is that process still running? (Windows: open it and see whether it already has an exit code)."""
    import ctypes

    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    code = ctypes.c_ulong()
    ok = k.GetExitCodeProcess(h, ctypes.byref(code))
    k.CloseHandle(h)
    return bool(ok) and code.value == 259  # STILL_ACTIVE


def take_lock(lock: Path) -> bool:
    """One run at a time: the cleanup at the start closes the processes and deletes the folders of any run."""
    try:
        pid = int(lock.read_text())
        if pid != os.getpid() and _alive(pid):
            return False
    except (OSError, ValueError):
        pass
    lock.write_text(str(os.getpid()))
    import atexit

    atexit.register(lambda: lock.unlink(missing_ok=True))
    return True


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite", default="", help="suites separated by commas")
    ap.add_argument("--changed", action="store_true")
    ap.add_argument("--failed", action="store_true")
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--keep", action="store_true", help="don't delete the test data (to look at it)")
    ap.add_argument("--installed", action="store_true", help="the installed desktop app (read-only)")
    a = ap.parse_args()
    if a.installed:
        print("== desktop", flush=True)
        r = run_installed(HERE / "shots")
        print(f"   desktop: {'skipped' if r['skipped'] else 'passed' if r['ok'] else 'FAILED'} ({r['checks']} checks, {r['seconds']} s)")
        sys.exit(0 if r["ok"] else 1)
    if a.suite:
        names = [s for s in a.suite.split(",") if s]
    elif a.changed:
        names = changed_suites()
    elif a.failed:
        names = [r["suite"] for r in load_json(LAST, {}).get("results", []) if not r["ok"]]
    else:
        names = SUITES
    unknown = [n for n in names if n not in SUITES]
    if unknown:
        sys.exit(f"unknown suites: {unknown} (available: {', '.join(SUITES)})")
    if not names:
        print("nothing to run")
        return
    if not Path(CHROME).exists():
        sys.exit("Google Chrome is needed")
    from playwright.sync_api import sync_playwright

    from fixture import build

    lock = Path(tempfile.gettempdir()) / (MARK + ".lock")
    if not take_lock(lock):
        sys.exit("another e2e run is already in progress (this one's cleanup would delete its data)")
    sweep()
    # folders of earlier runs that could not be deleted (cut off halfway)
    for old in Path(tempfile.gettempdir()).glob(MARK + "-*"):
        if old.is_dir() and old != CACHE:
            shutil.rmtree(old, ignore_errors=True)
    work = Path(tempfile.mkdtemp(prefix=MARK + "-"))
    shots = HERE / "shots"
    shutil.rmtree(shots, ignore_errors=True)
    results, t_all, began = [], time.time(), git_state()
    server = None
    try:
        data = work / "data"
        t0 = time.time()
        build(data, cache=CACHE)
        server = Server(data, work / "server.log")
        boot = server.start()
        print(f"data and server ready in {time.time() - t0:.0f} s (startup {boot:.0f} s) · {server.url}", flush=True)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=CHROME, headless=not a.headed, args=[f"--{MARK}"])
            for name in names:
                print(f"== {name}", flush=True)
                r = run_suite(name, server, browser, shots)
                if not r["ok"]:
                    print(f"   {name} failed; repeating it once", flush=True)
                    r2 = run_suite(name, server, browser, shots)
                    r2["retried"] = True
                    r = r2
                print(f"   {name}: {'passed' if r['ok'] else 'FAILED'} ({r['checks']} checks, {r['seconds']} s)", flush=True)
                results.append(r)
            browser.close()
    finally:
        if server:
            server.stop()
        sweep()
        if a.keep:
            print(f"test data: {work}")
        else:
            shutil.rmtree(work, ignore_errors=True)
    ok = all(r["ok"] for r in results)
    state = git_state()
    LAST.write_text(json.dumps({"when": time.strftime("%Y-%m-%d %H:%M:%S"), **state, "results": results}, ensure_ascii=False,
                               indent=1), encoding="utf-8")
    print(f"\n{sum(r['ok'] for r in results)}/{len(results)} suites, {sum(r['checks'] for r in results)} checks, "
          f"{time.time() - t_all:.0f} s")
    for r in results:
        print(f"  {r['suite']:12s} {'ok ' if r['ok'] else 'FAIL'} {r['seconds']:6.1f} s" + ("  (repeated)" if r.get("retried") else ""))
    if ok and set(names) == set(SUITES) and untouched(began, state):
        RECORD.write_text(json.dumps({"when": time.strftime("%Y-%m-%d %H:%M:%S"), "commit": state["commit"],
                                      "checks": sum(r["checks"] for r in results)}, indent=1), encoding="utf-8")
        print("Full pass recorded in tests/e2e/.record.json")
    if not ok:
        print(f"screenshots of the failures: {shots}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
