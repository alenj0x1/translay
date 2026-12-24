"""Generates the documentation's reference data from the code.

What the documentation shows as a table (command line options, preferences, webhook events, API routes, export types
and the version) is read straight from `vt/` with `ast`, without importing the modules (no GPU, torch or
faster-whisper needed); only `vt/langs.py` and `vt/i18n.py` are loaded, which are data. So those tables never go
stale: when the code changes, the documentation changes as it is built.

    python docs/scripts/gen_reference.py          # writes docs/src/data/*.json (English) and *.es.json (Spanish)

The texts are English in the code; the Spanish ones come from the interface's catalogue (web/i18n/es.json).
"""

import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VT = ROOT / "vt"
sys.path.insert(0, str(ROOT))
OUT = ROOT / "docs" / "src" / "data"

from vt import i18n, langs  # noqa: E402


def parse(name: str) -> ast.Module:
    return ast.parse((VT / name).read_text(encoding="utf-8"))


def summarize_module():
    """From vt/summarize.py, only the name of each model."""
    from types import SimpleNamespace
    for node in parse("summarize.py").body:
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "MODELS":
            return SimpleNamespace(MODELS={ast.literal_eval(k): SimpleNamespace(name=ast.literal_eval(v.args[0]))
                                           for k, v in zip(node.value.keys, node.value.values)})
    raise KeyError("MODELS is not in vt/summarize.py")


def llm_module():
    """From vt/llm.py, only the key and name of each of the agent's models (the options of Settings › Agent › Model)."""
    from types import SimpleNamespace
    for node in parse("llm.py").body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "MODELS":
            calls = node.value.generators[0].iter.elts
            return SimpleNamespace(MODELS={ast.literal_eval(c.args[0]): SimpleNamespace(name=ast.literal_eval(c.args[1]))
                                           for c in calls})
    raise KeyError("MODELS is not in vt/llm.py")


def evaluate(expr: ast.expr, env: dict):
    """An expression that is not a literal (e.g. a list built with `langs`), with nothing but `env`."""
    code = compile(ast.Expression(expr), "<vt>", "eval")
    return eval(code, {"__builtins__": {"sorted": sorted, "len": len}, **env})  # noqa: S307 — code from vt/


def literal(mod: ast.Module, name: str):
    """Value of a top level assignment (`NAME = <literal>`). If it is not a literal but only uses the language
    registry (`langs.…`), it is evaluated with it."""
    for node in mod.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            try:
                return ast.literal_eval(node.value)
            except ValueError:
                return evaluate(node.value, {"langs": langs, "summarize": summarize_module(), "llm": llm_module()})
    raise KeyError(f"{name} is not in the module")


def dict_keys(mod: ast.Module, name: str) -> list:
    """The keys of a top level dict, even if its values are not literals."""
    for node in mod.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return [ast.literal_eval(k) for k in node.value.keys]
    raise KeyError(f"{name} is not in the module")


def cli_options() -> list[dict]:
    """The `p.add_argument(...)` calls of vt/app.py. default: None when the performance profile decides it."""
    out = []
    for node in ast.walk(parse("app.py")):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "add_argument":
            flag = ast.literal_eval(node.args[0])
            kw = {k.arg: k.value for k in node.keywords}
            item = {"flag": flag}
            if "default" in kw:
                try:
                    item["default"] = ast.literal_eval(kw["default"])
                except ValueError:  # read from an environment variable
                    item["default"] = ""
            action = ast.literal_eval(kw["action"]) if "action" in kw else None
            if action == "version":
                continue
            if action == "store_true":
                item["default"] = False
                item["switch"] = True
            if "help" in kw:  # _t("text", models=…): the translators of vt/translate.py
                call = kw["help"]
                item["help"] = ast.literal_eval(call.args[0])
                if call.keywords:
                    item["models"] = " | ".join(dict_keys(parse("translate.py"), "MODELS"))
            out.append(item)
    return out


def texts(value, lang: str):
    """The same data with its texts in `lang`; {models} is filled in."""
    if isinstance(value, dict):
        out = {k: texts(v, lang) for k, v in value.items()}
        if "models" in out:
            out["help"] = out["help"].replace("{models}", out.pop("models"))
        return out
    return [texts(v, lang) for v in value] if isinstance(value, list) else i18n.tree(value, lang)


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    init = (VT / "__init__.py").read_text(encoding="utf-8")
    version = re.search(r'__version__\s*=\s*"([^"]+)"', init)[1]

    prefs = parse("prefs.py")
    sections = literal(prefs, "SECTIONS")
    schema = literal(prefs, "SCHEMA")
    details = literal(prefs, "DETAILS")
    for p in schema:
        p["group"], p["desc"] = details.get(p["key"], ("", ""))
    vault_prefs = literal(parse("vaults.py"), "VAULT_PREFS")

    events = parse("events.py")
    exporter = parse("exporter.py")
    auth = parse("auth.py")

    data = {
        "version": {"version": version},
        "cli": cli_options(),
        "prefs": {"sections": [dict(zip(("key", "title", "desc", "icon"), s)) for s in sections],
                  "schema": schema, "per_library": list(vault_prefs)},
        "events": {"catalog": [{"name": k, "desc": v} for k, v in literal(events, "CATALOG").items()],
                   "coalesce": sorted(literal(events, "COALESCE")),
                   "coalesce_s": literal(events, "COALESCE_S"),
                   "retries": list(literal(parse("webhooks.py"), "RETRIES"))},
        "exports": [{"kind": k, "name": v[0], "ext": v[1]} for k, v in literal(exporter, "KINDS").items()],
        "api": [{"method": m, "path": path, "notes": notes} for m, path, notes in literal(parse("api.py"), "ROUTES")],
        "access": {"modes": list(literal(auth, "MODES")), "perms": list(literal(auth, "PERMS")),
                   "session_days": literal(auth, "SESSION_DAYS")},
    }
    for name, value in data.items():
        for lang, file in (("en", f"{name}.json"), ("es", f"{name}.es.json")):
            body = json.dumps(texts(value, lang), ensure_ascii=False, indent=2)
            (OUT / file).write_text(body + "\n", encoding="utf-8")
    print(f"reference written to {OUT.relative_to(ROOT).as_posix()} (v{version})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
