//! The runtime Translay needs, installed by the app itself on first launch (no manual steps):
//! - The server packages (`locks/server.txt`) in `<app data>/runtime/server`, on the bundled Python 3.12.
//! - The voice engine (OmniVoice on CUDA, `locks/voice.txt`) in `<app data>/runtime/venvs/omnivoice`, on the
//!   bundled Python 3.11, only when the GPU can run it and the chosen profile has voice (`Settings::voice`).
//! - On first launch the server goes in first; then the setup screen asks for the profile (`profiles`, from
//!   `python -m vt.modelset`), installs the voice engine only if that profile uses it and downloads its models
//!   (`prepare`), so Translay opens ready.
//! Both Pythons ship in the installer (python-build-standalone, verified by scripts/prepare.mjs): uv 0.13's own
//! Python downloads fail under some user folders. Packages come from the bundled `uv` with pinned versions and
//! SHA-256 hashes (`--require-hashes`);
//! `uv pip sync` installs exactly the lock (no dependency resolution on the user's machine).
//! A lock that changes in a new version is synced again on the next launch.

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Duration;
use tauri::{AppHandle, Emitter, Manager};
use tokio::io::{AsyncBufReadExt, BufReader};
use tokio::process::Command;

pub const CREATE_NO_WINDOW: u32 = 0x0800_0000;

/// Minimum VRAM for the lightest profile with cloned voice (vt/profiles.py, labs in data/labs).
const VOICE_MIN_VRAM_MB: u64 = 3800;

/// Bytes each step downloads into the uv cache, measured on a clean install: drives the progress bar.
const SERVER_BYTES: u64 = 1_900_000_000;
const VOICE_BYTES: u64 = 5_500_000_000;

pub struct Paths {
    /// `<LocalAppData>/dev.alenj0x1.translay`: runtime, logs and settings (removed by the uninstaller if asked).
    pub base: PathBuf,
    /// Translay's code (vt/, web/, run.py).
    pub code: PathBuf,
    pub locks: PathBuf,
    /// uv, ffmpeg, ffprobe and node (fetched and verified by scripts/prepare.mjs).
    pub tools: PathBuf,
    /// Default library folder: `<Videos>/Translay` (outside the app data, so uninstalling never deletes videos).
    pub default_data: PathBuf,
}

impl Paths {
    pub fn resolve(app: &tauri::App) -> Result<Self, String> {
        let path = app.path();
        let base = adopt_previous(path.app_local_data_dir().map_err(|e| e.to_string())?, !cfg!(debug_assertions));
        let default_data = path
            .video_dir()
            .or_else(|_| path.home_dir())
            .map_err(|e| e.to_string())?
            .join("Translay");
        #[cfg(debug_assertions)]
        let (code, locks, tools) = {
            let manifest = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
            (manifest.join("..").join(".."), manifest.join("..").join("locks"), manifest.join("tools"))
        };
        #[cfg(not(debug_assertions))]
        let (code, locks, tools) = {
            let res = without_verbatim(path.resource_dir().map_err(|e| e.to_string())?);
            (res.join("translay"), res.join("locks"), res.join("tools"))
        };
        Ok(Self { base, code, locks, tools, default_data })
    }

    pub fn runtime(&self) -> PathBuf {
        self.base.join("runtime")
    }
    pub fn logs(&self) -> PathBuf {
        self.base.join("logs")
    }
    pub fn server_python(&self) -> PathBuf {
        self.runtime().join("server").join("Scripts").join("python.exe")
    }
    pub fn venvs(&self) -> PathBuf {
        self.runtime().join("venvs")
    }
    fn voice_python(&self) -> PathBuf {
        self.venvs().join("omnivoice").join("Scripts").join("python.exe")
    }
    fn state_file(&self) -> PathBuf {
        self.runtime().join("state.json")
    }
    fn settings_file(&self) -> PathBuf {
        self.base.join("desktop.json")
    }
}

