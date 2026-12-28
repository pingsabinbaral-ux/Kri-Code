from pathlib import Path

from .agent import Agent, SYSTEM_PROMPT
from .config import Config
from .context import compact_in_place, estimate_tokens
from .llm import LLM
from .session import Session, SessionStore
from .tools import (
    EditFileTool,
    ListDirTool,
    ReadFileTool,
    Registry,
    RunShellTool,
    SearchTool,
    WriteFileTool,
)


def _ensure_system_prompt(messages: list[dict]) -> None:
    """Ensure `messages` starts with the *current* system prompt."""
    if messages and messages[0].get("role") == "system":
        messages[0] = {"role": "system", "content": SYSTEM_PROMPT}
    else:
        messages.insert(0, {"role": "system", "content": SYSTEM_PROMPT})


def _build_agent(session: Session, llm: LLM, registry: Registry) -> Agent:
    """Construct an Agent whose `.messages` list *is* `session.messages`."""
    _ensure_system_prompt(session.messages)
    agent = Agent(llm, registry)
    agent.messages = session.messages
    return agent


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

    llm = LLM(cfg)
    store = SessionStore(root)

    resumed = False
    session = store.most_recent()
    if session is not None:
        resumed = True
    else:
        session = store.new()

    agent = _build_agent(session, llm, registry)

    print(f"Kri Code — {cfg.model} @ {cfg.base_url}")
    if resumed:
        print(
            f"Resumed session {session.id} ({len(session.messages)} msgs, "
            f"~{estimate_tokens(session.messages)} tokens). "
            "Use /new to start fresh."
        )
    else:
        print("New session.")
    print(
        "Type a message. "
        "/exit quits · /new starts a fresh session · /reset clears context · "
        "/compact shrinks history · /auto toggles approvals · "
        "/sessions lists · /resume <id> loads."
    )

    def save_if_content() -> None:
        nonlocal session
        if len(session.messages) > 1:
            session = store.save(session)

    while True:
        try:
            line = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            save_if_content()
            break
        if not line:
            continue

        if line in ("/exit", "/quit"):
            save_if_content()
            break

        if line == "/auto":
            registry.auto_approve = not registry.auto_approve
            state = "ON" if registry.auto_approve else "OFF"
            print(f"(approval prompts are now {state})")
            continue

        if line == "/compact":
            before = estimate_tokens(agent.messages)
            did = compact_in_place(agent.messages)
            after = estimate_tokens(agent.messages)
            if did:
                print(f"(compacted: {before} -> {after} tokens, "
                      f"{len(agent.messages)} msgs)")
                save_if_content()
            else:
                print(f"(already compact: {before} tokens, "
                      f"{len(agent.messages)} msgs)")
            continue

        if line in ("/new", "/reset"):
            save_if_content()
            session = store.new()
            agent = _build_agent(session, llm, registry)
            print("(new session — saved after the next turn)")
            continue

        if line == "/sessions":
            sessions = store.list()
            if not sessions:
                print("(no saved sessions)")
                continue
            for s in sessions:
                marker = " *" if s.id == session.id else ""
                tok = estimate_tokens(s.messages)
                print(f"  {s.id}  {s.updated_at}  "
                      f"{len(s.messages)} msgs  ~{tok} tok{marker}")
            continue

        if line.startswith("/resume"):
            parts = line.split(maxsplit=1)
            if len(parts) < 2:
                print("Usage: /resume <session-id>")
                continue
            target_id = parts[1].strip()
            target = store.find(target_id)
            if target is None:
                print(f"No session matching '{target_id}'.")
                continue
            save_if_content()
            session = target
            agent = _build_agent(session, llm, registry)
            print(
                f"(resumed {session.id} — {len(session.messages)} msgs, "
                f"~{estimate_tokens(session.messages)} tokens)"
            )
            continue

        if line.startswith("/"):
            print(f"Unknown command: {line}")
            continue

        print()
        print(agent.run(line))
        save_if_content()


if __name__ == "__main__":
    main()