"""Error log and diagnostics report (vt/diag.py), and the permission lists that the session passes to the page."""

import importlib
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def fresh(tmp_path, monkeypatch):
    monkeypatch.delenv("TRANSLAY_LOG_DIR", raising=False)
    from vt import diag
    importlib.reload(diag)
    diag.setup(tmp_path)
    return diag


def test_one_line_per_error_with_time_and_context(tmp_path, monkeypatch):
    diag = fresh(tmp_path, monkeypatch)
    diag.error("cola.video", "algo falló\n  en dos líneas")
    diag.error("cola.video", "algo falló\n  en dos líneas")  # repeated right away: only once
    lines = (tmp_path / "logs" / "app.log").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d ERROR cola\.video: algo falló en dos líneas", lines[0])


def test_exception_keeps_the_last_line(tmp_path, monkeypatch, capsys):
    diag = fresh(tmp_path, monkeypatch)
    try:
        raise ValueError("archivo dañado")
    except ValueError:
        diag.exception("export")
    assert "ERROR export: ValueError: archivo dañado" in (tmp_path / "logs" / "app.log").read_text(encoding="utf-8")
    assert "Traceback" in capsys.readouterr().err  # the detail still goes out to the console


def test_log_is_bounded(tmp_path, monkeypatch):
    diag = fresh(tmp_path, monkeypatch)
    monkeypatch.setattr(diag, "MAX_BYTES", 4000)
    for i in range(400):
        diag.error(f"x{i}", "y" * 40)
    size = (tmp_path / "logs" / "app.log").stat().st_size
    assert size <= 4000 + 200
    assert "ERROR x399" in (tmp_path / "logs" / "app.log").read_text(encoding="utf-8")


def test_log_dir_from_the_desktop_app(tmp_path, monkeypatch):
    monkeypatch.setenv("TRANSLAY_LOG_DIR", str(tmp_path / "desktop"))
    from vt import diag
    importlib.reload(diag)
    assert diag.setup(tmp_path / "datos") == tmp_path / "desktop" / "app.log"


def test_report_has_version_system_and_every_log(tmp_path, monkeypatch):
    diag = fresh(tmp_path, monkeypatch)
    diag.error("interface.js", "x is not defined")
    (tmp_path / "logs" / "server.log").write_text("Ready: http://127.0.0.1:8765\n", encoding="utf-8")
    text = diag.report({"Perfil": "balanced"})
    for part in ("Versión:", "Sistema:", "Perfil: balanced", "===== app.log", "x is not defined", "===== server.log", "Ready:"):
        assert part in text


def test_page_gets_the_permission_lists():
    """The page doesn't request what it can't (web/js/access.js › mayRequest), with the same lists the server uses."""
    from vt.session import IMPORT_ONLY, OWNER_ONLY, OWNER_PREFIXES, Session

    class Fake:
        owner = False
        perms = {"public": "view"}
        any = True

        def public(self):
            return {"owner": False, "perms": self.perms}

    s = Session.__new__(Session)
    s.access, s.admin, s.vaults, s.ws = Fake(), None, type("V", (), {"get": lambda self, x: None, "all": lambda self: []})(), None
    s.vault = type("Vault", (), {"id": "public"})()
    msg = s._auth_msg()
    assert set(msg["owner_only"]) == OWNER_ONLY and set(msg["import_only"]) == IMPORT_ONLY
    assert tuple(msg["owner_prefixes"]) == OWNER_PREFIXES
    assert "lib_register" in msg["import_only"] and "diag_report" in msg["owner_only"]


def test_report_hides_the_user_and_secrets(tmp_path, monkeypatch):
    """The report the person sends doesn't carry their user name (in any path form) or keys."""
    diag = fresh(tmp_path, monkeypatch)
    user = Path.home().name
    samples = [
        f"FileNotFoundError: [Errno 2] No such file: 'C:\\\\Users\\\\{user}\\\\Videos\\\\x.mp4'",  # repr of a path
        f"C:\\Users\\{user}\\AppData\\Local\\x.log",
        f"c:/users/{user.lower()}/Downloads/y.txt",
        f"file:///C:%5CUsers%5C{user}%5Cz",
        "Authorization: Bearer vt_abcdefghijklmnopqrstuvwxyz0123",
        "Cookie: vt_s=abcdef123456; other=1",
        "https://hooks.slack.com/services/T000/B000/supersecretvalue",
        "https://x.test/api?token=abc123&b=2",
    ]
    out = diag.scrub("\n".join(samples))
    assert user.lower() not in out.lower(), out
    for secret in ("abcdefghijklmnopqrstuvwxyz0123", "abcdef123456", "supersecretvalue", "abc123"):
        assert secret not in out, (secret, out)
    assert "b=2" in out and "other=1" in out  # what isn't secret stays
