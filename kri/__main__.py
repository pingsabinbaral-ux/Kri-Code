from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .agent import Agent, PROJECT_PREFIX, STALE_PREFIX, SYSTEM_PROMPT
from .audit import AuditLog
from .config import Config, build_config
from .context import compact_in_place, estimate_tokens
from .llm import LLM
from .project import (
    FileTracker,
    format_todos,
    load_todos,
    save_todos,
)
from .providers import PROVIDERS, provider_name
from .redact import register_secret
from .session import Session, SessionStore
from .state import (
    VALID_THINKING,
    State,
    load_state,
    save_auth,
    save_settings,
    state_dir_display,
)
from .tools import (
    EditFileTool,
    ListDirTool,
    ReadFileTool,
    Registry,
    RunShellTool,
    SearchTool,
    SubagentTool,
    TodoReadTool,
    TodoWriteTool,
    UseSkillTool,
    WriteFileTool,
)


_DYNAMIC_PREFIXES = (PROJECT_PREFIX, STALE_PREFIX)


def _ensure_system_prompt(messages: list[dict]) -> None:
    """Ensure messages[0] is the current primary system prompt.

    Dynamic slots ([Project context], [Stale reads]) are inserted at
    index 1+, so index 0 is normally the primary prompt. If for some
    reason a dynamic slot landed at index 0 (corrupted session, manual
    edit), insert fresh primary ahead of it rather than clobbering.
    """
    if messages and messages[0].get("role") == "system":
        content = str(messages[0].get("content", ""))
        if content.startswith(_DYNAMIC_PREFIXES):
            messages.insert(0, {"role": "system", "content": SYSTEM_PROMPT})
        else:
            messages[0] = {"role": "system", "content": SYSTEM_PROMPT}
    else:
        messages.insert(0, {"role": "system", "content": SYSTEM_PROMPT})


