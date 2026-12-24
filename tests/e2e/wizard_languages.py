"""The desktop app's setup and first-run wizard in each language, with a stand-in for the window (no installation):
every step in English, Portuguese and Spanish, also when the language is changed inside.

    npm --prefix desktop run dev   (once: it copies what is shared from web/ into desktop/ui/shared/)
    python tests/e2e/wizard_languages.py
"""

import functools
import http.server
import re
import sys
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from harness import CHROME, ROOT  # noqa: E402
from suites.languages import ENGLISH, LANGS, NAMES, READ, catalogues, language_guard  # noqa: E402

STUB = """window.__TRANSLAY_LOOK__ = {lang: "%s"};
const answers = { status: {ready: true, data_dir: "C:/Translay", data_chosen: true, voice: true, voice_chosen: true, voice_installed: true, gpu: true, server_ok: true},
  lan_ip: "192.168.1.20", server_tail: ["Traceback"] };
window.__TAURI__ = { core: { invoke: async (c) => answers[c] ?? null }, event: { listen: async () => () => {} },
  window: { getCurrentWindow: () => new Proxy({}, { get: () => async () => () => {} }) } };"""


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def main() -> int:
    from playwright.sync_api import sync_playwright

    texts = catalogues()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(ROOT / "desktop" / "ui")))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}/index.html"
    wrong: dict[str, str] = {}
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=CHROME)

        def look(page, lang, where):
            said = page.evaluate("typeof SAY === 'undefined' ? [] : [SAY, ASK, ANSWER, STEP_LINE].flatMap(Object.values)")  # the videos' language
            for s in page.evaluate(READ, "script, style, input, textarea"):
                if s in NAMES or s in said or texts[lang].has(s):
                    continue
                english = len(ENGLISH & set(re.findall(r"[a-z]+", s.lower()))) >= 2
                if any(texts[o].has(s) for o in LANGS if o != lang) or (language_guard.spanish(s) if lang == "en" else english):
                    wrong.setdefault(f"{lang} · {s[:100]}", where)

        def steps(page, lang, how):
            for i in range(page.evaluate("WZ_STEPS.length")):
                page.evaluate(f"go({i})")
                page.wait_for_timeout(150)
                look(page, lang, f"{how}, step {i + 1} ({page.evaluate('WZ_STEPS[wz.step].id')})")

        for lang in LANGS:
            for query in ("?welcome", "?error"):
                page = b.new_page(viewport={"width": 1180, "height": 760}, locale="en-US")
                page.on("pageerror", lambda e: wrong.setdefault(f"error · {e}", query))
                page.add_init_script(STUB % lang)
                page.goto(url + query)
                page.wait_for_function("typeof WZ_STEPS !== 'undefined' && !!status")
                page.wait_for_timeout(500)
                look(page, lang, query)
                if query == "?welcome":
                    steps(page, lang, "opened")
                    other = LANGS[(LANGS.index(lang) + 1) % len(LANGS)]
                    page.evaluate("go(0)")
                    page.evaluate(f"pickLang('{other}')")
                    page.wait_for_timeout(400)
                    steps(page, other, f"changed from {lang}")
                page.close()
        b.close()
    srv.shutdown()
    for k, w in wrong.items():
        print(f"  {k} ({w})")
    print("the wizard is in its language" if not wrong else f"{len(wrong)} texts in another language")
    return bool(wrong)


if __name__ == "__main__":
    sys.exit(main())
