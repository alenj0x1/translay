"""The check that keeps the code in English (tools/language_guard.py)."""

import importlib.util
import json
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("language_guard", Path(__file__).parents[1] / "tools" / "language_guard.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


@pytest.mark.parametrize("text", ["formato no admitido", "Origen no permitido", "video no encontrado", "Se cerró la ventana",
                                  "esto se guarda en la carpeta", "¿Seguro?", "Solo en la cola", "guarda el archivo antes de cerrar"])
def test_spanish_is_found(text):
    assert guard.spanish(text)


@pytest.mark.parametrize("text", ["the video was deleted", "a new copy once", "sin(x) and cos(x)", "a note about «cola»", "no error",
                                  "Error: no such file", "an a la carte menu", "avocado", "#transcript .el-copy", "English | [Español](README.es.md)", ""])
def test_english_is_not(text):
    assert not guard.spanish(text)


def project(root: Path, **conf) -> "guard.Project":
    (root / guard.PROJECT).write_text(json.dumps(conf), "utf-8")
    return guard.Project(root)


def test_a_file_is_read_by_its_kind(tmp_path):
    p = project(tmp_path, samples=["words.py"], allow=["old/*"], allow_text=["en cola"])
    py = 'x = 1  # guarda la carpeta\ny = "video no encontrado"\nz = "en cola"\nw = "carpeta"  # language-guard: ok\n'
    assert [n for n, _ in p.find("a.py", py)] == [1, 2]
    assert [n for n, _ in p.find("words.py", py)] == [1]
    assert p.find("old/a.py", py) == [] and p.find("web/i18n/es.json", '"a": "carpeta nueva"') == []
    assert [n for n, _ in p.find("web/i18n.ts", "// abre la carpeta\nconst a = 'carpeta nueva';")] == [1]
    assert [n for n, _ in p.find("a.py", py, {2})] == [2]


def test_without_its_file_a_project_only_has_its_comments_and_documentation_checked(tmp_path):
    p = guard.Project(tmp_path)
    assert p.find("a.js", "const a = 'carpeta nueva';") == []
    assert p.find("a.js", "// abre la carpeta") and p.find("README.md", "Abre la carpeta nueva")


def test_this_repository_is_in_english():
    assert guard.main(["repo", str(Path(__file__).parents[1])]) == 0
