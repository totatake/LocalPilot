"""Read-only filesystem tools: list_files, grep_search (rg + Python fallback), read_file."""

from __future__ import annotations

import asyncio
import fnmatch
import os
import re
import shutil
from pathlib import Path

import pathspec

from app.security import PathSecurityError, relative_posix, resolve_safe_path

DEFAULT_IGNORE_PATTERNS = [
    ".git/",
    "__pycache__/",
    "node_modules/",
    ".venv/",
    "venv/",
    ".pytest_cache/",
    ".mypy_cache/",
    ".ruff_cache/",
    "*.pyc",
    "*.pyo",
]

MAX_GREP_FILE_BYTES = 2 * 1024 * 1024
MAX_READ_LINES_PER_CALL = 500


def _load_ignore_spec(target_root: Path) -> pathspec.PathSpec:
    patterns = list(DEFAULT_IGNORE_PATTERNS)
    gitignore = target_root / ".gitignore"
    if gitignore.is_file():
        try:
            for line in gitignore.read_text(encoding="utf-8", errors="replace").splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith("#"):
                    patterns.append(line)
        except OSError:
            pass
    return pathspec.PathSpec.from_lines("gitignore", patterns)


def _is_ignored(spec: pathspec.PathSpec, rel_posix_path: str, is_dir: bool) -> bool:
    candidate = f"{rel_posix_path}/" if is_dir and not rel_posix_path.endswith("/") else rel_posix_path
    return spec.match_file(candidate) or spec.match_file(rel_posix_path)


