"""Estado en JSON que aguanta un apagón (vt/jsonio.py) y biblioteca que se rearma sola (vt/librepair.py).

El 2026-12-12 un cuelgue del equipo dejó library.json lleno de ceros: Windows había anotado el reemplazo en el disco
pero no los datos. Estas pruebas reproducen ese archivo (y otros dañados) y lo que la app hace con cada uno.

    python -m pytest tests/test_durable.py
"""

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vt import jsonio  # noqa: E402
from vt.jsonio import load, read_json, write_json  # noqa: E402


def zero(f: Path, n: int = 6188):
    """Lo que dejó el apagón: el tamaño correcto, todo en ceros."""
    f.write_bytes(b"\x00" * n)


@pytest.fixture(autouse=True)
def _clean_repairs():
    jsonio.repairs.clear()
    yield
    jsonio.repairs.clear()


def test_write_goes_to_disk_before_replacing(tmp_path, monkeypatch):
    synced = []
    real = os.fsync
    monkeypatch.setattr(jsonio.os, "fsync", lambda fd: (synced.append(fd), real(fd)))
    f = tmp_path / "library.json"
    write_json(f, {"videos": {}})
    write_json(f, {"videos": {"a": 1}})
    assert len(synced) == 2  # cada escritura baja el temporal al disco antes del reemplazo
    assert read_json(f) == {"videos": {"a": 1}} and read_json(f.with_name("library.json.bak")) == {"videos": {}}
    assert not list(tmp_path.glob("*.tmp"))


def test_a_good_backup_is_never_replaced_by_a_broken_file(tmp_path):
    f, bak = tmp_path / "library.json", tmp_path / "library.json.bak"
    write_json(f, {"v": 1})
    write_json(f, {"v": 2})
    zero(f)  # el archivo quedó en ceros; el .bak (v1) es lo único bueno
    write_json(f, {"v": 3})
    assert json.loads(bak.read_text(encoding="utf-8")) == {"v": 1}  # antes, el .bak pasaba a ser los ceros
    assert read_json(f) == {"v": 3}
    write_json(f, {"v": 4})
    assert json.loads(bak.read_text(encoding="utf-8")) == {"v": 3}  # con un archivo bueno, la rotación sigue


def test_truncated_file_comes_back_from_its_backup(tmp_path):
    f = tmp_path / "prefs.json"
    write_json(f, {"v": 1})
    write_json(f, {"v": 2, "texto": "x" * 200})
    f.write_bytes(f.read_bytes()[:40])  # cortado a la mitad
    data, how = load(f)
    assert (data, how) == ({"v": 1}, "bak")
    assert read_json(f) == {"v": 1} and load(f)[1] == "ok"  # el respaldo vuelve a ser el archivo…
    assert read_json(f.with_name("prefs.json.bak")) == {"v": 1}  # … y sigue también de respaldo
    assert len(list(tmp_path.glob("prefs.json.broken-*"))) == 1  # el dañado queda aparte, no se borra
    assert jsonio.repairs[0]["how"] == "bak"


def test_both_zeroed_are_kept_aside_and_never_overwritten(tmp_path):
    f = tmp_path / "queue.json"
    zero(f)
    zero(f.with_name("queue.json.bak"))
    assert load(f, {"jobs": []}) == ({"jobs": []}, "broken")
    kept = sorted(p.name for p in tmp_path.glob("*.broken-*"))
    assert len(kept) == 2 and all((tmp_path / k).read_bytes() == b"\x00" * 6188 for k in kept)
    assert not f.exists() and load(f)[1] == "missing"
    assert jsonio.repairs[0]["how"] == "broken"


def test_missing_file_is_left_alone(tmp_path):
    assert load(tmp_path / "nada.json", 7) == (7, "missing")
    assert not list(tmp_path.iterdir())
    assert not jsonio.repairs


