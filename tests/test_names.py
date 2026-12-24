"""Video names (vt/names.py): where they come from and how they reach the review."""
import json

from vt import names, revise

COMMON = frozenset({"agent", "cloud", "online", "code", "strange", "loop", "cursor", "talks", "google", "professor",
                    "science", "computer", "running", "login", "try", "about", "press", "university", "easy", "simple",
                    "closing", "thoughts", "engines", "hook", "logistics", "class", "welcome"})

DESC = ("Two of the people behind Databricks, Matei Zaharia and Reynold Xin, visit the studio. In this chat, Matei and "
        "Reynold tell swyx about Omnigent, LTAP and Lakebase.\n\n"
        "We ask how Omnigent works with Claude Code, Codex and Cursor. Matei explains it.\n\nTimestamps\n00:00 Hook\n01:12 Closing Thoughts and Agent Engines\n\n"
        "Rich Hickey, the author of Clojure, talks at Strange Loop.\nFollow @poteto on https://x.com/poteto\n")


def test_names_come_from_the_description_not_from_where_a_sentence_starts():
    got = names.gather({"description": DESC, "channel": "Latent Space"}, common=COMMON)
    low = [n.lower() for n in got]
    for want in ("matei zaharia", "reynold xin", "omnigent", "lakebase", "ltap", "claude code", "codex",
                 "rich hickey", "clojure", "poteto", "latent space"):
        assert want in low, want
    # words capitalized for starting a sentence or in a line of chapters aren't names
    for bad in ("from", "in", "we", "timestamps", "hook", "closing thoughts", "agent engines", "follow", "matei explains"):
        assert bad not in low, bad
    # «Matei» is only redundant if «Matei Zaharia» is there with the same points or more
    assert "rich" not in low


def test_a_hostile_description_does_not_freeze_the_app():
    """Thousands of "@" in a row: the email regular expression took minutes without releasing the other threads."""
    import time

    t0 = time.perf_counter()
    for text in ("@" * 5000, "a@" * 2500, "a@b" * 1700, "x" * 5000, "a.b@" * 1250, "0:" * 2500, "A-" * 2500, "A " * 2500):
        names.gather({"description": text, "tags": [text], "chapters": [{"t": 0, "title": text}]}, common=COMMON)
    assert time.perf_counter() - t0 < 3
    assert "acme" not in " ".join(names.gather({"description": "Write to hello@acme.com today"}, common=COMMON)).lower()


def test_chapters_and_tags_only_give_names():
    meta = {"description": "", "tags": ["programming languages", "Rich Hickey", "Clojure", "agile"],
            "chapters": [{"t": 0, "title": "Omnigent and the Agent Infrastructure Layer"},
                         {"t": 60, "title": "Databricks vs Snowflake"}, {"t": 90, "title": "Word2vec (CBOW, Skip-gram)"},
                         {"t": 99, "title": "Closing Thoughts"}]}
    low = [n.lower() for n in names.gather(meta, common=COMMON)]
    assert {"rich hickey", "clojure", "snowflake", "word2vec", "cbow"} <= set(low)
    assert "programming languages" not in low and "agile" not in low and "closing thoughts" not in low


def test_screen_text_keeps_nameplates_and_drops_ocr_noise():
    items = [{"kind": "text", "conf": 0.97, "text": t, "start": 0.0, "end": secs} for t, secs in (
        ("poteto", 300), ("Lauren Tan", 200), ("Lauren Tar", 30), ("tabricks", 100), ("Databricks", 100),
        ("Easy", 200), ("Persian poetry", 50), ("test_sharing_e2e", 60), ("LoginTry", 40), ("Matt", 5))]
    items += [{"kind": "text", "conf": 0.95, "text": "GrokBot team workshops", "start": 0, "end": 1}] * 3
    got = names.from_screen({"items": items}, transcript="it was easy and easy to do", common=COMMON)
    assert {"poteto", "Lauren Tan", "Databricks", "GrokBot"} <= set(got)
    for bad in ("Lauren Tar", "tabricks", "Easy", "Persian poetry", "test_sharing_e2e", "LoginTry", "Matt"):
        assert bad not in got, bad


def test_glossary_terms_with_capitals_are_names():
    got = names.gather({}, glossary=[{"src": "Jupyter Notebook", "dst": ""}, {"src": "prompt", "dst": "instrucción"}],
                       common=COMMON)
    assert got == ["Jupyter Notebook"]


