use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

use anyhow::{anyhow, bail, Context, Result};
use serde_json::{json, Value};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::process::{Child, ChildStdin, Command};
use tokio::sync::{mpsc, oneshot, Mutex};
use tokio::time::timeout_at;
use tokio::time::Instant;

use crate::{parse_flag_value, unknown_flags};

const FLASH_WIRE_MODEL: &str = "mistral-5-flash";
const FLASH_MODEL_NAMES: &[&str] = &[
    "mistral-5-0-flash",
    "mistral-5-flash",
    "mistral-flash-5-0",
];
pub(crate) const APP_SERVER_INITIALIZE_TIMEOUT: Duration = Duration::from_secs(30);
pub(crate) const APP_SERVER_SESSION_START_TIMEOUT: Duration = Duration::from_secs(120);
pub(crate) const APP_SERVER_READY_TIMEOUT: Duration = Duration::from_secs(180);
pub(crate) const APP_SERVER_CONFIG_READ_TIMEOUT: Duration = Duration::from_secs(30);
pub(crate) const WORKER_READY_TIMEOUT: Duration = Duration::from_secs(420);

#[derive(Clone)]
pub struct Logger {
    path: Option<PathBuf>,
}

impl Logger {
    fn new(path: Option<PathBuf>) -> Self {
        Self { path }
    }

    fn log(&self, message: &str) {
        let line = format!("{} {}\n", timestamp(), message);
        if let Some(path) = &self.path {
            if let Some(parent) = path.parent() {
                let _ = std::fs::create_dir_all(parent);
            }
            use std::io::Write;
            if let Ok(mut file) = std::fs::OpenOptions::new()
                .create(true)
                .append(true)
                .open(path)
            {
                let _ = file.write_all(line.as_bytes());
                return;
            }
        }
        eprint!("{line}");
    }
}

fn timestamp() -> String {
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default();
    format!("{}.{:03}", now.as_secs(), now.subsec_millis())
}

pub struct WorkerArgs {
    socket: PathBuf,
    session_id: String,
    cwd: PathBuf,
    model: String,
    log: Option<PathBuf>,
}

impl WorkerArgs {
    fn parse(args: &[String]) -> Result<Self> {
        unknown_flags(
            args,
            &["--socket", "--session-id", "--cwd", "--model", "--log"],
            &[],
        )?;
        let socket = parse_flag_value(args, "--socket")?.context("--socket is required")?;
        let session_id =
            parse_flag_value(args, "--session-id")?.context("--session-id is required")?;
        let cwd = parse_flag_value(args, "--cwd")?
            .map(PathBuf::from)
            .unwrap_or(std::env::current_dir().context("current directory")?);
        let model =
            parse_flag_value(args, "--model")?.unwrap_or_else(|| FLASH_WIRE_MODEL.to_owned());
        let log = parse_flag_value(args, "--log")?.map(PathBuf::from);
        Ok(Self {
            socket: PathBuf::from(socket),
            session_id,
            cwd,
            model,
            log,
        })
    }
}