/// The app's folder. Up to 1.19 it had another name (`dev.<…>.translay`): what is there (the installed server and voice
/// engine, the settings, the page's data) is renamed to today's, so nothing is downloaded again. If something still holds
/// it open, that folder is used as it is and the next launch tries again. `rename` is false in development, which shares
/// it with the installed app.
fn adopt_previous(base: PathBuf, rename: bool) -> PathBuf {
    let used = |dir: &Path| dir.join("desktop.json").is_file() || dir.join("runtime").is_dir();
    if used(&base) {
        return base;
    }
    let previous = base.parent().and_then(|parent| std::fs::read_dir(parent).ok()).and_then(|entries| {
        entries.flatten().map(|e| e.path()).find(|dir| {
            let name = dir.file_name().unwrap_or_default().to_string_lossy();
            *dir != base && name.starts_with("dev.") && name.ends_with(".translay") && used(dir)
        })
    });
    let Some(previous) = previous else { return base };
    if !rename {
        return previous;
    }
    let _ = std::fs::remove_dir(&base); // only if it is empty
    for _ in 0..20 {
        if std::fs::rename(&previous, &base).is_ok() {
            return base;
        }
        std::thread::sleep(Duration::from_millis(250)); // the version just updated is still closing
    }
    previous
}

/// Strips the `\\?\` prefix Tauri leaves on the resource folder: Python and uv reject some of those paths.
#[cfg_attr(debug_assertions, allow(dead_code))]
fn without_verbatim(path: PathBuf) -> PathBuf {
    let text = path.to_string_lossy();
    if let Some(rest) = text.strip_prefix(r"\\?\UNC\") {
        PathBuf::from(format!(r"\\{rest}"))
    } else if let Some(rest) = text.strip_prefix(r"\\?\") {
        PathBuf::from(rest)
    } else {
        path
    }
}

#[derive(Serialize, Deserialize, Default, Clone)]
pub struct Settings {
    /// Folder of the main library (Translay's `--data-dir`). None until the user confirms it on the setup screen.
    pub data_dir: Option<PathBuf>,
    /// Keep running in the tray when the window closes (the queue keeps processing).
    #[serde(default)]
    pub close_to_tray: bool,
    /// Last theme Translay showed ("light" or "dark"): the setup and loading screens open with it.
    #[serde(default)]
    pub theme: Option<String>,
    /// Translay's look on its last launch, reported by its page (`set_look`): the accent color ("#rrggbb" or
    /// "none"), the background scene and the interface language. The startup screen paints with them, so it
    /// looks like the app the person set up instead of a default.
    #[serde(default)]
    pub accent: Option<String>,
    #[serde(default)]
    pub scene: Option<String>,
    #[serde(default)]
    pub lang: Option<String>,
    /// Look for updates by itself (Settings › Desktop app); None = yes.
    #[serde(default)]
    pub check_updates: Option<bool>,
    /// The chosen profile has voice, so the voice engine is installed. None = installs from before profiles were
    /// chosen at setup: whenever the GPU can run it.
    #[serde(default)]
    pub voice: Option<bool>,
    /// What the first-run wizard chose (ui/wizard.js: language, use, library, look, agent, YouTube, network):
    /// Translay's page applies it on its first load (`take_welcome`) and it is cleared.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub welcome: Option<Value>,
    /// Where the live subtitles strip was left (top-left corner, physical pixels; live.rs). None = bottom centre.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub live_pos: Option<[i32; 2]>,
}

impl Settings {
    pub fn auto_update(&self) -> bool {
        self.check_updates.unwrap_or(true)
    }
    /// Whether the voice engine should be installed: the profile wants it and the GPU can run it.
    pub fn wants_voice(&self, gpu: &Option<Gpu>) -> bool {
        voice_supported(gpu) && self.voice.unwrap_or(true)
    }
    pub fn load(paths: &Paths) -> Self {
        std::fs::read_to_string(paths.settings_file())
            .ok()
            .and_then(|s| serde_json::from_str(&s).ok())
            .unwrap_or_default()
    }
    pub fn save(&self, paths: &Paths) -> Result<(), String> {
        std::fs::create_dir_all(&paths.base).map_err(|e| e.to_string())?;
        write_atomic(&paths.settings_file(), &serde_json::to_string_pretty(self).unwrap())
    }
}

fn write_atomic(path: &Path, text: &str) -> Result<(), String> {
    let tmp = path.with_extension("tmp");
    std::fs::write(&tmp, text).map_err(|e| e.to_string())?;
    std::fs::rename(&tmp, path).map_err(|e| e.to_string())
}

fn lock_hash(path: &Path) -> String {
    let bytes = std::fs::read(path).unwrap_or_default();
    format!("{:x}", Sha256::digest(bytes))
}

fn read_state(paths: &Paths) -> Value {
    std::fs::read_to_string(paths.state_file())
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_else(|| json!({}))
}

