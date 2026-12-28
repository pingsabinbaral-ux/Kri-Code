"""User-level state — `~/.kri/auth.json` and `~/.kri/settings.json`.

Global (user-scoped), not per-project: credentials and default
model/thinking apply from any folder. Sessions stay
project-local under `.kri/sessions/` — different scopes, different
files.

Schemas:

    ~/.kri/auth.json
    {
      "version": 1,
      "providers": {
        "openai": {"api_key": "sk-..."},
        "nvidia": {"api_key": "nvapi-..."}
      }
    }

    ~/.kri/settings.json
    {
      "version": 1,
      "defaultProvider": "nvidia",
      "defaultModel": "nvidia/nemotron-3.5-lightning-30b-a3b",
      "defaultThinkingLevel": "off"
    }

`auth.json` is written with mode 0600 on POSIX. On Windows, os.chmod
only toggles the read-only bit — the file lives under the user's
profile, which already has proper ACLs. We do a best-effort chmod
anyway so keys don't end up world-readable on a Unix machine.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path


STATE_DIR = Path.home() / ".kri"
VALID_THINKING = ("off", "low", "medium", "high")


def _auth_path() -> Path:
    return STATE_DIR / "auth.json"


def _settings_path() -> Path:
    return STATE_DIR / "settings.json"


def _ensure_dir() -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)


def _read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        print(f"warning: could not read {path}: {e}")
        return {}


@dataclass
class State:
    providers: dict[str, dict] = field(default_factory=dict)
    default_provider: str | None = None
    default_model: str | None = None
    default_thinking: str = "off"
    agent_depth: int | None = None
    max_agents: int | None = None

    def api_key(self, provider: str) -> str | None:
        info = self.providers.get(provider)
        if not isinstance(info, dict):
            return None
        return info.get("api_key")

    def set_api_key(self, provider: str, key: str) -> None:
        self.providers.setdefault(provider, {})
        self.providers[provider]["api_key"] = key


def load_state() -> State:
    auth = _read_json(_auth_path())
    settings = _read_json(_settings_path())

    st = State(
        providers=auth.get("providers") or {},
        default_provider=settings.get("defaultProvider"),
        default_model=settings.get("defaultModel"),
        default_thinking=settings.get("defaultThinkingLevel") or "off",
        agent_depth=settings.get("agentDepth"),
        max_agents=settings.get("maxAgents"),
    )
    if st.default_thinking not in VALID_THINKING:
        st.default_thinking = "off"
    return st


def save_auth(state: State) -> None:
    _ensure_dir()
    data = {"version": 1, "providers": state.providers}
    _auth_path().write_text(json.dumps(data, indent=2), encoding="utf-8")
    try:
        os.chmod(_auth_path(), 0o600)
    except OSError:
        pass


def save_settings(state: State) -> None:
    _ensure_dir()
    data = {
        "version": 1,
        "defaultProvider": state.default_provider,
        "defaultModel": state.default_model,
        "defaultThinkingLevel": state.default_thinking,
        "agentDepth": state.agent_depth,
        "maxAgents": state.max_agents,
    }
    _settings_path().write_text(json.dumps(data, indent=2), encoding="utf-8")


def state_dir_display() -> str:
    return str(STATE_DIR)