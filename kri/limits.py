"""Adjustable limits on turns and subagents."""

from __future__ import annotations

import os
from dataclasses import dataclass

MAX_DEPTH = 4
MAX_AGENTS = 30


def env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ[name]))
    except (KeyError, ValueError):
        return default


@dataclass
class Limits:
    depth: int = 2        # levels of subagents below the main agent
    max_agents: int = 8   # total subagents per user request

    def clamp(self) -> "Limits":
        self.depth = max(1, min(int(self.depth), MAX_DEPTH))
        self.max_agents = max(1, min(int(self.max_agents), MAX_AGENTS))
        return self
