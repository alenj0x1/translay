"use strict";
// Biblioteca: videos traducidos, colecciones y playlists; selección de varios
// videos; "Siguientes" del video que se ve; cola y exportaciones. Usa lo global
// de app.js ($, state, send, loadVideo, vEn, toast, setStatus…).

const lib = { videos: {}, collections: [], sel: "home", promptSave: false,
  queue: { paused: false, current: null, jobs: [] },
  picked: new Set(),     // videos seleccionados en el estante
  ctx: null,             // colección del video que se ve: {name, coll?, items?, auto}
  keepCtxFor: null,      // video que se abre desde "Siguientes" (conserva el contexto)
  exports: [], mine: new Set(), delivered: new Set(),
  lastView: "library" };

/* ------------------------------------------------------------ vistas */
function currentView() {
  const b = document.body.classList;
  return b.contains("view-prefs") ? "prefs" : b.contains("view-queue") ? "queue" : b.contains("view-library") ? "library" : "player";
}
function setView(view) {
  const before = currentView();
  if (before !== "prefs" && before !== "queue" && (view === "prefs" || view === "queue")) lib.lastView = before;
  document.body.classList.toggle("view-library", view === "library");
  document.body.classList.toggle("view-prefs", view === "prefs");
  document.body.classList.toggle("view-queue", view === "queue");
  // los botones de la barra no cambian de texto ni de lugar: el de la pantalla abierta se marca
  $("#prefs-btn").classList.toggle("on", view === "prefs");
  $("#view").classList.toggle("on", view === "library");
  // fuera del reproductor, el video abierto queda en miniatura (abajo a la derecha), también en pausa:
  // es la forma de volver a él (como YouTube)
  if (view !== "player" && before === "player" && state.videoId) {
    lib.mini = true;
    if (vEn.paused) send({ type: "unwatch" });
  }
  if (view === "player") lib.mini = false;
  document.body.classList.toggle("mini", !!lib.mini && view !== "player");
  // de vuelta al video: la cola vuelve a darle prioridad desde donde quedó
  if (view === "player" && before !== "player" && state.videoId && state.serverSide && canImport()) {
    send({ type: "watch", video: state.videoId, t: vEn.currentTime || 0 });
  }
  if (view === "library") {
    send({ type: "library" });
    renderLibrary();
  }
  if (view === "player") renderSidebar();
  if (view === "prefs") markPrefsNav();
  if (view === "queue") { $("#qnav").dataset.sig = ""; $("#qhead").dataset.sig = ""; $("#qlist").dataset.sig = ""; renderQueueScreen(); }
  closeSave();  if (typeof syncRoute === "function") syncRoute();  // la dirección (web/js/route.js)
  syncFetchBtn();
  syncExportBtn();
}
function togglePrefs() {
  // desde el encabezado: el inicio de Ajustes, con todas las secciones (también estando en una de ellas)
  if (currentView() === "prefs" && lib.prefSec === "inicio") return;
  lib.prefSec = "inicio";
  if (currentView() !== "prefs") setView("prefs");
  if (typeof renderPrefs === "function") renderPrefs();
  $("#prefs-body").scrollTop = 0;
}
$("#view").addEventListener("click", () => { if (currentView() !== "library") setView("library"); });

/* ------------------------------------------------------------ cambios al instante (web/js/app.js · send) */
function refreshLibraryViews() {
  lib.shelfSig = null;
  if (currentView() === "library") renderLibrary();
  renderSaveList();
  renderUpNext();
}
OPTIMISTIC.coll_rename = (m) => {
  const c = lib.collections.find((x) => x.id === m.coll);
  if (c && m.name) { c.name = m.name; refreshLibraryViews(); }
};
OPTIMISTIC.lib_rename = (m) => {
  const v = lib.videos[m.video];
  if (!v || !m.title) return;
  v.title = m.title;
  if (m.video === state.videoId) {
    state.videoName = m.title;
    $("#file-name").textContent = $("#file-name").title = m.title;
    document.title = `${m.title} · Translay`;
  }
  refreshLibraryViews();
};
OPTIMISTIC.coll_toggle = (m) => {
  const c = lib.collections.find((x) => x.id === m.coll);
  if (!c) return;
  c.items = c.items.filter((i) => i !== m.video);
  if (m.on) c.items.unshift(m.video);
  refreshLibraryViews();
};
OPTIMISTIC.coll_delete = (m) => {
  lib.collections = lib.collections.filter((x) => x.id !== m.coll);
  if (lib.sel === m.coll) lib.sel = "home";
  refreshLibraryViews();
};
OPTIMISTIC.lib_delete = (m) => {
  for (const id of m.videos || []) delete lib.videos[id];
  for (const c of lib.collections) c.items = c.items.filter((i) => !(m.videos || []).includes(i));
  refreshLibraryViews();
};

function libraryUpdate(m) {
  lib.loaded = true;
  lib.videos = m.videos;
  lib.collections = m.collections;
  lib.hero = m.hero || null;  // lo que se estaba viendo (portada)
  if (lib.sel !== "home" && !lib.collections.some((c) => c.id === lib.sel)) lib.sel = "home";
  for (const id of [...lib.picked]) if (!lib.videos[id]) lib.picked.delete(id);
  softRenderLibrary();
  renderSaveList();
  if (typeof maybeWelcome === "function") maybeWelcome();
  if (lib.openAfterSwitch && lib.videos[lib.openAfterSwitch]) {  // desde la cola: video de otra biblioteca
    const id = lib.openAfterSwitch;
    lib.openAfterSwitch = null;
    playItem(id);
  }
  const wait = lib.openWhenReady && lib.videos[lib.openWhenReady];
  if (wait?.media) {  // lo que se pidió abrir ya se descargó
    lib.openWhenReady = null;
    playFromLibrary(wait);
  }
  syncFetchBtn();
  syncExportBtn();
  if (currentView() === "player") renderSidebar();
  syncOpenVideo();
  if (typeof routeRestore === "function") routeRestore();  // al recargar: volver a donde se estaba
  renderUpNext();
  if (lib.promptSave && state.videoId && lib.videos[state.videoId]) {
    lib.promptSave = false;
    openSave();  // al traducir un video nuevo: elegir si guardarlo en una colección
  }
}

// el video abierto al cambiar su avance: el resumen solo se redibujaba al abrirlo (terminada la
// transcripción seguía en «cuando termine…» hasta salir y volver), y si el servidor ya tiene frases que
// esta pestaña no recibió (no hay ninguna), se vuelve a pedir la transcripción
function syncOpenVideo() {
  const v = state.videoId && lib.videos[state.videoId];
  if (!v) return;
  if (typeof renderSummary === "function") renderSummary();
  if (state.serverSide && !state.segments.length && v.progress?.asr > 0 && lib.resynced !== v.id) {
    lib.resynced = v.id;  // una vez por video: si de verdad no tiene frases, no se insiste
    send({ type: "open", id: v.id, name: state.videoName });
  }
}

function fmtDur(s) {
  s = Math.round(s || 0);
  const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, ss = s % 60;
  return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(ss).padStart(2, "0");
}


const jobOf = (id) => lib.queue.jobs.find((j) => j.id === id);
const playlistOf = (id) => lib.collections.find((c) => c.kind === "playlist" && c.items.includes(id));

// estado de un video aún sin descargar (playlist)
// «descargando 40 % · 2,3 MB/s · quedan 0:12»
function fmtBytes(b) {
  if (!b) return "";
  const u = ["B", "KB", "MB", "GB"];
  let i = 0;
  while (b >= 1024 && i < u.length - 1) { b /= 1024; i++; }
  return `${b.toFixed(b < 10 && i ? 1 : 0).replace(".", I18N.lang === "en" ? "." : ",")} ${u[i]}`;
}
function dlText(d) {
  if (d.stage !== "video" && d.stage !== "audio") return `${d.stage}…`;
  const parts = [t("descargando {pct} %", { pct: d.pct })];
  if (d.speed) parts.push(`${fmtBytes(d.speed)}/s`);
  if (d.eta != null && d.eta > 0) parts.push(t("quedan {time}", { time: fmtDur(d.eta) }));
  return parts.join(" · ");
}

function pendingText(v) {
  const j = jobOf(v.id);
  if (v.media) {  // descargado: en cola o procesándose hasta tener la voz
    if (!j || ["listo", "error", "descargado"].includes(j.state) || (v.progress && v.progress.dub >= 0.97)) return "";
    return j.state === "procesando" ? t("procesando") : t("en cola");  // el % va en la barra de la tarjeta
  }
  if (j?.dl) return dlText(j.dl);
  if (j?.state === "error") return t("error al descargar");
  return j ? t("en cola · sin descargar") : t("sin descargar");
}

/* ------------------------------------------------------------ biblioteca */
// Lo que llega solo (avance de la cola, descargas) NO redibuja la biblioteca: si el
// estante se reemplaza entre que se presiona y se suelta un botón, el clic se pierde
// (por eso "Ver" pedía dos clics). Se redibuja solo si cambió qué se muestra; si no,
// las tarjetas se actualizan en su lugar.
function shelfSignature() {
  const c = lib.collections.find((x) => x.id === lib.sel);
  return JSON.stringify([lib.sel, c?.items, [...lib.picked], [...lib.picked].map((id) => lib.videos[id]?.final), prefs.lib_channels,
    lib.collections.map((x) => [x.id, x.name, x.items.length]),
    c?.items.map((id) => [lib.videos[id]?.title, lib.videos[id]?.thumb, !!lib.videos[id]?.media])]);
}
function softRenderLibrary() {
  if (currentView() !== "library") return;
  if (shelfSignature() !== lib.shelfSig) renderLibrary();
  else refreshCards();
}
function refreshCards() {
  if (currentView() !== "library") return;
  for (const art of document.querySelectorAll("#grid .card[data-id]")) {
    const v = lib.videos[art.dataset.id];
    if (!v) continue;
    const old = art.querySelector(".stage-bar");
    const bar = progressBar(v);
    if (old && bar) { if (old.outerHTML !== bar.outerHTML) old.replaceWith(bar); }
    else if (old) old.remove();
    else if (bar) (art.querySelector(".actions") || art.lastChild).before(bar);
    const fb = art.querySelector(".act-fetch");
    if (fb) {
      const label = fetchLabel(jobOf(v.id));
      if (fb.textContent !== (label || t("Descargar video"))) setBtn(fb, label || t("Descargar video"), "film");
      fb.disabled = !!label;
    }
    const pend = art.querySelector(".pending-dl");
    const text = pendingText(v);
    if (pend && text) { if (pend.textContent !== cap(text)) pend.textContent = cap(text); }
    else if (pend) pend.remove();
    else if (text) art.querySelector(".thumb").append(el("span", { class: "pending-dl", text: cap(text) }));
    art.classList.toggle("pending", !!text);
    const ring = art.querySelector(".thumb .ring");  // anillo de avance (web/js/home.js)
    const j = jobOf(v.id);
    const nr = v.media ? progressRing(j && j.state !== "listo" ? j : v.progress) : null;
    if (ring && nr) { if (ring.outerHTML !== nr.outerHTML) ring.replaceWith(nr); }
    else if (ring) ring.remove();
    else if (nr) art.querySelector(".thumb").append(nr);
    const disc = art.querySelector(".thumb .play");
    const dlNow = downloadPct(v);
    // el avance de descarga aparece y se va solo (sin descarga, la miniatura queda limpia)
    if (!disc && dlNow !== null && (v.media || isRemote(v))) art.querySelector(".thumb")?.append(playDisc(dlNow));
    else if (disc && dlNow === null) disc.remove();
    else if (disc) {  // solo cambia lo distinto
      const dl = dlNow;
      if (dl !== null) {
        disc.style.setProperty("--p", dl);
        if (disc.firstChild.textContent !== `${dl}%`) disc.firstChild.textContent = `${dl}%`;
      }
    }
  }
}

