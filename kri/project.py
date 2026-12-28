"""Project awareness — git context, file freshness, task todos.

Three things the agent can see about the project beyond the files
themselves:

  1. `git_context(root)` — branch, working-tree state, recent commits.
     Returns None when git isn't available or the folder isn't a repo.
  2. `FileTracker` — remembers (path → mtime) for reads and writes so
     the agent can be warned when a file it read has changed on disk.
  3. `Todo` list, persisted at `.kri/todos.json` — the agent's running
     plan for a multi-step task.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path


# --- Git context ---------------------------------------------------------

def _run_git(args: list[str], cwd: Path, timeout: float = 5.0) -> tuple[int, str]:
    try:
        r = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        return r.returncode, (r.stdout or "")
    except (subprocess.TimeoutExpired, OSError):
        return 1, ""


def git_context(root: Path) -> str | None:
    """Return a compact git status string, or None if not in a repo."""
    if not shutil.which("git"):
        return None
    rc, out = _run_git(["rev-parse", "--is-inside-work-tree"], root)
    if rc != 0 or out.strip() != "true":
        return None

    lines: list[str] = []

    # Branch — try rev-parse, fall back to symbolic-ref for empty repos.
    rc, out = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], root)
    branch = out.strip() if rc == 0 else ""
    if not branch or branch == "HEAD":
        rc, out = _run_git(["symbolic-ref", "--short", "HEAD"], root)
        if rc == 0:
            branch = out.strip()
    if not branch:
        branch = "(unknown)"
    lines.append(f"Git branch: {branch}")

    # Working-tree state.
    rc, porcelain = _run_git(["status", "--porcelain"], root)
    if rc == 0:
        entries = [ln for ln in porcelain.splitlines() if ln.strip()]
        if not entries:
            lines.append("Working tree: clean")
        else:
            untracked = sum(1 for ln in entries if ln.startswith("??"))
            tracked = len(entries) - untracked
            parts: list[str] = []
            if tracked:
                parts.append(f"{tracked} changed")
            if untracked:
                parts.append(f"{untracked} untracked")
            lines.append(f"Working tree: dirty ({', '.join(parts)})")

    # Recent commits.
    rc, log = _run_git(["log", "--oneline", "-5"], root)
    if rc == 0 and log.strip():
        lines.append("Recent commits:")
        for line in log.strip().splitlines()[:5]:
            lines.append(f"  {line}")

    return "\n".join(lines)


# --- File tracker --------------------------------------------------------

@dataclass
class FileTracker:
    """Remembers the mtime of files the agent has read or written."""

    root: Path
    reads: dict[str, float] = field(default_factory=dict)

    def _normalize(self, path: str) -> str:
        try:
            return (self.root / path).resolve().relative_to(self.root).as_posix()
        except (ValueError, OSError):
            return path

    def record(self, path: str, mtime: float) -> None:
        self.reads[self._normalize(path)] = mtime

    def stale_paths(self) -> list[str]:
        """Paths that were recorded earlier but have changed on disk since."""
        stale: list[str] = []
        for path, read_mtime in self.reads.items():
            try:
                current = (self.root / path).stat().st_mtime
            except OSError:
                continue
            if current > read_mtime:
                stale.append(path)
        return sorted(stale)


# --- Todos ---------------------------------------------------------------

TODOS_FILE = ".kri/todos.json"
TODO_STATUSES = ("pending", "in_progress", "completed")


@dataclass
class Todo:
    id: int
    text: str
    status: str = "pending"

    def to_dict(self) -> dict:
        return {"id": self.id, "text": self.text, "status": self.status}


def load_todos(root: Path) -> list[Todo]:
    p = root / TODOS_FILE
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []
    result: list[Todo] = []
    for item in data.get("todos", []) or []:
        try:
            status = str(item.get("status", "pending"))
            if status not in TODO_STATUSES:
                status = "pending"
            result.append(Todo(
                id=int(item["id"]),
                text=str(item["text"]),
                status=status,
            ))
        except (KeyError, ValueError, TypeError):
            continue
    return result


def save_todos(root: Path, todos: list[Todo]) -> None:
    p = root / TODOS_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    data = {"version": 1, "todos": [t.to_dict() for t in todos]}
    p.write_text(json.dumps(data, indent=2), encoding="utf-8")


def format_todos(todos: list[Todo]) -> str:
    if not todos:
        return "(no todos)"
    markers = {"pending": "[ ]", "in_progress": "[~]", "completed": "[x]"}
    lines = []
    for t in todos:
        m = markers.get(t.status, "[?]")
        lines.append(f"{t.id}. {m} {t.text}")
    return "\n".join(lines)