def test_the_revision_lists_the_names_only_when_there_are_some():
    plain = revise.prompt("T", ["Hi."], "And it is Potato.", "Y es patata.", "en", "es")[0]["content"]
    assert "Names in this video" not in plain
    body = revise.prompt("T", ["Hi."], "And it is Potato.", "Y es patata.", "en", "es",
                         names=["poteto", "pstack"])[0]["content"]
    assert "Names in this video: poteto, pstack" in body and "write it as listed" in body
    assert body.replace("Names in this video: poteto, pstack\n", "").replace(
        " (a name that sounds like one in the list above is that name: write it as listed)", "") == plain


def test_video_names_read_the_saved_description_screen_and_glossary(tmp_path):
    from vt.glossary import Glossary

    (tmp_path / "youtube").mkdir()
    (tmp_path / "transcripts").mkdir()
    (tmp_path / "youtube" / "abc.json").write_text(json.dumps({"description": DESC, "channel": "Latent Space"}),
                                                    encoding="utf-8")
    (tmp_path / "transcripts" / "yt_abc.screen.json").write_text(json.dumps({"items": [
        {"kind": "text", "conf": 0.99, "text": "GrokBot", "start": 0, "end": 60}]}), encoding="utf-8")
    g = Glossary(tmp_path / "glossary.json")
    g.set([{"src": "Jupyter Notebook", "dst": ""}])

    class V:
        root, glossary = tmp_path, g
    final = names.video_names(V(), "yt_abc", "it is a transcript")
    assert "Omnigent" in final and "GrokBot" in final and "Jupyter Notebook" in final
    assert names.video_names(None, "yt_abc") == []


def test_download_keeps_the_description_tags_and_chapters_short():
    from vt.youtube import names_info

    got = names_info({"description": "x" * 9000, "tags": ["t"] * 100,
                      "chapters": [{"start_time": 1.234, "title": "Intro"}]})
    assert len(got["description"]) == 5000 and len(got["tags"]) == 40
    assert got["chapters"] == [{"t": 1.23, "title": "Intro"}]
    assert names_info({}) == {"description": "", "tags": [], "chapters": []}


def test_the_description_of_an_older_download_is_asked_once(tmp_path):
    from vt.youtube import YouTube

    yt = YouTube(tmp_path)
    meta = yt.root / "abc.json"
    meta.parent.mkdir(parents=True, exist_ok=True)
    meta.write_text(json.dumps({"id": "abc", "title": "T"}), encoding="utf-8")
    asked = []

    def extras(vid, download, session="none"):
        asked.append(vid)
        return {"description": DESC}

    yt._extras = extras
    assert yt.describe("abc") and not yt.describe("abc") and asked == ["abc"]
    assert json.loads(meta.read_text(encoding="utf-8"))["title"] == "T"
    assert not yt.describe("otro")  # not from this library

    def broken(vid, download, session="none"):
        raise OSError("offline")

    meta.write_text(json.dumps({"id": "abc"}), encoding="utf-8")
    yt._extras = broken
    assert not yt.describe("abc")  # the review goes on without the description


def test_the_final_pass_revision_passes_the_video_names(tmp_path):
    import threading

    from vt import fit

    (tmp_path / "youtube").mkdir()
    (tmp_path / "youtube" / "abc.json").write_text(json.dumps({"description": DESC}), encoding="utf-8")

    class V:
        root, glossary = tmp_path, []

    class Vaults:
        def of(self, vid):
            return V()

    class Tr:
        lang, target, data, _lock = "en", "es", {"name": "Databricks"}, threading.Lock()
        segments = [{"id": 1, "start": 0.0, "text": "We built omnigen.", "translation": "Construimos omnigen."}]

        def save(self):
            pass

    seen = []

    def ask(vid, prompts, plan, cancelled, **kw):
        seen.extend(p[0]["content"] for p in prompts)
        return ["Construimos Omnigent."]

    f = fit.Fitter.__new__(fit.Fitter)
    f._ask, f.notify, f.vaults = ask, lambda m: None, Vaults()
    tr = Tr()
    assert f._revise("yt_abc", tr, {}, lambda: False) == 1
    assert "Names in this video:" in seen[0] and "Omnigent" in seen[0]
    assert tr.segments[0]["translation"] == "Construimos Omnigent."


def test_common_words_come_from_the_whisper_vocabulary(monkeypatch, tmp_path):
    vocab = tmp_path / "vocabulary.json"
    vocab.write_text(json.dumps(["Ġthe", "Ġcursor", "ĠCursor", "Ġab", "ing", "Ġloop"]), encoding="utf-8")
    import huggingface_hub

    monkeypatch.setattr(huggingface_hub, "try_to_load_from_cache",
                        lambda repo, f: str(vocab) if f == "vocabulary.json" else None)
    names.common_words.cache_clear()
    try:
        assert names.common_words() == {"the", "cursor", "loop"}
    finally:
        names.common_words.cache_clear()
