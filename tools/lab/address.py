"""Lab: does the revision address people properly? «tú» for the person being talked to (and for the generic «you»),
«ustedes» for the audience, for those watching the live stream and for a group.

address_cases.json: real sentences from the test videos (a conference live stream, podcasts, interviews, a news
show), each with the title, the three previous sentences, the next one, the translator's draft and what it calls for
(«tú» or «ustedes», labeled by hand reading the context). Revises each one with the previous rules (OLD) and those of
vt/revise.py, with the same model as the final pass, and counts how many end up with the requested form of address.
The classification is by words (ustedes, les, pueden… versus tú, te, puedes…) and each sentence is printed to read it.

    python tools/lab/address.py
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from vt import llm, revise  # noqa: E402

OLD = ("Keep names of people, nicknames, companies, products, models and code exactly as in the source; never "
       "translate a name. Address one listener with «{you}», but keep «{yall}» when the speaker talks to several "
       "people (all of you, you guys, listeners, an audience). Keep every idea of the source: do not drop, add or "
       "soften anything.")
OLD_ES = ("Use neutral Latin American Spanish, never words only used in Spain (vale as «okay», vosotros, cien por cien, "
          "coger, ordenador, móvil). Check gender and number agreement.")

PL = re.compile(r"\b(ustedes|les|los veo|vean|sepan|sigan|pueden|quieren|están|tienen|han|vieron|dirigieron|lanzaron|"
                r"compraron|construyeron|conectan|asistir pueden|se conectan|suscríbanse|díganos|hagan|miren|"
                r"escuchan|demuestran|van a)\b", re.I)
SG = re.compile(r"\b(tú|te|ti|tu|tus|contigo|puedes|quieres|estás|tienes|has|eres|sabes|vives|crees|piensas|"
                r"llevas|escuchas|imaginas|dedicas|haces|cuéntanos|dime|mira|pasa)\b", re.I)
VOS = re.compile(r"\b(os|vosotros|vuestr[oa]s?|\w+aros|\w+eros|\w+iros)\b", re.I)


def kind(t: str) -> str:
    p, s = bool(PL.search(t)), bool(SG.search(t))
    return "ustedes" if p and not s else "tú" if s and not p else "mixto" if p and s else "?"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="gemma4-e4b")
    ap.add_argument("--build", default="cuda")
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "labs" / "address")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    cases = json.loads((Path(__file__).with_name("address_cases.json")).read_text(encoding="utf-8"))
    exe = llm.ensure(a.build, ROOT / "data" / "labs" / "agent")
    srv = llm.Server(exe, llm.model_file(a.model), ctx=4096, gpu_layers=99)
    srv.start()
    variants = {"old": (OLD, OLD_ES), "new": (revise.RULES, revise.LANG_RULES["es"])}
    keep = revise.RULES, dict(revise.LANG_RULES)
    try:
        for name, (rules, es) in variants.items():
            revise.RULES, revise.LANG_RULES["es"] = rules, es
            for c in cases:
                msgs = revise.prompt(c["title"], c["before"], c["src"], c["draft"], "en", "es", after=c["after"])
                res = srv.chat(msgs, max_tokens=200, temperature=0.0, chat_template_kwargs={"enable_thinking": False})
                c[name] = revise.clean(res["text"], c["draft"]) or c["draft"]
        # the address step (vt/revise.address_prompt + plural_prompt) over the new revision
        for c in cases:
            c["who"] = ""
            c["step"] = c["new"]
            hint = revise.several(c["src"])
            if hint:
                if hint == "ask":
                    res = srv.chat(revise.address_prompt(c["title"], c["before"], c["src"], c["after"]), max_tokens=4,
                                   temperature=0.0, chat_template_kwargs={"enable_thinking": False})
                    c["who"] = res["text"].strip().split()[0].upper() if res["text"].strip() else ""
                else:
                    c["who"] = "GROUP"
                if revise.is_group(c["who"]):
                    res = srv.chat(revise.plural_prompt(c["src"], c["new"], "es"), max_tokens=200, temperature=0.0,
                                   chat_template_kwargs={"enable_thinking": False})
                    t = revise.clean(res["text"], c["new"])
                    c["raw"] = t  # the rewrite as is, to see the ones the safeguard discards
                    c["step"] = t if t and revise.plural_only(c["new"], t) else c["new"]
    finally:
        revise.RULES, revise.LANG_RULES = keep
        srv.stop()
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "results.json").write_text(json.dumps(cases, ensure_ascii=False, indent=1), encoding="utf-8")
    summary = {}
    who = {}
    for c in cases:
        k = who.setdefault(c["want"], {})
        k[c["who"] or "-"] = k.get(c["who"] or "-", 0) + 1
    summary["who"] = who
    for name in ("draft", "old", "new", "step"):
        got = [kind(c[name]) for c in cases]
        summary[name] = {
            "ustedes_ok": sum(g == "ustedes" for g, c in zip(got, cases) if c["want"] == "ustedes"),
            "tú_ok": sum(g == "tú" for g, c in zip(got, cases) if c["want"] == "tú"),
            "vosotros": sum(bool(VOS.search(c[name])) for c in cases)}
    n = {w: sum(c["want"] == w for c in cases) for w in ("ustedes", "tú")}
    for c in cases:
        if c["step"] != c["new"] or kind(c["step"]) != c["want"]:
            print(f"[{c['want']} / {c['who'] or '-'}] {c['src'][:140]}\n   new:  {c['new'][:140]}\n   step: {c['step'][:140]}")
    print(json.dumps({"cases": n, **summary}, ensure_ascii=False))


if __name__ == "__main__":
    main()
