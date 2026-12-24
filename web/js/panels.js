/* =====================================================================
   Panels with adjustable width: the sidebar (left) and the video panel (right: transcript,
   agent and people). Their edge is dragged; on reaching the minimum it stops there, and if dragging continues
   the sidebar switches to icons only and the video panel hides. When hidden, its edge stays on the right
   to bring it out again. Double click on an edge: the usual width. Widths are remembered (browser).
   ===================================================================== */

const PANELS = {
  aside: { min: 200, max: 420, def: 256, key: "vt-aside-w", css: "--side-w", hide: 70 },
  panel: { min: 320, max: 760, def: 380, key: "vt-panel-w", css: "--panel-w", hide: 90 },
};

function panelWidth(name, w) {
  const p = PANELS[name];
  document.documentElement.style.setProperty(p.css, `${Math.round(w)}px`);
  try { localStorage.setItem(p.key, String(Math.round(w))); } catch { /* no storage */ }
}

for (const name of Object.keys(PANELS)) {
  try {
    const w = +localStorage.getItem(PANELS[name].key);
    if (w >= PANELS[name].min && w <= PANELS[name].max) document.documentElement.style.setProperty(PANELS[name].css, `${w}px`);
  } catch { /* no storage */ }
}

function resizer(name) {
  const h = el("div", { class: `rz rz-${name}`, role: "separator", "aria-orientation": "vertical",
    title: name === "aside" ? t("Drag to resize the sidebar") : t("Drag to resize the panel") });
  h.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    h.setPointerCapture(e.pointerId);
    document.body.classList.add("resizing");
    const p = PANELS[name];
    const startW = parseFloat(getComputedStyle(document.documentElement).getPropertyValue(p.css)) || p.def;
    const right = name === "panel" ? (($("#side").offsetParent && $("#side").getBoundingClientRect().right) || innerWidth - 20) : 0;
    const move = (ev) => {
      const w = name === "aside" ? ev.clientX : right - ev.clientX;
      if (name === "aside") {
        const mini = w < p.min - p.hide;
        if (typeof setSideMini === "function" && mini !== document.body.classList.contains("side-mini")) setSideMini(mini);
        if (!mini) panelWidth(name, Math.min(p.max, Math.max(p.min, w)));
      } else {
        const off = w < p.min - p.hide;
        if (off !== document.body.classList.contains("side-off")) setSide(!off);
        if (!off) panelWidth(name, Math.min(p.max, Math.max(p.min, w)));
      }
      h.classList.toggle("at-edge", w <= p.min || w >= p.max);  // the limit is felt: the edge is marked
    };
    const up = () => {
      // collapsed or hidden: when reopened it has its previous width, not the minimum it passed through
      if (document.body.classList.contains(name === "aside" ? "side-mini" : "side-off")) panelWidth(name, startW);
      document.body.classList.remove("resizing");
      h.classList.remove("at-edge");
      h.removeEventListener("pointermove", move);
      h.removeEventListener("pointerup", up);
      h.removeEventListener("pointercancel", up);
    };
    h.addEventListener("pointermove", move);
    h.addEventListener("pointerup", up);
    h.addEventListener("pointercancel", up);
  });
  h.addEventListener("dblclick", () => {
    panelWidth(name, PANELS[name].def);
    if (name === "aside" && typeof setSideMini === "function") setSideMini(false);
    if (name === "panel") setSide(true);
  });
  return h;
}

document.body.append(resizer("aside"), resizer("panel"));
