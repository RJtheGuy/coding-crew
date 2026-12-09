"""The team's steps. Each function is one node of the graph (see graph.py).

planner   model   writes CONTRACT.md first, then splits the task into 2-5 subtasks (checked in code)
contract_check code     runs the contract's >>> examples in the sandbox after the code wave: ground truth
early_fix code    examples fail -> the code owners fix the code before wave 2 starts (once per round; limits.early_contract_fix)
contract_review person  interrupt(): you approve / edit / reject CONTRACT.md + plan before any worker starts (--yes skips)
staff     code    builds the team: 1..N workers per skill, by workload and limits; sorts them into waves
worker    model   one per team member, in PARALLEL (Send); writes only its files
wave2     code    starts wave 2 (test + docs workers) after the code is merged, so they see the real code
integrate code    merges everyone's files, reports conflicts
tester    code    runs the tests in the Docker sandbox; saves the round to output/<run>/rounds/r<N>/
reviewer  code + model   rule checks (eval, secrets...) then a model review against the contract
decide    code    approve -> approval | fix -> the right owners (see triage.py) | give up
approval  person  interrupt(): you approve before anything leaves the sandbox
report    code    writes CREW_REPORT.md; a failed run also writes failed_project/
"""
import ast
import re
from collections import Counter, defaultdict
from pathlib import Path

from langgraph.types import Command, Send, interrupt
from pydantic import BaseModel, Field

from crew.contract_check import arbitrate, contract_issues, run_checks
from crew.export import (dump_round_files, dump_worker, round_dir, unified_diff, with_pytest_ini, write_file,
                         write_tree)
from crew.files import parse_files, safe_path, snapshot
from crew.plan import MAX_SUBTASKS, cover_contract_files, normalize_plan
from crew.repo import tree_summary
from crew.skills import max_workers, skill_wave
from crew.tracing import format_trace
from crew.triage import Issue, classify, is_test_path, route

FORMAT = """Answer ONLY with files, each in this exact form (no other text):

### path/relative/to/project.py
```python
<the whole file>
```
If you have nothing to change, answer exactly: NO CHANGES"""

CONTRACT_FORMAT = """Write CONTRACT.md in Markdown. It is the ONLY thing all developers share, so be exact.
Sections, in this order:
## Package layout   a flat list, one line per file: its FULL relative path in backticks (e.g. `csvclean/core.py`)
                    and what it contains. No tree drawings. A package needs its `pkg/__init__.py` line.
## Public API       every public function/class: exact signature with type hints, return type, the errors it
                    raises and when (exact exception class)
## CLI              the exact command line, arguments, files written, exit codes
## Examples         exactly 2 examples as DOCTESTS in a ```python block: `>>>` lines that import from the package
                    by name and call the public API, each followed by the exact expected output. They are run
                    as executable checks against the code, so they must be correct and use only names from
                    "Public API". Each example must be SELF-CONTAINED: if a function reads a file, the example
                    first creates it (tempfile / pathlib in `>>>` lines); never use files, variables or objects that
                    are not created in the example itself. Example:
                    >>> from pkg.mod import add
                    >>> add(1, 2)
                    3
Use the exact names and paths the code and the tests must use. No text outside the document."""

FAILED_README = """THIS IS A FAILED RUN: NOT APPROVED.

These files are the last state of a run that did not pass its tests (or ended on a sandbox error).
They are here only so you can read and debug them. They were never exported with approval and the
crew never runs them on this machine (generated code runs only in the Docker sandbox).
See ../rounds/r<N>/ for each round (files, full pytest output, worker prompts and answers) and
../CREW_REPORT.md for the summary.
"""

MIN_CONTRACT = 200          # characters; shorter than this is not a contract
MAX_CONTRACT = 5000         # a small model has a small context: keep the contract short enough to share
MAX_TEST_OUTPUT = 60000


class SubtaskOut(BaseModel):
    id: str = Field(description="meaningful slug naming the responsibility, e.g. csv_io (never subtask-1)")
    skill: str = Field(description="one of the available skills")
    title: str
    files: list[str] = Field(description="exact relative paths this subtask creates or changes, as in CONTRACT.md")
    instructions: str


