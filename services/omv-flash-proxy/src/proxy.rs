use std::collections::hash_map::DefaultHasher;
use std::collections::{HashMap, HashSet};
use std::hash::{Hash, Hasher};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use anyhow::{bail, Context, Result};
use serde_json::{json, Value};
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::net::unix::{OwnedReadHalf, OwnedWriteHalf};
use tokio::net::{TcpListener, TcpStream};
use tokio::process::Command;
use tokio::sync::{watch, Mutex as AsyncMutex, Notify};
use tokio::time::{sleep, timeout_at, Instant};

use crate::{has_flag, parse_flag_value, unknown_flags};

const FLASH_WIRE_MODEL: &str = "mistral-5-flash";
const MAX_BODY_BYTES: usize = 64 * 1024 * 1024;

pub struct ProxyArgs {
    port: u16,
    cwd: Option<PathBuf>,
    watch_stdin: bool,
}

impl ProxyArgs {
    fn parse(args: &[String]) -> Result<Self> {
        unknown_flags(
            args,
            &["--port", "--cwd"],
            &["--watch-stdin"],
        )?;
        let port = match parse_flag_value(args, "--port")? {
            Some(value) => value
                .parse::<u16>()
                .with_context(|| format!("invalid --port value {value}"))?,
            None => std::env::var("OMV_FLASH_PROXY_PORT")
                .ok()
                .and_then(|value| value.parse::<u16>().ok())
                .unwrap_or(0),
        };
        let cwd = parse_flag_value(args, "--cwd")?.map(PathBuf::from);
        Ok(Self {
            port,
            cwd,
            watch_stdin: has_flag(args, "--watch-stdin"),
        })
    }
}

pub async fn serve_main(args: &[String]) -> Result<()> {
    let args = ProxyArgs::parse(args)?;
    let default_cwd = match args.cwd {
        Some(path) => path,
        None => std::env::current_dir().context("current directory")?,
    };
    let exe = std::env::current_exe().context("resolve own executable")?;
    let tmux = std::env::var("OMV_FLASH_TMUX_BIN").unwrap_or_else(|_| "tmux".to_owned());
    let listener = TcpListener::bind(("127.0.0.1", args.port))
        .await
        .with_context(|| format!("bind 127.0.0.1:{}", args.port))?;
    let address = listener.local_addr()?;
    println!("OMV_FLASH_PROXY_BASE=http://{address}");
    println!("OMV_FLASH_PROXY_URL=http://{address}/v1");
    use std::io::Write;
    let _ = std::io::stdout().flush();

    let runtime_dir = proxy_runtime_dir();
    let _ = std::fs::create_dir_all(&runtime_dir);
    let log_path = runtime_dir.join(format!("proxy-{}.log", std::process::id()));
    let state = Arc::new(State {
        sessions: Mutex::new(HashMap::new()),
        closed_sessions: Mutex::new(HashSet::new()),
        registrations: Mutex::new(HashMap::new()),
        create_lock: AsyncMutex::new(()),
        shutting_down: AtomicBool::new(false),
        default_cwd,
        exe,
        tmux,
        runtime_dir,
        log_path,
        next_chat: AtomicU64::new(1),
        shutdown_notify: Notify::new(),
    });
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = std::fs::set_permissions(
            &state.runtime_dir,
            std::fs::Permissions::from_mode(0o700),
        );
    }

    let accept_state = state.clone();
    let accept_task = tokio::spawn(async move {
        accept_loop(listener, accept_state).await;
    });

    wait_for_shutdown(args.watch_stdin, &state).await;
    state.shutting_down.store(true, Ordering::SeqCst);
    accept_task.abort();
    state.close_all().await;
    let _ = std::fs::remove_dir(&state.runtime_dir);
    Ok(())
}

async fn wait_for_shutdown(watch_stdin: bool, state: &Arc<State>) {
    let stdin_future = async {
        if !watch_stdin {
            std::future::pending::<()>().await;
        }
        let mut stdin = tokio::io::stdin();
        let mut buffer = [0u8; 256];
        loop {
            match stdin.read(&mut buffer).await {
                Ok(0) | Err(_) => break,
                Ok(_) => continue,
            }
        }
    };
    let signal_future = async {
        #[cfg(unix)]
        {
            let mut terminate =
                tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())
                    .expect("install SIGTERM handler");
            tokio::select! {
                _ = tokio::signal::ctrl_c() => {},
                _ = terminate.recv() => {},
            }
        }
        #[cfg(not(unix))]
        {
            let _ = tokio::signal::ctrl_c().await;
        }
    };
    tokio::select! {
        _ = stdin_future => {},
        _ = signal_future => {},
        _ = state.shutdown_notify.notified() => {},
    }
}

