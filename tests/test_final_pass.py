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
