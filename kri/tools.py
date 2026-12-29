import fnmatch
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

from .audit import LOGS_DIR, AuditLog
from .guard import check_command
from .project import (
    FileTracker,
    Todo,
    format_todos,
    load_todos,
    save_todos,
)
from .redact import MARKER, is_secret_file, redact
from .skills import load_skills
from .ui import flush_typeahead, safe


def platform_hint() -> str:
    """One-line OS/shell description, shared by system prompt + shell tool."""
    sys_name = platform.system()
    if sys_name == "Windows":
        return (
            "You are on Windows. The shell is cmd.exe (NOT bash). "
            "Use Windows commands: dir, type, findstr, copy, del, move, mkdir. "
            "Do NOT use Unix commands like ls, cat, grep, rm, or paths like /tmp."
        )
    if sys_name == "Darwin":
        return (
            "You are on macOS. The shell is /bin/sh (Unix). "
            "Use ls, cat, grep, etc."
        )
    return (
        "You are on Linux. The shell is /bin/sh (Unix). "
        "Use ls, cat, grep, etc."
    )


def _shell_failure_hint(output: str) -> str:
    lower = output.lower()
    if "is not recognized" not in lower and "command not found" not in lower:
        return ""
    if platform.system() == "Windows":
        return (
            "[hint] That command doesn't exist on Windows cmd.exe. "
            "Try: dir (not ls), type (not cat), findstr (not grep). "
            "/tmp/ does not exist on Windows."
        )
    return "[hint] That command is not installed. Try 'which <cmd>' or use an alternative."


class Tool:
    name: str = ""
    description: str = ""
    parameters: dict = {}
    requires_approval: bool = False

    def validate(self, args: dict) -> str | None:
        return None

    def preview(self, args: dict) -> str:
        parts = ", ".join(f"{k}={v!r}" for k, v in args.items())
        return f"{self.name}({parts})"

    def change(self, args: dict) -> tuple[str, str, str] | None:
        """(path, before, after) for tools that edit a file, else None."""
        return None

    def run(self, **kwargs) -> str:
        raise NotImplementedError


def _sandbox(root: Path, path: str) -> tuple[Path | None, str | None]:
    target = (root / path).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return None, f"Error: '{path}' is outside the project root."
    return target, None


_SKIP_DIRS = {".git", ".kri", "node_modules", "__pycache__", ".venv", "dist", "build"}


def _skipped(name: str) -> bool:
    return name in _SKIP_DIRS or name.endswith(".egg-info")


def _protected_write_reason(root: Path, target: Path) -> str | None:
    name = target.name.lower()
    if name == ".env" or name.startswith(".env."):
        return "Error: writes to .env files are not allowed."
    try:
        rel = target.relative_to(root)
    except ValueError:
        return "Error: target is outside the project root."
    parts = [p.lower() for p in rel.parts]
    if ".git" in parts:
        return "Error: writes inside .git/ are not allowed."
    if "/".join(parts[:2]) == LOGS_DIR:
        return "Error: writes to the audit log are not allowed."
    return None


def _marker_reason(before: str, after: str) -> str | None:
    """Stop a redaction placeholder from overwriting the real secret."""
    if after.count(MARKER) > before.count(MARKER):
        return (
            f"Error: the new text contains '{MARKER}', which stands for a "
            "secret you were not shown. Writing it would destroy the real "
            "value. Use edit_file on a part of the file without the secret."
        )
    return None


def _looks_binary(path: Path) -> bool:
    try:
        with path.open("rb") as f:
            chunk = f.read(8192)
    except OSError:
        return False
    return b"\x00" in chunk


class ReadFileTool(Tool):
    name = "read_file"
    description = (
        "Read a UTF-8 text file from the project. Paths are relative to the "
        "project root. Returns up to 20,000 characters."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Path to the file."},
        },
        "required": ["path"],
    }

    def __init__(self, root: Path, tracker: FileTracker | None = None):
        self.root = root.resolve()
        self.tracker = tracker

    def run(self, path: str) -> str:
        target = (self.root / path).resolve()
        try:
            target.relative_to(self.root)
        except ValueError:
            return f"Error: '{path}' is outside the project root."
        if not target.exists():
            return f"Error: '{path}' does not exist."
        if target.is_dir():
            return f"Error: '{path}' is a directory."
        try:
            content = redact(target.read_text(encoding="utf-8"), self.root)[:20_000]
        except UnicodeDecodeError:
            return f"Error: '{path}' is not UTF-8 text."
        if self.tracker is not None:
            try:
                self.tracker.record(path, target.stat().st_mtime)
            except OSError:
                pass
        return content


