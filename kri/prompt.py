"""Reading the user's input: history, completion, multiline.

Uses prompt_toolkit on a real terminal and plain input() otherwise (pipes,
or if prompt_toolkit isn't installed).
"""

from __future__ import annotations

import sys
from pathlib import Path

from .providers import PROVIDERS
from .redact import redact
from .state import STATE_DIR, VALID_THINKING

COMMANDS = {
    "/help": "show this list",
    "/exit": "save the session and leave (also /quit)",
    "/new": "start a fresh session (also /reset)",
    "/sessions": "list saved sessions",
    "/resume": "load a session: /resume <id>",
    "/compact": "shrink older context",
    "/todo": "show todos; /todo clear empties them",
    "/login": "store an API key: /login [provider]",
    "/model": "list/search models, or switch: /model <number|id> | ?<text> | @<provider>",
    "/thinking": "off, low, medium or high",
    "/status": "mode, models, agents, key and session",
    "/swarm": "switch to swarm mode (asks which models)",
    "/single": "switch back to single-agent mode",
    "/auto": "toggle approval prompts for this session",
    "/verbose": "toggle full tool output (on by default)",
    "/agents": "agent tree and limits: /agents max <n> | depth <n>",
    "/board": "messages the swarm agents sent each other",
}


def complete(text: str, root: Path, session_ids=lambda: []) -> tuple[str, list[str]]:
    """Return (word being completed, candidates) for text before the cursor."""
    word = "" if not text or text[-1].isspace() else text.split()[-1]
    if text.startswith("/") and " " not in text:
        return text, [c for c in COMMANDS if c.startswith(text)]

    command = text.split(" ", 1)[0]
    options = None
    if command == "/thinking":
        options = list(VALID_THINKING)
    elif command == "/login":
        options = list(PROVIDERS)
    elif command == "/model":
        options = [f"@{p}" for p in PROVIDERS]
    elif command == "/resume":
        options = session_ids()
    elif command == "/agents":
        options = ["max", "depth"]
    elif command == "/todo":
        options = ["clear"]
    if options is not None:
        return word, [o for o in options if o.startswith(word)]

    # File paths, inside the project only.
    head, slash, tail = word.replace("\\", "/").rpartition("/")
    folder = (root / (head or ".")).resolve()
    if folder != root and root not in folder.parents:
        return word, []
    try:
        children = sorted(folder.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return word, []
    found = []
    for child in children:
        name = child.name
        if name == ".git" or not name.lower().startswith(tail.lower()):
            continue
        if name.startswith(".") and not tail.startswith("."):
            continue
        found.append(head + slash + name + ("/" if child.is_dir() else ""))
    return word, found


def _plain_reader():
    def read(prompt: str = "> ") -> str:
        lines = [input("\n" + prompt)]
        while lines[-1].endswith("\\"):
            lines[-1] = lines[-1][:-1]
            lines.append(input(". "))
        return "\n".join(lines)

    return read


def make_reader(root: Path, session_ids=lambda: []):
    """Return a function that reads one (possibly multiline) message."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return _plain_reader()
    try:
        from prompt_toolkit import PromptSession
        from prompt_toolkit.completion import Completer, Completion
        from prompt_toolkit.history import FileHistory
        from prompt_toolkit.key_binding import KeyBindings
    except ImportError:
        print("(install prompt_toolkit for history and tab completion)")
        return _plain_reader()

    class KriCompleter(Completer):
        def get_completions(self, document, complete_event):
            word, found = complete(document.text_before_cursor, root, session_ids)
            for item in found:
                yield Completion(item, start_position=-len(word))

    class RedactedHistory(FileHistory):
        def store_string(self, string: str) -> None:
            super().store_string(redact(string, root))

    keys = KeyBindings()

    @keys.add("enter")
    def submit(event):
        buffer = event.current_buffer
        if buffer.document.text_before_cursor.endswith("\\"):
            buffer.delete_before_cursor(1)
            buffer.insert_text("\n")
        else:
            buffer.validate_and_handle()

    @keys.add("c-j")
    def newline(event):
        event.current_buffer.insert_text("\n")

    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        session = PromptSession(
            history=RedactedHistory(str(STATE_DIR / "history")),
            completer=KriCompleter(),
            complete_while_typing=False,
            multiline=True,
            prompt_continuation=". ",
            key_bindings=keys,
        )
    except Exception as e:  # unusual terminals, e.g. mintty without winpty
        print(f"(line editing unavailable: {type(e).__name__})")
        return _plain_reader()

    def read(prompt: str = "> ") -> str:
        print()
        return session.prompt([("ansigreen bold", prompt)])

    return read
