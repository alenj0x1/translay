"""The owner's Settings: every page opens without errors, the new options are there and the diagnostics report is saved."""

PAGES = ["usage", "appearance", "video", "audio", "agent", "library", "export", "glossary", "libraries", "access",
         "performance", "storage", "trash"]


def run(t):
    page = t.page("owner")
    for sec in PAGES:
        page.evaluate(f"openPrefs('{sec}')")
        t.wait(lambda: page.evaluate("currentView()") == "prefs" and page.evaluate("document.querySelector('#prefs-body').dataset.sec") == sec,
               8, f"Settings › {sec}")
        page.wait_for_timeout(250)
    t.check(f"the {len(PAGES)} Settings pages open", True)

    page.evaluate("openPrefs('library')")
    page.wait_for_timeout(300)
    t.check("'Mute other apps when recording a window' is there, off",
            page.evaluate("!!document.querySelector('#pref-rec_mute_others') && prefs.rec_mute_others === false"))

    # the graphics card use: the test server has no card, so the row is shown as if it had one
    import json

    page.evaluate("openPrefs('performance')")
    t.wait(lambda: page.evaluate("!!perf.data"), 10, "the Performance data")
    slider = page.get_by_role("slider", name="Graphics card use")
    t.check("without a card its use isn't offered", slider.count() == 0)
    page.evaluate("""() => {  // every answer of the server, as with a card
        clearInterval(perf.timer);
        const show = perfUpdate;
        perf.updates = 0;
        perfUpdate = (m) => { perf.updates++; show({ ...m, gpu_level: prefs.gpu_level }); };
        perfUpdate(perf.data);
    }""")
    facts = page.locator(".gl-facts")
    t.check("the card's use starts balanced", slider.get_attribute("aria-valuetext") == "Balanced", facts.inner_text())
    middle = facts.inner_text()
    slider.press("ArrowRight")
    t.check("raising it changes the estimates", facts.inner_text() != middle and slider.get_attribute("aria-valuetext") == "High",
            facts.inner_text())
    t.wait(lambda: json.loads((t.server.data / "prefs.json").read_text(encoding="utf-8")).get("gpu_level") == 4, 8,
           "the card's use saved")
    t.wait(lambda: page.evaluate("perf.updates") > 1, 8, "the profiles updated when the slider moves")
    t.check("when the data updates, the slider keeps the focus", slider.evaluate("e => e === document.activeElement"))
    slider.press("End")
    t.check("the End key takes it to the maximum", slider.get_attribute("aria-valuetext") == "Maximum", facts.inner_text())
    slider.dblclick()
    t.check("a double click takes it back to balanced", slider.get_attribute("aria-valuetext") == "Balanced", facts.inner_text())
    t.wait(lambda: json.loads((t.server.data / "prefs.json").read_text(encoding="utf-8")).get("gpu_level") == 3, 8,
           "the card's use back to balanced")

    # the diagnostics report, with a real click; the test server saves it in the run's folder
    page.evaluate("openPrefs('performance')")
    button = page.get_by_role("button", name="Save report")
    t.wait(lambda: button.is_visible(), 10, "the 'Save report' button")
    before = set(t.server.report_dir.glob("Translay-report-*.txt")) if t.server.report_dir.exists() else set()
    button.click()
    t.wait(lambda: "Saved to Downloads" in page.evaluate("document.querySelector('.diag-status')?.textContent || ''"), 15,
           "the notice of the saved report")
    new = set(t.server.report_dir.glob("Translay-report-*.txt")) - before
    t.check("a new report file", len(new) == 1, str(new))
    if new:
        text = next(iter(new)).read_text(encoding="utf-8")
        t.check("the report has version, system and app.log", "Version:" in text and "System:" in text and "app.log" in text, text[:200])
        user = __import__("pathlib").Path.home().name
        t.check("the report doesn't have the user's name", user.lower() not in text.lower(), user)
    t.check("the button is available again", button.is_enabled())
    t.no_permission_toast(page, "settings")
