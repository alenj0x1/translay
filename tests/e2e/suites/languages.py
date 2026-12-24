"""The whole app in each language: every screen, dialog and menu, looking for texts that stayed in another one.

It changes the language as a person does, without reloading, and reads everything the page holds (also what is hidden:
dialogs, tooltips, labels). A text is in the wrong language when it is one of another language's catalogue and not one
of the current one's. In English, it also can't look like Spanish (tools/language_guard.py), and in the others it can't
look like English."""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
import language_guard  # noqa: E402

from .settings import PAGES  # noqa: E402

LANGS = ("en", "pt", "es")
ENGLISH = {"the", "with", "from", "your", "and", "this", "that", "when", "is", "are", "of", "for", "you", "only", "not"}
NAMES = {"English", "Español", "Português", "Italiano"}  # each language names itself  # language-guard: ok
CONTENT = ("#transcript, #ag-msgs, .vtitle, .vdesc, textarea, [contenteditable], script, style, .subs, .screen, "
           "[lang]:not(html), .cue, #sub-es, #sub-orig, .hero-line, .line, .code-sample")  # what the videos say, not the interface
READ = """(skip) => {
  const out = new Set(), attrs = ["placeholder", "title", "aria-label", "data-tip", "alt", "data-label", "data-short"];
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = w.nextNode(); n; n = w.nextNode()) {
    if (n.nodeValue.trim() && !n.parentElement.closest(skip)) out.add(n.nodeValue.trim().replace(/\\s+/g, " "));
  }
  for (const e of document.body.querySelectorAll("*")) {
    if (e.closest(skip)) continue;
    for (const a of attrs) { const v = e.getAttribute(a); if (v && v.trim()) out.add(v.trim()); }
    for (const p of ["::before", "::after"]) {
      const c = getComputedStyle(e, p).content; if (/^".*[a-z]{3}/i.test(c)) out.add(c.slice(1, -1));
    }
  }
  return [...out];
}"""


class Texts:
    """The texts of a language's catalogue, those with variables too."""

    def __init__(self, texts):
        texts = {re.sub(r"@@[\w ]+$", "", x) for x in texts}
        self.plain = {x for x in texts if "{" not in x}
        # with at least two words of its own: «{n} min» says nothing about the language
        holes = [x for x in texts if "{" in x and len(re.findall(r"[^\W\d_]{2,}", re.sub(r"\{\w+\}", " ", x))) >= 2]
        self.holes = [re.compile(re.sub(r"\\\{\w+\\\}", ".+?", re.escape(x))) for x in holes]

    def has(self, s: str) -> bool:
        return s in self.plain or any(r.fullmatch(s) for r in self.holes)


def catalogues() -> dict:
    out = {}
    for lang in ("es", "pt"):
        strings = json.loads((ROOT / "web" / "i18n" / f"{lang}.json").read_text(encoding="utf-8"))
        out[lang] = Texts(strings.values())
        out["en"] = Texts(strings)
    return out


