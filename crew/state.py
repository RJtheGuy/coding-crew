"""Shared state of the coding team.

`files` is the shared codebase (path -> content). Several workers write to it
at once, so it uses a merge reducer; `owners` remembers who wrote each file,
so feedback goes back to the right worker.
"""
import operator
from typing import Annotated, TypedDict


def merge_dicts(old: dict | None, new: dict | None) -> dict:
    return {**(old or {}), **(new or {})}


class CrewState(TypedDict, total=False):
    # input
    task: str                  # the feature request, in plain words
    out_dir: str               # where the approved project and report go
    auto_approve: bool
    base_files: dict           # --repo: the original files (for the diff); empty for a new project
    repo: str                  # --repo: the folder they were read from (never written to)

    # planning and staffing
    contract: str              # CONTRACT.md: layout, exact signatures, errors, CLI, examples
    subtasks: list[dict]       # [{id, skill, title, files, instructions}]
    team: list[dict]           # [{worker, skill, subtasks: [ids]}]
    skipped: list[str]         # subtasks dropped because their skill is OFF

    # building
    round: int
    wave: int                  # 1 = code workers, 2 = test/docs workers; 0 = nobody to run
    files: Annotated[dict, merge_dicts]          # path -> content
    owners: Annotated[dict, merge_dicts]         # path -> worker
    contributions: Annotated[list[dict], operator.add]
    llm_calls: Annotated[list[dict], operator.add]     # one record per worker model call: tokens, cut-off (benchmark log)
    conflicts: list[dict]

    # checking
    early_fix: dict            # worker -> failing contract examples, fixed BEFORE wave 2
    early_done: int            # the round in which the early fix already ran (at most one per round)
    contract_result: dict      # {ran, ok, tries, failed, broken, note}: CONTRACT.md >>> examples run on the code
    test_result: dict          # {passed, exit_code, summary, output}
    review: dict               # {approved, issues: [{path, issue, worker}]}
    feedback: dict             # worker -> what to fix next round
    rounds_log: Annotated[list[dict], operator.add]   # one line per round for the report

    # outcome
    status: str                # building | approved | rejected | failed
    exported_to: str | None
    failed_export: str | None  # failed runs: where the last state was written, for inspection
    report_path: str

    trace: Annotated[list[dict], operator.add]
