"""The owner opens a video: translated transcript, playback, controls, subtitles and people."""


def run(t):
    page = t.page("owner")
    page.evaluate("playItem('e2emain0003')")
    t.wait(lambda: page.evaluate("state.videoId === 'e2emain0003' && state.segments.length === 5"), 15, "the video's transcript")
    t.check("player view", page.evaluate("currentView()") == "player")
    rows = page.evaluate("document.querySelectorAll('#transcript [data-id], #transcript .seg').length")
    t.check("the transcript draws its sentences", rows >= 5, f"{rows} rows")
    t.check("translated sentences", "Bienvenido a la cocina." in page.evaluate("document.querySelector('#transcript').textContent"))

    t.wait(lambda: page.evaluate("vEn.readyState") >= 2, 15, "the video ready to play")
    page.evaluate("vEn.muted = true; vEn.currentTime = 0; vEn.play()")
    t.wait(lambda: page.evaluate("vEn.currentTime") > 1.0, 10, "the video moves forward")
    page.evaluate("togglePlay()")
    page.wait_for_timeout(300)
    t.check("pause with the button", page.evaluate("vEn.paused"))

    page.evaluate("setRate(1.5)")
    t.check("speed 1.5×", abs(page.evaluate("vEn.playbackRate") - 1.5) < 0.01)
    page.evaluate("setRate(1)")
    before = page.evaluate("JSON.stringify([prefs.sub_es, prefs.sub_orig])")
    page.evaluate("toggleSubs()")
    page.wait_for_timeout(200)
    t.check("the C key changes the subtitles", page.evaluate("JSON.stringify([prefs.sub_es, prefs.sub_orig])") != before)
    page.evaluate("toggleSubs()")

    # two people in the video: the People tab names them
    t.wait(lambda: page.evaluate("!!document.querySelector('#side-tabs [data-tab=people]') && !document.querySelector('#side-tabs [data-tab=people]').hidden"),
           5, "the People tab")
    page.click("#side-tabs [data-tab=people]")
    page.wait_for_timeout(300)
    people = page.evaluate("document.querySelectorAll('#people input[list=people-names]').length")
    t.check("two people in People", people >= 2, f"{people}")
    # background without the original voice: with a real click (audio needs a gesture), the background plays and the
    # original is muted
    page.evaluate("playItem('e2emain0001')")
    t.wait(lambda: page.evaluate("state.videoId === 'e2emain0001' && vEn.readyState >= 2"), 15, "the video with a separated background")
    t.check("the video brings its separated background", page.evaluate("bgUrl()").endswith("/audio/e2emain0001/fondo.m4a"))
    page.evaluate("setView('player')")
    # it opens and starts by itself when ready: paused and resumed like a person does, with real clicks on the button
    t.wait(lambda: not page.evaluate("vEn.paused"), 10, "the video starts by itself")
    page.hover("#v-en")
    page.click("#c-play")
    t.wait(lambda: page.evaluate("vEn.paused"), 3, "pause with a click")
    page.click("#c-play")
    t.wait(lambda: page.evaluate("!vEn.paused && !!state.audio && bgEl.readyState >= 2"), 10, "the video and its background playing")
    t.wait(lambda: page.evaluate("!bgEl.paused && Math.abs(bgEl.currentTime - vEn.currentTime) < 0.3"), 5, "the background in time with the video")
    t.wait(lambda: page.evaluate("state.audio.orig.gain.value") < 0.01, 3, "the original muted under the dubbed voice")
    page.evaluate("setMode(false)")
    t.wait(lambda: page.evaluate("state.audio.orig.gain.value") > 0.9 and page.evaluate("bgEl.paused"), 3,
           "in the original, the background stops and the original comes back")
    page.evaluate("setMode(true); togglePlay()")

    # a quick exchange: the voice falls behind by more than each reply lasts, and even so each one is said whole, in
    # order and only once (the app used to skip some and repeat the end of others), also when the speed changes
    page.evaluate("""() => {
      window.said = [];
      const play = playDub;
      playDub = (s, offset = 0, rate = 1) => {
        said.push({ id: s.id, offset, at: vEn.currentTime });
        // halfway through the second reply, another speed: the sentence goes on, it neither starts over nor gets lost
        if (said.length === 2) setTimeout(() => setRate(1.25), 500);
        play(s, offset, rate);
      };
      [0.3, 0.8, 1.2, 1.6, 2].forEach((start, i) => Object.assign(state.segments[i], { start, end: start + 0.4 }));
      vEn.currentTime = 0;
    }""")
    page.click("#c-play")
    t.wait(lambda: page.evaluate("new Set(said.map((x) => x.id)).size") == 5 and page.evaluate("!player.cur"), 20,
           "the five replies said")
    page.wait_for_timeout(400)
    ids = page.evaluate("state.segments.map((s) => s.id)")
    said = page.evaluate("said")
    fresh = [x["id"] for x in said if x["offset"] < 0.2]
    t.check("each late reply is said whole, in order and once", fresh == ids, f"{said}")
    again = [x for x in said if x["offset"] >= 0.2]
    t.check("when the speed changes the sentence goes on where it was",
            len(again) == 1 and again[0]["id"] == ids[1] and 0.3 < again[0]["offset"] < 0.9, f"{again}")
    page.evaluate("setRate(1); vEn.pause()")

    # sentence editor: a real double click on the translation, correct it and save with Enter; it stays after reloading
    page.evaluate("playItem('e2emain0002'); vEn.pause()")
    t.wait(lambda: page.evaluate("state.videoId === 'e2emain0002' && state.segments.length === 5"), 15, "another video open")
    page.evaluate("vEn.pause(); state.autoWait = false")
    cell = page.locator("#transcript li[data-id] > .cell").nth(3)  # the translation of the second sentence
    cell.dblclick()
    t.wait(lambda: page.locator("#transcript .seditor textarea").count() == 1, 5, "the sentence's editor")
    page.locator("#transcript .seditor textarea").fill("Hoy hacemos un pan casero en casa.")
    page.locator("#transcript .seditor textarea").press("Enter")
    t.wait(lambda: "Hoy hacemos un pan casero en casa." in page.evaluate("document.querySelector('#transcript').textContent")
           and page.locator("#transcript .seditor").count() == 0, 5, "the corrected translation in the transcript")
    page.reload()
    t.wait(lambda: page.evaluate("typeof state !== 'undefined' && !!state.ws && state.ws.readyState === 1"), 20, "the page reloaded")
    page.evaluate("playItem('e2emain0002')")
    t.wait(lambda: page.evaluate("state.videoId === 'e2emain0002' && state.segments.length === 5"), 15, "the video again")
    t.check("the correction stays saved", page.evaluate("state.segments[1].translation") == "Hoy hacemos un pan casero en casa.")

    # "Transcribe again" from the video's menu: it says what is kept, empties what was there and puts it in the queue
    # (paused: recognizing a tone on the CPU takes 40 s, and what the queue does is covered by tests/test_retranscribe.py)
    page.evaluate("send({ type: 'queue_pause' })")
    page.evaluate("playItem('e2emain0003')")
    t.wait(lambda: page.evaluate("state.videoId === 'e2emain0003' && state.segments.length === 5"), 15, "the video to redo")
    page.evaluate("vEn.pause(); setView('library')")
    card = page.locator("#grid .card[data-id='e2emain0003']").first
    again = page.locator(".menu .menu-item", has_text="Transcribe again")
    card.click(button="right")
    t.wait(lambda: again.count() == 1, 5, "'Transcribe again' in the video's menu")
    t.screenshot(page, "transcribe again menu")
    again.click()
    t.wait(lambda: page.evaluate("document.querySelector('#confirm-dlg').open"), 5, "the question before redoing it")
    t.screenshot(page, "transcribe again")
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    t.check("canceling changes nothing", page.evaluate("state.segments.length") == 5)
    card.click(button="right")
    again.click()
    page.locator("#confirm-ok").click()
    t.wait(lambda: any("being transcribed again" in x for x in t.toasts(page)), 5, "the notice that it is being redone")
    t.wait(lambda: page.evaluate("state.segments.length") == 0, 5, "the open tab lets go of the previous transcript")
    t.wait(lambda: page.evaluate("jobOf('e2emain0003')?.state === 'queued'"), 5, "it stays in the queue")
    page.evaluate("send({ type: 'queue_remove', video: 'e2emain0003' }); send({ type: 'queue_resume' })")
    t.no_permission_toast(page, "player")
