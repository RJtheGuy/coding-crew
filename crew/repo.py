"""Start from an existing project (--repo PATH): read its text files, never write to them.

Skipped: VCS/venv/cache/build/output folders, hidden files, `data` folders and data/binary
file types, secrets (.env, keys), symlinks, big files, anything that is not UTF-8 text.
The crew works on COPIES in memory; the result is written to output/ with a diff.
"""
import os
from pathlib import Path

from crew.files import safe_path

SKIP_DIRS = {".git", ".hg", ".svn", "venv", ".venv", "env", "node_modules", "__pycache__", ".pytest_cache",
             ".mypy_cache", ".ruff_cache", ".tox", "dist", "build", "output", "data", "datasets", "site-packages"}
SKIP_EXT = {".csv", ".tsv", ".parquet", ".feather", ".db", ".sqlite", ".sqlite3", ".pkl", ".pickle", ".npy",
            ".npz", ".h5", ".xlsx", ".xls", ".zip", ".gz", ".tar", ".7z", ".png", ".jpg", ".jpeg", ".gif",
            ".ico", ".pdf", ".exe", ".dll", ".so", ".pyc", ".whl", ".bin", ".onnx", ".pt", ".gguf", ".log",
            ".pem", ".key", ".p12", ".pfx"}
SECRET_NAMES = ("id_rsa", "id_ed25519", "credentials", "secrets", ".env", ".npmrc", ".pypirc")


def load_repo(path: str | Path, max_files: int = 300, max_file_bytes: int = 200_000,
              max_total_bytes: int = 1_500_000) -> tuple[dict[str, str], dict[str, int]]:
    """Returns (files, skipped) where skipped counts files left out, by reason."""
    root = Path(path).resolve()
    if not root.is_dir():
        raise ValueError(f"--repo: not a folder: {path}")
    files: dict[str, str] = {}
    skipped: dict[str, int] = {}
    total = 0

    def skip(reason: str):
        skipped[reason] = skipped.get(reason, 0) + 1

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        kept = []
        for d in sorted(dirnames):
            if d in SKIP_DIRS or d.startswith(".") or d.endswith(".egg-info"):
                skip("folder")
            else:
                kept.append(d)
        dirnames[:] = kept
        for name in sorted(filenames):
            p = Path(dirpath, name)
            rel = p.relative_to(root).as_posix()
            low = name.lower()
            if p.is_symlink():
                skip("symlink")
            elif name.startswith(".") or any(low.startswith(s) for s in SECRET_NAMES):
                skip("hidden/secret")
            elif p.suffix.lower() in SKIP_EXT:
                skip("data/binary type")
            elif not safe_path(rel):
                skip("unsafe path")
            elif p.stat().st_size > max_file_bytes:
                skip("too big")
            else:
                raw = p.read_bytes()
                if b"\0" in raw[:8192]:
                    skip("binary")
                    continue
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    skip("not utf-8")
                    continue
                if len(files) >= max_files or total + len(raw) > max_total_bytes:
                    skip("over the size limit")
                    continue
                files[rel] = text
                total += len(raw)
    return files, skipped


def tree_summary(files: dict[str, str], limit: int = 120) -> str:
    lines = [f"{p} ({len(c.splitlines())} lines)" for p, c in sorted(files.items())]
    if len(lines) > limit:
        lines = lines[:limit] + [f"(... {len(files) - limit} more files)"]
    return "\n".join(lines) or "(empty)"
