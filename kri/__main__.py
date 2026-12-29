from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

from .agent import (
    Agent,
    MAX_TURNS,
    PROJECT_PREFIX,
    STALE_PREFIX,
    SWARM_PREFIX,
    SYSTEM_PROMPT,
)
from .audit import AuditLog
from .config import Config, build_config
from .context import compact_in_place, context_limit, estimate_tokens
from .limits import MAX_AGENTS, MAX_DEPTH, Limits, SwarmLimits, env_int
from .llm import LLM
from .project import (
    FileTracker,
    _run_git,
    format_todos,
    load_todos,
    save_todos,
)
from .prompt import COMMANDS, make_reader
from .models import ModelPicker, config_for, show_ref
from .providers import PROVIDERS, provider_name
from .redact import redact_messages, register_secret
from .session import Session, SessionStore
from .swarm import Coordinator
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
from .ui import UI


_DYNAMIC_PREFIXES = (PROJECT_PREFIX, STALE_PREFIX, SWARM_PREFIX)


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
    ui: UI | None = None,
    coordinator: Coordinator | None = None,
) -> Agent:
    _ensure_system_prompt(session.messages)
    redact_messages(session.messages, root)  # older sessions may hold secrets
    agent = Agent(llm, registry, root=root, tracker=tracker, ui=ui,
                  coordinator=coordinator)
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
    p.add_argument("--quiet", action="store_true",
                   help="Collapse tool output to one line.")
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

    root = Path.cwd().resolve()
    ui = UI(verbose=not args.quiet)
    defaults = Limits()
    limits = Limits(
        depth=state.agent_depth or defaults.depth,
        max_agents=state.max_agents or defaults.max_agents,
    ).clamp()
    tracker = FileTracker(root)

    # Keys Kri knows about are redacted wherever they turn up.
    register_secret(cfg.api_key)
    for provider in state.providers:
        register_secret(state.api_key(provider))

    registry = Registry(root=root, audit=AuditLog(root), ui=ui)
    registry.register(ReadFileTool(root, tracker=tracker))
    registry.register(ListDirTool(root))
    registry.register(SearchTool(root))
    registry.register(RunShellTool(root, on_progress=ui.progress))
    registry.register(WriteFileTool(root, tracker=tracker))
    registry.register(EditFileTool(root, tracker=tracker))
    registry.register(TodoReadTool(root))
    registry.register(TodoWriteTool(root))

    coordinator = Coordinator(root, limits, SwarmLimits.from_env(), ui=ui)
    coordinator.main_registry = registry
    registry.write_owner = coordinator.owner_of

    store = SessionStore(root)
    resumed = False
    session = store.most_recent()
    if session is not None:
        resumed = True
    else:
        session = store.new()

    agent = _build_agent(session, LLM(cfg), registry, root, tracker, ui, coordinator)

    # Subagent + skill tools. Registered after `agent` exists so the
    # subagent closure captures the current agent — rebinding `agent`
    # on /new or /resume is seen by the closure automatically.
    registry.register(SubagentTool(lambda task: agent.run_subagent(task)))
    registry.register(UseSkillTool(root))

    rc, branch = _run_git(["symbolic-ref", "--short", "HEAD"], root)
    rows = [
        ("mode", "single (/swarm for swarm mode)"),
        ("model", f"{cfg.provider}/{cfg.model}"),
        ("cwd", str(root)),
        ("branch", branch.strip() if rc == 0 else "(none)"),
    ]
    if cfg.thinking_level != "off":
        rows.append(("thinking", cfg.thinking_level))
    ui.banner(rows)
    if resumed:
        print(
            f"Resumed session {session.id} ({len(session.messages)} msgs, "
            f"~{estimate_tokens(session.messages)} tokens). "
            "Use /new to start fresh."
        )
    print("Type a message, or /help. Ctrl+J or a trailing \\ adds a line.")

    if not cfg.api_key and cfg.provider != "ollama":
        _onboard(state, cfg, ui)
        register_secret(cfg.api_key)
        agent.llm = LLM(cfg)

    swarm_models: dict = {}

    def set_single_mode() -> None:
        agent.swarm_mode = False
        for name in ("deploy_agents", "wait_agents", "cancel_agents",
                     "post_message", "read_board"):
            registry.unregister(name)
        registry.register(SubagentTool(lambda task: agent.run_subagent(task)))
        coordinator.llms = {}

    def apply_mode() -> None:
        """(Re)build what depends on the mode and the current config."""
        if not swarm_models:
            agent.llm = LLM(cfg)
            set_single_mode()
            return
        llms = {role: LLM(config_for(ref, cfg, state))
                for role, ref in swarm_models.items()}
        agent.llm = llms["orchestrator"]
        coordinator.llms = llms
        agent.swarm_mode = True
        registry.unregister("ask_subagent")
        for tool in coordinator.deploy_tools(None, registry.audit):
            registry.register(tool)

    def enter_swarm() -> None:
        previous = {k: v for k, v in swarm_models.items() if k != "orchestrator"}
        ui.line()
        ui.banner([("setup", "choose models; Ctrl+C to stay in the current mode")],
                  title="KRI SWARM CONFIGURATION")
        try:
            chosen = ModelPicker(cfg, state).run(previous)
        except (EOFError, KeyboardInterrupt):
            print("\n(swarm setup cancelled)")
            return
        swarm_models.clear()
        swarm_models.update(chosen)
        apply_mode()
        limit = coordinator.swarm
        ui.line(f"[KRI] Swarm mode on. Orchestrator {show_ref(chosen['orchestrator'])}, "
                f"agents {show_ref(chosen['agent'])}, "
                f"subagents {show_ref(chosen['subagent'])}.", "magenta")
        ui.line(f"Up to {limit.parallel} parallel agents, {limit.per_agent} subagents "
                f"each, {limit.concurrency} working at once, depth {limits.depth}. "
                "/single to leave.", "dim")

    if os.environ.get("KRI_MODE", "").strip().lower() == "swarm":
        enter_swarm()

    read = make_reader(root, lambda: [s.id for s in store.list()])
    armed = False  # True after a Ctrl+C: the next one exits

    def save_if_content() -> None:
        nonlocal session
        if len(session.messages) > 1:
            session = store.save(session)

    def refresh_llm() -> None:
        register_secret(cfg.api_key)
        apply_mode()

    def follow_model_change(before: tuple[str, str]) -> None:
        """/model and /login also move the swarm orchestrator."""
        if swarm_models and (cfg.provider, cfg.model) != before:
            swarm_models["orchestrator"] = (cfg.provider, cfg.model)

    while True:
        try:
            line = read("[swarm] > " if swarm_models else "> ").strip()
        except EOFError:
            print()
            save_if_content()
            break
        except KeyboardInterrupt:
            if armed:
                save_if_content()
                break
            armed = True
            print("(press Ctrl+C again to exit)")
            continue
        if not line:
            continue
        armed = False

        if line in ("/exit", "/quit"):
            save_if_content()
            break

        try:
            if line == "/login" or line.startswith("/login "):
                before = (cfg.provider, cfg.model)
                _cmd_login(line, state, cfg)
                follow_model_change(before)
                refresh_llm()
                continue

            if line == "/model" or line.startswith("/model "):
                before = (cfg.provider, cfg.model)
                _cmd_model(line, state, cfg, agent.llm)
                follow_model_change(before)
                refresh_llm()
                continue

            if line == "/thinking" or line.startswith("/thinking "):
                _cmd_thinking(line, state, cfg)
                refresh_llm()
                continue

            if line == "/swarm":
                enter_swarm()
                continue

            if line == "/single":
                swarm_models.clear()
                apply_mode()
                ui.line("[KRI] Single-agent mode.", "magenta")
                continue

            if line == "/status":
                print(f"Mode:         {'swarm' if swarm_models else 'single'}")
                for role, ref in swarm_models.items():
                    print(f"  {role:<14}{show_ref(ref)}")
                print(f"Agents:       {coordinator.active_count()} active, "
                      f"{len(coordinator.records)} in the last run")
                if swarm_models:
                    limit = coordinator.swarm
                    print(f"Swarm limits: {limit.parallel} parallel, {limit.per_agent} "
                          f"subagents each, {limit.concurrency} at once, "
                          f"{limit.total} total, turns {limit.agent_turns}/"
                          f"{limit.subagent_turns}")
                _cmd_status(cfg, session, agent.llm)
                print(f"Limits:       context {context_limit()} tokens, "
                      f"{env_int('KRI_MAX_TURNS', MAX_TURNS)} turns, "
                      f"{limits.max_agents} subagents, depth {limits.depth}")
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
                agent = _build_agent(session, LLM(cfg), registry, root, tracker, ui, coordinator)
                apply_mode()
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
                agent = _build_agent(session, LLM(cfg), registry, root, tracker, ui, coordinator)
                apply_mode()
                print(f"(resumed {session.id} — {len(session.messages)} msgs, "
                      f"~{estimate_tokens(session.messages)} tokens)")
                continue

            if line == "/auto":
                registry.auto_approve = not registry.auto_approve
                state_str = "ON" if registry.auto_approve else "OFF"
                print(f"(approval prompts are now {state_str})")
                continue
        except KeyboardInterrupt:
            print("\n(cancelled)")
            armed = True
            continue

        if line == "/help":
            for name, about in COMMANDS.items():
                print(f"  {name:<11}{about}")
            continue

        if line == "/board":
            posts = coordinator.board.history()
            for post in posts:
                ui.line(post.line(), "cyan")
            if not posts:
                print("(no messages on the board)")
            continue

        if line == "/agents" or line.startswith("/agents "):
            if line == "/agents":
                ui.line(coordinator.tree(), "cyan")
            _cmd_agents(line, state, limits)
            continue

        if line == "/verbose":
            ui.verbose = not ui.verbose
            print(f"(full tool output is now {'ON' if ui.verbose else 'OFF'})")
            continue

        if line.startswith("/"):
            print(f"Unknown command: {line}  (try /help)")
            continue

        print()
        try:
            agent.run(line)
        except KeyboardInterrupt:
            ui.line("(cancelled)", "yellow")
            armed = True
        except Exception as e:
            ui.error(_explain(e, cfg))
        save_if_content()


