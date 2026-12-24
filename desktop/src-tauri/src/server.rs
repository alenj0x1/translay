//! Translay's local server (`run.py`) in a hidden process, owned by the window:
//! - It runs inside a Windows job object that kills the whole tree (voice worker, ffmpeg, yt-dlp…) when the
//!   app quits or crashes.
//! - Its output feeds the loading screen ("Preparing large-v3-turbo…", model downloads) and `logs/server.log`.
//! - When it prints "Ready: http://…" the window opens that page, with IPC allowed only for that exact origin
//!   (on the first launch, once the first-run wizard is finished: `hold` / `release`).
//! - "Restart now" (Settings › Performance) restarts the server from inside: the new process stays in
//!   the job and inherits the output pipe, so the output only ends when every server process is gone.

use crate::runtime::{Paths, Settings};
use serde_json::json;
use std::path::PathBuf;
use std::process::Stdio;
use std::sync::atomic::{AtomicBool, AtomicU16, AtomicU64, Ordering};
use std::sync::Mutex;
use tauri::{AppHandle, Emitter, Manager};
use tokio::io::{AsyncBufReadExt, AsyncRead, BufReader};

#[cfg(windows)]
mod job {
    use windows_sys::Win32::Foundation::{CloseHandle, HANDLE};
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation, SetInformationJobObject,
        TerminateJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };
    use windows_sys::Win32::System::Threading::{OpenProcess, PROCESS_SET_QUOTA, PROCESS_TERMINATE};

    pub struct Job(HANDLE);
    unsafe impl Send for Job {}
    unsafe impl Sync for Job {}

    impl Job {
        pub fn new() -> Option<Self> {
            unsafe {
                let handle = CreateJobObjectW(std::ptr::null(), std::ptr::null());
                if handle.is_null() {
                    return None;
                }
                let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
                info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
                SetInformationJobObject(
                    handle,
                    JobObjectExtendedLimitInformation,
                    &info as *const _ as *const core::ffi::c_void,
                    std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
                );
                Some(Job(handle))
            }
        }

        pub fn assign(&self, pid: u32) -> bool {
            unsafe {
                let process = OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, 0, pid);
                if process.is_null() {
                    return false;
                }
                let ok = AssignProcessToJobObject(self.0, process) != 0;
                CloseHandle(process);
                ok
            }
        }

        pub fn kill(&self) {
            unsafe {
                TerminateJobObject(self.0, 1);
            }
        }
    }

    impl Drop for Job {
        fn drop(&mut self) {
            unsafe {
                CloseHandle(self.0);
            }
        }
    }
}

#[derive(Default)]
pub struct Server {
    job: Mutex<Option<job::Job>>,
    /// Incremented on every start/stop: output from an older server never touches the window.
    generation: AtomicU64,
    url: Mutex<Option<String>>,
    tail: Mutex<Vec<String>>,
    /// The first-run wizard is still open: when the server is ready the window stays on it until `release`.
    hold: AtomicBool,
    /// The port this server was started on: the only address the window will ever open (see `on_line`).
    port: AtomicU16,
}

/// First free port from 8765 (Translay's usual one) so the page keeps its saved state between launches.
fn free_port() -> Result<u16, String> {
    (8765..8865)
        .chain(std::iter::once(0))
        .find_map(|port| std::net::TcpListener::bind(("127.0.0.1", port)).ok())
        .and_then(|l| l.local_addr().ok())
        .map(|a| a.port())
        .ok_or_else(|| crate::text::t("There is no free port for the server."))
}

pub fn setup_url() -> tauri::Url {
    "http://tauri.localhost/index.html".parse().unwrap()
}

impl Server {
    pub fn url(&self) -> Option<String> {
        self.url.lock().unwrap().clone()
    }

    pub fn tail(&self) -> Vec<String> {
        self.tail.lock().unwrap().clone()
    }

    /// Keeps the window on the setup page when the server gets ready (the first-run wizard is open).
    pub fn hold(&self, on: bool) {
        self.hold.store(on, Ordering::SeqCst);
    }

