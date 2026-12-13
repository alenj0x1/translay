"""«Mejorar doblaje»: la pasada final (vt/fit.py) de videos ya doblados, al abrirlos o elegidos en la biblioteca,
sin procesarlos de nuevo. Solo el dueño, solo videos de la biblioteca abierta y solo los que la necesitan."""

import asyncio
import json

from vt import fit
from vt.auth import Access
from vt.session import Session


class Tr:
    def __init__(self, path, translates=True, **data):
        self.path, self.translates = path, translates
        self.data = {"id": path.stem, "segments": [], **data}

    def save(self):
        self.path.write_text(json.dumps(self.data), encoding="utf-8")


def _fitter(tmp_path, trs, ready=lambda vid: True, enabled=True):
    class Vault:
        id = "principal"
        root = tmp_path
        library = type("L", (), {"data": {"videos": {v: {} for v in trs}}})()

        class store:
            @staticmethod
            def open(vid):
                return trs[vid]

    class Vaults:
        def of(self, vid):
            return Vault if vid in trs or vid == "fuera" else None

        def all(self):
            return [Vault]

    f = fit.Fitter.__new__(fit.Fitter)
    f.vaults, f._pending, f.enabled, f.ready = Vaults(), set(), lambda: enabled, ready
    f.queued = []
    f._q = type("Q", (), {"put": lambda self, v: f.queued.append(v)})()
    f.vault = Vault
    return f


def _trs(tmp_path):
    (tmp_path / "transcripts").mkdir(exist_ok=True)
    p = lambda v: tmp_path / "transcripts" / f"{v}.json"  # noqa: E731
    return {
        "viejo": Tr(p("viejo")),                                   # doblado antes de 1.17: sin pasada final
        "hecho": Tr(p("hecho"), final_pass=fit.FINAL_PASS),        # ya la tiene
        "anterior": Tr(p("anterior"), final_pass=fit.FINAL_PASS - 1),  # de una versión anterior de la pasada
        "texto": Tr(p("texto"), translates=False),                 # solo transcribir: nunca
        "raro": Tr(p("raro"), final_pass="x"),                     # un valor roto cuenta como sin pasada
    }


def test_needs_final_only_for_dubbed_videos_without_the_current_pass(tmp_path):
    trs = _trs(tmp_path)
    assert {v for v, tr in trs.items() if fit.needs_final(tr)} == {"viejo", "anterior", "raro"}


def test_opening_or_choosing_a_video_queues_its_final_pass_once(tmp_path):
    trs = _trs(tmp_path)
    f = _fitter(tmp_path, trs)
    assert f.state("viejo") == "need" and f.state("hecho") == "" and f.state("texto") == ""
    assert f.offer("viejo") and not f.offer("viejo")  # dos pedidos (abrirlo y el botón): una sola pasada
    assert f.queued == ["viejo"] and f.state("viejo") == "queued"
    assert json.loads(trs["viejo"].path.read_text())["final_pending"] == 1  # resume() la retoma si la app se cierra
    assert not f.offer("hecho") and not f.offer("texto") and not f.offer("fuera") and not f.offer("nadie")
    assert f.offer("anterior")  # una pasada de una versión anterior se rehace
    assert "final_pass" not in trs["anterior"].data
    assert f.queued == ["viejo", "anterior"]


def test_a_video_the_queue_is_processing_waits_for_its_own_end(tmp_path):
    """Lo que la cola procesa (o está a medias) la pide al terminar (Processor.on_done), no al abrirlo."""
    trs = _trs(tmp_path)
    f = _fitter(tmp_path, trs, ready=lambda vid: vid != "viejo")
    assert f.state("viejo") == "" and not f.offer("viejo") and f.queued == []
    off = _fitter(tmp_path, trs, enabled=False)  # «Doblaje a tiempo» apagado o sin voz
    assert off.state("raro") == "" and not off.offer("raro")


