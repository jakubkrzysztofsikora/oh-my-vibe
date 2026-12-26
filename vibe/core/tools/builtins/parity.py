"""omp-parity tools: LSP, DAP, security scan, eval cells, web search chain,
internal URL schemes and hashline edits (S7, S8, S14, S16, S21, S22, S25).

Only the wire schemas live here so ``ToolManager`` discovers them like any
other builtin; the work runs from ``vibe.app_server._provided_tools`` when the
Unified Harness asks for a call.
"""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from vibe.core.tools.base import BaseTool, BaseToolConfig, BaseToolState, ToolPermission

# --------------------------------------------------------------------- LSP


class LspArgs(BaseModel):
    action: Literal["diagnostics", "symbols"] = Field(
        description="diagnostics: problems the server reports for a file; "
        "symbols: document symbols"
    )
    path: str = Field(description="File to inspect, relative to the workspace")


class LspResult(BaseModel):
    action: str
    server: str | None = None
    diagnostics: list[dict[str, Any]] = Field(default_factory=list)
    symbols: list[dict[str, Any]] = Field(default_factory=list)
    message: str = ""


class LspConfig(BaseToolConfig):
    permission: ToolPermission = ToolPermission.ALWAYS


class LspState(BaseToolState):
    pass


class Lsp(BaseTool[LspArgs, LspResult, LspConfig, LspState]):
    description = (
        "Language Server Protocol lookups: diagnostics for a file and document "
        "symbols. Starts pyright, rust-analyzer, gopls or "
        "typescript-language-server for the file's language when it is on PATH."
    )


def run_lsp(args: LspArgs, *, cwd: Path) -> LspResult:
    """Ask the file's language server for diagnostics or symbols."""
    from vibe.core.tools.lsp import LspClient, detect_server

    file_path = Path(args.path).expanduser()
    if not file_path.is_absolute():
        file_path = cwd / file_path
    server = detect_server(file_path)
    if server is None:
        return LspResult(
            action=args.action,
            message=(
                f"No language server available for {file_path.name}; "
                "install one of the known servers (pyright, rust-analyzer, "
                "gopls, typescript-language-server)"
            ),
        )
    client = LspClient(server, root=cwd)
    if not client.start():
        return LspResult(
            action=args.action,
            server=server.name,
            message=f"Could not start {server.name}",
        )
    try:
        if not client.initialize():
            return LspResult(
                action=args.action,
                server=server.name,
                message=f"{server.name} did not answer initialize",
            )
        if args.action == "symbols":
            symbols = client.get_symbols(file_path)
            return LspResult(
                action="symbols",
                server=server.name,
                symbols=symbols,
                message=f"{len(symbols)} symbol(s) from {server.name}",
            )
        diagnostics = [asdict(d) for d in client.get_diagnostics(file_path)]
        return LspResult(
            action="diagnostics",
            server=server.name,
            diagnostics=diagnostics,
            message=f"{len(diagnostics)} diagnostic(s) from {server.name}",
        )
    finally:
        client.stop()


# --------------------------------------------------------------------- DAP


class DapArgs(BaseModel):
    action: Literal["breakpoint", "stack", "step_over", "continue"] = Field(
        description="breakpoint: set one on file:line; stack: read the thread's "
        "stack trace; step_over / continue: advance execution"
    )
    language: str = Field(
        default="python",
        description="Language of the program: python, c/cpp/rust, go",
    )
    file: str | None = Field(default=None, description="File for a breakpoint")
    line: int | None = Field(default=None, description="Line for a breakpoint")
    condition: str = Field(default="", description="Breakpoint condition")
    thread_id: int = Field(default=1, description="Thread to inspect or advance")


class DapResult(BaseModel):
    action: str
    adapter: str | None = None
    verified: bool | None = None
    frames: list[dict[str, Any]] = Field(default_factory=list)
    ok: bool = False
    message: str = ""


class DapConfig(BaseToolConfig):
    permission: ToolPermission = ToolPermission.ASK


