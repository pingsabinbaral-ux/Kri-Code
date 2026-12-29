"""Adjustable limits for turns, agents, concurrency and context."""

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
    depth: int = 2            # levels of agents below the main agent
    max_agents: int = 8       # single mode: total subagents per request

    def clamp(self) -> "Limits":
        self.depth = max(1, min(int(self.depth), MAX_DEPTH))
        self.max_agents = max(1, min(int(self.max_agents), MAX_AGENTS))
        return self


@dataclass
class SwarmLimits:
    """Swarm mode only. Depth is shared with `Limits.depth`."""

    parallel: int = 3         # top-level agents running at once
    per_agent: int = 3        # subagents each agent may start
    concurrency: int = 6      # agents working at once, all levels
    total: int = 20           # agents per request, all levels
    agent_turns: int = 30
    subagent_turns: int = 25
    agent_context: int = 32_000
    subagent_context: int = 24_000
    timeout: int = 600        # seconds per agent
    posts: int = 8            # message board posts per agent

    @classmethod
    def from_env(cls) -> "SwarmLimits":
        base = cls()
        limits = cls(
            parallel=env_int("KRI_SWARM_MAX_PARALLEL", base.parallel),
            per_agent=env_int("KRI_SWARM_MAX_SUBAGENTS", base.per_agent),
            concurrency=env_int("KRI_SWARM_MAX_CONCURRENCY", base.concurrency),
            total=env_int("KRI_SWARM_MAX_TOTAL", base.total),
            agent_turns=env_int("KRI_AGENT_TURNS", base.agent_turns),
            subagent_turns=env_int("KRI_SUBAGENT_TURNS", base.subagent_turns),
            agent_context=env_int("KRI_AGENT_CONTEXT_LIMIT", base.agent_context),
            subagent_context=env_int(
                "KRI_SUBAGENT_CONTEXT_LIMIT", base.subagent_context),
            timeout=env_int("KRI_AGENT_TIMEOUT", base.timeout),
            posts=env_int("KRI_SWARM_MAX_POSTS", base.posts),
        )
        limits.parallel = min(limits.parallel, 10)
        limits.concurrency = min(limits.concurrency, 16)
        limits.total = min(limits.total, 60)
        limits.posts = min(limits.posts, 30)
        return limits
