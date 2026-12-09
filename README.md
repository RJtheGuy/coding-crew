# Coding Crew – a LangGraph coding team that grows with the job

You give it a task. A **planner** first writes **CONTRACT.md** (file layout, exact
function signatures, errors, CLI, examples), then splits the task into 2-5
subtasks, each needing a **skill**. The team is **staffed from those skills**:
more work for a skill means more workers for it (python_dev #1, #2, #3…), up to
a limit. **Wave 1**: the code workers build in parallel, all following the contract.
**Wave 2**: test and docs writers start, and see the real code. The code is
**tested in a locked Docker sandbox**, a **reviewer** checks it against the
contract, failures go to **the right owner** (assertion failures → code owner;
broken tests → test owner), and **you approve** before anything leaves the sandbox.

```
task → planner (CONTRACT.md + plan) → YOU approve / edit / reject the contract  (--yes skips)
     → staff → wave 1: [python_dev#1 · python_dev#2]    (parallel, build to the contract)
     → contract_check: the contract's >>> examples run in the sandbox against the code (no model)
       (examples fail → the code owners fix the code BEFORE wave 2, once per round: `limits.early_contract_fix`)
     → wave 2: [test_writer#1 · docs_writer#1]          (see the real code)
     → integrate → tests in Docker sandbox → reviewer → decide
          decide: all green → you approve → export (project/ + CONTRACT.md)
                  failing   → triage → the owner fixes → test again (max rounds)
                  gave up   → failed_project/ + rounds/ for debugging
```

Everything runs in Docker: the team in one container, and every test run in a
fresh, throwaway **sandbox** container with no network, no root, and memory,
CPU and time limits. Generated code never runs on your PC.

## Quick start (Docker)

```bash
docker compose build                    # the team
docker compose build sandbox            # the sandbox image (python + pytest)
docker compose run --rm crew --team     # skills and how many workers each may get
docker compose run --rm crew --check    # Ollama reachable? sandbox working?

# Demo with no model (canned answers): watch a team of 4, a failing test, a fix, approval
CREW_LLM=scripted docker compose run --rm crew --task examples/tasks/textstats.md

# Real run with your local model
docker compose run --rm crew --task examples/tasks/csv_cleaner.md
docker compose run --rm crew --task "Write a function that validates Italian tax codes, with tests"
docker compose run --rm crew --task examples/tasks/textstats.md --off docs_writer
```

Results appear on your PC in `output/<time>/`:
```
project/           the approved result, with CONTRACT.md           (only after approval)
failed_project/    the last state of a FAILED run, for inspection  (not approved, never run on your PC)
rounds/r1/ r2/…    per round: files/ (the project as tested), pytest_output.txt (FULL),
                   workers/<w>.prompt.txt + .answer.txt (what each worker saw and said), result.md (routing)
changes.diff       --repo runs only: what changed against your original files
CREW_REPORT.md     contract, subtasks, team, rounds, review issues, full trace
```

## Step through a run, or start from an existing project
```bash
# stop before the tester and before every fix round, and print the state each time (Enter = go on, q = stop)
python -m crew.run --task examples/tasks/csv_cleaner.md --pause-before tester fix --show-state
# nodes: planner staff worker wave2 integrate tester reviewer decide fix approval report

# improve an existing project: its text files are read (.git, venvs, data, binaries, secrets are skipped);
# the result + changes.diff are written to output/<run>/ and your folder is never touched
python -m crew.run --task "Add a --json flag to the CLI" --repo ../myproject
# in Docker, mount the project read-only into the CREW container (never into the sandbox):
docker compose run --rm -v /path/to/myproject:/repo:ro crew --task "..." --repo /repo
```
In the sandbox only the standard library and pytest exist (no network), so an
existing project that needs third-party packages cannot pass its tests there.

**If `--check` says Ollama FAIL:** your Ollama container publishes only on
127.0.0.1. Join Taaluma's network instead:
```bash
docker network ls                                   # e.g. taalumaos_default
TAALUMA_NET=taalumaos_default docker compose -f docker-compose.yml -f docker-compose.taaluma.yml run --rm crew --check
```

## How the team grows (the "amplify" part)
- Roles are Markdown files in `skills/` (`python_dev.md`, `test_writer.md`, …).
  The planner sees every **enabled** role and its description.
- `team.yaml` says which roles are ON and the **maximum workers per role**.
- `staff` counts the subtasks per role: 1 subtask → 1 worker; 5 python
  subtasks with `max_workers: 3` → `python_dev ×3`, work shared round-robin.
- `wave: 2` on a skill (test_writer, docs_writer) makes it start after the code workers are done.
- `limits.max_parallel` caps how many work **at the same time**. A 10 GB GPU
  serves one model at a time, so 2 is sensible; the rest wait their turn.
- Add a role: create `skills/sql_dev.md`, add `sql_dev: {enabled: true, max_workers: 2}`
  to `team.yaml`. No code change.

## Approving the contract
After the planner, the run pauses and shows `CONTRACT.md` and the subtasks:
`[a]pprove / [e]dit the file / [r]eject`. Edit `output/<run>/CONTRACT.md` in your editor, save, press Enter: it is
shown again, and your edited file is what every worker, the contract checker and the reviewer get. Reject stops
before any worker starts. `--yes` skips the question.

The contract's examples are doctests (`>>> add(1, 2)` / `3`). They are run as checks after the code wave and
are the ground truth when tests and code disagree: a failing example goes to the code owner (even if the tests are
green, the run is not approved); if the code passes them all, a test that disagrees about a covered function gets
the feedback first. Read them when you approve: a wrong example makes the team fix the wrong thing.

## Benchmark: compare configs
```bash
python -m crew.bench --tasks textstats,csv_cleaner --runs 5 --config baseline
python -m crew.bench --tasks textstats,csv_cleaner --runs 5 --config repeat_penalty
python -m crew.bench --report                      # compare everything in bench/results.csv
```
Each run is `--yes` with the Docker sandbox. If `examples/contracts/<task>.md` exists it replaces the planner's contract
(a **human-approved contract**: the planner only plans the subtasks); `--model-contract` ignores it. Per task it reports
pass rate, average rounds, average time and the most common failure (cut-off file / contract example / test bug / code bug),
and appends one row per run to `bench/results.csv`. Configs are overrides on `team.yaml` in `bench/configs.yaml`
(`default` = `team.yaml`, which has `repeat_penalty: 1.1` for python_dev, test_writer, data_engineer; `baseline` = the old
default without the penalty; `coder` = an EXPERIMENT with a second model; none changes `num_ctx`). Per-run folders (files, pytest output, worker prompts) are in
`bench/runs/`. A failed run always counts its rounds as 3 (the limit). Five runs per config is a small sample:
differences of one or two runs are noise. `--contract FILE` does the same for a single `crew.run`.

Every worker model call is logged to `bench/calls.csv` (prompt/answer tokens as counted by Ollama, chars, whether the
answer was cut off and by which limit: `ctx` = prompt + answer filled the 8192 window, `num_predict`, `invalid-python`),
and each run row carries `max_prompt_tok`, `max_ctx_tok`, `truncated_calls`, `invalid_files`, `cutoff_any`. The run and
`--report` print a CONTEXT BUDGET table per task/config/role, to see whether the context budget is the problem.

## Models
`team.yaml → models.default: qwen3:8b`, the same model Taaluma and Nuru use,
so the GPU never swaps models. A coder model (`qwen2.5-coder:7b`) writes
better code, but on a 10 GB GPU it swaps out Taaluma's model; it is an option
(commented out in `team.yaml`, `models.python_dev` / `models.test_writer`), never the default.
`num_ctx` is fixed at 8192 in `crew/llm.py` (changing it makes Ollama reload the model). `num_predict`
(max tokens of one answer) is set per skill in `team.yaml`; python that does not parse (cut off, or the model
looping) is never written: the worker is asked once more.

## Without Docker (development of the crew itself)
```bash
pip install -r requirements.txt
python -m pytest -q                         # 54 tests; Docker sandbox tests run if Docker is up
CREW_LLM=scripted python -m crew.run --task examples/tasks/textstats.md --yes
```
The sandbox still uses Docker. `CREW_SANDBOX=local` runs tests on your
machine with **no isolation** and exists only for this repo's own tests.

## Project map
```
team.yaml            roles ON/OFF, workers per role, limits, sandbox settings
TEAM_RULES.md        rules every worker and the reviewer receive
skills/*.md          one role per file: planner, python_dev, test_writer, docs_writer, data_engineer, frontend_dev, reviewer
crew/graph.py        the graph
crew/nodes.py        planner, staff, worker, wave2, integrate, tester, reviewer, decide, fix, approval, report
crew/plan.py         plan limits enforced in code (2-5 subtasks, real ids, no __init__-only, one test subtask per package)
crew/contract_check.py runs the contract's >>> examples in the sandbox; arbitrates tests vs code
crew/bench.py         benchmark: N runs per task per config, pass rate, rounds, time, failure classes -> bench/results.csv
crew/triage.py       reads pytest output, decides code owner vs test owner
crew/export.py       everything written to output/<run>/ (project, failed_project, rounds, diff)
crew/repo.py         --repo: read an existing project safely
crew/sandbox.py      Docker sandbox (no network, nobody, limits, throwaway)
crew/llm.py          Ollama provider; crew/scripted.py = demo/test provider
crew/state.py        shared state: files, owners, rounds, results, trace
crew/run.py          CLI: stream + trace, approval, --pause-before, --show-state, --repo, --team, --check, --mermaid
Dockerfile           the team · Dockerfile.sandbox: where generated code runs
docker-compose*.yml  how to run both
CLAUDE.md, AGENTS.md rules for coding agents working ON this repo
docs/                how it works, exercises
```

## Status

Parked. What worked and what a local 8B model cannot do: [docs/LESSONS.md](docs/LESSONS.md); current state: [STATUS.md](STATUS.md).