// las acciones de la selección: con su texto si caben en la fila; si no, solo el ícono (el nombre queda de título)
const measurePickActs = () => {
  const acts = document.querySelector("#shelf-head.picking .acts");
  if (!acts) return;
  acts.classList.remove("compact");
  acts.classList.toggle("compact", acts.scrollWidth > acts.clientWidth + 1);
};
const pickFit = new ResizeObserver(measurePickActs);
pickFit.observe($("#shelf-head"));  // el encabezado se mantiene; cambia lo de adentro
function fitPickActs() {
  for (const b of document.querySelectorAll("#shelf-head.picking .acts .btn")) if (!b.title) b.title = b.textContent.trim();
  measurePickActs();
}
let welcomeShown = false;  // la caja de agregar ya entró con su animación en esta visita al inicio
function renderLibrary() {
  if (currentView() !== "library") { welcomeShown = false; return; }
  if (lib.sel !== "home" || lib.search) welcomeShown = false;
  if (typeof syncRoute === "function") syncRoute();
  lib.shelfSig = shelfSignature();
  // con la caja de agregar a la vista, el «Agregar» del encabezado no es otro botón principal
  renderSidebar();
  if (!lib.loaded) return renderSkeleton();  // aún sin datos: la forma de la página, no «Traduce tu primer video»
  renderShelf();
}

// abrir una colección desde la barra lateral (también desde el reproductor: el video sigue en miniatura)
function goColl(id) {
  lib.sel = id;
  lib.picked.clear();
  closeSearch();
  if (currentView() !== "library") setView("library");
  else renderLibrary();
}

// barra lateral (biblioteca y reproductor)
function renderSidebar() {
  // columna de colecciones, agrupadas por tipo
  // arriba, fijo: Inicio, Recientes y Todos; abajo, con su propio scroll: colecciones, playlists, canales…
  const top = $("#side-main");
  const nav = $("#collections");
  nav.replaceChildren();
  top.replaceChildren(el("button", { class: "item" + (lib.sel === "home" && !lib.search ? " active" : ""), type: "button",
    on: { click: () => goColl("home") } },
    el("span", {}, icon("home"), t("Inicio"))));
  top.firstChild.title = t("Inicio");
  const KIND_ICON = { recent: "clock", all: "grid", propia: "bookmark", playlist: "queue", canal: "user", "categoría": "tag" };
  const groups = [["auto", null], ["propia", t("Colecciones")], ["playlist", t("Playlists")], ["canal", t("Canales")],
    ["categoría", t("Categorías")]];
  for (const [kind, label] of groups) {
    if (kind === "canal" && prefs.lib_channels === false) continue;  // Ajustes → Biblioteca
    const items = lib.collections.filter((c) => c.kind === kind);
    if (label && (items.length || kind === "propia")) {
      nav.append(kind === "propia"
        ? el("h4", { class: "with-add" }, label, btn(t("Nueva colección"), { icon: "plus", size: "xs", variant: "ghost", cls: "icon owner-only",
          title: t("Nueva colección"), onClick: async () => {
            if (innerWidth <= 760) {  // celular: la barra es una fila de píldoras, sin lugar para el formulario
              const name = await promptDlg(t("Nueva colección"), "", t("Crear"));
              if (name) send({ type: "coll_create", name });
              return;
            }
            const f = nav.querySelector(".inline-form"); f.hidden = !f.hidden; if (!f.hidden) f.querySelector("input").focus();
          } }))
        : el("h4", { text: label }));
    }
    for (const c of items) {
      (kind === "auto" ? top : nav).append(el("button", {
        class: "item" + (c.id === lib.sel ? " active" : ""), type: "button", title: c.name, "data-coll": c.id,
        on: { click: () => goColl(c.id) },
      }, el("span", {}, kind === "auto" ? icon(KIND_ICON[c.id] || "grid") : collBadge(c, "sm"), c.name),
        el("span", { text: String(c.items.length) })));
    }
    if (kind === "propia") {
      const input = el("input", { class: "input sm", type: "text", placeholder: t("Nombre de la colección"), maxlength: 80,
        on: { keydown: (e) => { if (e.key === "Escape") { input.value = ""; form.hidden = true; } } } });
      const form = el("form", { class: "inline-form owner-only", hidden: true, on: { submit: (e) => {
        e.preventDefault();
        if (input.value.trim()) send({ type: "coll_create", name: input.value.trim() });
        input.value = "";
        form.hidden = true;
      } } }, input, btn(t("Crear"), { type: "submit", size: "sm" }));
      nav.append(form);
    }
  }
}

function renderShelf() {
  $("#shelf-head").hidden = false;
  $("#grid").classList.remove("home", "skeleton");
  if (lib.search) return renderSearch();
  if (lib.sel === "home" && Object.keys(lib.videos).length) return renderHome();  // portada (web/js/home.js)
  const c = lib.collections.find((x) => x.id === lib.sel) || lib.collections.find((x) => x.id === "recent")
    || { name: t("Recientes"), items: [], kind: "auto" };
  renderShelfHead(c);
  const grid = $("#grid");
  grid.classList.remove("results");
  grid.replaceChildren();
  if (!Object.keys(lib.videos).length) {  // biblioteca vacía
    grid.append(emptyLibrary());
    return;
  }
  grid.classList.toggle("picking", lib.picked.size > 0);
  if (!c.items.length) {
    grid.append(el("div", { class: "empty-state" }, el("span", { class: "vnew-ic" }, icon(collIcon(c))),
      el("h3", { text: c.kind === "propia" ? t("Aún no hay videos") : t("Sin videos") }),
      el("p", { text: c.kind === "propia" ? t("Importa enlaces de YouTube a esta colección o guarda un video desde el reproductor.") : t("Aquí aparecerán sus videos.") }),
      c.kind === "propia" || c.kind === "categoría" ? el("div", { class: "acts" },
        btn(t("Agregar"), { icon: "plus", variant: "dark", cls: "import-only", onClick: () => openMulti("", c.id) })) : null));
    return;
  }
  // de a 200 tarjetas (con miles de videos, dibujarlas todas trabaría la página)
  if (lib.limitFor !== c.id) { lib.limitFor = c.id; lib.limit = 200; }
  c.items.slice(0, lib.limit).forEach((id, i) => {
    const v = lib.videos[id];
    if (v) grid.append(card(v, c, i));
  });
  if (c.items.length > lib.limit) {
    grid.append(el("div", { class: "more" }, btn(t("Mostrar más ({n})", { n: c.items.length - lib.limit }), {
      icon: "plus", onClick: () => { lib.limit += 200; renderLibrary(); } })));
  }
}

const KIND_NAME = { propia: t("Colección"), playlist: t("Playlist de YouTube"), canal: t("Canal"), "categoría": t("Categoría") };
i18nTrack(KIND_NAME);  // al cambiar de idioma, sus textos también cambian (i18n.js)
// mientras llega la biblioteca (al recargar): la silueta de lo que se va a ver
function renderSkeleton() {
  lib.shelfSig = null;
  $("#shelf-head").hidden = true;
  const grid = $("#grid");
  const coll = /^#\/c\//.test(location.hash);
  const cards = (n) => Array.from({ length: n }, () => el("div", { class: "sk-card" },
    el("div", { class: "sk sk-thumb" }), el("div", { class: "sk sk-line" }), el("div", { class: "sk sk-line short" })));
  grid.className = coll ? "grid skeleton" : "grid home skeleton";
  grid.replaceChildren(...(coll
    ? [el("div", { class: "sk-head" }, el("div", { class: "sk sk-banner" }), el("div", { class: "sk sk-title" })), ...cards(8)]
    : [el("div", { class: "sk sk-hero" }), el("div", { class: "sk sk-title" }), el("div", { class: "strip" }, ...cards(4))]));
}

function renderShelfHead(c) {
  const head = $("#shelf-head");
  head.classList.remove("has-banner", "has-light", "picking");
  const n = lib.picked.size;
  if (n) {  // con selección: acciones sobre lo elegido
    head.classList.add("picking");
    head.replaceChildren(
      el("h2", { text: c.name }),
      el("span", { class: "label", text: n === 1 ? t("1 seleccionado") : t("{n} seleccionados", { n }) }),
      el("div", { class: "acts" },
        btn(t("Abrir"), { icon: "play", variant: "dark", onClick: () => openPicked(c) }),
        btn(t("Procesar"), { icon: "spark", cls: "import-only", onClick: () => {
          for (const id of pickedIn(c)) send({ type: "queue_add", video: id });
          lib.picked.clear();
          renderLibrary();
        } }),
        btn(t("Exportar"), { icon: "download", onClick: () => openExport(pickedIn(c), n === 1 ? "" : `${c.name} (${n})`, c) }),
        audioOnly(pickedIn(c)).length ? btn(t("Descargar video ({n})", { n: audioOnly(pickedIn(c)).length }), { icon: "film", cls: "import-only",
          title: t("Descarga el video completo de los seleccionados que solo tienen audio"),
          onClick: () => { send({ type: "queue_video", videos: audioOnly(pickedIn(c)) }); lib.picked.clear(); renderLibrary(); } }) : null,
        needsFinal(pickedIn(c)).length ? btn(t("Mejorar doblaje ({n})", { n: needsFinal(pickedIn(c)).length }), { icon: "mic", cls: "owner-only",
          onClick: () => { improveDub(needsFinal(pickedIn(c))); lib.picked.clear(); renderLibrary(); } }) : null,
        moveMenu(() => pickedIn(c), () => { lib.picked.clear(); renderLibrary(); }),
        btn(t("Eliminar"), { icon: "trash", variant: "danger", cls: "owner-only", onClick: async () => {
          const ids = pickedIn(c);
          const what = ids.length === 1 ? t("¿Eliminar este video?") : t("¿Eliminar estos {n} videos?", { n: ids.length });
          if (await confirmDlg(what,
            t("Se moverán a la papelera con su traducción, voces y archivos descargados. Puedes restaurarlos durante 30 días."), t("Eliminar"))) {
            send({ type: "lib_delete", videos: ids });
            lib.picked.clear();
          }
        } }),
        btn(t("Quitar selección"), { icon: "x", variant: "ghost", onClick: () => { lib.picked.clear(); renderLibrary(); } })));
    fitPickActs();
    return;
  }
  const acts = el("div", { class: "acts" });
  if ((c.kind === "propia" || c.kind === "categoría" || c.kind === "playlist") && c.items.length) {  // importar directo aquí
    acts.append(btn(t("Agregar"), { icon: "plus", variant: c.kind === "playlist" ? "" : "dark", cls: "import-only", onClick: () => openMulti("", c.id) }));
  }
  if (c.kind === "playlist") {
    acts.append(
      btn(t("Reproducir"), { icon: "play", variant: "dark", disabled: !c.items.length,
        onClick: () => { setContext({ name: c.name, coll: c.id, auto: true }); playItem(c.items[0]); } }),
      btn(t("Abrir en YouTube"), { icon: "external", href: c.url }));
  }
  if (c.items.length) {
    // solo lo que ya está en el equipo (con su audio), sin lo que sigue en la cola: para exportarlo o moverlo
    const got = downloaded(c.items);
    if (got.length && got.length < c.items.length) acts.append(btn(t("Seleccionar descargados ({n})", { n: got.length }), {
      icon: "check", onClick: () => { for (const id of got) lib.picked.add(id); renderLibrary(); } }));
    // con parte sin bajar: solo lo descargado (exportar el resto lo bajaría de YouTube uno por uno);
    // la colección entera sigue en el menú contextual («Exportar todo…»)
    if (got.length && got.length < c.items.length) {
      acts.append(btn(t("Exportar descargados ({n})", { n: got.length }), { icon: "download", onClick: () => openExport(got, t("{name} (descargados)", { name: c.name }), c) }));
    } else acts.append(btn(t("Exportar"), { icon: "download", onClick: () => openExport(c.items, c.name, c) }));
    const ao = audioOnly(c.items);
    if (ao.length) acts.append(btn(ao.length === 1 ? t("Descargar video de 1 que solo tiene audio") : t("Descargar video de {n} que solo tienen audio", { n: ao.length }), {
      icon: "film", cls: "import-only", onClick: async () => {
        if (ao.length < 20 || await confirmDlg(t("¿Descargar {n} videos completos?", { n: ao.length }),
          t("Se descargarán uno por uno, con pausas, desde la cola. No se vuelven a traducir."), t("Descargar videos"))) {
          send({ type: "queue_video", videos: ao });
        }
      } }));
  }
  if (c.kind === "propia" || c.kind === "playlist") {
    acts.append(btn(c.kind === "playlist" ? t("Eliminar playlist") : t("Eliminar colección"), { icon: "trash", variant: "ghost", cls: "owner-only",
      onClick: async () => {
        const extra = c.kind === "playlist" ? t("Los videos descargados se conservan. Los pendientes se quitan de la cola.") : t("Los videos no se borran.");
        const ask = c.kind === "playlist" ? t("¿Eliminar la playlist «{name}»?", { name: c.name }) : t("¿Eliminar la colección «{name}»?", { name: c.name });
        if (await confirmDlg(ask, extra, t("Eliminar"))) send({ type: "coll_delete", coll: c.id });
      } }));
  }

  const own = c.kind !== "auto";  // colecciones, playlists, canales y categorías: distintivo grande y su luz detrás
  head.classList.toggle("has-light", own);
  head.replaceChildren(...[
    own ? collLight(c) : null,
    own ? collBadge(c, "lg") : null,
    el("div", { class: "sh-title" },
      el("h2", { text: c.name, title: c.name }),
      own ? el("small", { text: [KIND_NAME[c.kind], c.kind === "playlist" ? c.channel : "",
        c.items.length === 1 ? t("1 video") : t("{n} videos", { n: c.items.length })].filter(Boolean).join(" · ") }) : null),
    acts].filter(Boolean));
}

