"""Rutas que vienen de fuera (una dirección web, o la carpeta de una biblioteca hecha por otra persona): nunca salen de su
carpeta, y Windows ni siquiera llega a preguntar por una carpeta de red (con solo preguntar ya se conecta a ella).

    python -m pytest tests/test_foreign_paths.py
"""

import asyncio
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace as NS
from urllib.parse import quote

import pytest

from vt import clean, jsonio, langs
from vt.auth import Auth
from vt.httpws import AppServer
from vt.library import Library
from vt.processor import Processor
from vt.store import Store
from vt.trash import Trash
from vt.vaults import Vaults

TID = "20200101-000000-abcdef"
BAD = ["\\\\equipo\\carpeta\\x.png", "//equipo/carpeta/x.png", "C:\\x.png", "C:/x.png", "a/../../x.png", "..", "a\\..\\x", "x\0.png",
       "x.png:oculto", "", None, 3]


@pytest.fixture
def asked(monkeypatch):
    """Todo lo que se le pregunta al sistema por su ruta."""
    seen, real = [], Path.resolve
    monkeypatch.setattr(Path, "resolve", lambda self, *a, **k: (seen.append(str(self)), real(self, *a, **k))[1])
    return seen


@pytest.mark.parametrize("name", BAD)
def test_a_path_that_leaves_its_folder_is_refused_without_touching_the_disk(tmp_path, asked, name):
    assert not jsonio.plain(name) and jsonio.inside(tmp_path, name) is None and asked == []


def test_a_normal_path_is_accepted(tmp_path):
    for name in ("x.png", "vid/12.wav", "Año nuevo (1).mp4", "a..b.png"):
        assert jsonio.inside(tmp_path, name) == (tmp_path / name).resolve()


