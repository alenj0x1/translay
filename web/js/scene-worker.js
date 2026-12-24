"use strict";
// Translay: draws the background scene off the interface thread (OffscreenCanvas), so navigating doesn't feel it.
// Receives from web/js/scenes.js › mountScene: init {canvas, name, W, H, d, colors, fade, still} · resize {W, H, d} ·
// palette {colors, fade} · pause {paused}. The scenes and the drawing are the same as in scenes.js.
importScripts("scenes.js" + self.location.search);  // with the worker's ?v=: a caching proxy doesn't serve the old one

let r = null, paused = false, still = false, t0 = 0, timer = 0;
// what arrives while the font loads (the final size, new colors) is applied when it finishes, it isn't lost
let size = null, colors = null;

const loop = () => {
  clearTimeout(timer);
  if (!r || paused) return;
  const a = performance.now();
  r.frame(still ? 4 : (a - t0) / 1000);
  const took = performance.now() - a;
  // the next frame waits as long as needed so as not to exceed 15% of a core (SCENE_SHARE)
  if (!still) timer = setTimeout(loop, Math.max(1000 / SCENE_FPS, took / SCENE_SHARE - took));
};

async function loadFont() {
  try {  // the same font as the app, if it can be loaded here; otherwise, the system's monospace
    const f = new FontFace("JetBrains Mono", "url(../fonts/jetbrains-mono-latin-400-normal.woff2)");
    self.fonts.add(await f.load());
    return '"JetBrains Mono"';
  } catch {
    return "monospace";
  }
}

self.onmessage = async ({ data: m }) => {
  if (m.type === "init") {
    size = m.W ? { W: m.W, H: m.H, d: m.d } : size;
    colors = colors || { colors: m.colors, fade: m.fade };
    still = !!m.still;
    const font = await loadFont();
    r = sceneRenderer(m.canvas.getContext("2d"), (w, h) => new OffscreenCanvas(w, h));
    r.scene(m.name);
    r.palette(colors.colors, colors.fade, font);
    if (size) r.resize(size.W, size.H, size.d);
    t0 = performance.now() - 3000;
    loop();
  } else if (m.type === "resize") {
    size = { W: m.W, H: m.H, d: m.d };
    if (r) { r.resize(m.W, m.H, m.d); if (still) loop(); }
  } else if (m.type === "palette") {
    colors = { colors: m.colors, fade: m.fade };
    if (r) { r.palette(m.colors, m.fade); if (still) loop(); }
  } else if (m.type === "pause") {
    paused = m.paused;
    if (!paused) loop();
  }
};