const pickedIn = (c) => c.items.filter((id) => lib.picked.has(id));
// los que ya se descargaron (tienen su audio o video en el equipo)
const downloaded = (ids) => ids.filter((id) => lib.videos[id]?.media);
// los que se descargaron solo con el audio (y aún no se pidió su video)
const audioOnly = (ids) => ids.filter((id) => lib.videos[id]?.audio_only && isRemote(lib.videos[id]) && !jobOf(id)?.fetch_video);

// los ya doblados a los que les falta la pasada final (vt/fit.py: personas, traducción revisada, frases a tiempo)
const needsFinal = (ids) => ids.filter((id) => lib.videos[id]?.final === "need");
// «Mejorar doblaje»: el servidor salta los que no la necesitan y responde final_queued
function improveDub(ids) {
  if (ids.length) send({ type: "final_pass", videos: ids });
}
// por qué se saltó cada uno (vt/session_library.py: why): un video solo, uno entre varios o varios
const FINAL_WHY = {
  done: [() => t("Ya tiene el doblaje mejorado."), () => t("1 ya tiene el doblaje mejorado."), (n) => t("{n} ya tienen el doblaje mejorado.", { n })],
  waiting: [() => t("Ya se está mejorando."), () => t("1 ya se está mejorando."), (n) => t("{n} ya se están mejorando.", { n })],
  queue: [() => t("Está en la cola: se mejora al terminar."), () => t("1 está en la cola: se mejora al terminar."),
    (n) => t("{n} están en la cola: se mejoran al terminar.", { n })],
  unfinished: [() => t("Aún no termina de doblarse."), () => t("1 aún no termina de doblarse."), (n) => t("{n} aún no terminan de doblarse.", { n })],
  error: [() => t("No se pudo pedir. Revisa el registro."), () => t("1 no se pudo pedir."), (n) => t("{n} no se pudieron pedir.", { n })],
};
function finalQueued(m) {
  if (m.off === "voice") return toast(t("Mejorar el doblaje necesita el motor de voz."), "warn");
  if (m.off) return toast(t("Activa «Doblaje a tiempo» en Ajustes para mejorar el doblaje."), "warn");
  const alone = m.count + m.skipped === 1;
  const why = Object.entries(m.why || {}).filter(([k, n]) => n && FINAL_WHY[k])
    .map(([k, n]) => FINAL_WHY[k][alone ? 0 : n === 1 ? 1 : 2](n));
  const head = !m.count ? "" : m.count === 1 ? t("Mejorando el doblaje en segundo plano.") : t("Mejorando el doblaje de {n} videos en segundo plano.", { n: m.count });
  toast([head, ...why].filter(Boolean).join(" "), m.count ? "ok" : "warn");
}
// la pasada final quedó en espera o terminó: el menú y las acciones de la selección lo reflejan
function finalState(m) {
  for (const [id, st] of Object.entries(m.videos || {})) {
    const v = lib.videos[id];
    if (!v) continue;
    if (st) v.final = st; else delete v.final;
  }
  if (lib.picked.size) softRenderLibrary();
}

function openPicked(c) {
  const ids = pickedIn(c);
  lib.picked.clear();
  if (!ids.length) return;
  setContext({ name: c.name, items: ids, auto: true });
  playItem(ids[0]);
}

// Agregar desde la página: el campo del enlace y, a la vista, subir, grabar y varios enlaces.
// Grande, con su título, arriba del inicio (con o sin videos); compacta donde haga falta.
function addBox(big, more = false) {
  const input = el("input", { type: "text", spellcheck: "false", "aria-label": t("Enlace de YouTube o Dropbox"),
    placeholder: t("Enlace de YouTube o Dropbox") });
  const file = el("input", { type: "file", accept: "video/*,audio/*,.csv,text/csv", multiple: true, hidden: true,
    on: { change: (e) => { $("#file").files = e.target.files; $("#file").dispatchEvent(new Event("change")); e.target.value = ""; } } });
  const form = el("form", { class: "field", on: { submit: (e) => { e.preventDefault(); if (addFromText(input.value.trim())) input.value = ""; } } },
    icon("link"), input, btn(t("Agregar"), { icon: "plus", variant: "dark", type: "submit" }));
  const acts = el("div", { class: "add-acts" },
    el("label", { class: "btn sm" + (big ? "" : " ghost"), title: t("Videos o audios de este equipo") }, icon("upload"), el("span", { class: "btn-text", text: t("Subir archivos") }), file),
    canCapture() ? btn(t("Grabar pantalla"), { icon: "record", variant: big ? "" : "ghost", title: t("Una pestaña, una ventana o toda la pantalla, con su sonido"), onClick: openCapture }) : null,
    btn(t("Varios enlaces"), { icon: "queue", variant: big ? "" : "ghost", title: t("Listas y canales también"), onClick: () => openMulti("") }));
  if (!big) return el("div", { class: "addbar" }, form, acts);
  // entra con una animación solo al llegar al inicio, no cada vez que la biblioteca se redibuja (elegir una tarjeta, la cola)
  const fresh = !welcomeShown;
  welcomeShown = true;
  return el("div", { class: "welcome" + (fresh ? " enter" : ""), "data-more": more ? "1" : "" },
    // el título sigue a lo que se va a hacer (el modo de la app o «Solo transcribir» elegido aquí)
    el("h2", {}, el("span", { text: welcomeTitle(more) })),
    form, importTaskSegs(), acts,
    el("small", { text: t("o arrastra un video aquí") }));
}
function welcomeTitle(more) {
  return transcribeMode() || importTask === "transcribe" ? (more ? t("Transcribe un video") : t("Transcribe tu primer video"))
    : (more ? t("Traduce un video") : t("Traduce tu primer video"));
}
// al elegir «Traducir y doblar» o «Solo transcribir»: el título sale hacia arriba y entra el nuevo desde abajo
function swapWelcomeTitle() {
  const w = document.querySelector(".welcome");
  const span = w?.querySelector("h2 > span");
  if (!span) return;
  const next = welcomeTitle(!!w.dataset.more);
  if (span.textContent === next) return;
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) { span.textContent = next; return; }
  span.getAnimations().forEach((a) => a.cancel());
  const out = span.animate([{ opacity: 1, transform: "none" }, { opacity: 0, transform: "translateY(-8px)" }], { duration: 140, easing: "ease-in", fill: "forwards" });
  out.finished.then(() => {
      span.textContent = next;
      out.cancel();  // sin esto, su «fill» dejaba el título invisible al terminar la entrada
      span.animate([{ opacity: 0, transform: "translateY(8px)" }, { opacity: 1, transform: "none" }], { duration: 260, easing: "cubic-bezier(.2, .7, .2, 1)" });
    }).catch(() => { span.textContent = next; });
}

// avance de traducción y doblaje de un video ya en el equipo
function progressBar(v) {
  if (!v.media) return null;
  const j = jobOf(v.id);
  const p = j && j.state !== "listo" ? { dub: j.dub } : v.progress || { dub: 0 };
  const pct = Math.round(p.dub * 100);
  if (p.dub >= 0.97) return el("div", { class: "stage-bar done" }, el("span", {}, icon("check"), translatesV(v) ? t("Listo en {lang}", { lang: langName(targetLang()) }) : t("Transcrito")));
  if (j?.state === "descargado" && !pct) return el("div", { class: "stage-bar" }, el("span", { text: translatesV(v) ? t("Descargado, sin traducir") : t("Descargado, sin transcribir") }));
  const label = j?.state === "procesando" ? t("procesando · {pct} %", { pct })
    : j?.state === "en cola" ? t("en cola · {pct} %", { pct }) : pct ? (translatesV(v) ? t("doblado {pct} %", { pct }) : t("transcrito {pct} %", { pct })) : "";
  if (!label) return null;
  return el("div", { class: "stage-bar" + (j?.state === "procesando" ? " run" : "") }, meter(pct), el("span", { text: cap(label) }));
}

/* vista previa al pasar el mouse (como YouTube): tras medio segundo, el video descargado se reproduce sin
   sonido en la miniatura, desde donde ibas o desde el 10 %; al salir se quita. Una sola a la vez, nunca con
   «menos movimiento» del sistema ni en pantallas táctiles, y nunca si solo se descargó el audio. */
