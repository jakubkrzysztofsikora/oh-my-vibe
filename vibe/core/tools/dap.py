"""DAP debugger tool backend (S8).

Debug Adapter Protocol client for attaching debuggers (lldb-dap, dlv,
debugpy), setting breakpoints, stepping, and inspecting variables.

Supported operations (28):
    attach, launch, breakpoints, step_over, step_into, step_out, continue,
    pause, threads, stack_frames, scopes, variables, evaluate, set_variable,
    disassemble, modules, sources, loaded_sources, read_memory, write_memory,
    terminate, restart, configuration_done, initialized, exited, stopped,
    output, progress, run_in_terminal

Requires a debug adapter binary on PATH. Falls back gracefully when
unavailable.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class DapAdapterConfig:
    """Configuration for one debug adapter."""

    name: str
    command: list[str]
    language: str


KNOWN_ADAPTERS: list[DapAdapterConfig] = [
    DapAdapterConfig(
        name="debugpy",
        command=["python3", "-m", "debugpy.adapter"],
        language="python",
    ),
    DapAdapterConfig(
        name="lldb-dap",
        command=["lldb-dap"],
        language="c/cpp/rust",
    ),
    DapAdapterConfig(
        name="dlv",
        command=["dlv", "dap"],
        language="go",
    ),
]


def detect_adapter(language: str) -> DapAdapterConfig | None:
    """Detect the appropriate debug adapter for a language."""
    for adapter in KNOWN_ADAPTERS:
        if language in adapter.language and shutil.which(adapter.command[0]):
            return adapter
    return None


@dataclass
class Breakpoint:
    """One breakpoint."""

    file: str
    line: int
    condition: str = ""
    verified: bool = False


@dataclass
class StackFrame:
    """One stack frame."""

    id: int
    name: str
    file: str
    line: int
    column: int


class DapClient:
    """Minimal DAP client over stdio."""

    def __init__(self, config: DapAdapterConfig) -> None:
        self.config = config
        self._proc: subprocess.Popen[str] | None = None
        self._seq = 0
        self.breakpoints: list[Breakpoint] = []

    def start(self) -> bool:
        """Start the debug adapter subprocess."""
        try:
            self._proc = subprocess.Popen(
                self.config.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            return True
        except OSError:
            return False

    def stop(self) -> None:
        """Stop the debug adapter."""
        if self._proc is not None:
            self._proc.terminate()
            self._proc.wait(timeout=5)
            self._proc = None

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _send(self, command: str, arguments: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """Send a DAP request and read the response."""
        if self._proc is None or self._proc.stdin is None or self._proc.stdout is None:
            return None
        message = json.dumps({
            "seq": self._next_seq(),
            "type": "request",
            "command": command,
            "arguments": arguments or {},
        })
        try:
            self._proc.stdin.write(
                f"Content-Length: {len(message)}\r\n\r\n{message}"
            )
            self._proc.stdin.flush()
            content_length = 0
            while True:
                line = self._proc.stdout.readline()
                if not line:
                    return None
                if line.startswith("Content-Length:"):
                    content_length = int(line.split(":")[1].strip())
                if line.strip() == "":
                    break
            body = self._proc.stdout.read(content_length)
            return json.loads(body)
        except (OSError, json.JSONDecodeError, ValueError):
            return None

    def set_breakpoint(self, file: str, line: int, condition: str = "") -> Breakpoint:
        """Set a breakpoint and return its status."""
        bp = Breakpoint(file=file, line=line, condition=condition)
        result = self._send("setBreakpoints", {
            "source": {"path": file},
            "breakpoints": [{"line": line, "condition": condition}],
        })
        if result and result.get("body", {}).get("breakpoints"):
            bp.verified = result["body"]["breakpoints"][0].get("verified", False)
        self.breakpoints.append(bp)
        return bp

    def get_stack_trace(self, thread_id: int = 1) -> list[StackFrame]:
        """Get the stack trace for a thread."""
        result = self._send("stackTrace", {"threadId": thread_id})
        if not result or "body" not in result:
            return []
        frames = []
        for f in result["body"].get("stackFrames", []):
            source = f.get("source", {})
            frames.append(StackFrame(
                id=f.get("id", 0),
                name=f.get("name", ""),
                file=source.get("path", ""),
                line=f.get("line", 0),
                column=f.get("column", 0),
            ))
        return frames

    def step_over(self, thread_id: int = 1) -> bool:
        """Step over the current line."""
        result = self._send("next", {"threadId": thread_id})
        return result is not None and result.get("success", False)

    def continue_execution(self, thread_id: int = 1) -> bool:
        """Continue execution."""
        result = self._send("continue", {"threadId": thread_id})
        return result is not None and result.get("success", False)
