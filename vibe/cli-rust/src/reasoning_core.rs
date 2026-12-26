//! Reasoning-core sidecar: auto-start, RAM-based Mamba sizing, lifecycle (S24).
//!
//! At most one sidecar runs per machine. When a sidecar already answers on
//! the configured port, it is reused rather than spawning a duplicate.

use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::time::Duration;

/// Detected Mamba-3 checkpoint size based on available RAM.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum MambaSize {
    /// state-spaces/mamba3-siso-893m (~2 GB fp32)
    Siso893m,
    /// state-spaces/mamba3-siso-1.5b (~4 GB fp32)
    Siso1_5b,
}

impl MambaSize {
    /// The `RC_EMBEDDER` backend name for this size.
    pub fn backend(self) -> &'static str {
        match self {
            Self::Siso893m => "mamba3-siso-893m",
            Self::Siso1_5b => "mamba3-siso-1.5b",
        }
    }

    pub fn checkpoint(self) -> &'static str {
        match self {
            Self::Siso893m => "state-spaces/mamba3-siso-893m",
            Self::Siso1_5b => "state-spaces/mamba3-siso-1.5b",
        }
    }
}

/// Available system memory in GB (free + reclaimable), or None when undetectable.
fn available_ram_gb() -> Option<f64> {
    #[cfg(target_os = "macos")]
    {
        // vm_stat reports page counts; sum free + speculative + purgeable.
        let output = Command::new("vm_stat").output().ok()?;
        let text = String::from_utf8_lossy(&output.stdout);
        let mut pages: u64 = 0;
        for line in text.lines() {
            for key in ["Pages free:", "Pages speculative:", "Pages purgeable:"] {
                if let Some(rest) = line.strip_prefix(key) {
                    let count: u64 = rest
                        .trim()
                        .trim_end_matches('.')
                        .replace(['.', ','], "")
                        .parse()
                        .ok()?;
                    pages += count;
                }
            }
        }
        // macOS page size is 16 KB on Apple Silicon, 4 KB on Intel.
        let page_size: u64 = if cfg!(target_arch = "aarch64") {
            16 * 1024
        } else {
            4 * 1024
        };
        Some(pages as f64 * page_size as f64 / 1e9)
    }
    #[cfg(target_os = "linux")]
    {
        let info = std::fs::read_to_string("/proc/meminfo").ok()?;
        for line in info.lines() {
            if let Some(kb) = line.strip_prefix("MemAvailable:") {
                let kb: u64 = kb.trim().trim_end_matches(" kB").trim().parse().ok()?;
                return Some(kb as f64 / 1e6);
            }
        }
        None
    }
    #[cfg(not(any(target_os = "macos", target_os = "linux")))]
    {
        None
    }
}

/// Pick the Mamba size for `configured` given available RAM.
/// `auto` picks 1.5b when >= 8 GB available, else 893m.
pub fn resolve_mamba_size(configured: &str) -> MambaSize {
    match configured {
        "1.5b" => return MambaSize::Siso1_5b,
        "893m" => return MambaSize::Siso893m,
        _ => {}
    }
    match available_ram_gb() {
        Some(gb) if gb >= 8.0 => MambaSize::Siso1_5b,
        _ => MambaSize::Siso893m,
    }
}

/// Whether a reasoning-core sidecar already answers on `port`.
fn sidecar_already_running(port: u16) -> bool {
    std::net::TcpStream::connect(format!("127.0.0.1:{port}")).is_ok()
}

/// Lock file path for coordinating sidecar spawn across processes.
/// Uses create_new (O_EXCL) semantics to prevent TOCTOU races where two
/// processes both see the port as free and both spawn a sidecar.
fn lock_file_path(port: u16) -> PathBuf {
    std::env::temp_dir().join(format!("omv-reasoning-core-{port}.lock"))
}

/// RAII guard that removes the lock file on drop.
struct SpawnLock {
    path: PathBuf,
}