class PlanOut(BaseModel):
    subtasks: list[SubtaskOut]


class IssueOut(BaseModel):
    path: str = ""
    issue: str


class ReviewOut(BaseModel):
    approved: bool
    issues: list[IssueOut] = []


RULE_CHECKS = [
    (r"\beval\(", "uses eval()"),
    (r"\bexec\(", "uses exec()"),
    (r"os\.system\(", "uses os.system()"),
    (r"shell\s*=\s*True", "subprocess with shell=True"),
    (r"(?i)(api[_-]?key|password|secret|token)\s*=\s*['\"][^'\"]{6,}['\"]", "hard-coded secret"),
]


def paths_missing_from_contract(subtasks: list[dict], contract: str) -> list[str]:
    """Planned files whose full path does not appear in the contract (the plan and the contract disagree)."""
    return [f for s in subtasks for f in s["files"]
            if not re.search(rf"(?<![\w/.-]){re.escape(f)}(?![\w])", contract)]


def call_record(job: dict, meta: dict, system: str, prompt: str, answer: str, broken: dict) -> dict:
    """What one worker model call cost, for the benchmark: tokens (Ollama's real counts; chars/4 if unknown), cut-off."""
    chars_in, chars_out = len(system) + len(prompt), len(answer)
    pt, at = meta.get("prompt_tokens"), meta.get("answer_tokens")
    return {"worker": job["worker"], "skill": job["skill"], "round": job["round"], "wave": job["wave"],
            "fix": bool(job["feedback"]), "retry": bool(meta.get("retry")),
            "prompt_chars": chars_in, "answer_chars": chars_out,
            "prompt_tokens": pt if pt is not None else chars_in // 4,
            "answer_tokens": at if at is not None else chars_out // 4, "tokens_estimated": pt is None,
            "num_predict": meta.get("num_predict"), "truncated": bool(meta.get("truncated")),
            "invalid_files": len(broken)}


def broken_python(files: dict[str, str]) -> dict[str, str]:
    """{path: error} for .py files that do not parse (typically cut off or looping output)."""
    bad = {}
    for path, content in files.items():
        if path.endswith(".py"):
            try:
                ast.parse(content)
            except (SyntaxError, ValueError) as e:
                bad[path] = f"{type(e).__name__}: {getattr(e, 'msg', e)} (line {getattr(e, 'lineno', '?')})"
    return bad