class ListDirTool(Tool):
    name = "list_dir"
    description = (
        "List files and directories under a path in the project, recursively "
        "up to `depth` levels (default 1, max 3). Skips .git, .kri, "
        "node_modules, __pycache__, .venv, dist, build, and *.egg-info. "
        "Output is capped at ~200 entries. Directories are shown with a "
        "trailing '/'."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Directory to list, relative to project root. Defaults to '.'.",
            },
            "depth": {
                "type": "integer",
                "description": "Recursion depth (1-3). Defaults to 1.",
            },
        },
        "required": [],
    }

    MAX_ENTRIES = 200

    def __init__(self, root: Path):
        self.root = root.resolve()

    def run(self, path: str = ".", depth: int = 1) -> str:
        target, err = _sandbox(self.root, path)
        if err:
            return err
        if not target.exists():
            return f"Error: '{path}' does not exist."
        if not target.is_dir():
            return f"Error: '{path}' is not a directory."

        try:
            depth = int(depth)
        except (TypeError, ValueError):
            depth = 1
        depth = max(1, min(depth, 3))

        entries: list[str] = []
        truncated = False

        def walk(d: Path, level: int) -> None:
            nonlocal truncated
            try:
                children = sorted(
                    d.iterdir(), key=lambda p: (p.is_file(), p.name.lower())
                )
            except PermissionError:
                entries.append(f"{d.relative_to(self.root).as_posix()}/[permission denied]")
                return
            for child in children:
                if truncated:
                    return
                if _skipped(child.name):
                    continue
                if len(entries) >= self.MAX_ENTRIES:
                    truncated = True
                    return
                rel = child.relative_to(self.root).as_posix()
                if child.is_dir():
                    entries.append(f"{rel}/")
                    if level < depth:
                        walk(child, level + 1)
                else:
                    entries.append(rel)

        walk(target, 1)

        if not entries:
            return "(empty)"
        out = "\n".join(entries)
        if truncated:
            out += f"\n... (truncated at {self.MAX_ENTRIES} entries)"
        return out


