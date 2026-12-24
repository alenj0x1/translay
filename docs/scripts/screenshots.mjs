// Screenshots for the documentation, the README and the landing page (docs/src/assets/screenshots/<lang>/), taken from a
// test instance with public domain videos (never from a personal library). See
// docs/src/content/docs/development/docs.mdx, «Screenshots».
//   node docs/scripts/screenshots.mjs <folder> [en|es] [dark|light] [name,name…]
// Environment: TRANSLAY_URL (default http://localhost:8799/), CHROME (an installed Chromium) and
// PLAYWRIGHT (a package.json whose node_modules has playwright; default the one in docs/).
import { createRequire } from "node:module";
import path from "node:path";
const { chromium } = createRequire(process.env.PLAYWRIGHT || path.join(import.meta.dirname, "..", "package.json"))("playwright");
const [,, out, lang = "en", mode = "dark", only = ""] = process.argv;
const URL = process.env.TRANSLAY_URL || "http://localhost:8799/";
const b = await chromium.launch({ executablePath: process.env.CHROME || undefined, args: ["--autoplay-policy=no-user-gesture-required"] });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function page(width = 1440, height = 900, second = false) {
  const ctx = await b.newContext({ viewport: { width, height }, deviceScaleFactor: 2, colorScheme: mode });
  const p = await ctx.newPage();
  p.on("pageerror", (e) => console.log("  pageerror", e.message));
  await p.goto(URL, { waitUntil: "load" });
  await p.waitForFunction(() => typeof lib !== "undefined" && lib.loaded, null, { timeout: 20000 });
  if (await p.evaluate(() => prefs.language) !== lang) {  // the whole app in the page's language
    await p.evaluate((l) => setPref("language", l), lang); await sleep(1200);
    await p.reload({ waitUntil: "load" });
    await p.waitForFunction(() => typeof lib !== "undefined" && lib.loaded, null, { timeout: 20000 });
  }
  // Main, or the first of the others
  await p.evaluate((other) => { const v = vaults.list.find((x) => !!x.main !== other); if (v && v.id !== vaults.current) openVault(v.id); }, second);
  // the factory accent color (violet), what a new install sees: never black or white buttons in the screenshots
  await p.evaluate(() => { if (prefs.accent_color !== "#7d5ba6") setPref("accent_color", "#7d5ba6"); });
  await sleep(2500);
  await p.addStyleTag({ content: "*{caret-color:transparent!important} .toast,.toasts{display:none!important}" });
  return p;
}
const vid = (p, text) => p.evaluate((t) => Object.values(lib.videos).find((v) => (v.title || v.name || "").includes(t))?.id, text);

async function player(p, text, at) {
  await p.evaluate(() => { if (prefs.layout !== "expanded") setPref("layout", "expanded"); }); await sleep(600);
  const id = await vid(p, text);
  await p.evaluate((i) => applyRoute(`#/video/${i}`), id);
  await sleep(3500);
  await p.evaluate(async (t) => { const v = document.querySelector("video"); if (!v) return; v.muted = true; v.currentTime = t; try { await v.play(); } catch {} }, at);
  await sleep(2500);
  await p.evaluate(() => { const v = document.querySelector("video"); v && v.pause(); });
  await sleep(800);
  await p.mouse.move(700, 450);
  await sleep(300);
}

// in light mode, home features a bright video (a dark one clashes with light mode): watch it a while and go back
async function lightHero(p) {
  if (mode !== "light") return;
  await player(p, "Two Sides", 40);
  await p.evaluate(() => applyRoute("#/")); await sleep(1500);
  await p.evaluate(() => document.querySelector("#mini-close")?.click()); await sleep(1200);  // without the floating thumbnail
}
const shots = {
  async home() { const p = await page(); await lightHero(p); await p.mouse.move(5, 890); return p; },
  async player() { const p = await page(); await player(p, "Power of Light", 31); return p; },
  async split() {
    const p = await page(); await player(p, "Power of Light", 47);
    await p.evaluate(() => setPref("layout", "split")); await sleep(800);
    // with the transcript at the side (if it was hidden, show it)
    await p.evaluate(() => { if (document.body.classList.contains("side-off")) setSide(true); $('#side-tabs [data-tab="transcript"]').click(); }); await sleep(1500); await p.mouse.move(700, 450); return p;
  },
  async people() {
    const p = await page(); await player(p, "Wiseman", 62);
    await p.click('#side-tabs [data-tab="people"]'); await sleep(1200); return p;
  },
  async collection() {
    const p = await page();
    await p.evaluate(() => { const c = lib.collections.find((x) => x.name === "NASA Science"); applyRoute(`#/c/${c.id}`); });
    await sleep(3000); await p.mouse.move(5, 890); return p;
  },
  async queue() { const p = await page(); await p.evaluate(() => applyRoute("#/queue")); await sleep(2000); return p; },
  async import() {
    const p = await page();
    await p.evaluate(() => openMulti(["HBtdbaSKexU", "1MDw2zrbAAs", "R9IbfB0B4FU", "WD7GVvkDjy0"].map((i) => "https://www.youtube.com/watch?v=" + i).join("\n")));
    await sleep(1500); return p;
  },
  async export() {
    const p = await page(); const id = await vid(p, "Power of Light");
    await p.evaluate((i) => openExport([i]), id); await sleep(1500); return p;
  },
  async search() {
    const p = await page(); await p.fill("#lib-q", lang === "es" ? "luz" : "light"); await sleep(2500); return p;
  },
  // the Libraries screen (web/js/vaults.js › openVaultScreen)
  async libraries() {
    const p = await page(); await p.evaluate(() => openVaultScreen()); await sleep(2500); await p.mouse.move(5, 890); return p;
  },
  // the agent in the player: its star, the summary card and the suggestions (web/js/agentui.js)
  async agent() {
    const p = await page(); await player(p, "Power of Light", 31);
    await p.evaluate(() => { if (document.body.classList.contains("side-off")) setSide(true); $('#side-tabs [data-tab="summary"]').click(); });
    await sleep(3000);
    // awake (not asleep with its «z») and from above: the star and the summary card
    await p.evaluate(() => { agentMoodFixed = ""; state.agent.stick = false; renderAgent(); $("#ag-scroll").scrollTop = 0; });
    await sleep(2500); await p.mouse.move(700, 450); return p;
  },
  // translated on-screen text, with the «Copy · Ask» bar of a text under the mouse (web/js/screentext.js)
  async "screen-text"() {
    const p = await page(1440, 900, true); await player(p, "Hot Atmosphere", 38);
    const box = await p.locator(".screen .st-item").first().boundingBox();
    await p.mouse.move(box.x + box.width / 2, box.y + box.height - 4); await sleep(900); return p;
  },
  async settings() { const p = await page(); await p.evaluate(() => applyRoute("#/settings/audio")); await sleep(2000); return p; },
  async access() { const p = await page(); await p.evaluate(() => applyRoute("#/settings/access")); await sleep(2000); return p; },
  async "mobile-home"() { const p = await page(390, 844); await lightHero(p); return p; },
};

for (const [name, fn] of Object.entries(shots)) {
  if (only && !only.split(",").includes(name)) continue;
  try {
    const p = await fn();
    await p.screenshot({ path: `${out}/${name}${mode === "light" ? "-light" : ""}.png` });
    console.log("ok", name);
    await p.context().close();
  } catch (e) { console.log("FAIL", name, e.message.split("\n")[0]); }
}
await b.close();
