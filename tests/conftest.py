"""The tests don't depend on the Windows language of whoever runs them: the "system" is in
Spanish, like the app as always."""

import pytest


@pytest.fixture(autouse=True)
def _system_language_es(monkeypatch):
    from vt import langs

    monkeypatch.setattr(langs, "system", lambda: "es")
    langs.set_ui("es")
    langs.set_target("es")
    yield
    langs.set_ui("es")
    langs.set_target("es")