@pytest.mark.parametrize("rel", ["\\\\equipo\\carpeta\\x.png", "//equipo/carpeta/x.png", "C:/Windows/win.ini", "../secreto.txt"])
def test_a_web_address_never_reaches_a_network_folder(tmp_path, asked, rel):
    (tmp_path / "web").mkdir()
    (tmp_path / "secreto.txt").write_text("x")
    vault = Vaults(tmp_path / "data").create("B", str(tmp_path / "B"))
    server = AppServer({"/": tmp_path / "web"}, {})
    asked.clear()

    async def get(path):
        reader, out = asyncio.StreamReader(), bytearray()
        reader.feed_data(f"GET {path} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        reader.feed_eof()

        async def drain():
            pass
        await server._handle(reader, NS(write=out.extend, close=lambda: None, drain=drain,
                                        get_extra_info=lambda k: ("9.9.9.9", 1)))
        return int(bytes(out).split(b" ")[1])
    assert asyncio.run(get("/" + quote(rel, safe=""))) == 404
    assert vault.file("/media/lib/" + rel) is None
    assert not [p for p in asked if p.replace("/", "\\").startswith("\\\\") or "secreto" in p or "win.ini" in p]


def test_the_queue_does_not_open_a_file_outside(tmp_path, asked):
    p = Processor.__new__(Processor)
    p.root, p.vaults = tmp_path, None
    p.library = NS(data={"videos": {"v": {"media": "/media/lib/\\\\equipo\\carpeta\\x.mp4"}}})
    with pytest.raises(FileNotFoundError):
        p._media("v")
    assert p.video_file("v") is None and not [x for x in asked if "equipo" in x]


def test_a_video_id_is_never_a_path(tmp_path):
    f = tmp_path / "library.json"
    f.write_text(json.dumps({"videos": {"../../fuera": {"title": "x"}, "\\\\equipo\\x": {}, "vid00000001": {"title": "y"}}}))
    assert list(Library(f).data["videos"]) == ["vid00000001"]


# ---------------------------------------------------------------- los datos de una biblioteca ajena
VID = "vid00000001"
NESTED = pytest.param("[" * 200000, id="anidado")


def written(tmp_path, data):
    """La transcripción que dejó otra persona, abierta por la app."""
    d = tmp_path / "gift" / "transcripts"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{VID}.json").write_text(json.dumps(data), "utf-8")
    return Store(d).open(VID)


SENTENCE = {"start": 0, "end": 1, "text": "Hi."}


def test_what_a_transcript_says_never_names_a_file(tmp_path):
    t = written(tmp_path, {"id": "\\\\equipo\\carpeta", "lang": "x/../../notas", "target": "../x", "next_id": "../9", "mode": 3,
                           "segments": [{**SENTENCE, "id": 4}, {**SENTENCE, "id": "../../foto"}, {**SENTENCE, "id": 4},
                                        {**SENTENCE, "speaker": "../x", "id": 2}, "x", {"id": 1, "text": "sin tiempo"}],
                           "covered": [[0, 1], ["a", 2], 5], "comments": {"4": ["x", {"text": "nota"}], "2": 3}})
    assert t.data["id"] == VID and "lang" not in t.data and t.target == langs.target()
    assert [s["id"] for s in t.segments] == [4, 5, 6, 2] and "speaker" not in t.segments[3]
    assert t.covered == [[0, 1]] and t.data["comments"] == {"4": [{"text": "nota"}]}
    seg, _ = t.add_segment(5, 6, "New.", "Nueva.", "opus")
    assert seg["id"] == 7


def test_a_transcript_of_the_app_opens_the_same(tmp_path):
    s = Store(tmp_path / "transcripts")
    t = s.open(VID, "Mi charla")
    t.set_lang("en")
    seg, _ = t.add_segment(0, 3, "Hello.", "Hola.", "opus", )
    t.add_comment(seg["id"], "nota")
    t.save()
    before = json.loads(t.path.read_text("utf-8"))
    assert clean.transcript(before, VID) == before


@pytest.mark.parametrize("text", [NESTED, "[]", "3", '{"segments": 5, "covered": "x"}'])
def test_a_strange_transcript_still_opens(tmp_path, text):
    d = tmp_path / "transcripts"
    d.mkdir()
    (d / f"{VID}.json").write_text(text, "utf-8")
    assert Store(d).open(VID).segments == []


def gift(tmp_path, videos=None, colls=None, **meta):
    root = tmp_path / "gift"
    root.mkdir(exist_ok=True)
    (root / "library.json").write_text(json.dumps({"videos": videos or {}, "collections": colls or []}), "utf-8")
    if meta:
        (root / "vault.json").write_text(json.dumps(meta), "utf-8")
    return root


ODD = {"title": 3, "channel": 5, "added": None, "duration": [], "media": 7, "audio": "//equipo/x.m4a", "thumb": "https://otro.sitio/x.png",
       "categories": "x", "url": "file:///C:/x", "lang": "../x", "position": "x"}


def test_a_library_with_strange_data_opens_and_can_be_listed(tmp_path):
    good = {"id": VID, "title": "Charla", "media": "/media/lib/x.mp4", "thumb": f"/media/lib/{VID}.jpg", "added": 5, "duration": 3.5}
    root = gift(tmp_path, {VID: good, "vid00000002": ODD, "vid00000003": 4}, [
        {"id": "a", "name": "A"}, 3, {"id": "b", "name": "B", "kind": "playlist", "url": "javascript:alert(1)", "items": [VID, 4]},
        {"id": "c", "name": "C", "url": "https://www.youtube.com/playlist?list=x", "items": []}], name=None, color="red;x", prefs=[])
    vs = Vaults(tmp_path / "data")
    v = vs.open_folder(str(root))
    assert v.library.data["videos"] == {VID: good, "vid00000002": {"position": 0}}
    lists = {c["id"]: c for c in v.public_library()["collections"]}
    assert lists["b"]["items"] == [VID] and "url" not in lists["b"] and lists["c"]["url"].startswith("https://www.youtube.com/")
    assert v.name == "gift" and vs.public()[1]["color"].startswith("#")


def test_a_downloaded_video_with_a_path_as_id_is_not_added(tmp_path):
    (tmp_path / "a.json").write_text(json.dumps({"id": "x\\..\\..\\fuera", "title": "x"}), "utf-8")
    (tmp_path / "b.json").write_text(json.dumps({"id": "AAAAAAAAAAA", "title": "x", "video": "/media/yt/AAAAAAAAAAA.mp4"}), "utf-8")
    lib = Library(tmp_path / "x" / "library.json") if (tmp_path / "x").mkdir() is None else None
    lib.import_youtube(tmp_path)
    assert {k: v["media"] for k, v in lib.data["videos"].items()} == {"yt_AAAAAAAAAAA": "/media/yt/AAAAAAAAAAA.mp4"}


@pytest.mark.parametrize("file, text", [*[pytest.param(f, "[" * 200000, id=f) for f in ("library.json", "glossary.json", "vault.json")],
                                        ("library.json", '{"videos": {"vid00000001": 5}}'),
                                        ("library.json", '{"videos": {"vid00000001": {"thumb": 5}}}')])
def test_a_library_that_breaks_later_does_not_stop_the_app(tmp_path, file, text):
    root = gift(tmp_path, name="B")
    Vaults(tmp_path / "data").open_folder(str(root))
    (root / file).write_text(text, "utf-8")
    assert Vaults(tmp_path / "data").main


def test_a_person_with_a_path_as_id_keeps_its_place(tmp_path):
    v = Vaults(tmp_path / "data").open_folder(str(gift(tmp_path)))
    (v.root / "people").mkdir()
    (v.root / "people" / "people.json").write_text(json.dumps([{"id": "../../foto", "name": "Ana", "file": "a.wav"}, 3]), "utf-8")
    (p,) = v.people()
    assert v.people() == [p] and jsonio.plain(p["id"]) and "/" not in p["id"]
    wav = tmp_path / "x.wav"
    wav.write_bytes(b"x")
    v.save_person("Ana", wav, "", pid=p["id"])
    assert len(v.people()) == 1 and not list(tmp_path.glob("foto*"))


# ---------------------------------------------------------------- quién entra
class Req:
    headers, cookies, peer = {}, {}, "9.9.9.9"


def visitor(vs, tmp_path):
    return Auth(tmp_path / "data" / "auth.json", vs).access(Req()).perms


def test_a_folder_does_not_decide_who_can_enter(tmp_path):
    root = gift(tmp_path, id="familia", access={"mode": "publica", "perm": "importar"})
    vs = Vaults(tmp_path / "data")
    v = vs.open_folder(str(root))
    assert visitor(vs, tmp_path) == {}
    Auth(tmp_path / "data" / "auth.json", vs).set_vault_access(v.id, "publica", "ver")  # lo decide el dueño
    vs = Vaults(tmp_path / "data")
    assert visitor(vs, tmp_path) == {v.id: "ver"}
    meta = json.loads((root / "vault.json").read_text("utf-8"))
    assert "access" not in meta
    meta["access"] = {"mode": "publica", "perm": "importar"}  # quien pueda escribir en la carpeta no lo cambia
    (root / "vault.json").write_text(json.dumps(meta), "utf-8")
    assert visitor(Vaults(tmp_path / "data"), tmp_path) == {v.id: "ver"}


def test_two_computers_share_a_folder_and_each_decides_its_access(tmp_path):
    root = gift(tmp_path, name="Compartida")
    a, b = Vaults(tmp_path / "a"), Vaults(tmp_path / "b")
    v = a.open_folder(str(root))
    Auth(tmp_path / "a" / "auth.json", a).set_vault_access(v.id, "publica", "importar")
    w = b.open_folder(str(root))
    b.update(w.id, name="Otro nombre")
    assert w.meta["access"]["mode"] == "privada"
    assert Vaults(tmp_path / "a").get(v.id).meta["access"]["mode"] == "publica"
    assert Vaults(tmp_path / "b").get(w.id).meta["access"]["mode"] == "privada"


def test_a_library_whose_disk_is_away_keeps_its_place_and_its_access(tmp_path):
    root = gift(tmp_path, id="fotos")
    vs = Vaults(tmp_path / "data")
    v = vs.open_folder(str(root))
    Auth(tmp_path / "data" / "auth.json", vs).set_vault_access(v.id, "publica", "ver")
    root.rename(tmp_path / "lejos")
    (tmp_path / "gift").write_text("")  # su lugar no se puede abrir
    vs = Vaults(tmp_path / "data")
    assert vs.get("fotos") is None
    other = tmp_path / "otra"
    other.mkdir()
    (other / "library.json").write_text('{"videos": {}}')
    (other / "vault.json").write_text('{"id": "fotos"}')
    assert vs.open_folder(str(other)).id == "fotos-2"  # no le quita el lugar
    (tmp_path / "gift").unlink()
    (tmp_path / "lejos").rename(root)
    assert vs.open_folder(str(root)).id == "fotos" and visitor(vs, tmp_path) == {"fotos": "ver"}
    vs = Vaults(tmp_path / "data")
    assert {x.id for x in vs.all()} == {"principal", "fotos", "fotos-2"}


def test_a_removed_library_does_not_come_back(tmp_path):
    root = gift(tmp_path, id="fotos")
    vs = Vaults(tmp_path / "data")
    Auth(tmp_path / "data" / "auth.json", vs).set_vault_access(vs.open_folder(str(root)).id, "publica", "importar")
    root.rename(tmp_path / "lejos")
    (tmp_path / "gift").write_text("")
    vs = Vaults(tmp_path / "data")
    (tmp_path / "gift").unlink()
    (tmp_path / "lejos").rename(root)
    vs.remove(vs.open_folder(str(root)).id)  # su disco volvió, se abrió a mano y se quitó
    vs = Vaults(tmp_path / "data")
    assert [v.id for v in vs.all()] == ["principal"] and visitor(vs, tmp_path) == {}
    other = tmp_path / "otra"
    other.mkdir()
    (other / "library.json").write_text('{"videos": {}}')
    (other / "vault.json").write_text('{"id": "fotos"}')
    assert vs.open_folder(str(other)).id == "fotos-2"  # una clave de API de «fotos» no la abre
    back = vs.open_folder(str(root))
    assert back.id == "fotos" and back.meta["access"]["mode"] == "privada"


def test_a_new_library_does_not_inherit_the_id_of_a_removed_one(tmp_path):
    vs = Vaults(tmp_path / "data")
    a = vs.create("Fotos")
    auth = Auth(tmp_path / "data" / "auth.json", vs)
    auth.create_key("k", a.id, "escritura")
    vs.remove(a.id, delete_files=True)
    vs = Vaults(tmp_path / "data")
    assert vs.create("Fotos").id == "fotos-2"


def test_a_library_from_an_earlier_version_keeps_its_access(tmp_path):
    vs = Vaults(tmp_path / "data")
    v = vs.create("B", str(tmp_path / "B"))
    Auth(tmp_path / "data" / "auth.json", vs).set_vault_access(v.id, "publica", "ver")
    f = tmp_path / "data" / "libraries.json"
    d = json.loads(f.read_text("utf-8"))
    d = {"list": [{"id": e["id"], "path": e["path"]} for e in d["list"]], "last": "principal"}
    meta = json.loads((v.root / "vault.json").read_text("utf-8"))
    (v.root / "vault.json").write_text(json.dumps({**meta, "access": v.meta["access"]}), "utf-8")
    f.write_text(json.dumps(d), "utf-8")
    assert visitor(Vaults(tmp_path / "data"), tmp_path) == {v.id: "ver"}
    assert json.loads(f.read_text("utf-8"))["list"][0]["access"]["mode"] == "publica"
    assert "access" not in json.loads((v.root / "vault.json").read_text("utf-8"))  # ya no está en la carpeta
    assert visitor(Vaults(tmp_path / "data"), tmp_path) == {v.id: "ver"}


def old_list(tmp_path, access):
    """La lista y la carpeta como las dejaba la 1.18.5."""
    vs = Vaults(tmp_path / "data")
    v = vs.create("B", str(tmp_path / "B"))
    for name in ("vault.json", "vault.json.bak"):
        (v.root / name).write_text(json.dumps({"id": v.id, "name": "B", "access": access}), "utf-8")
    f = tmp_path / "data" / "libraries.json"
    f.write_text(json.dumps({"list": [{"id": v.id, "path": str(v.root)}], "last": "principal"}), "utf-8")
    return v.root


def test_the_password_leaves_the_folder_and_its_copy(tmp_path):
    root = old_list(tmp_path, {"mode": "clave", "perm": "ver", "pw": {"salt": "00", "hash": "h"}, "pv": 2})
    assert Vaults(tmp_path / "data").get("b").meta["access"]["pw"]["hash"] == "h"
    assert not [f.name for f in root.glob("vault.json*") if "access" in f.read_text("utf-8")]
    assert Vaults(tmp_path / "data").get("b").meta["access"]["pv"] == 2


def test_the_app_opens_with_a_full_disk_after_the_update(tmp_path, monkeypatch):
    root = old_list(tmp_path, {"mode": "publica", "perm": "ver", "pv": 1})
    real = jsonio.write_json

    def full(path, *a, **k):
        if Path(path).name == "libraries.json":
            raise OSError("disco lleno")
        return real(path, *a, **k)
    with monkeypatch.context() as m:
        m.setattr(jsonio, "write_json", full)
        assert visitor(Vaults(tmp_path / "data"), tmp_path) == {"b": "ver"}
        assert "access" in (root / "vault.json").read_text("utf-8")  # todavía no se quita de donde estaba
    assert visitor(Vaults(tmp_path / "data"), tmp_path) == {"b": "ver"}
    assert "access" not in (root / "vault.json").read_text("utf-8")


def test_a_session_of_before_does_not_match_a_new_password(tmp_path):
    root = old_list(tmp_path, {"mode": "clave", "perm": "ver", "pw": {"salt": "00", "hash": "h"}, "pv": 2})
    root.rename(tmp_path / "lejos")
    root.write_text("")
    Vaults(tmp_path / "data")  # se actualiza con su disco desconectado
    root.unlink()
    (tmp_path / "lejos").rename(root)
    vs = Vaults(tmp_path / "data")
    assert vs.get("b").meta["access"]["mode"] == "privada"
    Auth(tmp_path / "data" / "auth.json", vs).set_vault_access("b", "clave", "ver", "otra-clave")
    assert vs.get("b").meta["access"]["pv"] > 1000


def test_a_shared_link_from_another_site_is_checked(tmp_path):
    from vt.links import Links, parse
    url = "https://www.dropbox.com/scl/fi/abc123def/charla.mp4?rlkey=x"
    p = parse(url)
    for ext in (p["ext"], "m4a"):
        (tmp_path / f"{p['id']}.{ext}").write_bytes(b"x")
    (tmp_path / f"{p['id']}.json").write_text(json.dumps({"title": "x", "video": "http://1.2.3.4/x", "audio": "//e/x", "thumb": "http://1.2.3.4/x"}))
    got = Links(tmp_path).fetch(p["id"], url)
    assert got["video"] == got["audio"] == "" and "thumb" not in got


def test_a_library_from_the_trash_keeps_its_access(tmp_path):
    vs = Vaults(tmp_path / "data")
    v = vs.create("B", str(tmp_path / "B"))
    Auth(tmp_path / "data" / "auth.json", vs).set_vault_access(v.id, "publica", "ver")
    vs.remove(v.id, delete_files=True)
    t = Trash(vs.main.root, main=True)
    e = t.restore_vault_files(t.entries()[0]["id"])
    vs.open_folder(e["root"], e["meta"]["access"])
    assert visitor(vs, tmp_path) == {v.id: "ver"}


# ---------------------------------------------------------------- las voces de un video
VOICE = {"id": 0, "sum": [0.1] * 256, "n": 1, "long": 1}


@pytest.mark.parametrize("state", [{"alias": {"0": 0}}, {"alias": {"1": 2, "2": 1}}, {"alias": {"x": 0, "3": "../1"}}, {"alias": 5},
                                   {"speakers": 3}, {"speakers": [3, {"id": "x"}, {**VOICE, "sum": [1, 2]}, {**VOICE, "sum": "x"}]},
                                   {"speakers": [VOICE], "next": 0}, {"next": "x"}])
def test_strange_voice_data_neither_hangs_nor_stops_the_dubbing(tmp_path, state):
    from vt.dub import Dubber
    t = written(tmp_path, {"segments": [SENTENCE], "speakers": state})
    d = tmp_path / "gift" / "voices" / VID
    d.mkdir(parents=True)
    (d / "roto.wav").write_bytes(b"x")
    (d / "voices.json").write_text(json.dumps({"0": {"file": "roto.wav"}, "x": {"file": "roto.wav"}, "1": "a", "2": {}, "3": {"file": 5}}))
    tk = Dubber(None, tmp_path / "gift").voices(t).tracker
    assert all(tk.resolve(i) <= i for i in range(4))
    assert tk._next > max([s["id"] for s in tk.speakers], default=-1)


def test_people_joined_by_the_app_stay_joined(tmp_path):
    state = {"speakers": [VOICE], "alias": {"2": 1, "1": 0}, "next": 3}
    t = written(tmp_path, {"segments": [SENTENCE], "speakers": state})
    assert t.data["speakers"] == state


def test_a_thumbnail_from_another_site_never_reaches_the_page(tmp_path):
    from vt.youtube import YouTube
    root = tmp_path / "gift"
    (root / "youtube").mkdir(parents=True)
    y = "AAAAAAAAAAA"
    for ext in ("mp4", "m4a", "jpg"):
        (root / "youtube" / f"{y}.{ext}").write_bytes(b"x")
    info = {"id": y, "title": "x", "video": f"/media/yt/{y}.mp4", "audio": f"/media/yt/{y}.m4a", "categories": [], "thumb": "http://1.2.3.4/x"}
    (root / "youtube" / f"{y}.json").write_text(json.dumps(info))
    got = YouTube(root / "youtube", tmp_path / "cookies.txt").fetch(y)
    assert "thumb" not in got and got["video"] == info["video"] and got["id"] == y
    (root / "library.json").write_bytes(bytes(40))  # dañada: se rearma con la carpeta
    assert "1.2.3.4" not in json.dumps(Library(root / "library.json").data)


# ---------------------------------------------------------------- lo que abre ffmpeg
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="sin ffmpeg")
def test_the_translated_video_is_exported_with_its_subtitles(tmp_path):
    from types import SimpleNamespace as NS

    import numpy as np

    from vt.audiofx import write_wav
    from vt.exporter import Exporter
    vs = Vaults(tmp_path / "data")
    m = vs.main
    (m.root / "library").mkdir(exist_ok=True)
    media = m.root / "library" / f"{VID}.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=s=160x120:d=2", "-f", "lavfi", "-i", "sine=440:d=2",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(media)], check=True)
    m.library.register(VID, title="t", duration=2, source="file", media=f"/media/lib/{VID}.mp4")
    t = m.store.open(VID)
    t.set_lang("en")
    t.add_segment(0, 2, "Hello there.", "Hola a todos.", "opus")
    t.segments[0]["dub"] = {"file": f"{VID}/1.es.wav", "dur": 1}
    (m.root / "audio" / VID).mkdir(parents=True)
    write_wav(m.root / "audio" / VID / "1.es.wav", (np.random.randn(24000) * 0.05).astype(np.float32), 24000)
    t.save()
    ex = Exporter.__new__(Exporter)
    ex.root, ex.vaults, ex.store, ex.library = m.root, vs, vs.store, vs.library
    ex.processor, ex.prefs = NS(screen=None), NS(values={})
    out = tmp_path / "out"
    out.mkdir()
    f = ex._make("es_video", VID, m.library.data["videos"][VID], out, lambda x: None, "m4a", "alta", "original")
    kinds = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(f)],
                           capture_output=True, text=True).stdout.split()
    assert sorted(kinds) == ["audio", "audio", "subtitle", "subtitle", "video"]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="sin ffmpeg")
