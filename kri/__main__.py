from pathlib import Path
from .config import Config
from .llm import LLM
from .tools import Registry, ReadFileTool, ListDirTool, SearchTool, RunShellTool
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

    agent = Agent(LLM(cfg), registry)

    print(f"Kri Code — {cfg.model} @ {cfg.base_url}")
    print("Type a message. '/exit' quits, '/reset' clears context.")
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
        print()
        print(agent.run(line))


if __name__ == "__main__":
    main()