struct State {
    sessions: Mutex<HashMap<String, Arc<Session>>>,
    closed_sessions: Mutex<HashSet<String>>,
    registrations: Mutex<HashMap<String, PathBuf>>,
    create_lock: AsyncMutex<()>,
    shutting_down: AtomicBool,
    default_cwd: PathBuf,
    exe: PathBuf,
    tmux: String,
    runtime_dir: PathBuf,
    log_path: PathBuf,
    next_chat: AtomicU64,
    shutdown_notify: Notify,
}

impl State {
    fn log(&self, message: &str) {
        use std::io::Write;
        if let Ok(mut file) = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(&self.log_path)
        {
            let _ = writeln!(file, "{} {message}", unix_now());
        }
    }
    async fn close_all(&self) {
        let sessions: Vec<Arc<Session>> = {
            let _guard = self.create_lock.lock().await;
            let mut map = self.sessions.lock().unwrap();
            map.drain().map(|(_, session)| session).collect()
        };
        for session in &sessions {
            session.begin_close();
        }
        for session in sessions {
            session.finish_close(self).await;
        }
        self.registrations.lock().unwrap().clear();
    }
}

struct Session {
    id: String,
    cwd: PathBuf,
    tmux_name: String,
    socket_path: PathBuf,
    log_path: PathBuf,
    inner: AsyncMutex<SessionInner>,
    start_gate: AsyncMutex<()>,
    closed: AtomicBool,
    cancel_tx: watch::Sender<bool>,
}

struct SessionInner {
    worker: Option<WorkerClient>,
    sent_user_texts: Vec<String>,
    last_request_signature: Option<u64>,
    last_reply: Option<String>,
}

impl Session {
    fn is_closed(&self) -> bool {
        self.closed.load(Ordering::SeqCst)
    }

    fn begin_close(&self) {
        self.closed.store(true, Ordering::SeqCst);
        let _ = self.cancel_tx.send(true);
    }

    fn cancel_receiver(&self) -> watch::Receiver<bool> {
        self.cancel_tx.subscribe()
    }

    async fn close(&self, state: &State) {
        self.begin_close();
        self.finish_close(state).await;
    }

    async fn finish_close(&self, state: &State) {
        let _start_guard = self.start_gate.lock().await;
        if let Ok(mut inner) = self.inner.try_lock() {
            if let Some(mut worker) = inner.worker.take() {
                let _ = worker.shutdown().await;
            }
        }
        kill_tmux(&state.tmux, &self.tmux_name).await;
        let _ = std::fs::remove_file(&self.socket_path);
    }
}

struct WorkerClient {
    writer: OwnedWriteHalf,
    reader: BufReader<OwnedReadHalf>,
}

struct PromptFailure {
    message: String,
    connection_dead: bool,
    cancelled: bool,
}

impl PromptFailure {
    fn cancelled() -> Self {
        Self {
            message: "OMV session closed".to_owned(),
            connection_dead: false,
            cancelled: true,
        }
    }
}

impl WorkerClient {
    async fn send_line(&mut self, value: &Value) -> std::io::Result<()> {
        let mut line = serde_json::to_string(value)
            .map_err(|error| std::io::Error::new(std::io::ErrorKind::Other, error))?;
        line.push('\n');
        self.writer.write_all(line.as_bytes()).await?;
        self.writer.flush().await
    }

    async fn shutdown(&mut self) -> Result<()> {
        let _ = self.send_line(&json!({"type": "shutdown"})).await;
        let _ = self.writer.shutdown().await;
        Ok(())
    }

