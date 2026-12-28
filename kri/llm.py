from __future__ import annotations

from openai import OpenAI

from .config import Config


def _looks_like_thinking_rejection(exc: Exception) -> bool:
    """Heuristic: did the server reject `reasoning_effort`?"""
    msg = str(exc).lower()
    if "reasoning_effort" in msg:
        return True
    if "extra_body" in msg or "extra fields" in msg:
        return True
    if "unknown" in msg and "parameter" in msg:
        return True
    if "unsupported" in msg and "param" in msg:
        return True
    return False


class LLM:
    def __init__(self, config: Config):
        self.config = config
        self.client = OpenAI(
            api_key=config.api_key or "missing-api-key",
            base_url=config.base_url,
        )
        # Assume the model accepts reasoning_effort until proven wrong.
        self._thinking_supported: bool = True

    def chat(self, messages: list[dict], tools: list[dict]):
        kwargs: dict = {
            "model": self.config.model,
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
        }
        want_thinking = (
            self.config.thinking_level != "off"
            and self._thinking_supported
        )
        if want_thinking:
            kwargs["extra_body"] = {"reasoning_effort": self.config.thinking_level}

        try:
            resp = self.client.chat.completions.create(**kwargs)
        except Exception as e:
            if want_thinking and _looks_like_thinking_rejection(e):
                self._thinking_supported = False
                kwargs.pop("extra_body", None)
                print(
                    f"(model {self.config.model} doesn't accept "
                    f"reasoning_effort; sending without it)"
                )
                resp = self.client.chat.completions.create(**kwargs)
            else:
                raise

        return resp.choices[0].message

    def can_think(self) -> bool:
        """Whether reasoning_effort is currently being sent."""
        return (
            self.config.thinking_level != "off"
            and self._thinking_supported
        )

    def list_models(self) -> tuple[list[str], str | None]:
        """List models the endpoint serves, via /v1/models.

        Returns (ids, error). ids is sorted; error is a human-readable
        string on failure. Callers should treat an empty ids + None error
        as "provider returned an empty list" and an error as "couldn't
        enumerate — type the model ID manually".
        """
        try:
            resp = self.client.models.list()
        except Exception as e:
            return [], f"{type(e).__name__}: {e}"
        ids: list[str] = []
        for m in getattr(resp, "data", []) or []:
            mid = getattr(m, "id", None)
            if mid:
                ids.append(mid)
        ids.sort()
        return ids, None