def run(t):
    texts = catalogues()
    page = t.page("owner")
    t.cleanup(lambda: page.evaluate("setPref('language', 'en')"))
    wrong: dict[str, str] = {}
    names = NAMES | set(page.evaluate("vaults.list.filter((v) => !v.main).map((v) => v.name)"))  # their own libraries

    lang_names = page.evaluate("LANG_NAMES")  # «Ready in {lang}»: the language's name has to be in the app's too
    foreign = {}
    for lang in LANGS:
        mine = {n.lower() for n in lang_names[lang].values()}
        others = {n.lower() for o in LANGS for n in lang_names[o].values()} - mine
        foreign[lang] = re.compile(r"\b(" + "|".join(sorted(others)) + r")\b", re.I)

    def look(lang: str, where: str):
        for s in page.evaluate(READ, CONTENT):
            if s not in names and foreign[lang].search(s):
                wrong.setdefault(f"{lang} · {s[:90]}", where)
            if s in names or texts[lang].has(s):
                continue
            other = next((o for o in LANGS if o != lang and texts[o].has(s)), "")
            english = len(ENGLISH & set(re.findall(r"[a-z]+", s.lower()))) >= 2
            if other or (language_guard.spanish(s) if lang == "en" else english):
                wrong.setdefault(f"{lang} · {s[:90]}", where)

    def menu(selector: str, lang: str, where: str):
        target = page.locator(selector).first
        if target.count() and target.is_visible():
            target.click(button="right")
            page.wait_for_timeout(150)
            look(lang, where)
            page.keyboard.press("Escape")

    def dialog(lang: str, where: str, call: str):
        page.evaluate(call)
        page.wait_for_timeout(350)
        look(lang, where)
        page.keyboard.press("Escape")
        page.evaluate("document.querySelectorAll('dialog[open]').forEach((d) => d.close())")

    ids = "JSON.stringify([QSECTIONS.map((s) => s[0]), PREF_BLOCKS && Object.keys(PREF_BLOCKS)])"
    before = page.evaluate(ids)
    for lang in LANGS:
        found = len(wrong)
        page.evaluate(f"setPref('language', '{lang}')")
        t.wait(lambda: page.evaluate("I18N.lang") == lang, 10, f"the app in '{lang}'")
        page.wait_for_timeout(500)
        t.check(f"the page says its language ({lang})", page.evaluate("document.documentElement.lang") == lang)
        t.check(f"only the texts change, not the identifiers ({lang})", page.evaluate(ids) == before, page.evaluate(ids))
        look(lang, "what was already open")
        page.evaluate("setView('library')")
        page.wait_for_timeout(400)
        look(lang, "home")
        menu(".card", lang, "a video's menu")
        for i in range(page.evaluate("lib.collections.length")):
            page.evaluate(f"applyRoute('#/c/' + lib.collections[{i}].id)")
            page.wait_for_timeout(120)
            look(lang, "a collection")
        for q in ("a", "zzzz"):
            page.fill("#lib-q", q)
            page.wait_for_timeout(500)
            look(lang, "search")
        page.fill("#lib-q", "")
        page.evaluate("applyRoute('#/queue')")
        page.wait_for_timeout(300)
        look(lang, "queue")
        for sec in ["home", *PAGES]:
            page.evaluate(f"openPrefs('{sec}')")
            page.wait_for_timeout(250)
            look(lang, f"Settings › {sec}")
        dialog(lang, "libraries", "openVaultScreen()")
        dialog(lang, "add links", "openMulti('')")
        dialog(lang, "export", "openExport(['e2emain0001'])")
        page.evaluate("playItem('e2emain0001')")
        t.wait(lambda: page.evaluate("state.videoId === 'e2emain0001' && state.segments.length === 5"), 15, "the video")
        for tab in ("transcript", "people", "summary", "upnext"):
            page.evaluate(f"document.querySelector('#side-tabs [data-tab=\"{tab}\"]')?.click()")
            page.wait_for_timeout(250)
            look(lang, f"player › {tab}")
        menu("#transcript [data-id], #transcript .seg", lang, "a sentence's menu")
        page.evaluate("applyRoute('#/')")
        news = [f"{k} ({w})" for k, w in list(wrong.items())[found:]]
        t.check(f"everything is in its language ({lang})", not news, "\n        " + "\n        ".join(news[:40]))

        # the same, opened from the start in that language
        page.reload()
        t.wait(lambda: page.evaluate("typeof lib !== 'undefined' && lib.loaded && I18N.lang") == lang, 20, "the page again")
        page.wait_for_timeout(500)
        found = len(wrong)
        look(lang, "home, reloaded")
        news = [k for k in list(wrong)[found:]]
        t.check(f"and when it opens in it ({lang})", not news, "; ".join(news[:20]))

        found = len(wrong)
        api = t.page("owner", "/api.html", wait_ready=False)
        api.wait_for_timeout(700)
        for s in api.evaluate(READ, CONTENT + ", pre, code"):
            other = next((o for o in LANGS if o != lang and texts[o].has(s)), "")
            if s not in names and not texts[lang].has(s) and (other or (lang == "en" and language_guard.spanish(s))
                                                              or (lang != "en" and len(ENGLISH & set(re.findall(r"[a-z]+", s.lower()))) >= 2)):
                wrong.setdefault(f"{lang} · {s[:90]}", "API reference")
        news = [k for k in list(wrong)[found:]]
        t.check(f"the API reference too ({lang})", not news, "\n        " + "\n        ".join(news[:30]))