def _explain(e: Exception, cfg: Config) -> str:
    """Turn a provider error into something the user can act on."""
    kind = type(e).__name__
    text = str(e).lower()
    if kind == "APITimeoutError" or "timed out" in text:
        return (f"{cfg.model} timed out. Try again, or pick another model "
                "with /model.")
    if kind == "AuthenticationError" or any(
        k in text for k in ("401", "unauthorized", "invalid_api_key")
    ):
        return (f"Auth error from {cfg.provider}: {e}\nRun /login, or check "
                "--api-key, ~/.kri/auth.json and your .env file.")
    if kind == "APIConnectionError":
        return (f"Could not reach {cfg.base_url}. Check your network and the "
                "base URL (KRI_BASE_URL or --base-url).")
    if kind == "NotFoundError":
        return f"Not found: {e}\nThe model may not exist; see /model."
    if kind == "RateLimitError" or "429" in text:
        return f"Rate limited: {e}\nWait a moment, or switch with /model."
    return f"Error ({kind}): {e}"


def _onboard(state: State, cfg: Config, ui: UI) -> None:
    ui.line()
    ui.line("No API key configured yet.", "yellow")
    ui.line("Use /login, set KRI_API_KEY in .env, or pass --api-key.")
    if not sys.stdin.isatty():
        return
    try:
        if input("Set one up now? [Y/n]: ").strip().lower() in ("", "y", "yes"):
            _cmd_login("/login", state, cfg)
    except (EOFError, KeyboardInterrupt):
        print()


