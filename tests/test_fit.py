"""Timed dubbing: syllables, which sentences get shortened and how the version is chosen (vt/syllables.py, vt/fit.py)."""

from vt import fit
from vt.syllables import count


def test_syllables_spanish():
    assert count("Enseguida vuelvo.") == 6
    assert count("día") == 2 and count("leer") == 2 and count("ciudad") == 2 and count("país") == 2
    assert count("guitarra que") == 4  # the u in «gui» and «que» is silent
    assert count("hoy y mañana") == 5
    assert count("Entonces, ¿qué podemos hacer para facilitar las cosas?") == 18


def test_syllables_english_and_numbers():
    assert count("So what can we do to make things easy?", "en") == 10
    assert count("the time it takes", "en") == 4
    assert count("2026") == 8


def _seg(**dub):
    return {"id": 1, "text": "x", "translation": "hola", "dub": {"text": "hola", **dub}}


def test_tight_only_when_it_did_not_fit():
    assert fit.tight(_seg(natural=3.0, slot=2.0))
    assert not fit.tight(_seg(natural=2.1, slot=2.0))           # fits (almost at its own pace)
    assert not fit.tight(_seg(slot=2.0))                        # a voice from before: no natural pace
    s = _seg(natural=3.0, slot=2.0)
    s["manual"] = True                                          # fixed by hand: never rewritten
    assert not fit.tight(s)
    s = _seg(natural=3.0, slot=2.0)
    s["fit"] = {"draft": "hola que tal"}                        # already shortened
    assert not fit.tight(s)
    s = _seg(natural=3.0, slot=2.0)
    s["translation"] = "otra"                                   # the voice is from another text
    assert not fit.tight(s)


def test_parse_numbered_versions():
    text = '1. Hoy les cuento cómo lo hicimos.\n2) "Cómo lo construimos" (8 syllables)\n- Así lo hicimos.\n\nnada'
    assert fit.parse(text) == ["Hoy les cuento cómo lo hicimos.", "Cómo lo construimos", "Así lo hicimos."]


def test_keeps_names_numbers_and_code():
    src = "Run npm install and wait 30 seconds for React to load."
    draft = "Ejecuta npm install y espera 30 segundos a que cargue React."
    assert fit.keeps(src, draft, "Corre npm install y espera 30 segundos a React.")
    assert not fit.keeps(src, draft, "Instala todo y espera medio minuto a React.")   # lost "npm", "30"
    assert not fit.keeps(src, draft, "Corre npm install y espera 30 segundos.")       # lost "React"


def test_choose_most_faithful_that_fits():
    draft = "Entonces, ¿qué podemos hacer para facilitar las cosas?"
    cands = ["¿Cómo facilitamos las cosas?", "¿Qué hacemos para simplificar?", "¿Qué hacemos?"]
    secs = [1.4, 1.5, 0.8]
    scores = [-1.6, -2.1, -2.9]
    text, info = fit.choose(draft, cands, secs, scores, draft_secs=2.6, slot=1.5, src="So what can we do to make things easy?")
    assert text == "¿Cómo facilitamos las cosas?" and info["fits"]


def test_choose_rejects_unfaithful_and_useless():
    draft = "Entonces, ¿qué podemos hacer para facilitar las cosas?"
    # none fits; the only shorter one that really improves has another meaning
    assert fit.choose(draft, ["Me gusta el helado."], [1.0], [-3.8], draft_secs=2.6, slot=0.9) is None
    # none fits and the shortest barely improves (less than 10%): the draft stays
    assert fit.choose(draft, ["¿Qué podemos hacer para facilitar todo?"], [2.5], [-1.0], draft_secs=2.6, slot=1.0) is None
    # none fits although one saves quite a lot: meaning comes first, the full one stays
    assert fit.choose(draft, ["¿Cómo lo facilitamos?"], [1.6], [-1.9], draft_secs=2.6, slot=1.0) is None


def test_prompt_puts_instruction_last_with_target():
    msgs = fit.prompt("Hello there, my friend.", "Hola, amigo mío, ¿cómo estás?", 6, [("Hi.", "Hola.")], "es")
    body = msgs[0]["content"]
    assert body.rstrip().endswith("nothing else.") and "about 6 syllables" in body
    assert "Hi. → Hola." in body