fn mark_installed(paths: &Paths, key: &str, lock: &Path) -> Result<(), String> {
    let mut state = read_state(paths);
    state[key] = json!(lock_hash(lock));
    write_atomic(&paths.state_file(), &state.to_string())
}

fn installed(paths: &Paths, key: &str, python: &Path, lock: &Path) -> bool {
    python.exists() && read_state(paths)[key] == json!(lock_hash(lock))
}

#[derive(Serialize, Clone)]
pub struct Gpu {
    pub name: String,
    /// None when the driver reports no dedicated memory (unified memory, e.g. DGX Spark).
    pub vram_mb: Option<u64>,
}

/// NVIDIA GPU through nvidia-smi (installed with the driver in System32).
pub fn detect_gpu() -> Option<Gpu> {
    use std::os::windows::process::CommandExt;
    let system_root = std::env::var("SystemRoot").unwrap_or_else(|_| r"C:\Windows".into());
    let exe = PathBuf::from(system_root).join("System32").join("nvidia-smi.exe");
    let out = std::process::Command::new(exe)
        .args(["--query-gpu=name,memory.total", "--format=csv,noheader,nounits"])
        .creation_flags(CREATE_NO_WINDOW)
        .stdin(Stdio::null())
        .stderr(Stdio::null())
        .output()
        .ok()?;
    let text = String::from_utf8_lossy(&out.stdout);
    let line = text.lines().next()?.trim();
    let (name, mem) = line.rsplit_once(',')?;
    Some(Gpu { name: name.trim().to_string(), vram_mb: mem.trim().parse().ok() })
}

pub fn voice_supported(gpu: &Option<Gpu>) -> bool {
    match gpu {
        Some(Gpu { vram_mb: Some(mb), .. }) => *mb >= VOICE_MIN_VRAM_MB,
        Some(Gpu { vram_mb: None, .. }) => true, // unified memory: the voice runs from system RAM
        None => false,
    }
}

pub fn status(paths: &Paths, settings: &Settings) -> Value {
    let gpu = detect_gpu();
    let voice = voice_supported(&gpu);
    let server_ok = installed(paths, "server", &paths.server_python(), &paths.locks.join("server.txt"));
    let voice_ok = !settings.wants_voice(&gpu) || installed(paths, "voice", &paths.voice_python(), &paths.locks.join("voice.txt"));
    json!({
        "version": env!("CARGO_PKG_VERSION"),
        "gpu": gpu,
        "voice": voice,
        "server_ok": server_ok,
        "voice_ok": voice_ok,
        "voice_installed": paths.voice_python().exists(),
        "voice_chosen": settings.voice,
        "ready": server_ok && voice_ok && settings.data_dir.is_some(),
        "data_dir": settings.data_dir.clone().unwrap_or_else(|| paths.default_data.clone()),
        "data_chosen": settings.data_dir.is_some(),
        "first_run": !paths.server_python().exists(),
    })
}

/// Size of a folder in bytes (the uv cache grows as packages download: that is the progress).
fn dir_size(path: &Path) -> u64 {
    let mut total = 0;
    let mut stack = vec![path.to_path_buf()];
    while let Some(dir) = stack.pop() {
        let Ok(entries) = std::fs::read_dir(&dir) else { continue };
        for entry in entries.flatten() {
            let Ok(meta) = entry.metadata() else { continue };
            if meta.is_dir() {
                stack.push(entry.path());
            } else {
                total += meta.len();
            }
        }
    }
    total
}

pub static INSTALLING: AtomicBool = AtomicBool::new(false);

struct Step {
    key: &'static str,
    weight: f64,
    bytes: u64,
}

/// Installs whatever is missing, emitting `setup` events: {step, state, percent, done_bytes, total_bytes, error?}.
pub async fn install(app: AppHandle, paths: &Paths, voice: bool) -> Result<(), String> {
    if INSTALLING.swap(true, Ordering::SeqCst) {
        return Err(crate::text::t("The installation is already running."));
    }
    let result = run_install(&app, paths, voice).await;
    INSTALLING.store(false, Ordering::SeqCst);
    if let Err(e) = &result {
        let _ = app.emit("setup", json!({ "state": "error", "error": e }));
    }
    result
}

