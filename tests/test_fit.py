"""Doblaje a tiempo: sílabas, qué frases se acortan y cómo se elige la versión (vt/syllables.py, vt/fit.py)."""

from vt import fit
from vt.syllables import count


def test_syllables_spanish():
    assert count("Enseguida vuelvo.") == 6
    assert count("día") == 2 and count("leer") == 2 and count("ciudad") == 2 and count("país") == 2
    assert count("guitarra que") == 4  # la u de «gui» y «que» no suena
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
    assert not fit.tight(_seg(natural=2.1, slot=2.0))           # cabe (casi a su ritmo)
    assert not fit.tight(_seg(slot=2.0))                        # voz de antes: sin ritmo natural
    s = _seg(natural=3.0, slot=2.0)
    s["manual"] = True                                          # corregida a mano: nunca se reescribe
    assert not fit.tight(s)
    s = _seg(natural=3.0, slot=2.0)
    s["fit"] = {"draft": "hola que tal"}                        # ya acortada
    assert not fit.tight(s)
    s = _seg(natural=3.0, slot=2.0)
    s["translation"] = "otra"                                   # la voz es de otro texto
    assert not fit.tight(s)


def test_parse_numbered_versions():
    text = '1. Hoy les cuento cómo lo hicimos.\n2) "Cómo lo construimos" (8 syllables)\n- Así lo hicimos.\n\nnada'
    assert fit.parse(text) == ["Hoy les cuento cómo lo hicimos.", "Cómo lo construimos", "Así lo hicimos."]


def test_keeps_names_numbers_and_code():
    src = "Run npm install and wait 30 seconds for React to load."
    draft = "Ejecuta npm install y espera 30 segundos a que cargue React."
    assert fit.keeps(src, draft, "Corre npm install y espera 30 segundos a React.")
    assert not fit.keeps(src, draft, "Instala todo y espera medio minuto a React.")   # perdió «npm», «30»
    assert not fit.keeps(src, draft, "Corre npm install y espera 30 segundos.")       # perdió «React»


def test_choose_most_faithful_that_fits():
    draft = "Entonces, ¿qué podemos hacer para facilitar las cosas?"
    cands = ["¿Cómo facilitamos las cosas?", "¿Qué hacemos para simplificar?", "¿Qué hacemos?"]
    secs = [1.4, 1.5, 0.8]
    scores = [-1.6, -2.1, -2.9]
    text, info = fit.choose(draft, cands, secs, scores, draft_secs=2.6, slot=1.5, src="So what can we do to make things easy?")
    assert text == "¿Cómo facilitamos las cosas?" and info["fits"]


def test_choose_rejects_unfaithful_and_useless():
    draft = "Entonces, ¿qué podemos hacer para facilitar las cosas?"
    # ninguna cabe; la única más corta que mejora de verdad tiene otro sentido
    assert fit.choose(draft, ["Me gusta el helado."], [1.0], [-3.8], draft_secs=2.6, slot=0.9) is None
    # ninguna cabe y la más corta apenas mejora (menos de 10 %): se queda el borrador
    assert fit.choose(draft, ["¿Qué podemos hacer para facilitar todo?"], [2.5], [-1.0], draft_secs=2.6, slot=1.0) is None
    # ninguna cabe pero una mejora bastante: se usa
    text, info = fit.choose(draft, ["¿Cómo lo facilitamos?"], [1.6], [-1.9], draft_secs=2.6, slot=1.0)
    assert text == "¿Cómo lo facilitamos?" and not info["fits"]


def test_prompt_puts_instruction_last_with_target():
    msgs = fit.prompt("Hello there, my friend.", "Hola, amigo mío, ¿cómo estás?", 6, [("Hi.", "Hola.")], "es")
    body = msgs[0]["content"]
    assert body.rstrip().endswith("nothing else.") and "at most 6 syllables" in body
    assert "Hi. → Hola." in body


def test_choose_without_fit_keeps_meaning():
    # «So it's near at hand»: ninguna cabe; «Ya está.» es más corta pero cambia el sentido
    text, _ = fit.choose("Así que está cerca.", ["Está cerca.", "Ya está.", "Está aquí."], [1.52, 1.32, 1.44],
                         [-0.96, -2.3, -2.2], draft_secs=1.8, slot=1.04)
    assert text == "Está cerca."