class SearchTool(Tool):
    name = "search"
    description = (
        "Search for a regex pattern across files in the project. Uses ripgrep "
        "(rg) if available, otherwise a pure-Python walk. Returns up to 50 "
        "matches as 'file:line: match'. Optional `glob` filters filenames, "
        "e.g. '*.py'. Skips .git, .kri, node_modules, __pycache__, .venv, "
        "dist, build, and *.egg-info."
    )
    parameters = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Regex or literal text to search for.",
            },
            "path": {
                "type": "string",
                "description": "Directory (or file) to search, relative to project root. Defaults to '.'.",
            },
            "glob": {
                "type": "string",
                "description": "Optional filename glob filter, e.g. '*.py'.",
            },
        },
        "required": ["query"],
    }

    MAX_MATCHES = 50

    def __init__(self, root: Path):
        self.root = root.resolve()

    def run(self, query: str, path: str = ".", glob: str | None = None) -> str:
        target, err = _sandbox(self.root, path)
        if err:
            return err
        if not target.exists():
            return f"Error: '{path}' does not exist."

        if shutil.which("rg"):
            return self._rg(target, query, glob)
        return self._py(target, query, glob)

    def _rg(self, target: Path, query: str, glob: str | None) -> str:
        cmd = [
            "rg", "--line-number", "--no-heading", "--color=never",
            "--with-filename",
            "--max-count", str(self.MAX_MATCHES),
        ]
        for d in _SKIP_DIRS - {".git"}:
            cmd += ["--glob", f"!{d}"]
        cmd += ["--glob", "!*.egg-info"]
        if glob:
            cmd += ["--glob", glob]
        rel_target = target.relative_to(self.root).as_posix()
        cmd += ["-e", query, "--", rel_target]

        try:
            proc = subprocess.run(
                cmd, cwd=self.root, capture_output=True, text=True,
                timeout=30, encoding="utf-8", errors="replace",
            )
        except subprocess.TimeoutExpired:
            return "Error: search timed out after 30s."
        except FileNotFoundError:
            return "Error: rg not found; try again."

        if proc.returncode == 2 and proc.stderr:
            return f"Error: rg failed: {proc.stderr.strip()[:500]}"

        out = "\n".join(
            line for line in (proc.stdout or "").splitlines()
            if not is_secret_file(Path(line.split(":", 1)[0]).name)
        ).strip()
        if not out:
            return "(no matches)"

        lines: list[str] = []
        all_lines = out.splitlines()
        for line in all_lines[: self.MAX_MATCHES]:
            parts = line.split(":", 2)
            if len(parts) == 3:
                fp, lineno, content = parts
                rel = fp.replace("\\", "/").removeprefix("./")
                lines.append(f"{rel}:{lineno}:{redact(content, self.root)[:200]}")
            else:
                lines.append(redact(line, self.root)[:300])
        if len(all_lines) > self.MAX_MATCHES:
            lines.append(f"... (truncated at {self.MAX_MATCHES} matches)")
        return "\n".join(lines)

    def _py(self, target: Path, query: str, glob: str | None) -> str:
        try:
            pattern = re.compile(query)
        except re.error as e:
            return f"Error: invalid regex: {e}"

        matches: list[str] = []
        truncated = False

        def scan_file(f: Path) -> None:
            nonlocal truncated
            if is_secret_file(f.name):
                return
            try:
                with f.open("r", encoding="utf-8") as fh:
                    for i, line in enumerate(fh, 1):
                        if pattern.search(line):
                            if len(matches) >= self.MAX_MATCHES:
                                truncated = True
                                return
                            rel = f.relative_to(self.root).as_posix()
                            matches.append(f"{rel}:{i}:{redact(line.rstrip(), self.root)[:200]}")
            except (UnicodeDecodeError, PermissionError, OSError):
                return

        if target.is_file():
            scan_file(target)
        else:
            for dirpath, dirnames, filenames in os.walk(target):
                dirnames[:] = [d for d in dirnames if not _skipped(d)]
                for fn in filenames:
                    if _skipped(fn):
                        continue
                    if glob and not fnmatch.fnmatch(fn, glob):
                        continue
                    scan_file(Path(dirpath) / fn)
                    if truncated:
                        break
                if truncated:
                    break

        if not matches:
            return "(no matches)"
        out = "\n".join(matches)
        if truncated:
            out += f"\n... (truncated at {self.MAX_MATCHES} matches)"
        return out


def _kill_tree(proc) -> None:
    """Stop a command and everything it started."""
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                capture_output=True, timeout=10,
            )
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        proc.kill()
    try:
        proc.communicate(timeout=2)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass


