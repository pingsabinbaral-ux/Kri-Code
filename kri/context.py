"""Context management — token estimation and compaction for Kri Code.

Token estimation uses `tiktoken` if installed (accurate cl100k_base
counting), otherwise falls back to `chars // 4`. Compaction replaces
older turns with a compact system note, keeping the primary system
prompt and the most recent turns verbatim.

The threshold is 64,000 tokens, overridable via the `KRI_CONTEXT_LIMIT`
environment variable. Lower it for small models.
"""

from __future__ import annotations

import os


# --- Token counting -------------------------------------------------------

try:
    import tiktoken

    _ENCODER = tiktoken.get_encoding("cl100k_base")

    def _count(text: str) -> int:
        if not text:
            return 0
        return len(_ENCODER.encode(text, disallowed_special=()))

except Exception:  # ImportError, or tiktoken init failure
    _ENCODER = None

    def _count(text: str) -> int:
        if not text:
            return 0
        return max(1, len(text) // 4)


# --- Configuration --------------------------------------------------------

DEFAULT_LIMIT_TOKENS = 64_000


def context_limit() -> int:
    """Read on each use, so a value from .env (loaded later) is honoured."""
    try:
        return max(1000, int(os.environ["KRI_CONTEXT_LIMIT"]))
    except (KeyError, ValueError):
        return DEFAULT_LIMIT_TOKENS
KEEP_RECENT_TURNS = 3
SUMMARY_NOTE_MAX_CHARS = 3000
COMPACTED_PREFIX = "[Compacted context]"


# --- Public API -----------------------------------------------------------

def estimate_tokens(messages: list[dict]) -> int:
    """Rough token count across a message list.

    Includes a small per-message overhead for role/framing plus the
    tokens of `content` and any `tool_calls[*].function.arguments`.
    """
    total = 0
    for m in messages:
        total += 4
        total += _count(str(m.get("content") or ""))
        for tc in (m.get("tool_calls") or []):
            try:
                args = tc["function"]["arguments"]
            except (KeyError, TypeError):
                args = ""
            total += _count(str(args))
    return total


def over_threshold(messages: list[dict], limit: int | None = None) -> bool:
    return estimate_tokens(messages) > (limit or context_limit())


def split_turns(messages: list[dict]) -> list[list[dict]]:
    """Group non-system messages into turns.

    A turn starts with a `user` message and includes every subsequent
    `assistant` / `tool` message until the next `user` message.
    System messages are skipped (they're handled separately).
    """
    turns: list[list[dict]] = []
    current: list[dict] = []
    for m in messages:
        if m.get("role") == "system":
            continue
        if m.get("role") == "user" and current:
            turns.append(current)
            current = [m]
        else:
            current.append(m)
    if current:
        turns.append(current)
    return turns


def compact_in_place(
    messages: list[dict],
    limit: int | None = None,
    keep_recent: int = KEEP_RECENT_TURNS,
) -> bool:
    """Compact `messages` in place if over `limit`. Returns True if compacted.

    Preserves:
      - the primary system prompt (any non-summary system message)
      - the most recent `keep_recent` turns (never less than 1)

    Older turns are replaced by a single system note built from
    condensed versions of them. Prior compaction notes are carried
    forward so history isn't lost across repeated compactions.
    """
    if not over_threshold(messages, limit):
        return False

    # Separate: primary system prompt / prior summaries / everything else.
    primary_system: list[dict] = []
    prior_summaries: list[str] = []
    other: list[dict] = []
    for m in messages:
        if m.get("role") == "system":
            if _is_compacted_note(m):
                prior_summaries.append(str(m.get("content") or ""))
            else:
                primary_system.append(m)
        else:
            other.append(m)

    turns = split_turns(other)
    if len(turns) <= keep_recent:
        # Nothing to compact without dropping the current turn.
        return False

    def build(kr: int) -> list[dict]:
        old_turns = turns[:-kr] if kr > 0 else turns
        recent_turns = turns[-kr:] if kr > 0 else []
        note = _build_summary_note(old_turns, prior_summaries)
        result: list[dict] = list(primary_system)
        result.append({"role": "system", "content": note})
        for t in recent_turns:
            result.extend(t)
        return result

    # Try progressively fewer recent turns.
    for kr in range(keep_recent, 0, -1):
        candidate = build(kr)
        if not over_threshold(candidate, limit):
            messages.clear()
            messages.extend(candidate)
            return True

    # Even keeping just the last turn is too big — truncate its tool results.
    candidate = build(1)
    for m in candidate:
        if m.get("role") == "tool":
            _truncate_msg(m)
    messages.clear()
    messages.extend(candidate)
    return True


def window_budget(llm, limit: int) -> int:
    """`limit`, lowered to fit the model's window when it is known."""
    probe = getattr(llm, "context_window", None)
    window = probe() if probe else 0
    return min(limit, int(window * 0.75)) if window else limit


def fit_to_budget(messages: list[dict], limit: int, keep: int = 2) -> bool:
    """Shrink one long tool-using turn in place. Returns True if changed.

    `compact_in_place` drops whole old turns, which does nothing when a
    single task has grown large. This trims old tool output first, then
    replaces the oldest tool steps with a note that keeps what was looked
    at and what the model concluded.
    """
    if estimate_tokens(messages) <= limit:
        return False
    tool_messages = [m for m in messages if m.get("role") == "tool"]
    for m in tool_messages[:-keep]:
        _truncate_msg(m, 600)
    if estimate_tokens(messages) <= limit:
        return True

    notes: list[str] = []
    while estimate_tokens(messages) > limit:
        steps = [i for i, m in enumerate(messages) if m.get("tool_calls")]
        if len(steps) <= keep:
            break
        start = steps[0]
        end = start + 1
        while end < len(messages) and messages[end].get("role") == "tool":
            end += 1
        said = str(messages[start].get("content") or "").strip()
        if said:
            notes.append(f"Noted: {said[:300]}")
        for call in messages[start]["tool_calls"]:
            function = call.get("function", {})
            notes.append(f"Did: {function.get('name')} "
                         f"{str(function.get('arguments'))[:120]}")
        del messages[start:end]
    if notes:
        at = 0
        while at < len(messages) and messages[at].get("role") == "system":
            at += 1
        body = "\n".join(notes)[-SUMMARY_NOTE_MAX_CHARS:]
        messages.insert(at, {
            "role": "system",
            "content": f"{COMPACTED_PREFIX}\nEarlier steps of this task:\n{body}",
        })
    if estimate_tokens(messages) > limit:
        for m in messages:
            _truncate_msg(m, 2000)
    return True


# --- Internals ------------------------------------------------------------

def _is_compacted_note(m: dict) -> bool:
    return (
        m.get("role") == "system"
        and isinstance(m.get("content"), str)
        and m["content"].startswith(COMPACTED_PREFIX)
    )


def _condense_turn(turn: list[dict]) -> str:
    """One line per turn: user text + brief assistant text.

    Tool calls and tool results are omitted — they dominate size and are
    usually re-fetchable if needed. Tool usage is implied by the fact
    that the assistant replied at all.
    """
    parts: list[str] = []
    for m in turn:
        role = m.get("role")
        content = str(m.get("content") or "").strip()
        if not content:
            continue
        if role == "user":
            parts.append(f"U: {content[:400]}")
        elif role == "assistant":
            parts.append(f"A: {content[:200]}")
    return " | ".join(parts)


def _build_summary_note(
    old_turns: list[list[dict]],
    prior_summaries: list[str],
    max_chars: int = SUMMARY_NOTE_MAX_CHARS,
) -> str:
    """Build the compact system note that replaces old turns."""
    header_lines: list[str] = []
    if prior_summaries:
        header_lines.append("[Prior summaries — carried forward:]")
        for p in prior_summaries:
            # Strip the marker prefix; keep the body.
            body = (
                p[len(COMPACTED_PREFIX):].lstrip("\n")
                if p.startswith(COMPACTED_PREFIX)
                else p
            )
            header_lines.append(body[:500])

    body_lines: list[str] = []
    for turn in old_turns:
        line = _condense_turn(turn)
        if line:
            body_lines.append(line)

    pieces: list[str] = []
    if header_lines:
        pieces.append("\n".join(header_lines))
    if body_lines:
        pieces.append(
            "[Earlier conversation (condensed — tool details omitted):]\n"
            + "\n".join(body_lines)
        )

    body = "\n".join(pieces) if pieces else "(no prior context to summarize)"

    if len(body) > max_chars:
        head = body[: max_chars // 2]
        tail = body[-(max_chars // 2):]
        body = f"{head}\n... [middle truncated] ...\n{tail}"

    return f"{COMPACTED_PREFIX}\n{body}"


def _truncate_msg(m: dict, max_chars: int = 2000) -> None:
    if m.get("role") == "tool":
        content = str(m.get("content", ""))
        if len(content) > max_chars:
            m["content"] = content[:max_chars] + "\n... [truncated]"