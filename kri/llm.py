from __future__ import annotations

import queue
import threading
import uuid
from types import SimpleNamespace

from openai import OpenAI

from .config import Config
from .limits import env_int

REQUEST_TIMEOUT = 120.0


class Cancelled(Exception):
    """An agent's request was cancelled or timed out."""


class Interrupted(KeyboardInterrupt):
    """Ctrl+C during a model call. `partial` is the text received so far."""

    def __init__(self, partial: str = ""):
        super().__init__()
        self.partial = partial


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


def _looks_like_stream_rejection(exc: Exception) -> bool:
    msg = str(exc).lower()
    return "stream" in msg and any(
        w in msg for w in ("unsupported", "not support", "unknown", "not allowed")
    )


class _Message:
    """Builds one assistant message from streamed deltas."""

    def __init__(self):
        self.text: list[str] = []
        self.calls: list[dict] = []
        self._by_index: dict[int, dict] = {}

    def add_call(self, delta) -> None:
        index = getattr(delta, "index", None) or 0
        call = self._by_index.get(index)
        # Some servers reuse index 0 for every call; a new id means a new call.
        if call is None or (delta.id and call["id"] and delta.id != call["id"]):
            call = {"id": "", "name": "", "arguments": ""}
            self._by_index[index] = call
            self.calls.append(call)
        call["id"] = delta.id or call["id"]
        function = delta.function
        if function is not None:
            call["name"] = call["name"] or function.name or ""
            call["arguments"] += function.arguments or ""

    def build(self):
        calls = [
            SimpleNamespace(
                id=c["id"] or f"call_{uuid.uuid4().hex[:12]}",
                function=SimpleNamespace(name=c["name"], arguments=c["arguments"]),
            )
            for c in self.calls
        ]
        return SimpleNamespace(content="".join(self.text), tool_calls=calls or None)


class LLM:
    def __init__(self, config: Config):
        self.config = config
        self.client = OpenAI(
            api_key=config.api_key or "missing-api-key",
            base_url=config.base_url,
            timeout=REQUEST_TIMEOUT,
            # Retries back off and honour Retry-After, which matters when
            # several agents share one rate limit.
            max_retries=env_int("KRI_MAX_RETRIES", 3),
        )
        # Assume the model accepts both until proven wrong.
        self._thinking_supported: bool = True
        self._streaming_supported: bool = True
        self._window: int | None = None  # 0 = the endpoint doesn't say
        self._window_lock = threading.Lock()

    def context_window(self) -> int:
        """The model's context size if the endpoint reports it, else 0."""
        with self._window_lock:
            if self._window is None:
                self._window = 0
                try:
                    client = self.client.with_options(timeout=5.0, max_retries=0)
                    for m in client.models.list().data:
                        if m.id != self.config.model:
                            continue
                        for name in ("context_window", "context_length",
                                     "max_context_length", "max_model_len"):
                            value = getattr(m, name, None)
                            if isinstance(value, int) and value > 0:
                                self._window = value
                                break
                except Exception:
                    pass
        return self._window

    def _create(self, kwargs: dict, notify):
        """Call the endpoint, dropping options the server rejects."""
        while True:
            try:
                return self.client.chat.completions.create(**kwargs)
            except Exception as e:
                if "extra_body" in kwargs and _looks_like_thinking_rejection(e):
                    self._thinking_supported = False
                    kwargs.pop("extra_body")
                    notify(f"(model {self.config.model} doesn't accept "
                           "reasoning_effort; sending without it)")
                elif kwargs.get("stream") and _looks_like_stream_rejection(e):
                    self._streaming_supported = False
                    kwargs["stream"] = False
                else:
                    raise

    def chat(
        self,
        messages: list[dict],
        tools: list[dict],
        on_text=None,
        on_reasoning=None,
        on_tick=None,
        on_notice=print,
        should_stop=None,
    ):
        """Send the conversation and return the assistant message.

        The request runs in a worker thread and this thread polls it, so
        Ctrl+C works even while the network call is blocked (Windows).
        """
        kwargs: dict = {
            "model": self.config.model,
            "messages": messages,
            "stream": self._streaming_supported,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        if self.config.thinking_level != "off" and self._thinking_supported:
            kwargs["extra_body"] = {"reasoning_effort": self.config.thinking_level}

        events: queue.Queue = queue.Queue()
        cancelled = threading.Event()
        live: dict = {}

        def worker() -> None:
            try:
                response = self._create(kwargs, lambda m: events.put(("notice", m)))
                live["response"] = response
                if not kwargs["stream"]:
                    events.put(("message", response.choices[0].message))
                else:
                    for chunk in response:
                        if cancelled.is_set():
                            break
                        events.put(("chunk", chunk))
                events.put(("done", None))
            except Exception as e:
                events.put(("error", e))

        message = _Message()

        def emit(text: str) -> None:
            message.text.append(text)
            if on_text:
                on_text(text)

        try:
            threading.Thread(target=worker, daemon=True).start()
            while True:
                reason = should_stop() if should_stop else None
                if reason:
                    self._abort(cancelled, live)
                    raise Cancelled(reason)
                try:
                    kind, value = events.get(timeout=0.1)
                except queue.Empty:
                    if on_tick:
                        on_tick()
                    continue
                if kind == "done":
                    return message.build()
                if kind == "error":
                    raise value
                if kind == "notice":
                    on_notice(value)
                elif kind == "message":
                    if value.content:
                        emit(value.content)
                    for i, call in enumerate(value.tool_calls or []):
                        message.add_call(SimpleNamespace(
                            index=i, id=call.id, function=call.function))
                elif value.choices:
                    delta = value.choices[0].delta
                    thought = (getattr(delta, "reasoning_content", None)
                               or getattr(delta, "reasoning", None))
                    if isinstance(thought, str) and thought and on_reasoning:
                        on_reasoning(thought)
                    if delta.content:
                        emit(delta.content)
                    for call in delta.tool_calls or []:
                        message.add_call(call)
        except KeyboardInterrupt:
            self._abort(cancelled, live)
            raise Interrupted("".join(message.text)) from None

    @staticmethod
    def _abort(cancelled: threading.Event, live: dict) -> None:
        cancelled.set()
        close = getattr(live.get("response"), "close", None)
        if close:
            try:
                close()
            except Exception:
                pass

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
            resp = self.client.with_options(timeout=10.0).models.list()
        except Exception as e:
            return [], f"{type(e).__name__}: {e}"
        ids: list[str] = []
        for m in getattr(resp, "data", []) or []:
            mid = getattr(m, "id", None)
            if mid:
                ids.append(mid)
        ids.sort()
        return ids, None
