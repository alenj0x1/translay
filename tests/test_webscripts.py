"""The interface's scripts share one global scope: a function declared in two of them replaces the other in silence
(the search colored its results like code because two scripts had a `highlight`)."""

import re
from collections import defaultdict
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web"
TOP = re.compile(r"^(?:async )?function\*? (\w+)|^(?:const|let|var|class) (\w+)", re.M)


def test_each_global_name_belongs_to_one_script():
    for page in WEB.glob("*.html"):
        where = defaultdict(set)
        for src in re.findall(r'<script[^>]*src="[^"]*?(js/[\w./-]+\.js)', page.read_text(encoding="utf-8")):
            for m in TOP.finditer((WEB / src).read_text(encoding="utf-8")):
                where[m[1] or m[2]].add(src)
        assert {k: sorted(v) for k, v in where.items() if len(v) > 1} == {}, page.name
        assert where or page.name not in ("index.html", "live.html"), f"no scripts were read from {page.name}"
