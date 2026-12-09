"""Benchmark: run tasks N times under a named config and compare configs.

    python -m crew.bench --tasks textstats,csv_cleaner --runs 5 --config baseline
    python -m crew.bench --tasks textstats,csv_cleaner --runs 5 --config repeat_penalty
    python -m crew.bench --report                       # compare everything in bench/results.csv
    python -m crew.bench --report --config baseline,repeat_penalty --tasks csv_cleaner

Every run uses --yes (nothing is asked). If examples/contracts/<task>.md exists it IS the contract (a human-approved
one: the planner only plans the subtasks); otherwise the planner writes its own (`--model-contract` forces that).
Generated code still runs only in the Docker sandbox. Results: one row per run appended to bench/results.csv,
per-run folders (files, pytest output, worker prompts) under bench/runs/. Configs live in bench/configs.yaml as
overrides on team.yaml.

Failure classes (the most common one is reported per task):
  cut-off file      a worker's file was dropped as invalid Python / hit the token limit in the final round
  contract example  the code fails an executable example of the (approved) contract
  test bug          the failing tests are broken themselves (errors in the test file, no tests) or contradict the
                    passing contract examples
  code bug          the code fails assertions of otherwise sound tests
  sandbox error     Docker problem, not the code
  other             e.g. tests pass but the review did not approve
"""
import argparse
import csv
import subprocess
import time
import uuid
from collections import Counter
from datetime import datetime
from pathlib import Path

import yaml

from crew.contract_check import arbitrate
from crew.graph import ROOT, build_graph
from crew.triage import classify

FIELDS = ["timestamp", "git", "config", "task", "run", "status", "passed", "rounds", "seconds", "failure",
          "contract", "tests", "contract_examples", "settings", "out_dir"]
CLASSES = ["cut-off file", "contract example", "test bug", "code bug", "sandbox error", "other"]
BENCH = ROOT / "bench"


def load_configs(path: Path = BENCH / "configs.yaml") -> dict[str, dict]:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in (over or {}).items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def last_round_trace(trace: list[dict]) -> list[dict]:
    """The trace entries of the final round (everything after the last `fix`)."""
    cut = max((i for i, t in enumerate(trace) if t["agent"] == "fix"), default=-1)
    return trace[cut + 1:]


def failure_class(state: dict) -> str:
    """Why a run did not pass ('' when it passed). Priority: cut-off > contract example > test bug / code bug."""
    if state.get("status") == "approved":
        return ""
    tr = state.get("test_result") or {}
    if tr.get("infra_error"):
        return "sandbox error"
    for t in last_round_trace(state.get("trace", [])):
        if t["agent"] == "worker" and ("INVALID PYTHON" in t.get("note", "") or "still truncated" in t.get("note", "")):
            return "cut-off file"
    cr = state.get("contract_result") or {}
    if cr.get("ran") and cr.get("failed"):
        return "contract example"
    if tr.get("summary") == "no tests found":
        return "test bug"
    issues = arbitrate(classify(tr.get("output", ""), state.get("files") or {}, state.get("contract", "")), cr)
    if not issues:
        return "other"
    tests = sum(i.kind == "test" for i in issues)
    return "test bug" if tests > len(issues) - tests else "code bug"


def git_short() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                              timeout=5).stdout.strip()
    except Exception:
        return ""


def run_one(task: str, n: int, config_name: str, cfg: dict, contract: str | None, out_dir: Path,
            provider=None, sandbox=None) -> dict:
    task_text = (ROOT / "examples" / "tasks" / f"{task}.md").read_text(encoding="utf-8")
    inputs = {"task": task_text, "out_dir": str(out_dir), "auto_approve": True}
    if contract:
        inputs["contract"] = contract
    config = {"configurable": {"thread_id": str(uuid.uuid4())},
              "max_concurrency": int(cfg.get("limits", {}).get("max_parallel", 2)), "recursion_limit": 100}
    start = time.perf_counter()
    try:
        app = build_graph(cfg, [], provider=provider, sandbox=sandbox)
        app.invoke(inputs, config)
        state = app.get_state(config).values
        failure = failure_class(state)
        status = state.get("status", "?")
    except Exception as e:      # a crash is a result too: record it, go on with the next run
        state, status, failure = {}, "crashed", f"other ({type(e).__name__}: {str(e)[:80]})"
    seconds = round(time.perf_counter() - start, 1)
    cr = state.get("contract_result") or {}
    skills = cfg.get("skills", {})
    settings = ";".join(f"{k}={skills.get('python_dev', {}).get(k)}" for k in ("num_predict", "repeat_penalty"))
    return {"timestamp": datetime.now().isoformat(timespec="seconds"), "git": git_short(), "config": config_name,
            "task": task, "run": n, "status": status, "passed": int(status == "approved"),
            "rounds": state.get("round", ""), "seconds": seconds, "failure": failure,
            "contract": "human" if contract else "model",
            "tests": (state.get("test_result") or {}).get("summary", ""), "contract_examples": cr.get("note", ""),
            "settings": settings, "out_dir": str(out_dir)}


