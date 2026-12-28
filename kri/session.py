"""Session persistence for Kri Code.

Sessions live in `.kri/sessions/<id>.json` relative to the project root
(the cwd at startup). Each file is a JSON object with:

    {
      "id":         "20251227-143000",
      "created_at": "2025-12-27T14:30:00Z",
      "updated_at": "2025-12-27T14:31:42Z",
      "messages":   [ ...openai message dicts... ]
    }

On startup, `SessionStore.most_recent()` returns the newest file (by
`updated_at`). `/new` starts a fresh in-memory session — the file is
only written once there's real content (i.e. more than the system
prompt). Old files are pruned beyond `MAX_SESSIONS`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


SESSIONS_DIR = ".kri/sessions"
MAX_SESSIONS = 50


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _new_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


@dataclass
class Session:
    messages: list[dict]
    path: Path | None = None
    id: str = ""
    created_at: str = ""
    updated_at: str = ""

    def __post_init__(self) -> None:
        if not self.created_at:
            self.created_at = _now_iso()
        if not self.updated_at:
            self.updated_at = self.created_at


class SessionStore:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.dir = self.root / SESSIONS_DIR

    def list(self) -> list[Session]:
        """Return all saved sessions, newest first."""
        if not self.dir.exists():
            return []
        sessions: list[Session] = []
        for path in self.dir.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                sessions.append(Session(
                    messages=data.get("messages", []),
                    path=path,
                    id=data.get("id", path.stem),
                    created_at=data.get("created_at", ""),
                    updated_at=data.get("updated_at", ""),
                ))
            except (json.JSONDecodeError, OSError) as e:
                print(f"warning: skipping unreadable session {path.name}: {e}")
        sessions.sort(key=lambda s: s.updated_at or "", reverse=True)
        return sessions

    def most_recent(self) -> Session | None:
        sessions = self.list()
        return sessions[0] if sessions else None

    def find(self, session_id: str) -> Session | None:
        """Look up by exact id, or by unique prefix."""
        sessions = self.list()
        for s in sessions:
            if s.id == session_id:
                return s
        matches = [s for s in sessions if s.id.startswith(session_id)]
        if len(matches) == 1:
            return matches[0]
        return None

    def new(self) -> Session:
        """Fresh in-memory session — file is created on first save."""
        return Session(messages=[])

    def save(self, session: Session) -> Session:
        """Persist a session. Allocates an id/path on first save."""
        is_new = session.path is None
        if is_new:
            sid = _new_id()
            path = self.dir / f"{sid}.json"
            n = 1
            while path.exists():
                sid = f"{_new_id()}-{n}"
                path = self.dir / f"{sid}.json"
                n += 1
            session.id = sid
            session.path = path

        session.updated_at = _now_iso()
        session.path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "id": session.id,
            "created_at": session.created_at,
            "updated_at": session.updated_at,
            "messages": session.messages,
        }
        session.path.write_text(json.dumps(data, indent=2), encoding="utf-8")

        if is_new:
            self._prune()

        return session

    def _prune(self) -> None:
        """Delete oldest sessions beyond MAX_SESSIONS."""
        sessions = self.list()
        if len(sessions) <= MAX_SESSIONS:
            return
        for old in sessions[MAX_SESSIONS:]:
            try:
                if old.path is not None:
                    old.path.unlink()
            except OSError:
                pass