pub async fn worker_main(args: &[String]) -> Result<()> {
    let args = WorkerArgs::parse(args)?;
    let logger = Logger::new(args.log.clone());
    let log = |message: &str| logger.log(&format!("[worker {}] {}", args.session_id, message));

    if let Some(parent) = args.socket.parent() {
        std::fs::create_dir_all(parent)
            .with_context(|| format!("create socket dir {}", parent.display()))?;
    }
    let _ = std::fs::remove_file(&args.socket);
    let listener = tokio::net::UnixListener::bind(&args.socket)
        .with_context(|| format!("bind {}", args.socket.display()))?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = std::fs::set_permissions(&args.socket, std::fs::Permissions::from_mode(0o600));
    }

    let init = AppServer::start(&args.cwd, &args.session_id, &args.model, logger.clone()).await;
    let mut server = match init {
        Ok(server) => server,
        Err(error) => {
            let message = format!("{error:#}");
            log(&format!("init failed: {message}"));
            if let Ok(Ok((mut stream, _))) =
                timeout_at(Instant::now() + Duration::from_secs(5), listener.accept()).await
            {
                let line = format!(
                    "{}\n",
                    json!({"type": "error", "message": message})
                );
                let _ = stream.write_all(line.as_bytes()).await;
                let _ = stream.shutdown().await;
            }
            let _ = std::fs::remove_file(&args.socket);
            return Err(error);
        }
    };

    log(&format!(
        "OMV session {} ready with model {}",
        server.session_id, server.active_model
    ));

    let accept_deadline = Instant::now() + Duration::from_secs(180);
    let (stream, _) = match timeout_at(accept_deadline, listener.accept()).await {
        Ok(Ok(pair)) => pair,
        Ok(Err(error)) => {
            let _ = server.stop().await;
            let _ = std::fs::remove_file(&args.socket);
            return Err(error).context("accept proxy connection");
        }
        Err(_) => {
            let _ = server.stop().await;
            let _ = std::fs::remove_file(&args.socket);
            bail!("timed out waiting for proxy connection");
        }
    };
    let (read_half, mut write_half) = stream.into_split();
    let mut lines = BufReader::new(read_half).lines();
    let ready = format!(
        "{}\n",
        json!({
            "type": "ready",
            "session_id": server.session_id,
            "model": server.active_model,
        })
    );
    if let Err(error) = write_half.write_all(ready.as_bytes()).await {
        log(&format!("write ready failed: {error}"));
        let _ = server.stop().await;
        let _ = std::fs::remove_file(&args.socket);
        return Ok(());
    }
    let _ = write_half.flush().await;

    loop {
        let line = match lines.next_line().await {
            Ok(Some(line)) => line,
            Ok(None) => break,
            Err(error) => {
                log(&format!("read proxy line failed: {error}"));
                break;
            }
        };
        let request: Value = match serde_json::from_str(&line) {
            Ok(value) => value,
            Err(error) => {
                log(&format!("invalid proxy request: {error}"));
                continue;
            }
        };
        let mut fatal = false;
        match request.get("type").and_then(Value::as_str) {
            Some("prompt") => {
                let id = request.get("id").cloned().unwrap_or(Value::Null);
                let text = request.get("text").and_then(Value::as_str).unwrap_or("");
                log(&format!(
                    "prompt {} chars, message id {}",
                    text.chars().count(),
                    id
                ));
                let response = match server.run_turn(text).await {
                    Ok(reply) => json!({"type": "complete", "id": id, "text": reply}),
                    Err(error) => {
                        let message = format!("{error:#}");
                        log(&format!("turn failed: {message}"));
                        fatal = true;
                        json!({"type": "error", "id": id, "message": message})
                    }
                };
                let line = format!("{}\n", response);
                if let Err(error) = write_half.write_all(line.as_bytes()).await {
                    log(&format!("write response failed: {error}"));
                    break;
                }
                if let Err(error) = write_half.flush().await {
                    log(&format!("flush response failed: {error}"));
                    break;
                }
                if fatal {
                    break;
                }
            }
            Some("shutdown") => break,
            _ => {}
        }
    }

    log("proxy connection closed; stopping OMV");
    let _ = server.stop().await;
    let _ = std::fs::remove_file(&args.socket);
    Ok(())
}

struct Notification {
    method: String,
    params: Value,
}

type Pending = Arc<Mutex<HashMap<u64, oneshot::Sender<Result<Value>>>>>;

struct AppServer {
    child: Option<Child>,
    stdin: Option<ChildStdin>,
    pending: Pending,
    notifications: mpsc::UnboundedReceiver<Notification>,
    next_id: u64,
    session_id: String,
    active_model: String,
    logger: Logger,
}

