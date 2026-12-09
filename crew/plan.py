"""Plan hygiene: the planner is a small model, so its plan is checked and repaired in code.

Rules enforced here (not just asked for in the prompt):
- 2-5 subtasks (`MAX_SUBTASKS`); extra ones of the same skill are merged
- ids are meaningful ("csv_io", not "subtask-1"); duplicates are renamed
- no subtask that only creates __init__.py: its files move into a sibling code subtask
- at most ONE test subtask per module group (a top-level package); more are merged
- no file belongs to two subtasks, no unsafe paths
"""
import re
from pathlib import PurePosixPath

from crew.files import safe_path

MAX_SUBTASKS = 5
TEST_SKILL = "test_writer"
GENERIC_ID = re.compile(r"^((sub)?-?task|step|part|item|s|t|st)[-_ ]?\d*$|^\d+$", re.I)


def slug(text: str, n: int = 24) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:n].strip("_")


def _is_init_only(s: dict) -> bool:
    return bool(s["files"]) and all(PurePosixPath(f).name == "__init__.py" for f in s["files"])


def _group(path: str) -> str:
    """Module group of a code file: its top-level package, or '.' for a loose module."""
    parts = PurePosixPath(path).parts
    return parts[0] if len(parts) > 1 else "."


def _merge(a: dict, b: dict) -> dict:
    """b folded into a (a keeps its id, skill and title)."""
    a["files"] = a["files"] + [f for f in b["files"] if f not in a["files"]]
    a["instructions"] = (a["instructions"].rstrip() + "\n" + b["instructions"]).strip()
    return a


def normalize_plan(raw: list[dict], max_subtasks: int = MAX_SUBTASKS) -> tuple[list[dict], list[str]]:
    """Returns (subtasks, notes). `notes` lists every repair, for the trace."""
    notes: list[str] = []

    # 1. safe paths, each file owned once
    subs, taken = [], set()
    for s in raw:
        s = {"id": s.get("id", ""), "skill": s["skill"], "title": s.get("title", ""),
             "files": [f for f in s.get("files", []) if safe_path(f) and f not in taken],
             "instructions": s.get("instructions", "")}
        taken |= set(s["files"])
        subs.append(s)

    # 2. no subtask that only creates __init__.py
    for s in [s for s in subs if _is_init_only(s)]:
        hosts = [h for h in subs if h is not s and h["skill"] == s["skill"] and not _is_init_only(h)]
        hosts = hosts or [h for h in subs if h is not s and h["skill"] != TEST_SKILL and not _is_init_only(h)]
        if not hosts:
            continue
        pkg = {str(PurePosixPath(f).parent) for f in s["files"]}
        host = next((h for h in hosts if any(str(PurePosixPath(f).parent) in pkg for f in h["files"])), hosts[0])
        _merge(host, s)
        subs.remove(s)
        notes.append(f"merged __init__-only subtask {s['id'] or s['title']!r} into {host['id'] or host['title']!r}")

    # 3. one test subtask per module group
    code_groups = []
    for s in subs:
        if s["skill"] != TEST_SKILL:
            for f in s["files"]:
                if f.endswith(".py") and _group(f) not in code_groups:
                    code_groups.append(_group(f))
    named = [g for g in code_groups if g != "."]
    tests_by_group: dict[str, dict] = {}
    for s in [s for s in subs if s["skill"] == TEST_SKILL]:
        text = " ".join([s["id"], s["title"], s["instructions"], *s["files"]]).lower()
        group = next((g for g in named if g.lower() in text), (named or ["."])[0])
        if group in tests_by_group:
            _merge(tests_by_group[group], s)
            subs.remove(s)
            notes.append(f"merged test subtask {s['id'] or s['title']!r}: one test subtask per module group ({group})")
        else:
            tests_by_group[group] = s

    # 4. meaningful, unique ids
    seen: set[str] = set()
    for s in subs:
        sid = slug(s["id"])
        if not sid or GENERIC_ID.match(sid) or sid in seen:
            stems = [PurePosixPath(f).stem for f in s["files"] if PurePosixPath(f).name != "__init__.py"]
            base = slug(s["title"]) or (stems[0] if stems else s["skill"])
            if s["skill"] == TEST_SKILL and not base.startswith("test"):
                base = "tests_" + base
            sid = base
            n = 2
            while sid in seen:
                sid, n = f"{base}_{n}", n + 1
            notes.append(f"renamed subtask {s['id']!r} -> {sid!r}")
        s["id"] = sid
        seen.add(sid)

    # 5. at most max_subtasks: merge same-skill neighbours, smallest first
    while len(subs) > max_subtasks:
        pairs = [(len(a["files"]) + len(b["files"]), i, j) for i, a in enumerate(subs)
                 for j, b in enumerate(subs) if i < j and a["skill"] == b["skill"]
                 and (a["skill"] != TEST_SKILL or _group_of(a) == _group_of(b))]
        if not pairs:
            dropped = subs.pop()
            notes.append(f"dropped subtask {dropped['id']!r}: more than {max_subtasks} and nothing to merge it with")
            continue
        _, i, j = min(pairs)
        notes.append(f"merged subtask {subs[j]['id']!r} into {subs[i]['id']!r} (max {max_subtasks})")
        _merge(subs[i], subs[j])
        del subs[j]
    return subs, notes


def _group_of(s: dict) -> str:
    return _group(s["files"][0]) if s["files"] else "."
