"""scripts/release.py doesn't release a commit that the full e2e run didn't approve."""

import importlib.util
import json
from pathlib import Path

spec = importlib.util.spec_from_file_location("release", Path(__file__).resolve().parents[1] / "scripts" / "release.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


def test_only_a_commit_with_its_full_e2e_run(tmp_path):
    rec, head = tmp_path / ".record.json", "a" * 40
    assert release.e2e_missing(rec, head)  # never run
    rec.write_text("{roto", encoding="utf-8")
    assert release.e2e_missing(rec, head)
    rec.write_text(json.dumps({"commit": "b" * 40}), encoding="utf-8")  # approved another commit
    assert "bbbbbbb" in release.e2e_missing(rec, head)
    rec.write_text(json.dumps({"commit": head}), encoding="utf-8")
    assert release.e2e_missing(rec, head) == ""


def test_a_run_only_approves_the_commit_it_started_with():
    spec = importlib.util.spec_from_file_location("e2e_harness", Path(__file__).parent / "e2e" / "harness.py")
    harness = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(harness)
    a, b = {"commit": "a", "dirty": False}, {"commit": "b", "dirty": False}
    assert harness.untouched(a, dict(a))
    assert not harness.untouched(a, b)  # a commit was made while it was running
    assert not harness.untouched({**a, "dirty": True}, a) and not harness.untouched(a, {**a, "dirty": True})