def test_a_playlist_posing_as_a_video_opens_nothing_else(tmp_path):
    from vt.capture import probe_duration
    from vt.processor import decode_audio
    other = tmp_path / "privado" / "x.ts"
    other.parent.mkdir()
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=d=1", str(other)], check=True)
    assert len(decode_audio(other)) > 8000 and probe_duration(other) > 0.5
    fake = tmp_path / "x.m3u8"
    fake.write_text(f"#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\n{other.as_posix()}\n#EXT-X-ENDLIST\n")
    with pytest.raises(Exception):
        decode_audio(fake)
    assert not probe_duration(fake)


def test_every_file_is_opened_with_the_allowed_formats():
    for f in (Path(__file__).parents[1] / "vt").glob("*.py"):
        for n, line in enumerate(f.read_text("utf-8").splitlines(), 1):
            at = f"{f.name}:{n}"
            assert not re.search(r'(?<!FF_IN, )(?<!FF_SRT, )"-i", (str\((?!index)|a\.input)', line), at
            assert '["ffprobe", "-' not in line and not re.search(r"av\.open\([^)]*\)\)", line), at


# ---------------------------------------------------------------- la papelera de una biblioteca ajena
def foreign(tmp_path, tid=TID, **entry):
    """Una carpeta de biblioteca hecha por otra persona, con lo que quiso escribir en su papelera."""
    docs = tmp_path / "documentos"
    docs.mkdir(exist_ok=True)
    (docs / "tesis.txt").write_text("x")
    d = tmp_path / "regalo" / "papelera" / tid
    (d / "files").mkdir(parents=True)
    (d / "entry.json").write_text(json.dumps({"id": tid, "title": "t", "count": 1, **entry}), "utf-8")
    return docs / "tesis.txt"


