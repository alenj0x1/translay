"""Code structure: nothing gets silently overwritten.

A class with two methods of the same name keeps the last one without warning (vt/session.py had
_next_dub twice). Session is assembled from parts (vt/session_*.py): a method repeated across them
would also hide another depending on the inheritance order.
"""

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def test_no_class_defines_a_method_twice():
    repeated = []
    for f in sorted((ROOT / "vt").glob("*.py")):
        for cls in (n for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))) if isinstance(n, ast.ClassDef)):
            seen = set()
            for n in cls.body:
                if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                # @x.setter / @x.deleter repeat the name on purpose
                if any(isinstance(d, ast.Attribute) and d.attr in ("setter", "deleter") for d in n.decorator_list):
                    continue
                if n.name in seen:
                    repeated.append(f"{f.name}: {cls.name}.{n.name}")
                seen.add(n.name)
    assert not repeated, repeated


def test_session_parts_do_not_shadow_each_other():
    from vt.session import Session

    owners: dict[str, str] = {}
    clash = []
    for part in Session.__mro__[:-1]:  # Session and its parts, without object
        for name, value in vars(part).items():
            if name.startswith("__") or not callable(value) and not isinstance(value, property):
                continue
            if name in owners:
                clash.append(f"{name}: {owners[name]} y {part.__name__}")
            owners[name] = part.__name__
    assert not clash, clash
    assert {"DubMixin", "ImportMixin", "AgentMixin", "LibraryMixin", "AdminMixin", "EditMixin"} <= {c.__name__ for c in Session.__mro__}