    async fn prompt(
        &mut self,
        text: &str,
        id: &str,
        cancel: &mut watch::Receiver<bool>,
    ) -> std::result::Result<String, PromptFailure> {
        if *cancel.borrow() {
            return Err(PromptFailure::cancelled());
        }
        let prompt_message = json!({"type": "prompt", "id": id, "text": text});
        let send = self.send_line(&prompt_message);
        tokio::select! {
            biased;
            _ = wait_for_cancel(cancel) => return Err(PromptFailure::cancelled()),
            result = send => {
                if let Err(error) = result {
                    return Err(PromptFailure {
                        message: format!("write prompt to OMV worker: {error}"),
                        connection_dead: true,
                        cancelled: false,
                    });
                }
            }
        }
        let deadline = Instant::now() + Duration::from_secs(900);
        let mut deltas = String::new();
        loop {
            let mut line = String::new();
            let read = timeout_at(deadline, self.reader.read_line(&mut line));
            let bytes = tokio::select! {
                biased;
                _ = wait_for_cancel(cancel) => return Err(PromptFailure::cancelled()),
                result = read => match result {
                    Err(_) => {
                        return Err(PromptFailure {
                            message: "timed out waiting for OMV turn".to_owned(),
                            connection_dead: false,
                            cancelled: false,
                        });
                    }
                    Ok(Err(error)) => {
                        return Err(PromptFailure {
                            message: format!("read OMV worker response: {error}"),
                            connection_dead: true,
                            cancelled: false,
                        });
                    }
                    Ok(Ok(bytes)) => bytes,
                },
            };
            if bytes == 0 {
                return Err(PromptFailure {
                    message: "OMV worker closed its connection".to_owned(),
                    connection_dead: true,
                    cancelled: false,
                });
            }
            let message: Value = match serde_json::from_str(line.trim()) {
                Ok(value) => value,
                Err(_) => continue,
            };
            let message_id = message.get("id").and_then(Value::as_str).unwrap_or("");
            match message.get("type").and_then(Value::as_str) {
                Some("delta") if message_id == id => {
                    if let Some(piece) = message.get("text").and_then(Value::as_str) {
                        deltas.push_str(piece);
                    }
                }
                Some("complete") if message_id == id => {
                    let text = message
                        .get("text")
                        .and_then(Value::as_str)
                        .unwrap_or("");
                    return Ok(if text.is_empty() {
                        deltas
                    } else {
                        text.to_owned()
                    });
                }
                Some("error") if message_id == id => {
                    return Err(PromptFailure {
                        message: message
                            .get("message")
                            .and_then(Value::as_str)
                            .unwrap_or("OMV turn failed")
                            .to_owned(),
                        connection_dead: false,
                        cancelled: false,
                    });
                }
                _ => {}
            }
        }
    }
}

async fn wait_for_cancel(cancel: &mut watch::Receiver<bool>) {
    if *cancel.borrow() {
        return;
    }
    loop {
        if cancel.changed().await.is_err() || *cancel.borrow() {
            return;
        }
    }
}

async fn accept_loop(listener: TcpListener, state: Arc<State>) {
    loop {
        match listener.accept().await {
            Ok((stream, _)) => {
                let state = state.clone();
                tokio::spawn(async move {
                    let _ = handle_connection(stream, state).await;
                });
            }
            Err(error) => {
                eprintln!("omv-flash-proxy accept error: {error}");
                sleep(Duration::from_millis(100)).await;
            }
        }
    }
}

struct Request {
    method: String,
    path: String,
    headers: HashMap<String, String>,
    body: Vec<u8>,
}

