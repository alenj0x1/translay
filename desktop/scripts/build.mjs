// Builds the installer without any folder of this computer inside the app: the compiler writes the path of each source
// file into it, the user's name included.
//   npm --prefix desktop run build [-- <options of tauri build>]
import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const desktop = dirname(dirname(fileURLToPath(import.meta.url))), repo = dirname(desktop);
const cargo = process.env.CARGO_HOME ?? join(homedir(), ".cargo");
const flags = process.env.CARGO_ENCODED_RUSTFLAGS?.split("\x1f") ?? process.env.RUSTFLAGS?.split(" ").filter(Boolean) ?? [];
// the last one that matches wins
for (const [from, to] of [[homedir(), "home"], [cargo, "cargo"], [repo, "translay"]]) flags.push(`--remap-path-prefix=${from}=${to}`);

const tauri = join(desktop, "node_modules", "@tauri-apps", "cli", "tauri.js");
const { status } = spawnSync(process.execPath, [tauri, "build", ...process.argv.slice(2)], {
  cwd: desktop,
  stdio: "inherit",
  env: { ...process.env, CARGO_ENCODED_RUSTFLAGS: flags.join("\x1f") },
});
if (status !== 0) process.exit(status ?? 1);

const target = process.env.CARGO_TARGET_DIR ?? join(desktop, "src-tauri", "target");
const exe = join(target, "release", "translay.exe");
const bytes = readFileSync(exe), home = homedir();
const inside = (text) => ["latin1", "utf16le"].some((as) => bytes.includes(Buffer.from(text, as)));
if ([home, home.replaceAll("\\", "/"), home.replaceAll("\\", "\\\\")].some(inside)) {
  console.error(`${exe} has the path of your user folder inside: don't publish it.`);
  process.exit(1);
}
