"""Integration tests for the OMV Flash proxy session lifecycle and history."""

from __future__ import annotations

from collections.abc import Callable
import json
import os
from pathlib import Path
import select
import shutil
import signal
import subprocess
import threading
import time
from typing import Any
import urllib.error
import urllib.request
import uuid

import pytest

CARGO_DIR = Path(__file__).resolve().parents[1]
FAKE_APP_SERVER = Path(__file__).with_name("fake_app_server.py")
HTTP_OK = 200
TWO_WORKERS = 2


def proxy_binary() -> str:
    configured = os.environ.get("OMV_FLASH_PROXY_BIN")
    if configured:
        return configured
    for profile in ("release", "debug"):
        candidate = CARGO_DIR / "target" / profile / "omv-flash-proxy"
        if candidate.exists():
            return str(candidate)
    pytest.skip("build services/omv-flash-proxy before running integration tests")


def tmux_sessions() -> list[str]:
    if shutil.which("tmux") is None:
        pytest.skip("tmux is required for proxy lifecycle tests")
    proc = subprocess.run(
        ["tmux", "list-sessions", "-F", "#{session_name}"],
        text=True,
        capture_output=True,
    )
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def wait_until(
    predicate: Callable[[], bool], timeout: float = 5.0, interval: float = 0.05
) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class ProxyHarness:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.prefix = f"omvtest-{uuid.uuid4().hex[:10]}"
        self.processes: list[subprocess.Popen[bytes]] = []
        self.fake_logs: list[Path] = []
        self.tmux_prefix = f"omv-flash-{self.prefix}"

    def start(
        self, name: str, env_extra: dict[str, str] | None = None
    ) -> tuple[subprocess.Popen[bytes], str, Path]:
        log_path = self.tmp_path / f"{name}.fake.log"
        env = os.environ.copy()
        env.update(
            {
                "OMV_FLASH_APP_SERVER_BIN": str(FAKE_APP_SERVER),
                "FAKE_LOG": str(log_path),
            }
        )
        if env_extra:
            env.update(env_extra)
        proc = subprocess.Popen(
            [proxy_binary(), "serve", "--watch-stdin"],
            cwd=self.tmp_path,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.processes.append(proc)
        self.fake_logs.append(log_path)
        stdout = proc.stdout
        if stdout is None:
            proc.kill()
            pytest.fail("proxy stdout pipe was not created")
        base = None
        buffer = b""
        deadline = time.time() + 10
        while time.time() < deadline and base is None:
            remaining = max(0.0, deadline - time.time())
            readable, _, _ = select.select([stdout], [], [], remaining)
            if not readable:
                break
            chunk = os.read(stdout.fileno(), 4096)
            if not chunk:
                break
            buffer += chunk
            while b"\n" in buffer:
                raw_line, buffer = buffer.split(b"\n", 1)
                line = raw_line.decode(errors="replace").strip()
                if line.startswith("OMV_FLASH_PROXY_URL="):
                    url = line.split("=", 1)[1]
                    base = url[: -len("/v1")] if url.endswith("/v1") else url
                    break
        if base is None:
            stderr = ""
            if proc.poll() is not None and proc.stderr is not None:
                stderr = proc.stderr.read().decode(errors="replace")
            proc.kill()
            pytest.fail(f"proxy did not print a listen URL: {stderr}")
        return proc, base, log_path

    def stop_process(self, proc: subprocess.Popen[bytes]) -> None:
        if proc.poll() is None:
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except Exception:
                pass
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass

    def cleanup(self) -> None:
        for proc in self.processes:
            self.stop_process(proc)
        for session in tmux_sessions():
            if session.startswith(self.tmux_prefix):
                subprocess.run(["tmux", "kill-session", "-t", session], capture_output=True)
        for log_path in self.fake_logs:
            for event in read_events(log_path):
                pid = event.get("pid")
                if pid and pid != os.getpid() and pid_alive(pid):
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except OSError:
                        pass


def read_events(log_path: Path | str) -> list[dict[str, Any]]:
    if not os.path.exists(log_path):
        return []
    events = []
    with open(log_path) as handle:
        for line in handle:
            line = line.strip()
            if line:
                try:
                    events.append(json.loads(line))
                except Exception:
                    pass
    return events


def http(
    base: str,
    method: str,
    path: str,
    body: Any = None,
    headers: dict[str, str] | None = None,
    timeout: float = 5,
) -> tuple[int, bytes]:
    data = None
    request_headers = {"content-type": "application/json"}
    if headers:
        request_headers.update(headers)
    if body is not None:
        data = json.dumps(body).encode()
    request = urllib.request.Request(
        base + path, data=data, headers=request_headers, method=method
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def register(base: str, session_id: str, cwd: Path | str) -> None:
    status, _ = http(
        base,
        "POST",
        "/_omv/register",
        {"session_id": session_id, "cwd": str(cwd)},
    )
    assert status == HTTP_OK


def chat(
    base: str, session_id: str, messages: list[dict[str, Any]], timeout: float = 10
) -> tuple[int | None, Any]:
    try:
        status, raw = http(
            base,
            "POST",
            "/v1/chat/completions",
            {
                "model": "mistral-5-flash",
                "messages": messages,
                "stream": False,
            },
            headers={"x-session-id": session_id},
            timeout=timeout,
        )
    except Exception as error:
        return None, f"{type(error).__name__}: {error}"
    try:
        parsed = json.loads(raw)
    except Exception:
        parsed = raw.decode(errors="replace")
    return status, parsed


def message_content(parsed: dict[str, Any]) -> str:
    return parsed["choices"][0]["message"]["content"]


def tmux_name_for(session_id: str) -> str:
    return f"omv-flash-{session_id}"


def start_slow_chat(
    base: str, session_id: str, text: str, result: dict[str, Any], timeout: float = 10
) -> threading.Thread:
    def run() -> None:
        status, parsed = chat(
            base, session_id, [{"role": "user", "content": text}], timeout=timeout
        )
        result["status"], result["parsed"] = status, parsed

    thread = threading.Thread(target=run)
    thread.start()
    return thread


def test_basic_chat_and_close_cleanup(tmp_path: Path) -> None:
    harness = ProxyHarness(tmp_path)
    session_id = f"{harness.prefix}-basic"
    try:
        proc, base, log_path = harness.start("basic")
        register(base, session_id, tmp_path)
        status, parsed = chat(base, session_id, [{"role": "user", "content": "hello"}])
        assert status == HTTP_OK and message_content(parsed) == "reply:hello"

        status, parsed = chat(
            base,
            session_id,
            [
                {"role": "user", "content": "hello"},
                {"role": "assistant", "content": "reply:hello"},
                {"role": "user", "content": "second"},
            ],
        )
        assert status == HTTP_OK and message_content(parsed) == "reply:second"
        turns = [event for event in read_events(log_path) if event.get("event") == "turn"]
        assert [event["text"] for event in turns] == ["hello", "second"]

        starts = [
            event for event in read_events(log_path) if event.get("event") == "session_start"
        ]
        assert starts
        agent_config = starts[0]["agentConfig"]
        assert agent_config["cwd"] == str(tmp_path)
        assert agent_config.get("trustWorkspace") is True
        assert "disabledTools" not in agent_config

        status, _ = http(base, "POST", "/_omv/close", {"session_id": session_id})
        assert status == HTTP_OK
        assert wait_until(
            lambda: tmux_name_for(session_id) not in tmux_sessions(), timeout=3
        )
        fake_pids = [
            event["pid"] for event in read_events(log_path) if event.get("event") == "start"
        ]
        assert fake_pids and wait_until(lambda: not pid_alive(fake_pids[0]), timeout=3)
        assert proc.poll() is None, "closing a session must not stop the proxy listener"
    finally:
        harness.cleanup()


def test_close_while_turn_in_flight_cancels_prompt(tmp_path: Path) -> None:
    harness = ProxyHarness(tmp_path)
    session_id = f"{harness.prefix}-inflight"
    result: dict[str, Any] = {}
    try:
        proc, base, log_path = harness.start("inflight", {"FAKE_TURN_DELAY": "5"})
        register(base, session_id, tmp_path)
        thread = start_slow_chat(base, session_id, "slow", result)
        assert wait_until(
            lambda: any(
                event.get("event") == "turn" and event.get("text") == "slow"
                for event in read_events(log_path)
            ),
            timeout=5,
        )
        start_events = [
            event for event in read_events(log_path) if event.get("event") == "start"
        ]
        fake_pid = start_events[0]["pid"]

        started = time.time()
        try:
            status, _ = http(
                base,
                "POST",
                "/_omv/close",
                {"session_id": session_id},
                timeout=1.5,
            )
        except Exception as error:
            pytest.fail(f"close blocked on the in-flight turn: {type(error).__name__}: {error}")
        elapsed = time.time() - started
        assert status == HTTP_OK and elapsed < 1.0, f"close took {elapsed:.3f}s"

        assert wait_until(
            lambda: tmux_name_for(session_id) not in tmux_sessions(), timeout=2
        )
        thread.join(timeout=3)
        assert not thread.is_alive(), "in-flight chat did not return after close"
        assert result.get("status") != HTTP_OK, result
        assert wait_until(lambda: not pid_alive(fake_pid), timeout=3)
        assert proc.poll() is None
    finally:
        harness.cleanup()


def test_stdin_eof_while_turn_in_flight_cancels_prompt(tmp_path: Path) -> None:
    harness = ProxyHarness(tmp_path)
    session_id = f"{harness.prefix}-eof-inflight"
    result: dict[str, Any] = {}
    try:
        proc, base, log_path = harness.start("eof-inflight", {"FAKE_TURN_DELAY": "5"})
        register(base, session_id, tmp_path)
        thread = start_slow_chat(base, session_id, "slow-eof", result)
        assert wait_until(
            lambda: any(
                event.get("event") == "turn" and event.get("text") == "slow-eof"
                for event in read_events(log_path)
            ),
            timeout=5,
        )
        if proc.stdin is None:
            pytest.fail("proxy stdin pipe was not created")
        proc.stdin.close()
        assert wait_until(lambda: proc.poll() is not None, timeout=2)
        assert wait_until(
            lambda: tmux_name_for(session_id) not in tmux_sessions(), timeout=2
        )
        thread.join(timeout=3)
        assert not thread.is_alive()
        assert result.get("status") != HTTP_OK, result
    finally:
        harness.cleanup()


def test_close_during_startup_cancels_worker_creation(tmp_path: Path) -> None:
    harness = ProxyHarness(tmp_path)
    session_id = f"{harness.prefix}-startup"
    result: dict[str, Any] = {}
    try:
        proc, base, log_path = harness.start("startup", {"FAKE_INIT_DELAY": "2"})
        register(base, session_id, tmp_path)
        thread = start_slow_chat(base, session_id, "early", result, timeout=8)
        assert wait_until(
            lambda: any(
                event.get("event") == "start" for event in read_events(log_path)
            ),
            timeout=5,
        )
        status, _ = http(
            base,
            "POST",
            "/_omv/close",
            {"session_id": session_id},
            timeout=2,
        )
        assert status == HTTP_OK
        thread.join(timeout=5)
        assert not thread.is_alive(), "chat did not return after close during startup"
        assert result.get("status") != HTTP_OK, result
        assert wait_until(
            lambda: tmux_name_for(session_id) not in tmux_sessions(), timeout=2
        )
        # Wait past the fake initialization delay: close must not allow a late
        # worker insertion or resurrect the session.
        time.sleep(0.3)
        assert tmux_name_for(session_id) not in tmux_sessions()
        start_events = [
            event for event in read_events(log_path) if event.get("event") == "start"
        ]
        if start_events:
            assert wait_until(lambda: not pid_alive(start_events[0]["pid"]), timeout=3)
        assert proc.poll() is None
    finally:
        harness.cleanup()


def test_worker_respawn_resynchronizes_history(tmp_path: Path) -> None:
    harness = ProxyHarness(tmp_path)
    session_id = f"{harness.prefix}-respawn"
    try:
        _, base, log_path = harness.start("respawn")
        register(base, session_id, tmp_path)
        status, parsed = chat(base, session_id, [{"role": "user", "content": "alpha"}])
        assert status == HTTP_OK and message_content(parsed) == "reply:alpha"

        subprocess.run(
            ["tmux", "kill-session", "-t", tmux_name_for(session_id)],
            check=True,
            capture_output=True,
        )
        assert wait_until(
            lambda: tmux_name_for(session_id) not in tmux_sessions(), timeout=2
        )

        history = [
            {"role": "user", "content": "alpha"},
            {"role": "assistant", "content": "reply:alpha"},
            {"role": "user", "content": "beta"},
        ]
        status, parsed = chat(base, session_id, history, timeout=10)
        if status != HTTP_OK:
            status, parsed = chat(base, session_id, history, timeout=10)
        assert status == HTTP_OK, parsed
        reply = message_content(parsed)
        assert "alpha" in reply and "reply:alpha" in reply and "beta" in reply, reply
        start_events = [
            event for event in read_events(log_path) if event.get("event") == "start"
        ]
        assert len(start_events) == TWO_WORKERS, start_events
        second_pid = start_events[1]["pid"]
        second_turns = [
            event
            for event in read_events(log_path)
            if event.get("event") == "turn" and event.get("pid") == second_pid
        ]
        assert len(second_turns) == 1, second_turns
        prompt = second_turns[0]["text"]
        assert "alpha" in prompt and "reply:alpha" in prompt and "beta" in prompt
    finally:
        harness.cleanup()


def test_compacted_history_resets_worker_and_preserves_context(tmp_path: Path) -> None:
    harness = ProxyHarness(tmp_path)
    session_id = f"{harness.prefix}-compact"
    try:
        _, base, log_path = harness.start("compact")
        register(base, session_id, tmp_path)
        status, _ = chat(base, session_id, [{"role": "user", "content": "alpha"}])
        assert status == HTTP_OK
        status, _ = chat(
            base,
            session_id,
            [
                {"role": "user", "content": "alpha"},
                {"role": "assistant", "content": "reply:alpha"},
                {"role": "user", "content": "beta"},
            ],
        )
        assert status == HTTP_OK

        status, parsed = chat(
            base,
            session_id,
            [
                {"role": "user", "content": "Summary of alpha and beta"},
                {"role": "user", "content": "gamma"},
            ],
        )
        assert status == HTTP_OK, parsed
        reply = message_content(parsed)
        assert "Summary of alpha and beta" in reply and "gamma" in reply, reply
        start_events = [
            event for event in read_events(log_path) if event.get("event") == "start"
        ]
        assert len(start_events) == TWO_WORKERS, start_events
        turns = [
            event
            for event in read_events(log_path)
            if event.get("event") == "turn" and event.get("pid") == start_events[1]["pid"]
        ]
        assert len(turns) == 1
        assert "Summary of alpha and beta" in turns[0]["text"] and "gamma" in turns[0]["text"]
    finally:
        harness.cleanup()


def test_changed_history_same_count_is_not_served_from_cache(tmp_path: Path) -> None:
    harness = ProxyHarness(tmp_path)
    session_id = f"{harness.prefix}-changed"
    try:
        _, base, log_path = harness.start("changed")
        register(base, session_id, tmp_path)
        status, _ = chat(base, session_id, [{"role": "user", "content": "alpha"}])
        assert status == HTTP_OK
        status, parsed = chat(
            base,
            session_id,
            [
                {"role": "user", "content": "alpha"},
                {"role": "assistant", "content": "reply:alpha"},
                {"role": "user", "content": "beta"},
            ],
        )
        assert status == HTTP_OK and message_content(parsed) == "reply:beta"

        status, parsed = chat(
            base,
            session_id,
            [
                {"role": "user", "content": "alpha edited"},
                {"role": "user", "content": "beta"},
            ],
        )
        assert status == HTTP_OK, parsed
        reply = message_content(parsed)
        assert "alpha edited" in reply and "beta" in reply, reply
        start_events = [
            event for event in read_events(log_path) if event.get("event") == "start"
        ]
        assert len(start_events) == TWO_WORKERS, start_events
        turns = [
            event
            for event in read_events(log_path)
            if event.get("event") == "turn" and event.get("pid") == start_events[1]["pid"]
        ]
        assert len(turns) == 1
        assert "alpha edited" in turns[0]["text"] and "beta" in turns[0]["text"]
    finally:
        harness.cleanup()