async fn handle_connection(stream: TcpStream, state: Arc<State>) -> Result<()> {
    let mut reader = BufReader::new(stream);
    let request = match read_request(&mut reader).await {
        Ok(Some(request)) => request,
        Ok(None) => return Ok(()),
        Err(error) => {
            state.log(&format!("request parse failed: {error:#}"));
            let stream = reader.get_mut();
            let _ = write_json_error(stream, 400, &format!("{error:#}")).await;
            return Ok(());
        }
    };
    state.log(&format!(
        "{} {} body={} session={}",
        request.method,
        request.path,
        request.body.len(),
        request
            .headers
            .get("x-session-id")
            .map(String::as_str)
            .unwrap_or("-")
    ));
    let stream = reader.get_mut();
    if request.method == "GET" && request.path == "/health" {
        write_json(stream, 200, &json!({"ok": true})).await?;
        return Ok(());
    }
    if request.method == "GET" && request.path == "/v1/models" {
        let payload = json!({
            "object": "list",
            "data": [{
                "id": FLASH_WIRE_MODEL,
                "object": "model",
                "created": unix_now(),
                "owned_by": "omv"
            }]
        });
        write_json(stream, 200, &payload).await?;
        return Ok(());
    }
    if request.path == "/_omv/register" && request.method == "POST" {
        let body: Value = match serde_json::from_slice(&request.body) {
            Ok(value) => value,
            Err(error) => {
                write_json_error(stream, 400, &format!("invalid JSON: {error}")).await?;
                return Ok(());
            }
        };
        let session_id = body
            .get("session_id")
            .or_else(|| body.get("id"))
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_owned();
        if session_id.is_empty() {
            write_json_error(stream, 400, "session_id is required").await?;
            return Ok(());
        }
        let cwd = body
            .get("cwd")
            .and_then(Value::as_str)
            .filter(|cwd| !cwd.trim().is_empty())
            .map(PathBuf::from);
        state.closed_sessions.lock().unwrap().remove(&session_id);
        state
            .registrations
            .lock()
            .unwrap()
            .insert(session_id, cwd.unwrap_or_else(|| state.default_cwd.clone()));
        write_json(stream, 200, &json!({"ok": true})).await?;
        return Ok(());
    }
    if (request.path == "/_omv/close" && request.method == "POST")
        || (request.method == "DELETE" && request.path.starts_with("/_omv/sessions/"))
    {
        let session_id = if request.method == "DELETE" {
            request
                .path
                .trim_start_matches("/_omv/sessions/")
                .to_owned()
        } else {
            let body: Value = serde_json::from_slice(&request.body).unwrap_or(Value::Null);
            body.get("session_id")
                .or_else(|| body.get("id"))
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_owned()
        };
        if session_id.is_empty() {
            write_json_error(stream, 400, "session_id is required").await?;
            return Ok(());
        }
        close_session(&state, &session_id).await;
        write_json(stream, 200, &json!({"ok": true})).await?;
        return Ok(());
    }
    if request.path == "/_omv/shutdown" && request.method == "POST" {
        write_json(stream, 200, &json!({"ok": true})).await?;
        state.shutdown_notify.notify_waiters();
        return Ok(());
    }
    if request.path == "/v1/chat/completions" && request.method == "POST" {
        let body: Value = match serde_json::from_slice(&request.body) {
            Ok(value) => value,
            Err(error) => {
                write_json_error(stream, 400, &format!("invalid JSON: {error}")).await?;
                return Ok(());
            }
        };
        let model = body
            .get("model")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_owned();
        if model != FLASH_WIRE_MODEL && model != format!("omv/{FLASH_WIRE_MODEL}") {
            write_json_error(
                stream,
                400,
                &format!("unsupported model '{model}': only {FLASH_WIRE_MODEL} is served"),
            )
            .await?;
            return Ok(());
        }
        let stream_requested = body
            .get("stream")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let session_id = match request
            .headers
            .get("x-session-id")
            .map(|value| value.trim().to_owned())
            .filter(|value| !value.is_empty())
        {
            Some(value) => value,
            None => {
                write_json_error(stream, 400, "missing x-session-id header").await?;
                return Ok(());
            }
        };
        let messages = body
            .get("messages")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        if messages.is_empty() {
            write_json_error(stream, 400, "messages must be a non-empty array").await?;
            return Ok(());
        }
        let reply = match handle_chat(&state, &session_id, &messages).await {
            Ok(reply) => reply,
            Err((status, message)) => {
                write_json_error(stream, status, &message).await?;
                return Ok(());
            }
        };
        let id = format!(
            "chatcmpl-{}",
            state.next_chat.fetch_add(1, Ordering::Relaxed)
        );
        if stream_requested {
            write_sse(stream, &model, &id, &reply).await?;
        } else {
            let payload = json!({
                "id": id,
                "object": "chat.completion",
                "created": unix_now(),
                "model": model,
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": reply},
                    "finish_reason": "stop"
                }],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
            });
            write_json(stream, 200, &payload).await?;
        }
        return Ok(());
    }
    write_json_error(stream, 404, "not found").await?;
    Ok(())
}

async fn handle_chat(
    state: &Arc<State>,
    session_id: &str,
    messages: &[Value],
) -> std::result::Result<String, (u16, String)> {
    let user_texts = extract_user_texts(messages);
    state.log(&format!(
        "chat session={session_id} user_messages={}",
        user_texts.len()
    ));
    if user_texts.is_empty() {
        return Err((400, "no user message in messages".to_owned()));
    }
    let last_text = user_texts.last().cloned().unwrap_or_default();
    if last_text.trim().is_empty() {
        return Err((400, "last user message has no text".to_owned()));
    }
    let signature = conversation_signature(messages);

    let session = ensure_session(state, session_id, None)
        .await
        .map_err(|error| (502, format!("start OMV session failed: {error:#}")))?;
    if session.is_closed() {
        return Err((503, "OMV session is closed".to_owned()));
    }
    let mut inner = session.inner.lock().await;
    if session.is_closed() {
        return Err((503, "OMV session is closed".to_owned()));
    }

    let mut prompt = match plan_prompt(
        inner.worker.is_some(),
        &inner.sent_user_texts,
        inner.last_request_signature,
        inner.last_reply.as_deref(),
        messages,
        &user_texts,
        signature,
    ) {
        PromptPlan::Cached(reply) => return Ok(reply),
        PromptPlan::Send {
            prompt,
            reset_worker,
        } => {
            if reset_worker {
                discard_worker(state, &session, &mut inner).await;
            }
            prompt
        }
    };
    if prompt.trim().is_empty() {
        return Err((400, "user prompt is empty".to_owned()));
    }
    let mut retried = false;
    loop {
        if session.is_closed() {
            return Err((503, "OMV session is closed".to_owned()));
        }
        if inner.worker.is_none() {
            let worker = match spawn_worker(state, &session).await {
                Ok(worker) => worker,
                Err(error) => {
                    if session.is_closed() {
                        return Err((503, "OMV session is closed".to_owned()));
                    }
                    return Err((502, format!("start OMV worker failed: {error:#}")));
                }
            };
            if session.is_closed() {
                return Err((503, "OMV session is closed".to_owned()));
            }
            inner.worker = Some(worker);
        }
        let id = format!("omv-{}", next_local_id());
        let mut cancel = session.cancel_receiver();
        let result = {
            let worker = inner.worker.as_mut().expect("worker present");
            worker.prompt(&prompt, &id, &mut cancel).await
        };
        match result {
            Ok(reply) => {
                inner.sent_user_texts = user_texts;
                inner.last_request_signature = Some(signature);
                inner.last_reply = Some(reply.clone());
                return Ok(reply);
            }
            Err(failure) => {
                if failure.cancelled || session.is_closed() {
                    discard_worker(state, &session, &mut inner).await;
                    return Err((503, "OMV session is closed".to_owned()));
                }
                if failure.connection_dead {
                    discard_worker(state, &session, &mut inner).await;
                    if !retried {
                        retried = true;
                        prompt = build_resync_prompt(messages, &user_texts);
                        continue;
                    }
                }
                return Err((502, format!("OMV turn failed: {}", failure.message)));
            }
        }
    }
}

