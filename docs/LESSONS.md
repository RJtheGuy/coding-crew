# Lessons: what a local 8B model can and cannot do in this crew

Model: `qwen3:8b` (num_ctx 8192, shared GPU). Tasks: `textstats` (small) and `csv_cleaner` (CLI + file I/O), both with
human-approved contracts. **5 runs per cell, so one run = 20 percentage points: differences of 1-2 runs are noise.**
Raw data: `bench/results.csv`, `bench/calls.csv`; the invalid first run is in `bench/archive/`.

## Pass rate by change (passed / runs)

| Step | textstats | csv_cleaner | What changed |
|---|---|---|---|
| Before the benchmark (3 real runs, no contract) | - | 0/3 | contract-first, 2 waves, triage |
| Benchmark v1 (invalid) | 0/10 | 0/10 | A harness bug: the planner dropped `__init__.py`, so no package could be imported. Not a model result. |
| `baseline` (fixed planner, no repeat penalty) | 0/5 | 0/5 | 4 of 5 textstats failures were a cut-off test file |
| `repeat_penalty` 1.1 | 2/5 | 0/5 | now the default |
| `default` = penalty + early contract fix (option 3) | 1/5 | 0/5 | failing contract examples go into the first fix prompt, before wave 2 |
| `coder` (qwen2.5-coder:7b) | 0/5 | 0/5 | **not a fair test, see below** |

Totals: baseline 0/10, repeat_penalty 2/10, default 1/10, coder 0/10. The early fix did not measurably help
(1/5 vs 2/5 on textstats is within noise). It is kept because it is cheap and right in principle: tests are written
against repaired code.

## What each change did

- **Contract + human-approved examples:** turned vague failures into measurable ones (a failing example names the exact input/expected/got). It did not make the model pass.
- **Ensuring every contract file has an owner:** fixed a real planner bug (missing `__init__.py`) that hid everything else. Lesson: the first 0/20 was our bug, so check failures at the file level before blaming the model.
- **repeat_penalty 1.1:** removed the test writer's repetition loops: cut-off calls 12/16 -> 0/13 on textstats. It is the only change with a clear effect, and it does not reload the model.
- **Context budget (8192):** *not* the problem. Largest prompt+answer was 7.6k tokens (csv test writer), no call was cut off by the window. Cut-offs were loops hitting `num_predict`, plus a few invalid-Python answers (4 in one default csv run). Per-subtask contract sections are not needed yet; revisit only if contracts grow.
- **coder model:** qwen2.5-coder:7b answered `NO CHANGES` (4 tokens) to nearly every code and test prompt, so it wrote no code in any of the 10 runs. This is an instruction-following mismatch with our worker protocol ("answer exactly NO CHANGES if nothing to change"), not evidence about its coding skill. The experiment is therefore inconclusive. Making it work would need a protocol without that escape hatch, which was out of scope tonight. qwen3:8b was loaded again afterwards (checked via `/api/ps`).

## Failure categories (all non-passing runs, final configs)

| Category | Typical cause |
|---|---|
| test bug | wrong fixtures/assertions written by the test writer; `no tests found` after a cut-off |
| contract example | the code violates an example: wrong exception import, output file not written, output directory not created, header's first letter dropped (`ame` for `name`) |
| code bug | the code passes the contract examples but fails tests (e.g. `StopIteration`) |
| cut-off file | answer hit `num_predict` (loops) or was invalid Python |

## Conclusion

A local 8B model, in this crew, can reliably: follow a given contract's structure, write small pure functions,
write docs, and (with a repeat penalty) produce a complete test file. It sometimes solves a small task (textstats:
about 1-2 runs in 5, with high variance).

It cannot yet, in 3 rounds: write consistent code *and* correct tests for anything involving file I/O and a CLI
(csv_cleaner 0/25 across all qwen3 configs), because it repeats the same wrong pattern in fix rounds and
the tests it writes encode its own misunderstanding. The crew's machinery (contract, examples, triage, sandbox) makes
failures visible and cheap to inspect; it does not make the model more capable.

If this is picked up again: try a stronger or coder model with a worker protocol that has no "NO CHANGES" shortcut,
split CLI/file-I/O into its own subtask with its own contract examples, and use at least 10 runs per cell.
