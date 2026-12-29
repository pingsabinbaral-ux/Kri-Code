"""Choosing models for swarm mode.

Choices come from the providers Kri already knows and can use, and from
each provider's live `/v1/models` list. There is no built-in catalog.

A model reference is `model-id` (current provider) or `provider:model-id`.
The prefix counts only when it names a known provider, because some ids
contain a colon (`llama3.1:8b`).
"""

from __future__ import annotations

import os

from .config import Config
from .llm import LLM
from .providers import PROVIDERS, base_url_for, env_key_for, fallback_model
from .redact import register_secret
from .state import State

PAGE_SIZE = 20


def parse_ref(ref: str, current: str) -> tuple[str, str]:
    head, sep, tail = ref.strip().partition(":")
    if sep and head in PROVIDERS and tail:
        return head, tail
    return current, ref.strip()


def show_ref(ref: tuple[str, str]) -> str:
    return f"{ref[0]}:{ref[1]}"


def _key_for(provider: str, cfg: Config, state: State) -> str:
    if provider == cfg.provider:
        return cfg.api_key
    return (state.api_key(provider)
            or os.environ.get(env_key_for(provider) or "") or "")


def usable_providers(cfg: Config, state: State) -> list[str]:
    """The current provider first, then any other with a key."""
    others = [p for p in PROVIDERS
              if p != cfg.provider and _key_for(p, cfg, state)]
    return [cfg.provider, *others]


def config_for(ref: tuple[str, str], cfg: Config, state: State) -> Config:
    provider, model = ref
    key = _key_for(provider, cfg, state)
    register_secret(key)
    return Config(
        api_key=key,
        base_url=cfg.base_url if provider == cfg.provider
        else base_url_for(provider),
        model=model,
        provider=provider,
        thinking_level=cfg.thinking_level,
    )


def live_models(provider: str, cfg: Config, state: State):
    return LLM(config_for((provider, cfg.model), cfg, state)).list_models()


class ModelPicker:
    def __init__(self, cfg: Config, state: State, ask=input, out=print,
                 lister=None):
        self.cfg, self.state, self.ask, self.out = cfg, state, ask, out
        lister = lister or (lambda p: live_models(p, cfg, state))
        self.providers = usable_providers(cfg, state)
        self.available: dict[str, list[str]] = {}
        for provider in self.providers:
            ids, error = lister(provider)
            if error:
                out(f"(could not list models for {provider}; "
                    "you can still type an id)")
            self.available[provider] = ids

    def check(self, ref: tuple[str, str]) -> str | None:
        """Why `ref` can't be used, or None."""
        provider, model = ref
        if provider not in self.providers:
            return f"no API key for '{provider}' (use /login {provider})"
        ids = self.available.get(provider)
        if ids and model not in ids and ref != (self.cfg.provider, self.cfg.model):
            return f"'{model}' is not in {provider}'s model list"
        return None

    def configured(self, name: str) -> tuple[str, str] | None:
        value = os.environ.get(name, "").strip()
        if not value:
            return None
        ref = parse_ref(value, self.cfg.provider)
        problem = self.check(ref)
        if problem:
            self.out(f"(ignoring {name}: {problem})")
            return None
        return ref

    def choices(self, *first) -> list[tuple[str, str]]:
        """Every model on offer: `first`, the current one, then each list."""
        current = (self.cfg.provider, self.cfg.model)
        found = [r for r in first if r] + [current]
        for provider in self.providers:
            ids = self.available.get(provider) or []
            if not ids and provider != self.cfg.provider:
                found.append((provider, fallback_model(provider)))
            found += [(provider, m) for m in ids]
        return list(dict.fromkeys(found))

    def _show(self, view: list, page: int, default: tuple[str, str],
              extra: str | None) -> None:
        start = page * PAGE_SIZE
        for i, ref in enumerate(view[start:start + PAGE_SIZE], start + 1):
            note = "  (default)" if ref == default else ""
            self.out(f"  {i}. {show_ref(ref)}{note}")
        if extra:
            self.out(f"  s. {extra}")
        pages = (len(view) - 1) // PAGE_SIZE + 1
        if pages > 1:
            self.out(f"Page {page + 1}/{pages} ({len(view)} models): "
                     "n next, p previous.")
        self.out("Number or model id to choose, any text to search, "
                 "'all' for the full list, Enter for the default.")

    def pick(self, title: str, default: tuple[str, str],
             extra: str | None = None) -> tuple[str, str]:
        options = self.choices(default)
        if len(options) == 1:
            self.out(f"{title}: {show_ref(options[0])} (the only model available)")
            return options[0]
        self.out(f"\n{title}:")
        view, page = options, 0
        self._show(view, page, default, extra)

        while True:
            answer = self.ask("> ").strip()
            word = answer.lower()
            if not answer or (extra and word == "s"):
                return default
            if word in ("n", "p"):
                last = (len(view) - 1) // PAGE_SIZE
                page = max(0, min(last, page + (1 if word == "n" else -1)))
            elif word == "all":
                view, page = options, 0
            elif answer.isdigit():
                if 1 <= int(answer) <= len(view):
                    return view[int(answer) - 1]
                self.out(f"Choose 1-{len(view)}.")
                continue
            else:
                text = answer.lstrip("?").strip()
                ref = parse_ref(text, self.cfg.provider)
                problem = self.check(ref)
                if not answer.startswith("?") and not problem:
                    return ref
                hits = [r for r in options if text.lower() in show_ref(r).lower()]
                if not hits:
                    self.out(f"No model matches '{text}'."
                             + (f" ({problem})" if problem else ""))
                    continue
                view, page = hits, 0
            self._show(view, page, default, extra)

    def run(self, previous: dict | None = None) -> dict:
        """Return refs for 'orchestrator', 'agent' and 'subagent'."""
        previous = previous or {}
        current = (self.cfg.provider, self.cfg.model)
        orchestrator = self.configured("KRI_ORCHESTRATOR_MODEL") or current
        agent_default = (previous.get("agent")
                         or self.configured("KRI_AGENT_MODEL") or current)
        agent = self.pick("Model for swarm agents", agent_default)
        sub_default = (previous.get("subagent")
                       or self.configured("KRI_SUBAGENT_MODEL"))
        subagent = self.pick(
            "Model for subagents", sub_default or agent,
            extra="same as swarm agents" if not sub_default else None,
        )
        return {"orchestrator": orchestrator, "agent": agent,
                "subagent": subagent}