async fn run_install(app: &AppHandle, paths: &Paths, voice: bool) -> Result<(), String> {
    let server_lock = paths.locks.join("server.txt");
    let voice_lock = paths.locks.join("voice.txt");
    let need_server = !installed(paths, "server", &paths.server_python(), &server_lock);
    let need_voice = voice && !installed(paths, "voice", &paths.voice_python(), &voice_lock);

    let mut steps = Vec::new();
    if need_server {
        steps.push(Step { key: "server", weight: 0.30, bytes: SERVER_BYTES });
    }
    if need_voice {
        steps.push(Step { key: "voice", weight: 0.70, bytes: VOICE_BYTES });
    }
    let total_weight: f64 = steps.iter().map(|s| s.weight).sum();
    let total_bytes: u64 = steps.iter().map(|s| s.bytes).sum();
    std::fs::create_dir_all(paths.logs()).map_err(|e| e.to_string())?;
    let log = paths.logs().join("setup.log");
    let _ = std::fs::write(&log, "");

    let mut done_weight = 0.0;
    let mut done_bytes = 0u64;
    for step in &steps {
        let ctx = Progress { app, step: step.key, base: done_weight / total_weight, span: step.weight / total_weight,
            bytes: step.bytes, done_bytes, total_bytes };
        ctx.emit(0.0, "running");
        match step.key {
            "server" => {
                let venv = paths.runtime().join("server");
                if !paths.server_python().exists() {
                    let python = paths.tools.join("python-3.12").join("python.exe");
                    uv(paths, &["venv", "--python", &python.to_string_lossy(), &venv.to_string_lossy()], &log, &ctx).await?;
                }
                uv(paths, &["pip", "sync", "--require-hashes", "--python", &paths.server_python().to_string_lossy(),
                    &server_lock.to_string_lossy()], &log, &ctx).await?;
                mark_installed(paths, "server", &server_lock)?;
            }
            "voice" => {
                let venv = paths.venvs().join("omnivoice");
                if !paths.voice_python().exists() {
                    let python = paths.tools.join("python-3.11").join("python.exe");
                    uv(paths, &["venv", "--python", &python.to_string_lossy(), &venv.to_string_lossy()], &log, &ctx).await?;
                }
                uv(paths, &["pip", "sync", "--require-hashes", "--torch-backend", "cu128", "--python",
                    &paths.voice_python().to_string_lossy(), &voice_lock.to_string_lossy()], &log, &ctx).await?;
                mark_installed(paths, "voice", &voice_lock)?;
            }
            _ => unreachable!(),
        }
        ctx.emit(1.0, "done");
        done_weight += step.weight;
        done_bytes += step.bytes;
    }
    let _ = app.emit("setup", json!({ "state": "finished", "percent": 100 }));
    Ok(())
}

struct Progress<'a> {
    app: &'a AppHandle,
    step: &'static str,
    base: f64,
    span: f64,
    bytes: u64,
    done_bytes: u64,
    total_bytes: u64,
}

impl Progress<'_> {
    fn emit(&self, fraction: f64, state: &str) {
        let fraction = fraction.clamp(0.0, 1.0);
        let _ = self.app.emit("setup", json!({
            "step": self.step,
            "state": state,
            "percent": ((self.base + self.span * fraction) * 100.0).floor(),
            "done_bytes": self.done_bytes + (self.bytes as f64 * fraction) as u64,
            "total_bytes": self.total_bytes,
        }));
    }
}