class RunShellTool(Tool):
    name = "run_shell"
    description = (
        "Run a shell command in the project root and return stdout+stderr. "
        "Default timeout 30s, max 120s. Output is truncated to ~10k chars. "
        "The user is prompted to approve commands. Destructive commands, "
        "access to .git/ or .env, and paths outside the project are refused. "
        f"{platform_hint()}"
    )
    parameters = {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "Shell command to run."},
            "timeout": {
                "type": "integer",
                "description": "Timeout in seconds (default 30, max 120).",
            },
        },
        "required": ["command"],
    }
    requires_approval = True

    MAX_OUTPUT = 10_000

    def __init__(self, root: Path, on_progress=None, should_stop=None):
        self.root = root.resolve()
        self.on_progress = on_progress
        self.should_stop = should_stop  # set for agents running off-thread

    def validate(self, args: dict) -> str | None:
        command = args.get("command", "")
        if not isinstance(command, str) or not command.strip():
            return "Error: 'command' is required and must be a non-empty string."
        return self._refusal(command)

    def _refusal(self, command: str) -> str | None:
        reason = check_command(command, self.root)
        if reason is None:
            return None
        return (
            f"Error: refused by the shell denylist: {reason}. The command "
            "was not run. Do not try to work around this; tell the user "
            "if the step is really needed so they can run it themselves."
        )

    def preview(self, args: dict) -> str:
        return f"run_shell: {args.get('command', '?')}"

    def run(self, command: str, timeout: int = 30) -> str:
        try:
            timeout = int(timeout)
        except (TypeError, ValueError):
            timeout = 30
        timeout = max(1, min(timeout, 120))

        refusal = self._refusal(command)
        if refusal:
            return refusal

        try:
            proc = subprocess.Popen(
                command,
                shell=True,
                cwd=self.root,
                stdin=subprocess.DEVNULL,  # never wait for keyboard input
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                start_new_session=os.name != "nt",
            )
        except Exception as e:
            return f"Error: could not run command: {type(e).__name__}: {e}"

        started = time.monotonic()
        try:
            while True:
                try:
                    stdout, stderr = proc.communicate(timeout=0.2)
                    break
                except subprocess.TimeoutExpired:
                    elapsed = time.monotonic() - started
                    if self.should_stop and self.should_stop():
                        _kill_tree(proc)
                        return "Error: command stopped because the agent was cancelled."
                    if elapsed >= timeout:
                        _kill_tree(proc)
                        return (
                            f"Error: command timed out after {timeout}s and "
                            "was stopped. Pass a larger 'timeout' (max 120)."
                        )
                    if elapsed >= 1 and self.on_progress:
                        self.on_progress(elapsed)
        except KeyboardInterrupt:
            _kill_tree(proc)
            raise

        out = stdout or ""
        err = stderr or ""
        combined = out
        if err:
            combined += ("\n" if combined else "") + err
        combined = redact(combined.strip(), self.root)

        if not combined:
            combined = f"(no output, exit code {proc.returncode})"
        elif proc.returncode != 0:
            hint = _shell_failure_hint(combined)
            if hint:
                combined = f"{hint}\n(exit {proc.returncode})\n{combined}"
            else:
                combined = f"(exit {proc.returncode})\n{combined}"

        if len(combined) > self.MAX_OUTPUT:
            combined = combined[: self.MAX_OUTPUT] + "\n... (truncated)"
        return combined


class WriteFileTool(Tool):
    name = "write_file"
    description = (
        "Create or overwrite a UTF-8 text file in the project. Requires user "
        "approval. Refuses .env*, .git/**, and binaries."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "File path relative to the project root.",
            },
            "content": {
                "type": "string",
                "description": "Full new file contents.",
            },
        },
        "required": ["path", "content"],
    }
    requires_approval = True

    def __init__(self, root: Path, tracker: FileTracker | None = None):
        self.root = root.resolve()
        self.tracker = tracker

    def validate(self, args: dict) -> str | None:
        path = args.get("path", "")
        content = args.get("content", "")
        if not isinstance(path, str) or not path:
            return "Error: 'path' is required and must be a non-empty string."
        if not isinstance(content, str):
            return "Error: 'content' must be a string."
        target, err = _sandbox(self.root, path)
        if err:
            return err
        prot = _protected_write_reason(self.root, target)
        if prot:
            return prot
        if target.exists() and target.is_dir():
            return f"Error: '{path}' is a directory."
        if target.exists() and target.is_file() and _looks_binary(target):
            return f"Error: refusing to overwrite binary file '{path}'."
        if "\x00" in content:
            return "Error: refusing to write content containing a null byte."
        before = ""
        if target.is_file():
            try:
                before = target.read_text(encoding="utf-8", errors="replace")
            except OSError as e:
                return f"Error: could not read '{path}': {e}"
        return _marker_reason(before, content)

    def preview(self, args: dict) -> str:
        path = args.get("path", "?")
        content = args.get("content", "")
        if not isinstance(content, str):
            content = repr(content)
        shown = content if len(content) <= 500 else content[:500] + "\n... [truncated]"
        return (
            f"write_file {path}  ({len(content)} chars)\n"
            f"--- content ---\n{shown}\n--- end ---"
        )

    def change(self, args: dict) -> tuple[str, str, str]:
        path = args["path"]
        target = self.root / path
        before = ""
        if target.is_file():
            before = target.read_text(encoding="utf-8", errors="replace")
        return path, before, args["content"]

    def run(self, path: str, content: str) -> str:
        target, err = _sandbox(self.root, path)
        if err:
            return err
        prot = _protected_write_reason(self.root, target)
        if prot:
            return prot
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        except OSError as e:
            return f"Error: could not write '{path}': {e}"
        if self.tracker is not None:
            try:
                self.tracker.record(path, target.stat().st_mtime)
            except OSError:
                pass
        return f"Wrote {len(content)} chars to {path}."


