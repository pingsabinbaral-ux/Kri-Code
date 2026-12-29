import json
from pathlib import Path

from .context import (
    compact_in_place,
    context_limit,
    estimate_tokens,
    fit_to_budget,
    over_threshold,
    window_budget,
)
from .limits import Limits, env_int
from .llm import LLM
from .project import FileTracker, format_todos, git_context, load_todos
from .redact import redact
from .skills import format_skill_list, load_skills
from .swarm import Coordinator
from .tools import (
    Registry,
    platform_hint,
)


SYSTEM_PROMPT = f"""You are Kri, a coding agent working inside the user's project.

{platform_hint()}

Use the available tools (read_file, list_dir, search, run_shell, write_file,
edit_file, todo_read, todo_write, use_skill, ask_subagent) to inspect and
modify the codebase.

Tool preference — pick the specialized tool over run_shell when possible:
- Use list_dir instead of 'ls' / 'dir'.
- Use read_file instead of 'cat' / 'type'.
- Use search instead of 'grep' / 'findstr'.
- Use run_shell only for genuine shell tasks: running tests, git commands,
  installing packages, compiling, etc.

Skills:
- Available skills are listed in [Project context]. Call use_skill(name) to
  load a skill's instructions, then follow them.

Subagents:
- Use ask_subagent(task) for scoped questions ("what does X do?") or to
  explore a subdirectory without cluttering the main conversation. The
  subagent has read-only tools and returns only its final reply.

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

MAX_TURNS = 100

PROJECT_PREFIX = "[Project context]"
STALE_PREFIX = "[Stale reads]"


SWARM_PREFIX = "[Swarm mode]"
SWARM_NOTE = SWARM_PREFIX + """
You are the orchestrator. For a task with separate parts, plan the split and
call deploy_agents; agents run in parallel and may use their own subagents.
Agents can message each other on a board; tell them in their tasks when to
share findings.
Handle simple requests yourself without agents. When reports come back, check
them against each other, verify contradictions in the code, and then give one
final answer. Do not repeat the reports verbatim."""


class Agent:
    def __init__(
        self,
        llm: LLM,
        registry: Registry,
        root: Path | None = None,
        tracker: FileTracker | None = None,
        depth: int = 0,
        ui=None,
        limits: Limits | None = None,
        coordinator: Coordinator | None = None,
    ):
        self.coordinator = coordinator or Coordinator(root, limits, ui=ui)
        self.swarm_mode = False
        self.ui = ui
        self.llm = llm
        self.registry = registry
        self.root = root.resolve() if root is not None else None
        self.tracker = tracker
        self.depth = depth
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
            self._remove_context_slots()
            return


        parts: list[str] = []
        git_ctx = git_context(self.root)
        if git_ctx:
            parts.append(git_ctx)
        todos = load_todos(self.root)
        if todos:
            parts.append("[Active todos]")
            parts.append(format_todos(todos))
        skills = load_skills(self.root)
        if skills:
            parts.append("[Available skills — call use_skill(name) to load]")
            parts.append(format_skill_list(skills))

        project_msg = None
        if parts:
            project_msg = {
                "role": "system",
                "content": redact(PROJECT_PREFIX + "\n" + "\n".join(parts), self.root),
            }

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

        self._remove_context_slots()

        insert_at = 1
        if self.swarm_mode:
            self.messages.insert(insert_at, {"role": "system", "content": SWARM_NOTE})
            insert_at += 1
        if project_msg:
            self.messages.insert(insert_at, project_msg)
            insert_at += 1
        if stale_msg:
            self.messages.insert(insert_at, stale_msg)

    def _remove_context_slots(self) -> None:
        """Remove any [Project context] / [Stale reads] system messages."""
        to_remove: list[int] = []
        for i in range(1, len(self.messages)):
            m = self.messages[i]
            if m.get("role") == "system":
                c = str(m.get("content", ""))
                if c.startswith((PROJECT_PREFIX, STALE_PREFIX, SWARM_PREFIX)):
                    to_remove.append(i)
        for i in sorted(to_remove, reverse=True):
            self.messages.pop(i)

    def run_subagent(self, task: str, depth: int = 1) -> str:
        """Run a scoped, read-only subagent and return only its reply."""
        return self.coordinator.run_inline(
            self.llm, task, depth, self.registry.audit)

    def run(self, user_input: str) -> str:
        # Refresh project context + stale reads before anything else, so
        # compaction sees fresh slots and the model gets current state.
        self.coordinator.begin_request()
        self._refresh_system_context()

        safe_input = redact(user_input, self.root)
        if safe_input != user_input:
            print("(a secret in your message was redacted before sending)")
            user_input = safe_input

        # Auto-compact if adding this request would push us over the limit.
        projected = self.messages + [{"role": "user", "content": user_input}]
        if over_threshold(projected):
            before = estimate_tokens(self.messages)
            compact_in_place(self.messages)
            after = estimate_tokens(self.messages)
            print(f"(auto-compacted: {before} -> {after} tokens)")

        self.messages.append({"role": "user", "content": user_input})

        try:
            return self._loop()
        except KeyboardInterrupt as e:
            self._close_interrupted_turn(getattr(e, "partial", ""))
            raise
        finally:
            self.coordinator.end_request()

    def _chat(self):
        if self.ui is None:
            return self.llm.chat(self.messages, self.registry.schema())
        self.ui.wait_start()

        def tick() -> None:
            self.coordinator.service_approvals()
            self.ui.wait_tick()

        try:
            return self.llm.chat(
                self.messages,
                self.registry.schema(),
                on_text=self.ui.text,
                on_reasoning=self.ui.reasoning,
                on_tick=tick,
                on_notice=self.ui.line,
            )
        finally:
            self.ui.end_stream()

    def _close_interrupted_turn(self, partial: str) -> None:
        """Keep the transcript valid: every tool call needs a result."""
        answered = set()
        for m in reversed(self.messages):
            if m.get("role") == "tool":
                answered.add(m.get("tool_call_id"))
                continue
            if m.get("role") == "assistant":
                for call in m.get("tool_calls") or []:
                    if call["id"] not in answered:
                        self.messages.append({
                            "role": "tool",
                            "tool_call_id": call["id"],
                            "content": "Interrupted by user; the call may not "
                                       "have completed.",
                        })
            break
        note = "[interrupted by user]"
        content = f"{partial}\n{note}" if partial else note
        self.messages.append({"role": "assistant", "content": content})

    def _loop(self) -> str:
        for _ in range(env_int("KRI_MAX_TURNS", MAX_TURNS)):
            fit_to_budget(self.messages, window_budget(self.llm, context_limit()))
            msg = self._chat()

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

        note = "(Kri hit the turn limit without finishing.)"
        if self.ui is not None:
            self.ui.line(note, "yellow")
        return note