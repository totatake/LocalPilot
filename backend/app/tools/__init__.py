"""Tools package: OpenAI tool definitions and mode-filtered access."""

from __future__ import annotations

from typing import Any, Literal

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": (
                "List files and directories inside the target project, excluding .gitignore entries "
                "and standard build/cache directories (.git, node_modules, .venv, __pycache__)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Relative directory path within the project (default: '.').",
                        "default": ".",
                    },
                    "max_depth": {
                        "type": "integer",
                        "description": "Maximum traversal depth (default: 4).",
                        "default": 4,
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maximum number of entries to return (default: 200).",
                        "default": 200,
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "grep_search",
            "description": (
                "Search for a keyword or regular expression across files in the target project. "
                "Uses ripgrep (rg) if available, otherwise falls back to Python regex search."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {
                        "type": "string",
                        "description": "Keyword or regex pattern to search for.",
                    },
                    "path": {
                        "type": "string",
                        "description": "Relative file or directory to search (default: '.').",
                        "default": ".",
                    },
                    "glob": {
                        "type": "string",
                        "description": "Optional filename glob filter (e.g. '*.py', '*.ts').",
                    },
                    "case_sensitive": {
                        "type": "boolean",
                        "description": "Whether search is case sensitive (default: true).",
                        "default": True,
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum number of matching lines to return (default: 100).",
                        "default": 100,
                    },
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": (
                "Read a specific line range from a text file in the target project with 1-based line numbers."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Relative path to the file.",
                    },
                    "start_line": {
                        "type": "integer",
                        "description": "1-based inclusive start line number (default: 1).",
                        "default": 1,
                    },
                    "end_line": {
                        "type": "integer",
                        "description": "1-based inclusive end line number (default: 200, max 500 lines per call).",
                        "default": 200,
                    },
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_plan",
            "description": (
                "Create or update the session's implementation_plan.md (Markdown). "
                "Include goal/approach, target files, and a checklist of tasks (- [ ] / - [x])."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "content": {
                        "type": "string",
                        "description": "Full Markdown content of implementation_plan.md.",
                    }
                },
                "required": ["content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_file",
            "description": (
                "EXECUTE MODE ONLY. Modify an existing file via exact Search & Replace (old_str -> new_str), "
                "or create a new file when create_if_missing is true. Always requires user approval and "
                "creates an automatic Git checkpoint before applying."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Relative path to the target file.",
                    },
                    "old_str": {
                        "type": "string",
                        "description": "Exact existing snippet to replace (must match uniquely). Leave empty when creating a new file.",
                        "default": "",
                    },
                    "new_str": {
                        "type": "string",
                        "description": "Replacement text (or full content for a new file).",
                    },
                    "create_if_missing": {
                        "type": "boolean",
                        "description": "Set true to create a new file if it does not exist (default: false).",
                        "default": False,
                    },
                },
                "required": ["path", "new_str"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": (
                "EXECUTE MODE ONLY. Run a shell command inside the target project directory. "
                "Always requires user approval. Long output is trimmed to the last N lines for LLM context."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "Shell command to execute.",
                    },
                    "workdir": {
                        "type": "string",
                        "description": "Relative working directory inside target project (default: '.').",
                        "default": ".",
                    },
                    "timeout_sec": {
                        "type": "number",
                        "description": "Optional timeout in seconds.",
                    },
                    "background": {
                        "type": "boolean",
                        "description": "Set true for long-running dev servers (e.g. Vite/FastAPI preview) so the server stays running in background.",
                        "default": False,
                    },
                },
                "required": ["command"],
            },
        },
    },
]

PLAN_MODE_TOOL_NAMES = frozenset({"list_files", "grep_search", "read_file", "update_plan"})
EXECUTE_MODE_TOOL_NAMES = frozenset(
    {"list_files", "grep_search", "read_file", "update_plan", "edit_file", "run_command"}
)


def get_tools_for_mode(mode: Literal["plan", "execute"]) -> list[dict[str, Any]]:
    allowed = PLAN_MODE_TOOL_NAMES if mode == "plan" else EXECUTE_MODE_TOOL_NAMES
    return [t for t in TOOL_DEFINITIONS if t["function"]["name"] in allowed]
