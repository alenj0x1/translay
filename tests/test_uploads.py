"""Subidas por HTTP (vt/uploads.py) con el servidor, el guardián y las bibliotecas de verdad, sobre carpetas de prueba: lo
que se autoriza al empezar es donde se escribe al terminar.

    python -m pytest tests/test_uploads.py
"""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from vt.api import make_guard
from vt.auth import Access
from vt.httpws import AppServer
from vt.uploads import Uploads
from vt.vaults import Vaults

VID, CAP = "vid00000001", "cap_abcdefgh1"


class World:
    def __init__(self, tmp_path):
        self.vaults = Vaults(tmp_path / "data")
        self.a, self.b = self.vaults.main, self.vaults.create("B", str(tmp_path / "B"))
        self.up = Uploads(self.vaults, NS(values={}), lambda m: None)

        async def convert(d, part, meta, st, cid, opts, register, auto=False):  # sin ffmpeg: lo recibido es el video
            out = d.parent / f"{cid}.mp4"
            out.write_bytes(part.read_bytes())
            register(out, None, 5.0)
            meta.write_text(json.dumps({**{k: v for k, v in st.items() if k != "grew"}, "done": out.name}), "utf-8")
            return 200, out.name
        self.up.captures._convert = convert

    def own(self, vault, vid=VID, data=b"OWNER"):
        (vault.root / "library").mkdir(exist_ok=True)
        (vault.root / "library" / f"{vid}.mp4").write_bytes(data)
        vault.library.register(vid, title="del dueño", media=f"/media/lib/{vid}.mp4", duration=60)

    def put(self, target, body, meanwhile=None, **access):
        """El código de la respuesta. meanwhile: lo que pasa cuando la subida va por la mitad."""
        server = AppServer({"/": Path(__file__).parents[1] / "web"}, {}, self.up.routes(),
                           guard=make_guard(NS(access=lambda r: Access(**access)), self.vaults))

        async def go():
            reader, out = asyncio.StreamReader(), bytearray()
            half = len(body) // 2 if meanwhile else len(body)
            reader.feed_data(f"PUT {target} HTTP/1.1\r\nHost: x\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body[:half])

            async def drain():
                pass
            task = asyncio.create_task(server._handle(reader, NS(
                write=out.extend, close=lambda: None, drain=drain, get_extra_info=lambda k: ("9.9.9.9", 1))))
            await asyncio.sleep(0.02)
            if meanwhile:
                meanwhile()
                reader.feed_data(body[half:])
            reader.feed_eof()
            await task
            return int(bytes(out).split(b" ")[1])
        return asyncio.run(go())

    def file(self, vault, name=f"{VID}.mp4"):
        f = vault.root / "library" / name
        return f.read_bytes() if f.exists() else None


@pytest.fixture
def w(tmp_path):
    return World(tmp_path)


def guest(*vaults):
    return {"perms": {v.id: "importar" for v in vaults}}


def test_a_guest_adds_a_video(w):
    w.a.library.register(VID, title="nuevo")
    assert w.put(f"/api/upload/{VID}?name=x.mp4", b"VIDEO", **guest(w.a)) == 200
    assert w.file(w.a) == b"VIDEO" and w.a.library.data["videos"][VID]["media"] == f"/media/lib/{VID}.mp4"
    assert w.put(f"/api/thumb/{VID}", b"\xff\xd8x", **guest(w.a)) == 200
    assert not list((w.a.root / "library").glob("*.part"))


@pytest.mark.parametrize("path, code", [(VID, 403), ("/" + VID, 400), (VID.upper(), 400), (VID + "/", 400)])
@pytest.mark.parametrize("name", ["x.mp4", "x.webm"])
def test_a_guest_does_not_replace_a_video(w, path, code, name):
    for vault, perms in ((w.a, guest(w.a)), (w.b, guest(w.a, w.b)), (w.b, guest(w.a))):
        w.own(vault)
        got = w.put(f"/api/upload/{path}?name={name}&lib={vault.id}", b"GUEST", **perms)
        assert got == code and w.file(vault) == b"OWNER" and not w.file(vault, f"{VID}.webm")
        vault.library.remove_many([VID])
        (vault.root / "library" / f"{VID}.mp4").unlink()


def test_the_owner_replaces_a_video(w):
    w.own(w.a)
    assert w.put(f"/api/upload/{VID}?name=x.mp4", b"NUEVO", owner=True) == 200 and w.file(w.a) == b"NUEVO"


def test_a_file_left_in_the_folder_also_counts(w):
    w.own(w.a)
    w.a.library.remove_many([VID])
    assert w.put(f"/api/upload/{VID}?name=x.mp4", b"GUEST", **guest(w.a)) == 403 and w.file(w.a) == b"OWNER"


@pytest.mark.parametrize("where", ["a", "b"])
def test_what_changed_while_it_arrived_counts(w, where):
    """El dueño agrega ese video, aquí o en otra biblioteca, mientras la subida del invitado sigue llegando."""
    vault = getattr(w, where)
    assert w.put(f"/api/upload/{VID}?name=x.webm", b"GUESTGUEST", lambda: w.own(vault), **guest(w.a)) == 409
    assert w.file(vault) == b"OWNER" and vault.library.data["videos"][VID]["media"] == f"/media/lib/{VID}.mp4"
    assert not list(w.a.root.glob("library/*.part")) and not w.file(w.a, f"{VID}.webm")


def test_a_file_that_arrives_before_the_page_says_so(w):
    assert w.put(f"/api/upload/{VID}?name=Mi%20charla.mp4", b"VIDEO", **guest(w.a)) == 200
    v = w.a.library.data["videos"][VID]
    assert (v["title"], v["media"]) == ("Mi charla", f"/media/lib/{VID}.mp4")


def test_a_video_deleted_while_it_arrives_does_not_come_back(w):
    w.a.library.register(VID, title="x")
    assert w.put(f"/api/upload/{VID}?name=x.mp4", b"VIDEO", lambda: w.a.library.remove_many([VID]), owner=True) == 409
    assert VID not in w.a.library.data["videos"] and not w.file(w.a)


def record(w, *parts, who, **q):
    codes = [w.put(f"/api/capture/{CAP}/{n}", p, **who) for n, p in enumerate(parts)]
    return codes + [w.put(f"/api/capture/{CAP}/end?parts={len(parts)}&title=T", b"", **who)]


def test_a_recording_of_a_guest(w):
    assert record(w, b"uno", b"dos", who=guest(w.a)) == [200, 200, 200]
    assert w.file(w.a, f"{CAP}.mp4") == b"unodos" and w.a.library.data["videos"][CAP]["title"] == "T"
    assert record(w, b"uno", b"dos", who=guest(w.a)) == [200, 200, 200]  # la página la confirma otra vez
    assert w.file(w.a, f"{CAP}.mp4") == b"unodos"


@pytest.mark.parametrize("keep_state", [True, False])
def test_a_recording_moved_to_another_library_is_not_started_again(w, keep_state):
    assert record(w, b"del dueno", who={"owner": True}) == [200, 200]
    assert w.vaults.move([CAP], w.b.id) == (1, 0)
    if not keep_state:  # mudada con una versión anterior, que dejaba su estado atrás
        (w.b.root / "library" / "captures" / f"{CAP}.json").unlink()
    assert record(w, b"INVITADO", who=guest(w.a, w.b)) == [403, 403]
    assert w.file(w.b, f"{CAP}.mp4") == b"del dueno" and w.b.library.data["videos"][CAP]["title"] == "T"


def test_a_guest_does_not_add_to_a_recording_of_the_owner(w):
    assert w.put(f"/api/capture/{CAP}/0", b"del dueno", owner=True) == 200
    assert w.put(f"/api/capture/{CAP}/1", b"INVITADO", **guest(w.a)) == 403
    assert w.put(f"/api/capture/{CAP}/end?parts=1", b"", **guest(w.a)) == 403


def test_an_old_recording_without_an_author_is_the_owners(w):
    assert record(w, b"del dueno", who={"owner": True}) == [200, 200]
    f = w.a.root / "library" / "captures" / f"{CAP}.json"
    f.write_text(json.dumps({"next": 1, "bytes": 9, "done": f"{CAP}.mp4"}), "utf-8")  # como lo guardaba 1.18.5
    assert w.put(f"/api/capture/{CAP}/1", b"INVITADO", **guest(w.a)) == 403
    assert w.put(f"/api/capture/{CAP}/1", b"sigue", owner=True) == 200


def test_a_recording_being_built_is_not_moved(w):
    assert record(w, b"uno", who={"owner": True}) == [200, 200]
    w.up.captures._finishing[CAP] = object()
    assert w.vaults.move([CAP], w.b.id) == (0, 1)
    w.up.captures._finishing.clear()
    assert w.vaults.move([CAP], w.b.id) == (1, 0)


def test_a_part_that_arrives_after_the_move_is_refused(w):
    assert record(w, b"uno", who=guest(w.a)) == [200, 200]
    assert w.put(f"/api/capture/{CAP}/1", b"dosdos", lambda: w.vaults.move([CAP], w.b.id), **guest(w.a)) == 403
    assert w.file(w.b, f"{CAP}.mp4") == b"uno" and not (w.a.root / "library" / "captures" / f"{CAP}.json").exists()
