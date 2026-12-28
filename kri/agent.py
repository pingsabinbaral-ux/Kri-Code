import json
from pathlib import Path

from .context import compact_in_place, estimate_tokens, over_threshold
from .llm import LLM
from .project import FileTracker, format_todos, git_context, load_todos
from .tools import Registry, platform_hint


SYSTEM_PROMPT = f"""You are Kri, a coding agent working inside the user's project.

{platform_hint()}

Use the available tools (read_file, list_dir, search, run_shell, write_file,
edit_file, todo_read, todo_write) to inspect and modify the codebase.

Tool preference — pick the specialized tool over run_shell when possible:
- Use list_dir instead of 'ls' / 'dir'.
- Use read_file instead of 'cat' / 'type'.
- Use search instead of 'grep' / 'findstr'.
- Use run_shell only for genuine shell tasks: running tests, git commands,
  installing packages, compiling, etc.

Rules:
- All paths are relative to the project root.
- Read a file before editing it unless you already know its contents.
- Prefer edit_file for partial changes; use write_file for new files or full
  rewrites.
- write_file, edit_file, and run_shell will prompt the user for approval.
  If the user declines, you will receive a string starting with
  "Permission denied by user" — do not retry blindly; propose a different
  approach or ask the user what to do.
- If a shell command fails with "not recognized" / "command not found",
  do not retry the same command — switch to the platform-appropriate tool
  or command.
- When the user asks for a multi-step task, plan it with todo_write first,
  then update the list as you complete each step. todo_read shows you the
  current list — use it to check your progress.
- If a [Stale reads] note appears, re-read those files before relying on
  their contents.

Be concise. If you don't know something, say so."""

MAX_TURNS = 12

PROJECT_PREFIX = "[Project context]"
STALE_PREFIX = "[Stale reads]"


class Agent:
    def __init__(
        self,
        llm: LLM,
        registry: Registry,
        root: Path | None = None,
        tracker: FileTracker | None = None,
    ):
        self.llm = llm
        self.registry = registry
        self.root = root.resolve() if root is not None else None
        self.tracker = tracker
        self.messages: list[dict] = [
            {"role": "system", "content": SYSTEM_PROMPT}
        ]

    def _refresh_system_context(self) -> None:
        """Refresh the [Project context] and [Stale reads] slots in place.

        These slots live right after the primary system prompt (index 1+).
        They're matched by content prefix and rebuilt each turn — remove
        then re-insert at index 1 so ordering is always
        [primary, project_ctx?, stale?, conversation...].
        """
        if self.root is None:
            # No project root → can't produce context. Still remove old
            # slots if any exist (e.g. resumed session from a different
            # Agent configuration).
            self._remove_context_slots()
            return

        # Build the [Project context] message.
        parts: list[str] = []
        git_ctx = git_context(self.root)
        if git_ctx:
            parts.append(git_ctx)
        todos = load_todos(self.root)
        if todos:
            parts.append("[Active todos]")
            parts.append(format_todos(todos))

        project_msg = None
        if parts:
            project_msg = {
                "role": "system",
                "content": PROJECT_PREFIX + "\n" + "\n".join(parts),
            }

        # Build the [Stale reads] message (only when there are stale files).
        stale_msg = None
        if self.tracker is not None:
            stale = self.tracker.stale_paths()
            if stale:
                lines = [
                    STALE_PREFIX,
                    "These files were read earlier in this session but have "
                    "changed on disk since:",
                ]
                for p in stale:
                    lines.append(f"  - {p}")
                lines.append("Re-read them before relying on their contents.")
                stale_msg = {"role": "system", "content": "\n".join(lines)}

        # Remove any existing slots, then re-insert after the primary prompt.
        self._remove_context_slots()

        insert_at = 1
        if project_msg:
            self.messages.insert(insert_at, project_msg)
            insert_at += 1
        if stale_msg:
            self.messages.insert(insert_at, stale_msg)

    def _remove_context_slots(self) -> None:
        """Remove any [Project context] / [Stale reads] system messages."""
        to_remove: list[int] = []
        # Skip index 0 — that's the primary system prompt.
        for i in range(1, len(self.messages)):
            m = self.messages[i]
            if m.get("role") == "system":
                c = str(m.get("content", ""))
                if c.startswith(PROJECT_PREFIX) or c.startswith(STALE_PREFIX):
                    to_remove.append(i)
        for i in sorted(to_remove, reverse=True):
            self.messages.pop(i)

    def run(self, user_input: str) -> str:
        # Refresh project context + stale reads before anything else, so
        # compaction sees fresh slots and the model gets current state.
        self._refresh_system_context()

        # Auto-compact if adding this request would push us over the limit.
        projected = self.messages + [{"role": "user", "content": user_input}]
        if over_threshold(projected):
            before = estimate_tokens(self.messages)
            compact_in_place(self.messages)
            after = estimate_tokens(self.messages)
            print(f"(auto-compacted: {before} -> {after} tokens)")

        self.messages.append({"role": "user", "content": user_input})

        for _ in range(MAX_TURNS):
            msg = self.llm.chat(self.messages, self.registry.schema())

            if not msg.tool_calls:
                content = msg.content or ""
                self.messages.append({"role": "assistant", "content": content})
                return content

            self.messages.append({
                "role": "assistant",
                "content": msg.content or "",
                "tool_calls": [
                    {
                        "id": c.id,
                        "type": "function",
                        "function": {
                            "name": c.function.name,
                            "arguments": c.function.arguments,
                        },
                    }
                    for c in msg.tool_calls
                ],
            })

            for call in msg.tool_calls:
                try:
                    args = json.loads(call.function.arguments or "{}")
                except json.JSONDecodeError:
                    result = "Error: could not parse tool arguments as JSON."
                else:
                    result = self.registry.run(call.function.name, args)

                self.messages.append({
                    "role": "tool",
                    "tool_call_id": call.id,
                    "content": str(result),
                })

        return "(Kri hit the turn limit without finishing.)"