async fn discard_worker(state: &State, session: &Session, inner: &mut SessionInner) {
    if let Some(mut worker) = inner.worker.take() {
        let _ = worker.shutdown().await;
    }
    kill_tmux(&state.tmux, &session.tmux_name).await;
    let _ = std::fs::remove_file(&session.socket_path);
}

#[derive(Debug, PartialEq)]
enum PromptPlan {
    Cached(String),
    Send { prompt: String, reset_worker: bool },
}

fn plan_prompt(
    worker_present: bool,
    sent_user_texts: &[String],
    last_signature: Option<u64>,
    last_reply: Option<&str>,
    messages: &[Value],
    user_texts: &[String],
    signature: u64,
) -> PromptPlan {
    if last_signature == Some(signature) {
        if let Some(reply) = last_reply {
            return PromptPlan::Cached(reply.to_owned());
        }
    }
    let prefix_matches = user_texts.len() >= sent_user_texts.len()
        && sent_user_texts
            .iter()
            .zip(user_texts.iter())
            .all(|(sent, current)| sent == current);
    if worker_present && prefix_matches && user_texts.len() > sent_user_texts.len() {
        return PromptPlan::Send {
            prompt: user_texts[sent_user_texts.len()..].join("\n\n"),
            reset_worker: false,
        };
    }
    if worker_present && prefix_matches && user_texts.len() == sent_user_texts.len() {
        return PromptPlan::Send {
            prompt: build_resync_prompt(messages, user_texts),
            reset_worker: true,
        };
    }
    if !worker_present && sent_user_texts.is_empty() && is_plain_first_request(messages, user_texts) {
        return PromptPlan::Send {
            prompt: user_texts.join("\n\n"),
            reset_worker: false,
        };
    }
    if !worker_present {
        return PromptPlan::Send {
            prompt: build_resync_prompt(messages, user_texts),
            reset_worker: false,
        };
    }
    PromptPlan::Send {
        prompt: build_resync_prompt(messages, user_texts),
        reset_worker: true,
    }
}

fn message_text(message: &Value) -> String {
    match message.get("content") {
        Some(Value::String(value)) => value.clone(),
        Some(Value::Array(blocks)) => blocks
            .iter()
            .filter_map(|block| {
                if block.get("type").and_then(Value::as_str) == Some("text") {
                    block.get("text").and_then(Value::as_str)
                } else {
                    None
                }
            })
            .collect::<Vec<_>>()
            .join("\n"),
        _ => String::new(),
    }
}

fn extract_user_texts(messages: &[Value]) -> Vec<String> {
    messages
        .iter()
        .filter(|message| message.get("role").and_then(Value::as_str) == Some("user"))
        .map(message_text)
        .collect()
}

fn conversation_entries(messages: &[Value]) -> Vec<(&'static str, String)> {
    let mut entries = Vec::new();
    for message in messages {
        let role = match message.get("role").and_then(Value::as_str) {
            Some("user") => "user",
            Some("assistant") => "assistant",
            _ => continue,
        };
        let text = message_text(message);
        if !text.is_empty() {
            entries.push((role, text));
        }
    }
    entries
}

fn build_resync_prompt(messages: &[Value], user_texts: &[String]) -> String {
    let entries = conversation_entries(messages);
    if entries.is_empty() {
        return user_texts.join("\n\n");
    }
    let mut prompt = String::from(
        "Continue this conversation. Reply only to the final user message.\n",
    );
    for (role, text) in entries {
        prompt.push('\n');
        prompt.push_str(if role == "user" {
            "User: "
        } else {
            "Assistant: "
        });
        prompt.push_str(&text);
        prompt.push('\n');
    }
    prompt
}

fn conversation_signature(messages: &[Value]) -> u64 {
    let mut hasher = DefaultHasher::new();
    for (role, text) in conversation_entries(messages) {
        role.hash(&mut hasher);
        text.hash(&mut hasher);
    }
    hasher.finish()
}