def append_rows(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with open(path, "a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        if new:
            w.writeheader()
        w.writerows(rows)


def read_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def summarize(rows: list[dict]) -> list[dict]:
    """One summary per (task, config): pass rate, average rounds, average time, most common failure."""
    groups: dict[tuple, list[dict]] = {}
    for r in rows:
        groups.setdefault((r["task"], r["config"]), []).append(r)
    out = []
    for (task, config), rs in sorted(groups.items()):
        passed = sum(int(r["passed"]) for r in rs)
        rounds = [int(r["rounds"]) for r in rs if str(r["rounds"]).strip()]
        fails = Counter(r["failure"].split(" (")[0] for r in rs if not int(r["passed"]))
        top = fails.most_common(1)
        out.append({"task": task, "config": config, "runs": len(rs), "passed": passed,
                    "pass_rate": passed / len(rs), "avg_rounds": sum(rounds) / len(rounds) if rounds else 0.0,
                    "avg_seconds": sum(float(r["seconds"]) for r in rs) / len(rs),
                    "top_failure": f"{top[0][0]} ({top[0][1]}/{len(rs) - passed})" if top else "-",
                    "failures": dict(fails)})
    return out


def format_summary(summ: list[dict]) -> str:
    if not summ:
        return "(no results)"
    head = f"{'task':<13}{'config':<18}{'runs':>4}  {'pass rate':<12}{'avg rounds':>10}{'avg time':>10}  most common failure"
    lines = [head, "-" * len(head)]
    for s in summ:
        lines.append(f"{s['task']:<13}{s['config']:<18}{s['runs']:>4}  {s['passed']}/{s['runs']} = {s['pass_rate']:<4.0%} "
                     f"{s['avg_rounds']:>10.1f}{s['avg_seconds']:>9.0f}s  {s['top_failure']}")
    return "\n".join(lines)


def main(argv=None, provider=None, sandbox=None, results: Path | None = None, runs_dir: Path | None = None) -> int:
    ap = argparse.ArgumentParser(description="Benchmark the crew on example tasks")
    ap.add_argument("--tasks", help="comma list of names in examples/tasks/ (e.g. textstats,csv_cleaner)")
    ap.add_argument("--runs", type=int, default=5, help="runs per task (default 5)")
    ap.add_argument("--config", help="name in bench/configs.yaml (with --report: comma list to compare)")
    ap.add_argument("--report", action="store_true", help="only print the comparison from the results file")
    ap.add_argument("--model-contract", action="store_true", help="ignore examples/contracts/: the planner writes its own")
    ap.add_argument("--results", default=str(results or BENCH / "results.csv"))
    ap.add_argument("--runs-dir", default=str(runs_dir or BENCH / "runs"))
    args = ap.parse_args(argv)
    results_path = Path(args.results)
    configs = load_configs()
    tasks = [t.strip() for t in (args.tasks or "").split(",") if t.strip()]

    if args.report:
        rows = read_rows(results_path)
        if args.config:
            rows = [r for r in rows if r["config"] in args.config.split(",")]
        if tasks:
            rows = [r for r in rows if r["task"] in tasks]
        print(format_summary(summarize(rows)))
        return 0

    if not tasks or not args.config:
        ap.error("--tasks and --config are required (or use --report)")
    if args.config not in configs:
        ap.error(f"unknown config {args.config!r}; choose from {', '.join(configs)}")
    for t in tasks:
        if not (ROOT / "examples" / "tasks" / f"{t}.md").exists():
            ap.error(f"unknown task {t!r}; see examples/tasks/")
    cfg = merge(yaml.safe_load((ROOT / "team.yaml").read_text(encoding="utf-8")) or {}, configs[args.config])
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    rows = []
    for task in tasks:
        cfile = ROOT / "examples" / "contracts" / f"{task}.md"
        contract = cfile.read_text(encoding="utf-8") if cfile.exists() and not args.model_contract else None
        print(f"\n== {task}  config={args.config}  contract={'human' if contract else 'model-written'}", flush=True)
        for n in range(1, args.runs + 1):
            out_dir = Path(args.runs_dir) / args.config / task / f"{stamp}-{n}"
            row = run_one(task, n, args.config, cfg, contract, out_dir, provider, sandbox)
            append_rows(results_path, [row])                  # saved as we go: an interrupted benchmark keeps its runs
            rows.append(row)
            print(f"  run {n}/{args.runs}: {'PASS' if row['passed'] else 'FAIL'}  rounds={row['rounds']}  "
                  f"{row['seconds']}s  {row['failure'] or row['tests']}", flush=True)
    print("\n" + format_summary(summarize(rows)))
    print(f"\nrows appended to {results_path}; per-run details in {args.runs_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
