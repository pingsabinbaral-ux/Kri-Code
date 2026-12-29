"""Everything Kri prints: colors, spinner, streamed text, tool calls, diffs."""

from __future__ import annotations

import difflib
import os
import re
import shutil
import sys
import threading
import time
import unicodedata

from .highlight import highlight_code

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
_STYLES = {
    "dim": "2", "bold": "1", "red": "31", "green": "32",
    "yellow": "33", "cyan": "36", "blue": "34", "magenta": "35",
}
# Activity colors: research blue, commands green, planning magenta,
# agent communication cyan.
_TOOL_STYLES = {
    "read_file": "blue", "list_dir": "blue", "search": "blue",
    "use_skill": "blue", "run_shell": "green", "todo_read": "magenta",
    "todo_write": "magenta", "deploy_agents": "magenta",
    "ask_subagent": "cyan", "wait_agents": "cyan", "cancel_agents": "cyan",
    "post_message": "cyan", "read_board": "cyan",
}
_SUMMARY_KEYS = ("path", "command", "query", "name", "task")
DIFF_LINES = 80
RESULT_LINES = 40
THINKING_LINES = 6
_THINKING_KEEP = 4000        # characters of thinking kept for the window
_REDRAW_SECONDS = 0.05


def safe(text: str) -> str:
    """Strip terminal control characters from model or tool text.

    Without this, an escape sequence or carriage return could hide part of
    a command in the approval prompt.
    """
    return _CONTROL.sub("\ufffd", str(text).replace("\r\n", "\n"))


def _thinking_lines() -> int:
    """Lines of thinking to show; 0 means all of it."""
    try:
        return max(0, int(os.environ["KRI_THINKING_LINES"]))
    except (KeyError, ValueError):
        return THINKING_LINES


def tail_rows(text: str, width: int, count: int) -> list[str]:
    """The last `count` screen rows of `text`, none wider than `width`."""
    rows: list[str] = []
    for line in reversed(text.rstrip().split("\n")):
        wrapped, row, used = [], "", 0
        for char in line.expandtabs(4):
            size = 2 if unicodedata.east_asian_width(char) in "WF" else 1
            if used + size > width:
                wrapped.append(row)
                row, used = "", 0
            row, used = row + char, used + size
        wrapped.append(row)
        rows = [r for r in wrapped if r.strip()] + rows
        if len(rows) >= count:
            break
    return rows[-count:]


def _enable_windows_ansi() -> bool:
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))
    except (AttributeError, OSError):
        return False


def flush_typeahead() -> None:
    """Drop keys typed while the model was working, so they can't approve."""
    if not sys.stdin.isatty():
        return
    try:
        if os.name == "nt":
            import msvcrt

            while msvcrt.kbhit():
                msvcrt.getwch()
        else:
            import termios

            termios.tcflush(sys.stdin, termios.TCIFLUSH)
    except (ImportError, OSError):
        pass


