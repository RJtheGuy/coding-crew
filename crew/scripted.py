"""Scripted provider: canned answers for the demo task (examples/tasks/textstats.md).

Lets you watch the whole team work with NO model: contract + plan, wave 1 (two
code workers in parallel), wave 2 (tests + docs, written against the real code),
a failing test, a fix round for the code owner only, review and approval. Also used by the
unit tests. Turn it on with CREW_LLM=scripted.

The first version of word_count has a bug on purpose (two spaces count as
an extra word), so the tests fail and the fix loop runs.
"""
from crew.llm import Provider
from crew.nodes import PlanOut, ReviewOut

PLAN = {"subtasks": [
    {"id": "core", "skill": "python_dev", "title": "Text statistics functions",
     "files": ["textstats/__init__.py", "textstats/core.py"],
     "instructions": "word_count, char_count (no spaces), top_words(text, n)"},
    {"id": "cli", "skill": "python_dev", "title": "Command line",
     "files": ["textstats/cli.py"], "instructions": "main(argv) reads a file and prints the stats"},
    {"id": "tests", "skill": "test_writer", "title": "Tests",
     "files": ["tests/test_core.py", "tests/test_cli.py"], "instructions": "pytest tests for core and cli"},
    {"id": "readme", "skill": "docs_writer", "title": "README",
     "files": ["README.md"], "instructions": "how to install and use"},
]}

CORE_BUGGY = '''import re
from collections import Counter


def word_count(text: str) -> int:
    return len(text.strip().split(" ")) if text.strip() else 0


def char_count(text: str) -> int:
    return len(re.sub(r"\\s", "", text))


def top_words(text: str, n: int = 3) -> list[tuple[str, int]]:
    if n < 0:
        raise ValueError("n must be >= 0")
    counts = Counter(text.lower().split())
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:n]
'''

CONTRACT = """# CONTRACT: textstats

## Package layout
- `textstats/__init__.py` re-exports `word_count`, `char_count`, `top_words`
- `textstats/core.py` the three functions
- `textstats/cli.py` `main(argv=None) -> int`
- `tests/test_core.py`, `tests/test_cli.py`, `README.md`

## Public API
- `word_count(text: str) -> int`: words separated by any whitespace; empty text -> 0
- `char_count(text: str) -> int`: characters without whitespace
- `top_words(text: str, n: int = 3) -> list[tuple[str, int]]`: n most common lowercase words with counts

## CLI
`python -m textstats.cli FILE` prints `words: N`, `chars: N`, `top: w=c, w=c`; exit code 0.

## Examples
```python
>>> from textstats import word_count, char_count, top_words
>>> word_count("hello   world ")
2
>>> char_count("a b")
2
>>> top_words("b a b", 1)
[('b', 2)]
```
"""

ANSWERS = {
    ("core", False): "### textstats/__init__.py\n```python\nfrom textstats.core import char_count, top_words, word_count\n```\n\n"
                     "### textstats/core.py\n```python\n" + CORE_BUGGY + "```",
    ("core", True): "### textstats/core.py\n```python\n" + CORE_BUGGY.replace(
        'len(text.strip().split(" ")) if text.strip() else 0', "len(text.split())") + "```",
    ("cli", False): '''### textstats/cli.py
```python
import argparse
import sys

from textstats.core import char_count, top_words, word_count


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Text statistics")
    ap.add_argument("path")
    args = ap.parse_args(argv)
    try:
        with open(args.path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        print(f"error: cannot read {args.path}", file=sys.stderr)
        return 2
    print(f"words: {word_count(text)}")
    print(f"chars: {char_count(text)}")
    print("top: " + (", ".join(f"{w}={c}" for w, c in top_words(text)) or "-"))
    return 0
```''',
    ("tests", False): '''### tests/test_core.py
```python
from textstats.core import char_count, top_words, word_count


def test_word_count_simple():
    assert word_count("hello world") == 2


def test_word_count_extra_spaces():
    assert word_count("hello   world ") == 2


def test_word_count_empty():
    assert word_count("") == 0


def test_char_count_ignores_spaces():
    assert char_count("a b\\nc") == 3


def test_top_words():
    assert top_words("b a b", 1) == [("b", 2)]
```

### tests/test_cli.py
```python
from textstats.cli import main


def test_cli_prints_stats(tmp_path, capsys):
    f = tmp_path / "t.txt"
    f.write_text("the cat and the hat", encoding="utf-8")
    assert main([str(f)]) == 0
    out = capsys.readouterr().out
    assert "words: 5" in out and "the=2" in out
```''',
    ("readme", False): '''### README.md
```markdown
# textstats

Small text statistics: word count, characters without spaces, top words.

    python -m pip install -e .
    python -c "from textstats import word_count; print(word_count('hi there'))"
    python -m textstats.cli notes.txt
```''',
}


class ScriptedProvider(Provider):
    def __init__(self):
        self.calls = []
        self.prompts = []        # every worker/planner call: {role, meta, system, prompt}

    def json(self, role, schema, system, prompt, meta=None):
        self.calls.append(role)
        self.prompts.append({"role": role, "meta": meta or {}, "system": system, "prompt": prompt})
        if schema is PlanOut:
            return PlanOut.model_validate(PLAN)
        if schema is ReviewOut:
            return ReviewOut(approved=True, issues=[])
        raise ValueError(f"no script for {schema}")

    def text(self, role, system, prompt, meta=None):
        self.calls.append(role)
        meta = meta or {}
        self.prompts.append({"role": role, "meta": meta, "system": system, "prompt": prompt})
        if role == "planner":
            return CONTRACT
        parts = []
        for sid in meta.get("subtasks", []):
            key = (sid, bool(meta.get("fix")))
            if key in ANSWERS:
                parts.append(ANSWERS[key])
        return "\n\n".join(parts) or "NO CHANGES"
