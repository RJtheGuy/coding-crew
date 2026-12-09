# v1 benchmark (commit 6571f86): INVALID for comparing configs

All 20 runs (baseline vs repeat_penalty, textstats + csv_cleaner) scored 0/20 because of a harness bug, not the model:
the plan never assigned `<pkg>/__init__.py` to any subtask, so no run had one and every run failed the contract's
first example (`from textstats import ...`). Fixed by `cover_contract_files` (crew/plan.py). The call logs (tokens,
cut-offs) in calls-v1-missing-init.csv are still valid. Do not mix these rows into a config comparison.