fn is_plain_first_request(messages: &[Value], user_texts: &[String]) -> bool {
    if user_texts.len() != 1 {
        return false;
    }
    let entries = conversation_entries(messages);
    entries.len() == 1 && entries[0].0 == "user"
}

async fn ensure_session(
    state: &Arc<State>,
    session_id: &str,
    cwd_override: Option<PathBuf>,
) -> Result<Arc<Session>> {
    let _guard = state.create_lock.lock().await;
    state.log(&format!("ensure_session {session_id}"));
    if state.shutting_down.load(Ordering::SeqCst) {
        bail!("proxy is shutting down");
    }
    if let Some(existing) = state.sessions.lock().unwrap().get(session_id) {
        if existing.is_closed() {
            bail!("session is closed");
        }
        return Ok(existing.clone());
    }
    if state.closed_sessions.lock().unwrap().contains(session_id) {
        bail!("session is closed");
    }
    let registered = state.registrations.lock().unwrap().get(session_id).cloned();
    let cwd = cwd_override
        .or(registered)
        .unwrap_or_else(|| state.default_cwd.clone());
    if !cwd.is_dir() {
        bail!("workspace cwd does not exist: {}", cwd.display());
    }
    let safe = sanitize_session_id(session_id);
    let socket_path = state.runtime_dir.join(format!(
        "{}-{:016x}.sock",
        std::process::id(),
        session_hash(session_id)
    ));
    let log_path = state.runtime_dir.join(format!("{safe}.log"));
    let tmux_name = format!("omv-flash-{safe}");
    let (cancel_tx, _) = watch::channel(false);
    let session = Arc::new(Session {
        id: session_id.to_owned(),
        cwd,
        tmux_name,
        socket_path,
        log_path,
        inner: AsyncMutex::new(SessionInner {
            worker: None,
            sent_user_texts: Vec::new(),
            last_request_signature: None,
            last_reply: None,
        }),
        start_gate: AsyncMutex::new(()),
        closed: AtomicBool::new(false),
        cancel_tx,
    });
    let _ = std::fs::create_dir_all(&state.runtime_dir);
    state
        .sessions
        .lock()
        .unwrap()
        .insert(session_id.to_owned(), session.clone());
    Ok(session)
}

async fn close_session(state: &Arc<State>, session_id: &str) {
    let session = {
        let _guard = state.create_lock.lock().await;
        state.registrations.lock().unwrap().remove(session_id);
        state
            .closed_sessions
            .lock()
            .unwrap()
            .insert(session_id.to_owned());
        state.sessions.lock().unwrap().remove(session_id)
    };
    if let Some(session) = session {
        session.close(state).await;
    }
}