def _library_folder(root: Path):
    """Una biblioteca con dos videos de YouTube (uno solo con audio), un archivo del equipo, un enlace y una
    transcripción cuyo archivo ya se liberó."""
    yt, tr, lib = root / "youtube", root / "transcripts", root / "library"
    for d in (yt, tr, lib, root / "audio" / "yt_AAAAAAAAAAA"):
        d.mkdir(parents=True)
    (yt / "AAAAAAAAAAA.json").write_text(json.dumps({
        "id": "AAAAAAAAAAA", "video": "/media/yt/AAAAAAAAAAA.mp4", "audio": "/media/yt/AAAAAAAAAAA.m4a",
        "title": "Charla uno", "channel": "Canal", "categories": ["Education"], "duration": 61,
        "thumb": "/media/yt/AAAAAAAAAAA.jpg"}), encoding="utf-8")
    for n in ("AAAAAAAAAAA.mp4", "AAAAAAAAAAA.m4a", "BBBBBBBBBBB.m4a"):
        (yt / n).write_bytes(b"")
    (yt / "BBBBBBBBBBB.json").write_text(json.dumps({
        "id": "BBBBBBBBBBB", "video": "", "audio": "/media/yt/BBBBBBBBBBB.m4a", "audio_only": True,
        "title": "Solo audio", "duration": 30}), encoding="utf-8")
    zero(yt / "CCCCCCCCCCC.json", 300)  # sus datos también se dañaron: vuelve por su transcripción
    (root / "audio" / "yt_AAAAAAAAAAA" / "fondo.m4a").write_bytes(b"")
    (lib / "5683f09bf1e1c4acc98b18ab3ee16f44.mp4").write_bytes(b"")
    (lib / "5683f09bf1e1c4acc98b18ab3ee16f44.jpg").write_bytes(b"")
    (lib / "lk_0123456789abcdef.m4a").write_bytes(b"")
    (lib / "lk_0123456789abcdef.json").write_text(json.dumps({
        "id": "lk_0123456789abcdef", "title": "Audio compartido", "duration": 12, "source_url": "https://x.test/a.mp3",
        "video": "", "audio": "/media/lib/lk_0123456789abcdef.m4a", "thumb": "", "audio_only": True}), encoding="utf-8")

    def transcript(vid, **kw):
        (tr / f"{vid}.json").write_text(json.dumps({"id": vid, "segments": [], "covered": [[0.0, 58.5]],
                                                    "created": 100.0, "updated": 200.0, **kw}), encoding="utf-8")
    transcript("yt_AAAAAAAAAAA", name="otro nombre", lang="en", summary={"overview": "x"})
    transcript("yt_CCCCCCCCCCC", name="Liberado", lang="pt", mode="transcribe")
    transcript("5683f09bf1e1c4acc98b18ab3ee16f44", name="mi archivo", lang="en")
    (tr / "yt_AAAAAAAAAAA.screen.json").write_text("{}", encoding="utf-8")


def test_library_rebuilds_itself_when_it_and_its_backup_are_zeroed(tmp_path):
    from vt.library import Library

    _library_folder(tmp_path)
    zero(tmp_path / "library.json")
    zero(tmp_path / "library.json.bak")
    lib = Library(tmp_path / "library.json")
    v = lib.data["videos"]
    assert sorted(v) == ["5683f09bf1e1c4acc98b18ab3ee16f44", "lk_0123456789abcdef", "yt_AAAAAAAAAAA",
                         "yt_BBBBBBBBBBB", "yt_CCCCCCCCCCC"]
    a = v["yt_AAAAAAAAAAA"]
    assert (a["title"], a["channel"], a["categories"], a["duration"]) == ("Charla uno", "Canal", ["Education"], 61)
    assert (a["media"], a["audio"], a["audio_only"]) == ("/media/yt/AAAAAAAAAAA.mp4", "/media/yt/AAAAAAAAAAA.m4a", False)
    assert (a["lang"], a["summarized"], a["bg"]) == ("en", True, "/audio/yt_AAAAAAAAAAA/fondo.m4a")
    b = v["yt_BBBBBBBBBBB"]
    assert (b["media"], b["audio_only"]) == ("/media/yt/BBBBBBBBBBB.m4a", True)
    c = v["yt_CCCCCCCCCCC"]  # sin archivo ni datos de YouTube: vuelve con su transcripción, sin `media`
    assert (c["title"], c["lang"], c["mode"], c["duration"], c["thumb"]) == \
        ("Liberado", "pt", "transcribe", 58.5, "/thumb/yt/CCCCCCCCCCC.jpg") and "media" not in c
    f = v["5683f09bf1e1c4acc98b18ab3ee16f44"]
    assert (f["source"], f["title"], f["media"], f["thumb"]) == \
        ("file", "mi archivo", "/media/lib/5683f09bf1e1c4acc98b18ab3ee16f44.mp4", "/media/lib/5683f09bf1e1c4acc98b18ab3ee16f44.jpg")
    k = v["lk_0123456789abcdef"]
    assert (k["source"], k["url"], k["media"], k["audio_only"]) == \
        ("link", "https://x.test/a.mp3", "/media/lib/lk_0123456789abcdef.m4a", True)
    assert lib.data["collections"] == [] and lib.repaired["videos"] == 5
    # lo dañado quedó aparte y la biblioteca rearmada ya está guardada
    assert len(list(tmp_path.glob("library.json*.broken-*"))) == 2
    assert len(Library(tmp_path / "library.json").data["videos"]) == 5
    assert [r.get("kind") for r in jsonio.repairs] == ["library"]
    assert jsonio.repairs[0]["videos"] == 5