    /// The wizard finished: opens Translay now if the server is ready, otherwise as soon as it is.
    pub fn release(&self, app: &AppHandle) {
        self.hold.store(false, Ordering::SeqCst);
        if let Some(url) = self.url() {
            navigate(app, &url);
        }
    }

    pub fn stop(&self) {
        self.generation.fetch_add(1, Ordering::SeqCst);
        *self.url.lock().unwrap() = None;
        if let Some(job) = self.job.lock().unwrap().take() {
            job.kill();
        }
    }

    pub fn start(&self, app: &AppHandle, paths: &Paths, settings: &Settings) -> Result<(), String> {
        self.stop();
        let generation = self.generation.load(Ordering::SeqCst);
        let data = settings.data_dir.clone().ok_or_else(|| crate::text::t("Choose where to keep your library."))?;
        std::fs::create_dir_all(&data).map_err(|e| crate::text::tv("Couldn't create the data folder: {e}", &[("e", &e)]))?;
        std::fs::create_dir_all(paths.logs()).map_err(|e| e.to_string())?;
        let port = free_port()?;
        self.port.store(port, Ordering::SeqCst);
        self.tail.lock().unwrap().clear();

        // ffmpeg, ffprobe and node (yt-dlp's JavaScript runtime) from the bundled tools, ahead of the PATH.
        let mut cmd = crate::runtime::python(paths)?;
        cmd.arg("-u")
            .arg(paths.code.join("run.py"))
            .args(["--no-browser", "--port", &port.to_string(), "--data-dir"])
            .arg(&data)
            // the server's error log (vt/diag.py) lives next to server.log, so the diagnostics report has both
            .env("TRANSLAY_LOG_DIR", paths.logs())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        let mut child = cmd.spawn().map_err(|e| crate::text::tv("Couldn't start the Translay server: {e}", &[("e", &e)]))?;
        let job = job::Job::new();
        if let (Some(job), Some(pid)) = (&job, child.id()) {
            job.assign(pid);
        }
        *self.job.lock().unwrap() = job;

        let log = paths.logs().join("server.log");
        let _ = std::fs::write(&log, "");
        let stdout = child.stdout.take().unwrap();
        let stderr = child.stderr.take().unwrap();
        let out = pump(app.clone(), Box::new(stdout), log.clone(), generation, true);
        let err = pump(app.clone(), Box::new(stderr), log, generation, false);
        let app = app.clone();
        tauri::async_runtime::spawn(async move {
            // The original process may exit while a restarted one keeps the pipes open: wait for both pipes.
            let _ = child.wait().await;
            let _ = tokio::join!(out, err);
            let server = app.state::<Server>();
            if server.generation.load(Ordering::SeqCst) != generation {
                return; // stopped on purpose (quit, data folder changed)
            }
            server.stop();
            crate::live::close(&app);
            let _ = app.emit("server", json!({ "state": "error", "tail": server.tail() }));
            if let Some(window) = app.get_webview_window("main") {
                if window.url().map(|u| u.host_str() != Some("tauri.localhost")).unwrap_or(true) {
                    let mut url = setup_url();
                    url.set_query(Some("error=1"));
                    let _ = window.navigate(url);
                }
            }
        });
        Ok(())
    }

    fn on_line(&self, app: &AppHandle, line: &str, generation: u64, from_stdout: bool) {
        if self.generation.load(Ordering::SeqCst) != generation {
            return;
        }
        {
            let mut tail = self.tail.lock().unwrap();
            tail.push(line.to_string());
            if tail.len() > 40 {
                tail.remove(0);
            }
        }
        if let Some(url) = line.strip_prefix("Ready: ") {
            let url = url.trim().to_string();
            // the window (and its IPC permissions) only ever goes to this server, on loopback and the port we chose;
            // and only from stdout, where the server prints it (stderr carries tracebacks and other programs' output)
            let expected = format!("http://127.0.0.1:{}", self.port.load(Ordering::SeqCst));
            if !from_stdout || url != expected {
                return;
            }
            if self.url().is_none() {
                *self.url.lock().unwrap() = Some(url.clone());
                allow_page(app, &url);
                if !self.hold.load(Ordering::SeqCst) {
                    navigate(app, &url);
                }
            }
            return;
        }
        let _ = app.emit("server", json!({ "state": "starting", "line": line }));
    }
}

