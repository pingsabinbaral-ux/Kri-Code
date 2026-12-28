"""Configuration for Kri Code.

Precedence per field: CLI flag → ~/.kri state → env var → default.

Backward compat: `Config.from_env()` still exists and returns an
env-only config (ignores state files).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from .providers import (
    PROVIDERS,
    base_url_for,
    default_provider,
    env_key_for,
    fallback_model,
    provider_for_base_url,
)
from .state import State, load_state, VALID_THINKING


load_dotenv(Path(__file__).resolve().parent.parent / ".env")


@dataclass
class Config:
    api_key: str
    base_url: str
    model: str
    provider: str = "openai"
    thinking_level: str = "off"

    @classmethod
    def from_env(cls) -> "Config":
        """Legacy: build config from env vars only (ignores state files)."""
        return build_config(state=State())


def build_config(
    *,
    cli_api_key: str | None = None,
    cli_base_url: str | None = None,
    cli_model: str | None = None,
    cli_provider: str | None = None,
    cli_thinking: str | None = None,
    state: State | None = None,
) -> Config:
    """Resolve the effective Config."""
    if state is None:
        state = load_state()

    # --- provider ---------------------------------------------------------
    provider = cli_provider
    env_base_url = os.environ.get("KRI_BASE_URL")

    if provider is None and state.default_provider:
        provider = state.default_provider
    if provider is None:
        inferred = provider_for_base_url(cli_base_url or env_base_url or "")
        if inferred:
            provider = inferred
    if provider is None:
        provider = default_provider()
    if provider not in PROVIDERS:
        provider = default_provider()

    info = PROVIDERS.get(provider, {})

    # --- base URL ---------------------------------------------------------
    base_url = (
        cli_base_url
        or env_base_url
        or base_url_for(provider)
        or "https://api.openai.com/v1"
    )

    # --- API key ----------------------------------------------------------
    provider_env_key = info.get("env_key") or env_key_for(provider)
    api_key = (
        cli_api_key
        or state.api_key(provider)
        or (os.environ.get(provider_env_key) if provider_env_key else None)
        or os.environ.get("KRI_API_KEY")
        or ""
    )

    # --- model ------------------------------------------------------------
    model = (
        cli_model
        or state.default_model
        or os.environ.get("KRI_MODEL")
        or fallback_model(provider)
    )

    # --- thinking ---------------------------------------------------------
    thinking = (
        cli_thinking
        or state.default_thinking
        or os.environ.get("KRI_THINKING")
        or "off"
    )
    if thinking not in VALID_THINKING:
        thinking = "off"

    return Config(
        api_key=api_key,
        base_url=base_url,
        model=model,
        provider=provider,
        thinking_level=thinking,
    )