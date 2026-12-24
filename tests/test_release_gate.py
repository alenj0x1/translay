"""scripts/release.py no libera un commit que la pasada completa de e2e no aprobó."""

import importlib.util
import json
from pathlib import Path

spec = importlib.util.spec_from_file_location("release", Path(__file__).resolve().parents[1] / "scripts" / "release.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


def test_only_a_commit_with_its_full_e2e_run(tmp_path):
    rec, head = tmp_path / ".record.json", "a" * 40
    assert release.e2e_missing(rec, head)  # nunca se corrió
    rec.write_text("{roto", encoding="utf-8")
    assert release.e2e_missing(rec, head)
    rec.write_text(json.dumps({"commit": "b" * 40}), encoding="utf-8")  # aprobó otro commit
    assert "bbbbbbb" in release.e2e_missing(rec, head)
    rec.write_text(json.dumps({"commit": head}), encoding="utf-8")
    assert release.e2e_missing(rec, head) == ""
