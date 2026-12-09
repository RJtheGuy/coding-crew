"""Run the coding team.

    python -m crew.run --task examples/tasks/textstats.md
    python -m crew.run --task "Write a CSV cleaner with tests" --yes
    python -m crew.run --task examples/tasks/textstats.md --off docs_writer
    python -m crew.run --task examples/tasks/csv_cleaner.md --pause-before tester --show-state
    python -m crew.run --task "Add a --json flag" --repo ../myproject   # result + diff go to output/, never in place
    python -m crew.run --team            # skills and how many workers each may get
    python -m crew.run --check           # is Ollama reachable? is the Docker sandbox ready?
    python -m crew.run --mermaid         # draw the graph

In Docker (recommended):  docker compose run --rm crew --task examples/tasks/textstats.md
"""
import argparse
import uuid
from datetime import datetime
from pathlib import Path

import yaml
from langgraph.types import Command

from crew.graph import NODE_NAMES, ROOT, build_graph
from crew.repo import load_repo
from crew.skills import enabled_workers, load_skills, max_workers
from crew.tracing import format_trace


def load_cfg(path):
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def check(cfg):
    import os
    import urllib.request
    host = os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434")
    try:
        with urllib.request.urlopen(host + "/api/tags", timeout=5) as r:
            print(f"  Ollama  OK   {host} ({r.status})")
    except Exception as e:
        print(f"  Ollama  FAIL {host}: {e}")
    try:
        from crew.sandbox import get_sandbox
        res = get_sandbox(cfg).run({"test_ok.py": "def test_ok():\n    assert 1 + 1 == 2\n"},
                                   ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"])
        print(f"  Sandbox {'OK  ' if res['exit_code'] == 0 else 'FAIL'} {res['where']}: "
              f"{res['output'].strip().splitlines()[-1] if res['output'].strip() else res['exit_code']}")
    except Exception as e:
        print(f"  Sandbox FAIL {e}")


def format_state(state: dict, width: int = 110) -> str:
    """The shared state in a readable form (file contents are not printed; see output/<run>/rounds/)."""
    def clip(text, n=width):
        text = " ".join(str(text).split())
        return text if len(text) <= n else text[:n - 3] + "..."
    out = [f"  round {state.get('round', '-')}  wave {state.get('wave', '-')}  status {state.get('status', '-')}"]
    if state.get("contract"):
        out += [f"  contract: {len(state['contract'])} chars", *[f"    | {ln}" for ln in state["contract"].splitlines()[:12]]]
    out.append("  subtasks:")
    out += [f"    {s['id']:<18}{s['skill']:<14}{', '.join(s['files'])}" for s in state.get("subtasks", [])] or ["    -"]
    out.append("  team:")
    out += [f"    {m['worker']:<18}wave {m['wave']}  {', '.join(m['subtasks'])}" for m in state.get("team", [])] or ["    -"]
    owners = state.get("owners") or {}
    out.append(f"  files ({len(state.get('files') or {})}):")
    out += [f"    {p:<34}{len(c.splitlines()):>4} lines  {owners.get(p, '(original)' if state.get('base_files') and p in state['base_files'] else '-')}"
            for p, c in sorted((state.get("files") or {}).items())] or ["    -"]
    if state.get("contract_result"):
        out.append(f"  contract examples: {state['contract_result'].get('note')}")
    if state.get("test_result"):
        tr = state["test_result"]
        out.append(f"  tests: {tr.get('summary')}  [{tr.get('where', '')}]")
    if state.get("review"):
        out += [f"  review: {'approved' if state['review'].get('approved') else 'not approved'}"]
        out += [f"    - {i['path']}: {clip(i['issue'])}" for i in state["review"].get("issues", [])]
    for w, text in sorted((state.get("feedback") or {}).items()) if state.get("round", 1) > 1 else []:
        out.append(f"  feedback for {w}: {clip(text, 200)}")
    out.append(f"  trace: {len(state.get('trace', []))} steps, last: "
               + (clip(state["trace"][-1]["agent"] + " " + state["trace"][-1].get("note", ""), 90) if state.get("trace") else "-"))
    return "\n".join(out)


def ask_contract(q: dict) -> str:
    """Show CONTRACT.md + the plan; you approve, edit the file, or reject. Returns 'approve' or 'reject'."""
    while True:
        text = Path(q["path"]).read_text(encoding="utf-8")
        print("\n" + "=" * 78 + f"\nCONTRACT.md  ({q['path']})\n" + "=" * 78 + "\n" + text.rstrip())
        print("\nSubtasks:")
        for s in q["subtasks"]:
            print(f"  {s['id']:<18}{s['skill']:<14}{', '.join(s['files'])}")
        try:
            a = input("\n  ? [a]pprove / [e]dit the file / [r]eject: ").strip().lower()
            if a.startswith("e"):
                input(f"  Edit and save {q['path']}, then press Enter: ")
                continue                                 # show the edited version and ask again
        except EOFError:
            return "reject"
        if a.startswith("a"):
            return "approve"
        if a.startswith("r"):
            return "reject"


def main(argv=None):
    ap = argparse.ArgumentParser(description="A LangGraph coding team")
    ap.add_argument("--task", help="a .md file or the task text")
    ap.add_argument("--config", default=str(ROOT / "team.yaml"))
    ap.add_argument("--off", nargs="*", default=[], help="turn skills off for this run")
    ap.add_argument("--yes", action="store_true", help="export without asking")
    ap.add_argument("--team", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--mermaid", action="store_true")
    ap.add_argument("--pause-before", nargs="+", default=[], metavar="NODE",
                    help=f"stop before a node and wait for Enter (step-through). Nodes: {', '.join(NODE_NAMES)}")
    ap.add_argument("--show-state", action="store_true", help="print the shared state at every pause and at the approval question")
    ap.add_argument("--repo", metavar="PATH", help="start from an existing project's files; the result and a diff go to output/, never in place")
    ap.add_argument("--contract", metavar="FILE", help="use this human-written CONTRACT.md; the planner only plans the subtasks")
    ap.add_argument("--out", metavar="DIR", default=str(ROOT / "output"), help="folder for run results (default: output/)")
    args = ap.parse_args(argv)
    cfg = load_cfg(args.config)

    if args.team:
        skills = load_skills(ROOT / "skills")
        on = enabled_workers(skills, cfg, args.off)
        for name, s in skills.items():
            state = "ON " if name in on else ("   " if s.kind != "worker" else "off")
            extra = f"max {max_workers(cfg, name)} workers" if s.kind == "worker" else s.kind
            print(f"  [{state}] {name:<14}{extra:<16}{s.description}")
        return
    if args.check:
        return check(cfg)

    bad = [n for n in args.pause_before if n not in NODE_NAMES]
    if bad:
        ap.error(f"--pause-before: unknown node {bad}; choose from {', '.join(NODE_NAMES)}")
    app = build_graph(cfg, args.off, interrupt_before=args.pause_before)
    if args.mermaid:
        out = ROOT / "docs" / "graph.mmd"
        out.write_text(app.get_graph().draw_mermaid(), encoding="utf-8")
        return print(f"wrote {out}")
    if not args.task:
        ap.error("--task is required")

    task = Path(args.task).read_text(encoding="utf-8") if Path(args.task).is_file() else args.task
    out_dir = Path(args.out) / datetime.now().strftime("%Y%m%d-%H%M%S")
    limits = cfg.get("limits", {})
    config = {"configurable": {"thread_id": str(uuid.uuid4())},
              "max_concurrency": int(limits.get("max_parallel", 2)),   # how many workers at once
              "recursion_limit": 100}
    inputs = {"task": task, "out_dir": str(out_dir), "auto_approve": args.yes}
    if args.contract:
        inputs["contract"] = Path(args.contract).read_text(encoding="utf-8")
    if args.repo:
        base, skipped = load_repo(args.repo)
        inputs.update(files=base, base_files=dict(base), repo=str(Path(args.repo).resolve()))
        print(f"  repo: {len(base)} files read from {args.repo}"
              + (f"; skipped {sum(skipped.values())} ({', '.join(f'{v} {k}' for k, v in skipped.items())})" if skipped else ""))

    while True:
        for update in app.stream(inputs, config, stream_mode="updates"):
            for node, data in update.items():
                for t in (data or {}).get("trace", []) if isinstance(data, dict) else []:
                    print(f"  {t['agent']:<11}{t['ms']:>7} ms  {t.get('note', '')}")
        snap = app.get_state(config)
        if snap.interrupts:                      # the approval question
            if args.show_state:
                print("\n" + format_state(snap.values))
            q = snap.interrupts[0].value
            if q.get("kind") == "contract":
                answer = ask_contract(q)
            else:
                answer = input(f"\n  ? {q['question']} {q['options']}: ").strip() or "no"
            inputs = Command(resume=answer)
        elif snap.next:                          # --pause-before: stopped before a node
            print(f"\n  paused before: {', '.join(sorted(set(snap.next)))}  (output so far: {out_dir})")
            if args.show_state:
                print(format_state(snap.values))
            try:
                answer = input("  Enter = run it, q = stop here: ").strip().lower()
            except EOFError:
                answer = "q"
            if answer.startswith("q"):
                return print("  stopped; nothing was exported")
            inputs = None                        # resume from the checkpoint
        else:
            break

    final = app.get_state(config).values
    print("\n" + format_trace(final.get("trace", [])))
    print(f"\nStatus: {final.get('status')}   Report: {final.get('report_path')}")


if __name__ == "__main__":
    main()