class DapState(BaseToolState):
    pass


class Dap(BaseTool[DapArgs, DapResult, DapConfig, DapState]):
    description = (
        "Debug Adapter Protocol commands: set a breakpoint, read a stack "
        "trace, step over or continue. Starts debugpy, lldb-dap or dlv for "
        "the language when it is on PATH."
    )


def run_dap(args: DapArgs, *, cwd: Path) -> DapResult:
    """Run one Debug Adapter Protocol command against the language's adapter."""
    from vibe.core.tools.dap import DapClient, detect_adapter

    adapter = detect_adapter(args.language)
    if adapter is None:
        return DapResult(
            action=args.action,
            message=(
                f"No debug adapter available for {args.language}; "
                "install debugpy, lldb-dap or dlv"
            ),
        )
    client = DapClient(adapter)
    if not client.start():
        return DapResult(
            action=args.action,
            adapter=adapter.name,
            message=f"Could not start {adapter.name}",
        )
    try:
        if args.action == "breakpoint":
            if args.file is None or args.line is None:
                raise ValueError("file and line are required for a breakpoint")
            file_path = Path(args.file).expanduser()
            if not file_path.is_absolute():
                file_path = cwd / file_path
            bp = client.set_breakpoint(
                str(file_path), args.line, condition=args.condition
            )
            return DapResult(
                action="breakpoint",
                adapter=adapter.name,
                verified=bp.verified,
                ok=bp.verified,
                message=f"breakpoint at {file_path}:{args.line}",
            )
        if args.action == "stack":
            frames = [asdict(f) for f in client.get_stack_trace(args.thread_id)]
            return DapResult(
                action="stack",
                adapter=adapter.name,
                frames=frames,
                ok=bool(frames),
                message=f"{len(frames)} frame(s) on thread {args.thread_id}",
            )
        if args.action == "step_over":
            ok = client.step_over(args.thread_id)
            return DapResult(
                action="step_over",
                adapter=adapter.name,
                ok=ok,
                message="stepped over" if ok else "step over failed",
            )
        ok = client.continue_execution(args.thread_id)
        return DapResult(
            action="continue",
            adapter=adapter.name,
            ok=ok,
            message="continued" if ok else "continue failed",
        )
    finally:
        client.stop()


# ----------------------------------------------------------- security scan


class SecurityScanArgs(BaseModel):
    paths: list[str] = Field(
        default_factory=list,
        description="Files or folders to scan; empty scans the workspace",
    )


class SecurityScanResult(BaseModel):
    findings: list[dict[str, Any]] = Field(default_factory=list)
    count: int = 0
    report: str = ""


class SecurityScanConfig(BaseToolConfig):
    permission: ToolPermission = ToolPermission.ALWAYS


class SecurityScanState(BaseToolState):
    pass


class SecurityScan(BaseTool[SecurityScanArgs, SecurityScanResult, SecurityScanConfig, SecurityScanState]):
    description = (
        "Pattern-based security review of files: hardcoded secrets, unsafe "
        "eval, shell injection, SQL built by string formatting, leftover "
        "debug code. Reports severity and a fix per finding."
    )


_SCAN_SUFFIXES = frozenset({
    ".py", ".rs", ".go", ".ts", ".tsx", ".js", ".jsx", ".java", ".c", ".h",
    ".cpp", ".hpp", ".rb", ".sh", ".sql", ".toml", ".yaml", ".yml", ".json",
})
_SCAN_FILE_CAP = 2000


def _scan_files(cwd: Path, paths: list[str]) -> list[Path]:
    targets: list[Path] = []
    roots = [Path(p).expanduser() for p in paths] or [cwd]
    for root in roots:
        if not root.is_absolute():
            root = cwd / root
        if root.is_file():
            targets.append(root)
            continue
        if root.is_dir():
            for path in sorted(root.rglob("*")):
                if path.suffix.lower() in _SCAN_SUFFIXES and path.is_file():
                    targets.append(path)
                    if len(targets) >= _SCAN_FILE_CAP:
                        return targets
    return targets