/// Runs the bundled uv with its own Python and cache folders (nothing from the user's uv or Python is used).
async fn uv(paths: &Paths, args: &[&str], log: &Path, ctx: &Progress<'_>) -> Result<(), String> {
    let runtime = paths.runtime();
    let cache = runtime.join("cache");
    std::fs::create_dir_all(&cache).map_err(|e| e.to_string())?;
    let mut cmd = Command::new(paths.tools.join("uv.exe"));
    cmd.args(args)
        .env("UV_CACHE_DIR", &cache)
        .env("UV_PYTHON_DOWNLOADS", "never")
        .env("UV_NO_CONFIG", "1")
        .env("UV_NO_PROGRESS", "1")
        .env("UV_LINK_MODE", "hardlink")
        .env_remove("VIRTUAL_ENV")
        .env_remove("PYTHONHOME")
        .env_remove("PYTHONPATH")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .creation_flags(CREATE_NO_WINDOW)
        .kill_on_drop(true);
    let mut child = cmd.spawn().map_err(|e| crate::text::tv("Couldn't start uv: {e}", &[("e", &e)]))?;
    let stdout = child.stdout.take().unwrap();
    let stderr = child.stderr.take().unwrap();

    let log_path = log.to_path_buf();
    let header = format!("$ uv {}\n", args.join(" "));
    append(&log_path, &header);
    let tail = std::sync::Arc::new(std::sync::Mutex::new(Vec::<String>::new()));
    let pump = |reader: Box<dyn tokio::io::AsyncRead + Unpin + Send>| {
        let log_path = log_path.clone();
        let tail = tail.clone();
        tokio::spawn(async move {
            let mut lines = BufReader::new(reader).lines();
            while let Ok(Some(line)) = lines.next_line().await {
                append(&log_path, &format!("{line}\n"));
                let mut t = tail.lock().unwrap();
                t.push(line);
                if t.len() > 12 {
                    t.remove(0);
                }
            }
        })
    };
    let a = pump(Box::new(stdout));
    let b = pump(Box::new(stderr));

    // Progress: what uv has written so far (the process's own I/O counter, always current) or how much the cache
    // grew, whichever is larger. The cache alone lagged: Windows lists a file that is still being written with
    // its old size, so a big wheel only counted once it was done. The folder walk runs off the async thread.
    let measure = |dir: PathBuf| async move { tokio::task::spawn_blocking(move || dir_size(&dir)).await.unwrap_or(0) };
    let start = measure(cache.clone()).await;
    let status = loop {
        tokio::select! {
            status = child.wait() => break status.map_err(|e| e.to_string())?,
            _ = tokio::time::sleep(Duration::from_millis(1000)) => {
                let grown = measure(cache.clone()).await.saturating_sub(start).max(written(&child));
                // all downloaded: uv is unpacking and installing, with no bytes left to count ("finishing")
                let fraction = grown as f64 / ctx.bytes as f64;
                ctx.emit(fraction.min(0.97), if fraction >= 0.97 { "finishing" } else { "running" });
            }
        }
    };
    let _ = tokio::join!(a, b);
    if status.success() {
        Ok(())
    } else {
        let last = tail.lock().unwrap().iter().rev().find(|l| !l.trim().is_empty()).cloned().unwrap_or_default();
        Err(crate::text::tv("The installation stopped (code {code}). {error}", &[("code", &status.code().unwrap_or(-1)), ("error", &last.trim())]))
    }
}

/// Bytes the process has written to disk so far (0 if it can't be read).
fn written(child: &tokio::process::Child) -> u64 {
    use windows_sys::Win32::System::Threading::{GetProcessIoCounters, IO_COUNTERS};
    let Some(handle) = child.raw_handle() else { return 0 };
    let mut io: IO_COUNTERS = unsafe { std::mem::zeroed() };
    if unsafe { GetProcessIoCounters(handle as _, &mut io) } == 0 {
        return 0;
    }
    io.WriteTransferCount
}

