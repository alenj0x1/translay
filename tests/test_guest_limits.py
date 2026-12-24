"""Lo que un invitado no puede hacer aunque lo pida a mano: tocar una biblioteca que solo ve, o dejar datos que rompen
la página de todos.

    python -m pytest tests/test_guest_limits.py
"""

import asyncio
import json
import re
import struct
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from functools import partial
from types import SimpleNamespace as NS

import numpy as np
import pytest

from vt import jsonio, session
from vt.api import make_guard
from vt.auth import Access
from vt.library import Library
from vt.session import Session
from vt.store import Store
from vt.streaming import Word
from vt.vaults import Vault, Vaults

VID, OWN, MINE = "vid00000001", "vid00000002", "CORREGIDA POR EL DUEÑO"


@pytest.fixture
def libs(tmp_path):
    """Dos bibliotecas: en A el invitado puede importar; en B, con un video corregido a mano, solo ver."""
    out = {}
    for k, vid in (("A", OWN), ("B", VID)):
        root = tmp_path / k
        v = NS(id=k, name=k, root=root, store=Store(root / "transcripts"), meta={}, glossary=None, prefix="",
               library=Library(root / "library.json"))
        v.public_library, v.people, v.info = lambda v=v: v.library.public(), lambda: [], lambda: {}
        v.taken = partial(Vault.taken, v)
        v.library.register(vid, title="x", media="m", duration=60)
        tr = v.store.open(vid, "x")
        tr.set_lang("en")
        tr.add_segment(0, 3.0, "Owner sentence.", "auto", "opus")
        tr.set_translation(1, MINE, "manual")
        tr.add_covered(0, 3)
        tr.save()
        out[k] = v
    return out


def talk(libs, perms, msgs, news=()):
    """Una conexión de invitado sobre la biblioteca A que manda `msgs`; devuelve lo que recibió."""
    def of(vid):
        return next((v for v in libs.values() if vid in v.library.data["videos"]), None)
    vaults = NS(last="A", main=libs["A"], get=libs.get, all=lambda: list(libs.values()), of=of, public=lambda: [],
                library=NS(position=lambda vid, t: of(vid).library.position(vid, t)), set_last=lambda i: None,
                holding=lambda tr: next((v for v in libs.values() if v.store.root == tr.path.parent), None))
    out, msgs = [], list(msgs)

    class WS:
        request = NS(query={"lib": "A"})

        async def recv(self):
            await asyncio.sleep(0.01)
            return msgs.pop(0) if msgs else None

        async def send_json(self, m):
            out.append(m)
    asr = NS(transcribe=lambda a, p, lang: [Word(0.1, 1.0, " Attacker", .99), Word(1.0, 2.0, " words", .99),
                                            Word(2.0, 2.8, " here.", .99)], detect=lambda a: ("en", .99))
    tx = NS(name_for=lambda lang: "opus", ready=lambda lang: True, prepare=lambda lang: None,
            translate=lambda x, glossary=None, src="en": "TEXTO DEL INVITADO",
            translate_many=lambda x, glossary=None, src="en": ["t"] * len(x))
    s = Session(WS(), asr, ThreadPoolExecutor(1), libs["B"].store, tx, {}, vaults=vaults,
                res=NS(run=lambda p, f, *a: f(*a), touch=lambda: None, state="x"), access=Access(perms=perms))
    asyncio.run(asyncio.wait_for(s.run(), 20))
    return [s.forward_bg(n) for n in news] if news else out


def audio(t=0.0):
    pcm = np.random.default_rng(0).normal(0, .2, 16000 * 3) * 32767
    return struct.pack("<d", t) + pcm.clip(-32767, 32767).astype("<i2").tobytes()


def saved(v, vid):
    return [(s["text"], s["translation"]) for s in json.loads((v.store.root / f"{vid}.json").read_text("utf-8"))["segments"]]


def test_live_audio_needs_import_in_the_library_of_the_video(libs):
    talk(libs, {"A": "importar", "B": "ver"}, [json.dumps({"type": "open", "id": VID}), audio(), json.dumps({"type": "end"})])
    assert saved(libs["B"], VID) == [("Owner sentence.", MINE)]