class EditFileTool(Tool):
    name = "edit_file"
    description = (
        "Exact-match string replace in a UTF-8 text file. 'old' must appear "
        "exactly once or the edit is refused. Requires user approval."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "old": {
                "type": "string",
                "description": "Exact text to find (must be unique).",
            },
            "new": {"type": "string", "description": "Replacement text."},
        },
        "required": ["path", "old", "new"],
    }
    requires_approval = True

    def __init__(self, root: Path, tracker: FileTracker | None = None):
        self.root = root.resolve()
        self.tracker = tracker

    def validate(self, args: dict) -> str | None:
        path = args.get("path", "")
        old = args.get("old", "")
        new = args.get("new", "")
        if not isinstance(path, str) or not path:
            return "Error: 'path' is required and must be a non-empty string."
        if not isinstance(old, str) or not isinstance(new, str):
            return "Error: 'old' and 'new' must be strings."
        if not old:
            return "Error: 'old' must be a non-empty string."
        target, err = _sandbox(self.root, path)
        if err:
            return err
        prot = _protected_write_reason(self.root, target)
        if prot:
            return prot
        if not target.exists():
            return f"Error: '{path}' does not exist."
        if not target.is_file():
            return f"Error: '{path}' is not a file."
        if "\x00" in new:
            return "Error: refusing to write content containing a null byte."
        try:
            text = target.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return f"Error: '{path}' is not UTF-8 text."
        except OSError as e:
            return f"Error: could not read '{path}': {e}"
        count = text.count(old)
        if count == 0:
            return f"Error: 'old' string not found in '{path}'."
        if count > 1:
            return (
                f"Error: 'old' string appears {count} times in '{path}'; "
                "refusing ambiguous edit. Include more surrounding context."
            )
        return _marker_reason(old, new)

    def preview(self, args: dict) -> str:
        path = args.get("path", "?")
        old = args.get("old", "")
        new = args.get("new", "")

        def clip(s: str, n: int = 200) -> str:
            if not isinstance(s, str):
                return repr(s)
            return s if len(s) <= n else s[:n] + f"\n... [truncated, {len(s)} chars total]"

        return (
            f"edit_file {path}\n"
            f"--- old ---\n{clip(old)}\n"
            f"--- new ---\n{clip(new)}\n"
            f"--- end ---"
        )

    def change(self, args: dict) -> tuple[str, str, str]:
        path = args["path"]
        before = (self.root / path).read_text(encoding="utf-8")
        return path, before, before.replace(args["old"], args["new"], 1)

    def run(self, path: str, old: str, new: str) -> str:
        target, err = _sandbox(self.root, path)
        if err:
            return err
        prot = _protected_write_reason(self.root, target)
        if prot:
            return prot
        try:
            text = target.read_text(encoding="utf-8")
        except OSError as e:
            return f"Error: could not read '{path}': {e}"
        if text.count(old) != 1:
            return f"Error: 'old' must appear exactly once in '{path}'."
        new_text = text.replace(old, new, 1)
        try:
            target.write_text(new_text, encoding="utf-8")
        except OSError as e:
            return f"Error: could not write '{path}': {e}"
        if self.tracker is not None:
            try:
                self.tracker.record(path, target.stat().st_mtime)
            except OSError:
                pass
        return f"Edited {path}: replaced {len(old)} chars with {len(new)} chars."


class TodoReadTool(Tool):
    name = "todo_read"
    description = (
        "Read the current task todo list for this project. Use this to "
        "check what you've already planned and what's been completed."
    )
    parameters = {"type": "object", "properties": {}, "required": []}

    def __init__(self, root: Path):
        self.root = root.resolve()

    def run(self) -> str:
        return format_todos(load_todos(self.root))