def run_security_scan(args: SecurityScanArgs, *, cwd: Path) -> SecurityScanResult:
    """Scan the named paths (or the workspace) for common anti-patterns."""
    from vibe.core.tools.security import format_findings, security_scan

    findings = security_scan(_scan_files(cwd, args.paths))
    return SecurityScanResult(
        findings=[asdict(f) for f in findings],
        count=len(findings),
        report=format_findings(findings),
    )


# --------------------------------------------------------------- eval cell


class EvalCellArgs(BaseModel):
    action: Literal["execute", "list", "reset"] = Field(
        default="execute",
        description="execute: run code in a persistent kernel; list: cell ids; "
        "reset: forget a cell's state",
    )
    cell_id: str = Field(default="default", description="Which kernel to use")
    language: str = Field(default="python", description="Kernel language")
    code: str | None = Field(default=None, description="Code for execute")


class EvalCellResult(BaseModel):
    action: str
    output: str = ""
    cells: list[str] = Field(default_factory=list)
    message: str = ""


class EvalCellConfig(BaseToolConfig):
    permission: ToolPermission = ToolPermission.ASK


class EvalCellState(BaseToolState):
    pass


class EvalCell(BaseTool[EvalCellArgs, EvalCellResult, EvalCellConfig, EvalCellState]):
    description = (
        "Persistent Python kernels: execute code in a named cell and its "
        "namespace survives between calls; list cells; reset one."
    )


def run_eval_cell(args: EvalCellArgs, *, cells: Any) -> EvalCellResult:
    """Run one eval-cell action against the session's cell manager."""
    if args.action == "execute":
        if not args.code:
            raise ValueError("code is required to execute a cell")
        output = cells.execute(args.cell_id, args.code, args.language)
        return EvalCellResult(action="execute", output=output)
    if args.action == "list":
        return EvalCellResult(action="list", cells=cells.list_cells())
    existed = cells.reset(args.cell_id)
    return EvalCellResult(
        action="reset",
        message=(
            f"reset cell {args.cell_id}" if existed else f"no cell {args.cell_id}"
        ),
    )


# -------------------------------------------------------- web search chain


class WebSearchChainArgs(BaseModel):
    action: Literal["search", "vuln", "kev"] = Field(
        default="search",
        description="search: provider chain; vuln: OSV lookup; kev: CISA KEV",
    )
    query: str = Field(description="Query, package name or KEV keyword")
    ecosystem: str = Field(default="pypi", description="Ecosystem for vuln")


class WebSearchChainResult(BaseModel):
    action: str
    results: list[dict[str, Any]] = Field(default_factory=list)
    count: int = 0
    message: str = ""


class WebSearchChainConfig(BaseToolConfig):
    permission: ToolPermission = ToolPermission.ASK


class WebSearchChainState(BaseToolState):
    pass


class WebSearchChain(BaseTool[WebSearchChainArgs, WebSearchChainResult, WebSearchChainConfig, WebSearchChainState]):
    description = (
        "Multi-provider web search chain plus vulnerability lookups: search "
        "the web, query OSV for a package's vulnerabilities, or search CISA's "
        "Known Exploited Vulnerabilities catalogue."
    )


def run_web_search_chain(args: WebSearchChainArgs) -> WebSearchChainResult:
    """Run one web-search-chain action."""
    from vibe.core.tools import web_search_chain as chain

    if args.action == "search":
        results = [asdict(r) for r in chain.web_search(args.query)]
        message = f"{len(results)} result(s)"
    elif args.action == "vuln":
        results = [
            asdict(v) for v in chain.lookup_vuln(args.query, args.ecosystem)
        ]
        message = f"{len(results)} vulnerability entry(ies)"
    else:
        results = [asdict(v) for v in chain.lookup_kev(args.query)]
        message = f"{len(results)} KEV entry(ies)"
    return WebSearchChainResult(
        action=args.action, results=results, count=len(results), message=message
    )


