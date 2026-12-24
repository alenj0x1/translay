"""The owner on this computer: the home, the library and switching libraries."""


def visible(page, sel: str) -> bool:
    return page.evaluate(f"(() => {{ const e = document.querySelector({sel!r}); return !!e && !e.hidden && e.offsetParent !== null; }})()")


def run(t):
    page = t.page("owner")
    t.check("is the owner", page.evaluate("state.access.owner === true"))
    t.check("Main library with 3 videos", page.evaluate("Object.keys(lib.videos).length") == 3,
            str(page.evaluate("Object.keys(lib.videos)")))
    t.check("Settings at hand", visible(page, "#prefs-btn"))
    t.check("Add at hand", visible(page, "#import-btn"))
    t.check("no welcome (already seen)", not page.evaluate("document.querySelector('#welcome-dlg')?.open"))

    page.evaluate("setView('library')")
    t.wait(lambda: page.evaluate("document.querySelectorAll('#grid .card[data-id]').length") >= 3, 10, "the library's cards")
    t.check("one card per video", page.evaluate("document.querySelectorAll('#grid .card[data-id]').length") == 3)

    # "Improve dubbing" (the final pass of videos dubbed earlier, vt/fit.py). Without a voice engine the server marks
    # none: they are marked here to see the menu and the action, and the server answers that the voice is missing
    t.check("without a voice, none asks to improve the dubbing", not page.evaluate("Object.values(lib.videos).some((v) => v.final)"))
    page.evaluate("lib.videos.e2emain0001.final = 'need'; lib.videos.e2emain0003.final = 'queued'; renderLibrary()")
    item = "[...document.querySelectorAll('.menu .menu-item')].find((x) => x.textContent.trim() === {!r})"
    page.locator("#grid .card[data-id='e2emain0001']").first.click(button="right")
    t.wait(lambda: page.evaluate(f"!!{item.format('Improve dubbing')}"), 5, "'Improve dubbing' in the video's menu")
    t.screenshot(page, "improve dubbing menu")
    page.keyboard.press("Escape")
    page.locator("#grid .card[data-id='e2emain0003']").first.click(button="right")
    t.wait(lambda: page.evaluate(f"!!{item.format('Improving the dubbing')}"), 5, "'Improving the dubbing' in the menu")
    t.check("in progress: it isn't requested twice", page.evaluate(f"{item.format('Improving the dubbing')}.disabled"))
    page.keyboard.press("Escape")
    page.evaluate("lib.picked.add('e2emain0001'); lib.picked.add('e2emain0002'); renderLibrary()")
    act = page.locator("#shelf-head button", has_text="Improve dubbing")
    t.wait(lambda: act.count() == 1, 5, "'Improve dubbing' among the selection's actions")
    t.check("only counts the ones that need it", act.inner_text().strip() == "Improve dubbing (1)", act.inner_text())
    t.screenshot(page, "improve dubbing selection")
    act.click()
    t.wait(lambda: any("voice engine" in x for x in t.toasts(page)), 5, "the notice that the voice engine is missing")
    t.check("the selection is emptied", page.evaluate("lib.picked.size") == 0)
    page.evaluate("delete lib.videos.e2emain0001.final; delete lib.videos.e2emain0003.final; renderLibrary()")

    # the search underlines what was searched, in the original and in the translation, and nothing else
    for q in ("flour", "harina"):
        page.fill("#lib-q", q)
        t.wait(lambda: page.evaluate("[...document.querySelectorAll('.hitbody .match')].map((x) => x.textContent.toLowerCase())")
               == [q] * 3, 10, f"'{q}' marked in the three videos")
    t.check("the results aren't colored like code", page.evaluate("document.querySelectorAll('.hitbody [class^=tk-]').length") == 0)
    t.screenshot(page, "search")
    page.evaluate("closeSearch(true)")

    # switch to the public library and back
    page.evaluate("send({ type: 'vault_open', id: 'public' })")
    t.wait(lambda: page.evaluate("vaults.current") == "public" and page.evaluate("Object.keys(lib.videos).length") == 2, 10,
           "the Public library open")
    t.check("Public with 2 videos", page.evaluate("Object.keys(lib.videos).sort().join()") == "e2epub00001,e2epub00002")
    page.evaluate("send({ type: 'vault_open', id: 'principal' })")
    t.wait(lambda: page.evaluate("vaults.current") == "principal", 10, "back in Main")
    t.no_permission_toast(page, "home")
