"""Everything the crew writes to disk under output/<run>/ (never anywhere else).

    output/<run>/
      project/            approved result (+ CONTRACT.md)           <- only after approval
      failed_project/     the last state of a FAILED run, for inspection (not approved, not run on the host)
      changes.diff        --repo runs: unified diff against the original files
      rounds/r<N>/        one folder per round: files/, pytest_output.txt, workers/, result.md
      CREW_REPORT.md
"""
import difflib
import re
from pathlib import Path

PYTEST_INI = "[pytest]\npythonpath = .\n"


def has_pytest_config(files: dict[str, str]) -> bool:
    return ("pytest.ini" in files or "[tool.pytest" in files.get("pyproject.toml", "")
            or "[pytest]" in files.get("tox.ini", "") or "[tool:pytest]" in files.get("setup.cfg", ""))


def with_pytest_ini(files: dict[str, str]) -> dict[str, str]:
    """The project's own pytest config wins; add ours only when there is none."""
    return dict(files) if has_pytest_config(files) else {**files, "pytest.ini": PYTEST_INI}


def write_file(dest: Path, rel: str, content: str) -> None:
    """Write dest/rel; refuse anything that would land outside dest."""
    root = dest.resolve()
    target = (root / rel).resolve()
    if root != target and root not in target.parents:
        raise ValueError(f"refusing to write outside {dest}: {rel}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "w", encoding="utf-8", newline="") as f:      # byte-exact: no CRLF translation
        f.write(content)


def write_tree(dest: Path, files: dict[str, str], contract: str = "") -> None:
    for rel, content in files.items():
        write_file(dest, rel, content)
    if contract:
        write_file(dest, "CONTRACT.md", contract)


def unified_diff(base: dict[str, str], new: dict[str, str]) -> str:
    out = []
    for path in sorted(set(base) | set(new)):
        a, b = base.get(path), new.get(path)
        if a == b:
            continue
        out.extend(difflib.unified_diff((a or "").splitlines(True), (b or "").splitlines(True),
                                        "/dev/null" if a is None else f"a/{path}",
                                        "/dev/null" if b is None else f"b/{path}"))
        if out and not out[-1].endswith("\n"):
            out.append("\n\\ No newline at end of file\n")
    return "".join(out)


def safe_name(worker: str) -> str:
    return re.sub(r"[^\w.-]+", "-", worker)


def round_dir(out_dir: str | Path, rnd: int) -> Path:
    return Path(out_dir) / "rounds" / f"r{rnd}"


def dump_round_files(out_dir, rnd: int, files: dict[str, str], pytest_output: str | None) -> None:
    d = round_dir(out_dir, rnd)
    for rel, content in files.items():
        write_file(d / "files", rel, content)
    if pytest_output is not None:
        write_file(d, "pytest_output.txt", pytest_output)


def dump_worker(out_dir, rnd: int, worker: str, prompt: str, answer: str) -> None:
    d = round_dir(out_dir, rnd) / "workers"
    write_file(d, f"{safe_name(worker)}.prompt.txt", prompt)
    write_file(d, f"{safe_name(worker)}.answer.txt", answer)
