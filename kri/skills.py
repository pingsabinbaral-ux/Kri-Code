"""Skills — instruction packs the model can invoke.

A skill is a markdown file with YAML-like frontmatter:

    ---
    name: refactor
    description: Carefully refactor code without changing behavior
    ---

    You are doing a careful refactor. Follow these steps:
    1. ...

Skills live in two places:
  - `.kri/skills/*.md`   project skills (committed with the repo)
  - `~/.kri/skills/*.md` user skills (personal, all projects)

Project skills override user skills with the same name. The model sees
the available list in `[Project context]` and loads a skill's body via
the `use_skill` tool.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


USER_SKILLS_DIR = Path.home() / ".kri" / "skills"
PROJECT_SKILLS_DIR = ".kri/skills"  # relative to project root


@dataclass
class Skill:
    name: str
    description: str
    body: str
    path: Path
    scope: str  # "project" | "user"


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str] | None:
    """Split a frontmatter-delimited markdown file.

    Returns (meta, body) or None if the file doesn't start with `---`
    or has no closing `---`. Only `key: value` lines are parsed — no
    nested structures, no quoting.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end = i
            break
    if end is None:
        return None
    meta: dict[str, str] = {}
    for line in lines[1:end]:
        if ":" in line:
            key, _, val = line.partition(":")
            meta[key.strip()] = val.strip()
    body = "\n".join(lines[end + 1:]).strip()
    return meta, body


def _parse_skill(path: Path, scope: str) -> Skill | None:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    parsed = _parse_frontmatter(text)
    if parsed is None:
        return None
    meta, body = parsed
    if not body:
        return None
    name = meta.get("name") or path.stem
    description = meta.get("description", "").strip()
    if not description:
        return None  # the model needs a one-liner to decide when to call it
    return Skill(
        name=name,
        description=description,
        body=body,
        path=path,
        scope=scope,
    )


def load_skills(root: Path | None = None) -> dict[str, Skill]:
    """Load all skills. Project skills override user skills by name."""
    skills: dict[str, Skill] = {}

    if USER_SKILLS_DIR.exists():
        for path in sorted(USER_SKILLS_DIR.glob("*.md")):
            sk = _parse_skill(path, "user")
            if sk is not None:
                skills[sk.name] = sk

    if root is not None:
        project_dir = root / PROJECT_SKILLS_DIR
        if project_dir.exists():
            for path in sorted(project_dir.glob("*.md")):
                sk = _parse_skill(path, "project")
                if sk is not None:
                    skills[sk.name] = sk

    return skills


def format_skill_list(skills: dict[str, Skill]) -> str:
    """One line per skill — compact enough for the project context."""
    if not skills:
        return "(no skills)"
    lines = []
    for name in sorted(skills):
        sk = skills[name]
        lines.append(f"  - {name}: {sk.description}")
    return "\n".join(lines)