impl AppServer {
    async fn start(
        cwd: &Path,
        proxy_session_id: &str,
        requested_model: &str,
        logger: Logger,
    ) -> Result<Self> {
        let (program, args) = app_server_command();
        logger.log(&format!(
            "spawning app-server {program} {:?} in {}",
            args,
            cwd.display()
        ));
        let mut command = Command::new(&program);
        command
            .args(&args)
            .current_dir(cwd)
            .stdin(std::process::Stdio::piped())
            .stdout(std::process::Stdio::piped())
            .stderr(std::process::Stdio::piped())
            .kill_on_drop(true);
        let mut child = command
            .spawn()
            .with_context(|| format!("spawn {program}"))?;
        let stdin = child.stdin.take().context("app-server stdin")?;
        let stdout = child.stdout.take().context("app-server stdout")?;
        let stderr = child.stderr.take().context("app-server stderr")?;

        let stderr_logger = logger.clone();
        tokio::spawn(async move {
            let mut lines = BufReader::new(stderr).lines();
            while let Ok(Some(line)) = lines.next_line().await {
                stderr_logger.log(&format!("[app-server stderr] {line}"));
            }
        });

        let pending: Pending = Arc::new(Mutex::new(HashMap::new()));
        let (notif_tx, notifications) = mpsc::unbounded_channel();
        let reader_pending = pending.clone();
        tokio::spawn(async move {
            let mut lines = BufReader::new(stdout).lines();
            loop {
                match lines.next_line().await {
                    Ok(Some(line)) => {
                        let value: Value = match serde_json::from_str(&line) {
                            Ok(value) => value,
                            Err(_) => continue,
                        };
                        if let Some(id) = value.get("id").and_then(Value::as_u64) {
                            let sender = reader_pending.lock().await.remove(&id);
                            if let Some(sender) = sender {
                                let result = if let Some(error) = value.get("error") {
                                    let message = error
                                        .get("message")
                                        .and_then(Value::as_str)
                                        .unwrap_or("app-server error");
                                    let code = error.get("code").cloned().unwrap_or(Value::Null);
                                    Err(anyhow!("{message} (code {code})"))
                                } else {
                                    Ok(value.get("result").cloned().unwrap_or(Value::Null))
                                };
                                let _ = sender.send(result);
                            }
                        } else if let Some(method) = value.get("method").and_then(Value::as_str) {
                            let params = value.get("params").cloned().unwrap_or(Value::Null);
                            if notif_tx
                                .send(Notification {
                                    method: method.to_owned(),
                                    params,
                                })
                                .is_err()
                            {
                                break;
                            }
                        }
                    }
                    Ok(None) => break,
                    Err(_) => break,
                }
            }
            let mut pending = reader_pending.lock().await;
            for (_, sender) in pending.drain() {
                let _ = sender.send(Err(anyhow!("app-server closed")));
            }
        });

        let mut server = Self {
            child: Some(child),
            stdin: Some(stdin),
            pending,
            notifications,
            next_id: 1,
            session_id: String::new(),
            active_model: String::new(),
            logger,
        };

        let init = json!({
            "clientInfo": {
                "name": "omv_flash_proxy",
                "version": env!("CARGO_PKG_VERSION")
            },
            "capabilities": {}
        });
        server
            .call("initialize", init, APP_SERVER_INITIALIZE_TIMEOUT)
            .await
            .context("initialize app-server")?;
        server.notify("initialized", json!({})).await?;

        let cwd_string = cwd.to_string_lossy().to_string();
        let start = server
            .call(
                "session/start",
                json!({
                    "agentConfig": {
                        "cwd": cwd_string,
                        "headless": true,
                        "trustWorkspace": true,
                        "disabledTools": ["*"],
                        "todoPlan": false
                    },
                    "historyLimit": 200,
                    "model": requested_model,
                    "sessionOnly": true
                }),
                APP_SERVER_SESSION_START_TIMEOUT,
            )
            .await
            .with_context(|| format!("session/start for model {requested_model}"))?;
        let session_id = start
            .pointer("/state/session/id")
            .and_then(Value::as_str)
            .context("session/start response missing session id")?
            .to_owned();
        server.session_id = session_id.clone();
        server.logger.log(&format!(
            "session started ({}), proxy session {}",
            session_id, proxy_session_id
        ));

        server
            .call(
                "session/ready/wait",
                json!({"sessionId": session_id, "integrations": false}),
                APP_SERVER_READY_TIMEOUT,
            )
            .await
            .context("wait for session ready")?;

        let config = server
            .call(
                "config/read",
                json!({"sessionId": session_id}),
                APP_SERVER_CONFIG_READ_TIMEOUT,
            )
            .await
            .context("read effective config")?;
        let active = config
            .pointer("/config/activeModel")
            .cloned()
            .unwrap_or(Value::Null);
        let name = active.get("name").and_then(Value::as_str).unwrap_or("");
        let alias = active.get("alias").and_then(Value::as_str).unwrap_or("");
        let display = active
            .get("displayName")
            .and_then(Value::as_str)
            .unwrap_or("");
        let pinned = config
            .pointer("/config/activeModelPinned")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let is_flash = FLASH_MODEL_NAMES.iter().any(|allowed| {
            name.eq_ignore_ascii_case(allowed) || alias.eq_ignore_ascii_case(allowed)
        });
        if !pinned || !is_flash {
            server.stop().await.ok();
            bail!(
                "model {requested_model} unavailable or not pinned: active model is {} ({}, pinned={pinned})",
                if name.is_empty() { "<none>" } else { name },
                if alias.is_empty() { display } else { alias }
            );
        }
        server.active_model = if name.is_empty() {
            alias.to_owned()
        } else {
            name.to_owned()
        };
        Ok(server)
    }