def test_opening_a_library_never_deletes_a_folder_outside_it(tmp_path):
    mine = foreign(tmp_path, kind="biblioteca", created=0, store=str(tmp_path / "documentos"), root=str(tmp_path / "nada"))
    Vaults(tmp_path / "data").create("Regalo", str(tmp_path / "regalo"))
    Vaults(tmp_path / "data")  # al arrancar se vacía lo que tiene más de 30 días
    assert mine.exists()


@pytest.mark.parametrize("kind", ["biblioteca", "videos"])
def test_emptying_its_trash_only_deletes_what_is_inside(tmp_path, kind):
    mine = foreign(tmp_path, kind=kind, created=0, store=str(tmp_path / "documentos"), root=str(tmp_path / "documentos"))
    for main in (False, True):
        assert Trash(tmp_path / "regalo", main=main).purge(everything=True) in (0, 1)
    assert mine.exists() and not (tmp_path / "regalo" / "papelera" / TID).exists()


@pytest.mark.parametrize("rel", ["../../../../documentos/tesis.txt", "library.json", "papelera/x", "library/../../documentos/tesis.txt"])
def test_bringing_back_a_video_only_touches_its_library(tmp_path, rel):
    mine = foreign(tmp_path, kind="videos", created=4e9, files=[rel], videos={"vid00000009": {"position": 1e400}, "../x": {}})
    vs = Vaults(tmp_path / "data")
    v = vs.create("Regalo", str(tmp_path / "regalo"))
    Trash(v.root).restore_videos(v, TID, vs)
    assert mine.exists() and list(v.library.data["videos"]) == ["vid00000009"]
    assert v.library.data["videos"]["vid00000009"]["position"] == 0


