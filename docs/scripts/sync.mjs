// Before building: reference data from the code (vt/) and the repo's changelog.
// That way the tables and the changes page never fall behind the code.
import { spawnSync } from "node:child_process";
import { readFileSync, writeFileSync, mkdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const docs = join(dirname(fileURLToPath(import.meta.url)), "..");
const root = join(docs, "..");

// 1. reference (CLI, preferences, events, API) read from vt/ with Python
const py = process.env.PYTHON || (process.platform === "win32" ? "python" : "python3");
const r = spawnSync(py, [join(docs, "scripts", "gen_reference.py")], { stdio: "inherit" });
if (r.status !== 0) {
  console.error("Couldn't generate the reference: it needs Python 3.10+ (or the PYTHON variable).");
  process.exit(1);
}

// 2. CHANGELOG.md (English) and CHANGELOG.es.md (Spanish) → the «Changelog» / «Cambios» page
const pages = [
  { src: "CHANGELOG.md", out: "changelog.mdx", title: "Changelog", description: "Everything that changed in each Translay version." },
  { src: "CHANGELOG.es.md", out: "es/changelog.mdx", title: "Cambios", description: "Todo lo que cambió en cada versión de Translay." },  // language-guard: ok
];
for (const p of pages) {
  const md = readFileSync(join(root, p.src), "utf8").replace(/\r\n/g, "\n")
    .replace(/^# .*\n+/, "") // the page provides the title
    .replace(/^## (Unreleased|Sin publicar)\n[\s\S]*?(?=^## )/m, ""); // published versions only
  const page = `---
title: ${p.title}
description: ${p.description}
tableOfContents:
  maxHeadingLevel: 2
editUrl: false
---

{/* Generated from ${p.src} by scripts/sync.mjs: edit ${p.src}, not this file. */}

${md}`;
  const out = join(docs, "src", "content", "docs", p.out);
  mkdirSync(dirname(out), { recursive: true });
  writeFileSync(out, page);
  console.log(`changelog written to src/content/docs/${p.out}`);
}
