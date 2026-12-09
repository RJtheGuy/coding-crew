# How it works

## The graph
```
START → planner → staff ══Send×N══▶ worker (wave 1: code) → integrate ──┬─▶ wave2 ══Send×M══▶ worker (wave 2: tests, docs)
         │                              ▲                                 │                          │
   CONTRACT.md + plan                   ║                                 └─▶ tester ◀── integrate ◀─┘
                                        ║
                       Send (only the owners that must fix) ═ fix ◀── decide ◀── reviewer ◀── tester
                                                                         │
                                                  approval ◀─────────────┤ all green
                                                     │                   │
                                                     ▼                   │
                                                   report ◀──────────────┘ out of rounds / sandbox error
                                                     │
                                                    END
```
Exact graph: `docs/graph.mmd` (`python -m crew.run --mermaid`).

## Who does what
| Step | Kind | What it does |
|---|---|---|
| contract_review | person | `interrupt()`: you approve, edit or reject CONTRACT.md + plan before any worker starts (`--yes` skips) |
| early_fix | code | A failing contract example sends its text to the code owners to fix the code right away, before wave 2, so tests are written against repaired code (once per round, `limits.early_contract_fix`) |
| contract_check | code | Runs the contract's `>>>` examples in the sandbox after the code wave (no model); result is ground truth |
| planner | model | 1) writes `CONTRACT.md`, 2) splits the task into 2-5 subtasks; `plan.py` repairs the plan in code |
| staff | code | Workers per skill = min(subtasks, max_workers); skips roles that are OFF; sorts them into waves |
| worker | model | One per team member, in parallel; gets the contract; returns files; may only write its own |
| wave2 | code | Starts the test/docs workers once the code is merged, so they read the real code |
| integrate | code | Merges files, records owners, reports two workers writing one file |
| tester | code | Copies the files into a fresh sandbox container and runs pytest; saves the round to disk |
| reviewer | code + model | Rule checks (eval, exec, shell=True, secrets), then a model review against the contract if tests pass |
| decide | code | Approve, or triage the failures and send feedback to the right owner, or give up |
| approval | person | `interrupt()`: you say yes before the project is exported |
| report | code | `CREW_REPORT.md`; a failed run also writes `failed_project/` |

## Why a contract, and why two waves
Parallel workers cannot see each other's code. Without a shared spec they
guess: one writes `clean_csv`, the other imports `clean`. `CONTRACT.md` is that
spec: package layout, exact signatures and return types, errors raised, CLI,
2 examples. Every worker and the reviewer receive it, and it is exported with
the project.

Tests and docs written *at the same time* as the code are guesses too (and two
test writers contradict each other). So `team.yaml` marks `test_writer` and
`docs_writer` as `wave: 2`: they start after the code workers finish and see the
real files plus the contract.

## The contract checker (ground truth, no model)
The planner writes the contract's examples as doctests. After every code wave `contract_check` runs them in the
sandbox against the real code (output compared as text, then as Python literals). Then:

| Situation | Who gets the feedback |
|---|---|
| a contract example fails on the code | the **code owner** (even if all tests are green; such a run is not approved) |
| the code passes every example, and a test fails an assertion about a function the examples cover | the **test owner** first ("the code is the ground truth here") |
| tests and code disagree about something no example covers | as before: the code owner first |
| an example is itself broken (NameError, SyntaxError) or there are no examples | ignored as ground truth; shown in the report |

A wrong example is therefore costly, which is why you approve the contract first.

## Planner limits (enforced in `crew/plan.py`, not just asked for)
- 2-5 subtasks (more are merged, same skill first)
- meaningful ids (`subtask-1` is renamed from its title or files)
- no subtask that only creates `__init__.py` (its files move into a sibling code subtask)
- at most one test subtask per package (merged otherwise)
- no file in two subtasks, only safe paths

## How feedback finds the right worker (`crew/triage.py`)
Each failing test or collection error in the pytest output becomes one issue:

| What failed | Goes to |
|---|---|
| assertion failure, `pytest.raises` not raised | the **code owner** first (owners of the modules the test imports / the files in the traceback) |
| exception raised inside a code file | the code owner of that file |
| collection error, or an error raised in the test file itself (NameError, missing fixture, bad import) | the **test owner** |
| …but a test importing a name/module that CONTRACT.md defines and the code lacks | the code owner |
| …but an error whose traceback ends in a non-test file (e.g. SyntaxError in the code) | the code owner |
| review issue | the owner of the file named in the issue |

- Test writers may change a test only if it contradicts CONTRACT.md or the error is in the test itself.
- **Stalled**: if a fix round changed nothing (everyone answered `NO CHANGES`), the next round asks the other side too
  (the test owner is told to check the tests against the contract).
- Only the workers with feedback run in a fix round; code owners run before test owners.

## Debugging a run
Every run, including failed ones, writes `output/<run>/rounds/r<N>/`:
`files/` (the project as it was tested), `pytest_output.txt` (the full output, not the 4000-char tail the
workers get), `workers/<w>.prompt.txt` and `.answer.txt` (what each worker saw and answered),
`result.md` (what was written, review issues, who got which feedback and why).
A failed run also exports its last state to `failed_project/` (with CONTRACT.md). It is **not approved** and
is never executed on the host; it is only there to read.

`--pause-before <node…>` stops before a node (LangGraph `interrupt_before`); `--show-state` prints the shared state
at each stop and at the approval question. Enter continues, `q` stops without exporting.

## Working on an existing project: `--repo PATH`
The crew reads the project's text files (skipping `.git`, venvs, caches, `data/`, `build/`, binaries, data files,
secrets, symlinks, big files) and works on in-memory copies. The planner sees the file list; workers may change
only the files their subtasks name. The tests of the existing project run in the sandbox together with the new ones
(stdlib + pytest only, no network). On approval the result goes to `output/<run>/project/` and a unified diff to
`output/<run>/changes.diff`. Nothing is ever written to your folder.

## The sandbox, in one line per protection
| Protection | Setting |
|---|---|
| No network | `network_disabled=True` |
| Not root | `user=65534:65534` |
| Limits | `mem_limit`, `nano_cpus`, `pids_limit=128`, timeout → exit 124 |
| No host files | files copied in with `put_archive`; nothing mounted |
| Only /tmp writable | `tmpfs /tmp 64 MB` |
| Gone after | `container.remove(force=True)` |

## LangGraph features used
Send (dynamic team, two waves), conditional edges, Command with `destinations` (decide), reducers (`files`,
`owners` merged; `contributions`, `trace`, `rounds_log` appended), loops with a limit, `interrupt` +
`Command(resume=…)`, `interrupt_before` (step-through), checkpointer + thread_id, `max_concurrency`, streaming,
recursion_limit.
