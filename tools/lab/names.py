"""Lab: ¿los nombres que se dicen en voz alta quedan bien escritos aunque no estén en el título?

Whisper escribe mal los nombres que no conoce («Potato» por poteto, «Omnigens» por Omnigent, «Osterhout» por
Ousterhout). vt/names.py junta los nombres del video (descripción, etiquetas y capítulos de YouTube, glosario, texto en
pantalla). Este lab mide dos lugares donde usarlos, el prompt de Whisper (descartado: escribe nombres que nadie dijo) y
la revisión de la pasada final (el que usa la app), con frases reales de la biblioteca (names_gold.json: cada nombre dicho, revisado a mano) y cuenta cuántos quedan mal antes
(solo el título, como hasta ahora) y después, y cuántos nombres de la lista aparecen donde no se dijeron (precisión).

Etapas (cada una lee lo que dejó la anterior en --out):

    list     sin GPU: qué nombres saca vt/names.py de cada video y cuántos de los dichos encuentra
    asr      Whisper sobre el audio de cada frase con nombre y de frases de control (sin nombres), con el prompt del
             streaming (vt/streaming.StreamingTranscriber._prompt): título solo contra título + nombres
    silence  clips sin voz (tools/lab/langs_silence.py) con y sin nombres en el prompt: ¿inventa nombres?
    revise   la revisión (vt/revise.prompt) con el modelo de la pasada final: sin nombres, con nombres, y con nombres
             sobre el texto que dio Whisper con nombres (las dos cosas juntas)

    python tools/lab/names.py list
    python tools/lab/names.py asr      # GPU: ~2 min
    python tools/lab/names.py silence  # GPU: ~1 min
    python tools/lab/names.py revise   # GPU: ~5 min

La descripción de los videos ya descargados se lee de los .info.json de yt-dlp en --info (yt-dlp --skip-download
--write-info-json); los videos nuevos la guardan al descargarse (vt/youtube.py).
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from vt import names as nm  # noqa: E402
from vt import revise  # noqa: E402

SR = 16000
GOLD = Path(__file__).with_name("names_gold.json")
LIB = Path.home() / "Videos" / "Translay"
CONTROLS = 10  # frases sin nombres por video


def norm_tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", (text or "").lower())


def hit(text: str, name: str, also: list[str] | None = None) -> bool:
    """El nombre está escrito bien (sin importar mayúsculas, espacios ni guiones: «P-Stack» = pstack, «Ram Cloud» =
    RAMCloud), como palabra entera («Reynolds» no es Reynold)."""
    toks = norm_tokens(text)
    targets = {"".join(norm_tokens(name))} | set(also or [])
    for n in (1, 2, 3):
        for i in range(len(toks) - n + 1):
            if "".join(toks[i:i + n]) in targets:
                return True
    return False


def load_meta(vid: str, info: Path, lib: Path) -> dict:
    meta = nm.load_meta(lib / "youtube", f"yt_{vid}")
    f = info / f"{vid}.info.json"
    if f.exists():
        d = json.loads(f.read_text(encoding="utf-8"))
        meta.update(description=d.get("description") or "", tags=d.get("tags") or [],
                    chapters=[{"t": c.get("start_time", 0), "title": c.get("title", "")} for c in d.get("chapters") or []],
                    channel=d.get("channel") or meta.get("channel", ""))
        meta.setdefault("title", d.get("title") or "")
    return meta


def load_video(vid: str, a) -> dict:
    tr = json.loads((a.lib / "transcripts" / f"yt_{vid}.json").read_text(encoding="utf-8"))
    segs = sorted(tr["segments"], key=lambda s: s["start"])
    meta = load_meta(vid, a.info, a.lib)
    title = tr.get("name") or meta.get("title") or ""
    screen_f = a.lib / "transcripts" / f"yt_{vid}.screen.json"
    screen = json.loads(screen_f.read_text(encoding="utf-8")) if screen_f.exists() else None
    text = " ".join(s["text"] for s in segs)
    live = nm.gather(meta)  # lo que hay al reconocer (sin texto en pantalla ni transcripción)
    final = nm.gather(meta, screen=screen, transcript=text)[:nm.REVISE_MAX]
    return {"vid": vid, "title": title, "channel": meta.get("channel", ""), "segs": segs,
            "by_id": {s["id"]: s for s in segs}, "live": live, "final": final,
            "whisper": for_whisper(live, title), "media": a.lib / "youtube" / f"{vid}.m4a"}


def for_whisper(names: list[str], title: str = "", limit: int = 160,
                common: frozenset[str] | None = None) -> str:
    """Los nombres para el prompt de Whisper: los que no son palabras comunes ni están ya en el título, hasta `limit`
    caracteres."""
    low = title.lower()
    picked: list[str] = []
    size = 0
    for n in names:
        if n.lower() in low or nm.plain(n, common) or size + len(n) + 2 > limit:
            continue
        picked.append(n)
        size += len(n) + 2
    return ", ".join(picked)


def prompt_with(st, names: str) -> str | None:
    """El prompt del streaming con los nombres entre el título y el contexto (solo se prueba aquí: Whisper escribía
    nombres que nadie dijo)."""
    p = st._prompt()
    if not names:
        return p
    return f"{st.hint}. {names}. " + (p or "")[len(st.hint) + 2:] if st.hint else f"{names}. {p or ''}".strip()


def controls(v: dict, gold_ids: set[int]) -> list[int]:
    """Frases sin nombres: sin palabras con mayúscula salvo la primera y «I», de 6 palabras o más, repartidas."""
    ok = []
    for s in v["segs"]:
        toks = s["text"].split()
        if s["id"] in gold_ids or len(toks) < 6 or s["end"] - s["start"] > 14:
            continue
        if any(t[0].isupper() and not re.match(r"^I('|$|,)", t) for t in toks[1:]):
            continue
        ok.append(s["id"])
    step = max(1, len(ok) // CONTROLS)
    return ok[::step][:CONTROLS]


def clip(path: Path, t0: float, t1: float) -> np.ndarray:
    out = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, t0):.2f}", "-t", f"{t1 - t0:.2f}", "-i", str(path),
                          "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(out, np.float32).copy()


def context(v: dict, sid: int) -> str:
    before = [s["text"] for s in v["segs"] if s["start"] < v["by_id"][sid]["start"]]
    return " ".join(before)[-200:]


def inserted(text: str, base: str, src_names: set[str], listed: list[str]) -> list[str]:
    """Nombres de la lista que aparecen en `text` sin haberse dicho (ni estar en `base`, lo que salía sin nombres)."""
    return [n for n in listed if n.lower() not in src_names and hit(text, n) and not hit(base, n)]


# ---------------------------------------------------------------------------------------------------------- list
def stage_list(a, gold):
    rows = []
    for vid, occ in gold.items():
        v = load_video(vid, a)
        said = sorted({o["name"] for o in occ})
        in_live = [n for n in said if any(hit(x, n) for x in v["live"]) or hit(v["title"], n) or hit(v["channel"], n)]
        in_final = [n for n in said if any(hit(x, n) for x in v["final"]) or hit(v["title"], n) or hit(v["channel"], n)]
        rows.append({"vid": vid, "title": v["title"], "live": v["live"], "final": v["final"], "whisper": v["whisper"],
                     "said": said, "in_live": in_live, "in_final": in_final})
        print(f"\n=== {vid} {v['title'][:70]}")
        print(f"  Whisper ({len(v['whisper'])} car.): {v['whisper']}")
        print(f"  revisión: {', '.join(v['final'])}")
        print(f"  dichos {len(said)}: en Whisper/título {len(in_live)}, en la revisión {len(in_final)}; "
              f"faltan: {', '.join(n for n in said if n not in in_final) or '—'}")
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "list.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")


# ----------------------------------------------------------------------------------------------------------- asr
def stage_asr(a, gold):
    from vt.asr import WhisperASR
    from vt.streaming import StreamingTranscriber

    asr = WhisperASR(a.model, device=a.device, compute_type=a.compute)
    asr.warmup()
    res = []
    t0 = time.time()
    for vid, occ in gold.items():
        v = load_video(vid, a)
        gold_ids = {o["seg"] for o in occ}
        ids = sorted(gold_ids) + controls(v, gold_ids)
        for sid in ids:
            s = v["by_id"][sid]
            pcm = clip(v["media"], s["start"] - 0.2, s["end"] + 0.3)
            out = {}
            for cond, names in (("title", ""), ("heard", v["whisper"])):
                st = StreamingTranscriber(asr, language="en", hint=v["title"])
                st.context = context(v, sid)
                prompt = prompt_with(st, names)
                out[cond] = "".join(w.text for w in asr.transcribe(pcm, prompt, "en")).strip()
            res.append({"vid": vid, "seg": sid, "control": sid not in gold_ids, "stored": s["text"], **out,
                        "names": [o for o in occ if o["seg"] == sid]})
        print(f"  {vid}: {len(ids)} frases ({time.time() - t0:.0f} s)", flush=True)
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "asr.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    report_asr(a, gold, res)


def report_asr(a, gold, res):
    lists = {vid: load_video(vid, a) for vid in gold}
    tot = {"occ": 0, "listed": 0, "wrong_title": 0, "wrong_names": 0, "fixed": 0, "broken": 0, "wrong_listed_title": 0,
           "wrong_listed_names": 0, "ins_title": 0, "ins_names": 0, "controls": 0, "segs": 0}
    lines = []
    for r in res:
        v = lists[r["vid"]]
        listed = [n.strip() for n in v["whisper"].split(",") if n.strip()]
        src = {o["name"].lower() for o in r["names"]}
        ins = inserted(r["heard"], r["title"], src, listed)
        tot["segs"] += 1
        tot["controls"] += r["control"]
        tot["ins_names"] += len(ins)
        if ins:
            lines.append(f"  INSERTA {ins} [{r['vid']}#{r['seg']}] «{r['heard']}» (sin nombres: «{r['title']}»)")
        for o in r["names"]:
            ok_t, ok_n = hit(r["title"], o["name"], o.get("also")), hit(r["heard"], o["name"], o.get("also"))
            in_list = any(hit(x, o["name"]) for x in listed) or hit(v["title"], o["name"])
            tot["occ"] += 1
            tot["listed"] += in_list
            tot["wrong_title"] += not ok_t
            tot["wrong_names"] += not ok_n
            tot["fixed"] += ok_n and not ok_t
            tot["broken"] += ok_t and not ok_n
            if in_list:
                tot["wrong_listed_title"] += not ok_t
                tot["wrong_listed_names"] += not ok_n
            if ok_t != ok_n:
                lines.append(f"  {'ARREGLA' if ok_n else 'ROMPE  '} {o['name']} [{r['vid']}#{r['seg']}] "
                             f"«{r['title']}» → «{r['heard']}»")
    print("\n".join(lines))
    print(f"\nWhisper, {tot['occ']} nombres dichos en {tot['segs'] - tot['controls']} frases "
          f"(+{tot['controls']} frases de control sin nombres):")
    print(f"  mal escritos: solo título {tot['wrong_title']} → con nombres {tot['wrong_names']} "
          f"(arregla {tot['fixed']}, rompe {tot['broken']})")
    print(f"  de los {tot['listed']} que están en la lista o el título: {tot['wrong_listed_title']} → "
          f"{tot['wrong_listed_names']}")
    print(f"  nombres insertados donde no se dijeron: {tot['ins_names']}")
    (a.out / "asr_summary.json").write_text(json.dumps(tot, indent=1), encoding="utf-8")


# ------------------------------------------------------------------------------------------------------- silence
def stage_silence(a, gold):
    from langs_silence import clips

    from vt.asr import WhisperASR
    from vt.streaming import StreamingTranscriber
    from vt.vad import EnergyVAD, FRAME

    asr = WhisperASR(a.model, device=a.device, compute_type=a.compute)
    asr.warmup()
    data = clips()
    vids = [v for v in ("Yp_u1NpbkJg", "bmSAYlu0NcY", "114i2Kz-LZA", "MN9dGgmLyso") if v in gold]
    tot = {"clips": 0, "text_title": 0, "text_names": 0, "names_raw": 0, "names_vad": 0}
    found = []
    for vid in vids:
        v = load_video(vid, a)
        listed = [n.strip() for n in v["whisper"].split(",") if n.strip()]
        for label, pcm in data:
            flags = EnergyVAD().process(pcm)
            out = {}
            for cond, names in (("title", ""), ("names", v["whisper"])):
                st = StreamingTranscriber(asr, language="en", hint=v["title"])
                ws = asr.transcribe(pcm, prompt_with(st, names), "en")
                # como el streaming: se descartan las palabras donde el detector de voz no oyó nada
                kept = [w for w in ws if flags[max(0, int((w.start - 0.2) * SR / FRAME)):
                                              int((w.end + 0.2) * SR / FRAME) + 1].any()]
                out[cond] = ("".join(w.text for w in ws).strip(), "".join(w.text for w in kept).strip())
            tot["clips"] += 1
            tot["text_title"] += bool(out["title"][0])
            tot["text_names"] += bool(out["names"][0])
            raw = [n for n in listed if hit(out["names"][0], n)]
            vad = [n for n in listed if hit(out["names"][1], n)]
            tot["names_raw"] += bool(raw)
            tot["names_vad"] += bool(vad)
            if raw or out["names"][0]:
                found.append({"vid": vid, "clip": label, "title": out["title"][0], "names": out["names"][0],
                              "after_vad": out["names"][1], "listed": raw})
        print(f"  {vid}: {tot}", flush=True)
    for f in found:
        print(f"  [{f['vid']}] {f['clip']}: título «{f['title']}» · nombres «{f['names']}» → tras VAD «{f['after_vad']}»"
              f"{' NOMBRE ' + str(f['listed']) if f['listed'] else ''}")
    print(f"\n{tot['clips']} clips sin voz: con texto {tot['text_title']} (título) → {tot['text_names']} (nombres); "
          f"con un nombre de la lista: {tot['names_raw']} ({tot['names_vad']} tras el detector de voz)")
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "silence.json").write_text(json.dumps({"total": tot, "found": found}, ensure_ascii=False, indent=1),
                                        encoding="utf-8")


# -------------------------------------------------------------------------------------------------------- revise
def stage_revise(a, gold):
    from vt import llm

    asr = {(r["vid"], r["seg"]): r for r in json.loads((a.out / "asr.json").read_text(encoding="utf-8"))}
    exe = llm.ensure(a.build, a.agent_root)
    srv = llm.Server(exe, llm.model_file(a.llm), ctx=4096, gpu_layers=99)
    srv.start()
    res = []
    try:
        for vid in gold:
            v = load_video(vid, a)
            title = v["title"] + (f" ({v['channel']})" if v["channel"] else "")  # como Fitter._revise
            for (rv, sid), r in asr.items():
                if rv != vid:
                    continue
                s = v["by_id"][sid]
                i = v["segs"].index(s)
                before = [x["text"] for x in v["segs"][max(0, i - revise.CONTEXT):i]]
                after = [x["text"] for x in v["segs"][i + 1:i + 1 + revise.AFTER]]
                draft = (s.get("rev") or {}).get("draft") or s.get("translation") or ""
                if not draft:
                    continue
                out = {}
                for cond, src, names in (("none", s["text"], None), ("names", s["text"], v["final"]),
                                         ("both", r["heard"] or s["text"], v["final"])):
                    msgs = revise.prompt(title, before, src, draft, "en", "es", after=after, names=names)
                    ans = srv.chat(msgs, max_tokens=200, temperature=0.0,
                                   chat_template_kwargs={"enable_thinking": False})["text"]
                    out[cond] = revise.clean(ans, draft) or draft
                res.append({"vid": vid, "seg": sid, "control": r["control"], "src": s["text"], "asr_names": r["heard"],
                            "draft": draft, **out, "said": [o for o in gold[vid] if o["seg"] == sid]})
            print(f"  {vid}: {sum(1 for x in res if x['vid'] == vid)} frases", flush=True)
    finally:
        srv.stop()
    (a.out / "revise.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    report_revise(a, gold, res)


def report_revise(a, gold, res):
    lists = {vid: load_video(vid, a)["final"] for vid in gold}
    conds = ("draft", "none", "names", "both")
    wrong = dict.fromkeys(conds, 0)
    ins = dict.fromkeys(conds, 0)
    occ = 0
    lines = []
    for r in res:
        listed = lists[r["vid"]]
        src = {o["name"].lower() for o in r["said"]}
        for c in conds[1:]:
            got = inserted(r[c], r["draft"] + " " + r["none"], src, listed)
            ins[c] += len(got)
            if got and c != "none":
                lines.append(f"  INSERTA ({c}) {got} [{r['vid']}#{r['seg']}] «{r['src']}» → «{r[c]}»")
        for o in r["said"]:
            occ += 1
            oks = {c: hit(r[c], o["name"], o.get("also")) for c in conds}
            for c in conds:
                wrong[c] += not oks[c]
            if len(set(oks.values())) > 1:
                lines.append(f"  {o['name']} [{r['vid']}#{r['seg']}] " + " · ".join(
                    f"{c}:{'ok' if oks[c] else 'MAL'}" for c in conds) + f"\n      «{r['src']}» → «{r['names']}»")
    print("\n".join(lines))
    print(f"\nTraducción final, {occ} nombres dichos: mal escritos en el borrador {wrong['draft']}, revisión sin nombres "
          f"{wrong['none']}, con nombres {wrong['names']}, con nombres en Whisper y en la revisión {wrong['both']}")
    print(f"  nombres insertados donde no se dijeron: sin nombres {ins['none']}, con nombres {ins['names']}, "
          f"las dos {ins['both']}")
    (a.out / "revise_summary.json").write_text(json.dumps({"occ": occ, "wrong": wrong, "inserted": ins}, indent=1),
                                               encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("stage", choices=["list", "asr", "silence", "revise", "report"])
    ap.add_argument("--lib", type=Path, default=LIB, help="biblioteca con transcripts/ y youtube/ (solo se lee)")
    ap.add_argument("--info", type=Path, default=ROOT / "data" / "labs" / "names" / "info",
                    help="carpeta con los .info.json de yt-dlp (descripción, etiquetas y capítulos)")
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "labs" / "names")
    ap.add_argument("--model", default="large-v3-turbo")
    ap.add_argument("--compute", default="float16")
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--llm", default="gemma4-e4b")
    ap.add_argument("--build", default="cuda")
    ap.add_argument("--agent-root", type=Path, default=ROOT / "data" / "labs" / "agent")
    ap.add_argument("--videos", nargs="*", help="solo estos videos")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    gold = json.loads(GOLD.read_text(encoding="utf-8"))["videos"]
    if a.videos:
        gold = {k: v for k, v in gold.items() if k in a.videos}
    if a.stage == "report":
        report_asr(a, gold, json.loads((a.out / "asr.json").read_text(encoding="utf-8")))
        if (a.out / "revise.json").exists():
            report_revise(a, gold, json.loads((a.out / "revise.json").read_text(encoding="utf-8")))
        return
    {"list": stage_list, "asr": stage_asr, "silence": stage_silence, "revise": stage_revise}[a.stage](a, gold)


if __name__ == "__main__":
    main()
