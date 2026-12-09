"""Skills = roles, each one a Markdown file in skills/.

    ---
    name: python_dev
    kind: worker            # worker | planner | reviewer
    description: Writes Python application code
    model: qwen3:8b         # optional, overrides team.yaml
    ---
    You are a senior Python developer ... (the role's instructions)

To add a role: drop a new .md file in skills/ and add it to team.yaml.
The planner sees every ENABLED worker skill and its description, and picks
the skills each subtask needs. The team is then staffed from these roles:
one or more workers per skill (python_dev#1, python_dev#2 ...).
"""
from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass
class Skill:
    name: str
    kind: str
    description: str
    prompt: str
    model: str | None = None


def load_skills(folder: str | Path) -> dict[str, Skill]:
    skills = {}
    for path in sorted(Path(folder).glob("*.md")):
        text = path.read_text(encoding="utf-8")
        if not text.startswith("---"):
            continue
        _, front, body = text.split("---", 2)
        meta = yaml.safe_load(front) or {}
        skills[meta["name"]] = Skill(meta["name"], meta.get("kind", "worker"),
                                     meta.get("description", ""), body.strip(), meta.get("model"))
    return skills


def enabled_workers(skills: dict[str, Skill], cfg: dict, off: list[str] = ()) -> dict[str, Skill]:
    conf = cfg.get("skills", {})
    return {n: s for n, s in skills.items()
            if s.kind == "worker" and (conf.get(n) or {}).get("enabled", True) and n not in off}


def max_workers(cfg: dict, skill: str) -> int:
    limits = cfg.get("limits", {})
    per_skill = (cfg.get("skills", {}).get(skill) or {}).get("max_workers")
    return int(per_skill or limits.get("max_workers_per_skill", 2))


def skill_wave(cfg: dict, skill: str) -> int:
    """1 = code workers (run first). 2 = test/docs workers: run after wave 1 and see the real code."""
    return int((cfg.get("skills", {}).get(skill) or {}).get("wave", 1))
