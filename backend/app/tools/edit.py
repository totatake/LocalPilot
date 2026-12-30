"""Search & Replace file editing tool with pre-validation and unified diff preview."""

from __future__ import annotations

import difflib
from dataclasses import dataclass
from pathlib import Path

from app.security import PathSecurityError, relative_posix, resolve_safe_path


@dataclass
class EditProposal:
    rel_path: str
    abs_path: Path
    old_str: str
    new_str: str
    create_if_missing: bool
    is_new_file: bool
    diff: str
    additions: int
    deletions: int


def _find_occurrence_lines(content: str, needle: str) -> list[int]:
    lines: list[int] = []
    start = 0
    while True:
        idx = content.find(needle, start)
        if idx == -1:
            break
        line_no = content.count("\n", 0, idx) + 1
        lines.append(line_no)
        start = idx + max(1, len(needle))
    return lines


def _build_diff(rel_path: str, old_content: str, new_content: str, is_new_file: bool) -> tuple[str, int, int]:
    from_file = "/dev/null" if is_new_file else f"a/{rel_path}"
    to_file = f"b/{rel_path}"
    old_lines = old_content.splitlines(keepends=True) if not is_new_file else []
    new_lines = new_content.splitlines(keepends=True)
    diff_lines = list(
        difflib.unified_diff(old_lines, new_lines, fromfile=from_file, tofile=to_file, lineterm="\n")
    )
    rendered = "".join(
        line if line.endswith("\n") else f"{line}\n\\ No newline at end of file\n"
        for line in diff_lines
    )
    adds = 0
    dels = 0
    for line in rendered.splitlines():
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            adds += 1
        elif line.startswith("-"):
            dels += 1
    return rendered, adds, dels


def prepare_edit(
    target_root: Path,
    path: str,
    old_str: str = "",
    new_str: str = "",
    create_if_missing: bool = False,
) -> tuple[EditProposal | None, str | None]:
    """Validate an edit request and build its diff preview without modifying disk.

    Returns (proposal, None) when ready for user approval, or (None, corrective_message)
    so the LLM can fix mismatches or invalid paths without crashing the session.
    """
    try:
        abs_path = resolve_safe_path(target_root, path, allow_missing=True, forbid_git_dir=True)
    except PathSecurityError as exc:
        return None, f"Edit rejected (security): {exc}"

    rel_path = relative_posix(target_root, abs_path)

    if abs_path.exists() and abs_path.is_dir():
        return None, f"Error: '{rel_path}' is a directory, not a file. Specify a file path."

    if not abs_path.exists():
        if not create_if_missing:
            return (
                None,
                f"Error: File '{rel_path}' does not exist. Verify the path using list_files, "
                "or set create_if_missing=true to create a new file.",
            )
        if old_str:
            return (
                None,
                f"Error: File '{rel_path}' does not exist, so old_str must be empty when creating a new file.",
            )
        diff, adds, dels = _build_diff(rel_path, "", new_str, is_new_file=True)
        return (
            EditProposal(
                rel_path=rel_path,
                abs_path=abs_path,
                old_str="",
                new_str=new_str,
                create_if_missing=True,
                is_new_file=True,
                diff=diff,
                additions=adds,
                deletions=dels,
            ),
            None,
        )

    # Existing file
    try:
        raw = abs_path.read_bytes()
    except OSError as exc:
        return None, f"Error reading '{rel_path}': {exc}"

    if b"\x00" in raw[:8192]:
        return None, f"Error: '{rel_path}' appears to be a binary file and cannot be edited as text."

    if not old_str:
        return (
            None,
            f"Error: '{rel_path}' already exists. Provide a non-empty exact old_str snippet "
            "to replace (use read_file first to inspect the exact lines).",
        )

    current_content = raw.decode("utf-8", errors="replace")
    occurrence_lines = _find_occurrence_lines(current_content, old_str)

    if len(occurrence_lines) == 0:
        total_lines = len(current_content.splitlines())
        return (
            None,
            f"Error: old_str was NOT found in '{rel_path}' ({total_lines} lines). "
            "Call read_file to inspect the exact text (including indentation and line endings) "
            "and retry edit_file with a matching old_str.",
        )

    if len(occurrence_lines) > 1:
        line_list = ", ".join(str(ln) for ln in occurrence_lines[:10])
        return (
            None,
            f"Error: old_str matched {len(occurrence_lines)} locations in '{rel_path}' "
            f"(lines: {line_list}). Provide more surrounding context lines in old_str "
            "so it matches exactly one unique location, then retry edit_file.",
        )

    updated_content = current_content.replace(old_str, new_str, 1)
    if updated_content == current_content:
        return (
            None,
            f"Error: No changes would be made to '{rel_path}' because old_str and new_str are identical.",
        )

    diff, adds, dels = _build_diff(rel_path, current_content, updated_content, is_new_file=False)
    return (
        EditProposal(
            rel_path=rel_path,
            abs_path=abs_path,
            old_str=old_str,
            new_str=new_str,
            create_if_missing=create_if_missing,
            is_new_file=False,
            diff=diff,
            additions=adds,
            deletions=dels,
        ),
        None,
    )


def apply_edit(target_root: Path, proposal: EditProposal) -> tuple[bool, str]:
    """Re-verify safety and uniqueness, then write the approved edit to disk."""
    try:
        abs_path = resolve_safe_path(
            target_root, proposal.rel_path, allow_missing=True, forbid_git_dir=True
        )
    except PathSecurityError as exc:
        return False, f"Edit failed (security): {exc}"

    if proposal.is_new_file:
        if abs_path.exists():
            return (
                False,
                f"Edit conflict: '{proposal.rel_path}' was created before approval. "
                "Re-read the file and retry edit_file.",
            )
        abs_path.parent.mkdir(parents=True, exist_ok=True)
        abs_path.write_text(proposal.new_str, encoding="utf-8")
        return True, f"Created new file '{proposal.rel_path}' (+{proposal.additions} lines)."

    if not abs_path.exists() or abs_path.is_dir():
        return (
            False,
            f"Edit conflict: '{proposal.rel_path}' no longer exists as a regular file. Retry after checking files.",
        )

    current_content = abs_path.read_text(encoding="utf-8", errors="replace")
    occurrence_lines = _find_occurrence_lines(current_content, proposal.old_str)
    if len(occurrence_lines) != 1:
        return (
            False,
            f"Edit conflict: '{proposal.rel_path}' changed before approval "
            f"(old_str matched {len(occurrence_lines)} times). Call read_file and retry edit_file.",
        )

    updated_content = current_content.replace(proposal.old_str, proposal.new_str, 1)
    abs_path.write_text(updated_content, encoding="utf-8")
    return (
        True,
        f"Edited '{proposal.rel_path}' (+{proposal.additions} / -{proposal.deletions} lines).",
    )