class TodoWriteTool(Tool):
    name = "todo_write"
    description = (
        "Replace the task todo list. Pass the FULL list each time — the "
        "previous list is overwritten. Each item: {text, status}. status is "
        "one of 'pending', 'in_progress', 'completed' (default 'pending'). "
        "Use this to track a multi-step task; update statuses as you go. "
        "Pass an empty list to clear."
    )
    parameters = {
        "type": "object",
        "properties": {
            "todos": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string"},
                        "status": {
                            "type": "string",
                            "enum": ["pending", "in_progress", "completed"],
                        },
                    },
                    "required": ["text"],
                },
                "description": "The full todo list.",
            },
        },
        "required": ["todos"],
    }
    requires_approval = False  # agent state, not user code

    def __init__(self, root: Path):
        self.root = root.resolve()

    def validate(self, args: dict) -> str | None:
        todos = args.get("todos")
        if not isinstance(todos, list):
            return "Error: 'todos' must be a list."
        for i, item in enumerate(todos):
            if not isinstance(item, dict):
                return f"Error: todos[{i}] must be an object."
            if not isinstance(item.get("text"), str) or not item["text"].strip():
                return f"Error: todos[{i}].text must be a non-empty string."
            st = item.get("status", "pending")
            if st not in ("pending", "in_progress", "completed"):
                return (
                    f"Error: todos[{i}].status must be one of "
                    "pending, in_progress, completed."
                )
        return None

    def run(self, todos: list) -> str:
        objs = [
            Todo(
                id=i,
                text=item["text"],
                status=item.get("status", "pending"),
            )
            for i, item in enumerate(todos, 1)
        ]
        save_todos(self.root, objs)
        if not objs:
            return "Cleared todos."
        return f"Saved {len(objs)} todos."


class UseSkillTool(Tool):
    name = "use_skill"
    description = (
        "Load a skill's instructions. Skills are listed in [Project context] "
        "under [Available skills]. The result is the skill's full instruction "
        "text — follow it as you would a system prompt. Call this once per "
        "skill per task."
    )
    parameters = {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "Skill name from the [Available skills] list.",
            },
        },
        "required": ["name"],
    }
    requires_approval = False  # just loads text

    def __init__(self, root: Path):
        self.root = root.resolve()

    def validate(self, args: dict) -> str | None:
        name = args.get("name", "")
        if not isinstance(name, str) or not name.strip():
            return "Error: 'name' is required and must be a non-empty string."
        return None

    def run(self, name: str) -> str:
        skills = load_skills(self.root)
        sk = skills.get(name)
        if sk is None:
            available = ", ".join(sorted(skills)) if skills else "(none)"
            return f"Error: no skill named '{name}'. Available: {available}."
        return sk.body


class SubagentTool(Tool):
    name = "ask_subagent"
    description = (
        "Spawn a scoped subagent to answer a question or explore part of "
        "the codebase. The subagent runs in its own message context with "
        "read-only tools (read_file, list_dir, search) and returns only its "
        "final reply. Use it for 'what does X do?' questions or to explore "
        "a subtree without cluttering the main conversation."
    )
    parameters = {
        "type": "object",
        "properties": {
            "task": {
                "type": "string",
                "description": "The scoped task or question for the subagent.",
            },
        },
        "required": ["task"],
    }
    requires_approval = False  # subagent is read-only by construction

    def __init__(self, runner):
        """`runner` is a callable: task -> str.

        Injected by __main__ so the tool doesn't need a direct reference
        to the Agent. The closure sees the current agent even after /new
        or /resume swaps it out.
        """
        self._runner = runner

    def validate(self, args: dict) -> str | None:
        task = args.get("task", "")
        if not isinstance(task, str) or not task.strip():
            return "Error: 'task' is required and must be a non-empty string."
        return None

    def run(self, task: str) -> str:
        return self._runner(task)


