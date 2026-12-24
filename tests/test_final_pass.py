"""Final pass: people regrouped, translation reviewed and text that reaches the voice."""

import numpy as np

from vt import revise
from vt.dub import speakable
from vt.speakers import mixed, recluster
from vt.textproc import polish


def _voices(rng, centers, per, noise=0.35):
    E, truth = [], []
    for k, c in enumerate(centers):
        for _ in range(per[k]):
            e = c + rng.normal(0, noise, c.shape)
            E.append(e / np.linalg.norm(e))
            truth.append(k)
    return np.array(E, np.float32), np.array(truth)


def test_recluster_finds_each_person_and_absorbs_a_tiny_group():
    rng = np.random.default_rng(0)
    centers = [rng.normal(0, 1, 64) for _ in range(3)]
    centers = [c / np.linalg.norm(c) * 3 for c in centers]
    E, truth = _voices(rng, centers, [40, 30, 25])
    dur = np.full(len(E), 4.0)
    dur[-1] = 1.0  # a single sentence isn't enough to be a person (MIN_PERSON_S)
    lab = recluster(E, dur)
    assert len(set(lab)) == 3
    for k in range(3):  # each real person ends up in a single group
        assert len(set(lab[truth == k])) == 1


def test_recluster_keeps_an_interviewer_who_only_asks():
    # 50 long sentences from whoever answers and 4 short questions (12 s in total) from whoever interviews
    rng = np.random.default_rng(2)
    centers = [rng.normal(0, 1, 64) for _ in range(2)]
    centers = [c / np.linalg.norm(c) * 3 for c in centers]
    E, truth = _voices(rng, centers, [50, 4])
    dur = np.where(truth == 0, 6.0, 3.0)
    lab = recluster(E, dur)
    assert len(set(lab)) == 2 and len(set(lab[truth == 1])) == 1


def test_recluster_keeps_one_speaker_as_one():
    rng = np.random.default_rng(1)
    c = rng.normal(0, 1, 64)
    E, _ = _voices(rng, [c / np.linalg.norm(c) * 3], [60])
    assert set(recluster(E, np.full(60, 5.0))) == {0}


def _two_mics(rng, offset=3.0, n=40):
    """One person: n sentences with one microphone and n with another (their voiceprint shifts in a fixed direction)."""
    c = rng.normal(0, 1, 64)
    c = c / np.linalg.norm(c) * 3
    o = rng.normal(0, 1, 64)
    o = o / np.linalg.norm(o) * offset
    E = np.array([c + (o if i >= n else 0) + rng.normal(0, 0.35, 64) for i in range(2 * n)])
    return E / np.linalg.norm(E, axis=1, keepdims=True), c, c + o


def test_one_person_on_another_microphone_stays_one():
    """The same voice in two stretches with another microphone ends up in two groups (they are 0.66 alike on average of
    centroids, but their sentences only 0.41 among themselves); since they never alternate, the second merge joins them."""
    rng = np.random.default_rng(3)
    E, _, _ = _two_mics(rng)
    starts, dur = np.arange(len(E)) * 8.0, np.full(len(E), 5.0)
    assert len(set(recluster(E, dur))) == 2  # without the timings: two people
    assert set(recluster(E, dur, starts=starts)) == {0}


def test_two_similar_people_who_take_turns_are_never_merged():
    """The same two voiceprints, but alternating as in a conversation: they are still two people."""
    rng = np.random.default_rng(3)
    _, a, b = _two_mics(rng)
    E = np.array([(a if i % 2 else b) + rng.normal(0, 0.35, 64) for i in range(80)])
    E /= np.linalg.norm(E, axis=1, keepdims=True)
    lab = recluster(E, np.full(80, 5.0), starts=np.arange(80) * 8.0)
    assert len(set(lab)) == 2 and len(set(lab[::2])) == 1 and len(set(lab[1::2])) == 1


