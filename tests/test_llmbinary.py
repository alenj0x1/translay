"""The agent's llama-server outside Windows: the installed one (TRANSLAY_LLAMA_SERVER or the one on the PATH) instead
of the official zips, which are Windows only (the Docker image brings one compiled with CUDA)."""

import sys

import pytest

from vt import llm


def test_variable_gana(monkeypatch, tmp_path):
    exe = tmp_path / "llama-server"
    monkeypatch.setenv("TRANSLAY_LLAMA_SERVER", str(exe))
    assert llm.installed() == exe
    assert llm.ensure("vulkan", tmp_path) == exe  # downloads nothing, whatever the build
    assert llm.ensure("cpu", tmp_path) == exe
    assert not (tmp_path / "runtime").exists()


def test_path_outside_windows(monkeypatch, tmp_path):
    monkeypatch.delenv("TRANSLAY_LLAMA_SERVER", raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(llm.shutil, "which", lambda name: "/usr/local/bin/llama-server" if name == "llama-server" else None)
    assert llm.installed().as_posix() == "/usr/local/bin/llama-server"  # on Windows, Path uses backslashes


def test_no_binary_outside_windows_does_not_download_the_windows_one(monkeypatch, tmp_path):
    monkeypatch.delenv("TRANSLAY_LLAMA_SERVER", raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(llm.shutil, "which", lambda name: None)
    monkeypatch.setattr(llm, "_download", lambda *a, **k: pytest.fail("no debe bajar el zip de Windows"))
    with pytest.raises(RuntimeError, match="TRANSLAY_LLAMA_SERVER"):
        llm.ensure("cpu", tmp_path)


def test_on_windows_without_the_variable_uses_the_releases(monkeypatch, tmp_path):
    monkeypatch.delenv("TRANSLAY_LLAMA_SERVER", raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    assert llm.installed() is None
    exe = llm.build_dir(tmp_path, "cpu") / "llama-server.exe"
    exe.parent.mkdir(parents=True)
    exe.touch()
    assert llm.ensure("cpu", tmp_path) == exe