def test_library_uses_its_backup_and_starts_clean_when_new(tmp_path):
    from vt.library import Library

    lib = Library(tmp_path / "library.json")
    assert lib.data == {"videos": {}, "collections": []} and lib.repaired is None
    lib.create("Favoritos")
    lib.register("yt_AAAAAAAAAAA", title="Uno")
    zero(tmp_path / "library.json")
    again = Library(tmp_path / "library.json")
    assert [c["name"] for c in again.data["collections"]] == ["Favoritos"]  # el .bak tenía la colección
    assert again.repaired is None and jsonio.repairs[0]["how"] == "bak"


def test_a_zeroed_youtube_file_does_not_stop_the_start(tmp_path):
    from vt.library import Library

    (tmp_path / "youtube").mkdir()
    zero(tmp_path / "youtube" / "AAAAAAAAAAA.json", 300)
    lib = Library(tmp_path / "library.json")
    lib.import_youtube(tmp_path / "youtube")
    assert lib.data["videos"] == {}


def test_zeroed_transcript_is_kept_aside_and_redone(tmp_path):
    from vt.store import Store

    store = Store(tmp_path)
    zero(tmp_path / "yt_AAAAAAAAAAA.json", 1000)
    t = store.open("yt_AAAAAAAAAAA", "Uno")
    assert t.segments == [] and t.covered == []  # la cola la vuelve a transcribir
    assert len(list(tmp_path.glob("yt_AAAAAAAAAAA.json.broken-*"))) == 1
    t.add_covered(0, 5)
    t.save()
    assert Store(tmp_path).open("yt_AAAAAAAAAAA").covered == [[0, 5]]
    assert not list(tmp_path.glob("*.tmp"))


def test_zeroed_prefs_queue_and_voices_start_with_defaults(tmp_path):
    from vt.dub import VideoVoices
    from vt.library import Library
    from vt.prefs import Prefs
    from vt.processor import Processor
    from vt.store import Store

    zero(tmp_path / "prefs.json", 1279)
    p = Prefs(tmp_path / "prefs.json")
    assert p.values["welcomed"] is False and p.set("welcomed", True)
    assert Prefs(tmp_path / "prefs.json").values["welcomed"] is True

    zero(tmp_path / "queue.json", 36)
    loop, Processor._loop = Processor._loop, lambda self: None
    try:
        q = Processor(tmp_path, Store(tmp_path / "tr"), Library(tmp_path / "library.json"), None, None, None, None,
                      None, None, lambda m: None)
        assert q.data == {"jobs": [], "paused": False}
    finally:
        Processor._loop = loop

    d = tmp_path / "voices" / "yt_AAAAAAAAAAA"
    d.mkdir(parents=True)
    zero(d / "voices.json", 500)
    assert VideoVoices(tmp_path / "voices", "yt_AAAAAAAAAAA", None).meta == {}  # las voces se vuelven a elegir


# ------------------------------------------------------------- seguridad: falla cerrado


def _req(peer="192.168.1.5", **h):
    from vt.httpws import Request

    return Request("GET", "/", {}, {"host": "127.0.0.1:8765", **h}, peer)