def test_mixing_in_time_ignores_a_few_stray_sentences():
    starts, dur = np.arange(20) * 5.0, np.full(20, 3.0)
    apart = np.array([0] * 10 + [1] * 10)
    assert mixed(apart, starts, dur, 0, 1) == 0
    stray = apart.copy()
    stray[3] = 1  # a sentence from the first stretch ended up in the second group
    assert mixed(stray, starts, dur, 0, 1) < 0.15
    turns = np.array([0, 1] * 10)
    assert mixed(turns, starts, dur, 0, 1) > 0.8


def test_merged_people_keep_their_names_and_chosen_voices():
    """Group 1 was merged into 0 (the same person with another microphone): their name and chosen voice move to 0, which
    didn't have them, and whoever used "1's voice" now uses 0's. 2 isn't touched."""
    from vt.finish import carry_choices

    class Tr:
        data = {"speaker_names": {"1": "Marvin", "2": "Ana"}, "voice_map": {"1": "p:narrador", "2": "1"}}
        segments = []

    tr = Tr()
    share = {(0, 0): 300.0, (0, 1): 40.0, (1, 2): 200.0}  # the new group 0 has 0 and 1; group 1 has 2
    moved, revoiced = carry_choices(tr, share, {0: 0, 1: 2})
    assert moved == {1: 0}
    assert tr.data["speaker_names"] == {"0": "Marvin", "2": "Ana"}
    assert tr.data["voice_map"] == {"0": "p:narrador", "2": "0"}
    assert revoiced == {0, 1, 2}  # 0 and 2 sound different now; 1 no longer exists