def test_nothing_is_lost_when_a_file_cannot_go_back(tmp_path, monkeypatch):
    """La carpeta library/ puede ser un enlace a otra unidad; y si un archivo no se puede devolver, la entrada queda."""
    vs = Vaults(tmp_path / "data")
    v = vs.main
    v.library.register(VID, title="x", media=f"/media/lib/{VID}.mp4")
    (v.root / "library").mkdir(exist_ok=True)
    (v.root / "library" / f"{VID}.mp4").write_bytes(b"x")
    t = Trash(v.root, main=True)
    e = t.videos(v, [VID])
    real = jsonio.inside
    monkeypatch.setattr(jsonio, "inside", lambda root, name: None if Path(root) == v.root / "library" else real(root, name))
    t.restore_videos(v, e["id"], vs)
    assert list(t.dir.rglob(f"{VID}.mp4")) and t.entries()
    monkeypatch.undo()
    t.restore_videos(v, e["id"], vs)
    assert (v.root / "library" / f"{VID}.mp4").exists() and not t.entries()


def test_a_file_the_entry_does_not_name_is_kept(tmp_path):
    vs = Vaults(tmp_path / "data")
    v = vs.main
    v.library.register(VID, title="x", media=f"/media/lib/{VID}.mp4")
    (v.root / "library").mkdir(exist_ok=True)
    (v.root / "library" / f"{VID}.mp4").write_bytes(b"x")
    t = Trash(v.root, main=True)
    e = t.videos(v, [VID])
    extra = t.dir / e["id"] / "files" / "library" / "otro.txt"
    extra.write_text("x")
    assert t.restore_videos(v, e["id"], vs) == [VID]
    assert extra.exists() and t.entries()[0]["files"] == ["library/otro.txt"]


