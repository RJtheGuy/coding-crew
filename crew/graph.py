"""The coding team as a LangGraph graph.

    START -> planner -> contract_review -> staff --Send x N--> worker -> integrate -> tester -> reviewer -> decide
             (contract                       ^  (wave 1: code)  |  (wave 1 done: test + docs workers follow)
              + plan)                        |                  '--> wave2 --Send x M--> worker (wave 2) -> integrate
                                             |
                                             '== Send (only workers with feedback) == fix <-- decide (failing, rounds left)
                                                                         decide --> approval -> report -> END   (all green)
                                                                         decide --> report -> END               (gave up)
"""
from pathlib import Path

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import RetryPolicy

from crew.llm import get_provider
from crew.nodes import make_nodes
from crew.sandbox import get_sandbox
from crew.skills import enabled_workers, load_skills
from crew.state import CrewState
from crew.tracing import traced

ROOT = Path(__file__).resolve().parent.parent
NODE_NAMES = ["planner", "contract_review", "staff", "worker", "contract_check", "early_fix", "wave2", "integrate", "tester", "reviewer", "decide", "fix",
              "approval", "report"]


def build_graph(cfg: dict, off: list[str] = (), provider=None, sandbox=None, checkpointer=None,
                interrupt_before: list[str] = ()):
    bad = [n for n in interrupt_before if n not in NODE_NAMES]
    if bad:
        raise ValueError(f"unknown node(s) {bad}; choose from {NODE_NAMES}")
    skills = load_skills(ROOT / "skills")
    workers = enabled_workers(skills, cfg, list(off))
    rules = (ROOT / "TEAM_RULES.md").read_text(encoding="utf-8")
    n = make_nodes(cfg, provider or get_provider(cfg), skills, workers, sandbox or get_sandbox(cfg), rules)

    g = StateGraph(CrewState)
    retry = RetryPolicy(max_attempts=2)          # a local model sometimes returns bad JSON: try once more
    g.add_node("contract_review", traced("contract_review", n["contract_review"]), destinations=("staff", "report"))
    for name in ["staff", "contract_check", "early_fix", "wave2", "integrate", "tester", "fix", "approval", "report"]:
        g.add_node(name, traced(name, n[name]))
    for name in ["planner", "worker", "reviewer"]:  # the steps that call a model
        g.add_node(name, traced(name, n[name]), retry_policy=retry)
    g.add_node("decide", traced("decide", n["decide"]), destinations=("approval", "fix", "report"))

    g.add_edge(START, "planner")
    g.add_edge("planner", "contract_review")        # you approve the contract + plan; --yes skips
    g.add_conditional_edges("staff", n["fan_out"], ["worker", "tester"])        # wave 1
    g.add_edge("worker", "integrate")
    g.add_conditional_edges("integrate", n["after_integrate"], ["contract_check", "tester"])
    g.add_conditional_edges("contract_check", n["after_check"], ["early_fix", "wave2", "tester"])
    g.add_conditional_edges("early_fix", n["fan_out_early"], ["worker", "wave2", "tester"])   # fix, re-check, then wave 2
    g.add_conditional_edges("wave2", n["fan_out"], ["worker", "tester"])        # wave 2
    g.add_edge("tester", "reviewer")
    g.add_edge("reviewer", "decide")
    g.add_conditional_edges("fix", n["fan_out"], ["worker", "tester"])          # fix round
    g.add_edge("approval", "report")
    g.add_edge("report", END)
    return g.compile(checkpointer=checkpointer or InMemorySaver(), interrupt_before=list(interrupt_before) or None)