def test_a_request_that_fails_to_mark_does_not_stay_pending(tmp_path):
    trs = _trs(tmp_path)
    f = _fitter(tmp_path, trs)

    def broken():
        raise OSError("disco lleno")
    trs["viejo"].save = broken
    try:
        f.offer("viejo")
    except OSError:
        pass
    assert "viejo" not in f._pending and f.state("viejo") == "need"


class WS:
    def __init__(self):
        self.sent = []

    async def send_json(self, m):
        self.sent.append(m)


def _session(tmp_path, access, f):
    s = Session.__new__(Session)
    s.access, s.ws, s.notified = access, WS(), []
    s.notify = s.notified.append
    s.vault = f.vault
    s.processor = type("P", (), {"fitter": f})()
    return s


def test_only_the_owner_can_ask_for_it():
    s = Session.__new__(Session)
    for access in (Access(perms={"principal": "importar"}), Access(perms={"principal": "ver"}),
                   Access(key={"id": "k"}, perms={"principal": "escritura"})):
        s.access = access
        assert not s._allowed("final_pass", {"type": "final_pass", "videos": ["viejo"]})
    s.access = Access(owner=True)
    assert s._allowed("final_pass", {"type": "final_pass", "videos": ["viejo"]})


def test_the_bulk_action_takes_only_videos_of_the_open_library(tmp_path):
    trs = _trs(tmp_path)
    f = _fitter(tmp_path, trs)
    s = _session(tmp_path, Access(owner=True), f)
    asyncio.run(s._final_pass({"type": "final_pass",
                               "videos": ["viejo", "viejo", "hecho", "texto", "../x", "fuera", 7, {"a": 1}, "anterior"]}))
    assert f.queued == ["viejo", "anterior"]
    assert s.ws.sent[-1] == {"type": "final_queued", "count": 2, "skipped": 2}  # «hecho» y «texto»; lo ajeno no cuenta
    assert s.notified == [{"type": "final_state", "videos": {"viejo": "queued", "anterior": "queued"}}]
    asyncio.run(s._final_pass({"type": "final_pass", "videos": "viejo"}))  # no es una lista: nada
    assert len(s.ws.sent) == 1


def test_the_bulk_action_is_capped_and_says_when_it_is_off(tmp_path, monkeypatch):
    trs = _trs(tmp_path)
    f = _fitter(tmp_path, trs)
    s = _session(tmp_path, Access(owner=True), f)
    monkeypatch.setattr(fit, "MAX_OFFER", 3)
    asyncio.run(s._final_pass({"type": "final_pass", "videos": ["hecho", "texto", "hecho", "viejo"]}))
    assert f.queued == [] and s.ws.sent[-1]["count"] == 0  # solo los 3 primeros se miran
    for dubber, why in ((object(), "pref"), (None, "voice")):  # «Doblaje a tiempo» apagado · sin motor de voz
        g = _fitter(tmp_path, trs, enabled=False)
        g.dubber = dubber
        off = _session(tmp_path, Access(owner=True), g)
        asyncio.run(off._final_pass({"type": "final_pass", "videos": ["viejo"]}))
        assert off.ws.sent[-1] == {"type": "final_queued", "count": 0, "skipped": 1, "off": why}


def test_guests_never_hear_about_it():
    s = Session.__new__(Session)
    s.access = Access(perms={"publica": "ver"})
    assert s.forward_bg({"type": "final_state", "videos": {"viejo": "queued"}}) is None


