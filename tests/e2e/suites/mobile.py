"""On a phone (390 px), in light and dark and in each language: nothing goes off the screen and the video opens."""

from .settings import PAGES

OVERFLOW = "Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - innerWidth"


def run(t):
    for dark in (False, True):
        mode = "dark" if dark else "light"
        page = t.page("owner", mobile=True, dark=dark)
        page.evaluate("setView('library')")
        page.wait_for_timeout(500)
        t.check(f"home without sideways overflow ({mode})", page.evaluate(OVERFLOW) <= 1, f"{page.evaluate(OVERFLOW)} px")
        page.evaluate("playItem('e2emain0001')")
        t.wait(lambda: page.evaluate("state.videoId === 'e2emain0001' && state.segments.length === 5"), 15, "the video on the phone")
        page.wait_for_timeout(500)
        t.check(f"player without sideways overflow ({mode})", page.evaluate(OVERFLOW) <= 1, f"{page.evaluate(OVERFLOW)} px")
        page.evaluate("openPrefs()")
        page.wait_for_timeout(400)
        t.check(f"Settings without sideways overflow ({mode})", page.evaluate(OVERFLOW) <= 1, f"{page.evaluate(OVERFLOW)} px")
        t.screenshot(page, f"mobile-{mode}")
        t.no_permission_toast(page, f"mobile {mode}")

    # Portuguese and Spanish take more room than English
    t.cleanup(lambda: page.evaluate("setPref('language', 'en')"))
    for lang in ("pt", "es"):
        page.evaluate(f"setPref('language', '{lang}')")
        t.wait(lambda: page.evaluate("document.documentElement.lang") == lang, 10, f"the app in {lang}")
        wide = []
        for where in ("#/video/e2emain0001", "#/", "#/queue", *PAGES):
            page.evaluate(f"applyRoute('{where}')" if where[0] == "#" else f"openPrefs('{where}')")
            page.wait_for_timeout(350)
            if where in PAGES and page.evaluate("document.querySelector('#prefs-body').dataset.sec") != where:
                wide.append(f"{where} didn't open")
            if page.evaluate(OVERFLOW) > 1:
                wide.append(f"{where} {page.evaluate(OVERFLOW)} px")
        t.check(f"nothing overflows sideways in {lang}", not wide, "; ".join(wide))
        t.screenshot(page, f"mobile-{lang}")
