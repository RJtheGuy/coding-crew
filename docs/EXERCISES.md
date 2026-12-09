# Exercises

1. Run the scripted demo and explain every trace line, especially why the
   test and docs writers start only after both code workers, and why only
   `python_dev#1` gets the fix round (open `output/<run>/rounds/r1/result.md`).
2. Set `python_dev: max_workers: 1`. Same demo: how does the team change?
3. Turn `docs_writer` off. What is skipped, and where is that reported?
4. Set `max_rounds: 1`. What status do you get, and is anything exported?
5. Answer `no` at the approval question. Check `output/`.
6. Run `--check`, then stop Docker Desktop and run it again. Then start a
   run: why does a sandbox error end the run instead of starting a fix round?
7. Add a role: `skills/sql_dev.md` + one line in `team.yaml`. Give the crew a
   task that needs SQL and watch the planner use it.
8. Real model: `examples/tasks/csv_cleaner.md` with `qwen3:8b`. How many
   rounds? Read `CREW_REPORT.md` and judge the code yourself.
9. Try `max_parallel: 1` vs `2`: total time with one GPU.
10. Security: write a task asking for code that downloads a file in its
    tests. What happens in the sandbox, and why is that what you want?
11. Run with `--pause-before tester fix --show-state`. At each stop, what is in
    `files`, who owns what, and what changed between the two stops?
12. In the scripted demo, change a test so it raises a `NameError`. Who gets
    the fix round now, and why not the code owner? (`crew/triage.py`)
13. Edit `skills/planner.md` to allow 8 subtasks. Does the plan still have at
    most 5? Find where that is enforced (`crew/plan.py`).
14. Make a copy of a small project, run `--repo` on it, and read `changes.diff`.
    Check that your copy is unchanged.
15. Run the scripted demo without `--yes`, edit `output/<run>/CONTRACT.md` at the prompt (change an example), and
    watch which side gets the feedback in `rounds/r1/result.md`.
16. Why is a wrong contract example worse than a wrong test? (`crew/contract_check.py`)
17. Run the benchmark for `textstats` with the scripted provider (`CREW_LLM=scripted`). Why does every run need 2 rounds?
    (Look at `contract_examples` in `bench/results.csv` and at `rounds/r1/contract_check.txt`.)
18. Add a config to `bench/configs.yaml` (e.g. `max_parallel: 1`) and compare it to `baseline` with `--report`.
