"""Tracing: see which agent ran, when, how long it took and what it wrote.

`traced(name, fn)` wraps any node function. After the node runs it appends
one entry to state["trace"]:

    {"agent": "trainer.train_one", "ms": 412, "wrote": ["model_results"],
     "note": "random_forest f1=0.71"}

An agent can return an optional "note" key (a short human sentence); the
wrapper moves it into the trace, so it never reaches the state.
Works for nodes that return a dict and for nodes that return a Command.
"""
import time
from typing import Any, Callable

from langgraph.types import Command


def traced(name: str, fn: Callable[..., Any]) -> Callable[..., Any]:
    def wrapped(state):
        start = time.perf_counter()
        result = fn(state)
        ms = int((time.perf_counter() - start) * 1000)

        if isinstance(result, Command):
            update = dict(result.update or {})
            note = update.pop("note", "")
            entry = {"agent": name, "ms": ms, "wrote": sorted(update), "note": note,
                     "next": result.goto if isinstance(result.goto, str) else str(result.goto)}
            update["trace"] = [entry]
            return Command(goto=result.goto, update=update)

        update = dict(result or {})
        note = update.pop("note", "")
        update["trace"] = [{"agent": name, "ms": ms, "wrote": sorted(update), "note": note}]
        return update

    wrapped.__name__ = f"traced_{name.replace('.', '_')}"
    return wrapped


def format_trace(trace: list[dict]) -> str:
    """A readable table of the whole run, for the terminal and the report."""
    lines = [f"{'#':>3}  {'agent':<26}{'ms':>7}  note"]
    for i, t in enumerate(trace, 1):
        lines.append(f"{i:>3}  {t['agent']:<26}{t['ms']:>7}  {t.get('note', '')}")
    total = sum(t["ms"] for t in trace)
    lines.append(f"     {'total':<26}{total:>7}")
    return "\n".join(lines)