const hoverState = { timer: 0, video: null };
function hoverPreview(thumb, v) {
  clearTimeout(hoverState.timer);
  hoverState.video?.remove();
  hoverState.video = null;
  if (!thumb || !v?.media || v.audio_only || !matchMedia("(hover: hover)").matches
    || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  hoverState.timer = setTimeout(() => {
    const start = (v.position || 0) > 5 && v.duration && v.position < v.duration - 10 ? v.position : (v.duration || 0) * 0.1;
    const vid = el("video", { class: "hover-preview", muted: true, autoplay: true, playsinline: true, loop: true, preload: "auto",
      src: `${v.media}#t=${Math.floor(start)}` });
    vid.muted = true;
    vid.addEventListener("canplay", () => vid.paused && vid.play().catch(() => {}), { once: true });
    vid.addEventListener("playing", () => vid.classList.add("on"), { once: true });
    thumb.append(vid);
    hoverState.video = vid;
    vid.play().catch(() => {});
  }, 500);
}

function card(v, coll, i) {
  const pct = v.duration ? Math.min(100, (v.position || 0) / v.duration * 100) : 0;
  const pending = pendingText(v);
  const pick = el("input", { type: "checkbox", class: "pick", "aria-label": t("Seleccionar"), checked: lib.picked.has(v.id),
    on: { change: (e) => {
      if (e.target.checked) lib.picked.add(v.id); else lib.picked.delete(v.id);
      renderLibrary();
    } } });
  const canOpen = !!v.media || isRemote(v);
  // abrir: toda la miniatura (y el título), como en YouTube; al pasar el mouse aparece el botón de reproducir
  const open = (e) => {
    if (!canOpen || e.target.closest(".pick")) return;
    setContext({ name: coll.name, coll: coll.id, auto: coll.kind === "playlist" });
    playItem(v.id);
  };
  const thumb = el("div", { class: "thumb" + (canOpen ? " open" : ""), title: canOpen ? t("Ver") : t("La copia del archivo aún no está en la biblioteca"),
    on: { click: open, mouseenter: () => hoverPreview(thumb, v), mouseleave: () => hoverPreview(null) } }, pick,
    v.thumb ? el("img", { src: v.thumb, alt: "", loading: "lazy" }) : patternEl(v.id, "fill", 8, 4.5),
    coll.kind === "playlist" ? el("span", { class: "chip solid num", text: String(i + 1) }) : null,
    pending ? el("span", { class: "pending-dl", text: cap(pending) }) : null,
    // abajo a la derecha: el idioma en que se habla (EN, PT…) y la duración
    v.lang || v.duration ? el("span", { class: "tchips" },
      v.lang ? el("span", { class: "chip lang", text: v.lang.toUpperCase(), title: t("En {lang}", { lang: langName(v.lang) }) }) : null,
      v.duration ? el("span", { class: "chip dur", text: fmtDur(v.duration) }) : null) : null,
    v.audio_only ? el("span", { class: "chip aud", title: t("Solo se descargó el audio") }, icon("music"), t("Solo audio")) : null,
    pct > 1 ? el("div", { class: "prog" }, Object.assign(el("i"), { style: `width:${pct}%` })) : null,
    v.media ? progressRing(jobOf(v.id) && jobOf(v.id).state !== "listo" ? jobOf(v.id) : v.progress) : null,
    canOpen ? playDisc(downloadPct(v)) : null);
  const sub = [v.channel, { youtube: "YouTube", link: "Dropbox" }[v.source] || t("archivo")].filter(Boolean).join(" · ");
  const job = jobOf(v.id);
  const acts = [
    // sin «Ver» ni «Continuar»: toda la tarjeta lo abre (como en las plataformas de video); aquí, lo que se puede
    // hacer según su estado y, a la derecha, exportar
    canDownload(v) ? btn(t("Descargar sin abrir"), { icon: "download", variant: "ghost", cls: "icon", title: t("Descargar sin abrir"),
      onClick: () => downloadOnly(v) }) : null,
    canProcess(v) ? btn(t("Procesar"), { icon: "spark", variant: "ghost", cls: "import-only", title: t("Traducir y doblar en segundo plano"),
      onClick: () => send({ type: "queue_add", video: v.id }) }) : null,
    v.audio_only && isRemote(v) ? btn(fetchLabel(job) || t("Descargar video"), { icon: "film", variant: "ghost", cls: "import-only act-fetch",
      disabled: !!fetchLabel(job),
      title: t("Solo se descargó el audio. Descarga el video completo sin volver a traducirlo"),
      onClick: () => send({ type: "queue_video", videos: [v.id] }) }) : null,
    el("span", { class: "grow" }),
    // «⋯»: el mismo menú del clic derecho (allí «Quitar de la colección» se lee con su nombre; una «X» sola se
    // confundía con cancelar un proceso)
    btn(t("Más opciones"), { icon: "dots", variant: "ghost", cls: "icon", title: t("Más opciones"),
      onClick: (e) => { e.stopPropagation(); openMenu(videoMenu(v, coll), e.currentTarget.getBoundingClientRect()); } }),
    btn(t("Exportar"), { icon: "download", variant: "ghost", cls: "icon", title: t("Exportar (video, audio, subtítulos…)"), onClick: () => openExport([v.id]) }),
  ].flat().filter(Boolean);
  const card = el("article", { class: "card" + (lib.picked.has(v.id) ? " picked" : "") + (pending ? " pending" : "") + (canOpen ? " open" : ""),
    "data-id": v.id, "data-coll": coll.id, tabIndex: canOpen ? 0 : null,
    on: {
      // un clic en cualquier parte la abre, menos en sus botones y la casilla de selección
      click: (e) => { if (!e.target.closest("button, a, input, .thumb, h3")) open(e); },
      keydown: (e) => { if (e.key === "Enter" && e.target === e.currentTarget) open(e); },
    } }, thumb,
    el("div", { class: "meta" }, el("h3", { class: canOpen ? "open" : "", text: v.title || v.id, on: { click: open } }), el("p", { text: sub })),
    progressBar(v),
    acts.length ? el("div", { class: "actions" }, ...acts) : null);
  return card;
}

// centro de la miniatura: reproducir, o un anillo con el avance mientras se descarga
// aún sin descargar (YouTube) y sin bajarse ahora mismo: se puede descargar sin abrirlo
const canDownload = (v) => !v.media && isRemote(v) && downloadPct(v) === null && document.body.classList.contains("can-import");
function downloadOnly(v) {
  send({ type: "queue_add", video: v.id, front: true, download_only: true });
  toast(t("Se descargará y quedará en la biblioteca sin abrirse"), "ok");
}

// sobre la miniatura solo va el avance de una descarga; el botón de reproducir no (el de abajo ya dice «Ver»)
function playDisc(dl) {
  return dl === null
    ? null
    : el("span", { class: "play dl", style: `--p:${dl}`, title: t("Descargando {pct} %", { pct: dl }) }, el("b", { text: `${dl}%` }));
}

// avance de descarga de un video sin copia (la cola o al abrirlo); null si no se descarga
function downloadPct(v) {
  if (v.media) return null;
  const d = state.downloads[v.id.slice(3)] || jobOf(v.id)?.dl;
  if (!d) return null;
  // video y audio se bajan por separado: se reparten la barra; unir y preparar es el final
  return d.stage === "video" ? Math.round(d.pct * 0.85) : d.stage === "audio" ? 85 + Math.round(d.pct * 0.1)
    : d.stage === "buscando" ? 0 : 97;
}

function playFromLibrary(v) {
  const resume = v.position > 5 && v.position < (v.duration || 0) - 10 ? v.position : 0;
  loadVideo(v.media, v.id, v.title, v.audio, { fromLibrary: true, position: resume, keepContext: true });
  setView("player");
}

// abre un video de la colección actual (si es de una playlist y no está
// descargado, se descarga primero y se abre al terminar)
function playItem(id) {
  const v = lib.videos[id];
  if (!v) return;
  if (v.media) return playFromLibrary(v);
  if (isRemote(v)) {
    lib.openWhenReady = id;
    send({ type: "queue_add", video: id, front: true });
    toast(t("Se abrirá cuando termine la descarga"), "ok");
  }
}

function canProcess(v) {
  const job = jobOf(v.id);
  const inQueue = job && (job.state === "en cola" || job.state === "procesando");
  return (!!v.media || isRemote(v)) && !inQueue && (!v.progress || v.progress.dub < 0.97);
}

/* ------------------------------------------------------------ siguientes */
function setContext(ctx) { lib.ctx = ctx; }

function contextItems() {
  const c = lib.ctx;
  if (!c) return [];
  if (c.coll) return (lib.collections.find((x) => x.id === c.coll) || { items: c.items || [] }).items;
  return c.items || [];
}

// video abierto del que solo se bajó el audio: «Bajar video» en su barra (y en el clic derecho)
const needsVideo = (v) => !!v && v.audio_only && isRemote(v);
// texto de un botón que trabaja: «Bajando video 42 %» (o en espera, si aún no empezó)
function fetchLabel(j) {
  if (!j?.fetch_video) return null;
  if (!j.dl) return t("En espera de descarga");
  const pct = j.dl.stage === "video" ? Math.round(j.dl.pct * 0.9) : j.dl.stage === "audio" ? 90 + Math.round(j.dl.pct * 0.08) : 99;
  return t("Bajando video {pct} %", { pct });
}
// botón trabajando: con la barra angosta (solo íconos) igual muestra lo corto (el porcentaje)
function setWorking(b, label) {
  b.classList.toggle("working", !!label);
  b.dataset.short = label ? ((label.match(/\d+ %/) || ["…"])[0]) : "";
}
function syncFetchBtn() {
  const b = $("#fetch-video");
  const v = lib.videos[state.videoId];
  b.hidden = !needsVideo(v);
  if (b.hidden) return;
  const label = fetchLabel(jobOf(v.id));
  setBtn(b, label || t("Descargar video"), "film");
  b.disabled = !!label;
  setWorking(b, label);
}
// «Exportar» del video abierto: «Exportando 40 %» mientras se arma
function syncExportBtn() {
  const b = $("#export-btn");
  const x = state.videoId && lib.exports.find((e) => (e.videos || []).includes(state.videoId) && !["listo", "error"].includes(e.state));
  const label = x ? (x.state === "exportando" ? t("Exportando {pct} %", { pct: x.pct || 0 }) : t("En espera para exportar")) : "";
  setBtn(b, label || t("Exportar"), "download");
  b.disabled = !!x;
  setWorking(b, label);
}
function fetchVideo(id) {
  send({ type: "queue_video", videos: [id] });
  toast(t("Video completo en la cola de descargas. La traducción se conserva."), "ok");
  const b = $("#fetch-video");
  setBtn(b, t("En espera de descarga"), "film");
  b.disabled = true;
}
$("#fetch-video").addEventListener("click", () => state.videoId && fetchVideo(state.videoId));

function renderUpNext(scroll) {
  const items = contextItems().filter((id) => lib.videos[id]);
  const has = items.length > 1;
  updateSideTabs();
  if (!has) return;
  if (lib.showUpNext) { lib.showUpNext = false; setSideTab("upnext"); return; }
  const ol = $("#upnext");
  const pl = lib.ctx.coll && lib.collections.find((x) => x.id === lib.ctx.coll)?.kind === "playlist";
  const frag = document.createDocumentFragment();
  frag.append(el("li", { class: "head", text: pl ? t("Playlist · {name}", { name: lib.ctx.name }) : lib.ctx.name }));
  items.forEach((id, i) => {
    const v = lib.videos[id];
    const now = id === state.videoId;
    const info = [fmtDur(v.duration), cap(pendingText(v)) || (v.progress && v.progress.dub >= 0.97 ? (translatesV(v) ? t("Listo en {lang}", { lang: langName(targetLang()) }) : t("Transcrito")) : "")]
      .filter(Boolean).join(" · ");
    frag.append(el("li", { class: now ? "now" : "", "data-id": id, on: { click: () => { if (!now) playItem(id); } } },
      el("span", { class: "n", text: String(i + 1) }),
      el("div", { class: "qthumb" }, v.thumb ? el("img", { src: v.thumb, alt: "", loading: "lazy" }) : null),
      el("div", {}, el("strong", { text: v.title || id }), el("small", { text: info }))));
  });
  const top = ol.scrollTop;
  ol.replaceChildren(frag);
  ol.scrollTop = top;
  if (scroll) ol.querySelector("li.now")?.scrollIntoView({ block: "center" });
}

function playNextInContext() {
  if (!lib.ctx || prefs.autoplay_next === false) return;  // Ajustes → Video
  const items = contextItems();
  const i = items.indexOf(state.videoId);
  if (i >= 0 && i + 1 < items.length) playItem(items[i + 1]);
}

/* ------------------------------------------------------------ playlists */
function playlistAdded(m) {
  toast(t("Playlist «{name}» agregada: {n} videos a la cola.", { name: m.name, n: m.count }), "ok");
  lib.sel = m.coll;
  lib.picked.clear();
  if (currentView() !== "player") setView("library");  // viendo un video: no se sale de él
}

/* ------------------------------------------------------------ archivos locales extra */
// Copia un archivo a la biblioteca (con duración y miniatura) y lo manda a la cola.
function importLocal(file, id) {
  if (lib.videos[id]?.media) return;
  const url = URL.createObjectURL(file);
  const probe = document.createElement("video");
  probe.preload = "metadata";
  probe.muted = true;
  probe.src = url;
  probe.addEventListener("loadedmetadata", () => {
    send({ type: "lib_register", id, title: file.name, duration: probe.duration, source: "file" });
    fetch(`/api/upload/${id}?name=${encodeURIComponent(file.name)}&lib=${vaults.current || ""}`, { method: "PUT", body: file })
      .then(() => {
        if (prefs.import_mode !== "descargar") send({ type: "queue_add", video: id });
        send({ type: "library" });
      })
      .catch(() => {});
    makeThumb(url, id);
  }, { once: true });
}

/* ------------------------------------------------------------ cola en segundo plano */
function queueUpdate(m) {
  const prev = new Map(lib.queue.jobs.map((j) => [j.id, j]));
  for (const j of m.jobs) {
    const p = prev.get(j.id);
    if (!p) continue;
    const title = lib.videos[j.id]?.title || j.id;
    // no se pudo bajar (privado, solo para miembros, pide cuenta…): se avisa en vez de quedar callado en la cola
    if (p.state !== "error" && j.state === "error") toast(t("«{title}»: {error}", { title, error: j.error || t("no se pudo procesar") }), "warn");
    else if (!p.downloaded && j.downloaded) notifyLater("descargados", title);
  }
  // lo que terminó sale de la cola (vt/processor.py, `done`): se avisa una vez, aquí
  for (const d of m.done || []) {
    if (!prev.has(d.id)) continue;
    notifyLater(d.state === "listo" ? "traducidos" : "descargados", lib.videos[d.id]?.title || d.id);
  }
  const busy = (jobs) => jobs.some((j) => j.state === "en cola" || j.state === "procesando");
  if (busy(lib.queue.jobs) && !busy(m.jobs) && (m.jobs.length || m.done?.length)) notifyUser(t("Cola completada"), t("Se procesaron todos los elementos pendientes."));
  const before = lib.queue.jobs.map((j) => j.id + j.state + j.downloaded).join();
  delete m.done;
  lib.queue = m;
  // al terminar o cambiar un trabajo, refrescar el avance de las tarjetas
  if (before !== m.jobs.map((j) => j.id + j.state + j.downloaded).join()) send({ type: "library" });
  renderQueuePanel();
  renderPower();
  if (m.jobs.some((j) => j.dl || j.state === "procesando")) { refreshCards(); renderUpNext(); }
  syncFetchBtn();
}

// Panel de la cola (como las descargas del navegador): exportaciones, descargas, lo que se procesa ahora y lo
// que espera. Lo que termina sale solo (sigue en la biblioteca); lo que falló queda con su error.
// La cola es una sola (una GPU, un orden), pero cada biblioteca ve lo suyo: el panel y el
// número muestran la biblioteca abierta; la pantalla de la Cola permite ver otra o todas.
lib.qlib = null;  // null: la abierta · "all": todas · id: una en particular
function jobsOf(which) {
  const jobs = lib.queue.jobs;
  if (which === "all" || typeof vaults === "undefined" || vaults.list.length < 2) return jobs;
  const id = which || vaults.current;
  return jobs.filter((j) => (j.lib || "principal") === id);
}
const queueJobs = () => jobsOf(lib.qlib);

function renderQueuePanel() {
  const q = lib.queue;
  const mine = jobsOf(null);
  const active = mine.filter((j) => j.state === "en cola" || j.state === "procesando");
  const nDown = Object.keys(state.downloads).length;
  const nExp = lib.exports.filter((x) => x.state !== "listo" && x.state !== "error").length;
  const badge = $("#queue-badge");
  badge.textContent = String(active.length + nDown + nExp);
  badge.hidden = !(active.length + nDown + nExp);
  $("#queue-btn").classList.toggle("busy", nDown > 0 || nExp > 0 || state.power === "cargando"
    || q.jobs.some((j) => j.state === "procesando" || j.dl));
  const running = q.jobs.find((j) => j.state === "procesando");
  const blocked = q.blocked_until ? Math.max(1, Math.ceil((q.blocked_until * 1000 - Date.now()) / 60000)) : 0;
  const downloading = q.jobs.find((j) => j.dl);
  $("#queue-state").textContent = cap(blocked ? t("descargas en espera · YouTube pidió verificación · {n} min", { n: blocked })
    : q.paused
    ? (running && running.watching ? t("cola detenida · procesando el video actual") : t("cola detenida"))
    : running ? t("procesando") : downloading ? (q.careful ? t("descargando · modo cuidadoso") : t("descargando"))
    : state.power === "cargando" ? t("preparando los modelos")
    : active.length ? t("en espera") : t("sin trabajos"));
  setBtn($("#queue-toggle"), q.paused ? t("Continuar todo") : t("Detener todo"), q.paused ? "resume" : "stop");
  $("#queue-toggle").title = q.paused ? t("Reanudar las descargas y el procesamiento de la cola") : t("Detener las descargas y el procesamiento de la cola");
  $("#queue-clear").hidden = !q.jobs.some((j) => j.state === "error")
    && !lib.exports.some((x) => x.state === "listo" || x.state === "error");
  const ul = $("#queue-list");
  ul.replaceChildren();
  // exportaciones
  if (lib.exports.length) ul.append(el("li", { class: "qsec", text: t("Exportar") }));
  for (const x of lib.exports) ul.append(exportItem(x));
  // descargas de YouTube en curso (al abrir un enlace): cada etapa visible
  const downloads = Object.values(state.downloads);
  if (lib.exports.length && (downloads.length || q.jobs.length)) ul.append(el("li", { class: "qsec", text: t("Traducir") }));
  for (const d of downloads) {
    const idx = DOWNLOAD_STEPS.findIndex(([k]) => k === d.stage);
    const steps = el("div", { class: "steps" }, ...DOWNLOAD_STEPS.map(([k, text], i) =>
      el("span", { class: i < idx ? "done" : i === idx ? "now" : "", text })));
    const pct = d.stage === "video" || d.stage === "audio" ? d.pct : idx >= 3 ? 100 : 0;
    ul.append(el("li", { class: "qitem run" },
      el("div", { class: "qthumb" }),
      el("div", { class: "qbody" },
        el("strong", { text: d.title || t("Video de YouTube") }),
        steps,
        meter(pct),
        el("small", { text: downloadText(d) })),
      el("div", { class: "qactions" })));
  }
  if (!mine.length && !downloads.length && !lib.exports.length) ul.append(qEmpty("queue", t("No hay nada en la cola"),
    t("Los videos que importes en esta biblioteca aparecerán aquí con su progreso.")));
  // los trabajos, en orden de estado (lo que se descarga, primero); el resto en la pantalla de la Cola
  const jobs = orderedJobs(null, mine);
  for (const j of jobs.slice(0, 50)) ul.append(jobItem(j));
  if (jobs.length > 50) ul.append(el("li", { class: "empty-row", text: t("Y {n} más en «Ver todo»", { n: jobs.length - 50 }) }));
  const others = q.jobs.length - mine.length;
  if (others > 0) ul.append(el("li", { class: "empty-row" }, btn(t("{n} en otras bibliotecas", { n: others }), { size: "xs", variant: "ghost",
    icon: "queue", onClick: () => { closeQueue(); lib.qlib = "all"; setView("queue"); } })));
  if (currentView() === "queue") renderQueueScreen();
  syncFetchBtn();
}

/* ------------------------------------------------------------ cola: orden y elementos */
const JOB_ORDER = { descargando: 0, procesando: 1, "en cola": 2, error: 3 };
const jobKind = (j) => (j.dl ? "descargando" : j.fetch_video ? "en cola" : j.state);
function orderedJobs(kind = null, base = null) {
  const q = base || queueJobs();
  const list = kind ? q.filter((j) => jobKind(j) === kind) : q.slice();
  // estable: dentro de cada estado se respeta el orden de la cola (lo que se hace primero ya va adelante)
  return list.map((j, i) => [j, i]).sort((a, b) => (JOB_ORDER[jobKind(a[0])] ?? 9) - (JOB_ORDER[jobKind(b[0])] ?? 9) || a[1] - b[1])
    .map(([j]) => j);
}

function jobLabel(j, v) {
  const q = lib.queue;
  const dl = !j.downloaded && j.state !== "listo" && j.state !== "error";
  const pct = dl ? (j.dl?.pct || 0) : Math.round(j.dub * 100);
  const label = j.held && !j.watching && j.state !== "listo" && j.state !== "error" ? (pct ? t("detenido · {pct} %", { pct }) : t("detenido"))
    : j.fetch_video && !j.dl ? (q.blocked_until ? t("video en espera · YouTube pidió verificación") : t("en espera de descarga del video"))
    : j.state === "listo" ? t("listo")
    : j.state === "error" ? t("error")
    : j.state === "descargado" ? (transcribeMode() ? t("descargado · sin transcribir") : t("descargado · sin traducir"))
    : j.dl ? dlText(j.dl)
    : dl && j.retry_at ? t("error de descarga · se reintentará en unos minutos")
    : dl && q.blocked_until ? t("en espera · YouTube pidió verificación")
    : dl ? pendingText(v) || t("sin descargar")
    : j.state === "procesando" ? t("procesando · {pct} %", { pct })
    : j.prio ? t("siguiente") : t("en espera");
  return { pct, text: cap(j.error || label) };
}

// ¿Se puede detener o hacer primero? (lo que falló ya no está en curso)
const jobActive = (j) => j.state === "en cola" || j.state === "procesando" || !!j.dl || !!j.fetch_video;

// Abrir el video de un trabajo (desde su título o el clic derecho)
function openJob(j, v) {
  closeQueue();
  if (j.lib && j.lib !== vaults.current) return playAcross(v.id, j.lib);  // de otra biblioteca
  const pl = playlistOf(j.id);
  if (pl) setContext({ name: pl.name, coll: pl.id, auto: true });
  playItem(v.id);
}

// Acciones de la cola sobre un video: detener o seguir, hacer primero y quitar. Ver el video no va como botón
// (reproducir junto a «en espera» se confundía con reanudar la cola): se abre desde su título.
function jobItem(j) {
  const v = videoInfo(j.id) || { id: j.id, title: j.id };
  const { pct, text } = jobLabel(j, v);
  // de otra biblioteca: se nota con su insignia
  const away = j.lib && j.lib !== vaults.current ? vaultById(j.lib) : null;
  const canOpen = !!v.media || isRemote(v);
  return el("li", { class: "qitem" + (j.state === "procesando" || j.dl ? " run" : "") + (j.held ? " held" : ""), "data-id": j.id },
    el("div", { class: "qthumb" }, v.thumb ? el("img", { src: v.thumb, alt: "", loading: "lazy" }) : null),
    el("div", { class: "qbody" },
      el("strong", { text: v.title || j.id, class: canOpen ? "open" : "", title: canOpen ? t("Abrir el video") : null,
        on: canOpen ? { click: () => openJob(j, v) } : {} }),
      meter(pct),
      el("small", {}, away ? vaultBadge(away, "xs") : null, away ? `${away.name} · ${text}` : text)),
    el("div", { class: "qactions" },
      j.state === "error" ? btn(t("Reintentar"), { icon: "resume", size: "xs", cls: "import-only", title: t("Volver a ponerlo en la cola"),
        onClick: () => send({ type: "queue_add", video: j.id }) }) : null,
      jobActive(j) && !j.watching ? btn(j.held ? t("Continuar") : t("Detener"), { icon: j.held ? "resume" : "stop", size: "xs", cls: "owner-only",
        title: j.held ? t("Reanudar la descarga y el procesamiento de este video") : t("Detener la descarga y el procesamiento de este video"),
        onClick: () => send({ type: "queue_hold", video: j.id, held: !j.held }) }) : null,
      j.state === "en cola" && !j.prio && !j.watching ? btn(t("Priorizar"), { icon: "first", size: "xs", cls: "import-only",
        title: t("Pasar este video al primer lugar de la cola"), onClick: () => send({ type: "queue_add", video: j.id, front: true }) }) : null,
      btn(t("Quitar de la cola"), { icon: "x", variant: "ghost", size: "xs", cls: "owner-only", title: t("Quitar de la cola"),
        onClick: () => send({ type: "queue_remove", video: j.id }) })));
}

/* ------------------------------------------------------------ pantalla de la Cola */
// Como la página de descargas del navegador: estados a la izquierda (con su cantidad)
// y la lista a la derecha, de a 100. El avance se actualiza en su lugar (sin perder clics).
const QSECTIONS = [["todo", t("Todo")], ["descargando", t("Descargando")], ["procesando", t("Procesando")],
  ["en cola", t("En cola")], ["error", t("Con error")]];
i18nTrack(QSECTIONS);  // al cambiar de idioma, sus textos también cambian (i18n.js)
lib.qsec = "todo";
lib.qlimit = 100;

function renderQueueScreen() {
  if (currentView() !== "queue") return;
  const q = lib.queue;
  const all = queueJobs();
  const counts = Object.fromEntries(QSECTIONS.map(([k]) => [k, k === "todo" ? all.length : all.filter((j) => jobKind(j) === k).length]));
  const multi = typeof vaults !== "undefined" && vaults.list.length > 1;
  // índice
  const nav = $("#qnav");
  const libCounts = multi ? vaults.list.map((v) => jobsOf(v.id).length) : [];
  const navSig = JSON.stringify([lib.qsec, counts, lib.exports.length, lib.qlib, vaults.current, libCounts]);
  if (nav.dataset.sig !== navSig) {
    nav.dataset.sig = navSig;
    nav.replaceChildren(el("h4", { text: t("Cola") }), ...QSECTIONS.filter(([k]) => k === "todo" || counts[k]).map(([k, name]) =>
      el("button", { type: "button", class: "item" + (lib.qsec === k ? " active" : ""),
        on: { click: () => { lib.qsec = k; lib.qlimit = 100; renderQueueScreen(); } } },
        el("span", { text: name }), el("span", { text: String(counts[k]) }))));
    if (multi) {  // de qué biblioteca: la abierta (por defecto), otra o todas
      const cur = lib.qlib || vaults.current;
      const pick = (id) => { lib.qlib = id === vaults.current ? null : id; lib.qlimit = 100; $("#qlist").dataset.sig = ""; renderQueueScreen(); };
      nav.append(el("h4", { text: t("Bibliotecas") }),
        ...vaults.list.map((v, i) => el("button", { type: "button", class: "item" + (cur === v.id ? " active" : ""), on: { click: () => pick(v.id) } },
          el("span", {}, vaultBadge(v, "xs"), v.name), el("span", { text: String(libCounts[i]) }))),
        el("button", { type: "button", class: "item" + (cur === "all" ? " active" : ""), on: { click: () => pick("all") } },
          el("span", { text: t("Todas") }), el("span", { text: String(q.jobs.length) })));
    }
    if (lib.exports.length || lib.qsec === "exportar") {  // la sección abierta no desaparece al vaciarse
      nav.append(el("h4", { text: t("Exportar") }), el("button", { type: "button", class: "item" + (lib.qsec === "exportar" ? " active" : ""),
        on: { click: () => { lib.qsec = "exportar"; renderQueueScreen(); } } },
        el("span", { text: t("Exportaciones") }), el("span", { text: String(lib.exports.length) })));
    }
  }
  // encabezado: estado y acciones generales
  const blocked = q.blocked_until ? Math.max(1, Math.ceil((q.blocked_until * 1000 - Date.now()) / 60000)) : 0;
  const head = $("#qhead");
  const title = (QSECTIONS.find(([k]) => k === lib.qsec) || [, t("Exportaciones")])[1];
  const headSig = JSON.stringify([title, q.paused, blocked, $("#queue-state").textContent, counts.error, lib.exports.length]);
  if (head.dataset.sig !== headSig) {
    head.dataset.sig = headSig;
    head.replaceChildren(
      el("h2", { text: title }),
      el("span", { class: "label", text: $("#queue-state").textContent }),
      el("div", { class: "acts owner-only" },
        btn(q.paused ? t("Continuar todo") : t("Detener todo"), { icon: q.paused ? "resume" : "stop",
          title: q.paused ? t("Reanudar las descargas y el procesamiento de la cola") : t("Detener las descargas y el procesamiento de la cola"),
          onClick: () => send({ type: q.paused ? "queue_resume" : "queue_pause" }) }),
        blocked ? btn(t("Reintentar descargas"), { icon: "download", onClick: () => send({ type: "queue_unblock" }) }) : null,
        counts.error || lib.exports.some((x) => x.state === "listo" || x.state === "error") ? btn(t("Limpiar terminados"), { icon: "check", variant: "ghost",
          onClick: () => $("#queue-clear").click() }) : null));
  }
  // lista
  const ul = $("#qlist");
  if (lib.qsec === "exportar") {
    ul.dataset.sig = "exportar";  // distinta de cualquier lista de la cola (también de la vacía)
    ul.replaceChildren(...lib.exports.map(exportItem));  // con sus botones (una copia no los traería)
    if (!lib.exports.length) ul.append(qEmpty("download", t("No hay exportaciones en curso"),
      t("Exporta un video, una colección o una selección para ver su progreso aquí.")));
    return;
  }
  const jobs = orderedJobs(lib.qsec === "todo" ? null : lib.qsec);
  const shown = jobs.slice(0, lib.qlimit);
  const sig = lib.qsec + ":" + shown.map((j) => j.id + jobKind(j) + (j.prio ? "p" : "") + (j.held ? "h" : "") + (j.watching ? "w" : "")).join("|");
  if (ul.dataset.sig === sig) {  // misma lista: solo el avance y el texto, en su lugar
    for (const li of ul.querySelectorAll(".qitem[data-id]")) {
      const j = lib.queue.jobs.find((x) => x.id === li.dataset.id);
      if (!j) continue;
      const { pct, text } = jobLabel(j, lib.videos[j.id] || { id: j.id });
      li.querySelector(".meter > i").style.width = `${pct}%`;
      const small = li.querySelector("small");
      if (small.textContent !== text) small.textContent = text;
    }
    return;
  }
  ul.dataset.sig = sig;
  ul.replaceChildren(...shown.map(jobItem));
  if (!shown.length) ul.append(lib.qsec === "todo"
    ? qEmpty("queue", t("No hay nada en la cola"), t("Los videos que importes para traducir o descargar aparecerán aquí con su progreso."))
    : qEmpty("queue", t("Sin elementos"), t("Los videos en este estado aparecerán aquí.")));
  if (jobs.length > shown.length) {
    ul.append(el("li", { class: "empty-row" }, btn(t("Mostrar más ({n})", { n: jobs.length - shown.length }), {
      icon: "plus", onClick: () => { lib.qlimit += 100; renderQueueScreen(); } })));
  }
}

// lista vacía de la pantalla Cola: el estado vacío como elemento de la lista
const qEmpty = (ic, title, text) => emptyState(ic, title, text, "li");

function openQueue() { renderQueuePanel(); $("#queue-pop").hidden = false; }
function closeQueue() { $("#queue-pop").hidden = true; }
$("#queue-btn").addEventListener("click", (e) => { e.stopPropagation(); $("#queue-pop").hidden ? openQueue() : closeQueue(); });
$("#queue-pop").addEventListener("click", (e) => e.stopPropagation());
// se cierra al tocar cualquier cosa fuera (también «Agregar» y lo que detiene el clic); un menú abierto desde
// el panel no cuenta
document.addEventListener("pointerdown", (e) => {
  if (!e.target.closest(".queue-wrap, .menu, dialog")) closeQueue();
}, true);
$("#queue-full").addEventListener("click", () => { closeQueue(); setView("queue"); });
$("#queue-toggle").addEventListener("click", () => send({ type: lib.queue.paused ? "queue_resume" : "queue_pause" }));
$("#queue-clear").addEventListener("click", () => {
  send({ type: "queue_clear" });
  for (const x of lib.exports) if (x.state === "listo" || x.state === "error") send({ type: "export_remove", job: x.id });
});

/* ------------------------------------------------------------ exportar */
const TEXT_KINDS = ["srt_es", "srt_orig", "txt", "txt_es", "txt_orig", "summary"];  // vt/exporter.py
let exportVideos = [];
let exportFolder = "";  // exportado desde un canal, colección o playlist: todo en una carpeta con su nombre
function openExport(ids, name = "", coll = null) {
  exportVideos = ids.filter((id) => lib.videos[id]);
  exportFolder = coll && coll.kind !== "auto" ? coll.name : "";
  // solo los grupos que hay en el aside: sin colecciones o sin playlists, esa opción no aparece
  for (const b of $("#export-layout").querySelectorAll(".seg")) {
    const kind = { collection: "propia", playlist: "playlist" }[b.dataset.layout];
    b.hidden = !!kind && !lib.collections.some((c) => c.kind === kind && c.items.some((i) => exportVideos.includes(i)));
  }
  setExportLayout(exportPref);
  if (!exportVideos.length) return;
  const one = exportVideos.length === 1;
  const first = lib.videos[exportVideos[0]];
  $("#export-title").textContent = one ? first.title || first.id : name || t("{n} videos", { n: exportVideos.length });
  $("#export-sub").textContent = one ? "" : exportToFolder() ? t("{n} videos · en una carpeta", { n: exportVideos.length }) : t("{n} videos · un archivo .zip", { n: exportVideos.length });
  $("#export-form").dataset.name = one ? "" : name || "videos";
  // la miniatura de lo que se exporta (la del primero; con varios, cuántos son en una esquina)
  const thumb = $("#export-thumb");
  thumb.replaceChildren(first.thumb ? el("img", { src: first.thumb, alt: "" }) : patternEl(first.id, "fill", 8, 4.5));
  thumb.classList.toggle("many", !one);
  thumb.dataset.n = one ? "" : String(exportVideos.length);
  updateExportNote();
  $("#export-dlg").showModal();
}
function updateExportNote() {
  const kinds = [...$("#export-form").querySelectorAll("input[name=kind]:checked")].map((x) => x.value);
  $("#export-go").disabled = !kinds.length;
  // el botón dice cuántos archivos salen (con varios videos, van en una carpeta o un .zip)
  const files = kinds.length * Math.max(1, exportVideos.length);
  setBtn($("#export-go"), files === 1 ? t("Exportar 1 archivo") : t("Exportar {n} archivos", { n: files }), "download");
  $("#export-audio").hidden = !kinds.some((k) => k.endsWith("_audio"));
  $("#export-video").hidden = !kinds.some((k) => k.endsWith("_video"));
  $("#export-dest").hidden = !(state.access?.local && state.access?.owner);  // una carpeta de este equipo
  $("#export-layout").hidden = exportVideos.length < 2 || !!exportFolder;  // uno solo no lleva carpetas
  const vs = exportVideos.map((id) => lib.videos[id]);
  const needDub = kinds.some((k) => k.startsWith("es_"))
    ? vs.filter((v) => translatesV(v) && !(v.progress && v.progress.dub >= 0.99)).length : 0;
  const onlyText = kinds.every((k) => TEXT_KINDS.includes(k));
  const needDl = onlyText ? 0 : vs.filter((v) => !v.media).length;
  const needText = !needDub && kinds.some((k) => TEXT_KINDS.includes(k))
    ? vs.filter((v) => !(v.progress && v.progress.asr >= 0.99)).length : 0;
  const parts = [];
  if (needDl) parts.push(exportVideos.length === 1 ? t("se descarga primero") : t("{n} se descargan primero", { n: needDl }));
  const audioOnly = kinds.some((k) => k.endsWith("_video")) ? vs.filter((v) => v.audio_only).length : 0;
  if (audioOnly) parts.push(exportVideos.length === 1 ? t("se descargará primero el video completo")
    : t("{n} sin video completo se descargarán primero", { n: audioOnly }));
  if (needText) parts.push(exportVideos.length === 1 ? t("se exportará al terminar la transcripción")
    : t("{n} se exportarán al terminar la transcripción", { n: needText }));
  if (needDub) parts.push(exportVideos.length === 1 ? t("se exportará al terminar el doblaje")
    : t("{n} se exportarán al terminar el doblaje", { n: needDub }));
  const needSum = kinds.includes("summary") ? vs.filter((v) => !v.summarized).length : 0;
  if (needSum) parts.push(exportVideos.length === 1 ? t("se generará el resumen antes de exportar")
    : t("{n} sin resumen se resumirán antes de exportar", { n: needSum }));
  // lo que más se achica con la calidad: el audio suelto (≈ kbps × 0,45 MB por hora)
  const nAudio = kinds.filter((k) => k.endsWith("_audio")).length;
  const secs = vs.reduce((n, v) => n + (v.duration || 0), 0);
  if (nAudio && secs) parts.push(t("audio ≈ {size}", { size: fmtBytes(nAudio * secs * AUDIO_KBPS[exportAudio][exportQuality] * 125) }));
  $("#export-note").textContent = parts.join(" · ");
  $("#export-note").textContent = $("#export-note").textContent.replace(/^./, (c) => c.toUpperCase());
}
$("#export-form").addEventListener("change", updateExportNote);
// formato y calidad del audio suelto (traducido y original), calidad del video y carpeta donde
// se guarda; se recuerdan en este navegador (vt/exporter.py: AUDIO_CODEC, VIDEO_HEIGHT)
const AUDIO_KBPS = { m4a: { alta: 160, media: 96, liviana: 64 }, mp3: { alta: 192, media: 128, liviana: 64 },
  opus: { alta: 128, media: 64, liviana: 32 } };
let exportAudio = "m4a", exportQuality = "alta", exportVideoQ = "original";
const rememberExport = (k, v) => { try { localStorage.setItem(k, v); } catch {} };
const recallExport = (k) => { try { return localStorage.getItem(k) || ""; } catch { return ""; } };
function syncExportOpts() {
  const seg = (row, key, value) => { for (const b of $(row).querySelectorAll(".seg")) b.classList.toggle("on", b.dataset[key] === value); };
  seg("#export-fmt", "fmt", exportAudio);
  seg("#export-quality", "q", exportQuality);
  seg("#export-video", "v", exportVideoQ);
  for (const s of $("#export-form").querySelectorAll(".audio-fmt")) s.textContent = exportAudio === "opus" ? "Opus" : exportAudio.toUpperCase();
  const folder = $("#export-dest-folder");
  // la carpeta fija (Ajustes › Exportar): sus dos últimas partes (la ruta entera al pasar el mouse)
  const dir = prefs.export_dir || "";
  setBtn(folder, dir ? shortPath(dir) : t("Elegir carpeta"), "folder");
  folder.title = dir;
  seg("#export-dest", "dest", prefs.export_ask === "carpeta" && dir ? "folder" : "ask");
  // a una carpeta, varios archivos van sueltos (sin .zip), en una carpeta con el nombre de lo exportado
  if (exportVideos.length > 1) $("#export-sub").textContent = exportToFolder() ? t("{n} videos · en una carpeta", { n: exportVideos.length }) : t("{n} videos · un archivo .zip", { n: exportVideos.length });
  updateExportNote();
}
// dónde guardar (solo el dueño, en este equipo): preguntar con el cuadro de Windows al exportar o la carpeta
// fija. Es la preferencia de Exportar: cambiarla aquí la cambia allá. Desde otro equipo, se descarga
const exportToFolder = () => !!(state.access?.local && state.access?.owner);
const shortPath = (p) => p.split(/[\\/]/).filter(Boolean).slice(-2).join("\\");
exportAudio = AUDIO_KBPS[recallExport("vt-export-audio")] ? recallExport("vt-export-audio") : "m4a";
exportQuality = AUDIO_KBPS.m4a[recallExport("vt-export-quality")] ? recallExport("vt-export-quality") : "alta";
exportVideoQ = ["480p", "360p"].includes(recallExport("vt-export-video")) ? recallExport("vt-export-video") : "original";
syncExportOpts();
$("#export-fmt").addEventListener("click", (e) => {
  const b = e.target.closest(".seg");
  if (b) { exportAudio = b.dataset.fmt; rememberExport("vt-export-audio", exportAudio); syncExportOpts(); }
});
$("#export-quality").addEventListener("click", (e) => {
  const b = e.target.closest(".seg");
  if (b) { exportQuality = b.dataset.q; rememberExport("vt-export-quality", exportQuality); syncExportOpts(); }
});
$("#export-video").addEventListener("click", (e) => {
  const b = e.target.closest(".seg");
  if (b) { exportVideoQ = b.dataset.v; rememberExport("vt-export-video", exportVideoQ); syncExportOpts(); }
});
$("#export-dest").addEventListener("click", (e) => {
  const b = e.target.closest(".seg");
  if (!b) return;
  // «Elegir carpeta» (o la ya elegida, otra vez): el cuadro de Windows; el servidor la guarda en Ajustes
  if (b.dataset.dest === "folder" && (!prefs.export_dir || prefs.export_ask === "carpeta")) return send({ type: "export_pick_folder" });
  setPref("export_ask", b.dataset.dest === "folder" ? "carpeta" : "preguntar");
  syncExportOpts();
});
function exportFolderPicked() { syncExportOpts(); }
// carpetas del .zip (desde Todos, Recientes o una búsqueda), como los grupos del aside; se recuerda en este navegador
let exportLayout = "channel", exportPref = "channel";  // la que se usa · la elegida (si ese grupo no está, Canales)
function setExportLayout(v) {
  exportLayout = ["flat", "collection", "playlist"].includes(v) ? v : "channel";
  if ($(`#export-layout .seg[data-layout="${exportLayout}"]`)?.hidden) exportLayout = "channel";
  for (const b of $("#export-layout").querySelectorAll(".seg")) b.classList.toggle("on", b.dataset.layout === exportLayout);
}
try { exportPref = localStorage.getItem("vt-export-layout") || "channel"; } catch {}
setExportLayout(exportPref);
$("#export-layout").addEventListener("click", (e) => {
  const b = e.target.closest(".seg");
  if (!b) return;
  setExportLayout(exportPref = b.dataset.layout);
  try { localStorage.setItem("vt-export-layout", exportPref); } catch {}
});
$("#export-dlg").addEventListener("close", () => {
  if ($("#export-dlg").returnValue !== "ok") return;
  const kinds = [...$("#export-form").querySelectorAll("input[name=kind]:checked")].map((x) => x.value);
  if (kinds.length) send({ type: "export", videos: exportVideos, kinds, name: $("#export-form").dataset.name, audio: exportAudio,
    quality: exportQuality, video: exportVideoQ,
    layout: exportVideos.length < 2 ? "flat" : exportFolder ? "folder" : exportLayout, folder: exportFolder });
});
$("#export-btn").addEventListener("click", () => { if (state.videoId) openExport([state.videoId]); });
// el diálogo con un solo tipo marcado (p. ej. «Exportar el resumen» desde su menú)
function checkOnlyKind(kind) {
  for (const x of $("#export-form").querySelectorAll("input[name=kind]")) x.checked = x.value === kind;
  updateExportNote();
}

function exportStarted(id) {
  lib.mine.add(id);
  openQueue();
}
function exportsUpdate(m) {
  lib.exports = m.jobs;
  syncExportBtn();
  for (const x of m.jobs) {
    // lo que pidió esta pestaña se descarga solo al terminar
    if (x.state === "listo" && lib.mine.has(x.id) && !lib.delivered.has(x.id)) {
      lib.delivered.add(x.id);
      if (!x.path) download(x);
      toast(x.skipped ? (x.skipped === 1 ? t("Exportación lista: {name} · 1 no se pudo exportar (ver omitidos.txt)", { name: x.name })
          : t("Exportación lista: {name} · {n} no se pudieron exportar (ver omitidos.txt)", { name: x.name, n: x.skipped }))
        : t("Exportación lista: {name}", { name: x.name }), "ok", x.path ? { label: t("Mostrar en el Explorador"), onClick: () => revealExport(x) } : undefined);
      notifyUser(t("Exportación lista"), x.name);
    }
    if (x.state === "error" && lib.mine.has(x.id) && !lib.delivered.has(x.id)) {
      lib.delivered.add(x.id);
      toast(t("No se pudo exportar «{name}»: {error}", { name: x.name, error: x.error }));
      notifyUser(t("No se pudo exportar"), x.name);
    }
  }
  renderQueuePanel();
}
function revealExport(x) {
  send({ type: "export_reveal", job: x.id });
}
function download(x) {
  const a = el("a", { href: x.url, download: "" });
  document.body.append(a);
  a.click();
  a.remove();
}

/* ------------------------------------------------------------ guardar en colección */
function renderSaveList() {
  const ul = $("#save-list");
  ul.replaceChildren();
  const own = lib.collections.filter((c) => c.kind === "propia");
  for (const c of own) {
    const box = el("input", { type: "checkbox", checked: c.items.includes(state.videoId),
      on: { change: (e) => send({ type: "coll_toggle", coll: c.id, video: state.videoId, on: e.target.checked }) } });
    ul.append(el("li", {}, el("label", {}, box, el("span", { text: c.name }))));
  }
  if (!own.length) ul.append(emptyState("bookmark", t("Aún no tienes colecciones"), t("Escribe un nombre abajo para crear la primera."), "li"));
}
function openSave() { renderSaveList(); $("#save-pop").hidden = false; }
function closeSave() { $("#save-pop").hidden = true; }
$("#save").addEventListener("click", (e) => { e.stopPropagation(); $("#save-pop").hidden ? openSave() : closeSave(); });
$("#save-pop").addEventListener("click", (e) => e.stopPropagation());
document.addEventListener("click", closeSave);
$("#save-new").addEventListener("submit", (e) => {
  e.preventDefault();
  const name = $("#save-name").value.trim();
  if (name && state.videoId) send({ type: "coll_create", name, video: state.videoId });
  $("#save-name").value = "";
});

/* ------------------------------------------------------------ registro al abrir */
// Lo llama loadVideo: registra el video y, si es un archivo local, sube una copia
// y su miniatura para poder volver a verlo desde la biblioteca.
function libOnOpen({ id, name, file, fromLibrary, position, keepContext }) {
  const known = !!lib.videos[id];
  const pl = playlistOf(id);
  if (!fromLibrary && !known && !pl) lib.promptSave = true;
  // "Siguientes": la colección desde donde se abrió; si no, su playlist
  if (!keepContext && lib.keepCtxFor !== id) {
    lib.ctx = pl ? { name: pl.name, coll: pl.id, auto: true } : null;
  }
  lib.keepCtxFor = null;
  lib.resynced = null;
  renderUpNext(true);
  // el aviso pendiente del video anterior (si no llegó a cargar) no se aplica a este
  if (lib.onMeta) vEn.removeEventListener("loadedmetadata", lib.onMeta);
  vEn.addEventListener("loadedmetadata", lib.onMeta = function once() {
    vEn.removeEventListener("loadedmetadata", once);
    lib.onMeta = null;
    if (state.videoId !== id) return;
    if (position) vEn.currentTime = position;
    // anotarlo en la biblioteca (duración, origen) es de quien puede importar; un invitado que solo ve, solo lo mira
    if (canImport()) send({ type: "lib_register", id, title: name, duration: vEn.duration,
      source: file ? "file" : id.startsWith("yt_") ? "youtube" : id.startsWith("lk_") ? "link" : "file" });
    if (file) {
      if (!lib.videos[id]?.media) {
        fetch(`/api/upload/${id}?name=${encodeURIComponent(file.name)}&lib=${vaults.current || ""}`, { method: "PUT", body: file })
          .then(() => send({ type: "library" })).catch(() => {});
      }
      if (!lib.videos[id]?.thumb) makeThumb(URL.createObjectURL(file), id);
    }
  });
}

function makeThumb(src, id) {
  // fotograma al 10 % del video (máx. 30 s), en un <video> aparte
  const v = document.createElement("video");
  v.muted = true;
  v.preload = "auto";
  v.src = src;
  v.addEventListener("loadedmetadata", () => { v.currentTime = Math.min(30, (v.duration || 10) * 0.1); });
  v.addEventListener("seeked", () => {
    const c = document.createElement("canvas");
    c.width = 480;
    c.height = Math.round(480 * (v.videoHeight / v.videoWidth || 9 / 16));
    c.getContext("2d").drawImage(v, 0, 0, c.width, c.height);
    c.toBlob((b) => b && fetch(`/api/thumb/${id}?lib=${vaults.current || ""}`, { method: "PUT", body: b }).then(() => send({ type: "library" })),
      "image/jpeg", 0.82);
  }, { once: true });
}

setView("library");
renderUpNext();

/* ------------------------------------------------------------ miniatura */
$("#mini-back").addEventListener("click", (e) => { e.stopPropagation(); setView("player"); });
$("#mini-close").addEventListener("click", (e) => {
  e.stopPropagation();
  vEn.pause();
  send({ type: "unwatch" });
  lib.mini = false;
  document.body.classList.remove("mini");
});


/* ------------------------------------------------------------ búsqueda: videos, lo que se dice y colecciones */
let searchTimer = null;
$("#lib-q").addEventListener("input", () => {
  clearTimeout(searchTimer);
  const q = $("#lib-q").value.trim();
  if (q.length < 2) { if (!q) closeSearch(true); return; }
  searchTimer = setTimeout(() => send({ type: "search", q }), 350);
});
$("#lib-search").addEventListener("submit", (e) => {
  e.preventDefault();
  const q = $("#lib-q").value.trim();
  if (q.length >= 2) send({ type: "search", q });
});
$("#lib-q").addEventListener("keydown", (e) => { if (e.key === "Escape") closeSearch(true); });
document.addEventListener("keydown", (e) => {
  if (e.key === "/" && currentView() === "library" && !e.target.closest("input, textarea, dialog")) {
    e.preventDefault();
    $("#lib-q").focus();
  }
});

function searchResults(m) {
  if (m.q.trim() !== $("#lib-q").value.trim()) return;  // llegó tarde: ya se escribió otra cosa
  lib.search = m;
  lib.sel = lib.sel || "recent";
  renderLibrary();
}
function closeSearch(render = false) {
  if (!lib.search && !render) return;
  lib.search = null;
  if (render) { $("#lib-q").value = ""; lib.shelfSig = ""; renderLibrary(); }
}

// texto con la coincidencia marcada (subrayada, sin resaltado tipo marcador)
function highlight(text, q) {
  const norm = (t) => t.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
  const i = norm(text).indexOf(norm(q));
  if (i < 0) return document.createTextNode(text);
  return el("span", {}, text.slice(0, i), el("b", { class: "hl", text: text.slice(i, i + q.length) }), text.slice(i + q.length));
}

function openAt(v, t) {
  if (!v?.media) return playItem(v.id);
  setContext(null);
  loadVideo(v.media, v.id, v.title, v.audio, { fromLibrary: true, position: Math.max(0, t - 1), keepContext: true });
  setView("player");
}

// lo que coincide en la biblioteca abierta (sin ir al servidor): títulos y canales de videos, y
// colecciones (propias, playlists, categorías y canales)
function searchLibrary(q) {
  const norm = (t) => (t || "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
  const n = norm(q);
  const videos = Object.values(lib.videos).filter((v) => norm(v.title).includes(n) || norm(v.channel).includes(n))
    .sort((a, b) => (b.opened || b.added || 0) - (a.opened || a.added || 0));
  const colls = lib.collections.filter((c) => c.items?.length && norm(c.name).includes(n));
  return { videos, colls };
}

function renderSearch() {
  const m = lib.search;
  const found = searchLibrary(m.q);
  const lines = m.total;
  const head = $("#shelf-head");
  head.classList.remove("has-banner");
  const count = [found.videos.length && (found.videos.length === 1 ? t("1 video") : t("{n} videos", { n: found.videos.length })),
    lines && (lines === 1 ? t("1 frase") : t("{n} frases", { n: lines })),
    found.colls.length && (found.colls.length === 1 ? t("1 colección") : t("{n} colecciones", { n: found.colls.length }))].filter(Boolean).join(" · ");
  head.replaceChildren(
    el("h2", { text: t("Resultados para «{q}»", { q: m.q }) }),
    el("span", { class: "label", text: count || t("sin coincidencias") }),
    el("div", { class: "acts" }, btn(t("Cerrar búsqueda"), { icon: "x", variant: "ghost", onClick: () => closeSearch(true) })));
  const grid = $("#grid");
  grid.classList.add("results");
  grid.replaceChildren();
  if (!m.results.length && !found.videos.length && !found.colls.length) {
    grid.append(emptyState("search", t("Sin coincidencias"), t("No hay videos, colecciones, canales, transcripciones ni comentarios que coincidan. Prueba con otra palabra.")));
    return;
  }
  const group = (title, ...content) => el("section", { class: "res-group" }, el("h3", { text: title }), ...content);
  if (found.videos.length) {
    grid.append(group(t("Videos"), el("div", { class: "res-cards" }, ...found.videos.slice(0, 12).map((v, i, all) =>
      card(v, { id: "", name: t("Búsqueda «{q}»", { q: m.q }), kind: "búsqueda", items: all.map((x) => x.id) }, i)))));
  }
  if (found.colls.length) {
    grid.append(group(t("Colecciones y canales"), el("div", { class: "res-colls" }, ...found.colls.slice(0, 24).map((c) =>
      el("button", { type: "button", class: "res-coll", on: { click: () => goColl(c.id) } },
        collBadge(c), el("span", { class: "res-coll-name" }, highlight(c.name, m.q)),
        el("small", { text: `${KIND_NAME[c.kind] || t("Colección")} · ${c.items.length === 1 ? t("1 video") : t("{n} videos", { n: c.items.length })}` }))))));
  }
  if (!m.results.length) return;
  const hits = el("div", { class: "res-hits" });
  grid.append(group(t("En transcripciones"), hits));
  for (const r of m.results) {
    const v = lib.videos[r.video];
    if (!v) continue;
    hits.append(el("article", { class: "hitcard" },
      el("div", { class: "qthumb", on: { click: () => openAt(v, r.hits[0].t) } }, v.thumb ? el("img", { src: v.thumb, alt: "", loading: "lazy" }) : null),
      el("div", { class: "hitbody" },
        el("h3", { text: v.title || v.id }),
        el("ul", {}, ...r.hits.map((h) => el("li", { on: { click: () => openAt(v, h.t) }, title: t("Ver desde aquí") },
          el("span", { class: "chip", text: fmtDur(h.t) }),
          el("div", {},
            el("p", {}, h.field === "en" ? highlight(h.text, m.q) : document.createTextNode(h.text)),
            h.translation ? el("p", { class: "es" }, h.field === "es" ? highlight(h.translation, m.q) : document.createTextNode(h.translation)) : null,
            h.note ? el("p", { class: "note" }, icon("comment"), " ", highlight(h.note, m.q)) : null)))))));
  }
}

/* Una exportación en la cola (panel y pantalla Cola → Exportaciones) */
const EXPORT_STATE = { exportando: () => t("exportando"), "en cola": () => t("en cola"), listo: () => t("listo"), error: () => t("error") };
function exportItem(x) {
  // guardado en una carpeta: dónde quedó (la ruta entera al pasar el mouse; clic derecho, mostrarlo en el Explorador)
  const where = x.path ? ` · ${t("en {ruta}", { ruta: shortPath(x.path.replace(/[\\/][^\\/]*$/, "")) || x.path })}` : "";
  const label = cap(x.state === "listo" ? (x.skipped ? (x.skipped === 1 ? t("listo · 1 omitido (ver omitidos.txt)") : t("listo · {n} omitidos (ver omitidos.txt)", { n: x.skipped })) : t("listo")) + where
    : x.state === "error" ? (x.error || t("error"))
    // el porcentaje adelante: un título largo lo cortaría en el panel
    : x.detail ? `${x.state === "exportando" ? `${x.pct} % · ` : ""}${x.detail}` : (EXPORT_STATE[x.state]?.() || x.state));
  const done = x.state === "listo" || x.state === "error";
  return el("li", { class: "qitem" + (x.state === "exportando" ? " run" : ""), "data-export": x.id, title: x.path || undefined },
    el("div", { class: "qthumb exp" }, icon(x.count > 1 ? "zip" : "film")),
    el("div", { class: "qbody" },
      el("strong", { text: x.name }),
      meter(x.pct),
      el("small", { text: label })),
    el("div", { class: "qactions" },
      x.state === "listo" && !x.path ? btn(t("Descargar"), { icon: "download", size: "xs", onClick: () => download(x) }) : null,
      btn(done ? t("Quitar") : t("Cancelar"), { icon: "x", variant: "ghost", size: "xs", title: done ? t("Quitar") : t("Cancelar"),
        onClick: () => send({ type: "export_remove", job: x.id }) })));
}
