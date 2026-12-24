"""Releases a version: new number, changelog, commit and tag.

    python scripts/release.py 1.1.0            # does everything
    python scripts/release.py 1.1.0 --dry-run  # only shows what it would do
    python scripts/release.py --next           # suggests the number from the commits

Steps:
  1. Checks that the tree is clean, that nothing is left without translating (tools/language_guard.py and
     tools/i18n.py), that the full run of tests/e2e/run.py approved this commit (tests/e2e/.record.json) and that
     «Unreleased» (CHANGELOG.md) and its Spanish section (CHANGELOG.es.md) say something.
  2. Changes the version in vt/__init__.py, docs/package.json and the desktop app (desktop/package.json, Cargo.toml,
     Cargo.lock and tauri.conf.json).
  3. Turns those sections into «## <version> · <date>» (without leaving an empty section above).
  4. Commit «chore(release): v<version>» and annotated tag v<version> with the notes.

It doesn't push: review and then `git push --follow-tags`.
"""

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# each changelog with the title of its section of unreleased changes
CHANGELOGS = [(ROOT / "CHANGELOG.md", "## Unreleased"), (ROOT / "CHANGELOG.es.md", "## Sin publicar")]  # language-guard: ok
INIT = ROOT / "vt" / "__init__.py"
PACKAGES = [ROOT / "docs" / "package.json", ROOT / "desktop" / "package.json", ROOT / "desktop" / "src-tauri" / "tauri.conf.json"]
CARGO = ROOT / "desktop" / "src-tauri" / "Cargo.toml"
CARGO_LOCK = ROOT / "desktop" / "src-tauri" / "Cargo.lock"


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True,
                          encoding="utf-8").stdout.strip()


def e2e_missing(record: Path, head: str) -> str:
    """Why this commit can't be released yet: the full e2e run didn't approve it ("" if it did)."""
    try:
        done = json.loads(record.read_text(encoding="utf-8")).get("commit")
    except (OSError, ValueError):
        done = None
    if done == head:
        return ""
    return (f"The last approved full e2e run is of {done[:7] if done else 'no commit'}, not of {head[:7]}: "
            "run python tests/e2e/run.py and release when it passes.")


def current() -> str:
    return re.search(r'__version__\s*=\s*"([^"]+)"', INIT.read_text(encoding="utf-8"))[1]


def suggest() -> str:
    """Semantic versioning from the commits since the last tag."""
    major, minor, patch = map(int, current().split("."))
    try:
        since = git("describe", "--tags", "--abbrev=0")
        log = git("log", f"{since}..HEAD", "--format=%s%n%b")
    except subprocess.CalledProcessError:
        log = git("log", "--format=%s%n%b")
    if re.search(r"^[a-z]+(\(.+\))?!:|^BREAKING CHANGE:", log, re.M):
        return f"{major + 1}.0.0"
    if re.search(r"^feat(\(.+\))?:", log, re.M):
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def main() -> int:
    # the Windows console uses cp1252 by default: the notes and messages carry «→», accents and quotes that don't
    # fit there and would make print fail halfway through the release
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("version", nargs="?", help="x.y.z")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--next", action="store_true", help="suggest the next version and exit")
    a = ap.parse_args()

    if a.next:
        print(suggest())
        return 0
    if not a.version or not re.fullmatch(r"\d+\.\d+\.\d+", a.version):
        ap.error("give the version as x.y.z (or use --next)")
    if git("status", "--porcelain"):
        sys.exit("There are uncommitted changes: commit them before releasing.")
    for check in (["tools/language_guard.py", "repo", "."], ["tools/i18n.py", "--check"]):
        if subprocess.run([sys.executable, *check], cwd=ROOT).returncode:
            sys.exit("There are texts without translating: fix them before releasing.")
    if why := e2e_missing(ROOT / "tests" / "e2e" / ".record.json", git("rev-parse", "HEAD")):
        if not a.dry_run:
            sys.exit(why)
        print(f"Note: {why}\n")
    if a.version in git("tag", "--list", f"v{a.version}"):
        sys.exit(f"The tag v{a.version} already exists.")

    today = dt.date.today().isoformat()
    updated = []
    for path, heading in CHANGELOGS:
        text = path.read_text(encoding="utf-8")
        m = re.search(rf"^{heading}\n(.*?)(?=^## |\Z)", text, re.M | re.S)
        if not m:
            sys.exit(f"{path.name} has no «{heading[3:]}» section.")
        notes = m[1].strip()
        if not notes:
            sys.exit(f"«{heading[3:]}» is empty: write the changes in {path.name} before releasing.")
        # the section becomes the version: no empty «Unreleased» stays above what is released
        updated.append((path, text[:m.start()] + f"## {a.version} · {today}\n\n{notes}\n\n" + text[m.end():], notes))
    notes = updated[0][2]  # the tag carries the English notes
    print(f"{current()} → {a.version} ({today})\n\n{notes}\n")
    if a.dry_run:
        print("(--dry-run: nothing changed)")
        return 0

    for path, text, _ in updated:
        path.write_text(text, encoding="utf-8")
    INIT.write_text(re.sub(r'__version__\s*=\s*"[^"]+"', f'__version__ = "{a.version}"',
                           INIT.read_text(encoding="utf-8")), encoding="utf-8")
    for pkg_path in PACKAGES:
        pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
        pkg["version"] = a.version
        pkg_path.write_text(json.dumps(pkg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    CARGO.write_text(re.sub(r'(?m)^version = "[^"]+"', f'version = "{a.version}"', CARGO.read_text(encoding="utf-8"), count=1),
                     encoding="utf-8")
    CARGO_LOCK.write_text(re.sub(r'(name = "translay"\nversion = )"[^"]+"', rf'\g<1>"{a.version}"',
                                 CARGO_LOCK.read_text(encoding="utf-8")), encoding="utf-8")

    git("add", *(str(p) for p, _ in CHANGELOGS), str(INIT), *(str(p) for p in PACKAGES), str(CARGO), str(CARGO_LOCK))
    git("commit", "-m", f"chore(release): v{a.version}")
    git("tag", "-a", f"v{a.version}", "-m", f"Translay {a.version}\n\n{notes}")
    print(f"Done: commit and tag v{a.version}. To publish it: git push --follow-tags")
    return 0


if __name__ == "__main__":
    sys.exit(main())