def _build_agent(
    session: Session,
    llm: LLM,
    registry: Registry,
    root: Path,
    tracker: FileTracker,
) -> Agent:
    _ensure_system_prompt(session.messages)
    agent = Agent(llm, registry, root=root, tracker=tracker)
    agent.messages = session.messages
    return agent


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="kri",
        description="Kri Code — a minimal coding agent harness.",
    )
    p.add_argument("--api-key", dest="api_key",
                   help="API key (overrides auth.json and env).")
    p.add_argument("--base-url", dest="base_url",
                   help="Base URL (overrides env and providers).")
    p.add_argument("--model", dest="model",
                   help="Model ID (overrides settings.json and env).")
    p.add_argument("--provider", dest="provider",
                   help="Provider key (e.g. openai, nvidia, groq, ollama).")
    p.add_argument("--thinking", dest="thinking", choices=VALID_THINKING,
                   help="Thinking level (overrides settings.json and env).")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = _parse_args(sys.argv[1:] if argv is None else argv)

    state = load_state()
    cfg = build_config(
        cli_api_key=args.api_key,
        cli_base_url=args.base_url,
        cli_model=args.model,
        cli_provider=args.provider,
        cli_thinking=args.thinking,
        state=state,
    )

    root = Path.cwd()
    tracker = FileTracker(root)

    # Keys Kri knows about are redacted wherever they turn up.
    register_secret(cfg.api_key)
    for provider in state.providers:
        register_secret(state.api_key(provider))

    registry = Registry(root=root, audit=AuditLog(root))
    registry.register(ReadFileTool(root, tracker=tracker))
    registry.register(ListDirTool(root))
    registry.register(SearchTool(root))
    registry.register(RunShellTool(root))
    registry.register(WriteFileTool(root, tracker=tracker))
    registry.register(EditFileTool(root, tracker=tracker))
    registry.register(TodoReadTool(root))
    registry.register(TodoWriteTool(root))

    store = SessionStore(root)
    resumed = False
    session = store.most_recent()
    if session is not None:
        resumed = True
    else:
        session = store.new()

    agent = _build_agent(session, LLM(cfg), registry, root, tracker)

    # Subagent + skill tools. Registered after `agent` exists so the
    # subagent closure captures the current agent — rebinding `agent`
    # on /new or /resume is seen by the closure automatically.
    registry.register(SubagentTool(lambda task: agent.run_subagent(task)))
    registry.register(UseSkillTool(root))

    print(f"Kri Code — {cfg.provider}/{cfg.model} @ {cfg.base_url}")
    if cfg.thinking_level != "off":
        print(f"  thinking: {cfg.thinking_level}")
    if resumed:
        print(
            f"Resumed session {session.id} ({len(session.messages)} msgs, "
            f"~{estimate_tokens(session.messages)} tokens). "
            "Use /new to start fresh."
        )
    else:
        print("New session.")
    if not cfg.api_key:
        print()
        print("No API key configured — type /login to store one, or set")
        print("KRI_API_KEY in .env, or pass --api-key on the command line.")
    print()
    print(
        "Type a message. "
        "/exit quits · /new · /compact · /todo · /login · /model · "
        "/thinking · /status · /auto · /sessions · /resume <id>"
    )

    def save_if_content() -> None:
        nonlocal session
        if len(session.messages) > 1:
            session = store.save(session)

    def refresh_llm() -> None:
        register_secret(cfg.api_key)
        agent.llm = LLM(cfg)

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

        if line == "/login" or line.startswith("/login "):
            _cmd_login(line, state, cfg)
            refresh_llm()
            continue

        if line == "/model" or line.startswith("/model "):
            _cmd_model(line, state, cfg, agent.llm)
            refresh_llm()
            continue

        if line == "/thinking" or line.startswith("/thinking "):
            _cmd_thinking(line, state, cfg)
            refresh_llm()
            continue

        if line == "/status":
            _cmd_status(cfg, session, agent.llm)
            continue

        if line == "/todo":
            print(format_todos(load_todos(root)))
            continue

        if line == "/todo clear":
            save_todos(root, [])
            print("(todos cleared)")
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
            agent = _build_agent(session, LLM(cfg), registry, root, tracker)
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
            target = store.find(parts[1].strip())
            if target is None:
                print(f"No session matching '{parts[1].strip()}'.")
                continue
            save_if_content()
            session = target
            agent = _build_agent(session, LLM(cfg), registry, root, tracker)
            print(f"(resumed {session.id} — {len(session.messages)} msgs, "
                  f"~{estimate_tokens(session.messages)} tokens)")
            continue

        if line == "/auto":
            registry.auto_approve = not registry.auto_approve
            state_str = "ON" if registry.auto_approve else "OFF"
            print(f"(approval prompts are now {state_str})")
            continue

        if line.startswith("/"):
            print(f"Unknown command: {line}")
            continue

        print()
        try:
            reply = agent.run(line)
        except Exception as e:
            err = str(e).lower()
            if any(k in err for k in ("401", "unauthorized", "invalid_api_key",
                                       "authentication")):
                print(f"Auth error from provider: {e}")
                print("Try /login to update your API key, or check --api-key / .env.")
            elif "429" in err or "rate" in err:
                print(f"Rate limited: {e}")
            else:
                print(f"Error: {e}")
            continue
        print(reply)
        save_if_content()


def _cmd_login(line: str, state: State, cfg: Config) -> None:
    parts = line.split(maxsplit=1)
    arg = parts[1].strip() if len(parts) > 1 else None
    if arg and arg.startswith("@"):
        arg = arg[1:].strip()

    if arg and arg not in PROVIDERS:
        print(f"Unknown provider '{arg}'. Valid: {', '.join(PROVIDERS.keys())}")
        return

    if not arg:
        print("Available providers:")
        for key, info in PROVIDERS.items():
            mark = " ✓" if state.api_key(key) else ""
            print(f"  {key:10s} {info['name']}{mark}")
        print()
        default = cfg.provider
        arg = input(f"Provider [{default}]: ").strip() or default
        if arg not in PROVIDERS:
            print(f"Unknown provider '{arg}'.")
            return

    provider = arg
    if state.api_key(provider):
        resp = input(
            f"A key is already stored for {provider}. Replace? [y/N]: "
        ).strip().lower()
        if resp not in ("y", "yes"):
            print("(cancelled)")
            return

    key = input("API key: ").strip()
    if not key:
        print("(cancelled)")
        return

    old_provider = cfg.provider
    state.set_api_key(provider, key)
    save_auth(state)

    if provider != old_provider:
        info = PROVIDERS[provider]
        state.default_provider = provider
        state.default_model = info["fallback_model"]
        cfg.provider = provider
        cfg.api_key = key
        cfg.base_url = info["base_url"]
        cfg.model = info["fallback_model"]
        save_settings(state)
        print(f"(logged in to {provider} — model {cfg.model})")
        print("(run /model to pick a different model from the live list)")
    else:
        cfg.api_key = key
        print(f"(key updated for {provider})")