class UI:
    def __init__(self, verbose: bool = True):
        self.verbose = verbose
        # A cp1252 console must not crash on a symbol it can't draw.
        try:
            sys.stdout.reconfigure(errors="replace")
        except (AttributeError, OSError):
            pass
        self.tty = sys.stdout.isatty()
        self.color = (
            self.tty
            and "NO_COLOR" not in os.environ
            and os.environ.get("TERM") != "dumb"
        )
        if self.color and os.name == "nt":
            self.color = _enable_windows_ansi()
        try:
            "⏺⎿⠋─│╭╮╰╯".encode(sys.stdout.encoding or "ascii")
            self.unicode = True
        except (UnicodeEncodeError, LookupError):
            self.unicode = False
        self._status_width = 0
        self._streaming: str | None = None  # "text" | "reasoning" | None
        self._wait_started = 0.0
        # Agents print from their own threads; every write takes this lock.
        self._lock = threading.RLock()
        self._pending: list[str] = []
        self._held = False
        self._partial = ""      # the unfinished line of streamed text
        self._printed = 0       # how much of it is already on screen
        self._code: tuple[str, list[str]] | None = None  # open code block
        # The model's thinking is shown unless KRI_SHOW_REASONING=0.
        self.show_reasoning = os.environ.get("KRI_SHOW_REASONING") != "0"
        self.thinking_lines = _thinking_lines()
        self._thought = ""      # recent thinking, for the rolling window
        self._drawn = 0         # rows of the window now on screen
        self._drawn_at = 0.0

    # --- basics -----------------------------------------------------------

    def paint(self, style: str, text: str) -> str:
        if not self.color:
            return text
        return f"\x1b[{_STYLES[style]}m{text}\x1b[0m"

    def command(self, command: str) -> str:
        command = safe(command)
        return self.paint("green", command)

    def clear_status(self) -> None:
        with self._lock:
            if self._status_width:
                sys.stdout.write("\r" + " " * self._status_width + "\r")
                sys.stdout.flush()
                self._status_width = 0

    def _status(self, text: str, style: str = "dim") -> None:
        with self._lock:
            if not self.tty or self._streaming or self._held:
                return
            text = text[: shutil.get_terminal_size().columns - 1]
            self.clear_status()
            sys.stdout.write(self.paint(style, text))
            sys.stdout.flush()
            self._status_width = len(text)

    def line(self, text: str = "", style: str | None = None) -> None:
        with self._lock:
            self.end_stream()
            print(self.paint(style, text) if style else text)

    def error(self, text: str) -> None:
        self.line(safe(text), "red")

    # --- agent activity (safe from any thread) ----------------------------

    def _emit(self, text: str) -> None:
        """Print now, or later if a reply is streaming or a prompt is open."""
        with self._lock:
            if self._streaming or self._held:
                self._pending.append(text)
            else:
                self.clear_status()
                print(text, flush=True)

    def _flush_pending(self) -> None:
        if not self._held and not self._streaming:
            pending, self._pending = self._pending, []
            for text in pending:
                print(text, flush=True)

    def hold(self, on: bool) -> None:
        with self._lock:
            if on:
                self.end_stream()
            self._held = on
            self._flush_pending()

    def _agent_prefix(self, label: str, depth: int) -> str:
        return "  " * depth + self.paint("cyan", f"[{label}]")

    def agent_event(self, label: str, depth: int, text: str,
                    style: str = "cyan", elapsed: int = 0) -> None:
        text = " ".join(safe(text).split())
        stamp = self.paint("dim", f" +{elapsed}s") if elapsed else ""
        self._emit(f"{self._agent_prefix(label, depth)} "
                   f"{self.paint(style, text) if style else text}{stamp}")

    def agent_tool(self, label: str, depth: int, name: str, args: dict) -> None:
        summary = self._summary(args, limit=80)
        if name == "run_shell":
            shown = "$ " + self.command(summary)
        else:
            shown = self.paint(_TOOL_STYLES.get(name, "bold"), f"{name}({summary})")
        self._emit(f"{self._agent_prefix(label, depth)} {shown}")

    def waiting_on_agents(self, doing: list[str], elapsed: float) -> None:
        """Status line saying what each running agent is doing right now."""
        now = " | ".join(" ".join(safe(d).split()) for d in doing)
        self._status(f"{self._spinner(elapsed)} {len(doing)} agent(s), "
                     f"{int(elapsed)}s: {now}", "green")

    # --- waiting and streaming -------------------------------------------

    def wait_start(self) -> None:
        self._wait_started = time.monotonic()

    def _spinner(self, elapsed: float) -> str:
        frames = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏" if self.unicode else "|/-\\"
        return frames[int(elapsed * 10) % len(frames)]

    def wait_tick(self) -> None:
        elapsed = time.monotonic() - self._wait_started
        self._status(f"{self._spinner(elapsed)} thinking... {int(elapsed)}s",
                     "green")

    def progress(self, elapsed: float) -> None:
        """Called while a shell command runs."""
        self._status(f"  running... {int(elapsed)}s (Ctrl+C to stop)", "green")

    def _begin(self, kind: str) -> None:
        if self._streaming != kind:
            self.end_stream()
            self.clear_status()
            self._streaming = kind

    def text(self, chunk: str) -> None:
        with self._lock:
            self._begin("text")
            chunk = safe(chunk)
            if not self.color:
                sys.stdout.write(chunk)
                self._printed = 0 if chunk.endswith("\n") else 1
            else:
                first = True
                for piece in chunk.split("\n"):
                    if not first:
                        self._end_line()
                    first = False
                    self._partial += piece
                    self._show_partial()
            sys.stdout.flush()

    def _show_partial(self) -> None:
        """Stream plain text at once; hold code and possible fences."""
        start = self._partial.lstrip()
        if self._code is not None or start.startswith("```") or (
            start and "```".startswith(start)
        ):
            return
        sys.stdout.write(self._partial[self._printed:])
        self._printed = len(self._partial)

    def _end_line(self) -> None:
        line, fence = self._partial, self._partial.strip().startswith("```")
        if self._code is None and fence:
            self._code = (line.strip()[3:].strip(), [])
            print(self.paint("dim", line))
        elif self._code is not None and fence:
            self._code = None
            print(self.paint("dim", line))
        elif self._code is not None:
            language, lines = self._code
            lines.append(line)
            # Highlight the block so far, so multi-line strings stay right.
            print(highlight_code("\n".join(lines), language or "text").split("\n")[-1])
        else:
            print(line[self._printed:])
        self._partial, self._printed = "", 0

    def reasoning(self, chunk: str) -> None:
        """Thinking, in the terminal's own color. Only the last lines stay."""
        if not self.show_reasoning:
            return
        with self._lock:
            if self._streaming != "reasoning":
                self._begin("reasoning")
                self._thought, self._drawn, self._drawn_at = "", 0, 0.0
                if self.thinking_lines:
                    print(self.paint("green", "thinking:"))
            if not self.thinking_lines:
                sys.stdout.write(safe(chunk))
                sys.stdout.flush()
                return
            self._thought = (self._thought + safe(chunk))[-_THINKING_KEEP:]
            if self.color and time.monotonic() - self._drawn_at >= _REDRAW_SECONDS:
                self._draw_thinking()

    def _draw_thinking(self) -> None:
        size = shutil.get_terminal_size()
        count = max(1, min(self.thinking_lines, size.lines - 2))
        rows = tail_rows(self._thought, max(10, size.columns - 3), count)
        if self._drawn:  # go back to the top of the window and clear it
            sys.stdout.write(f"\x1b[{self._drawn}F\x1b[J")
        for row in rows:
            sys.stdout.write("  " + row + "\n")
        sys.stdout.flush()
        self._drawn, self._drawn_at = len(rows), time.monotonic()

    def end_stream(self) -> None:
        with self._lock:
            self.clear_status()
            if self._streaming:
                if self._streaming == "reasoning" and self.thinking_lines:
                    if self.color:
                        self._draw_thinking()
                    else:  # no cursor control: print the last lines once
                        for row in tail_rows(self._thought, 77,
                                             self.thinking_lines):
                            print("  " + row)
                elif self._streaming == "text" and self.color:
                    if self._partial:
                        self._end_line()
                else:
                    print()
                self._streaming = None
                self._partial, self._printed, self._code = "", 0, None
                self._flush_pending()

    # --- tools ------------------------------------------------------------

    def _summary(self, args: dict, limit: int) -> str:
        summary = ""
        if isinstance(args, dict):
            summary = next(
                (str(args[k]) for k in _SUMMARY_KEYS if args.get(k)), ""
            )
            for key, noun in (("todos", "items"), ("agents", "agents")):
                if not summary and isinstance(args.get(key), list):
                    summary = f"{len(args[key])} {noun}"
            if not summary and isinstance(args.get("ids"), list):
                summary = ", ".join(str(i) for i in args["ids"])
        summary = " ".join(safe(summary).split())
        if len(summary) > limit:
            summary = summary[: limit - 3] + "..."
        return summary

    def tool_call(self, name: str, args: dict, nested: int = 0) -> None:
        summary = self._summary(args, 10_000 if self.verbose else 70)
        mark = "⏺" if self.unicode else "*"
        style = _TOOL_STYLES.get(name, "bold")
        pad = "    " * nested
        if name == "run_shell":
            shown = f"{name}  $ {self.command(summary)}"
        else:
            shown = f"{self.paint(style, name)}({summary})"
        self.line(f"{pad}{self.paint(style, mark)} {shown}")

    def tool_result(self, result: str, nested: int = 0, name: str = "",
                    args: dict | None = None) -> None:
        pad = "    " * nested + "  " + ("⎿ " if self.unicode else "> ")
        lines = safe(result).splitlines() or [""]
        failed = result.startswith(("Error", "Permission denied"))
        if self.verbose:
            shown = lines[:RESULT_LINES]
            style = "red" if failed else "dim"
            if name == "read_file" and not failed and self.color and args:
                shown = highlight_code(
                    "\n".join(shown), filename=str(args.get("path", ""))
                ).split("\n")
                style = None
            for row in shown:
                self.line(pad + row, style)
            if len(lines) > RESULT_LINES:
                self.line(f"{pad}... {len(lines) - RESULT_LINES} more lines", "yellow")
        elif failed:
            self.line(pad + lines[0][:200], "red")
        else:
            count = len(lines)
            note = lines[0][:100] if count == 1 else f"{count} lines"
            self.line(pad + note, "dim")

    def diff(self, before: str, after: str, path: str, full: bool = False) -> None:
        rows = list(difflib.unified_diff(
            before.splitlines(), after.splitlines(),
            fromfile=path, tofile=path, lineterm="",
        ))
        if not rows:
            self.line(f"(no line changes in {safe(path)}; "
                      "only line endings or a final newline differ)", "dim")
            return
        shown = rows if full else rows[:DIFF_LINES]
        for row in shown:
            row = safe(row)
            if row.startswith(("+++", "---")):
                self.line(row, "bold")
            elif row.startswith("+"):
                self.line(row, "green")
            elif row.startswith("-"):
                self.line(row, "red")
            elif row.startswith("@@"):
                self.line(row, "cyan")
            else:
                self.line(row)
        if len(rows) > len(shown):
            self.line(f"... {len(rows) - len(shown)} more diff lines NOT shown "
                      "(press v to see all)", "yellow")

    # --- banner -----------------------------------------------------------

    def banner(self, rows: list[tuple[str, str]], title: str = "Kri Code") -> None:
        tl, tr, bl, br, h, v = "╭╮╰╯─│" if self.unicode else "++++-|"
        room = max(20, shutil.get_terminal_size().columns - 4)
        texts = [title] + [f"{k:<9}{safe(val)}" for k, val in rows]
        texts = [t if len(t) <= room else t[: room - 3] + "..." for t in texts]
        width = max(len(t) for t in texts)
        self.line(tl + h * (width + 2) + tr, "dim")
        for i, text in enumerate(texts):
            body = text.ljust(width)
            if i == 0:
                body = self.paint("bold", body)
            self.line(f"{self.paint('dim', v)} {body} {self.paint('dim', v)}")
        self.line(bl + h * (width + 2) + br, "dim")