async fn spawn_worker(state: &State, session: &Session) -> Result<WorkerClient> {
    let _start_guard = session.start_gate.lock().await;
    let mut cancel = session.cancel_receiver();
    if session.is_closed() {
        bail!("session is closed");
    }
    state.log(&format!(
        "spawn_worker {} cwd={}",
        session.id,
        session.cwd.display()
    ));
    let _ = std::fs::create_dir_all(&state.runtime_dir);
    let _ = std::fs::remove_file(&session.socket_path);
    state.log("spawn_worker: killing stale tmux");
    kill_tmux(&state.tmux, &session.tmux_name).await;
    if session.is_closed() {
        bail!("session is closed");
    }
    state.log("spawn_worker: starting tmux");
    let cwd = session.cwd.to_string_lossy().to_string();
    let command = format!(
        "{} worker --socket {} --session-id {} --cwd {} --model {} --log {}",
        shell_quote(&state.exe.to_string_lossy()),
        shell_quote(&session.socket_path.to_string_lossy()),
        shell_quote(&session.id),
        shell_quote(&cwd),
        shell_quote(FLASH_WIRE_MODEL),
        shell_quote(&session.log_path.to_string_lossy()),
    );
    let status = tokio::select! {
        biased;
        _ = wait_for_cancel(&mut cancel) => {
            cleanup_failed_worker(state, session).await;
            bail!("session closed while starting worker");
        }
        result = Command::new(&state.tmux)
            .args([
                "new-session",
                "-d",
                "-s",
                &session.tmux_name,
                "-c",
                &cwd,
                &command,
            ])
            .stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null())
            .status() => result.context("run tmux new-session")?,
    };
    state.log(&format!("spawn_worker: tmux status {status}"));
    if !status.success() {
        cleanup_failed_worker(state, session).await;
        bail!("tmux new-session failed with {status}");
    }
    if session.is_closed() {
        cleanup_failed_worker(state, session).await;
        bail!("session is closed");
    }

    let deadline = Instant::now() + Duration::from_secs(20);
    let stream = loop {
        if session.is_closed() {
            cleanup_failed_worker(state, session).await;
            bail!("session is closed");
        }
        match tokio::net::UnixStream::connect(&session.socket_path).await {
            Ok(stream) => break stream,
            Err(error) => {
                if Instant::now() >= deadline {
                    cleanup_failed_worker(state, session).await;
                    bail!(
                        "worker socket {} did not appear: {error} (log: {})",
                        session.socket_path.display(),
                        session.log_path.display()
                    );
                }
                tokio::select! {
                    biased;
                    _ = wait_for_cancel(&mut cancel) => {
                        cleanup_failed_worker(state, session).await;
                        bail!("session closed while starting worker");
                    }
                    _ = sleep(Duration::from_millis(100)) => {}
                }
            }
        }
    };
    let (read_half, writer) = stream.into_split();
    let mut reader = BufReader::new(read_half);
    let mut line = String::new();
    let read = timeout_at(
        Instant::now() + crate::omv::WORKER_READY_TIMEOUT,
        reader.read_line(&mut line),
    );
    let bytes = tokio::select! {
        biased;
        _ = wait_for_cancel(&mut cancel) => {
            cleanup_failed_worker(state, session).await;
            bail!("session closed while starting worker");
        }
        result = read => match result {
            Err(_) => {
                cleanup_failed_worker(state, session).await;
                bail!(
                    "timed out waiting for OMV worker ready (log: {})",
                    session.log_path.display()
                );
            }
            Ok(Err(error)) => {
                cleanup_failed_worker(state, session).await;
                bail!("read OMV worker readiness: {error}");
            }
            Ok(Ok(bytes)) => bytes,
        },
    };
    if bytes == 0 {
        cleanup_failed_worker(state, session).await;
        bail!(
            "OMV worker exited before ready (log: {})",
            session.log_path.display()
        );
    }
    let message: Value = serde_json::from_str(line.trim()).unwrap_or(Value::Null);
    match message.get("type").and_then(Value::as_str) {
        Some("ready") => {
            if session.is_closed() {
                cleanup_failed_worker(state, session).await;
                bail!("session is closed");
            }
            Ok(WorkerClient { writer, reader })
        }
        Some("error") => {
            let detail = message
                .get("message")
                .and_then(Value::as_str)
                .unwrap_or("unknown error")
                .to_owned();
            cleanup_failed_worker(state, session).await;
            bail!("OMV worker failed: {detail}");
        }
        _ => {
            cleanup_failed_worker(state, session).await;
            bail!("unexpected OMV worker response: {}", line.trim());
        }
    }
}

async fn cleanup_failed_worker(state: &State, session: &Session) {
    kill_tmux(&state.tmux, &session.tmux_name).await;
    let _ = std::fs::remove_file(&session.socket_path);
}

async fn kill_tmux(tmux: &str, name: &str) {
    let _ = Command::new(tmux)
        .args(["kill-session", "-t", name])
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .status()
        .await;
}

async fn read_request(reader: &mut BufReader<TcpStream>) -> Result<Option<Request>> {
    let mut request_line = String::new();
    let bytes = reader.read_line(&mut request_line).await?;
    if bytes == 0 {
        return Ok(None);
    }
    let request_line = request_line.trim_end_matches(['\r', '\n']);
    let mut parts = request_line.split_whitespace();
    let method = parts.next().unwrap_or("").to_ascii_uppercase();
    let target = parts.next().unwrap_or("");
    if method.is_empty() || target.is_empty() {
        bail!("bad request line");
    }
    let path = target.split('?').next().unwrap_or("").to_owned();
    let mut headers = HashMap::new();
    loop {
        let mut line = String::new();
        let bytes = reader.read_line(&mut line).await?;
        if bytes == 0 {
            break;
        }
        let line = line.trim_end_matches(['\r', '\n']);
        if line.is_empty() {
            break;
        }
        if let Some((name, value)) = line.split_once(':') {
            headers.insert(name.trim().to_ascii_lowercase(), value.trim().to_owned());
        }
    }
    if headers
        .get("expect")
        .map(|value| value.eq_ignore_ascii_case("100-continue"))
        .unwrap_or(false)
    {
        let stream = reader.get_mut();
        stream.write_all(b"HTTP/1.1 100 Continue\r\n\r\n").await?;
        stream.flush().await?;
    }
    let chunked = headers
        .get("transfer-encoding")
        .map(|value| value.to_ascii_lowercase().contains("chunked"))
        .unwrap_or(false);
    let body = if chunked {
        read_chunked_body(reader).await?
    } else {
        let length = headers
            .get("content-length")
            .and_then(|value| value.parse::<usize>().ok())
            .unwrap_or(0);
        if length > MAX_BODY_BYTES {
            bail!("request body too large");
        }
        let mut buffer = vec![0u8; length];
        reader.read_exact(&mut buffer).await?;
        buffer
    };
    Ok(Some(Request {
        method,
        path,
        headers,
        body,
    }))
}