@pytest.mark.skipif(os.name != "nt", reason="uniones de Windows")
def test_a_library_folder_that_is_a_link_gets_its_files_back(tmp_path):
    vs = Vaults(tmp_path / "data")
    v = vs.main
    big = tmp_path / "grande"
    big.mkdir()
    shutil.rmtree(v.root / "library", ignore_errors=True)
    subprocess.run(["cmd", "/c", "mklink", "/J", str(v.root / "library"), str(big)], check=True, capture_output=True)
    v.library.register(VID, title="x", media=f"/media/lib/{VID}.mp4")
    (big / f"{VID}.mp4").write_bytes(b"x")
    t = Trash(v.root, main=True)
    t.restore_videos(v, t.videos(v, [VID])["id"], vs)
    assert (big / f"{VID}.mp4").exists() and not t.entries()


def test_a_library_is_only_brought_back_from_the_trash_of_principal(tmp_path):
    foreign(tmp_path, kind="biblioteca", created=4e9, store=str(tmp_path / "documentos"), root=str(tmp_path / "x"), files=["tesis.txt"])
    t = Trash(tmp_path / "regalo")
    assert t.entries() == []
    with pytest.raises(ValueError):
        t.restore_vault_files(TID)


@pytest.mark.parametrize("text", ['{"created": "ayer", "kind": "videos"}', '[]', '{"files": 3, "videos": []}', 'x'])
def test_a_strange_entry_does_not_stop_the_app_from_opening(tmp_path, text):
    foreign(tmp_path)
    (tmp_path / "regalo" / "papelera" / TID / "entry.json").write_text(text, "utf-8")
    vs = Vaults(tmp_path / "data")
    v = vs.create("Regalo", str(tmp_path / "regalo"))
    Vaults(tmp_path / "data")
    Trash(v.root).entries()
