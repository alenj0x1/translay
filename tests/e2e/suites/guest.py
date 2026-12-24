"""Guests of each kind of library: what they can see and do, with no permission notices for something they didn't ask
for, and the server still refusing what isn't theirs (even when asked by hand)."""


def plays(t, page, vid: str, where: str):
    page.evaluate(f"playItem('{vid}')")
    t.wait(lambda: page.evaluate(f"state.videoId === '{vid}' && state.segments.length === 5"), 15, f"{vid} open")
    t.wait(lambda: page.evaluate("vEn.readyState") >= 2, 15, f"{vid} loaded")
    page.evaluate("vEn.muted = true; vEn.currentTime = 0; vEn.play()")
    t.wait(lambda: page.evaluate("vEn.currentTime") > 0.8, 10, f"{vid} moves forward")
    t.check(f"{vid} plays ({where})", True)
    page.wait_for_timeout(800)  # the request to register/prioritize comes after loading
    t.no_permission_toast(page, f"{where} · {vid}")


def run(t):
    # ---- public library, view only
    page = t.page("guest", "/b/public")
    t.check("guest (not the owner)", page.evaluate("state.access.owner === false"))
    t.check("View only permission in Public", page.evaluate("state.access.perms.public") == "view")
    t.check("doesn't see the private one", "principal" not in page.evaluate("Object.keys(state.access.perms)"))
    t.check("no Settings", page.evaluate("getComputedStyle(document.querySelector('#prefs-btn')).display === 'none' || document.querySelector('#prefs-btn').hidden"))
    t.check("no Add (view only)", not page.evaluate("document.body.classList.contains('can-import')"))
    t.check("sees the 2 public videos", page.evaluate("Object.keys(lib.videos).sort().join()") == "e2epub00001,e2epub00002")
    plays(t, page, "e2epub00001", "view only")
    plays(t, page, "e2epub00002", "view only")
    page.locator("#transcript li[data-id] > .cell").nth(1).dblclick()  # the translation of the first sentence
    page.wait_for_timeout(300)
    t.check("a guest doesn't open the sentence editor", page.locator("#transcript .seditor").count() == 0)

    # the server refuses what isn't theirs even when asked by hand (and leaves it in the log)
    t.expect_error("denied.prefs_set")
    t.expect_error("denied.lib_register")
    t.expect_error("denied.final_pass")
    page.evaluate("state.ws.send(JSON.stringify({ type: 'prefs_set', key: 'theme_mode', value: 'dark' }))")
    page.evaluate("state.ws.send(JSON.stringify({ type: 'lib_register', id: 'e2epub00001', title: 'x' }))")
    page.evaluate("state.ws.send(JSON.stringify({ type: 'final_pass', videos: ['e2epub00001'] }))")
    # (the log records up to 3 per session: this one is checked in the answer)
    page.evaluate("""state.ws.addEventListener('message', (e) => { if (typeof e.data === 'string' && e.data.includes('"denied"'))
        (window.e2eDenied ||= []).push(JSON.parse(e.data).what); });
        state.ws.send(JSON.stringify({ type: 'retranscribe', video: 'e2epub00001' }))""")
    page.wait_for_timeout(800)
    t.check("'Transcribe again' refused to a guest", "retranscribe" in page.evaluate("window.e2eDenied || []"))
    t.check("the server didn't change the owner's theme", page.evaluate("prefs.theme_mode") != "dark")
    t.check("'Improve dubbing' refused to a guest", any("denied.final_pass" in x for x in t.server.errors_since(0)))
    t.check("a guest doesn't see videos to improve", not page.evaluate("Object.values(lib.videos).some((v) => v.final)"))
    page.evaluate("document.querySelectorAll('.toast').forEach(x => x.remove())")  # their notices are expected here

    # files of another library: 403
    t.expect_http("/media/lib/e2emain0001.mp4")
    t.expect_console("status of 403")
    status = page.evaluate("fetch('/media/lib/e2emain0001.mp4').then(r => r.status)")
    t.check("a private video can't be downloaded", status == 403, str(status))

    # ---- public library, view and import
    page2 = t.page("guest", "/b/open")
    t.check("View and import permission in Open", page2.evaluate("state.access.perms.open") == "import")
    t.check("with Add (can import)", page2.evaluate("document.body.classList.contains('can-import')"))
    plays(t, page2, "e2eopen0001", "view and import")

    # ---- private library: it asks to sign in and shows nothing
    page3 = t.page("guest", "/b/principal", wait_ready=False)
    t.wait(lambda: page3.evaluate("typeof state !== 'undefined' && !!state.access && state.access.owner === false"), 20, "the guest's access")
    page3.wait_for_timeout(600)
    t.check("doesn't see the private library's videos", not any(v.startswith("e2emain") for v in page3.evaluate("Object.keys(lib.videos)")))
    t.no_permission_toast(page3, "private")