/// The server's Python with Translay's code and environment (bundled tools ahead of the PATH): the server
/// itself (server.rs) and `python -m vt.modelset` before it starts.
pub fn python(paths: &Paths) -> Result<Command, String> {
    let path = std::env::var_os("PATH").unwrap_or_default();
    let mut dirs = vec![paths.tools.clone()];
    dirs.extend(std::env::split_paths(&path));
    let path = std::env::join_paths(dirs).map_err(|e| e.to_string())?;
    let mut cmd = Command::new(paths.server_python());
    cmd.current_dir(&paths.code)
        .env("PATH", path)
        .env("TRANSLAY_VENVS", paths.venvs())
        .env("TRANSLAY_DESKTOP", "1")
        .env("PYTHONIOENCODING", "utf-8")
        .env("PYTHONUTF8", "1")
        .env("PYTHONDONTWRITEBYTECODE", "1")
        .env("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        .env_remove("PYTHONHOME")
        .env_remove("PYTHONPATH")
        .env_remove("VIRTUAL_ENV")
        .stdin(Stdio::null())
        .creation_flags(CREATE_NO_WINDOW);
    Ok(cmd)
}

/// The profiles with the recommended one for this machine and how much each one downloads (vt/modelset.py).
pub async fn profiles(paths: &Paths, data: &Path) -> Result<Value, String> {
    let out = python(paths)?
        .env("TRANSLAY_LANG", crate::text::lang()) // the target language decides which translators it counts
        .args(["-m", "vt.modelset", "profiles", "--data-dir"])
        .arg(data)
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .output()
        .await
        .map_err(|e| crate::text::tv("Couldn't read the profiles: {e}", &[("e", &e)]))?;
    if !out.status.success() {
        let err = String::from_utf8_lossy(&out.stderr);
        return Err(crate::text::tv("Couldn't read the profiles: {e}", &[("e", &err.lines().last().unwrap_or(""))]));
    }
    serde_json::from_slice(&out.stdout).map_err(|e| e.to_string())
}

/// Saves the chosen profile and downloads its models; progress arrives as `setup` events (step "models").
pub async fn prepare(app: &AppHandle, paths: &Paths, data: &Path, profile: &str) -> Result<(), String> {
    std::fs::create_dir_all(paths.logs()).map_err(|e| e.to_string())?;
    let log = paths.logs().join("setup.log");
    append(&log, &format!("$ python -m vt.modelset prepare --profile {profile}\n"));
    let mut child = python(paths)?
        .args(["-m", "vt.modelset", "prepare", "--profile", profile, "--data-dir"])
        .arg(data)
        .env("TRANSLAY_LANG", crate::text::lang()) // the names of what it downloads
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .kill_on_drop(true)
        .spawn()
        .map_err(|e| crate::text::tv("Couldn't download the models: {e}", &[("e", &e)]))?;
    let stderr = child.stderr.take().unwrap();
    let err_log = log.clone();
    let errs = tokio::spawn(async move {
        let mut last = String::new();
        let mut lines = BufReader::new(stderr).lines();
        while let Ok(Some(line)) = lines.next_line().await {
            append(&err_log, &format!("{line}\n"));
            if !line.trim().is_empty() {
                last = line;
            }
        }
        last
    });
    let mut lines = BufReader::new(child.stdout.take().unwrap()).lines();
    while let Ok(Some(line)) = lines.next_line().await {
        append(&log, &format!("{line}\n"));
        let mut parts = line.splitn(4, ' ');
        if parts.next() != Some("PROGRESS") {
            continue;
        }
        let done: u64 = parts.next().and_then(|x| x.parse().ok()).unwrap_or(0);
        let total: u64 = parts.next().and_then(|x| x.parse().ok()).unwrap_or(1).max(1);
        let _ = app.emit("setup", json!({
            "step": "models", "state": "running", "label": parts.next().unwrap_or(""),
            "percent": (done as f64 * 100.0 / total as f64).floor().min(100.0),
            "done_bytes": done, "total_bytes": total,
        }));
    }
    let status = child.wait().await.map_err(|e| e.to_string())?;
    let last = errs.await.unwrap_or_default();
    if status.success() {
        Ok(())
    } else {
        Err(crate::text::tv("Couldn't download the models: {e}", &[("e", &last.trim())]))
    }
}

fn append(path: &Path, text: &str) {
    use std::io::Write;
    if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(path) {
        let _ = f.write_all(text.as_bytes());
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn folder(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("translay-test-{}-{name}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn the_previous_folder_becomes_todays() {
        let root = folder("rename");
        let (old, new) = (root.join("dev.someone.translay"), root.join("dev.alenj0x1.translay"));
        std::fs::create_dir_all(old.join("runtime")).unwrap();
        std::fs::write(old.join("desktop.json"), "{}").unwrap();
        std::fs::create_dir_all(root.join("dev.someone.other").join("runtime")).unwrap();
        std::fs::create_dir_all(&new).unwrap(); // empty: it doesn't get in the way
        assert_eq!(adopt_previous(new.clone(), false), old); // in development it stays where it is
        assert_eq!(adopt_previous(new.clone(), true), new);
        assert!(new.join("runtime").is_dir() && new.join("desktop.json").is_file() && !old.exists());
        assert_eq!(adopt_previous(new.clone(), true), new); // from then on, nothing to do
        std::fs::remove_dir_all(root).unwrap();
    }

    #[cfg(windows)]
    #[test]
    fn a_folder_still_in_use_is_used_where_it_is() {
        use std::os::windows::fs::OpenOptionsExt;
        let root = folder("held");
        let (old, new) = (root.join("dev.someone.translay"), root.join("dev.alenj0x1.translay"));
        std::fs::create_dir_all(old.join("runtime")).unwrap();
        let held = std::fs::OpenOptions::new().write(true).create(true).truncate(true).share_mode(0).open(old.join("desktop.json")).unwrap();
        assert_eq!(adopt_previous(new.clone(), true), old);
        drop(held);
        assert_eq!(adopt_previous(new.clone(), true), new);
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn a_first_install_starts_in_todays() {
        let root = folder("first");
        assert_eq!(adopt_previous(root.join("dev.alenj0x1.translay"), true), root.join("dev.alenj0x1.translay"));
        std::fs::remove_dir_all(root).unwrap();
    }
}