def test_zeroed_auth_fails_closed_and_never_revives_an_old_copy(tmp_path):
    """auth.json en ceros: nadie entra como dueño desde otro equipo, ninguna clave de API sirve, el acceso desde la
    red queda apagado, y un respaldo viejo (con una clave ya revocada) nunca se usa."""
    from vt.auth import Auth
    from vt.vaults import Vaults

    vs = Vaults(tmp_path)
    auth = Auth(tmp_path / "auth.json", vs)
    auth.set_owner_password("clave-larga")
    _, token = auth.create_key("script", "all", "escritura")
    auth.data["network"] = True
    owner_tok = auth.login("clave-larga")
    auth._save()
    assert auth.access(_req(authorization=f"Bearer {token}")).can_import("principal")
    assert not (tmp_path / "auth.json.bak").exists()  # sin respaldo: una versión anterior no puede volver
    old = (tmp_path / "auth.json").read_bytes()
    (tmp_path / "auth.json.bak").write_bytes(old)  # aunque alguien deje uno
    zero(tmp_path / "auth.json", len(old))

    auth = Auth(tmp_path / "auth.json", vs)
    assert auth.broken and not auth.owner_set and auth.data["keys"] == [] and not auth.data.get("network")
    assert not auth.access(_req(authorization=f"Bearer {token}")).any
    from vt.httpws import Request
    cookie_req = Request("GET", "/", {}, {"host": "127.0.0.1:8765", "cookie": f"vt_s={owner_tok}"}, "192.168.1.5")
    assert not auth.access(cookie_req).owner
    assert auth.login("clave-larga") is None
    assert auth.access(_req("127.0.0.1")).owner  # en este equipo el dueño sigue entrando para arreglarlo
    assert len(list(tmp_path.glob("auth.json.broken-*"))) == 1
    assert jsonio.repairs[-1]["kind"] == "auth"
    # basura que sí es JSON pero no tiene la forma: también cerrado
    (tmp_path / "auth.json").write_text('{"owner": "x", "keys": [1]}', encoding="utf-8")
    assert Auth(tmp_path / "auth.json", vs).broken


def test_vault_restored_from_backup_keeps_the_access_of_this_computer(tmp_path):
    from vt.auth import Auth
    from vt.vaults import Vaults

    vs = Vaults(tmp_path)
    sci = vs.create("Ciencia")
    auth = Auth(tmp_path / "auth.json", vs)
    auth.set_vault_access("ciencia", "publica", "ver")
    auth.set_vault_access("ciencia", "clave", "importar", "secreta1")
    vs.update("ciencia", icon="star")
    meta = sci.root / "vault.json"
    assert "access" not in meta.read_text("utf-8")  # ni el acceso ni el hash de su contraseña van en la carpeta
    zero(meta, 400)
    vs = Vaults(tmp_path)
    v = vs.get("ciencia")
    assert v.name == "Ciencia"  # nombre, color e ícono vuelven del respaldo…
    assert (v.meta["access"]["mode"], v.meta["access"]["perm"]) == ("clave", "importar")  # … y el acceso, de libraries.json
    assert not Auth(tmp_path / "auth.json", vs).access(_req()).any


def test_zeroed_webhooks_and_library_list_do_not_revive_old_copies(tmp_path):
    from vt.vaults import Vaults
    from vt.webhooks import Webhooks

    (tmp_path / "webhooks.json.bak").write_text(json.dumps([{"id": "x", "url": "https://quitado.test/"}]))
    zero(tmp_path / "webhooks.json", 200)
    assert Webhooks(tmp_path / "webhooks.json").hooks == []

    vs = Vaults(tmp_path)
    vs.create("Ciencia")
    zero(tmp_path / "libraries.json", 300)
    vs = Vaults(tmp_path)
    assert [v.id for v in vs.all()] == ["principal"]  # se vuelve a abrir con «Abrir carpeta»
    assert jsonio.repairs[-1]["kind"] == "libraries"
    assert (tmp_path / "libraries" / "ciencia" / "library.json").exists()  # sus archivos siguen ahí


# ------------------------------------------------------- revisión: archivos tomados, rearmado, seguridad


