"""Setting-gated security tools (S22).

Provides ``security_scan`` (native security review of changed files),
``generate_image`` (image generation via configured provider), and GitHub
tool helpers. All tools are gated behind ``security_tools_enabled`` config.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass
class SecurityFinding:
    """One security finding from a scan."""

    severity: str  # "critical" | "high" | "medium" | "low" | "info"
    title: str
    file: str
    line: int
    description: str
    suggestion: str


# Patterns that flag potential security issues in source code.
_SECURITY_PATTERNS: list[tuple[str, str, str, str]] = [
    (
        "critical",
        "Hardcoded secret",
        r"(?i)(api[_-]?key|secret|password|token)\s*[=:]\s*['\"][^'\"]{8,}['\"]",
        "Move the secret to an environment variable or secret manager.",
    ),
    (
        "high",
        "SQL injection risk",
        r"(?i)(execute|query)\s*\(\s*[\"'].*%s.*[\"']\s*%",
        "Use parameterized queries instead of string formatting.",
    ),
    (
        "high",
        "Command injection risk",
        r"(?i)(os\.system|subprocess\..*shell\s*=\s*True|eval\(|exec\()",
        "Avoid shell=True and eval/exec with user-controlled input.",
    ),
    (
        "medium",
        "Weak crypto",
        r"(?i)(md5|sha1|des|rc4)\b",
        "Use SHA-256 or stronger algorithms.",
    ),
    (
        "medium",
        "Path traversal risk",
        r"(?i)\.\./\.\.|\.\.[/\\]",
        "Validate and sanitize file paths against directory traversal.",
    ),
    (
        "low",
        "Debug code left in",
        r"(?i)(print\(|console\.log|debugger;|breakpoint\()",
        "Remove debug statements before shipping.",
    ),
]


def security_scan(paths: list[Path]) -> list[SecurityFinding]:
    """Scan the given files for common security anti-patterns."""
    findings: list[SecurityFinding] = []
    for path in paths:
        if not path.is_file():
            continue
        try:
            text = path.read_text(errors="replace")
        except OSError:
            continue
        for line_no, line in enumerate(text.splitlines(), start=1):
            for severity, title, pattern, suggestion in _SECURITY_PATTERNS:
                if re.search(pattern, line):
                    findings.append(
                        SecurityFinding(
                            severity=severity,
                            title=title,
                            file=str(path),
                            line=line_no,
                            description=line.strip()[:200],
                            suggestion=suggestion,
                        )
                    )
    return findings


def format_findings(findings: list[SecurityFinding]) -> str:
    """Format findings as a readable report."""
    if not findings:
        return "No security issues found."
    lines = [f"Security scan: {len(findings)} finding(s)\n"]
    for f in findings:
        lines.append(
            f"  [{f.severity.upper()}] {f.title}\n"
            f"    {f.file}:{f.line}\n"
            f"    {f.description}\n"
            f"    Fix: {f.suggestion}\n"
        )
    return "\n".join(lines)


def generate_image(prompt: str, output_path: Path) -> str:
    """Generate an image via the configured provider. Returns status message."""
    # Image generation requires a configured provider (Gemini/GPT/xAI).
    # This is a stub that reports the limitation until a provider is wired.
    return (
        f"Image generation not yet configured. "
        f"Prompt: {prompt[:100]!r} -> {output_path}"
    )
