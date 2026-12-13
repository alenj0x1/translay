"""Pasada final: personas reagrupadas, traducción revisada y texto que llega a la voz."""

import numpy as np

from vt import revise
from vt.dub import speakable
from vt.speakers import recluster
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
    dur[-1] = 1.0  # una frase sola no basta para ser persona (MIN_PERSON_S)
    lab = recluster(E, dur)
    assert len(set(lab)) == 3
    for k in range(3):  # cada persona real queda en un solo grupo
        assert len(set(lab[truth == k])) == 1


def test_recluster_keeps_an_interviewer_who_only_asks():
    # 50 frases largas de quien responde y 4 preguntas cortas (12 s en total) de quien entrevista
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
    """La pasada final de un video ya hecho no retiene la GPU: pide al agente en turnos de SLICE_S y, entre turno y
    turno, el FairLock deja pasar a la cola (una frase del video en curso esperó 86 min cuando no había turnos)."""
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
        time.sleep(0.03)  # la cola pide la GPU cuando la pasada ya empezó
        res.run(("asr",), lambda: order.append("queue"))
        queue_done.set()

    res._wake = lambda parts: None
    threading.Thread(target=queue).start()
    got = f._ask("v", [f"p{i}" for i in range(12)], {}, lambda: False)
    queue_done.wait(2)
    assert got == [f"P{i}" for i in range(12)]
    assert "queue" in order and order.index("queue") < len(order) - 1  # entró antes de que terminara la pasada


def test_final_pass_waits_while_the_queue_processes_another_video():
    """Turnarse no alcanza (la primera voz de un video nuevo llegaba a los 3 min): mientras la cola procesa otro
    video, la pasada final espera antes de usar la GPU."""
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
    assert not released  # la cola sigue: la pasada espera
    busy["on"] = False
    t.join(3)
    assert released and released[0] - t0 >= 0.3
    assert f._wait(cancelled=lambda: True) is None  # cancelar no se queda esperando


def test_saving_retries_while_another_program_has_the_file_open(tmp_path, monkeypatch):
    """En Windows, reemplazar un archivo que otro programa tiene abierto falla con «Access is denied» por un
    momento: guardar reintenta en vez de dejar el video con error."""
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
    """Un video terminado queda anotado antes de que empiece su pasada final: si la app se cierra antes, al abrirla
    resume() lo encuentra (antes solo encontraba las que ya habían empezado a reagrupar personas)."""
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
    f._pending.clear(), queued.clear()  # la app se cerró antes de empezarla
    f.resume()
    assert queued == ["new"]  # ni la terminada ni una vieja de antes de esta versión


def test_a_sentence_said_to_the_audience_is_moved_to_plural():
    """«If you're watching this» en un en vivo: el paso de trato pregunta a quién le habla y, si es a varios, la pasa a
    plural; la que le habla a una persona queda igual y ninguna se pregunta dos veces."""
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
    assert asked == [2, 1]  # la tercera no le habla a nadie: ni se pregunta
    assert f._address("v", tr, {}, lambda: False) == 0 and asked == [2, 1]  # ya preguntadas


def test_a_slow_speaker_gets_a_slower_dub_up_to_what_they_speak():
    """La voz se pide más pausada cuando a la frase le sobra tiempo (hasta ×1,45), nunca más allá de lo que habla la
    persona ni del espacio; si no cabe, más rápida."""
    from vt.tts_worker import pick_duration

    p = {"max_duration": 12.0, "max_speedup": 1.2, "max_slowdown": 1.45}
    assert pick_duration(5.6, {**p, "speech": 11.5}) == 5.6 * 1.45  # habla lento: 8,1 s en vez de 5,6
    assert pick_duration(5.6, {**p, "speech": 6.5}) == 6.5  # hasta lo que habla, no la pausa que sigue
    assert pick_duration(5.6, {**p, "speech": 5.7}) is None  # ya cabe justo: a su ritmo
    assert pick_duration(14.0, p) == 12.0  # no cabe: más rápida
    assert pick_duration(5.6, {"max_duration": 12.0}) is None  # sin max_slowdown, a su ritmo


def test_moving_to_plural_never_changes_who_does_what():
    """La reescritura a plural solo puede cambiar lo que le habla al oyente: «estaba creando… me resultaba» pasado a
    «estaban creando… les resultaba» cambiaba quién hace qué y se descarta. Y «you know» no es hablarle a alguien."""
    from vt import revise

    assert revise.plural_only("Pero si estás viendo esto, es en vivo.", "Pero si están viendo esto, es en vivo.")
    assert revise.plural_only("Si quieres usarlo, te diría que deberías.", "Si quieren usarlo, les diría que deberían.")
    assert not revise.plural_only("Sabes, estaba creando habilidades y me costaba.",
                                  "Sabes, estaban creando habilidades y les costaba.")
    assert not revise.plural_only("Así que estaba improvisando.", "Así que estaban improvisando.")
    assert revise.plural_only("Si no puedes asistir, espero que te des una idea y aprendas algo.",
                              "Si no pueden asistir, espero que se den una idea y aprendan algo.")
    assert not revise.plural_only("Ser muy eficiente con el contexto.", "Ser muy eficientes con el contexto.")
    assert not revise.needs_address("You know, I was creating skills and finding it hard.")
    assert not revise.needs_address("Thank you so much for joining us.")
    assert revise.needs_address("If you are watching this, this is a live show.")


def test_a_voice_without_an_estimate_speaks_at_its_own_pace():
    from vt.tts_worker import pick_duration

    assert pick_duration(0.0, {"max_duration": 4.0, "max_slowdown": 1.45, "speech": 4.0}) is None


def test_a_sentence_you_edit_while_the_final_pass_runs_is_never_overwritten():
    """La pasada final tarda minutos: si editas una frase mientras el modelo la revisa o la pasa a plural, queda la
    tuya (antes la respuesta del modelo, hecha sobre el texto viejo, la pisaba)."""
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
        tr.segments[0].update(translation="Si estás mirando esto, suscríbete ya.", manual=True)  # la editas ahora
        return ["Si están viendo esto, suscríbanse."]

    f = fit.Fitter.__new__(fit.Fitter)
    f._ask, f.notify = ask, lambda m: None
    assert f._address("v", tr, {}, lambda: False) == 0
    assert tr.segments[0]["translation"] == "Si estás mirando esto, suscríbete ya."
