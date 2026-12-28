"""Keep secrets out of the transcript.

Two passes over any text headed for the model or the audit log:

  1. Known values — entries in the project's .env files, keys registered
     at runtime, and sensitive environment variables.
  2. Known shapes — provider key prefixes, tokens, private key blocks,
     credentials in URLs, quoted `password = "..."` literals.

Redaction is best effort. A secret that is transformed first (base64,
split across lines) or that matches neither pass will get through.
"""

from __future__ import annotations

import io
import os
import re
from pathlib import Path

from dotenv import dotenv_values

MARKER = "[REDACTED]"
MIN_VALUE_LEN = 6

_EXAMPLE_SUFFIXES = (".example", ".sample", ".template", ".dist")
_SENSITIVE_NAME = re.compile(
    r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|PRIVATE", re.IGNORECASE
)
_SKIP_DIRS = {".git", ".kri", "node_modules", "__pycache__", ".venv", "dist", "build"}

_PATTERNS = [
    re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(-----END [A-Z ]*PRIVATE KEY-----|\Z)",
        re.DOTALL,
    ),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"\b(nvapi-|gsk_|gh[pousr]_|github_pat_|hf_)[A-Za-z0-9_\-]{16,}"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"),
]
# Group 1 is kept, group 2 is replaced.
_PARTIAL_PATTERNS = [
    re.compile(r"(?i)(\bbearer\s+)([A-Za-z0-9_\-.=+/]{16,})"),
    re.compile(r"(\b[a-z][a-z0-9+.\-]*://[^/\s:@'\"]+:)([^/\s@'\"]+)(?=@)"),
    re.compile(
        r"(?i)((?:api[_\-]?key|secret|token|password|passwd)[\"']?\s*[:=]\s*[\"'])"
        r"([^\"'\s]{8,})(?=[\"'])"
    ),
]

_registered: set[str] = set()


def register_secret(value: str | None) -> None:
    """Remember a value (e.g. the active API key) so it is always redacted."""
    if value and len(value) >= MIN_VALUE_LEN:
        _registered.add(value)


def is_secret_file(name: str) -> bool:
    """True for .env and .env.*, except checked-in templates."""
    name = name.lower()
    if name.endswith(_EXAMPLE_SUFFIXES):
        return False
    return name == ".env" or name.startswith(".env.")


def _env_files(root: Path, max_depth: int = 3):
    for dirpath, dirnames, filenames in os.walk(root):
        depth = len(Path(dirpath).relative_to(root).parts)
        dirnames[:] = [
            d for d in dirnames if d not in _SKIP_DIRS and depth < max_depth
        ]
        for name in filenames:
            if is_secret_file(name):
                yield Path(dirpath) / name


def _is_plain_setting(key: str, value: str) -> bool:
    """Values that are clearly configuration, not secrets."""
    if _SENSITIVE_NAME.search(key):
        return False
    if re.fullmatch(r"(?i)true|false|\d+(\.\d+)?|development|production|staging", value):
        return True
    if re.search(r"(?i)MODEL|PROVIDER|BASE_URL|HOST|PORT|ENV$|LEVEL", key):
        return "@" not in value
    return bool(re.match(r"https?://", value)) and "@" not in value and "?" not in value


def _known_values(root: Path | None) -> set[str]:
    values = set(_registered)
    for key, value in os.environ.items():
        if _SENSITIVE_NAME.search(key) and len(value) >= 8:
            values.add(value)
    if root is None:
        return values
    for path in _env_files(root):
        try:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        for key, value in dotenv_values(stream=io.StringIO(text), interpolate=False).items():
            if value and len(value) >= MIN_VALUE_LEN and not _is_plain_setting(key, value):
                values.add(value)
    return values


def _apply(text: str, values: list[str]) -> str:
    if not text:
        return text
    for value in values:
        text = text.replace(value, MARKER)
    for pattern in _PATTERNS:
        text = pattern.sub(MARKER, text)
    for pattern in _PARTIAL_PATTERNS:
        text = pattern.sub(lambda m: m.group(1) + MARKER, text)
    return text


def _sorted_values(root: Path | None) -> list[str]:
    # Longest first, so a value that contains another is replaced whole.
    return sorted(_known_values(root), key=len, reverse=True)


def redact(text: str, root: Path | None = None) -> str:
    """Return `text` with secrets replaced by MARKER."""
    return _apply(text, _sorted_values(root)) if text else text


def redact_messages(messages: list[dict], root: Path | None = None) -> None:
    """Redact a saved transcript in place (content and tool arguments)."""
    values = _sorted_values(root)
    for message in messages:
        if isinstance(message.get("content"), str) and message.get("role") != "system":
            message["content"] = _apply(message["content"], values)
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            if isinstance(function.get("arguments"), str):
                function["arguments"] = _apply(function["arguments"], values)
