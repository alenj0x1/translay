"""What earlier versions saved in Spanish opens as today's value, and what was already connected keeps its words."""

import json

import pytest

from vt import clean, values
from vt.api import _library, _status
from vt.auth import Auth
from vt.library import Library
from vt.prefs import _BY_KEY, Prefs
from vt.trash import Trash
from vt.vaults import Vaults
from vt.webhooks import _old


def test_every_old_preference_opens_as_a_valid_option(tmp_path):
    for key, table in values.PREFS.items():
        for before, now in table.items():
            assert Prefs._valid(key, now), (key, now)
            f = tmp_path / f"{key}.json"
            f.write_text(json.dumps({"language": "es", key: before}), "utf-8")
            assert Prefs(f).values[key] == now


def test_no_option_is_left_in_spanish():
    for key, table in values.PREFS.items():
        assert not {o[0] for o in _BY_KEY[key]["options"]} & set(table), key


def test_the_agents_star_keeps_its_look(tmp_path):
    f = tmp_path / "prefs.json"
    look = {"shape": "nube", "eyes": "guiño", "mouth": "risa", "cheeks": "ninguna", "acc": "moño"}
    f.write_text(json.dumps({"language": "es", "agent_avatar": json.dumps(look)}), "utf-8")
    assert json.loads(Prefs(f).values["agent_avatar"]) == {
        "shape": "cloud", "eyes": "wink", "mouth": "laugh", "cheeks": "none", "acc": "bow"}
    for broken in ("{", "[]", "{\"shape\": 3}"):
        assert values.prefs({"agent_avatar": broken}) == {"agent_avatar": broken}


@pytest.mark.parametrize("mode,perm,now", [("privada", "ver", ("private", "view")), ("clave", "importar", ("password", "import")),
                                           ("publica", "ver", ("public", "view"))])
def test_who_gets_into_a_library_does_not_change(mode, perm, now):
    pw = {"salt": "00", "hash": "h"}
    assert clean.access({"mode": mode, "perm": perm, "pv": 4, "pw": pw}) == {"mode": now[0], "perm": now[1], "pv": 4, "pw": pw}


def test_an_access_nobody_understands_stays_private():
    for acc in ({"mode": "abierta", "perm": "ver"}, {"mode": "publica", "perm": "todo"}, {"mode": ["publica"], "perm": "ver"}, "publica", None):
        assert (clean.access(acc)["mode"], clean.access(acc)["perm"]) == ("private", "view")


def test_api_keys_keep_their_permission(tmp_path):
    f = tmp_path / "auth.json"
    key = {"name": "x", "hash": "h", "hint": "vt_", "scope": "all", "created": 0, "used": 0}
    f.write_text(json.dumps({"owner": None, "sessions": {}, "keys": [
        {**key, "id": "1", "perm": "lectura"}, {**key, "id": "2", "perm": "escritura"}]}), "utf-8")
    assert [k["perm"] for k in Auth(f, Vaults(tmp_path)).keys_public()] == ["read", "write"]


def test_the_queue_goes_on_where_it_was():
    jobs = values.jobs([{"state": s} for s in ("en cola", "procesando", "listo", "descargado", "esperando doblaje", "error", "queued")])
    assert [j["state"] for j in jobs] == ["queued", "processing", "done", "downloaded", "waiting", "error", "queued"]


def test_a_librarys_own_preferences_and_trash(tmp_path):
    assert clean.meta({"prefs": {"import_mode": "descargar"}}, [], [], clean.LANG)["prefs"] == {"import_mode": "download"}
    d = tmp_path / "papelera" / "t1"
    d.mkdir(parents=True)
    (d / "entry.json").write_text(json.dumps({"kind": "biblioteca-vaciada", "created": 5}), "utf-8")
    e = Trash(tmp_path)._read(d)
    assert (e["kind"], e["created"]) == ("library-cleared", 5)


def test_an_old_category_id_still_adds_the_video(tmp_path):
    lib = Library(tmp_path / "library.json")
    lib.data["videos"]["v_aaaaaaaa"] = {"title": "x", "media": "m"}
    lib.toggle("cat-educaci-n", "v_aaaaaaaa", True)
    assert any(c["id"] == "cat-education" and c["items"] == ["v_aaaaaaaa"] for c in lib.public()["collections"])


def test_the_api_says_who_gets_in_with_both_words():
    info = {"id": "a", "path": "p", "access": {"mode": "public", "perm": "import", "has_pw": False}}
    owner, guest = type("A", (), {"owner": True}), type("A", (), {"owner": False})
    assert _library(info, owner) == {"id": "a", "path": "p", "visibility": "public",
                                     "access": {"mode": "publica", "perm": "importar", "has_pw": False}}
    assert _library(info, guest) == {"id": "a"}


def test_the_api_and_the_old_webhooks_keep_their_words():
    assert _status({"id": "a", "state": "queued"}) == {"id": "a", "state": "en cola", "status": "queued"}
    assert _status({"state": "queued"}, values.old_export)["state"] == "en espera"
    assert _status({"state": "done"}, values.old_export) == {"state": "listo", "status": "done"}
    assert _old({"access": "public", "kind": "own", "counts": {"queued": 2, "downloading": 1}, "title": "done"}) == {
        "access": "publica", "kind": "propia", "counts": {"en cola": 2, "descargando": 1}, "title": "done"}