def test_choose_without_fit_keeps_meaning():
    # "So it's near at hand": «Ya está.» is shorter but changes the meaning; the faithful one that fits wins
    text, _ = fit.choose("Así que está cerca.", ["Está cerca.", "Ya está.", "Está aquí."], [1.02, 0.9, 0.98],
                         [-0.96, -2.3, -2.2], draft_secs=1.8, slot=1.04)
    assert text == "Está cerca."


def test_choose_keeps_the_meaning_over_the_time():
    draft = "Los humanos no estaban leyendo el código en absoluto."
    src = "The humans were not reading the code at all."
    # the one that fits lost too much meaning against the draft (-0.5): the full translation stays
    assert fit.choose(draft, ["Leían el código."], [1.0], [-2.0], draft_secs=2.4, slot=1.2, src=src,
                      draft_score=-0.5) is None


def test_choose_prefers_a_version_that_fills_its_slot():
    draft = "Y entonces, básicamente, lo que hicimos fue reescribir todo el servidor desde cero."
    cands = ["Reescribimos el servidor.", "Básicamente reescribimos todo el servidor desde cero."]
    # the short one is a bit more faithful according to the translator, but leaves half the slot silent
    text, _ = fit.choose(draft, cands, [1.1, 2.3], [-1.0, -1.2], draft_secs=3.4, slot=2.5, draft_score=-0.6)
    assert text == cands[1]


def test_shortened_version_is_checked_for_every_idea():
    """The translator's score doesn't see a whole missing idea: the model confirms before using the short version."""
    msgs = fit.verify_prompt("It's still under patent so we can't tell you much, but it's called TFAT.",
                             "Todavía está bajo patente, así que no podemos decir mucho, pero se llama TFAT.",
                             "Tiene patente; se llama TFAT.", "es")
    body = msgs[0]["content"]
    assert "Shorter version: Tiene patente; se llama TFAT." in body and body.rstrip().endswith("YES or NO.")
    assert fit.verified("YES") and fit.verified(" yes.") and fit.verified("Sí")
    assert not fit.verified("NO") and not fit.verified("") and not fit.verified("No, it drops an idea")


def test_quantities_said_in_words_are_kept():
    draft = "Tienen miles de millones en ingresos y millones de usuarios."
    assert fit.keeps("", draft, "Ingresan miles de millones, con millones de usuarios.")
    assert not fit.keeps("", draft, "Ingresan mil millones, con millones de usuarios.")
    assert not fit.keeps("", draft, "Tienen muchos ingresos y usuarios.")


def test_a_rejected_version_gives_way_to_the_next_one_and_then_to_the_full():
    import threading

    full = "La industria tuvo la idea de una sola base de datos y todos siempre lo han soñado."
    bad, good = "La industria quiso una sola base de datos.", "Todos siempre soñaron con una sola base de datos."

    class Tr:
        target, _lock = "es", threading.Lock()

        def __init__(self):
            self.segments = [{"id": 1, "start": 0.0, "end": 4.0, "text": "a single database", "translation": full}]

        def save(self):
            pass

    class Dub:
        slot = staticmethod(lambda tr, s: 4.0)
        voices = staticmethod(lambda tr: None)

    def run(accepts):
        f = fit.Fitter.__new__(fit.Fitter)

        def ask(vid, prompts, plan, cancelled, max_tokens=0, **kw):
            if max_tokens == 320:
                return [f"1. {bad}\n2. {good}"]
            text = prompts[1][0]["content"]
            return ["YES", "NONE" if any(a in text for a in accepts) else "everyone always dreamed about it"]

        f._ask, f.notify, f.dubber = ask, lambda m: None, Dub()
        f._measure = lambda tr, vv, rows, cancelled: ({0: [3.8, 3.9]}, {0: [-0.5, -0.6, -0.7]})
        tr = Tr()
        done = f._fit("v", tr, {}, {1: 6.0}, lambda: False)
        return tr.segments[0], done["fitted"]

    seg, n = run([good])
    assert n == 1 and seg["translation"] == good and seg["fit"]["draft"] == full
    seg, n = run([])
    assert n == 0 and seg["translation"] == full and "fit" not in seg