class DeployAgentsTool(Tool):
    name = "deploy_agents"

    def __init__(self, runner, top_level: bool):
        """`runner` is a callable: (agents, wait) -> str."""
        self._runner = runner
        item = {
            "role": {"type": "string", "description": "Short role, e.g. 'testing'."},
            "task": {"type": "string", "description": (
                "Self-contained task. The agent sees nothing else of this "
                "conversation.")},
        }
        if top_level:
            self.description = (
                "Deploy independent agents that run at the same time, each with "
                "its own context. Use it only when a task has separate parts; "
                "do simple work yourself. Agents are read-only unless you give "
                "write_files or allow_shell (the user still approves each "
                "action). Never give two agents the same file."
            )
            item["write_files"] = {
                "type": "array", "items": {"type": "string"},
                "description": "Files this agent alone may create or edit.",
            }
            item["allow_shell"] = {
                "type": "boolean", "description": "Let it run shell commands.",
            }
        else:
            self.description = (
                "Deploy read-only subagents that run at the same time. Use it "
                "only when your task has clearly separate parts."
            )
        self.parameters = {
            "type": "object",
            "properties": {
                "agents": {"type": "array", "items": {
                    "type": "object", "properties": item,
                    "required": ["role", "task"]}},
                "wait": {"type": "boolean", "description": (
                    "Default true: return all reports. False: return at once, "
                    "then use wait_agents and cancel_agents.")},
            },
            "required": ["agents"],
        }

    def validate(self, args: dict) -> str | None:
        agents = args.get("agents")
        if not isinstance(agents, list) or not agents or not all(
            isinstance(a, dict) for a in agents
        ):
            return "Error: 'agents' must be a non-empty list of {role, task}."
        return None

    def run(self, agents: list, wait: bool = True) -> str:
        return self._runner(agents, wait not in (False, "false", "False"))


class _AgentIdsTool(Tool):
    parameters = {
        "type": "object",
        "properties": {"ids": {"type": "array", "items": {"type": "string"}}},
    }

    def __init__(self, runner):
        self._runner = runner

    def run(self, ids: list | None = None) -> str:
        return self._runner(ids or [])


class WaitAgentsTool(_AgentIdsTool):
    name = "wait_agents"
    description = (
        "Wait until at least one of your running agents finishes and return "
        "the finished reports. Omit ids for all of yours."
    )


class CancelAgentsTool(_AgentIdsTool):
    name = "cancel_agents"
    description = "Stop agents you started whose results you no longer need."


class PostMessageTool(Tool):
    name = "post_message"
    description = (
        "Post a short note on the message board for the other agents. Use it "
        "for findings that change someone else's work. Do not wait for replies."
    )
    parameters = {
        "type": "object",
        "properties": {
            "message": {"type": "string"},
            "to": {"type": "string", "description": (
                "'all' (default), 'orchestrator', or an agent such as AGENT-2.")},
        },
        "required": ["message"],
    }

    def __init__(self, runner):
        self._runner = runner

    def validate(self, args: dict) -> str | None:
        message = args.get("message")
        if not isinstance(message, str) or not message.strip():
            return "Error: 'message' must be a non-empty string."
        return None

    def run(self, message: str, to: str = "all") -> str:
        return self._runner(str(to or "all"), message)


class ReadBoardTool(Tool):
    name = "read_board"
    description = "Read the message board posts you can see."
    parameters = {"type": "object", "properties": {}}

    def __init__(self, runner):
        self._runner = runner

    def run(self) -> str:
        return self._runner()


MAX_REPEATS = 2