def clean_contract(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    m = re.fullmatch(r"```(?:markdown|md)?\s*\n(.*)\n```", text, re.S)     # the model fenced the whole document
    text = (m.group(1) if m else text).strip()
    return text[:MAX_CONTRACT]


def make_nodes(cfg: dict, provider, skills: dict, workers: dict, sandbox, rules: str):
    limits = cfg.get("limits", {})
    max_rounds = int(limits.get("max_rounds", 3))
    test_cmd = cfg.get("sandbox", {}).get("test_cmd", ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"])

    # ------------------------------------------------------------ planner --
    def planner(state):
        menu = "\n".join(f"- {n}: {s.description}" for n, s in workers.items())
        base = state.get("base_files") or {}
        existing = (f"\n\nEXISTING PROJECT (you extend it; keep its public names; subtask files may be existing "
                    f"files to change or new files):\n{tree_summary(base)}\n") if base else ""
        system = skills["planner"].prompt + "\n\n" + rules

        # 1. contract first: every worker and the reviewer build on it.
        #    A contract given in the input (--contract, the benchmark) is a human-approved one: the planner keeps it.
        contract = (state.get("contract") or "").strip()
        given = bool(contract)
        for attempt in range(0 if given else 2):
            raw = provider.text("planner", system + "\n\n" + CONTRACT_FORMAT,
                                f"Task:\n{state['task']}{existing}\n\nWrite CONTRACT.md now.",
                                meta={"kind": "contract", "attempt": attempt})
            contract = clean_contract(raw)
            if len(contract) >= MIN_CONTRACT:
                break
        if not contract:
            raise ValueError("the planner wrote no CONTRACT.md")        # RetryPolicy tries the node once more
        weak = len(contract) < MIN_CONTRACT and not given

        # 2. the plan, built on the contract; repaired in code (see plan.py)
        subtasks, notes, hint = [], [], ""
        for attempt in range(2):
            plan = provider.json(
                "planner", PlanOut, system,
                f"Task:\n{state['task']}{existing}\n\nCONTRACT.md:\n{contract}\n\nAvailable skills:\n{menu}\n\n"
                f"Split the work into 2-{MAX_SUBTASKS} subtasks. Each has one skill from the list, a meaningful id, "
                "the exact files it creates (paths exactly as in CONTRACT.md) and clear instructions. No two "
                "subtasks share a file. Never make a subtask that only creates __init__.py: put it in the "
                "subtask of its package. At most ONE test subtask per package. Tests go in tests/." + hint,
                meta={"kind": "plan", "attempt": attempt})
            subtasks, notes = normalize_plan([s.model_dump() for s in plan.subtasks])
            missing = paths_missing_from_contract(subtasks, contract)
            if len(subtasks) >= 2 and not missing:
                break
            hint = ("\n\nYOUR LAST PLAN WAS REJECTED: " + (f"these files are not in CONTRACT.md: {missing}. "
                    "Use exactly the paths of its Package layout. " if missing else "")
                    + (f"It had {len(subtasks)} subtask(s); make 2-{MAX_SUBTASKS}." if len(subtasks) < 2 else ""))
        if missing:
            notes.append(f"files not in the contract: {missing}")
        subtasks, covered = cover_contract_files(subtasks, contract)      # the other direction: contract -> plan
        notes += covered
        return {"contract": contract, "subtasks": subtasks, "round": 1, "status": "building",
                "note": f"contract {len(contract)} chars{' (given, human-approved)' if given else ''}{' (WEAK)' if weak else ''}; "
                        f"{len(subtasks)} subtasks: "
                        + ", ".join(f"{s['id']}({s['skill']})" for s in subtasks)
                        + (f"; fixed: {'; '.join(notes)}" if notes else "")}

    # ---------------------------------------------------- contract review --
    def contract_review(state) -> Command:
        """You approve, edit (the file on disk) or reject the contract + plan before any worker starts."""
        if state.get("auto_approve"):
            return Command(goto="staff", update={"note": "contract auto-approved (--yes)"})
        path = Path(state["out_dir"]) / "CONTRACT.md"
        if not path.exists():           # write the draft once: a resume re-runs this node and must keep your edits
            write_file(path.parent, "CONTRACT.md", state["contract"] + "\n")
        answer = interrupt({"kind": "contract", "path": str(path), "contract": path.read_text(encoding="utf-8"),
                            "subtasks": state["subtasks"], "options": ["approve", "reject"],
                            "question": "Approve CONTRACT.md and the plan? (edit the file first if you want changes)"})
        if str(answer).strip().lower().startswith("r"):
            return Command(goto="report", update={"status": "rejected",
                                                  "note": "contract rejected: no worker started"})
        edited = path.read_text(encoding="utf-8").strip()
        changed = edited != state["contract"].strip()
        return Command(goto="staff", update={"contract": edited,
                                             "note": "contract approved" + (" (edited by you)" if changed else "")})

    # -------------------------------------------------------------- staff --
    def staff(state):
        by_skill, skipped = defaultdict(list), []
        for s in state["subtasks"]:
            if s["skill"] in workers:
                by_skill[s["skill"]].append(s)
            else:
                skipped.append(s["id"])          # skill OFF or unknown
        team = []
        for skill, subs in by_skill.items():
            n = min(len(subs), max_workers(cfg, skill))          # amplify: more work -> more workers
            for i in range(n):
                team.append({"worker": f"{skill}#{i + 1}", "skill": skill, "wave": skill_wave(cfg, skill),
                             "subtasks": [s["id"] for s in subs[i::n]]})
        shape = ", ".join(f"{k} ×{v}" for k, v in Counter(m["skill"] for m in team).items())
        wave = first_wave({"team": team, "round": 1})
        return {"team": team, "skipped": skipped, "wave": wave,
                "note": f"team: {shape}" + (f"; skipped {skipped} (skill off)" if skipped else "")}

    # --------------------------------------------------------------- waves --
    def pending(state, wave):
        """Members of this wave who work now: everybody in the build round, only those with feedback after."""
        fb = state.get("feedback") if state.get("round", 1) > 1 else None
        return [m for m in state.get("team", []) if m["wave"] == wave and (fb is None or m["worker"] in fb)]

    def first_wave(state):
        return 1 if pending(state, 1) else (2 if pending(state, 2) else 0)

    def _job(state, member, feedback=""):
        subs = [s for s in state["subtasks"] if s["id"] in member["subtasks"]]
        owned = [p for p, w in (state.get("owners") or {}).items() if w == member["worker"]]
        return {**member, "task": state["task"], "round": state["round"], "subtask_details": subs,
                "owned": owned, "files_now": state.get("files") or {}, "feedback": feedback,
                "owners_now": state.get("owners") or {}, "contract": state.get("contract", ""),
                "out_dir": state.get("out_dir", "")}

    def fan_out(state):
        """The workers of the current wave (build round: all; fix round: only those with feedback)."""
        members = pending(state, state.get("wave", 1))
        if not members:
            return "tester"
        fb = state.get("feedback") or {}
        return [Send("worker", _job(state, m, fb.get(m["worker"], "") if state["round"] > 1 else "")) for m in members]

    def after_integrate(state):
        return "contract_check" if state.get("wave") == 1 else "tester"     # code just changed: check the contract

    def after_check(state):
        cr = state.get("contract_result") or {}
        if (limits.get("early_contract_fix", True) and cr.get("ran") and cr.get("failed")
                and state.get("early_done") != state["round"]):          # at most ONE early fix per round
            return "early_fix"
        return "wave2" if pending(state, 2) else "tester"

    def early_fix(state):
        """The code wave fails the contract's examples: the code owners fix it NOW, with the failing examples in
        their prompt, before the test writers start (tests written against wrong code only add noise)."""
        cr = state["contract_result"]
        owners = {**planned_owners(state), **(state.get("owners") or {})}
        fb, _ = route(contract_issues(cr, state.get("files") or {}), owners, state["team"])
        wave1 = {m["worker"] for m in state["team"] if m["wave"] == 1}
        fb = {w: t for w, t in fb.items() if w in wave1}
        return {"early_fix": fb, "early_done": state["round"], "wave": 1,
                "note": f"{len(cr['failed'])} contract example(s) fail: {sorted(fb)} fix the code BEFORE wave 2"}

    def fan_out_early(state):
        fb = state.get("early_fix") or {}
        members = [m for m in state["team"] if m["worker"] in fb]
        if not members:
            return "wave2" if pending(state, 2) else "tester"
        return [Send("worker", _job(state, m, fb[m["worker"]])) for m in members]

    def contract_check(state):
        """The contract's examples as executable checks, run in the sandbox against the code wave (no model)."""
        try:
            result, examples, raw = run_checks(state.get("contract", ""), state.get("files") or {}, sandbox)
        except Exception as e:      # sandbox down: the tester will report it as the infra error it is
            result = {"ran": False, "ok": None, "tries": 0, "failed": [], "broken": [],
                      "note": f"contract check could not run: {e}"}
            examples = raw = ""
        if state.get("out_dir") and examples:
            write_file(round_dir(state["out_dir"], state["round"]), "contract_check.txt",
                       examples + chr(10) + "# ---- output ----" + chr(10) + raw)
        return {"contract_result": result, "note": result["note"]}

    def wave2(state):
        names = [m["worker"] for m in pending(state, 2)]
        return {"wave": 2, "note": f"wave 2 starts, code is merged: {names}"}

    # ------------------------------------------------------------- worker --
    def worker(job):
        skill = skills[job["skill"]]
        allowed = {f for s in job["subtask_details"] for f in s["files"]} | set(job["owned"])
        tasks = "\n".join(f"- [{s['id']}] {s['title']}: {s['instructions']} Files: {s['files']}"
                          for s in job["subtask_details"])
        files_now = job["files_now"]
        if job["wave"] == 1:
            stance = ("Other developers write the other files AT THE SAME TIME; you cannot see their code. For "
                      "everything outside your files use ONLY the names, paths and signatures in CONTRACT.md.\n\n")
            first = sorted(allowed)
        else:
            stance = ("The code is already written: see 'Current project files'. Base your work on what CONTRACT.md "
                      "specifies AND on the real code (real names, real signatures).\n\n")
            first = [p for p in sorted(files_now) if p.endswith(".py") and not is_test_path(p)]
        prompt = (f"CONTRACT.md (single source of truth for names, signatures, errors, CLI):\n{job['contract']}\n\n"
                  f"Project task:\n{job['task']}\n\nYour subtasks:\n{tasks}\n\n"
                  f"You may write ONLY these files: {sorted(allowed)}\n\n{stance}"
                  f"Current project files:\n{snapshot(files_now, first=first)}\n")
        if job["feedback"]:
            prompt += ("\nFIX ROUND. Problems found:\n" + job["feedback"] +
                       "\nFix only what is wrong in YOUR files. If the problem is not in your files, or you "
                       "have nothing to change, answer NO CHANGES.\n")
        system = skill.prompt + "\n\n" + rules + "\n\n" + FORMAT
        meta = {"worker": job["worker"], "subtasks": job["subtasks"], "wave": job["wave"],
                "round": job["round"], "fix": bool(job["feedback"])}
        answer = provider.text(job["skill"], system, prompt, meta=meta)
        files, broken, retried = parse_files(answer), {}, False
        broken = broken_python(files)
        calls = [call_record(job, meta, system, prompt, answer, broken)]
        if broken or meta.get("truncated"):
            # cut off, or a repetition loop: ask once more, shorter, instead of writing a broken file
            why = "; ".join(f"{p}: {e}" for p, e in broken.items()) or "the answer hit the token limit"
            retried = True
            retry_prompt = (prompt + f"\n\nYOUR PREVIOUS ANSWER WAS REJECTED ({why}). Answer again with complete, "
                            "valid files. Be concise: no repeated lines, no unnecessary tests or comments.")
            if job.get("out_dir"):
                dump_worker(job["out_dir"], job["round"], job["worker"] + "-rejected", system + "\n\n----\n\n" + prompt, answer)
            meta = {**meta, "retry": True}
            answer = provider.text(job["skill"], system, retry_prompt, meta=meta)
            files = parse_files(answer)
            broken = broken_python(files)
            calls.append(call_record(job, meta, system, retry_prompt, answer, broken))
        files = {p: c for p, c in files.items() if p not in broken}      # never write a file that does not parse
        if job.get("out_dir"):
            dump_worker(job["out_dir"], job["round"], job["worker"], system + "\n\n----\n\n" + prompt, answer)
        open_scope = any(not s["files"] for s in job["subtask_details"])   # planner gave no file list
        taken = {p for p, w in (job.get("owners_now") or {}).items() if w != job["worker"]}
        ok = {p: c for p, c in files.items()
              if safe_path(p) and (p in allowed or (open_scope and p not in taken))}
        refused = sorted(set(files) - set(ok))
        note = (f"{job['worker']}: wrote {sorted(ok) or 'nothing'}" + (f", refused {refused}" if refused else "")
                + (f", INVALID PYTHON dropped {sorted(broken)}" if broken else "")
                + (", retried once" if retried else "") + (", still truncated" if meta.get("truncated") else "")
                + f" (prompt {len(system) + len(prompt)} chars)")
        return {"files": ok, "owners": {p: job["worker"] for p in ok},
                "contributions": [{"worker": job["worker"], "round": job["round"], "path": p} for p in ok],
                "llm_calls": calls, "note": note}

    # ---------------------------------------------------------- integrate --
    def integrate(state):
        this_round = [c for c in state.get("contributions", []) if c["round"] == state["round"]]
        writers = defaultdict(set)
        for c in this_round:
            writers[c["path"]].add(c["worker"])
        conflicts = [{"path": p, "workers": sorted(w)} for p, w in writers.items() if len(w) > 1]
        return {"conflicts": conflicts,
                "note": f"{len(state.get('files', {}))} files in project, {len(this_round)} written this round"
                        + (f", CONFLICTS {conflicts}" if conflicts else "")}

    # ------------------------------------------------------------- tester --
    def tester(state):
        files = with_pytest_ini(state.get("files") or {})
        out_dir, rnd = state.get("out_dir"), state["round"]
        if not any(re.match(r"(.*/)?test_.*\.py$", p) for p in files):
            res = {"passed": False, "exit_code": -1, "summary": "no tests found", "output": ""}
            if out_dir:
                dump_round_files(out_dir, rnd, state.get("files") or {}, "no tests found\n")
            return {"test_result": res, "note": "no tests found"}
        try:
            run = sandbox.run(files, test_cmd)
        except Exception as e:   # Docker down, image missing...: not the workers' fault
            res = {"passed": False, "exit_code": -2, "summary": f"sandbox error: {e}", "output": str(e),
                   "where": "sandbox", "infra_error": True}
            if out_dir:
                dump_round_files(out_dir, rnd, state.get("files") or {}, f"SANDBOX ERROR: {e}\n")
            return {"test_result": res, "note": f"SANDBOX ERROR: {e}"}
        if out_dir:
            dump_round_files(out_dir, rnd, state.get("files") or {}, run["output"])   # the FULL output
        lines = [ln for ln in run["output"].splitlines() if ln.strip()]
        summary = lines[-1] if lines else f"exit {run['exit_code']}"
        # No pytest summary line = the sandbox itself failed, not the code. Don't blame the workers.
        infra = run["exit_code"] != 0 and not re.search(r"\d+ (passed|failed|errors?)\b|no tests ran", run["output"])
        res = {"passed": run["exit_code"] == 0, "exit_code": run["exit_code"], "summary": summary,
               "output": run["output"][-MAX_TEST_OUTPUT:], "where": run["where"], "infra_error": infra}
        return {"test_result": res, "note": f"[{run['where']}] {summary}"}

    # ----------------------------------------------------------- reviewer --
    def reviewer(state):
        files, owners = state.get("files") or {}, state.get("owners") or {}
        issues = []
        for path, content in files.items():
            if path.endswith(".py"):
                for pattern, what in RULE_CHECKS:
                    if re.search(pattern, content):
                        issues.append({"path": path, "issue": what, "worker": owners.get(path, "")})
        if not state["test_result"]["passed"]:
            return {"review": {"approved": False, "issues": issues, "skipped_model_review": True},
                    "note": f"tests failing; {len(issues)} rule issues; model review skipped"}
        if not issues and "reviewer" in skills:
            prompt = (f"Task:\n{state['task']}\n\nCONTRACT.md:\n{state.get('contract', '')}\n\n"
                      f"Tests: {state['test_result']['summary']}\n\nCode:\n{snapshot(files)}\n\n"
                      "Approve, or list concrete issues (path + issue). The code must follow CONTRACT.md.")
            r = provider.json("reviewer", ReviewOut, skills["reviewer"].prompt + "\n\n" + rules, prompt)
            issues = [{"path": i.path, "issue": i.issue, "worker": owners.get(i.path, "")} for i in r.issues]
            approved = r.approved and not issues
        else:
            approved = not issues
        return {"review": {"approved": approved, "issues": issues},
                "note": "approved" if approved else f"{len(issues)} issues"}

    # ------------------------------------------------------------- decide --
    def planned_owners(state) -> dict[str, str]:
        """file -> worker, from the plan (files that were planned but never written still have an owner)."""
        by_sub = {sid: m["worker"] for m in state["team"] for sid in m["subtasks"]}
        return {f: by_sub[s["id"]] for s in state["subtasks"] if s["id"] in by_sub for f in s["files"]}

    def failing_now(state) -> list[Issue]:
        """Failing contract examples first (ground truth), then the test failures, arbitrated by the contract."""
        tr, cr = state["test_result"], state.get("contract_result") or {}
        issues = []
        if not tr["passed"]:
            issues = classify(tr["output"], state.get("files") or {}, state.get("contract", ""))
            # output we cannot read (timeout, crash): ask the code owners
            issues = issues or [Issue("code", "pytest", tr["output"][-1500:], "could not read the failures")]
        issues = arbitrate(issues, cr)
        return contract_issues(cr, state.get("files") or {}) + issues

    def feedback_for(state, issues) -> tuple[dict, list[str]]:
        owners = {**planned_owners(state), **(state.get("owners") or {})}
        tr, team = state["test_result"], state["team"]
        rnd, history = state["round"], state.get("rounds_log", [])
        wrote = any(c["round"] == rnd for c in state.get("contributions", []))
        now = sorted(i.title for i in issues)
        same = bool(now) and bool(history) and history[-1].get("failing") == now
        stalled = rnd > 1 and (not wrote or same)     # the last fix changed nothing, or fixed nothing
        fb, log = {}, []
        if issues:
            fb, log = route(issues, owners, team, stalled, tr["summary"])
        if stalled:
            log.append("stalled: the last fix round " + ("changed nothing" if not wrote else "fixed nothing (same tests fail)")
                       + ", so both sides are asked")
        for i in state["review"].get("issues", []):
            w = i["worker"] or next((m["worker"] for m in team if m["wave"] == 1), team[0]["worker"])
            fb[w] = fb.get(w, "") + f"\n- Review: {i['path']}: {i['issue']}\n"
        return fb, log

    def decide(state) -> Command:
        tr, rnd = state["test_result"], state["round"]
        fb, log = {}, []
        issues = failing_now(state)
        cr = state.get("contract_result") or {}
        contract_bad = bool(cr.get("ran") and cr.get("failed"))      # the code contradicts a contract example
        if tr["passed"] and state["review"]["approved"] and not contract_bad:
            goto, update, why = "approval", {}, "all green -> approval"
        elif tr.get("infra_error"):
            goto, update = "report", {"status": "failed"}
            why = "sandbox error (not the code) -> report; run: python -m crew.run --check"
        elif rnd >= max_rounds:
            goto, update, why = "report", {"status": "failed"}, f"still failing after {max_rounds} rounds -> report"
        else:
            fb, log = feedback_for(state, issues)
            goto, update = "fix", {"feedback": fb, "round": rnd + 1}
            why = f"round {rnd + 1}: fixes for {sorted(fb)}"
        if state.get("out_dir"):
            _dump_result(state, why, fb, log)
        update.update({"note": why, "rounds_log": [{"round": rnd, "tests": tr["summary"], "passed": tr["passed"],
                                                    "review_issues": len(state["review"].get("issues", [])),
                                                    "failing": sorted(i.title for i in issues), "contract": cr.get("note", "-"),
                                                    "sent_to": sorted(fb)}]})
        return Command(goto=goto, update=update)

    def _dump_result(state, why, fb, log):
        rnd, tr, rv = state["round"], state["test_result"], state["review"]
        wrote = [f"- {c['path']} ({c['worker']})" for c in state.get("contributions", []) if c["round"] == rnd]
        parts = [f"# Round {rnd}\n\n**Tests:** {tr['summary']} ({tr.get('where', '')})  \n"
                 f"**Contract examples:** {(state.get('contract_result') or {}).get('note', '-')}  \n**Decision:** {why}\n",
                 "## Written this round\n\n" + ("\n".join(wrote) or "- nothing"),
                 "## Review issues\n\n" + ("\n".join(f"- {i['path']}: {i['issue']}" for i in rv.get("issues", []))
                                           or "- none"),
                 "## Routing\n\n" + ("\n".join(f"- {x}" for x in log) or "- (no fix round)")]
        for w, text in sorted(fb.items()):
            parts.append(f"## Feedback for {w}\n\n```\n{text}\n```")
        write_file(round_dir(state["out_dir"], rnd), "result.md", "\n\n".join(parts) + "\n")

    def fix(state):
        return {"wave": first_wave(state), "note": f"sending feedback to {len(state['feedback'])} worker(s)"}

    # ----------------------------------------------------------- approval --
    def approval(state):
        n = len(state["files"])
        if state.get("auto_approve"):
            answer = "yes"
        else:
            answer = interrupt({"kind": "export", "question": f"Export {n} files? Tests: {state['test_result']['summary']}",
                                "options": ["yes", "no"]})
        if str(answer).strip().lower().startswith("y"):
            dest = Path(state["out_dir"]) / "project"
            write_tree(dest, with_pytest_ini(state["files"]), state.get("contract", ""))
            if state.get("repo"):       # an existing project: the result goes to output/, never in place
                write_file(Path(state["out_dir"]), "changes.diff",
                           unified_diff(state.get("base_files") or {}, with_pytest_ini(state["files"])))
            return {"status": "approved", "exported_to": str(dest), "note": f"exported to {dest}"}
        return {"status": "rejected", "exported_to": None, "note": "not approved, nothing exported"}

    # ------------------------------------------------------------- report --
    def report(state):
        tr, rv = state.get("test_result", {}), state.get("review", {})
        out = Path(state["out_dir"])
        failed_export = None
        if state.get("status") == "failed":      # keep the last state for inspection (not approved, not run here)
            failed_export = out / "failed_project"
            write_tree(failed_export, state.get("files") or {}, state.get("contract", ""))
            write_file(failed_export, "README.txt", FAILED_README)
            if state.get("repo"):
                write_file(out, "changes.diff", unified_diff(state.get("base_files") or {}, state.get("files") or {}))
        team = "\n".join(f"| {m['worker']} | wave {m['wave']} | {', '.join(m['subtasks'])} |"
                         for m in state.get("team", []))
        subs = "\n".join(f"| {s['id']} | {s['skill']} | {s['title']} | {', '.join(s['files'])} |"
                         for s in state.get("subtasks", []))
        rounds = "\n".join(f"| r{r['round']} | {r['tests']} | {r.get('contract', '-')} | {r['review_issues']} | {', '.join(r['sent_to']) or '-'} |"
                           for r in state.get("rounds_log", []))
        issues = "\n".join(f"- {i['path']}: {i['issue']} ({i['worker']})" for i in rv.get("issues", [])) or "- none"
        text = (f"# Crew report\n\n**Task:** {state['task']}\n\n**Status:** {state.get('status')}  \n"
                f"**Rounds:** {state.get('round')}  \n**Tests:** {tr.get('summary')} ({tr.get('where', '')})  \n"
                f"**Exported to:** {state.get('exported_to') or '-'}  \n"
                f"**Failed project (unapproved, for inspection):** {failed_export or '-'}  \n"
                f"**Per-round details:** {out / 'rounds'}\n\n"
                f"## Contract\n\n{state.get('contract') or '(none)'}\n\n"
                f"## Subtasks\n\n| Id | Skill | Title | Files |\n| --- | --- | --- | --- |\n{subs}\n\n"
                f"## Team\n\n| Worker | Wave | Subtasks |\n| --- | --- | --- |\n{team}\n\n"
                f"## Rounds\n\n| Round | Tests | Contract examples | Review issues | Feedback sent to |\n| --- | --- | --- | --- | --- |\n{rounds}\n\n"
                f"Skipped (skill off): {state.get('skipped') or 'none'}  \nConflicts: {state.get('conflicts') or 'none'}\n\n"
                f"## Review issues\n\n{issues}\n\n## Trace\n\n```\n{format_trace(state.get('trace', []))}\n```\n")
        path = out / "CREW_REPORT.md"
        write_file(out, "CREW_REPORT.md", text)
        return {"report_path": str(path), "failed_export": str(failed_export) if failed_export else None,
                "note": f"wrote {path.name}" + (f" and {failed_export.name}/" if failed_export else "")}

    return dict(planner=planner, contract_review=contract_review, staff=staff, fan_out=fan_out, after_integrate=after_integrate, after_check=after_check,
                contract_check=contract_check, early_fix=early_fix, fan_out_early=fan_out_early, wave2=wave2,
                worker=worker, integrate=integrate, tester=tester, reviewer=reviewer, decide=decide,
                fix=fix, approval=approval, report=report)