def _cmd_model(line: str, state: State, cfg: Config, llm: LLM) -> None:
    parts = line.split(maxsplit=1)
    arg = parts[1].strip() if len(parts) > 1 else None

    if not arg:
        ids, err = llm.list_models()
        if err:
            print(f"Could not list models from {cfg.base_url}: {err}")
            print(f"Current model: {cfg.model}")
            print("Type /model <model-id> to switch anyway.")
            return
        if not ids:
            print(f"{provider_name(cfg.provider)} returned an empty model list.")
            print(f"Current model: {cfg.model}")
            print("Type /model <model-id> to switch anyway.")
            return
        print(f"Models at {cfg.provider} ({cfg.base_url}):")
        for mid in ids:
            mark = " *" if mid == cfg.model else ""
            print(f"  {mid}{mark}")
        print()
        print("Usage: /model <model-id>    |    /model @<provider>")
        return

    if arg.startswith("@"):
        new_provider = arg[1:].strip()
        if new_provider not in PROVIDERS:
            print(f"Unknown provider '{new_provider}'.")
            return
        info = PROVIDERS[new_provider]
        state.default_provider = new_provider
        state.default_model = info["fallback_model"]
        cfg.provider = new_provider
        cfg.base_url = info["base_url"]
        cfg.model = info["fallback_model"]
        save_settings(state)
        print(f"(provider → {new_provider}, model → {cfg.model})")
        print("(run /model to list live models for this provider)")
        return

    state.default_model = arg
    cfg.model = arg
    save_settings(state)
    print(f"(model → {arg})")


def _cmd_thinking(line: str, state: State, cfg: Config) -> None:
    parts = line.split(maxsplit=1)
    arg = parts[1].strip().lower() if len(parts) > 1 else None

    if not arg:
        print(f"Current thinking level: {cfg.thinking_level}")
        print(f"Valid: {', '.join(VALID_THINKING)}")
        return

    if arg not in VALID_THINKING:
        print(f"Invalid thinking level '{arg}'. Valid: {', '.join(VALID_THINKING)}")
        return

    state.default_thinking = arg
    cfg.thinking_level = arg
    save_settings(state)

    if arg == "off":
        print("(thinking → off)")
    else:
        print(f"(thinking → {arg} — sent as reasoning_effort via extra_body)")
        print("(if the model rejects it, Kri will fall back automatically)")


def _cmd_status(cfg: Config, session: Session, llm: LLM) -> None:
    print(f"Provider:     {cfg.provider} ({provider_name(cfg.provider)})")
    print(f"Model:        {cfg.model}")
    print(f"Base URL:     {cfg.base_url}")
    thinking_note = ""
    if cfg.thinking_level != "off" and not llm.can_think():
        thinking_note = "  (model rejected — not being sent)"
    print(f"Thinking:     {cfg.thinking_level}{thinking_note}")

    key = cfg.api_key
    if key:
        masked = (
            key[:4] + "..." + key[-4:] if len(key) > 8 else "***"
        )
        print(f"API key:      {masked}")
    else:
        print("API key:      (not set — use /login)")

    print(f"State dir:    {state_dir_display()}")
    sid = session.id or "(new, unsaved)"
    print(f"Session:      {sid}  ({len(session.messages)} msgs, "
          f"~{estimate_tokens(session.messages)} tok)")


if __name__ == "__main__":
    main()