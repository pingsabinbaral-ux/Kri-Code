"""A message board that lets swarm agents talk to each other.

One board per request. A post goes to everyone or to one agent; a direct
post is visible only to its sender and recipient (and to you, on screen).
Posts are information: they never change what an agent is allowed to do.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

POST_CHARS = 500
ALL = "all"
ORCHESTRATOR = "ORCHESTRATOR"


@dataclass(frozen=True)
class Post:
    sender: str
    to: str
    text: str

    def line(self) -> str:
        return f"[{self.sender} -> {self.to}] {self.text}"

    def visible_to(self, name: str) -> bool:
        return self.to in (ALL, name) or self.sender == name


class MessageBoard:
    def __init__(self, max_posts: int = 8):
        self.max_posts = max_posts      # per sender, per request
        self._lock = threading.Lock()
        self._posts: list[Post] = []
        self._cursor: dict[str, int] = {}

    def clear(self) -> None:
        with self._lock:
            self._posts, self._cursor = [], {}

    def post(self, sender: str, to: str, text: str) -> Post | None:
        """Add a post. None means the sender has used up its posts."""
        # One line, so a post cannot pose as a line from somebody else.
        text = " ".join(text.split())
        if len(text) > POST_CHARS:
            text = text[:POST_CHARS] + "..."
        with self._lock:
            if sum(p.sender == sender for p in self._posts) >= self.max_posts:
                return None
            post = Post(sender, to, text)
            self._posts.append(post)
            return post

    def unread(self, name: str) -> list[Post]:
        """Posts from others that `name` has not been given yet."""
        with self._lock:
            start = self._cursor.get(name, 0)
            self._cursor[name] = len(self._posts)
            return [p for p in self._posts[start:]
                    if p.sender != name and p.visible_to(name)]

    def has_direct(self, name: str) -> bool:
        with self._lock:
            return any(p.to == name
                       for p in self._posts[self._cursor.get(name, 0):])

    def visible(self, name: str) -> list[Post]:
        with self._lock:
            return [p for p in self._posts if p.visible_to(name)]

    def history(self) -> list[Post]:
        with self._lock:
            return list(self._posts)