def _cmd_agents(line: str, state: State, limits: Limits) -> None:
    parts = line.split()
    if len(parts) == 3 and parts[1] in ("max", "depth") and parts[2].isdigit():
        if parts[1] == "max":
            limits.max_agents = int(parts[2])
        else:
            limits.depth = int(parts[2])
        limits.clamp()
        state.max_agents, state.agent_depth = limits.max_agents, limits.depth
        save_settings(state)
    elif len(parts) != 1:
        print("Usage: /agents | /agents max <n> | /agents depth <n>")
        return
    print(f"Subagents per request: {limits.max_agents} (1-{MAX_AGENTS})")
    print(f"Nesting depth:         {limits.depth} (1-{MAX_DEPTH})")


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

    prompt = "API key (hidden): "
    key = (getpass.getpass(prompt) if sys.stdin.isatty() else input(prompt)).strip()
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

    if not arg or arg.isdigit() or arg.startswith("?"):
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
        if arg and arg.isdigit():
            if not 1 <= int(arg) <= len(ids):
                print(f"Choose 1-{len(ids)}.")
                return
            arg = ids[int(arg) - 1]
        else:
            text = arg[1:].strip().lower() if arg else ""
            shown = [(i, m) for i, m in enumerate(ids, 1) if text in m.lower()]
            if not shown:
                print(f"No model at {cfg.provider} matches '{text}'.")
                return
            print(f"Models at {cfg.provider} ({len(shown)} of {len(ids)}):")
            for number, mid in shown:
                mark = " *" if mid == cfg.model else ""
                print(f"  {number:>4}. {mid}{mark}")
            print()
            print("Usage: /model <number or id>  |  /model ?<text>  "
                  "|  /model @<provider>")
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