def test_live_audio_never_replaces_a_correction(libs):
    talk(libs, {"A": "importar"}, [json.dumps({"type": "open", "id": OWN}), audio(), json.dumps({"type": "end"}),
                                    audio(20.0), json.dumps({"type": "end"})])
    got = saved(libs["A"], OWN)
    assert got[0] == ("Owner sentence.", MINE)
    assert len(got) == 2  # y lo que sí puede agregar, en otro momento del video, entra


@pytest.mark.parametrize("m", [{"type": "video_lang", "lang": "fr"}, {"type": "summarize"}, {"type": "watch", "t": 0},
                               {"type": "agent_ask", "q": "hola"}, {"type": "agent_clear"}, {"type": "agent_dictate"}])
def test_the_permission_looks_at_the_video_the_action_uses(libs, m):
    for decoy in (OWN, "q-123"):  # un video suyo en «id», o el id de una pregunta
        out = talk(libs, {"A": "importar", "B": "ver"}, [json.dumps({**m, "id": decoy, "video": VID})])
        assert [x["what"] for x in out if x["type"] == "denied"] == [m["type"]]
    assert saved(libs["B"], VID) == [("Owner sentence.", MINE)]


@pytest.mark.parametrize("t", ['"nan"', "NaN", "1e999", "-1e999", '"x"', "null", "[]"])
def test_an_impossible_position_is_ignored(libs, t):
    libs["B"].library.position(VID, 12)
    talk(libs, {"B": "ver"}, [json.dumps({"type": "open", "id": VID}), '{"type": "pos", "t": %s}' % t])
    assert libs["B"].library.data["videos"][VID]["position"] == 12


def test_audio_at_an_impossible_time_does_not_end_the_session(libs):
    out = talk(libs, {"A": "importar"}, [json.dumps({"type": "open", "id": OWN}), audio(float("nan")), audio(float("inf")),
                                         json.dumps({"type": "vault_open", "id": "B"})])
    assert out[-1]["type"] == "denied"  # siguió atendiendo


def test_a_position_stays_inside_the_video(libs):
    lib = libs["B"].library
    lib.position(VID, 500)
    assert lib.data["videos"][VID]["position"] == 60
    lib.position(VID, -3)
    assert lib.data["videos"][VID]["position"] == 0


def test_a_library_already_broken_opens_again(tmp_path):
    f = tmp_path / "library.json"
    f.write_text('{"videos": {"vid00000001": {"id": "vid00000001", "position": NaN}}, "collections": []}', encoding="utf-8")
    assert Library(f).data["videos"]["vid00000001"]["position"] == 0


def test_no_message_or_file_carries_a_nan(tmp_path):
    data = {"a": float("nan"), "b": [1.5, float("inf")], "c": {"d": (float("-inf"), "ñ")}}
    want = {"a": None, "b": [1.5, None], "c": {"d": [None, "ñ"]}}

    def strict(text):
        return json.loads(text, parse_constant=lambda c: pytest.fail(c))
    assert strict(jsonio.encode(data)) == want
    jsonio.write_json(tmp_path / "x.json", data)
    assert strict((tmp_path / "x.json").read_text("utf-8")) == want


def test_a_name_in_a_data_file_cannot_leave_its_folder(tmp_path):
    root = tmp_path / "audio"
    (root / "v").mkdir(parents=True)
    assert jsonio.inside(root, "v/1.es.wav") == (root / "v" / "1.es.wav").resolve()
    for bad in ("../x.txt", "v/../../x.txt", str(tmp_path / "x.txt"), "", ".", None, 3, "a\0b"):
        assert jsonio.inside(root, bad) is None


def test_old_takes_only_delete_inside_the_library(tmp_path):
    outside, take = tmp_path / "fuera.txt", tmp_path / "lib" / "audio" / "v" / "1.t1.wav"
    take.parent.mkdir(parents=True)
    outside.write_text("x")
    take.write_text("x")
    s = Session.__new__(Session)
    s._vault_of = lambda vid: NS(root=tmp_path / "lib")
    s._drop_takes(NS(data={"id": "v"}), {"takes": [{"file": str(outside)}, {"file": "../../fuera.txt"}, {"file": "v/1.t1.wav"}]})
    assert outside.exists() and not take.exists()


# ---- la acción usa la misma biblioteca que se revisó
YT, NEW = "yt_AAAAAAAAAAA", "yt_BBBBBBBBBBB"


