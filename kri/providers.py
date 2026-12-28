"""Known providers — base URL, env var name, fallback model.

This is NOT a model catalog. Model lists change constantly and are
queried live from the API via `/model` (using the OpenAI-compatible
`/v1/models` endpoint).

The provider table here only carries metadata that can't be fetched
from the API:

    base_url        where the provider lives
    env_key         which env var to check for a key
    fallback_model  used when /v1/models is unavailable
    name            human-readable label

Adding a provider is one entry in PROVIDERS. Any provider that serves
OpenAI-compatible /v1/chat/completions and /v1/models works.
"""

PROVIDERS: dict[str, dict] = {
    "openai": {
        "name": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "env_key": "OPENAI_API_KEY",
        "fallback_model": "gpt-4o-mini",
    },
    "nvidia": {
        "name": "NVIDIA NIM",
        "base_url": "https://integrate.api.nvidia.com/v1",
        "env_key": "NVIDIA_API_KEY",
        "fallback_model": "nvidia/nemotron-3.5-lightning-30b-a3b",
    },
    "groq": {
        "name": "Groq",
        "base_url": "https://api.groq.com/openai/v1",
        "env_key": "GROQ_API_KEY",
        "fallback_model": "llama-3.3-70b-versatile",
    },
    "ollama": {
        "name": "Ollama (local)",
        "base_url": "http://localhost:11434/v1",
        "env_key": "OLLAMA_API_KEY",
        "fallback_model": "llama3.1",
    },
}


def provider_for_base_url(url: str) -> str | None:
    """Infer a provider key from a base URL, or None if unknown."""
    if not url:
        return None
    url = url.rstrip("/")
    for key, info in PROVIDERS.items():
        if info["base_url"].rstrip("/") == url:
            return key
    return None


def default_provider() -> str:
    return "openai"


def base_url_for(provider: str) -> str | None:
    info = PROVIDERS.get(provider)
    return info["base_url"] if info else None


def fallback_model(provider: str) -> str:
    info = PROVIDERS.get(provider)
    if info and info.get("fallback_model"):
        return info["fallback_model"]
    return "gpt-4o-mini"


def env_key_for(provider: str) -> str | None:
    info = PROVIDERS.get(provider)
    return info.get("env_key") if info else None


def provider_name(provider: str) -> str:
    info = PROVIDERS.get(provider)
    return info["name"] if info else provider