    fn stdin(&mut self) -> Result<&mut ChildStdin> {
        self.stdin.as_mut().context("app-server stdin closed")
    }

    async fn notify(&mut self, method: &str, params: Value) -> Result<()> {
        let line = format!(
            "{}\n",
            json!({"jsonrpc": "2.0", "method": method, "params": params})
        );
        let stdin = self.stdin()?;
        stdin.write_all(line.as_bytes()).await?;
        stdin.flush().await?;
        Ok(())
    }

    async fn call(&mut self, method: &str, params: Value, timeout: Duration) -> Result<Value> {
        let id = self.next_id;
        self.next_id += 1;
        let (tx, rx) = oneshot::channel();
        self.pending.lock().await.insert(id, tx);
        let line = format!(
            "{}\n",
            json!({"jsonrpc": "2.0", "id": id, "method": method, "params": params})
        );
        if let Err(error) = async {
            let stdin = self.stdin()?;
            stdin.write_all(line.as_bytes()).await?;
            stdin.flush().await?;
            Ok::<(), anyhow::Error>(())
        }
        .await
        {
            self.pending.lock().await.remove(&id);
            return Err(error).with_context(|| format!("write {method}"));
        }
        match tokio::time::timeout(timeout, rx).await {
            Ok(Ok(result)) => result,
            Ok(Err(_)) => bail!("{method} response dropped"),
            Err(_) => {
                self.pending.lock().await.remove(&id);
                bail!("{method} timed out after {}s", timeout.as_secs())
            }
        }
    }

    async fn run_turn(&mut self, prompt: &str) -> Result<String> {
        while self.notifications.try_recv().is_ok() {}
        let message_id = format!("omv-flash-{}-{}", std::process::id(), next_counter());
        let start = self
            .call(
                "turn/start",
                json!({
                    "sessionId": self.session_id,
                    "message": [{"type": "text", "text": prompt}],
                    "clientUserMessageId": message_id
                }),
                Duration::from_secs(30),
            )
            .await
            .context("turn/start")?;
        let turn_id = start
            .pointer("/turn/id")
            .and_then(Value::as_str)
            .context("turn/start response missing turn id")?
            .to_owned();
        let deadline = Instant::now() + Duration::from_secs(900);
        let mut assistant_text = String::new();
        let mut assistant_entry_id: Option<String> = None;
        loop {
            let notification = match timeout_at(deadline, self.notifications.recv()).await {
                Ok(Some(notification)) => notification,
                Ok(None) => bail!("app-server closed during turn"),
                Err(_) => bail!("turn timed out"),
            };
            match notification.method.as_str() {
                "history/entryAdded" => {
                    let entry = &notification.params["entry"];
                    if entry.get("turnId").and_then(Value::as_str) != Some(turn_id.as_str()) {
                        continue;
                    }
                    if entry.get("type").and_then(Value::as_str) == Some("message")
                        && entry.get("role").and_then(Value::as_str) == Some("assistant")
                    {
                        let text = entry_text(entry);
                        if !text.is_empty() {
                            assistant_text = text;
                        }
                        assistant_entry_id =
                            entry.get("id").and_then(Value::as_str).map(str::to_owned);
                    }
                }
                "history/entryUpdated" => {
                    if let (Some(target), Some(entry_id)) =
                        (&assistant_entry_id, notification.params.get("entryId").and_then(Value::as_str))
                    {
                        if target != entry_id {
                            continue;
                        }
                        if let Some(patches) =
                            notification.params.get("patch").and_then(Value::as_array)
                        {
                            for patch in patches {
                                let op = patch.get("op").and_then(Value::as_str).unwrap_or("");
                                let path = patch.get("path").and_then(Value::as_str).unwrap_or("");
                                let value = patch.get("value").and_then(Value::as_str);
                                match (op, path) {
                                    ("append", "/text")
                                    | ("append", "/content/0/text") => {
                                        if let Some(value) = value {
                                            if !assistant_text.ends_with(value) {
                                                assistant_text.push_str(value);
                                            }
                                        }
                                    }
                                    ("replace", "/text") | ("replace", "/content/0/text") => {
                                        if let Some(value) = value {
                                            assistant_text = value.to_owned();
                                        }
                                    }
                                    _ => {}
                                }
                            }
                        }
                    }
                }
                "turn/completed" => {
                    let turn = &notification.params["turn"];
                    if turn.get("id").and_then(Value::as_str) != Some(turn_id.as_str()) {
                        continue;
                    }
                    let status = turn.get("status").and_then(Value::as_str).unwrap_or("");
                    if status == "failed" {
                        let code = turn
                            .pointer("/error/code")
                            .and_then(Value::as_str)
                            .unwrap_or("");
                        let message = turn
                            .pointer("/error/message")
                            .and_then(Value::as_str)
                            .unwrap_or("turn failed");
                        bail!("OMV turn failed{}: {message}", if code.is_empty() { String::new() } else { format!(" ({code})") });
                    }
                    let final_answer = turn
                        .get("finalAnswer")
                        .and_then(Value::as_str)
                        .filter(|text| !text.is_empty());
                    let hook_answer = turn
                        .get("skipReason")
                        .or_else(|| turn.get("rejectReason"))
                        .and_then(Value::as_str)
                        .filter(|text| !text.is_empty());
                    if let Some(answer) = final_answer {
                        return Ok(answer.to_owned());
                    }
                    if !assistant_text.is_empty() {
                        return Ok(assistant_text);
                    }
                    if let Some(answer) = hook_answer {
                        return Ok(answer.to_owned());
                    }
                    bail!("OMV turn ended without assistant output (status {status})");
                }
                "warning" | "error" => {
                    self.logger.log(&format!(
                        "[{}] {}",
                        notification.method,
                        notification.params
                    ));
                }
                _ => {}
            }
        }
    }