impl SpawnLock {
    /// Try to acquire the spawn lock. Returns None if another process holds it.
    fn try_acquire(port: u16) -> Option<Self> {
        let path = lock_file_path(port);
        match std::fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&path)
        {
            Ok(_) => Some(Self { path }),
            Err(_) => None,
        }
    }
}

impl Drop for SpawnLock {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(&self.path);
    }
}

/// Handle to the reasoning-core sidecar. At most one runs per machine:
/// when a sidecar already answers on the port it is reused (`child` is None)
/// and left running on drop; only a child this process spawned is killed.
pub struct Sidecar {
    child: Option<Child>,
    pub port: u16,
    pub mamba_size: MambaSize,
}

impl Sidecar {
    /// Start or reuse the reasoning-core sidecar on `port`.
    ///
    /// Requires the `reasoning-core` package with the `rc` CLI installed.
    /// Spawns `rc sidecar --port {port}` which boots the Mamba-3 scoring
    /// sidecar on `127.0.0.1:{port}`.
    pub fn spawn(port: u16, mamba_size: &str, copilot_mode: bool) -> Option<Self> {
        let size = resolve_mamba_size(mamba_size);

        // Fast path: sidecar already running, no lock needed.
        if sidecar_already_running(port) {
            tracing::info!(port, "reasoning-core sidecar already running; reusing");
            return Some(Self {
                child: None,
                port,
                mamba_size: size,
            });
        }

        // Slow path: coordinate spawn with a lock file to prevent TOCTOU races.
        // Retry for up to ~5 seconds waiting for another process's spawn to finish.
        for attempt in 0..50 {
            if let Some(_lock) = SpawnLock::try_acquire(port) {
                // We hold the lock. Re-check the port in case another process
                // spawned the sidecar between our first check and now.
                if sidecar_already_running(port) {
                    tracing::info!(port, "reasoning-core sidecar now running; reusing");
                    return Some(Self {
                        child: None,
                        port,
                        mamba_size: size,
                    });
                }
                return Self::spawn_locked(port, size, copilot_mode);
            }
            // Another process holds the lock. Wait and check if it finished.
            if attempt > 0 && sidecar_already_running(port) {
                tracing::info!(port, "reasoning-core sidecar spawned by peer; reusing");
                return Some(Self {
                    child: None,
                    port,
                    mamba_size: size,
                });
            }
            std::thread::sleep(Duration::from_millis(100));
        }

        tracing::warn!(port, "timed out waiting for sidecar spawn lock");
        None
    }

    /// Spawn the sidecar while holding the lock. Caller must hold SpawnLock.
    fn spawn_locked(port: u16, size: MambaSize, copilot_mode: bool) -> Option<Self> {
        let mut cmd = Command::new("rc");
        cmd.args(["sidecar", "--port", &port.to_string()])
            .env("S2_PORT", port.to_string())
            .env("RC_EMBEDDER", size.backend())
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null());
        if copilot_mode {
            cmd.env("RC_COPILOT_MODE", "1");
        }
        match cmd.spawn() {
            Ok(child) => {
                tracing::info!(
                    port,
                    checkpoint = size.checkpoint(),
                    copilot_mode,
                    "reasoning-core sidecar spawned"
                );
                Some(Self {
                    child: Some(child),
                    port,
                    mamba_size: size,
                })
            }
            Err(error) => {
                tracing::warn!(
                    %error,
                    "reasoning-core sidecar spawn failed; is reasoning-core installed?"
                );
                None
            }
        }
    }

    /// Whether the sidecar is still running (or was reused and still answers).
    pub fn is_running(&mut self) -> bool {
        match &mut self.child {
            Some(child) => matches!(child.try_wait(), Ok(None)),
            None => sidecar_already_running(self.port),
        }
    }
}

impl Drop for Sidecar {
    fn drop(&mut self) {
        // Only kill a child we spawned; a reused sidecar is left running.
        if let Some(child) = &mut self.child {
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}
