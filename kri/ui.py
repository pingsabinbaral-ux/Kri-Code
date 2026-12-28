"""Everything Kri prints: colors, spinner, streamed text, tool calls, diffs."""

from __future__ import annotations

import difflib
import os
import re
import shutil
import sys
import time

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
_STYLES = {
    "dim": "2", "bold": "1", "red": "31", "green": "32",
    "yellow": "33", "cyan": "36", "blue": "34", "magenta": "35",
}
_SUMMARY_KEYS = ("path", "command", "query", "name", "task")
DIFF_LINES = 80
RESULT_LINES = 40
_SPIN_COLORS = ("cyan", "blue", "magenta", "yellow", "green")


def safe(text: str) -> str:
    """Strip terminal control characters from model or tool text.

    Without this, an escape sequence or carriage return could hide part of
    a command in the approval prompt.
    """
    return _CONTROL.sub("\ufffd", str(text).replace("\r\n", "\n"))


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

    # --- basics -----------------------------------------------------------

    def paint(self, style: str, text: str) -> str:
        if not self.color:
            return text
        return f"\x1b[{_STYLES[style]}m{text}\x1b[0m"

    def clear_status(self) -> None:
        if self._status_width:
            sys.stdout.write("\r" + " " * self._status_width + "\r")
            sys.stdout.flush()
            self._status_width = 0

    def _status(self, text: str, style: str = "dim") -> None:
        if not self.tty or self._streaming:
            return
        text = text[: shutil.get_terminal_size().columns - 1]
        self.clear_status()
        sys.stdout.write(self.paint(style, text))
        sys.stdout.flush()
        self._status_width = len(text)

    def line(self, text: str = "", style: str | None = None) -> None:
        self.end_stream()
        print(self.paint(style, text) if style else text)

    def error(self, text: str) -> None:
        self.line(safe(text), "red")

    # --- waiting and streaming -------------------------------------------

    def wait_start(self) -> None:
        self._wait_started = time.monotonic()

    def wait_tick(self) -> None:
        elapsed = time.monotonic() - self._wait_started
        frames = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏" if self.unicode else "|/-\\"
        frame = frames[int(elapsed * 10) % len(frames)]
        color = _SPIN_COLORS[int(elapsed * 3) % len(_SPIN_COLORS)]
        self._status(f"{frame} thinking... {int(elapsed)}s", color)

    def progress(self, elapsed: float) -> None:
        """Called while a shell command runs."""
        self._status(f"  running... {int(elapsed)}s (Ctrl+C to stop)")

    def _stream(self, kind: str, chunk: str) -> None:
        if self._streaming != kind:
            self.end_stream()
            self.clear_status()
            self._streaming = kind
        chunk = safe(chunk)
        sys.stdout.write(self.paint("magenta", chunk) if kind == "reasoning" else chunk)
        sys.stdout.flush()

    def text(self, chunk: str) -> None:
        self._stream("text", chunk)

    def reasoning(self, chunk: str) -> None:
        self._stream("reasoning", chunk)

    def end_stream(self) -> None:
        self.clear_status()
        if self._streaming:
            self._streaming = None
            print()

    # --- tools ------------------------------------------------------------

    def tool_call(self, name: str, args: dict, nested: int = 0) -> None:
        summary = ""
        if isinstance(args, dict):
            summary = next(
                (str(args[k]) for k in _SUMMARY_KEYS if args.get(k)), ""
            )
            if not summary and isinstance(args.get("todos"), list):
                summary = f"{len(args['todos'])} items"
        summary = " ".join(safe(summary).split())
        if len(summary) > 70 and not self.verbose:
            summary = summary[:67] + "..."
        mark = "⏺" if self.unicode else "*"
        pad = "    " * nested
        self.line(f"{pad}{self.paint('cyan', mark)} {name}({summary})")

    def tool_result(self, result: str, nested: int = 0) -> None:
        pad = "    " * nested + "  " + ("⎿ " if self.unicode else "> ")
        lines = safe(result).splitlines() or [""]
        failed = result.startswith(("Error", "Permission denied"))
        if self.verbose:
            for row in lines[:RESULT_LINES]:
                self.line(pad + row, "red" if failed else "dim")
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

    def banner(self, rows: list[tuple[str, str]]) -> None:
        tl, tr, bl, br, h, v = "╭╮╰╯─│" if self.unicode else "++++-|"
        room = max(20, shutil.get_terminal_size().columns - 4)
        texts = ["Kri Code"] + [f"{k:<9}{safe(val)}" for k, val in rows]
        texts = [t if len(t) <= room else t[: room - 3] + "..." for t in texts]
        width = max(len(t) for t in texts)
        self.line(tl + h * (width + 2) + tr, "dim")
        for i, text in enumerate(texts):
            body = text.ljust(width)
            if i == 0:
                body = self.paint("bold", body)
            self.line(f"{self.paint('dim', v)} {body} {self.paint('dim', v)}")
        self.line(bl + h * (width + 2) + br, "dim")
