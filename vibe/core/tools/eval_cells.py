"""Persistent eval cells with tool re-entry (S14).

Eval cells are persistent Python/JS kernels that can call back into agent
tools over a loopback bridge. Each cell maintains state across invocations
within a session.

This module provides the cell manager and a restricted execution sandbox.
Tool re-entry is stubbed until the loopback bridge is wired into the app
server.

Security: Python execution uses a restricted namespace that blocks dangerous
builtins (file I/O, imports, dynamic evaluation, etc.). This is a foundation
module — do not wire it as a tool until the sandbox is hardened and reviewed.
"""

from __future__ import annotations

import io
import contextlib
import traceback
from dataclasses import dataclass, field
from typing import Any

# Builtins that are explicitly blocked in the eval cell sandbox.
_BLOCKED_BUILTINS = frozenset({
    "__import__", "open", "eval", "exec", "compile", "input",
    "breakpoint", "help", "exit", "quit", "memoryview", "globals",
    "locals", "vars", "dir", "getattr", "setattr", "delattr",
    "__builtins__", "reload", "sys", "os",
})


def _make_restricted_namespace() -> dict[str, Any]:
    """Create a restricted namespace for eval cell execution.

    Only safe builtins are available. Dangerous operations (file I/O,
    imports, dynamic code evaluation, reflection) are blocked.
    """
    import builtins

    safe_builtins = {
        name: getattr(builtins, name)
        for name in dir(builtins)
        if not name.startswith("_") and name not in _BLOCKED_BUILTINS
    }
    namespace: dict[str, Any] = {"__builtins__": safe_builtins}
    return namespace


@dataclass
class EvalCell:
    """One persistent eval cell with its own restricted namespace."""

    id: str
    language: str  # "python" | "javascript"
    namespace: dict[str, Any] = field(default_factory=_make_restricted_namespace)
    history: list[str] = field(default_factory=list)


class EvalCellManager:
    """Manages persistent eval cells for a session."""

    def __init__(self) -> None:
        self._cells: dict[str, EvalCell] = {}

    def get_or_create(self, cell_id: str, language: str = "python") -> EvalCell:
        if cell_id not in self._cells:
            self._cells[cell_id] = EvalCell(id=cell_id, language=language)
        return self._cells[cell_id]

    def execute(self, cell_id: str, code: str, language: str = "python") -> str:
        """Execute code in a persistent cell. Returns the output or error."""
        cell = self.get_or_create(cell_id, language)
        cell.history.append(code)
        if language == "python":
            return self._exec_python(cell, code)
        return f"Language '{language}' not yet supported. Use python."

    def _exec_python(self, cell: EvalCell, code: str) -> str:
        """Execute Python code in the cell's restricted namespace.

        The namespace uses a curated set of safe builtins. Dangerous
        operations (file I/O, imports, dynamic evaluation, reflection)
        are blocked at the builtins level.
        """
        stdout = io.StringIO()
        try:
            with contextlib.redirect_stdout(stdout):
                try:
                    result = eval(code, cell.namespace)  # noqa: S307 - restricted namespace
                    if result is not None:
                        print(repr(result))
                except SyntaxError:
                    exec(code, cell.namespace)  # noqa: S102 - restricted namespace
        except Exception:
            return f"Error:\n{traceback.format_exc(limit=3)}"
        output = stdout.getvalue()
        return output if output else "(no output)"

    def list_cells(self) -> list[str]:
        return list(self._cells.keys())

    def reset(self, cell_id: str) -> bool:
        if cell_id in self._cells:
            del self._cells[cell_id]
            return True
        return False
