"""Turning a model's answer into files, safely.

Workers answer in this format (easy for small local models, no JSON escaping):

    ### textstats/core.py
    ```python
    def word_count(text): ...
    ```
"""
import re
from pathlib import PurePosixPath

BLOCK = re.compile(r"^###\s+`?([\w./-]+)`?\s*\n```[\w+-]*\n(.*?)\n```", re.M | re.S)


def parse_files(answer: str) -> dict[str, str]:
    return {path.strip(): body + "\n" for path, body in BLOCK.findall(answer)}


def safe_path(path: str) -> bool:
    """Relative, inside the project, no hidden tricks."""
    p = PurePosixPath(path)
    return (not p.is_absolute() and ".." not in p.parts and len(path) < 200
            and not any(part.startswith(".") for part in p.parts))


def snapshot(files: dict[str, str], limit: int = 12000, first: list[str] = ()) -> str:
    """Current codebase as context for a worker, cut to `limit` characters.
    Files in `first` come first, so what matters most is never the part that gets cut."""
    order = [p for p in first if p in files] + [p for p in sorted(files) if p not in set(first)]
    out, size = [], 0
    for path in order:
        block = f"### {path}\n```\n{files[path]}```\n"
        if size + len(block) > limit:
            out.append(f"(... {len(order) - len(out)} more files not shown)")
            break
        out.append(block)
        size += len(block)
    return "\n".join(out) or "(no files yet)"
