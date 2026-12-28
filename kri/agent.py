import json
from .context import compact_in_place, estimate_tokens, over_threshold
from .llm import LLM
from .tools import Registry, platform_hint

SYSTEM_PROMPT = f"""You are Kri, a coding agent working inside the user's project.

{platform_hint()}

Use the available tools (read_file, list_dir, search, run_shell, write_file,
edit_file) to inspect and modify the codebase.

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

Be concise. If you don't know something, say so."""

MAX_TURNS = 12


class Agent:
    def __init__(self, llm: LLM, registry: Registry):
        self.llm = llm
        self.registry = registry
        self.messages: list[dict] = [
            {"role": "system", "content": SYSTEM_PROMPT}
        ]

    def run(self, user_input: str) -> str:
        # Auto-compact if adding this request would push us over the limit.
        # The compaction happens BEFORE the user message is appended, so the
        # current request is never inside the compacted region.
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