class _Locked:
    """Otro programa con el archivo tomado (como un antivirus o una sincronización): nadie más lo puede leer."""

    def __init__(self, path: Path):
        import msvcrt

        self.f = open(path, "r+b")
        self.n = max(1, os.path.getsize(path))
        msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, self.n)

    def close(self):
        import msvcrt

        self.f.seek(0)
        msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, self.n)
        self.f.close()


windows = pytest.mark.skipif(os.name != "nt", reason="el bloqueo de archivos de esta prueba es el de Windows")


@windows
def test_a_locked_file_never_falls_back_to_its_older_backup(tmp_path, monkeypatch):
    monkeypatch.setattr(jsonio, "LOCK_WAIT_S", 0.3)
    f = tmp_path / "prefs.json"
    write_json(f, {"v": 1})
    write_json(f, {"v": 2})
    jsonio._good.clear()
    lock = _Locked(f)
    try:
        assert load(f, "DEF") == ("DEF", "unreadable")  # antes: ({"v": 1}, "bak") y un aviso de «dañado»
        assert not jsonio.repairs and not list(tmp_path.glob("*.broken-*"))
        with pytest.raises(jsonio.Unreadable):  # lo que hay en memoria no se guarda encima del que no se leyó
            write_json(f, {"v": "por defecto"})
    finally:
        lock.close()
    assert load(f) == ({"v": 2}, "ok")
    write_json(f, {"v": 3})  # leído bien: ya se puede guardar
    assert read_json(f.with_name("prefs.json.bak")) == {"v": 2}


@windows
def test_locked_startup_files_stop_the_start_with_a_clear_message(tmp_path, monkeypatch):
    from vt.library import Library
    from vt.prefs import Prefs
    from vt.vaults import Vaults

    monkeypatch.setattr(jsonio, "LOCK_WAIT_S", 0.3)
    for name, open_it in (("prefs.json", lambda: Prefs(tmp_path / "prefs.json")),
                          ("library.json", lambda: Library(tmp_path / "library.json"))):
        write_json(tmp_path / name, {"videos": {}, "collections": []} if name == "library.json" else {"welcomed": True})
        lock = _Locked(tmp_path / name)
        try:
            with pytest.raises(jsonio.Unreadable) as e:
                open_it()
            assert name in str(e.value) and "otro programa" in str(e.value)
        finally:
            lock.close()
    # libraries.json tomado: no arranca (antes arrancaba solo con Principal y la guardaba así encima)
    vs = Vaults(tmp_path)
    vs.create("Ciencia")
    lock = _Locked(tmp_path / "libraries.json")
    try:
        with pytest.raises(jsonio.Unreadable):
            Vaults(tmp_path)
    finally:
        lock.close()
    # una biblioteca que no se pudo abrir sigue en la lista guardada
    lock = _Locked(tmp_path / "libraries" / "ciencia" / "vault.json")
    try:
        vs = Vaults(tmp_path)
        assert [v.id for v in vs.all()] == ["principal"]
        vs._save()  # cualquier guardado de la lista (cambiar de biblioteca, crear otra)
    finally:
        lock.close()
    assert [v.id for v in Vaults(tmp_path).all()] == ["principal", "ciencia"]


def test_vault_access_closed_from_backup_stays_closed_after_restart(tmp_path):
    from vt.vaults import Vault

    root = tmp_path / "lib"
    root.mkdir()
    (root / "vault.json.bak").write_text(json.dumps(
        {"name": "X", "access": {"mode": "publica", "perm": "importar", "pw": {"salt": "00", "hash": "h"}, "pv": 1}}))
    zero(root / "vault.json", 50)
    v = Vault("x", root, tmp_path / "cookies.txt")
    assert v.meta["access"] == {"mode": "privada", "perm": "ver", "pv": 2}
    again = Vault("x", root, tmp_path / "cookies.txt")  # antes: el disco seguía con la pública
    assert again.meta["access"] == {"mode": "privada", "perm": "ver", "pv": 2} and again.name == "X"
    assert [r.get("kind") for r in jsonio.repairs] == ["vault_access"]


