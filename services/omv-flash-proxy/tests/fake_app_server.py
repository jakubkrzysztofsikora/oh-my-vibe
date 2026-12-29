#!/usr/bin/env python3
"""Fake OMV app-server used by the proxy integration tests.

Speaks the newline-delimited JSON-RPC protocol expected by the Rust worker.
Delays use select() on stdin so a killed worker is noticed immediately.
"""

from __future__ import annotations

import json
import os
import select
import sys
import time
from typing import Any

LOG_PATH = os.environ.get("FAKE_LOG")


def log_event(event: dict[str, Any]) -> None:
    if not LOG_PATH:
        return
    with open(LOG_PATH, "a") as handle:
        handle.write(json.dumps(event) + "\n")


def write_message(message: dict[str, Any]) -> None:
    try:
        sys.stdout.write(json.dumps(message) + "\n")
        sys.stdout.flush()
    except BrokenPipeError:
        os._exit(0)


def sleep_or_eof(seconds: float) -> bool:
    """Sleep while watching stdin for EOF from a dying worker."""
    if seconds <= 0:
        return False
    deadline = time.time() + seconds
    fd = sys.stdin.fileno()
    while time.time() < deadline:
        readable, _, _ = select.select([fd], [], [], min(0.05, deadline - time.time()))
        if readable:
            data = os.read(fd, 1)
            if not data:
                return True
    return False


def main() -> None:
    log_event(
        {
            "event": "start",
            "pid": os.getpid(),
            "cwd": os.getcwd(),
            "argv": sys.argv,
        }
    )
    model_name = os.environ.get("FAKE_MODEL_NAME", "mistral-5-0-flash")
    model_alias = os.environ.get("FAKE_MODEL_ALIAS", "mistral-5-flash")
    pinned = os.environ.get("FAKE_PINNED", "1") != "0"
    turn_delay = float(os.environ.get("FAKE_TURN_DELAY", os.environ.get("FAKE_DELAY", "0")))
    init_delay = float(os.environ.get("FAKE_INIT_DELAY", "0"))
    turn_counter = 0

    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            message = json.loads(raw)
        except Exception:
            continue
        method = message.get("method")
        msg_id = message.get("id")
        params = message.get("params") or {}

        if method == "initialize":
            if sleep_or_eof(init_delay):
                return
            write_message(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "userAgent": "fake-omv",
                        "serverInfo": {"name": "fake", "version": "0"},
                    },
                }
            )
        elif method == "initialized":
            pass
        elif method == "session/start":
            log_event(
                {
                    "event": "session_start",
                    "pid": os.getpid(),
                    "cwd": params.get("agentConfig", {}).get("cwd"),
                    "agentConfig": params.get("agentConfig", {}),
                    "model": params.get("model"),
                }
            )
            write_message(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {"state": {"session": {"id": "fake-session"}}},
                }
            )
        elif method == "session/ready/wait":
            write_message({"jsonrpc": "2.0", "id": msg_id, "result": {}})
        elif method == "config/read":
            write_message(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "config": {
                            "activeModel": {
                                "name": model_name,
                                "alias": model_alias,
                                "displayName": model_name,
                            },
                            "activeModelPinned": pinned,
                        }
                    },
                }
            )
        elif method == "turn/start":
            turn_counter += 1
            turn_id = f"turn-{turn_counter}"
            try:
                text = params["message"][0]["text"]
            except Exception:
                text = ""
            log_event(
                {
                    "event": "turn",
                    "pid": os.getpid(),
                    "turn": turn_id,
                    "text": text,
                }
            )
            write_message(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {"turn": {"id": turn_id}},
                }
            )
            if sleep_or_eof(turn_delay):
                return
            reply = f"reply:{text}"
            entry_id = f"entry-{turn_id}"
            write_message(
                {
                    "jsonrpc": "2.0",
                    "method": "history/entryAdded",
                    "params": {
                        "entry": {
                            "id": entry_id,
                            "turnId": turn_id,
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "text", "text": reply}],
                        }
                    },
                }
            )
            write_message(
                {
                    "jsonrpc": "2.0",
                    "method": "turn/completed",
                    "params": {
                        "turn": {
                            "id": turn_id,
                            "status": "completed",
                            "finalAnswer": reply,
                        }
                    },
                }
            )
        elif method == "session/stop":
            write_message({"jsonrpc": "2.0", "id": msg_id, "result": {}})
        elif method == "shutdown":
            break
        elif msg_id is not None:
            write_message({"jsonrpc": "2.0", "id": msg_id, "result": {}})


if __name__ == "__main__":
    main()