/// Lets the Translay page (exact origin) use the window controls and the desktop commands, and tells the setup
/// page it is ready (the first-run wizard waits for it).
fn allow_page(app: &AppHandle, url: &str) {
    use tauri::ipc::CapabilityBuilder;
    let origin = url.trim_end_matches('/');
    let capability = CapabilityBuilder::new(format!("server-{}", origin.rsplit(':').next().unwrap_or("0")))
        .remote(format!("{origin}/*"))
        .window("main")
        .permission("core:event:default")
        .permission("core:window:allow-start-dragging")
        .permission("core:window:allow-minimize")
        .permission("core:window:allow-toggle-maximize")
        .permission("core:window:allow-is-maximized")
        .permission("core:window:allow-hide")
        .permission("core:window:allow-set-focus")
        .permission("allow-desktop-info")
        .permission("allow-change-data-dir")
        .permission("allow-reinstall")
        .permission("allow-open-folder")
        .permission("allow-set-close-to-tray")
        .permission("allow-close-window")
        .permission("allow-set-theme")
        .permission("allow-set-look")
        .permission("allow-quit-if-in-tray")
        .permission("allow-open-download")
        .permission("allow-set-auto-update")
        .permission("allow-take-welcome")
        .permission("allow-show-welcome")
        .permission("allow-live-set")
        .permission("allow-live-state");
    let _ = app.add_capability(capability);
    let _ = app.emit("server", json!({ "state": "ready", "url": url }));
}

/// The live subtitles strip (live.rs) loads `live.html` from the same origin: it may only receive the audio,
/// say where its grip is, show itself once painted and be dragged.
pub fn allow_live(app: &AppHandle, url: &str) {
    use tauri::ipc::CapabilityBuilder;
    let origin = url.trim_end_matches('/');
    let capability = CapabilityBuilder::new(format!("live-{}", origin.rsplit(':').next().unwrap_or("0")))
        .remote(format!("{origin}/*"))
        .window(crate::live::LABEL)
        .permission("core:event:default")
        .permission("core:window:allow-start-dragging")
        .permission("allow-live-audio")
        .permission("allow-live-grip")
        .permission("allow-live-shown");
    let _ = app.add_capability(capability);
}

/// Opens Translay's page in the window.
fn navigate(app: &AppHandle, url: &str) {
    if let (Some(window), Ok(parsed)) = (app.get_webview_window("main"), url.parse()) {
        let _ = window.navigate(parsed);
    }
}

/// Reads one output pipe; tqdm progress bars (model downloads) rewrite their line with `\r`.
fn pump(app: AppHandle, reader: Box<dyn AsyncRead + Unpin + Send>, log: PathBuf, generation: u64, from_stdout: bool)
    -> tauri::async_runtime::JoinHandle<()> {
    tauri::async_runtime::spawn(async move {
        let mut reader = BufReader::new(reader);
        let mut buf = Vec::new();
        loop {
            buf.clear();
            match reader.read_until(b'\n', &mut buf).await {
                Ok(0) | Err(_) => break,
                Ok(_) => {}
            }
            let text = String::from_utf8_lossy(&buf).to_string();
            append(&log, &text);
            for part in text.split('\r') {
                let line = part.trim();
                if !line.is_empty() {
                    app.state::<Server>().on_line(&app, line, generation, from_stdout);
                }
            }
        }
    })
}

fn append(path: &PathBuf, text: &str) {
    use std::io::Write;
    if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(path) {
        let _ = f.write_all(text.as_bytes());
    }
}
