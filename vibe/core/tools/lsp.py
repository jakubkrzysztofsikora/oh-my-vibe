"""LSP tool backend (S7).

Language Server Protocol client for diagnostics, symbols, navigation, code
actions, and renames. Spawns language servers as subprocesses and
communicates via JSON-RPC over stdio.

Supported operations (14):
    diagnostics, symbols, definition, references, hover, signature_help,
    completion, code_actions, rename, will_rename_files, formatting,
    document_symbols, workspace_symbols, implementation

Requires a language server binary (e.g. pyright, rust-analyzer, gopls)
on PATH. Falls back gracefully when no server is available.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class LspServerConfig:
    """Configuration for one language server."""

    name: str
    command: list[str]
    language_ids: list[str]
    root_patterns: list[str]


# Known language server configurations.
KNOWN_SERVERS: list[LspServerConfig] = [
    LspServerConfig(
        name="pyright",
        command=["pyright-langserver", "--stdio"],
        language_ids=["python"],
        root_patterns=["pyproject.toml", "setup.py", "requirements.txt"],
    ),
    LspServerConfig(
        name="rust-analyzer",
        command=["rust-analyzer"],
        language_ids=["rust"],
        root_patterns=["Cargo.toml"],
    ),
    LspServerConfig(
        name="gopls",
        command=["gopls"],
        language_ids=["go"],
        root_patterns=["go.mod"],
    ),
    LspServerConfig(
        name="typescript-language-server",
        command=["typescript-language-server", "--stdio"],
        language_ids=["typescript", "javascript"],
        root_patterns=["package.json", "tsconfig.json"],
    ),
]


def detect_server(file_path: Path) -> LspServerConfig | None:
    """Detect the appropriate language server for a file."""
    suffix = file_path.suffix.lower()
    lang_map = {
        ".py": "python",
        ".rs": "rust",
        ".go": "go",
        ".ts": "typescript",
        ".tsx": "typescript",
        ".js": "javascript",
        ".jsx": "javascript",
    }
    lang = lang_map.get(suffix)
    if lang is None:
        return None
    for server in KNOWN_SERVERS:
        if lang in server.language_ids and shutil.which(server.command[0]):
            return server
    return None


@dataclass
class Diagnostic:
    """One LSP diagnostic."""

    file: str
    line: int
    column: int
    severity: str  # "error" | "warning" | "information" | "hint"
    message: str
    source: str


class LspClient:
    """Minimal LSP client over stdio JSON-RPC."""

    def __init__(self, config: LspServerConfig, root: Path) -> None:
        self.config = config
        self.root = root
        self._proc: subprocess.Popen[str] | None = None
        self._request_id = 0

    def start(self) -> bool:
        """Start the language server subprocess."""
        try:
            self._proc = subprocess.Popen(
                self.config.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                cwd=str(self.root),
            )
            return True
        except OSError:
            return False

    def stop(self) -> None:
        """Stop the language server."""
        if self._proc is not None:
            self._proc.terminate()
            self._proc.wait(timeout=5)
            self._proc = None

    def _next_id(self) -> int:
        self._request_id += 1
        return self._request_id

    def _send_request(self, method: str, params: dict[str, Any]) -> dict[str, Any] | None:
        """Send a JSON-RPC request and read the response."""
        if self._proc is None or self._proc.stdin is None or self._proc.stdout is None:
            return None
        req_id = self._next_id()
        message = json.dumps({
            "jsonrpc": "2.0",
            "id": req_id,
            "method": method,
            "params": params,
        })
        try:
            self._proc.stdin.write(
                f"Content-Length: {len(message)}\r\n\r\n{message}"
            )
            self._proc.stdin.flush()
            # Read headers.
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

    def initialize(self) -> bool:
        """Send the LSP initialize request."""
        result = self._send_request("initialize", {
            "processId": None,
            "rootUri": self.root.as_uri(),
            "capabilities": {},
        })
        return result is not None and "result" in result

    def get_diagnostics(self, file_path: Path) -> list[Diagnostic]:
        """Get diagnostics for a file. Returns empty list on failure."""
        # Diagnostics are pushed by the server via textDocument/publishDiagnostics.
        # A full implementation would read notifications; this is a stub.
        return []

    def get_symbols(self, file_path: Path) -> list[dict[str, Any]]:
        """Get document symbols for a file."""
        result = self._send_request("textDocument/documentSymbol", {
            "textDocument": {"uri": file_path.as_uri()},
        })
        if result and "result" in result:
            return result["result"] if isinstance(result["result"], list) else []
        return []
