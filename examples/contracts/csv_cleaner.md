# CONTRACT: csvclean

Task: a Python package `csvclean` that cleans a CSV of customers. Standard library only.

## Package layout
- `csvclean/__init__.py`: re-exports `clean` and `validate_age` from `csvclean.core`
- `csvclean/core.py`: `validate_age` and `clean` (below)
- `csvclean/cli.py`: `main(argv=None) -> int` and the line `if __name__ == "__main__": raise SystemExit(main())`
- `tests/test_core.py`: pytest tests for `csvclean.core`
- `tests/test_cli.py`: pytest tests for `csvclean.cli`
- `README.md`: what it does, how to use it, one example

## Input format
UTF-8 CSV (a leading BOM is allowed). The FIRST line is the header; header names are stripped of spaces. The column `age` is required; other columns (typically `name`, `email`) are kept as they are. Blank lines are ignored. A row with fewer cells than the header gets `""` for the missing cells; cells beyond the header are ignored.

## Public API
Tests and callers import exactly these names (`from csvclean import clean`, `from csvclean.core import validate_age`).

- `validate_age(value: str) -> str | None`: returns `None` if `value` is valid, else the reason. `value` is assumed already stripped. Valid = an integer written with ASCII digits and an optional leading `-` (so `"30"` and `"030"`), and `0 <= int(value) <= 120`.
  - not an integer (`""`, `"abc"`, `"12.5"`, `"+3"`, `"3 0"`) -> `"age is not an integer"`
  - an integer outside 0..120 (`"-5"`, `"121"`) -> `"age out of range 0-120"`
- `clean(path: str | os.PathLike) -> tuple[list[dict[str, str]], list[dict[str, str]]]`: returns `(rows, rejected)`. For every data row, in file order:
  1. trim every cell with `str.strip()`; 2. lower-case the value of the `email` column (only that column, if it exists); 3. the cleaned row is a `dict` mapping header name -> str (the age stays a string, e.g. `"30"`);
  4. if an identical cleaned row (all columns equal) was already seen earlier in the file, drop it silently (it appears nowhere); 5. otherwise check `validate_age(row["age"])`: valid -> append to `rows`; invalid -> append to `rejected` as a copy of the cleaned row plus the key `"reason"` with the reason string.
  Both lists keep file order. A duplicate of a rejected row is also dropped silently.
- Errors: `FileNotFoundError` if `path` does not exist; `ValueError("missing required column: age")` if the header has no `age` column (this includes an empty file, or a file whose first line is blank).

## CLI
Command: `python -m csvclean.cli INPUT [--out-dir DIR]`. `main(argv: list[str] | None = None) -> int` is the entry point: `argv` defaults to `sys.argv[1:]`; it returns the exit code and never calls `sys.exit` itself.
- Writes `clean.csv` (header + `rows`) and `rejected.csv` (header + the extra column `reason`, + `rejected`) into `DIR` (default: the current directory; created if missing). Both files are always written, even when empty (header only). UTF-8, written with the `csv` module (`newline=""`).
- Prints one line to stdout: `cleaned: <len(rows)>, rejected: <len(rejected)>` and returns `0`.
- If INPUT does not exist or has no `age` column: prints `error: <message>` to stderr and returns `2`, writing no files.
- Tests: the working directory is read-only in the sandbox. ALWAYS create input files with pytest's `tmp_path` and pass `--out-dir` pointing into `tmp_path`; never rely on the current directory. A multi-line test file must start with the header on its FIRST line (no leading newline).

## Examples
Each block is run as a doctest against the finished code (self-contained, standard library only).
```python
>>> import tempfile, pathlib
>>> from csvclean import clean
>>> d = pathlib.Path(tempfile.mkdtemp())
>>> src = d / "in.csv"
>>> _ = src.write_text("name,email,age\n Ann , ANN@X.COM ,30\nAnn,ann@x.com,30\nBob,bob@x.com,abc\nCy,cy@x.com,121\n", encoding="utf-8")
>>> rows, rejected = clean(src)
>>> rows
[{'name': 'Ann', 'email': 'ann@x.com', 'age': '30'}]
>>> rejected
[{'name': 'Bob', 'email': 'bob@x.com', 'age': 'abc', 'reason': 'age is not an integer'}, {'name': 'Cy', 'email': 'cy@x.com', 'age': '121', 'reason': 'age out of range 0-120'}]
```
```python
>>> from csvclean.core import validate_age
>>> print(validate_age("30"))
None
>>> validate_age("-5")
'age out of range 0-120'
>>> validate_age("12.5")
'age is not an integer'
```
```python
>>> import tempfile, pathlib
>>> from csvclean.cli import main
>>> d = pathlib.Path(tempfile.mkdtemp())
>>> src = d / "in.csv"
>>> _ = src.write_text("name,email,age\nAnn,ANN@X.COM,30\nBob,bob@x.com,abc\n", encoding="utf-8")
>>> main([str(src), "--out-dir", str(d / "out")])
cleaned: 1, rejected: 1
0
>>> sorted(p.name for p in (d / "out").iterdir())
['clean.csv', 'rejected.csv']
>>> (d / "out" / "clean.csv").read_text(encoding="utf-8").splitlines()
['name,email,age', 'Ann,ann@x.com,30']
>>> (d / "out" / "rejected.csv").read_text(encoding="utf-8").splitlines()
['name,email,age,reason', 'Bob,bob@x.com,abc,age is not an integer']
>>> main([str(d / "missing.csv"), "--out-dir", str(d / "out2")])
2
```
