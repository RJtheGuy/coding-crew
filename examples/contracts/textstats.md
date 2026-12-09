# CONTRACT: textstats

Task: a small Python package `textstats` (word count, character count, top words, a command line). Standard library only.

## Package layout
- `textstats/__init__.py`: re-exports `word_count`, `char_count`, `top_words` from `textstats.core`
- `textstats/core.py`: the three functions below
- `textstats/cli.py`: `main(argv=None) -> int` and the line `if __name__ == "__main__": raise SystemExit(main())`
- `tests/test_core.py`: pytest tests for `textstats.core`
- `tests/test_cli.py`: pytest tests for `textstats.cli`
- `README.md`: what it does, how to use it, one example

## Public API
Tests and callers import exactly these names (`from textstats import word_count`, `from textstats.core import top_words`).

- `word_count(text: str) -> int`: the number of words. Any run of whitespace separates words, so it equals `len(text.split())`. Empty or whitespace-only text gives `0`.
- `char_count(text: str) -> int`: the number of characters that are not whitespace (whitespace = any character for which `str.isspace()` is true).
- `top_words(text: str, n: int = 3) -> list[tuple[str, int]]`: the `n` most common words with their counts. A word is a whitespace-separated token of `text.lower()`; punctuation is NOT removed (`"hat."` and `"hat"` are different words). Sorted by count, highest first; words with the same count are sorted alphabetically (ascending). If there are fewer than `n` distinct words, all of them are returned. `n == 0` gives `[]`.
- Errors: `top_words` raises `ValueError("n must be >= 0")` when `n < 0`. No other function raises on `str` input.

## CLI
Command: `python -m textstats.cli FILE` (one positional argument; the file is read as UTF-8).
`main(argv: list[str] | None = None) -> int` is the entry point: `argv` defaults to `sys.argv[1:]`; it returns the exit code and never calls `sys.exit` itself.
On success it prints exactly three lines to stdout and returns `0`:
```
words: <word_count>
chars: <char_count>
top: <w1>=<c1>, <w2>=<c2>, <w3>=<c3>
```
`top` uses `top_words(text)` (n = 3), entries joined by `", "`. If the text has no words the line is `top: -`.
If FILE cannot be read, it prints `error: cannot read <FILE>` to stderr and returns `2`.
In tests, create input files with pytest's `tmp_path`, call `main([str(path)])` and read the output with `capsys`.

## Examples
Each block is run as a doctest against the finished code (self-contained, standard library only).
```python
>>> from textstats import word_count, char_count, top_words
>>> word_count("  hello   world\n")
2
>>> word_count("")
0
>>> char_count("a b\tc\n")
3
>>> top_words("The cat and the hat", 2)
[('the', 2), ('and', 1)]
>>> top_words("b a b", 0)
[]
```
```python
>>> import tempfile, pathlib
>>> from textstats.cli import main
>>> path = pathlib.Path(tempfile.mkdtemp()) / "t.txt"
>>> _ = path.write_text("the cat and the hat", encoding="utf-8")
>>> main([str(path)])
words: 5
chars: 15
top: the=2, and=1, cat=1
0
>>> main([str(path.parent / "missing.txt")])
2
```