def test_a_failed_pass_waits_before_running_again_on_its_own(tmp_path, monkeypatch):
    """Una pasada que falla no se repite en cada apertura: espera FAIL_WAIT_S, y tras FAIL_MAX fallos queda para
    «Mejorar doblaje», que siempre la fuerza. Sin lugar en la gráfica no es un fallo: solo espera ROOM_WAIT_S."""
    import time

    trs = _trs(tmp_path)
    f = _fitter(tmp_path, trs)
    f.notify = lambda m: None
    calls = []
    monkeypatch.setattr(fit.diag, "exception", lambda where: calls.append(where))

    def boom(vid, cancelled=lambda: False):
        raise RuntimeError("falló")
    f.run = boom
    once = f._one  # lo que hace la cola de pasadas con cada video

    assert f.offer("viejo", auto=True)
    once("viejo")
    assert trs["viejo"].data["final_fail"]["n"] == 1 and calls == ["ajuste.video"]  # una línea en app.log
    assert not f.offer("viejo", auto=True)  # al abrirlo de nuevo: espera
    assert f.state("viejo") == "need"  # la biblioteca sigue ofreciendo «Mejorar doblaje»
    trs["viejo"].data["final_fail"]["t"] = time.time() - fit.FAIL_WAIT_S - 1  # pasó un día
    assert f.offer("viejo", auto=True)
    f._pending.clear()
    trs["viejo"].data["final_fail"]["n"] = fit.FAIL_MAX  # falló muchas veces: ya no se intenta sola
    assert not f.offer("viejo", auto=True)
    assert f.offer("viejo")  # «Mejorar doblaje» la fuerza

    def done(vid, cancelled=lambda: False):
        trs[vid].data["final_pass"] = fit.FINAL_PASS
    f.run = done
    once("viejo")
    assert "final_fail" not in trs["viejo"].data and not fit.needs_final(trs["viejo"])

    def busy(vid, cancelled=lambda: False):
        raise fit.NoRoom()
    f.run = busy
    assert f.offer("anterior", auto=True)
    once("anterior")
    assert "final_fail" not in trs["anterior"].data and trs["anterior"].data["final_room"]  # no cuenta como fallo
    assert not f.offer("anterior", auto=True)
    trs["anterior"].data["final_room"] = time.time() - fit.ROOM_WAIT_S - 1  # una hora después
    assert f.offer("anterior", auto=True)


def test_resume_skips_a_pass_that_failed_recently(tmp_path):
    import time

    trs = _trs(tmp_path)
    f = _fitter(tmp_path, trs)
    for v in ("viejo", "anterior"):
        trs[v].data["final_pending"] = 1
        trs[v].data.pop("final_pass", None)  # pendiente: request la quitó al anotarla
    trs["viejo"].data["final_fail"] = {"n": 1, "t": time.time()}
    for t in trs.values():
        t.save()
    f.resume()
    assert f.queued == ["anterior"]


def test_final_ready_with_a_fake_processor():
    from vt.app import final_ready, queue_ids

    class P:
        data = {"jobs": [{"id": "espera", "state": "en cola"}, {"id": "ahora", "state": "procesando"},
                         {"id": "listo", "state": "listo"}, {"id": "roto", "state": "error"}]}
        dub = {"espera": 1.0, "ahora": 1.0, "listo": 1.0, "roto": 1.0, "medio": 0.5, "suelto": 0.995}
        asked = []

        def progress(self, vid):
            self.asked.append(vid)
            return {"asr": 1.0, "dub": self.dub[vid]}

    p = P()
    assert queue_ids(p) == {"espera", "ahora"}
    assert not final_ready(p, "espera") and not final_ready(p, "ahora")  # la cola la pide al terminar
    assert not final_ready(p, "medio")  # doblado a medias
    assert final_ready(p, "listo") and final_ready(p, "roto") and final_ready(p, "suelto")
    p.asked.clear()
    busy = queue_ids(p)
    assert [final_ready(p, v, busy) for v in ("espera", "listo")] == [False, True]
    assert p.asked == ["listo"]  # con la cola calculada una vez, ni se mira el avance de lo que está en ella


def test_the_library_asks_the_queue_once(tmp_path):
    trs = _trs(tmp_path)
    f = _fitter(tmp_path, trs, ready=lambda vid, busy=None: vid not in (busy or set()))
    n = []
    f.queue_ids = lambda: n.append(1) or {"viejo"}
    busy = f.queue_ids()
    states = {v: f.state(v, busy) for v in trs}
    assert n == [1] and states == {"viejo": "", "hecho": "", "anterior": "need", "texto": "", "raro": "need"}