def _youtube(libs, calls):
    def playlist(url, sess):
        time.sleep(0.1)  # YouTube tarda: mientras tanto la pestaña abre otra biblioteca
        return {"id": "PL1", "title": "Lista", "url": url, "entries": [
            {"id": v[3:], "title": "t", "duration": 9, "channel": "c", "thumb": ""} for v in (YT, NEW)]}
    for k, v in libs.items():
        v.youtube = NS(playlist=playlist, fetch=lambda url, *a, k=k: calls.append((k, url)) or
                       {"id": YT[3:], "title": "Título ajeno", "video": "/v.mp4", "audio": "", "duration": 9})
        v.url = lambda x: x
    libs["B"].library.register(YT, title="Título ajeno", source="youtube")


@pytest.mark.parametrize("m", [{"type": "playlist", "url": "https://youtube.com/playlist?list=PLabcdefghijk123", "lang": "pt"},
                               {"type": "yt_batch", "urls": ["https://youtube.com/playlist?list=PLabcdefghijk123"], "lang": "pt"}])
def test_a_playlist_stays_in_the_library_it_was_asked_in(libs, m):
    _youtube(libs, [])
    before = json.dumps(libs["B"].library.data)
    talk(libs, {"A": "importar", "B": "ver"}, [json.dumps(m), json.dumps({"type": "vault_open", "id": "B"}), *["{}"] * 30])
    assert json.dumps(libs["B"].library.data) == before
    assert NEW in libs["A"].library.data["videos"] and YT not in libs["A"].library.data["videos"]


def test_a_link_already_in_a_library_without_permission_is_not_downloaded(libs):
    calls = []
    _youtube(libs, calls)
    before = json.dumps(libs["B"].library.data)
    for perms in ({"A": "importar"}, {"A": "importar", "B": "ver"}):
        out = talk(libs, perms, [json.dumps({"type": "youtube", "url": "https://youtu.be/" + YT[3:]}), *["{}"] * 10])
        assert "yt_error" in [x["type"] for x in out] and "Título ajeno" not in json.dumps(out, ensure_ascii=False)
    assert not calls and json.dumps(libs["B"].library.data) == before


def test_a_guest_does_not_learn_the_name_of_another_library(libs):
    _youtube(libs, [])
    libs["B"].name = "Secreta"
    out = talk(libs, {"A": "importar"}, [json.dumps({"type": "yt_batch", "urls": ["https://youtu.be/" + YT[3:]]}), *["{}"] * 5])
    assert "Secreta" not in json.dumps(out) and next(x for x in out if x["type"] == "batch_added")["elsewhere"]


@pytest.mark.parametrize("t", ["comment_add", "comment_zzz", "inventado", "power_info", "lib_rename"])
def test_an_unknown_message_is_denied_to_a_guest(libs, t):
    out = talk(libs, {"A": "importar"}, [json.dumps({"type": t, "video": "junk000000", "seg": 1, "text": "x"})])
    assert [x["what"] for x in out if x["type"] == "denied"] == [t]
    assert not (libs["A"].store.root / "junk000000.json").exists()


def test_every_message_of_the_page_is_classified():
    """La página no manda nada que el servidor no conozca: un tipo nuevo se agrega a su lista (vt/session.py)."""
    js = "\n".join(p.read_text("utf-8") for p in (Path(__file__).parents[1] / "web" / "js").glob("*.js"))
    sent = set(re.findall(r'(?:send\(|stringify\()\{ type: "([a-z_]+)"', js))
    known = session.OWNER_ONLY | session.IMPORT_ONLY | session.GUEST_OK | {"server_restart"}
    assert len(sent) > 60
    assert not {t for t in sent if t not in known and not t.startswith((*session.OWNER_PREFIXES, "vault_"))}
    assert not session.GUEST_OK & (session.OWNER_ONLY | session.IMPORT_ONLY)


def test_news_about_a_library_a_guest_cannot_see_do_not_reach_them(libs):
    job = {"id": VID, "lib": "B"}
    news = [{"type": "video_description", "video": VID, "text": "privado"}, {"type": "deleted", "videos": [VID], "vault": "B"},
            {"type": "target", "lang": "pt", "videos": [VID, OWN]}, {"type": "cookies"}, {"type": "algo_nuevo"},
            {"type": "queue", "jobs": [job], "done": [job, {"id": "x", "lib": ""}], "current": VID}]
    got = talk(libs, {"A": "importar"}, [], news)
    assert got == [None, None, {"type": "target", "lang": "pt", "videos": [OWN]}, None, None,
                   {"type": "queue", "jobs": [], "done": [], "current": None}]
    assert talk(libs, {"B": "ver"}, [], news)[0] == news[0]


