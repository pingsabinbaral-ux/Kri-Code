import fnmatch
import json
import os
import re
import shutil
import subprocess
from pathlib import Path


class Tool:
    name: str = ""
    description: str = ""
    parameters: dict = {}

    def run(self, **kwargs) -> str:
        raise NotImplementedError


def _sandbox(root: Path, path: str) -> tuple[Path | None, str | None]:
    """Resolve `path` relative to `root`, refusing anything outside."""
    target = (root / path).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return None, f"Error: '{path}' is outside the project root."
    return target, None


_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "dist", "build"}


def _skipped(name: str) -> bool:
    return name in _SKIP_DIRS or name.endswith(".egg-info")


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

    def __init__(self, root: Path):
        self.root = root.resolve()

    def run(self, path: str) -> str:
        target = (self.root / path).resolve()
        # Sandbox: don't let the model read outside the project.
        try:
            target.relative_to(self.root)
        except ValueError:
            return f"Error: '{path}' is outside the project root."
        if not target.exists():
            return f"Error: '{path}' does not exist."
        if target.is_dir():
            return f"Error: '{path}' is a directory."
        try:
            return target.read_text(encoding="utf-8")[:20_000]
        except UnicodeDecodeError:
            return f"Error: '{path}' is not UTF-8 text."


class ListDirTool(Tool):
    name = "list_dir"
    description = (
        "List files and directories under a path in the project, recursively "
        "up to `depth` levels (default 1, max 3). Skips .git, node_modules, "
        "__pycache__, .venv, dist, build, and *.egg-info. Output is capped at "
        "~200 entries. Directories are shown with a trailing '/'."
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
        "e.g. '*.py'. Skips .git, node_modules, __pycache__, .venv, dist, "
        "build, and *.egg-info."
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
            "--max-count", str(self.MAX_MATCHES),
        ]
        # Mirror the same skip list as list_dir. rg already skips hidden
        # files (including .git) by default.
        for d in _SKIP_DIRS - {".git"}:
            cmd += ["--glob", f"!{d}"]
        cmd += ["--glob", "!*.egg-info"]
        if glob:
            cmd += ["--glob", glob]
        cmd += [query, str(target)]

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

        out = (proc.stdout or "").strip()
        if not out:
            return "(no matches)"

        lines: list[str] = []
        all_lines = out.splitlines()
        for line in all_lines[: self.MAX_MATCHES]:
            parts = line.split(":", 2)
            if len(parts) == 3:
                fp, lineno, content = parts
                try:
                    rel = Path(fp).resolve().relative_to(self.root).as_posix()
                except ValueError:
                    rel = fp
                lines.append(f"{rel}:{lineno}:{content[:200]}")
            else:
                lines.append(line[:300])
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
            try:
                with f.open("r", encoding="utf-8") as fh:
                    for i, line in enumerate(fh, 1):
                        if pattern.search(line):
                            if len(matches) >= self.MAX_MATCHES:
                                truncated = True
                                return
                            rel = f.relative_to(self.root).as_posix()
                            matches.append(f"{rel}:{i}:{line.rstrip()[:200]}")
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


class RunShellTool(Tool):
    name = "run_shell"
    description = (
        "Run a shell command in the project root and return stdout+stderr. "
        "Default timeout 30s, max 120s. Output is truncated to ~10k chars. "
        "NOTE: there is no approval prompt or denylist yet — do not run "
        "destructive commands; assume anything you run actually executes."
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

    MAX_OUTPUT = 10_000

    def __init__(self, root: Path):
        self.root = root.resolve()

    def run(self, command: str, timeout: int = 30) -> str:
        try:
            timeout = int(timeout)
        except (TypeError, ValueError):
            timeout = 30
        timeout = max(1, min(timeout, 120))

        try:
            proc = subprocess.run(
                command,
                shell=True,            # cmd /c on Windows, /bin/sh -c elsewhere
                cwd=self.root,
                capture_output=True,
                timeout=timeout,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except subprocess.TimeoutExpired:
            return f"Error: command timed out after {timeout}s."
        except Exception as e:
            return f"Error: could not run command: {type(e).__name__}: {e}"

        out = proc.stdout or ""
        err = proc.stderr or ""
        combined = out
        if err:
            combined += ("\n" if combined else "") + err
        combined = combined.strip()

        if not combined:
            combined = f"(no output, exit code {proc.returncode})"
        elif proc.returncode != 0:
            combined = f"(exit {proc.returncode})\n{combined}"

        if len(combined) > self.MAX_OUTPUT:
            combined = combined[: self.MAX_OUTPUT] + "\n... (truncated)"
        return combined


class Registry:
    def __init__(self):
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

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

    def run(self, name: str, args: dict) -> str:
        tool = self._tools.get(name)
        if tool is None:
            return f"Error: unknown tool '{name}'."
        try:
            return tool.run(**args)
        except TypeError as e:
            return f"Error: bad arguments for '{name}': {e}"
        except Exception as e:
            return f"Error: '{name}' raised {type(e).__name__}: {e}"