def test_final_pass_moves_only_the_sentences_of_the_other_microphone(tmp_path):
    """With two people who alternate and one of them switching microphones halfway: after regrouping, only the
    sentences of the stretch with the other microphone change person, and the others keep the number they had."""
    from vt.dub import VideoVoices
    from vt.finish import regroup
    from vt.speakers import SR

    rng = np.random.default_rng(5)
    E1, _, _ = _two_mics(rng, n=20)  # person A: 20 sentences with one microphone and 20 with another
    b = rng.normal(0, 1, 64)
    EB = np.array([b + rng.normal(0, 0.12, 64) for _ in range(40)])  # person B
    EB /= np.linalg.norm(EB, axis=1, keepdims=True)
    segs, prints = [], []
    for i in range(80):  # A and B alternate
        e = E1[i // 2] if i % 2 == 0 else EB[i // 2]
        a_mic2 = i % 2 == 0 and i // 2 >= 20
        segs.append({"id": i + 1, "start": i * 4.0, "end": i * 4.0 + 3.0, "text": "x",
                     "speaker": (2 if a_mic2 else 0) if i % 2 == 0 else 1,  # online, A with the other microphone = 2
                     "dub": {"voice": None, "text": "y"}})
        segs[-1]["dub"]["voice"] = segs[-1]["speaker"]
        prints.append(e)
    audio = np.zeros(int(81 * 4 * SR), np.float32)
    for i, s in enumerate(segs):  # each sentence carries its number in the first sample, for the fake voiceprint
        audio[int(s["start"] * SR)] = (i + 1) / 1000

    class Emb:
        def embed(self, a):
            return prints[int(round(a[0] * 1000)) - 1]

    class Tr:
        data = {"voice_map": {"2": "p:otra"}, "speaker_names": {"2": "Marvin"}}
        segments = segs

    vv = VideoVoices(tmp_path, "v", None)
    vv.tracker._next = 3
    res = regroup(Tr(), vv, Emb(), audio)
    assert res["people"] == 2 and res["moved"] == {2: 0}
    assert sorted(res["changed"]) == [s["id"] for s in segs if s["id"] % 2 == 1 and s["id"] > 40]
    assert {s["speaker"] for s in segs} == {0, 1}
    assert Tr.data["speaker_names"] == {"0": "Marvin"} and Tr.data["voice_map"] == {"0": "p:otra"}
    # all of A's sentences are left to be dubbed again (fit._redub compares dub["voice"] with the person): the ones
    # that changed number and also the ones that didn't, because they now use the voice chosen for 2; B's aren't touched
    assert all(s["dub"]["voice"] != 0 for s in segs if s["speaker"] == 0)
    assert all(s["dub"]["voice"] == 1 for s in segs if s["speaker"] == 1)


def test_revision_is_cleaned_or_rejected():
    draft = "Y es patata."
    assert revise.clean("Y es Poteto.", draft) == "Y es Poteto."
    assert revise.clean("**Traducción:** «Y es Poteto.»\nExplicación: es un apodo.", draft) == "Y es Poteto."
    assert revise.clean("", draft) is None
    assert revise.clean("Esta frase habla de un apodo que no debe traducirse porque es el nombre de una persona "
                        "que aparece en el video y eso es todo lo que hay que decir.", draft) is None


def test_revision_prompt_carries_context_and_rules():
    body = revise.prompt("LIVE: Poteto", ["Welcome."], "And it is Potato.", "Y es patata.", "en", "es")[0]["content"]
    assert "LIVE: Poteto" in body and "- Welcome." in body and "never translate a name" in body
    assert "«tú»" in body and "«ustedes»" in body and body.rstrip().endswith("Reply with the translation only.")


def test_umlaut_lost_by_the_translator_comes_back():
    assert polish("modelos ling ⁇ ísticos y datos multiling ⁇ es") == "modelos lingüísticos y datos multilingües"


def test_voice_text_has_no_formatting_marks():
    assert speakable("hacer *jailbreak* con `npm` y snake_case en Llama2") == "hacer jailbreak con npm y snake case en Llama 2"


def test_final_pass_gives_the_gpu_back_between_slices(monkeypatch):
    """The final pass of an already finished video doesn't hold on to the GPU: it asks the agent in turns of SLICE_S and,
    between turns, the FairLock lets the queue through (a sentence of the video in progress waited 86 min when there
    were no turns)."""
    import threading
    import time

    from vt import fit
    from vt.resources import Resources

    monkeypatch.setattr(fit, "SLICE_S", 0.05)
    res = Resources(None, None)
    order = []

    class Agent:
        def fit_need_mb(self):
            return 0

        def unload(self):
            pass

        def complete(self, vid, prompts, cancelled, plan, budget_s, **kw):
            out, t0 = [], time.monotonic()
            for p in prompts:
                if out and time.monotonic() - t0 > budget_s:
                    break
                time.sleep(0.02)
                order.append("agent")
                out.append(p.upper())
            return out

    f = fit.Fitter.__new__(fit.Fitter)
    f.res, f.agent = res, Agent()
    f._vid, f.queue_busy = "v", lambda vid: False
    queue_done = threading.Event()

    def queue():
        time.sleep(0.03)  # the queue asks for the GPU when the pass has already started
        res.run(("asr",), lambda: order.append("queue"))
        queue_done.set()

    res._wake = lambda parts: None
    threading.Thread(target=queue).start()
    got = f._ask("v", [f"p{i}" for i in range(12)], {}, lambda: False)
    queue_done.wait(2)
    assert got == [f"P{i}" for i in range(12)]
    assert "queue" in order and order.index("queue") < len(order) - 1  # got in before the pass finished


def test_final_pass_waits_while_the_queue_processes_another_video():
    """Taking turns isn't enough (the first voice of a new video arrived at 3 min): while the queue processes another
    video, the final pass waits before using the GPU."""
    import threading
    import time

    from vt import fit

    f = fit.Fitter.__new__(fit.Fitter)
    f._vid = "done"
    busy = {"on": True}
    f.queue_busy = lambda vid: busy["on"] and vid != "other"
    released = []
    t = threading.Thread(target=lambda: (f._wait(), released.append(time.monotonic())))
    t0 = time.monotonic()
    t.start()
    time.sleep(0.3)
    assert not released  # the queue goes on: the pass waits
    busy["on"] = False
    t.join(3)
    assert released and released[0] - t0 >= 0.3
    assert f._wait(cancelled=lambda: True) is None  # canceling doesn't stay waiting


def test_saving_retries_while_another_program_has_the_file_open(tmp_path, monkeypatch):
    """On Windows, replacing a file that another program has open fails with "Access is denied" for a
    moment: saving retries instead of leaving the video with an error."""
    import os

    from vt import jsonio

    calls = {"n": 0}
    real = os.replace

    def flaky(a, b):
        calls["n"] += 1
        if calls["n"] < 3:
            raise PermissionError(5, "Access is denied")
        return real(a, b)

    monkeypatch.setattr(jsonio.os, "replace", flaky)
    jsonio.write_json(tmp_path / "x.json", {"a": 1})
    assert jsonio.read_json(tmp_path / "x.json") == {"a": 1} and calls["n"] == 3


def test_revision_sees_the_next_sentence_and_the_language_variant():
    msgs = revise.prompt("JavaOne interview", ["I founded the Java User Group."], "I'm also Jack's leader.",
                         "También soy líder de Jack.", "en", "es", after=["The JUG community is big."])
    body = msgs[0]["content"]
    assert "Next sentence (context only, do not translate it): The JUG community is big." in body
    assert "Latin American Spanish" in body and "vosotros" in body and "agreement" in body


def test_a_finished_video_waits_for_its_final_pass_across_restarts(tmp_path):
    """A finished video is noted before its final pass starts: if the app closes first, resume() finds it when the
    app opens (before, it only found the ones that had already started regrouping people)."""
    import json

    from vt import fit

    class Tr:
        def __init__(self, path):
            self.path, self.data = path, {"id": path.stem, "segments": []}

        def save(self):
            self.path.write_text(json.dumps(self.data), encoding="utf-8")

    class Vault:
        root = tmp_path

        class store:
            @staticmethod
            def open(vid):
                return trs[vid]

    (tmp_path / "transcripts").mkdir()
    trs = {v: Tr(tmp_path / "transcripts" / f"{v}.json") for v in ("done", "new", "old")}
    trs["done"].data["final_pass"] = 1
    for t in trs.values():
        t.save()

    class Vaults:
        def of(self, vid):
            return Vault

        def all(self):
            return [Vault]

    f = fit.Fitter.__new__(fit.Fitter)
    f.vaults, f._pending, f.enabled = Vaults(), set(), lambda: True
    queued = []
    f._q = type("Q", (), {"put": lambda self, v: queued.append(v)})()
    f.request("new")
    assert json.loads(trs["new"].path.read_text())["final_pending"] == 1
    f._pending.clear(), queued.clear()  # the app closed before starting it
    f.resume()
    assert queued == ["new"]  # neither the finished one nor an old one from before this version


def test_a_sentence_said_to_the_audience_is_moved_to_plural():
    """"If you're watching this" in a live stream: the form-of-address step asks whom it addresses and, if it is
    several people, makes it plural; one that speaks to a single person stays the same and none is asked about twice."""
    import threading

    from vt import fit

    class Tr:
        lang, target, data, _lock = "en", "es", {"name": "Live from AI Engineer Paris!"}, threading.Lock()
        segments = [
            {"id": 1, "start": 0.0, "text": "But if you are watching this, this is a live show.",
             "translation": "Pero si estás viendo esto, es un programa en vivo.", "rev": {"draft": "x"}},
            {"id": 2, "start": 3.0, "text": "Very glad to meet you, Michael.",
             "translation": "Me alegro de conocerte, Michael.", "rev": {"draft": "y"}},
            {"id": 3, "start": 6.0, "text": "We are building crazy things.", "translation": "Construimos cosas.",
             "rev": {"draft": "z"}},
        ]

        def save(self):
            pass

    asked = []

    def ask(vid, prompts, plan, cancelled, **kw):
        asked.append(len(prompts))
        if kw["max_tokens"] == 4:
            return ["GROUP" if "watching" in p[0]["content"].split("Sentence:")[1] else "PERSON" for p in prompts]
        return ["Pero si están viendo esto, es un programa en vivo." for _ in prompts]

    f = fit.Fitter.__new__(fit.Fitter)
    f._ask, f.notify = ask, lambda m: None
    tr = Tr()
    assert f._address("v", tr, {}, lambda: False) == 1
    assert tr.segments[0]["translation"].startswith("Pero si están viendo")
    assert tr.segments[1]["translation"] == "Me alegro de conocerte, Michael."
    assert asked == [1, 1]  # it only asks about the one that may be to the audience
    assert f._address("v", tr, {}, lambda: False) == 0 and asked == [1, 1]  # already asked


def test_a_slow_speaker_gets_a_slower_dub_up_to_what_they_speak():
    """The voice is requested at a calmer pace when the sentence has time to spare (up to ×1.45), never beyond what the
    person speaks or the slot; if it doesn't fit, faster."""
    from vt.tts_worker import pick_duration

    p = {"max_duration": 12.0, "max_speedup": 1.2, "max_slowdown": 1.45}
    assert pick_duration(5.6, {**p, "speech": 11.5}) == 5.6 * 1.45  # speaks slowly: 8.1 s instead of 5.6
    assert pick_duration(5.6, {**p, "speech": 6.5}) == 6.5  # up to what they speak, not the pause that follows
    assert pick_duration(5.6, {**p, "speech": 5.7}) is None  # already fits exactly: at its own pace
    assert pick_duration(14.0, p) == 12.0  # doesn't fit: faster
    assert pick_duration(5.6, {"max_duration": 12.0}) is None  # without max_slowdown, at its own pace


def test_moving_to_plural_never_changes_who_does_what():
    """The rewrite to plural can only change what addresses the listener: «estaba creando… me resultaba» turned into
    «estaban creando… les resultaba» changed who does what and is discarded. And "you know" isn't addressing someone."""
    from vt import revise

    assert revise.plural_only("Pero si estás viendo esto, es en vivo.", "Pero si están viendo esto, es en vivo.")
    assert revise.plural_only("Si quieres usarlo, te diría que deberías.", "Si quieren usarlo, les diría que deberían.")
    assert not revise.plural_only("Sabes, estaba creando habilidades y me costaba.",
                                  "Sabes, estaban creando habilidades y les costaba.")
    assert not revise.plural_only("Así que estaba improvisando.", "Así que estaban improvisando.")
    assert revise.plural_only("Si no puedes asistir, espero que te des una idea y aprendas algo.",
                              "Si no pueden asistir, espero que se den una idea y aprendan algo.")
    assert not revise.plural_only("Ser muy eficiente con el contexto.", "Ser muy eficientes con el contexto.")
    assert revise.plural_only("Imagínate esto.", "Imagínense esto.")
    assert not revise.plural_only("Estamos listos.", "Están listos.")


def test_only_what_is_clearly_said_to_several_people_can_move_to_plural():
    """The general "you" of someone explaining something stays as «tú» even if the model says GROUP: making it plural
    left the same person switching between «tú» and «ustedes»."""
    from vt.revise import several

    for t in ["When you guys bought Mosaic, it was a surprise.", "For those of you who are new, welcome.",
              "I have one favour to ask all of you."]:
        assert several(t) == "yes", t
    for t in ["If you are watching this, this is a live show.", "Let us take you to a game.",
              "I will show you all the tools.", "I can give you two examples."]:
        assert several(t) == "ask", t
    for t in ["If you want to use TypeScript, you should use Mastra.", "Very glad to meet you, Michael.",
              "You know, I was creating skills and finding it hard.", "Some of your tests fail.",
              "Everyone starts with a thing and scales up.", "We are building crazy things."]:
        assert several(t) == "", t


def test_a_sentence_said_to_several_people_moves_to_plural_without_asking_who():
    import threading

    from vt import fit

    class Tr:
        lang, target, data, _lock = "en", "es", {"name": "A talk"}, threading.Lock()
        segments = [{"id": 1, "start": 0.0, "text": "What do those of you with experience think?",
                     "translation": "¿Qué piensas si tienes experiencia?", "rev": {"draft": "x"}},
                    {"id": 2, "start": 3.0, "text": "If you want more functionality, make another class.",
                     "translation": "Si quieres más funciones, crea otra clase.", "rev": {"draft": "x"}}]

        def save(self):
            pass

    kinds = []

    def ask(vid, prompts, plan, cancelled, **kw):
        kinds.append(kw["max_tokens"])
        return ["¿Qué piensan si tienen experiencia?" for _ in prompts]

    f = fit.Fitter.__new__(fit.Fitter)
    f._ask, f.notify = ask, lambda m: None
    tr = Tr()
    assert f._address("v", tr, {}, lambda: False) == 1
    assert tr.segments[0]["translation"] == "¿Qué piensan si tienen experiencia?"
    assert tr.segments[1]["translation"] == "Si quieres más funciones, crea otra clase."
    assert kinds == [200]  # nothing to ask: the English already says it


def test_a_voice_without_an_estimate_speaks_at_its_own_pace():
    from vt.tts_worker import pick_duration

    assert pick_duration(0.0, {"max_duration": 4.0, "max_slowdown": 1.45, "speech": 4.0}) is None


def test_a_sentence_you_edit_while_the_final_pass_runs_is_never_overwritten():
    """The final pass takes minutes: if you edit a sentence while the model reviews it or makes it plural, yours
    stays (before, the model's answer, made on the old text, overwrote it)."""
    import threading

    from vt import fit

    class Tr:
        lang, target, data, _lock = "en", "es", {"name": "Live"}, threading.Lock()
        segments = [{"id": 1, "start": 0.0, "text": "If you are watching this, subscribe.",
                     "translation": "Si estás viendo esto, suscríbete.", "rev": {"draft": "x"}}]

        def save(self):
            pass

    tr = Tr()

    def ask(vid, prompts, plan, cancelled, **kw):
        if kw["max_tokens"] == 4:
            return ["GROUP"]
        tr.segments[0].update(translation="Si estás mirando esto, suscríbete ya.", manual=True)  # you edit it now
        return ["Si están viendo esto, suscríbanse."]

    f = fit.Fitter.__new__(fit.Fitter)
    f._ask, f.notify = ask, lambda m: None
    assert f._address("v", tr, {}, lambda: False) == 0
    assert tr.segments[0]["translation"] == "Si estás mirando esto, suscríbete ya."


def test_a_sentence_without_its_end_is_cut():
    assert revise.is_cut("the biggest difference is both companies started around the same time both went")
    assert revise.is_cut("so what we decided is,")
    assert not revise.is_cut("Databricks is open.")
    assert not revise.is_cut("He said “ship it.”")
    assert not revise.is_cut("Right?")
    assert not revise.is_cut("これは本です。")


def test_spilled_counts_what_only_the_next_sentence_says():
    draft = "ambas compañías comenzaron al mismo tiempo"
    nxt = "se enfocaron en la nube, pero Databricks es abierto y nunca tuvo un formato propietario"
    assert revise.spilled(draft + " y se enfocaron en la nube, pero Databricks es abierto", draft, nxt) >= 3
    # fixing words inside the sentence isn't moving on to the next one
    assert revise.spilled("las dos empresas empezaron a la vez", draft, nxt) == 0


def test_the_revision_does_not_show_a_cut_sentence_what_comes_next():
    import threading

    from vt import fit

    class Tr:
        lang, target, data, _lock = "en", "es", {"name": "Charla"}, threading.Lock()
        segments = [{"id": 1, "start": 0.0, "text": "and both companies went", "translation": "y ambas compañías fueron"},
                    {"id": 2, "start": 4.0, "text": "To the cloud.", "translation": "A la nube."},
                    {"id": 3, "start": 6.0, "text": "Databricks is open.", "translation": "Databricks es abierto."}]

        def save(self):
            pass

    seen = []

    def ask(vid, prompts, plan, cancelled, **kw):
        seen.extend(p[0]["content"] for p in prompts)
        return ["Bien."] * len(prompts)

    f = fit.Fitter.__new__(fit.Fitter)
    f._ask, f.notify = ask, lambda m: None
    f._revise("local_1", Tr(), {}, lambda: False)
    assert "Next sentence" not in seen[0]  # cut off: with the next one in sight, it finished it with that
    assert "Next sentence (context only, do not translate it): Databricks is open." in seen[1]
