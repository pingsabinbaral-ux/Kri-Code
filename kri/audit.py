"""Append-only log of every tool call, one JSON object per line.

Lives in `.kri/logs/audit-YYYYMMDD.jsonl`. Arguments and results are
redacted before they are written. Logging never breaks a tool call.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path

from .redact import redact

LOGS_DIR = ".kri/logs"
MAX_FIELD = 500


class AuditLog:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self._warned = False
        self._lock = threading.Lock()

    def _clean(self, value):
        # Redact BEFORE clipping, so a cut can't leave half a secret.
        if isinstance(value, str):
            value = redact(value, self.root)
            if len(value) > MAX_FIELD:
                return value[:MAX_FIELD] + f"... [{len(value)} chars]"
            return value
        if isinstance(value, dict):
            return {str(k): self._clean(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._clean(v) for v in value]
        return value

    def record(self, **fields) -> None:
        now = datetime.now(timezone.utc)
        try:
            path = self.root / LOGS_DIR / f"audit-{now:%Y%m%d}.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            entry = {"time": now.strftime("%Y-%m-%dT%H:%M:%SZ")}
            entry.update(self._clean(fields))
            line = json.dumps(entry, default=str) + "\n"
            with self._lock, path.open("a", encoding="utf-8") as fh:
                fh.write(line)
        except Exception as e:
            if not self._warned:
                self._warned = True
                print(f"warning: audit log unavailable: {e}")