def test_an_old_access_never_reaches_the_disk_even_if_saving_fails(tmp_path, monkeypatch):
    """El respaldo decía «pública»: si la app se corta o no puede guardar al cerrarla, el próximo arranque no la abre."""
    from vt.vaults import Vault

    root = tmp_path / "lib"
    root.mkdir()
    (root / "vault.json.bak").write_text(json.dumps({"name": "X", "access": {"mode": "publica", "perm": "importar", "pv": 1}}))
    zero(root / "vault.json", 50)
    with monkeypatch.context() as m:
        def full(*a, **k):
            raise PermissionError("tomado")
        m.setattr(jsonio, "write_json", full)
        m.setattr(jsonio, "write_atomic", full)
        assert Vault("x", root, tmp_path / "cookies.txt").meta["access"]["mode"] == "privada"
    assert Vault("x", root, tmp_path / "cookies.txt").meta["access"]["mode"] == "privada"
    assert json.loads((root / "vault.json").read_text(encoding="utf-8"))["access"]["mode"] == "privada"


def test_rebuild_is_retried_when_saving_it_fails(tmp_path, monkeypatch):
    from vt import library as library_mod
    from vt.library import Library

    _library_folder(tmp_path)
    zero(tmp_path / "library.json")
    zero(tmp_path / "library.json.bak")

    def full(*a, **k):
        raise OSError("disco lleno")
    monkeypatch.setattr(library_mod, "write_json", full)
    with pytest.raises(OSError):
        Library(tmp_path / "library.json")
    assert (tmp_path / "library.json").exists() and (tmp_path / "library.json.bak").exists()  # siguen para reintentar
    monkeypatch.undo()
    lib = Library(tmp_path / "library.json")
    assert len(lib.data["videos"]) == 5 and not (tmp_path / "library.json.bak").exists()
    assert len(Library(tmp_path / "library.json").data["videos"]) == 5


def test_odd_transcripts_never_stop_the_rebuild(tmp_path):
    from vt.librepair import rebuild

    tr = tmp_path / "transcripts"
    tr.mkdir()
    odd = [{"created": "ayer", "covered": [[0, 5]]}, {"covered": [["a", "b"]], "name": 3}, {"covered": "x"},
           {"updated": [1], "summary": 1, "lang": 5}, []]
    for n, d in enumerate(odd):
        (tr / f"yt_AAAAAAAAAA{n}.json").write_text(json.dumps(d), encoding="utf-8")
    (tr / "yt_BBBBBBBBBBB.json").write_text(json.dumps({"name": "Bien", "covered": [[0, 9]]}), encoding="utf-8")
    v = rebuild(tmp_path)["videos"]
    assert v["yt_BBBBBBBBBBB"]["title"] == "Bien" and v["yt_BBBBBBBBBBB"]["duration"] == 9
    assert len(v) == 5  # la lista ([]) no es una transcripción; las demás vuelven con lo que se pudo leer


def test_deleting_a_library_takes_its_damaged_copies_and_temp_files(tmp_path):
    from vt.vaults import Vaults

    vs = Vaults(tmp_path)
    sci = vs.create("Ciencia")
    (sci.root / "vault.json.broken-20261212-213200").write_text('{"access": {"pw": "hash"}}')
    (sci.root / "library.json.bak.broken-20261212-213200").write_bytes(b"\0")
    (sci.root / "vault.json.1a2b3c4d.tmp").write_text("{}")
    vs.remove("ciencia", delete_files=True)
    assert sorted(p.name for p in sci.root.iterdir() if not p.name.startswith(".translay-eliminada")) == []


def test_a_library_file_lost_with_its_copy_is_reported_to_the_owner(tmp_path):
    from vt.vaults import Vault

    root = tmp_path / "ciencia"
    root.mkdir()
    for name in ("vault.json", "vault.json.bak"):
        (root / name).write_bytes(bytes(40))
    jsonio.repairs.clear()
    v = Vault("ciencia", root, tmp_path / "cookies.txt")
    assert (v.meta.get("access") or {}).get("mode", "privada") == "privada"  # cerrada, y avisada
    assert [(r["name"], r["how"]) for r in jsonio.repairs] == [("vault.json", "broken")] and jsonio.repairs[0]["aside"]
    jsonio.repairs.clear()
