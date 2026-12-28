from pathlib import Path
from .config import Config
from .llm import LLM
from .tools import (
    Registry,
    ReadFileTool,
    ListDirTool,
    SearchTool,
    RunShellTool,
    WriteFileTool,
    EditFileTool,
)
from .agent import Agent


def main() -> None:
    cfg = Config.from_env()
    if not cfg.api_key:
        print("Set KRI_API_KEY (or OPENAI_API_KEY) first.")
        return

    root = Path.cwd()
    registry = Registry()
    registry.register(ReadFileTool(root))
    registry.register(ListDirTool(root))
    registry.register(SearchTool(root))
    registry.register(RunShellTool(root))
    registry.register(WriteFileTool(root))
    registry.register(EditFileTool(root))

    agent = Agent(LLM(cfg), registry)

    print(f"Kri Code — {cfg.model} @ {cfg.base_url}")
    print(
        "Type a message. "
        "'/exit' quits, '/reset' clears context, '/auto' toggles approvals."
    )
    while True:
        try:
            line = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line:
            continue
        if line in ("/exit", "/quit"):
            break
        if line == "/reset":
            agent = Agent(LLM(cfg), registry)
            print("(context reset)")
            continue
        if line == "/auto":
            registry.auto_approve = not registry.auto_approve
            state = "ON" if registry.auto_approve else "OFF"
            print(f"(approval prompts are now {state})")
            continue
        print()
        print(agent.run(line))


if __name__ == "__main__":
    main()