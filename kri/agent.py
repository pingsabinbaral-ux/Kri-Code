import json
from .llm import LLM
from .tools import Registry

SYSTEM_PROMPT = """You are Kri, a coding agent working inside the user's project.

Use the available tools (read_file, list_dir, search, run_shell) to inspect
the codebase before answering questions.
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
        self.messages.append({"role": "user", "content": user_input})

        for _ in range(MAX_TURNS):
            msg = self.llm.chat(self.messages, self.registry.schema())

            if not msg.tool_calls:
                content = msg.content or ""
                self.messages.append({"role": "assistant", "content": content})
                return content

            # Record the assistant's request to call tools.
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

            # Execute each call and append its result.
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