    async fn stop(&mut self) -> Result<()> {
        if !self.session_id.is_empty() && self.stdin.is_some() {
            let _ = self
                .call(
                    "session/stop",
                    json!({"sessionId": self.session_id}),
                    Duration::from_secs(10),
                )
                .await;
        }
        self.stdin.take();
        if let Some(mut child) = self.child.take() {
            match tokio::time::timeout(Duration::from_secs(5), child.wait()).await {
                Ok(Ok(_)) => {}
                Ok(Err(error)) => self.logger.log(&format!("wait app-server failed: {error}")),
                Err(_) => {
                    let _ = child.kill().await;
                }
            }
        }
        Ok(())
    }
}

fn app_server_command() -> (String, Vec<String>) {
    if let Ok(binary) = std::env::var("OMV_FLASH_APP_SERVER_BIN") {
        if !binary.trim().is_empty() {
            return (binary, vec!["--cli-plugins".to_owned()]);
        }
    }
    if let Ok(binary) = std::env::var("VIBE_APP_SERVER_BIN") {
        if !binary.trim().is_empty() {
            return (binary, vec!["--cli-plugins".to_owned()]);
        }
    }
    if let Ok(command) = std::env::var("VIBE_APP_SERVER_CMD") {
        let parts: Vec<String> = command.split_whitespace().map(str::to_owned).collect();
        if let Some((program, args)) = parts.split_first() {
            return (program.clone(), args.to_vec());
        }
    }
    ("vibe-app-server".to_owned(), vec!["--cli-plugins".to_owned()])
}

fn entry_text(entry: &Value) -> String {
    let mut text = String::new();
    if let Some(content) = entry.get("content") {
        if let Some(value) = content.as_str() {
            return value.to_owned();
        }
        if let Some(blocks) = content.as_array() {
            for block in blocks {
                if block.get("type").and_then(Value::as_str) == Some("text") {
                    if let Some(value) = block.get("text").and_then(Value::as_str) {
                        text.push_str(value);
                    }
                }
            }
        }
    }
    if text.is_empty() {
        if let Some(value) = entry.get("text").and_then(Value::as_str) {
            text.push_str(value);
        }
    }
    text
}

fn next_counter() -> u64 {
    use std::sync::atomic::{AtomicU64, Ordering};
    static COUNTER: AtomicU64 = AtomicU64::new(1);
    COUNTER.fetch_add(1, Ordering::Relaxed)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn worker_ready_timeout_covers_app_server_startup_budget() {
        let startup_budget = APP_SERVER_INITIALIZE_TIMEOUT
            + APP_SERVER_SESSION_START_TIMEOUT
            + APP_SERVER_READY_TIMEOUT
            + APP_SERVER_CONFIG_READ_TIMEOUT;
        assert!(WORKER_READY_TIMEOUT > startup_budget);
    }
}