class Registry:
    def __init__(
        self,
        root: Path | None = None,
        audit: AuditLog | None = None,
        agent_name: str = "main",
        ui=None,
        depth: int = 0,
        approver=None,
    ):
        self.approver = approver      # off-thread agents ask through this
        self.write_owner = None       # callable(path) -> owning agent id
        self.ui = ui
        self.depth = depth
        self.root = root.resolve() if root is not None else None
        self.audit = audit
        self.agent_name = agent_name
        self._tools: dict[str, Tool] = {}
        self.auto_approve: bool = False
        self._last_failed: str = ""
        self._failures: int = 0

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def unregister(self, name: str) -> None:
        self._tools.pop(name, None)

    def schema(self) -> list[dict]:
        return [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.parameters,
                },
            }
            for t in self._tools.values()
        ]

    def _approve(self, tool: Tool, args: dict) -> bool:
        if self.approver is not None:
            return self.approver(tool, args)
        if self.ui is None:
            return self._ask(tool, args)
        self.ui.hold(True)  # keep agent messages out of the prompt
        try:
            return self._ask(tool, args)
        finally:
            self.ui.hold(False)

    def _ask(self, tool: Tool, args: dict) -> bool:
        change = tool.change(args) if self.ui is not None else None
        if self.auto_approve:
            if change:
                self.ui.diff(change[1], change[2], change[0])
            return True
        if self.ui is not None:
            self.ui.end_stream()

        rule = "=" * 60
        if self.ui is not None:
            rule = self.ui.paint("yellow", rule)

        def show(full: bool = False) -> None:
            print(rule)
            if change:
                path, before, after = change
                print(safe(f"{tool.name} {path}"))
                self.ui.diff(before, after, path, full=full)
            elif self.ui is not None and tool.name == "run_shell":
                print("run_shell:")
                print("  $ " + self.ui.command(str(args.get("command", ""))))
            else:
                print(safe(tool.preview(args)))
            print(rule)

        print()
        show()
        view = " / [v]iew all" if change else ""
        while True:
            flush_typeahead()
            try:
                reply = input(
                    f"Proceed? [y]es / [n]o / [a]ll (session){view} : "
                ).strip().lower()
            except EOFError:
                print()
                return False
            if reply in {"v", "view"} and change:
                show(full=True)
                continue
            if reply in {"y", "yes"}:
                return True
            if reply in {"a", "all"}:
                self.auto_approve = True
                print("(approval prompts disabled for this session)")
                return True
            return False

    def run(self, name: str, args: dict) -> str:
        """Run one tool call. The result is redacted and the call logged."""
        outcome, approval, result = "error", "not needed", ""
        key = f"{name}:{json.dumps(args, sort_keys=True, default=str)}"
        nested = self.depth
        if self.ui is not None:
            self.ui.tool_call(name, args, nested)
        try:
            if key == self._last_failed and self._failures >= MAX_REPEATS:
                outcome = "repeated"
                result = (
                    f"Error: this exact call has already failed {self._failures} "
                    "times. It was not run again. Change the arguments, use a "
                    "different tool, or tell the user what is blocking you."
                )
            else:
                outcome, approval, result = self._dispatch(name, args)
            result = redact(str(result), self.root)
        except KeyboardInterrupt:
            outcome = "interrupted"
            raise
        except Exception as e:
            result = redact(
                f"Error: '{name}' raised {type(e).__name__}: {e}", self.root
            )
        finally:
            if outcome in ("error", "invalid", "blocked"):
                self._failures = self._failures + 1 if key == self._last_failed else 1
                self._last_failed = key
            elif outcome != "repeated":
                self._last_failed, self._failures = "", 0
            if self.audit is not None:
                self.audit.record(
                    agent=self.agent_name,
                    tool=name,
                    args=args,
                    outcome=outcome,
                    approval=approval,
                    result=result,
                )
        if self.ui is not None:
            self.ui.tool_result(result, nested, name, args)
        return result

    def _dispatch(self, name: str, args: dict) -> tuple[str, str, str]:
        """Return (outcome, approval, result)."""
        tool = self._tools.get(name)
        if tool is None:
            return "invalid", "not needed", f"Error: unknown tool '{name}'."
        if not isinstance(args, dict):
            return "invalid", "not needed", f"Error: arguments for '{name}' must be a dict."

        if self.write_owner and name in ("write_file", "edit_file"):
            owner = self.write_owner(str(args.get("path", "")))
            if owner:
                return ("invalid", "not asked",
                        f"Error: agent {owner} owns that file while it runs. "
                        "Wait for it or cancel it first.")

        err = tool.validate(args)
        if err:
            outcome = "blocked" if err.startswith("Error: refused") else "invalid"
            return outcome, "not asked", err

        approval = "not needed"
        if tool.requires_approval:
            approval = "auto" if self.auto_approve else "user"
            if not self._approve(tool, args):
                return (
                    "denied", "user",
                    "Permission denied by user. No changes were made.",
                )

        try:
            result = str(tool.run(**args))
        except TypeError as e:
            return "error", approval, f"Error: bad arguments for '{name}': {e}"
        outcome = "error" if result.startswith("Error:") else "ran"
        return outcome, approval, result