async fn read_chunked_body(reader: &mut BufReader<TcpStream>) -> Result<Vec<u8>> {
    let mut body = Vec::new();
    loop {
        let mut size_line = String::new();
        let bytes = reader.read_line(&mut size_line).await?;
        if bytes == 0 {
            bail!("unexpected EOF in chunked body");
        }
        let size_text = size_line
            .trim()
            .split(';')
            .next()
            .unwrap_or("")
            .trim();
        let size = usize::from_str_radix(size_text, 16)
            .with_context(|| format!("invalid chunk size {size_text:?}"))?;
        if size == 0 {
            loop {
                let mut trailer = String::new();
                let bytes = reader.read_line(&mut trailer).await?;
                if bytes == 0 || trailer.trim().is_empty() {
                    break;
                }
            }
            break;
        }
        if body.len().saturating_add(size) > MAX_BODY_BYTES {
            bail!("request body too large");
        }
        let mut chunk = vec![0u8; size];
        reader.read_exact(&mut chunk).await?;
        body.extend_from_slice(&chunk);
        let mut crlf = [0u8; 2];
        reader.read_exact(&mut crlf).await?;
    }
    Ok(body)
}

async fn write_json(stream: &mut TcpStream, status: u16, value: &Value) -> Result<()> {
    let body = serde_json::to_vec(value)?;
    let reason = status_reason(status);
    let head = format!(
        "HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
        body.len()
    );
    stream.write_all(head.as_bytes()).await?;
    stream.write_all(&body).await?;
    stream.flush().await?;
    let _ = stream.shutdown().await;
    Ok(())
}

async fn write_json_error(stream: &mut TcpStream, status: u16, message: &str) -> Result<()> {
    let payload = json!({
        "error": {
            "message": message,
            "type": if status >= 500 { "server_error" } else { "invalid_request_error" },
            "code": status
        }
    });
    write_json(stream, status, &payload).await
}

async fn write_sse(
    stream: &mut TcpStream,
    model: &str,
    id: &str,
    text: &str,
) -> Result<()> {
    let created = unix_now();
    stream
        .write_all(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-cache\r\nConnection: close\r\n\r\n",
        )
        .await?;
    let first = json!({
        "id": id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [{
            "index": 0,
            "delta": {"role": "assistant", "content": text},
            "finish_reason": null
        }]
    });
    let last = json!({
        "id": id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [{
            "index": 0,
            "delta": {},
            "finish_reason": "stop"
        }]
    });
    stream
        .write_all(format!("data: {}\n\n", serde_json::to_string(&first)?).as_bytes())
        .await?;
    stream
        .write_all(format!("data: {}\n\n", serde_json::to_string(&last)?).as_bytes())
        .await?;
    stream.write_all(b"data: [DONE]\n\n").await?;
    stream.flush().await?;
    let _ = stream.shutdown().await;
    Ok(())
}

fn status_reason(status: u16) -> &'static str {
    match status {
        200 => "OK",
        400 => "Bad Request",
        404 => "Not Found",
        409 => "Conflict",
        500 => "Internal Server Error",
        502 => "Bad Gateway",
        503 => "Service Unavailable",
        _ => "Error",
    }
}

fn proxy_runtime_dir() -> PathBuf {
    #[cfg(unix)]
    {
        PathBuf::from("/tmp/omv-flash-proxy")
    }
    #[cfg(not(unix))]
    {
        std::env::temp_dir().join("omv-flash-proxy")
    }
}

fn session_hash(session_id: &str) -> u64 {
    use std::collections::hash_map::DefaultHasher;
    use std::hash::{Hash, Hasher};
    let mut hasher = DefaultHasher::new();
    session_id.hash(&mut hasher);
    hasher.finish()
}

fn sanitize_session_id(session_id: &str) -> String {
    let mut result: String = session_id
        .chars()
        .map(|character| {
            if character.is_ascii_alphanumeric() || character == '-' || character == '_' {
                character
            } else {
                '_'
            }
        })
        .collect();
    if result.len() > 48 {
        result.truncate(48);
    }
    if result.is_empty() {
        result.push_str("session");
    }
    result
}

fn shell_quote(value: &str) -> String {
    format!("'{}'", value.replace('\'', "'\"'\"'"))
}

fn unix_now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_secs())
        .unwrap_or(0)
}

fn next_local_id() -> u64 {
    static COUNTER: AtomicU64 = AtomicU64::new(1);
    let count = COUNTER.fetch_add(1, Ordering::Relaxed);
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_nanos() as u64)
        .unwrap_or(0);
    now.wrapping_add(count)
}
