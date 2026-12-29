"""Syntax highlighting with Pygments, plus styling for shell commands.

Uses the terminal's own 16 colors, so it follows the user's theme. Set
KRI_THEME=light on a light background.
"""

from __future__ import annotations

import os
import re

try:
    from pygments import highlight as _highlight
    from pygments.formatters.terminal import TerminalFormatter
    from pygments.lexers import get_lexer_by_name, get_lexer_for_filename
    from pygments.util import ClassNotFound
except ImportError:  # output is simply not highlighted
    _highlight = None

_ALIASES = {
    "sh": "bash", "shell": "bash", "zsh": "bash", "cmd": "batch",
    "ps1": "powershell", "pwsh": "powershell", "ts": "typescript",
    "js": "javascript", "py": "python", "yml": "yaml",
}


_SHELL_LANGUAGES = {"bash", "powershell", "batch", "console"}


def _run(code: str, lexer) -> str:
    theme = "light" if os.environ.get("KRI_THEME") == "light" else "dark"
    return _highlight(code, lexer, TerminalFormatter(bg=theme))


def highlight_code(code: str, language: str = "", filename: str = "") -> str:
    """Return `code` with ANSI colors, keeping the same number of lines."""
    name = language.strip().lower()
    if _ALIASES.get(name, name) in _SHELL_LANGUAGES:
        # Pygments leaves flags and program names plain; ours does not.
        return "\n".join(
            f"\x1b[90m{line}\x1b[0m" if line.lstrip().startswith("#")
            else highlight_command(line)
            for line in code.split("\n")
        )
    if _highlight is None or not code:
        return code
    options = {"stripnl": False, "ensurenl": False}
    try:
        if language:
            lexer = get_lexer_by_name(_ALIASES.get(name, name), **options)
        else:
            lexer = get_lexer_for_filename(filename, **options)
    except ClassNotFound:
        return code
    return _run(code, lexer)


_TOKEN = re.compile(r"""\s+|"(?:\\.|[^"\\])*"|'[^']*'|&&|\|\||[|;&<>]+|[^\s"'|;&<>]+|.""")


def highlight_command(command: str) -> str:
    """Program bold green, flags yellow, strings cyan, arguments green."""
    out, expect_program = [], True
    for token in _TOKEN.findall(command):
        if token.isspace():
            out.append(token)
            continue
        if re.fullmatch(r"&&|\|\||[|;&<>]+", token):
            code, expect_program = "37", not token.startswith(("<", ">"))
        elif expect_program:
            code, expect_program = "1;32", False
        elif token.startswith("-"):
            code = "33"
        elif token[0] in "\"'":
            code = "36"
        else:
            code = "32"
        out.append(f"\x1b[{code}m{token}\x1b[0m")
    return "".join(out)
