"""El dueño en este equipo: el inicio, la biblioteca y cambiar de biblioteca."""


def visible(page, sel: str) -> bool:
    return page.evaluate(f"(() => {{ const e = document.querySelector({sel!r}); return !!e && !e.hidden && e.offsetParent !== null; }})()")


def run(t):
    page = t.page("dueño")
    t.check("es el dueño", page.evaluate("state.access.owner === true"))
    t.check("biblioteca Principal con 3 videos", page.evaluate("Object.keys(lib.videos).length") == 3,
            str(page.evaluate("Object.keys(lib.videos)")))
    t.check("Ajustes a mano", visible(page, "#prefs-btn"))
    t.check("Agregar a mano", visible(page, "#import-btn"))
    t.check("sin la bienvenida (ya vista)", not page.evaluate("document.querySelector('#welcome-dlg')?.open"))

    page.evaluate("setView('library')")
    t.wait(lambda: page.evaluate("document.querySelectorAll('#grid .card[data-id]').length") >= 3, 10, "las tarjetas de la biblioteca")
    t.check("una tarjeta por video", page.evaluate("document.querySelectorAll('#grid .card[data-id]').length") == 3)

    # «Mejorar doblaje» (la pasada final de videos doblados antes, vt/fit.py). Sin motor de voz el servidor no marca
    # ninguno: se marcan aquí para ver el menú y la acción, y el servidor responde que falta la voz
    t.check("sin voz, ninguno pide mejorar el doblaje", not page.evaluate("Object.values(lib.videos).some((v) => v.final)"))
    page.evaluate("lib.videos.e2emain0001.final = 'need'; lib.videos.e2emain0003.final = 'queued'; renderLibrary()")
    item = "[...document.querySelectorAll('.menu .menu-item')].find((x) => x.textContent.trim() === {!r})"
    page.locator("#grid .card[data-id='e2emain0001']").first.click(button="right")
    t.wait(lambda: page.evaluate(f"!!{item.format('Mejorar doblaje')}"), 5, "«Mejorar doblaje» en el menú del video")
    t.screenshot(page, "menu mejorar doblaje")
    page.keyboard.press("Escape")
    page.locator("#grid .card[data-id='e2emain0003']").first.click(button="right")
    t.wait(lambda: page.evaluate(f"!!{item.format('Mejorando el doblaje')}"), 5, "«Mejorando el doblaje» en el menú")
    t.check("en curso: no se pide dos veces", page.evaluate(f"{item.format('Mejorando el doblaje')}.disabled"))
    page.keyboard.press("Escape")
    page.evaluate("lib.picked.add('e2emain0001'); lib.picked.add('e2emain0002'); renderLibrary()")
    act = page.locator("#shelf-head button", has_text="Mejorar doblaje")
    t.wait(lambda: act.count() == 1, 5, "«Mejorar doblaje» entre las acciones de la selección")
    t.check("solo cuenta los que lo necesitan", act.inner_text().strip() == "Mejorar doblaje (1)", act.inner_text())
    t.screenshot(page, "seleccion mejorar doblaje")
    act.click()
    t.wait(lambda: any("motor de voz" in x for x in t.toasts(page)), 5, "el aviso de que falta el motor de voz")
    t.check("la selección se vacía", page.evaluate("lib.picked.size") == 0)
    page.evaluate("delete lib.videos.e2emain0001.final; delete lib.videos.e2emain0003.final; renderLibrary()")

    # cambiar a la biblioteca pública y volver
    page.evaluate("send({ type: 'vault_open', id: 'publica' })")
    t.wait(lambda: page.evaluate("vaults.current") == "publica" and page.evaluate("Object.keys(lib.videos).length") == 2, 10,
           "la biblioteca Pública abierta")
    t.check("Pública con 2 videos", page.evaluate("Object.keys(lib.videos).sort().join()") == "e2epub00001,e2epub00002")
    page.evaluate("send({ type: 'vault_open', id: 'principal' })")
    t.wait(lambda: page.evaluate("vaults.current") == "principal", 10, "de vuelta en Principal")
    t.no_permission_toast(page, "inicio")
