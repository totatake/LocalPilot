"""Path security checks and command safety warning analysis."""

from __future__ import annotations

import re
from pathlib import Path


class PathSecurityError(ValueError):
    """Raised when a path escapes the target project directory or targets forbidden locations."""


_COMMAND_WARNING_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f|\brm\s+-[a-zA-Z]*f[a-zA-Z]*r|\brm\s+-r\b"), "Recursive delete (rm -r / rm -rf)"),
    (re.compile(r"\bsudo\b"), "Privilege escalation (sudo)"),
    (re.compile(r"\.\./|\.\.\\"), "References parent directory (../)"),
    (re.compile(r"\bgit\s+reset\s+--hard\b"), "Destructive Git reset (--hard)"),
    (re.compile(r"\bgit\s+clean\s+-[a-zA-Z]*f"), "Destructive Git clean (-f)"),
    (re.compile(r"\bgit\s+push\b"), "Remote Git push"),
    (re.compile(r"\bcurl\b.*\|\s*(sh|bash)|\bwget\b.*\|\s*(sh|bash)"), "Piping remote download to shell"),
    (re.compile(r"\bchmod\s+777\b|\bchown\b"), "Permission/ownership modification"),
    (re.compile(r"\bmkfs\b|\bdd\s+if=|\bshutdown\b|\breboot\b"), "System-level destructive command"),
]


def resolve_safe_path(
    target_root: Path,
    rel_path: str,
    *,
    allow_missing: bool = False,
    forbid_git_dir: bool = True,
) -> Path:
    """Resolve a path strictly within target_root, preventing traversal and symlink escapes."""
    if not isinstance(rel_path, str) or not rel_path.strip():
        raise PathSecurityError("Path must be a non-empty string.")
    if "\x00" in rel_path:
        raise PathSecurityError("Path contains null byte.")

    root = target_root.resolve(strict=False)
    candidate_raw = Path(rel_path)

    # Check lexical candidate before resolution
    joined = candidate_raw if candidate_raw.is_absolute() else (root / candidate_raw)

    # Walk each existing component beneath root to detect symlink escapes early
    # Only walk when candidate is lexically relative to root after normpath-like join.
    if not candidate_raw.is_absolute():
        cursor = root
        for part in candidate_raw.parts:
            if part in ("", "."):
                continue
            if part == "..":
                cursor = cursor.parent
                if not cursor.is_relative_to(root):
                    raise PathSecurityError(f"Path '{rel_path}' escapes target project directory.")
                continue
            cursor = cursor / part
            if cursor.is_symlink():
                symlink_target = cursor.resolve(strict=False)
                if not symlink_target.is_relative_to(root):
                    raise PathSecurityError(
                        f"Symlink '{rel_path}' points outside target project directory."
                    )

    resolved = joined.resolve(strict=False)
    if not resolved.is_relative_to(root):
        raise PathSecurityError(f"Path '{rel_path}' escapes target project directory.")

    rel = resolved.relative_to(root)
    if forbid_git_dir and rel.parts and rel.parts[0] == ".git":
        raise PathSecurityError(f"Access to '.git' directory is forbidden: '{rel_path}'.")

    if not allow_missing and not resolved.exists():
        raise FileNotFoundError(f"Path does not exist: '{rel_path}'.")

    return resolved


def relative_posix(target_root: Path, resolved_path: Path) -> str:
    """Format a resolved path inside target_root as a POSIX relative path."""
    root = target_root.resolve(strict=False)
    rel = resolved_path.resolve(strict=False).relative_to(root)
    text = rel.as_posix()
    return text if text else "."


def analyze_command_warnings(command: str, target_root: Path) -> list[str]:
    """Inspect a shell command and return human-readable warning strings for approval UI."""
    warnings: list[str] = []
    for pattern, label in _COMMAND_WARNING_PATTERNS:
        if pattern.search(command):
            warnings.append(label)

    # Flag explicit absolute paths outside the target project directory (excluding benign /dev/null)
    root_str = str(target_root.resolve(strict=False))
    for match in re.finditer(r"(?:^|[\s'\"=])(/[a-zA-Z0-9._/\-]+)", command):
        abs_token = match.group(1)
        if abs_token in ("/dev/null", "/dev/stdout", "/dev/stderr"):
            continue
        if abs_token.startswith(root_str):
            continue
        if abs_token.startswith(("/etc/", "/root/", "/usr/", "/bin/", "/sbin/", "/var/", "/home/", "/tmp/")):
            msg = f"References path outside project: {abs_token}"
            if msg not in warnings:
                warnings.append(msg)

    return warnings
