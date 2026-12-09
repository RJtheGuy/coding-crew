# CLAUDE.md – rules for coding agents working on this repo

## What this is
A LangGraph coding team: planner (writes CONTRACT.md + 2-5 subtasks) → you approve the contract →
staff → wave 1 code workers (parallel) → contract_check (code runs the contract's examples) → wave 2 test/docs workers (see the real code) →
Docker-sandboxed tests → reviewer → fix loop (routed by failure type) → human approval.

## Commands
- Tests: `python -m pytest -q` (must pass before any commit)
- Demo without a model: `CREW_LLM=scripted python -m crew.run --task examples/tasks/textstats.md --yes`
- In Docker: `docker compose run --rm crew --check`
- Graph drawing: `python -m crew.run --mermaid` (after changing wiring)
- Benchmark: `python -m crew.bench --tasks textstats,csv_cleaner --runs 5 --config baseline` (`--report` compares configs)
- Step-through: `--pause-before tester fix --show-state`; existing project: `--repo PATH`
- Look at a bad run in `output/<run>/rounds/r<N>/` (files, full `pytest_output.txt`, worker prompts/answers, `result.md`)

## Non-negotiable rules
1. Generated code runs ONLY in the Docker sandbox (`crew/sandbox.py`): no
   network, user 65534, memory/CPU/pids/time limits, files copied in, container
   removed. Never mount host folders into the sandbox. Never weaken these
   limits without the owner's approval.
2. `LocalSandbox` is for this repo's tests only; it must stay opt-in.
3. Workers may write only their assigned or owned files; paths pass `safe_path`.
4. Nothing leaves the sandbox (export) without `approval` (interrupt) or `--yes`.
   The only exceptions are debug dumps inside the run folder: `rounds/` and `failed_project/`.
   They are for inspection, labelled unapproved, and never executed on the host.
   `--repo` runs never write into the repo: result + `changes.diff` go to `output/<run>/`.
5. Every node is wrapped with `traced()`; every loop has a limit (`max_rounds`).
6. A sandbox failure is not the workers' fault: it ends the run, it does not
   start a fix round.
7. Default model stays `qwen3:8b` (shared GPU with Taaluma and Nuru).
8. CONTRACT.md goes to every worker and the reviewer, and is exported with the project.
   Test writers may change a test only if it contradicts CONTRACT.md or the error is in the test itself.
9. The contract's `>>>` examples are executable ground truth (`crew/contract_check.py`, code, no model, run in the
   sandbox). Failing example -> code owner; code passes them all -> a disagreeing test gets the feedback first.
   A failing example is also fixed before wave 2 starts (`early_fix`, once per round). Tests green but an example failing is NOT approved. Contract approval (`contract_review`) is skipped only by `--yes`.
10. `num_ctx` stays 8192 (changing it reloads the model and disturbs Taaluma/Nuru on the shared GPU).
    `num_predict` and `repeat_penalty` (default 1.1) per role are in `team.yaml`. A coder model is an option (commented out), never the default.
11. Fix routing lives in `crew/triage.py`; plan limits (2-5 subtasks, real ids, no `__init__`-only
   subtask, one test subtask per package) are enforced in `crew/plan.py`, not only in the prompt.

## Benchmark rules
- `examples/contracts/<task>.md` are HUMAN-APPROVED contracts: the owner approves their wording and examples.
  Never edit one without the owner's approval; re-verify any change by running its examples against a reference
  implementation in the sandbox. Change configs only in `bench/configs.yaml`, never `num_ctx` (rule 10).
- Do not mix benchmark rows from different contracts or models in one comparison (`contract` / `git` columns say which).

## Adding a role
1. `skills/<name>.md` with frontmatter (name, kind: worker, description) and instructions.
2. `team.yaml`: `<name>: {enabled: true, max_workers: N}`; add `wave: 2` if it needs the finished code (tests, docs).
3. If the scripted demo should use it, extend `crew/scripted.py`.
4. Test: staffing with the role ON and OFF.

## Do not
- Commit `output/`, secrets, or `.env`.
- Mount the Docker socket into the SANDBOX (only the crew container has it).
- Mount a host folder into the SANDBOX. (`--repo` in Docker: mount the project read-only into the CREW container.)