def test_opening_a_video_does_not_rename_it(libs):
    talk(libs, {"A": "importar"}, [json.dumps({"type": "lib_register", "id": OWN, "title": "OTRO", "duration": 60})])
    assert libs["A"].library.data["videos"][OWN]["title"] == "x"


# ---- subidas
class _Libs:
    def __init__(self, libs):
        self.libs, self.main = libs, libs["A"]

    def of(self, vid):
        return next((v for v in self.libs.values() if vid in v.library.data["videos"]), None)

    def get(self, i):
        return self.libs.get(i)

    home, holding = Vaults.home, Vaults.holding

    def all(self):
        return list(self.libs.values())


@pytest.mark.parametrize("perms, method, path, ok", [
    ({"A": "importar"}, "upload", "nuevo0000001", True),
    ({"A": "importar"}, "capture", "cap_nuevo0001/end", True),
    ({"A": "importar"}, "upload", VID, False),            # de B
    ({"A": "importar"}, "upload", "/" + VID, False),      # con una barra de más se hablaba de otro video
    ({"A": "importar"}, "upload", VID + "/", False),
    ({"A": "importar"}, "thumb", "/" + VID, False),
    ({"A": "importar"}, "capture", "/cap_nuevo0001/end", False),
    ({"A": "importar"}, "upload", "", False),
    ({"A": "importar"}, "upload", OWN, False),            # ya tiene su archivo: reemplazarlo es borrarlo
    ({"A": "ver"}, "upload", "nuevo0000001", False)])
def test_uploads_only_reach_what_the_guest_may_change(libs, perms, method, path, ok):
    guard = make_guard(NS(access=lambda r: Access(perms=perms)), _Libs(libs))
    assert (guard(NS(path=f"/api/{method}/{path}", query={"lib": "A"}, headers={})) is None) is ok


def test_the_owner_can_replace_a_file(libs):
    guard = make_guard(NS(access=lambda r: Access(owner=True)), _Libs(libs))
    assert guard(NS(path=f"/api/upload/{OWN}", query={}, headers={})) is None


def test_the_upload_and_its_permission_use_the_same_library(libs):
    vaults = _Libs(libs)
    assert vaults.home(OWN, "B").id == "A" and vaults.home("nuevo0000001", "B").id == "B" and vaults.home("nuevo0000001").id == "A"


def test_a_video_opens_in_the_library_that_was_checked(libs, monkeypatch):
    """Abrir espera su turno: mientras tanto la pestaña pasa a otra biblioteca, donde solo puede ver."""
    real = Session._run

    async def slow(self, fn):
        await asyncio.sleep(0.2)
        return await real(self, fn)
    async def quiet(self):
        pass
    monkeypatch.setattr(Session, "_run", slow)
    monkeypatch.setattr(Session, "_send_vault_state", quiet)
    new, o = "yt_ZZZZZZZZZZZ", json.dumps
    talk(libs, {"A": "importar", "B": "ver"}, [
        o({"type": "open", "id": OWN}), audio(20.0), o({"type": "end"}), o({"type": "open", "id": new}),
        o({"type": "vault_open", "id": "B"}), *['{"type": "unwatch"}'] * 40, audio(), o({"type": "end"})])
    assert not (libs["B"].store.root / f"{new}.json").exists() and new not in libs["B"].store._cache
    assert new in libs["A"].store._cache


def test_an_id_that_only_changes_in_case_is_another_video(libs):
    other = "yt_abcdefghijK"
    libs["A"].library.register(other.lower(), title="x", media="m")
    out = talk(libs, {"A": "importar"}, [json.dumps({"type": "open", "id": other}), audio(), json.dumps({"type": "end"}),
                                         json.dumps({"type": "lib_register", "id": other, "title": "y"})])
    assert "open" in [x.get("what") for x in out] and other not in libs["A"].library.data["videos"]
    assert other not in libs["A"].store._cache