def list_files(
    target_root: Path,
    path: str = ".",
    max_depth: int = 4,
    limit: int = 200,
) -> str:
    """List project files and directories excluding .gitignore entries."""
    try:
        base = resolve_safe_path(target_root, path or ".", allow_missing=False, forbid_git_dir=True)
    except (PathSecurityError, FileNotFoundError) as exc:
        return f"Error: {exc}"

    if not base.is_dir():
        return f"Error: '{path}' is not a directory."

    root = target_root.resolve()
    spec = _load_ignore_spec(root)
    max_depth = max(1, min(int(max_depth), 10))
    limit = max(1, min(int(limit), 10000))

    entries: list[str] = []
    truncated = False

    def walk(current: Path, depth: int) -> None:
        nonlocal truncated
        if depth > max_depth or truncated:
            return
        try:
            children = sorted(current.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError:
            return

        for child in children:
            if child.name == ".git":
                continue
            rel = relative_posix(root, child)
            is_dir = child.is_dir() and not child.is_symlink()
            if _is_ignored(spec, rel, is_dir):
                continue
            if len(entries) >= limit:
                truncated = True
                return
            entries.append(f"{rel}/" if is_dir else rel)
            if is_dir and depth < max_depth:
                walk(child, depth + 1)

    walk(base, 1)

    if not entries:
        return "No files found."
    header = f"Files under '{relative_posix(root, base)}' ({len(entries)} entries"
    if truncated:
        header += f", truncated at limit={limit}"
    header += "):"
    return header + "\n" + "\n".join(entries)


def _grep_python_fallback(
    root: Path,
    search_target: Path,
    pattern: str,
    glob: str | None,
    case_sensitive: bool,
    max_results: int,
) -> str:
    flags = 0 if case_sensitive else re.IGNORECASE
    try:
        regex = re.compile(pattern, flags)
    except re.error as exc:
        return f"Error: Invalid regex pattern '{pattern}': {exc}"

    spec = _load_ignore_spec(root)
    matches: list[str] = []

    def check_file(file_path: Path) -> None:
        if len(matches) >= max_results:
            return
        rel = relative_posix(root, file_path)
        if _is_ignored(spec, rel, False):
            return
        if glob and not (fnmatch.fnmatch(file_path.name, glob) or fnmatch.fnmatch(rel, glob)):
            return
        try:
            if file_path.stat().st_size > MAX_GREP_FILE_BYTES:
                return
            raw = file_path.read_bytes()
        except OSError:
            return
        if b"\x00" in raw:
            return
        text = raw.decode("utf-8", errors="replace")
        for lineno, line in enumerate(text.splitlines(), start=1):
            if regex.search(line):
                matches.append(f"{rel}:{lineno}:{line}")
                if len(matches) >= max_results:
                    return

    if search_target.is_file():
        check_file(search_target)
    else:
        for dirpath, dirnames, filenames in os.walk(search_target):
            current_dir = Path(dirpath)
            dirnames[:] = sorted(
                d
                for d in dirnames
                if d != ".git"
                and not _is_ignored(spec, relative_posix(root, current_dir / d), True)
            )
            for fname in sorted(filenames):
                check_file(current_dir / fname)
                if len(matches) >= max_results:
                    break
            if len(matches) >= max_results:
                break

    if not matches:
        return "No matches found."
    suffix = f"\n... (truncated at {max_results} matches)" if len(matches) >= max_results else ""
    return "\n".join(matches) + suffix


async def grep_search(
    target_root: Path,
    pattern: str,
    path: str = ".",
    glob: str | None = None,
    case_sensitive: bool = True,
    max_results: int = 100,
    force_python_fallback: bool = False,
) -> str:
    """Search keyword/regex using ripgrep (rg) if available, else Python fallback."""
    if not pattern:
        return "Error: 'pattern' must be a non-empty string."
    try:
        search_target = resolve_safe_path(
            target_root, path or ".", allow_missing=False, forbid_git_dir=True
        )
    except (PathSecurityError, FileNotFoundError) as exc:
        return f"Error: {exc}"

    root = target_root.resolve()
    max_results = max(1, min(int(max_results), 5000))

    rg_bin = None if force_python_fallback else shutil.which("rg")
    if rg_bin:
        cmd = [
            rg_bin,
            "--line-number",
            "--no-heading",
            "--color=never",
            "--with-filename",
            "--max-count",
            "50",
            "--glob",
            "!.git",
        ]
        if not case_sensitive:
            cmd.append("--ignore-case")
        if glob:
            cmd.extend(["--glob", glob])
        cmd.extend(["--", pattern, relative_posix(root, search_target)])

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(root),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        rc = proc.returncode or 0
        if rc == 1:
            return "No matches found."
        if rc == 2:
            err_text = stderr.decode("utf-8", errors="replace").strip()
            return f"Error: Invalid search pattern or arguments: {err_text}"
        out_lines = stdout.decode("utf-8", errors="replace").splitlines()
        if not out_lines:
            return "No matches found."
        truncated = len(out_lines) > max_results
        sliced = out_lines[:max_results]
        result = "\n".join(sliced)
        if truncated:
            result += f"\n... (truncated at {max_results} matches)"
        return result

    return _grep_python_fallback(root, search_target, pattern, glob, case_sensitive, max_results)


def read_file(
    target_root: Path,
    path: str,
    start_line: int = 1,
    end_line: int = 200,
    max_lines: int = MAX_READ_LINES_PER_CALL,
) -> str:
    """Read 1-based inclusive line slice from a text file."""
    try:
        file_path = resolve_safe_path(target_root, path, allow_missing=False, forbid_git_dir=True)
    except (PathSecurityError, FileNotFoundError) as exc:
        return f"Error: {exc}"

    if file_path.is_dir():
        return f"Error: '{path}' is a directory, not a file."

    try:
        raw = file_path.read_bytes()
    except OSError as exc:
        return f"Error reading '{path}': {exc}"

    if b"\x00" in raw[:8192]:
        return f"Error: '{path}' appears to be a binary file and cannot be read as text."

    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines()
    total_lines = len(lines)

    start = max(1, int(start_line))
    end = max(start, int(end_line))
    capped = False
    if end - start + 1 > max_lines:
        end = start + max_lines - 1
        capped = True

    rel = relative_posix(target_root, file_path)
    if total_lines == 0:
        return f"{rel} (empty file, 0 lines)"
    if start > total_lines:
        return f"Error: start_line {start} exceeds total line count ({total_lines}) in '{rel}'."

    actual_end = min(end, total_lines)
    numbered = [f"{lineno:4d} | {lines[lineno - 1]}" for lineno in range(start, actual_end + 1)]
    header = f"{rel} (lines {start}-{actual_end} of {total_lines}"
    if capped and actual_end < total_lines:
        header += f", capped at {max_lines} lines per read"
    header += "):"
    return header + "\n" + "\n".join(numbered)