# ------------------------------------------------------------ URL schemes


class UrlSchemeArgs(BaseModel):
    path: str = Field(
        description="Internal URL such as pr://123, issue://45, agent://<id>, "
        "conflict://1"
    )


class UrlSchemeResult(BaseModel):
    path: str
    content: str | None = None
    message: str = ""


class UrlSchemeConfig(BaseToolConfig):
    permission: ToolPermission = ToolPermission.ALWAYS


class UrlSchemeState(BaseToolState):
    pass


class UrlScheme(BaseTool[UrlSchemeArgs, UrlSchemeResult, UrlSchemeConfig, UrlSchemeState]):
    description = (
        "Resolve an internal URL — pr://, issue://, agent://, conflict:// — to "
        "readable text, the way a file path reads a file."
    )


def run_url_scheme(args: UrlSchemeArgs, *, cwd: Path) -> UrlSchemeResult:
    """Resolve an internal URL scheme; returns content or a reason it cannot."""
    from vibe.core.tools.url_schemes import is_internal_scheme, resolve_internal_scheme

    if not is_internal_scheme(args.path):
        return UrlSchemeResult(
            path=args.path, message="not an internal URL scheme; read it as a file"
        )
    content = resolve_internal_scheme(args.path)
    if content is None:
        return UrlSchemeResult(
            path=args.path, message=f"could not resolve {args.path}"
        )
    return UrlSchemeResult(path=args.path, content=content)


# --------------------------------------------------------------- hashline


class HashlineEditArg(BaseModel):
    anchor_hash: str = Field(description="The 8-char hash shown by a read")
    new_content: str = Field(description="Replacement text; empty deletes the line")


class HashlineArgs(BaseModel):
    action: Literal["read", "edit"] = Field(
        description="read: list lines with their hash anchors; edit: replace "
        "lines by anchor hash, all or nothing"
    )
    path: str = Field(description="File to read or edit")
    edits: list[HashlineEditArg] = Field(
        default_factory=list, description="Edits for the edit action"
    )


class HashlineResult(BaseModel):
    action: str
    success: bool = False
    message: str = ""
    applied: int = 0
    rejected: int = 0
    anchors: list[str] = Field(default_factory=list)


class HashlineConfig(BaseToolConfig):
    permission: ToolPermission = ToolPermission.ASK


class HashlineState(BaseToolState):
    pass


class Hashline(BaseTool[HashlineArgs, HashlineResult, HashlineConfig, HashlineState]):
    description = (
        "Content-hash anchored file edits: read a file as hash:line:text "
        "anchors, then replace lines by anchor hash. A stale anchor rejects "
        "the whole edit before anything is written."
    )


def run_hashline(args: HashlineArgs, *, cwd: Path) -> HashlineResult:
    """Read a file's hash anchors or apply hash-anchored edits."""
    from vibe.core.tools.hashline import (
        HashlineEdit,
        format_hashline_read,
        hashline_edit,
        hashline_read,
    )

    file_path = Path(args.path).expanduser()
    if not file_path.is_absolute():
        file_path = cwd / file_path
    if args.action == "read":
        anchors = hashline_read(file_path)
        if not anchors:
            return HashlineResult(
                action="read", message=f"{file_path} is empty or missing"
            )
        return HashlineResult(
            action="read",
            success=True,
            anchors=[format_hashline_read(anchors)],
            message=f"{len(anchors)} line(s)",
        )
    result = hashline_edit(
        file_path,
        [
            HashlineEdit(anchor_hash=e.anchor_hash, new_content=e.new_content)
            for e in args.edits
        ],
    )
    return HashlineResult(
        action="edit",
        success=result.success,
        message=result.message,
        applied=result.applied,
        rejected=result.rejected,
    )


PARITY_TOOL_NAMES = (
    "lsp",
    "dap",
    "security_scan",
    "eval_cell",
    "web_search_chain",
    "url_scheme",
    "hashline",
)
