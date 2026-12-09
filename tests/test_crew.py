"""Tests for the coding team. Run: python -m pytest -q

Whole-team runs use the scripted provider (no model). The sandbox is Docker
when it is available (set CREW_SANDBOX_IMAGE to a local image), otherwise the
local runner, which is allowed only here.
"""
import os
import uuid

import pytest
import yaml
from langgraph.types import Command

from crew import run as crew_run
from crew.files import parse_files, safe_path
from crew.contract_check import arbitrate, extract_examples, parse_run, run_checks
from crew.graph import ROOT, build_graph
from crew.nodes import PlanOut, make_nodes
from crew.plan import normalize_plan
from crew.repo import load_repo
from crew.sandbox import DockerSandbox, LocalSandbox
from crew.scripted import PLAN, ScriptedProvider
from crew.skills import enabled_workers, load_skills
from crew.triage import Issue, classify, route
from pathlib import Path


def docker_image():
    """The sandbox image, if Docker is up and the image is built; else None."""
    image = os.getenv("CREW_SANDBOX_IMAGE", "crew-sandbox:latest")
    try:
        import docker
        docker.from_env().images.get(image)
    except Exception:
        return None
    return image


def cfg(**limits):
    c = yaml.safe_load((ROOT / "team.yaml").read_text())
    c["limits"]["early_contract_fix"] = False      # most tests exercise fix routing: the bug must survive into round 2
    c["limits"].update(limits)
    return c


def sandbox():
    img = docker_image()
    return DockerSandbox(img) if img else LocalSandbox()


def run_team(tmp_path, off=(), auto=True, provider=None, extra=None, **limits):
    app = build_graph(cfg(**limits), list(off), provider=provider or ScriptedProvider(), sandbox=sandbox())
    config = {"configurable": {"thread_id": str(uuid.uuid4())}, "recursion_limit": 100}
    app.invoke({"task": "textstats", "out_dir": str(tmp_path), "auto_approve": auto, **(extra or {})}, config)
    return app, config


# ---- small parts -------------------------------------------------------------
def test_parse_files_and_safe_paths():
    answer = "### pkg/a.py\n```python\nx = 1\n```\n\n### README.md\n```markdown\nhi\n```"
    assert parse_files(answer) == {"pkg/a.py": "x = 1\n", "README.md": "hi\n"}
    assert safe_path("pkg/a.py")
    assert not safe_path("/etc/passwd") and not safe_path("../x.py") and not safe_path(".env")


def test_skills_load_and_off_switch():
    skills = load_skills(ROOT / "skills")
    assert {"planner", "reviewer", "python_dev", "test_writer"} <= set(skills)
    on = enabled_workers(skills, cfg(), off=["docs_writer"])
    assert "docs_writer" not in on and "frontend_dev" not in on   # off in team.yaml too


def test_staff_amplifies_by_workload():
    skills = load_skills(ROOT / "skills")
    nodes = make_nodes(cfg(), ScriptedProvider(), skills, enabled_workers(skills, cfg()), LocalSandbox(), "")
    subs = [{"id": f"m{i}", "skill": "python_dev", "files": [f"m{i}.py"]} for i in range(5)]
    subs.append({"id": "t", "skill": "test_writer", "files": ["tests/test_m.py"]})
    subs.append({"id": "ui", "skill": "frontend_dev", "files": ["index.html"]})   # skill off
    team = nodes["staff"]({"subtasks": subs})
    py = [m for m in team["team"] if m["skill"] == "python_dev"]
    assert len(py) == 3                                   # 5 subtasks, max 3 workers
    assert sorted(s for m in py for s in m["subtasks"]) == [f"m{i}" for i in range(5)]
    assert team["skipped"] == ["ui"]
    assert {m["skill"]: m["wave"] for m in team["team"]} == {"python_dev": 1, "test_writer": 2}
    assert team["wave"] == 1


def test_worker_cannot_write_outside_its_files():
    class Rogue(ScriptedProvider):
        def text(self, *a, **k):
            return "### mine.py\n```python\nok = 1\n```\n### other.py\n```python\nhack = 1\n```"
    skills = load_skills(ROOT / "skills")
    nodes = make_nodes(cfg(), Rogue(), skills, enabled_workers(skills, cfg()), LocalSandbox(), "")
    out = nodes["worker"]({"worker": "python_dev#1", "skill": "python_dev", "subtasks": ["a"], "task": "t",
                           "round": 1, "subtask_details": [{"id": "a", "title": "a", "instructions": "",
                                                            "files": ["mine.py"]}],
                           "owned": [], "files_now": {}, "feedback": "", "wave": 1, "contract": "C"})
    assert list(out["files"]) == ["mine.py"] and "refused ['other.py']" in out["note"]


def test_reviewer_rule_checks_catch_eval_and_secrets():
    skills = load_skills(ROOT / "skills")
    nodes = make_nodes(cfg(), ScriptedProvider(), skills, enabled_workers(skills, cfg()), LocalSandbox(), "")
    state = {"files": {"a.py": "x = eval(input())\nAPI_KEY = 'abcdef123456'\n"}, "owners": {"a.py": "python_dev#1"},
             "test_result": {"passed": True, "summary": "1 passed"}, "task": "t"}
    issues = nodes["reviewer"](state)["review"]["issues"]
    assert {i["issue"] for i in issues} == {"uses eval()", "hard-coded secret"}


# ---- the whole team ----------------------------------------------------------
def test_team_builds_fixes_and_exports(tmp_path):
    app, config = run_team(tmp_path)
    s = app.get_state(config).values
    assert s["status"] == "approved" and s["round"] == 2           # one fix round
    assert s["test_result"]["passed"]
    assert (tmp_path / "project" / "textstats" / "core.py").exists()
    assert (tmp_path / "CREW_REPORT.md").exists()
    workers = [t["note"].split(":")[0] for t in s["trace"] if t["agent"] == "worker"]
    assert sorted(workers[:2]) == ["python_dev#1", "python_dev#2"]                  # wave 1: code
    assert sorted(workers[2:4]) == ["docs_writer#1", "test_writer#1"]               # wave 2: tests + docs
    assert workers[4:] == ["python_dev#1"]            # assertion failure -> only the code owner fixes


def test_waves_contract_and_debug_output(tmp_path):
    prov = ScriptedProvider()
    app, config = run_team(tmp_path, provider=prov)
    s = app.get_state(config).values
    # 1. contract first: planner wrote it, state has it, it is exported with the project
    assert "word_count(text: str) -> int" in s["contract"]
    assert (tmp_path / "project" / "CONTRACT.md").read_text(encoding="utf-8") == s["contract"]
    # every worker and the reviewer received it
    seen = [p for p in prov.prompts if p["role"] != "planner"]
    assert seen and all("word_count(text: str) -> int" in p["prompt"] for p in seen)
    assert any(p["role"] == "reviewer" for p in seen)
    # 2. wave 2 sees the real code; wave 1 cannot
    wave2 = [p for p in seen if p["role"] in ("test_writer", "docs_writer")]
    assert wave2 and all("def word_count" in p["prompt"] and "def char_count" in p["prompt"] for p in wave2)
    wave1 = [p for p in seen if p["role"] == "python_dev" and not p["meta"]["fix"]]
    assert wave1 and all("def word_count" not in p["prompt"] for p in wave1)
    assert [t["agent"] for t in s["trace"]][:10] == ["planner", "contract_review", "staff", "worker", "worker",
                                                      "integrate", "contract_check", "wave2", "worker", "worker"]
    # 5. debugging output for every round
    r1, r2 = tmp_path / "rounds" / "r1", tmp_path / "rounds" / "r2"
    assert "1 failed" in (r1 / "pytest_output.txt").read_text(encoding="utf-8")
    assert "6 passed" in (r2 / "pytest_output.txt").read_text(encoding="utf-8")
    assert (r1 / "files" / "textstats" / "core.py").exists() and (r2 / "files" / "tests" / "test_core.py").exists()
    assert "python_dev#1" in (r1 / "result.md").read_text(encoding="utf-8")
    assert (r1 / "workers" / "test_writer-1.prompt.txt").exists()


def test_skill_off_skips_its_subtask(tmp_path):
    app, config = run_team(tmp_path, off=["docs_writer"])
    s = app.get_state(config).values
    assert s["skipped"] == ["readme"] and "README.md" not in s["files"]


def test_gives_up_after_max_rounds(tmp_path):
    app, config = run_team(tmp_path, max_rounds=1)
    s = app.get_state(config).values
    assert s["status"] == "failed" and not (tmp_path / "project").exists()
    # a failed run still leaves everything needed to debug it
    assert (tmp_path / "failed_project" / "textstats" / "core.py").exists()
    assert (tmp_path / "failed_project" / "CONTRACT.md").exists()
    assert "NOT APPROVED" in (tmp_path / "failed_project" / "README.txt").read_text(encoding="utf-8")
    assert "1 failed" in (tmp_path / "rounds" / "r1" / "pytest_output.txt").read_text(encoding="utf-8")
    assert "failed_project" in (tmp_path / "CREW_REPORT.md").read_text(encoding="utf-8")


def test_approval_interrupt_and_reject(tmp_path):
    app, config = run_team(tmp_path, auto=False)
    assert app.get_state(config).interrupts[0].value["kind"] == "contract"     # first question: the contract
    app.invoke(Command(resume="approve"), config)
    assert app.get_state(config).interrupts[0].value["kind"] == "export"       # second: the export
    app.invoke(Command(resume="no"), config)
    s = app.get_state(config).values
    assert s["status"] == "rejected" and not (tmp_path / "project").exists()
    assert not (tmp_path / "failed_project").exists()          # a "no" from the person exports nothing


def workers_started(app, config):
    return [t for t in app.get_state(config).values.get("trace", []) if t["agent"] == "worker"]


def test_contract_review_shows_contract_and_plan_and_keeps_your_edit(tmp_path):
    prov = ScriptedProvider()
    app, config = run_team(tmp_path, auto=False, provider=prov)
    q = app.get_state(config).interrupts[0].value
    assert "word_count" in q["contract"] and [s["id"] for s in q["subtasks"]][:1] == ["core"]
    assert workers_started(app, config) == []                  # nothing runs before you approve
    path = tmp_path / "CONTRACT.md"
    assert path.exists() and q["path"] == str(path)
    path.write_text(path.read_text(encoding="utf-8") + chr(10) + "- EDITED-BY-HUMAN: keep it simple" + chr(10), encoding="utf-8")
    app.invoke(Command(resume="approve"), config)
    s = app.get_state(config).values
    assert "EDITED-BY-HUMAN" in s["contract"]                  # the edited file is what the team gets
    seen = [p for p in prov.prompts if p["role"] in ("python_dev", "test_writer", "reviewer")]
    assert seen and all("EDITED-BY-HUMAN" in p["prompt"] for p in seen)
    assert "contract approved (edited by you)" in [t["note"] for t in s["trace"] if t["agent"] == "contract_review"]


def test_contract_review_reject_stops_before_any_worker(tmp_path):
    app, config = run_team(tmp_path, auto=False)
    app.invoke(Command(resume="reject"), config)
    s = app.get_state(config).values
    assert s["status"] == "rejected" and workers_started(app, config) == []
    assert (tmp_path / "CREW_REPORT.md").exists() and not (tmp_path / "project").exists()


def test_yes_skips_the_contract_question(tmp_path):
    app, config = run_team(tmp_path, auto=True)
    s = app.get_state(config).values
    assert s["status"] == "approved" and not app.get_state(config).interrupts
    assert "contract auto-approved (--yes)" in [t["note"] for t in s["trace"]]


def test_cli_contract_prompt_approve_edit_reject(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CREW_LLM", "scripted")
    if docker_image() is None:
        monkeypatch.setenv("CREW_SANDBOX", "local")
    # edit once (then it is shown again), then reject
    answers = iter(["e", "", "r"])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    crew_run.main(["--task", "textstats", "--out", str(tmp_path)])
    out = capsys.readouterr().out
    assert out.count("CONTRACT.md  (") == 2 and "Subtasks:" in out and "Status: rejected" in out


# ---- the Docker sandbox itself -----------------------------------------------
needs_docker = pytest.mark.skipif(docker_image() is None, reason="Docker or the sandbox image is not available (docker compose build sandbox)")


@needs_docker
def test_sandbox_has_no_network_and_is_not_root():
    probe = ("import os, socket\n"
             "def test_probe():\n"
             "    assert os.getuid() == 65534\n"
             "    s = socket.socket(); s.settimeout(2)\n"
             "    try:\n"
             "        s.connect(('1.1.1.1', 53)); ok = True\n"
             "    except OSError:\n"
             "        ok = False\n"
             "    assert not ok\n")
    res = DockerSandbox(docker_image()).run({"test_probe.py": probe},
                                            ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"])
    assert res["exit_code"] == 0, res["output"]


@needs_docker
def test_sandbox_timeout_is_enforced():
    res = DockerSandbox(docker_image(), timeout_s=3).run(
        {"test_slow.py": "import time\ndef test_slow():\n    time.sleep(30)\n"},
        ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"])
    assert res["exit_code"] == 124


def test_sandbox_error_ends_run_without_fix_round(tmp_path):
    class Broken:
        def run(self, files, cmd):
            raise RuntimeError("docker is not running")
    app = build_graph(cfg(), provider=ScriptedProvider(), sandbox=Broken())
    config = {"configurable": {"thread_id": str(uuid.uuid4())}, "recursion_limit": 100}
    app.invoke({"task": "textstats", "out_dir": str(tmp_path), "auto_approve": True}, config)
    s = app.get_state(config).values
    assert s["status"] == "failed" and s["round"] == 1
    assert "fix" not in [t["agent"] for t in s["trace"]]
    assert (tmp_path / "failed_project" / "textstats" / "core.py").exists()
    assert "SANDBOX ERROR" in (tmp_path / "rounds" / "r1" / "pytest_output.txt").read_text(encoding="utf-8")


# ---- num_predict / cut-off answers ----------------------------------------------
def test_num_predict_reaches_the_ollama_client_and_num_ctx_stays_fixed(monkeypatch):
    from crew.llm import NUM_CTX, get_provider
    monkeypatch.setenv("CREW_LLM", "ollama")
    c = cfg()
    prov = get_provider(c)
    assert prov.options["python_dev"] == {"num_predict": 4096, "repeat_penalty": 1.1}      # the default since the benchmark
    assert prov.options["test_writer"] == {"num_predict": 4096, "repeat_penalty": 1.1}
    assert "planner" not in prov.options and NUM_CTX == 8192
    a, b = prov._llm("python_dev"), prov._llm("planner")
    assert a.num_predict == 4096 and b.num_predict is None and a.num_ctx == b.num_ctx == 8192
    assert a.model == b.model == "qwen3:8b"                      # no coder model by default
    assert not any(k in (c.get("models") or {}) for k in ("python_dev", "test_writer"))


def test_cut_off_python_is_not_written_and_is_asked_again_once():
    nl = chr(10)
    cut = nl.join(["### mine.py", "```python", "from csv", "```"])
    good = nl.join(["### mine.py", "```python", "ok = 1", "```"])

    class Loopy(ScriptedProvider):
        n = 0

        def text(self, role, system, prompt, meta=None):
            Loopy.n += 1
            return cut if Loopy.n == 1 else good      # a cut-off answer first, then a complete one

    class Always(ScriptedProvider):
        def text(self, role, system, prompt, meta=None):
            return cut
    skills = load_skills(ROOT / "skills")
    job = {"worker": "python_dev#1", "skill": "python_dev", "subtasks": ["a"], "task": "t", "round": 1, "wave": 1,
           "subtask_details": [{"id": "a", "title": "a", "instructions": "", "files": ["mine.py"]}],
           "owned": [], "files_now": {}, "feedback": "", "contract": "C"}
    nodes = make_nodes(cfg(), Loopy(), skills, enabled_workers(skills, cfg()), LocalSandbox(), "")
    out = nodes["worker"](job)
    assert out["files"] == {"mine.py": "ok = 1" + nl} and "retried once" in out["note"] and Loopy.n == 2
    nodes = make_nodes(cfg(), Always(), skills, enabled_workers(skills, cfg()), LocalSandbox(), "")
    out = nodes["worker"](job)                       # broken twice: nothing is written
    assert out["files"] == {} and "INVALID PYTHON" in out["note"]


# ---- 3. planner limits ---------------------------------------------------------
def sub(id, skill, files, title="", instructions=""):
    return {"id": id, "skill": skill, "title": title or id, "files": files, "instructions": instructions}


def test_plan_repair_weak_plan():
    raw = [sub("subtask-1", "python_dev", ["csvclean/__init__.py"], "Package init"),
           sub("subtask-2", "python_dev", ["csvclean/core.py"], "Cleaning logic"),
           sub("subtask-3", "python_dev", ["csvclean/cli.py"], "Command line"),
           sub("subtask-4", "test_writer", ["tests/test_core.py"], "Tests for csvclean core"),
           sub("subtask-5", "test_writer", ["tests/test_cli.py"], "Tests for csvclean cli"),
           sub("subtask-6", "docs_writer", ["README.md"], "README")]
    subs, notes = normalize_plan(raw)
    assert 2 <= len(subs) <= 5
    assert not any(s["files"] and all(f.endswith("__init__.py") for f in s["files"]) for s in subs)
    core = next(s for s in subs if "csvclean/core.py" in s["files"])
    assert "csvclean/__init__.py" in core["files"]                   # merged into a sibling code subtask
    tests = [s for s in subs if s["skill"] == "test_writer"]
    assert len(tests) == 1 and sorted(tests[0]["files"]) == ["tests/test_cli.py", "tests/test_core.py"]
    assert not any(s["id"].startswith("subtask") for s in subs)      # meaningful ids
    assert len({s["id"] for s in subs}) == len(subs) and notes


def test_plan_caps_at_five_and_keeps_files_unique():
    raw = [sub(f"m{i}", "python_dev", [f"pkg/m{i}.py"]) for i in range(8)] + [sub("dup", "python_dev", ["pkg/m0.py"])]
    subs, _ = normalize_plan(raw)
    files = [f for s in subs for f in s["files"]]
    assert len(subs) <= 5 and len(files) == len(set(files)) == 8


def test_two_packages_get_one_test_subtask_each():
    raw = [sub("a", "python_dev", ["alpha/x.py"]), sub("b", "python_dev", ["beta/y.py"]),
           sub("t1", "test_writer", ["tests/test_alpha.py"], "alpha tests"),
           sub("t2", "test_writer", ["tests/test_beta.py"], "beta tests"),
           sub("t3", "test_writer", ["tests/test_alpha2.py"], "more alpha tests")]
    subs, _ = normalize_plan(raw)
    tests = [s for s in subs if s["skill"] == "test_writer"]
    assert len(tests) == 2 and {f for s in tests for f in s["files"]} == {
        "tests/test_alpha.py", "tests/test_beta.py", "tests/test_alpha2.py"}


def test_planner_node_writes_contract_and_repairs_plan():
    class Weak(ScriptedProvider):
        def json(self, role, schema, system, prompt, meta=None):
            if schema is PlanOut:
                return PlanOut.model_validate({"subtasks": [
                    sub("subtask-1", "python_dev", ["textstats/__init__.py"]),
                    sub("subtask-2", "python_dev", ["textstats/core.py"], "Core functions"),
                    sub("subtask-3", "test_writer", ["tests/test_core.py"], "Tests")]})
            return super().json(role, schema, system, prompt, meta)
    skills = load_skills(ROOT / "skills")
    nodes = make_nodes(cfg(), Weak(), skills, enabled_workers(skills, cfg()), LocalSandbox(), "")
    out = nodes["planner"]({"task": "textstats"})
    assert out["contract"].startswith("# CONTRACT") and len(out["subtasks"]) == 2
    assert [s["id"] for s in out["subtasks"]] == ["core_functions", "tests"]
    assert "fixed:" in out["note"]


# ---- 4. fix routing ------------------------------------------------------------
ASSERT_OUT = """=================================== FAILURES ===================================
_______________________________ test_word_count ________________________________

    def test_word_count():
>       assert word_count("a  b") == 2
E       assert 3 == 2

tests/test_core.py:5: AssertionError
=========================== short test summary info ===========================
FAILED tests/test_core.py::test_word_count - assert 3 == 2
1 failed in 0.03s
"""
COLLECT_OUT = """==================================== ERRORS ====================================
______________________ ERROR collecting tests/test_core.py _______________________
ImportError while importing test module '/work/tests/test_core.py'.
Traceback:
tests/test_core.py:1: in <module>
    from textstats.core import count_words
E   ImportError: cannot import name 'count_words' from 'textstats.core' (/work/textstats/core.py)
=========================== short test summary info ===========================
ERROR tests/test_core.py
!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!
"""
TEST_ERR_OUT = """=================================== FAILURES ===================================
________________________________ test_helper ___________________________________

    def test_helper():
>       result = undefined_name + 1
E       NameError: name 'undefined_name' is not defined

tests/test_core.py:4: NameError
=========================== short test summary info ===========================
FAILED tests/test_core.py::test_helper - NameError: name 'undefined_name' is not defined
"""
CODE_ERR_OUT = """=================================== FAILURES ===================================
________________________________ test_top ______________________________________

    def test_top():
>       top_words("x", 1)

tests/test_core.py:4:
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _
>       return d["x"]
E       KeyError: 'x'

textstats/core.py:9: KeyError
"""
SYNTAX_OUT = """==================================== ERRORS ====================================
______________________ ERROR collecting tests/test_core.py _______________________
tests/test_core.py:1: in <module>
    import textstats.core
E     File "/work/textstats/core.py", line 1
E       def f(:
E   SyntaxError: invalid syntax
"""
FILES = {"textstats/__init__.py": "", "textstats/core.py": "def word_count(t): return 0\n",
         "tests/test_core.py": "from textstats.core import word_count\n"}
CONTRACT = "word_count(text: str) -> int"


def kinds(out, contract=CONTRACT):
    return [(i.kind, i.code_paths, i.test_paths) for i in classify(out, FILES, contract)]


def test_assertion_failure_goes_to_the_code_owner():
    assert kinds(ASSERT_OUT) == [("code", ["textstats/core.py"], ["tests/test_core.py"])]


def test_error_inside_test_file_goes_to_the_test_owner():
    assert kinds(TEST_ERR_OUT) == [("test", [], ["tests/test_core.py"])]


def test_collection_error_goes_to_the_test_owner_unless_the_contract_defines_the_name():
    assert kinds(COLLECT_OUT)[0][0] == "test"                                    # count_words is not in the contract
    assert kinds(COLLECT_OUT, "count_words(text) -> int")[0][:2] == ("code", ["textstats/core.py"])


def test_errors_raised_in_code_or_syntax_errors_in_code_go_to_the_code_owner():
    assert kinds(CODE_ERR_OUT)[0][:2] == ("code", ["textstats/core.py"])
    assert kinds(SYNTAX_OUT)[0][:2] == ("code", ["textstats/core.py"])


def test_route_owners_and_stalled_escalation():
    team = [{"worker": "python_dev#1", "skill": "python_dev", "wave": 1, "subtasks": ["core"]},
            {"worker": "test_writer#1", "skill": "test_writer", "wave": 2, "subtasks": ["tests"]},
            {"worker": "docs_writer#1", "skill": "docs_writer", "wave": 2, "subtasks": ["readme"]}]
    owners = {"textstats/core.py": "python_dev#1", "tests/test_core.py": "test_writer#1"}
    fb, _ = route(classify(ASSERT_OUT, FILES, CONTRACT), owners, team)
    assert list(fb) == ["python_dev#1"] and "contradict CONTRACT.md" in fb["python_dev#1"]
    fb, _ = route(classify(TEST_ERR_OUT, FILES, CONTRACT), owners, team)
    assert list(fb) == ["test_writer#1"] and "Do NOT change what a test expects" in fb["test_writer#1"]
    fb, log = route(classify(ASSERT_OUT, FILES, CONTRACT), owners, team, stalled=True)
    assert sorted(fb) == ["python_dev#1", "test_writer#1"]                  # the code owner did nothing: ask both
    assert "contradicts CONTRACT.md" in fb["test_writer#1"] or "contradict CONTRACT.md" in fb["test_writer#1"]
    assert "docs_writer#1" not in fb


def test_fix_round_sends_a_broken_test_to_the_test_owner_and_a_failing_assertion_to_the_code_owner(tmp_path):
    from crew.scripted import ANSWERS

    class BrokenTest(ScriptedProvider):
        def text(self, role, system, prompt, meta=None):
            ans = super().text(role, system, prompt, meta)
            if role == "test_writer":     # round 1: a NameError inside a test; fix round: the repaired file
                return ANSWERS[("tests", False)] if (meta or {}).get("fix") else ans.replace(
                    'assert word_count("") == 0', "assert undefined_name == 0")
            return ans
    prov = BrokenTest()
    app, config = run_team(tmp_path, provider=prov)
    s = app.get_state(config).values
    fixes = {p["role"]: p["prompt"] for p in prov.prompts if p["meta"].get("fix")}
    assert set(fixes) == {"python_dev", "test_writer"}
    assert "ERROR in YOUR TEST FILE" in fixes["test_writer"] and "NameError" in fixes["test_writer"]
    assert "These tests FAIL" in fixes["python_dev"] and "ERROR in YOUR TEST FILE" not in fixes["python_dev"]
    assert s["rounds_log"][0]["sent_to"] == ["python_dev#1", "test_writer#1"] and s["status"] == "approved"


def test_same_failures_again_ask_the_test_owner_too(tmp_path):
    from crew.scripted import ANSWERS

    class Useless(ScriptedProvider):      # the code owner "fixes" it by rewriting the same bug
        def text(self, role, system, prompt, meta=None):
            if role == "python_dev" and (meta or {}).get("fix"):
                return ANSWERS[("core", False)]
            return super().text(role, system, prompt, meta)
    prov = Useless()
    app, config = run_team(tmp_path, provider=prov)
    s = app.get_state(config).values
    log = s["rounds_log"]
    assert [r["sent_to"] for r in log[:2]] == [["python_dev#1"], ["python_dev#1", "test_writer#1"]]
    tw = [p for p in prov.prompts if p["role"] == "test_writer" and p["meta"]["fix"]]
    assert len(tw) == 1 and "STILL fail" in tw[0]["prompt"] and "contradicts CONTRACT.md" in tw[0]["prompt"]
    assert s["status"] == "failed" and (tmp_path / "failed_project").exists()


def test_planner_retries_when_plan_files_are_not_in_the_contract():
    class Sloppy(ScriptedProvider):
        n = 0
        def json(self, role, schema, system, prompt, meta=None):
            if schema is PlanOut:
                Sloppy.n += 1
                if Sloppy.n == 1:     # first plan invents a flat layout the contract does not have
                    return PlanOut.model_validate({"subtasks": [
                        sub("core", "python_dev", ["core.py"]), sub("tests", "test_writer", ["tests/test_core.py"])]})
            return super().json(role, schema, system, prompt, meta)
    prov = Sloppy()
    skills = load_skills(ROOT / "skills")
    nodes = make_nodes(cfg(), prov, skills, enabled_workers(skills, cfg()), LocalSandbox(), "")
    out = nodes["planner"]({"task": "textstats"})
    plans = [p for p in prov.prompts if p["meta"].get("kind") == "plan"]
    assert Sloppy.n == 2 and "REJECTED" in plans[-1]["prompt"] and "core.py" in plans[-1]["prompt"]
    assert "textstats/core.py" in [f for s in out["subtasks"] for f in s["files"]]


# ---- 6. step-through -----------------------------------------------------------
def test_pause_before_a_node_and_resume(tmp_path):
    app = build_graph(cfg(), provider=ScriptedProvider(), sandbox=sandbox(), interrupt_before=["tester"])
    config = {"configurable": {"thread_id": str(uuid.uuid4())}, "recursion_limit": 100}
    app.invoke({"task": "t", "out_dir": str(tmp_path), "auto_approve": True}, config)
    snap = app.get_state(config)
    assert snap.next == ("tester",) and "textstats/core.py" in snap.values["files"]
    assert "test_result" not in snap.values and snap.values["contract"]
    app.invoke(None, config)                                  # Enter: continue
    snap = app.get_state(config)
    assert snap.next == ("tester",) and snap.values["round"] == 2        # paused again, in the fix round
    app.invoke(None, config)
    assert app.get_state(config).values["status"] == "approved"


def test_unknown_pause_node_is_refused():
    with pytest.raises(ValueError, match="unknown node"):
        build_graph(cfg(), provider=ScriptedProvider(), sandbox=LocalSandbox(), interrupt_before=["nope"])


def test_cli_pause_and_show_state(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CREW_LLM", "scripted")
    if docker_image() is None:
        monkeypatch.setenv("CREW_SANDBOX", "local")
    answers = iter(["", "q"])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    crew_run.main(["--task", "textstats", "--yes", "--pause-before", "wave2", "tester", "--show-state",
                   "--out", str(tmp_path)])
    out = capsys.readouterr().out
    assert "paused before: wave2" in out and "paused before: tester" in out and "stopped; nothing was exported" in out
    assert "textstats/core.py" in out and "python_dev#1" in out and "contract:" in out and "contract examples:" in out
    with pytest.raises(SystemExit):
        crew_run.main(["--task", "x", "--pause-before", "nope"])


# ---- 7. --repo -----------------------------------------------------------------
def make_repo(tmp_path):
    repo = tmp_path / "myrepo"
    for rel, data in {"README.md": "# old readme\n", "notes.txt": "keep me\n", ".git/config": "[core]\n",
                      "venv/lib/x.py": "x = 1\n", "data/big.txt": "1,2,3\n", "people.csv": "a,b\n",
                      ".env": "TOKEN=abcdef123456\n", "pkg/__pycache__/m.pyc": "zz"}.items():
        f = repo / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(data, encoding="utf-8")
    (repo / "logo.png").write_bytes(b"\x89PNG\0\0binary")
    return repo


def digest(folder):
    return {str(p.relative_to(folder)): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def test_load_repo_skips_git_venv_data_binaries_and_secrets(tmp_path):
    files, skipped = load_repo(make_repo(tmp_path))
    assert sorted(files) == ["README.md", "notes.txt"]
    assert sum(skipped.values()) >= 6
    with pytest.raises(ValueError):
        load_repo(tmp_path / "missing")


def test_repo_run_writes_result_and_diff_to_output_never_in_place(tmp_path):
    repo = make_repo(tmp_path)
    before = digest(repo)
    base, _ = load_repo(repo)
    out = tmp_path / "out"
    app, config = run_team(out, extra={"files": base, "base_files": dict(base), "repo": str(repo.resolve())})
    s = app.get_state(config).values
    assert s["status"] == "approved"
    assert digest(repo) == before                                           # the original is untouched
    assert (out / "project" / "notes.txt").read_text(encoding="utf-8") == "keep me\n"   # original files carried over
    assert "word_count" in (out / "project" / "textstats" / "core.py").read_text(encoding="utf-8")
    diff = (out / "changes.diff").read_text(encoding="utf-8")
    assert "--- a/README.md" in diff and "+++ b/README.md" in diff and "-# old readme" in diff
    assert "--- /dev/null" in diff and "+++ b/textstats/core.py" in diff
    assert "a/notes.txt" not in diff and "b/notes.txt" not in diff and ".env" not in diff   # unchanged files: no diff


# ---- contract_checker (code, not a model) -----------------------------------------
NL = chr(10)
EX_CONTRACT = NL.join(["# C", "## Examples", "```python", ">>> from textstats import word_count, top_words",
                       '>>> word_count("a  b")', "2", ">>> top_words('b a b', 1)", '[("b", 2)]', "```", "- prose", ""])


def test_extract_examples_takes_only_the_doctest_blocks():
    ex = extract_examples(EX_CONTRACT)
    assert ex.startswith(">>> from textstats import") and "prose" not in ex and "```" not in ex
    assert extract_examples("# no examples here") == ""


def test_contract_examples_run_in_the_sandbox_and_compare_literals():
    from crew.scripted import ANSWERS
    from crew.files import parse_files
    good = {**parse_files(ANSWERS[("core", False)].replace('len(text.strip().split(" ")) if text.strip() else 0', "len(text.split())"))}
    bad = parse_files(ANSWERS[("core", False)])
    box = sandbox()
    res, _, _ = run_checks(EX_CONTRACT, good, box)
    assert res["ran"] and res["ok"] and res["tries"] == 3 and "3/3" in res["note"]     # [("b", 2)] == [('b', 2)]
    res, _, _ = run_checks(EX_CONTRACT, bad, box)
    assert res["ok"] is False and res["failed"][0]["src"] == 'word_count("a  b")' and res["failed"][0]["got"] == "3"
    res, _, _ = run_checks("# nothing", good, box)
    assert res["ran"] is False and "no >>> examples" in res["note"]


def test_broken_examples_are_not_ground_truth():
    out = "CONTRACT_JSON " + '{"tries": 2, "failures": [{"line": 2, "src": "x", "kind": "exception", "exc": "NameError", "msg": "x"}]}'
    res = parse_run(out)
    assert res["ok"] is True and res["broken"] and res["failed"] == [] and "ignored" in res["note"]
    assert parse_run("Traceback: boom")["ran"] is False
    nofile = "CONTRACT_JSON " + '{"tries": 1, "failures": [{"line": 2, "src": "clean(1)", "kind": "exception", "exc": "ValueError", "msg": "Input file does not exist"}]}'
    res = parse_run(nofile)                       # an example that needs a file it never created is not ground truth
    assert res["ok"] is True and len(res["broken"]) == 1


def test_arbitrate_only_flips_assertions_about_covered_functions():
    from crew.triage import Issue
    a = Issue("code", "t1", "assert word_count(x) == 3", "assertion failed: the code does not do what the test expects",
              ["m.py"], ["tests/t.py"])
    b = Issue("code", "t2", "assert other(x) == 3", "assertion failed: the code does not do what the test expects",
              ["m.py"], ["tests/t.py"])
    c = Issue("code", "t3", "KeyError in word_count()", "KeyError raised in m.py", ["m.py"], ["tests/t.py"])
    ok = {"ran": True, "ok": True, "names": ["word_count"]}
    out = arbitrate([a, b, c], ok)
    assert [i.kind for i in out] == ["test", "code", "code"] and out[0].header == "test_arbitrated"
    assert [i.kind for i in arbitrate([a], {"ran": True, "ok": False, "names": ["word_count"]})] == ["code"]
    assert [i.kind for i in arbitrate([a], {"ran": False, "ok": None})] == ["code"]


def test_contract_failure_beats_green_tests_and_goes_to_the_code_owner(tmp_path):
    from crew.scripted import ANSWERS

    class WeakTests(ScriptedProvider):      # tests that pass on the buggy code: only the contract notices
        def text(self, role, system, prompt, meta=None):
            if role == "test_writer":
                return NL.join(["### tests/test_core.py", "```python", "from textstats.core import word_count", "",
                                "def test_simple():", '    assert word_count("a b") == 2', "```"])
            return super().text(role, system, prompt, meta)
    prov = WeakTests()
    app, config = run_team(tmp_path, provider=prov)
    s = app.get_state(config).values
    assert "passed" in s["rounds_log"][0]["tests"] and s["rounds_log"][0]["passed"]            # tests were green...
    assert s["rounds_log"][0]["sent_to"] == ["python_dev#1"] and s["status"] == "approved"     # ...the contract was not
    fix = next(p for p in prov.prompts if p["meta"].get("fix"))
    assert fix["role"] == "python_dev" and "ground truth" in fix["prompt"] and 'word_count("hello   world ")' in fix["prompt"]
    assert "3/4 contract examples pass" in (tmp_path / "rounds" / "r1" / "result.md").read_text(encoding="utf-8")
    assert (tmp_path / "rounds" / "r1" / "contract_check.txt").exists()


def test_a_test_that_contradicts_passing_contract_examples_gets_the_feedback(tmp_path):
    from crew.scripted import ANSWERS
    good_core = ANSWERS[("core", False)].replace('len(text.strip().split(" ")) if text.strip() else 0', "len(text.split())")
    wrong_tests = ANSWERS[("tests", False)].replace('assert word_count("hello world") == 2', 'assert word_count("hello world") == 3')

    class Arbitrated(ScriptedProvider):
        def text(self, role, system, prompt, meta=None):
            meta = meta or {}
            if role == "python_dev" and "core" in meta.get("subtasks", []) and not meta.get("fix"):
                return good_core + NL + NL + super().text(role, system, prompt, {**meta, "subtasks": ["cli"]})
            if role == "test_writer":
                self.prompts.append({"role": role, "meta": meta, "system": system, "prompt": prompt})
                return ANSWERS[("tests", False)] if meta.get("fix") else wrong_tests
            return super().text(role, system, prompt, meta)
    prov = Arbitrated()
    app, config = run_team(tmp_path, provider=prov)
    s = app.get_state(config).values
    assert s["rounds_log"][0]["contract"].startswith("4/4")                 # the code satisfies every example
    assert s["rounds_log"][0]["sent_to"] == ["test_writer#1"]               # so the TEST gets the feedback, first
    fixes = [p for p in prov.prompts if p["meta"].get("fix")]
    assert [p["role"] for p in fixes] == ["test_writer"] and "ground truth" in fixes[0]["prompt"]
    assert s["status"] == "approved" and s["round"] == 2


def test_no_examples_in_the_contract_changes_nothing(tmp_path):
    class NoExamples(ScriptedProvider):
        def text(self, role, system, prompt, meta=None):
            out = super().text(role, system, prompt, meta)
            return out.split("```python")[0] if role == "planner" else out
    app, config = run_team(tmp_path, provider=NoExamples())
    s = app.get_state(config).values
    assert s["contract_result"]["ran"] is False and s["status"] == "approved" and s["round"] == 2


# ---- benchmark ---------------------------------------------------------------------
from crew import bench


def bstate(**kw):
    base = {"status": "failed", "round": 3, "trace": [], "files": FILES, "contract": CONTRACT,
            "test_result": {"passed": False, "summary": "1 failed", "output": ASSERT_OUT}}
    return {**base, **kw}


def test_failure_classes():
    assert bench.failure_class(bstate(status="approved")) == ""
    assert bench.failure_class(bstate()) == "code bug"                                   # assertion about the code
    assert bench.failure_class(bstate(test_result={"passed": False, "summary": "1 failed", "output": TEST_ERR_OUT})) == "test bug"
    assert bench.failure_class(bstate(test_result={"passed": False, "summary": "no tests found", "output": ""})) == "test bug"
    early_cut = [{"agent": "worker", "note": "test_writer#1: wrote nothing, INVALID PYTHON dropped ['tests/t.py']"},
                 {"agent": "fix", "note": ""}, {"agent": "worker", "note": "python_dev#1: wrote ['a.py']"}]
    assert bench.failure_class(bstate(trace=early_cut, test_result={"passed": False, "summary": "no tests found",
                                                                    "output": ""})) == "cut-off file"      # cause is older than the last round
    assert bench.failure_class(bstate(contract_result={"ran": True, "ok": False, "failed": [{"src": "x"}]})) == "contract example"
    assert bench.failure_class(bstate(test_result={"passed": False, "infra_error": True, "output": "", "summary": ""})) == "sandbox error"
    cut = [{"agent": "worker", "note": "test_writer#1: wrote nothing, INVALID PYTHON dropped ['tests/t.py']"}]
    assert bench.failure_class(bstate(trace=cut)) == "cut-off file"                       # beats everything else
    old = cut + [{"agent": "fix", "note": ""}, {"agent": "worker", "note": "python_dev#1: wrote ['a.py']"}]
    assert bench.failure_class(bstate(trace=old)) == "code bug"                           # a cut-off in an EARLIER round does not count
    ok = {"ran": True, "ok": True, "names": ["word_count"]}                              # code passes the contract: the test is wrong
    assert bench.failure_class(bstate(contract_result=ok)) == "test bug"
    assert bench.failure_class(bstate(test_result={"passed": True, "summary": "ok", "output": ""})) == "other"


def test_summary_and_comparison_table():
    rows = [{"task": "t", "config": "a", "passed": "0", "rounds": "3", "seconds": "10", "failure": "cut-off file"},
            {"task": "t", "config": "a", "passed": "0", "rounds": "3", "seconds": "20", "failure": "cut-off file"},
            {"task": "t", "config": "a", "passed": "1", "rounds": "2", "seconds": "30", "failure": ""},
            {"task": "t", "config": "b", "passed": "1", "rounds": "1", "seconds": "5", "failure": ""}]
    a, b = bench.summarize(rows)
    assert (a["config"], a["passed"], a["runs"], a["avg_rounds"], a["avg_seconds"]) == ("a", 1, 3, 8 / 3, 20)
    assert a["top_failure"] == "cut-off file (2/2)" and b["top_failure"] == "-"
    table = bench.format_summary([a, b])
    assert "1/3 = 33%" in table and "cut-off file (2/2)" in table and "1/1 = 100%" in table


def test_configs_default_baseline_and_coder(monkeypatch):
    from crew.llm import get_provider
    monkeypatch.setenv("CREW_LLM", "ollama")
    configs = bench.load_configs()
    assert {"default", "repeat_penalty", "baseline", "coder"} <= set(configs)
    default = bench.merge(cfg(), configs["default"])
    assert default == cfg() and get_provider(default).options["test_writer"] == {"num_predict": 4096, "repeat_penalty": 1.1}
    assert get_provider(default)._llm("python_dev").repeat_penalty == 1.1 and get_provider(default)._llm("python_dev").num_ctx == 8192
    assert bench.merge(cfg(), configs["repeat_penalty"]) == default          # same settings, old name
    base = bench.merge(cfg(), configs["baseline"])                          # the old default: no penalty, but still merged
    assert base["skills"]["python_dev"]["num_predict"] == 4096
    assert get_provider(base).options["python_dev"] == {"num_predict": 4096} and "planner" not in get_provider(base).options
    coder = get_provider(bench.merge(cfg(), configs["coder"]))
    assert coder._llm("python_dev").model == coder._llm("test_writer").model == "qwen2.5-coder:7b"
    assert coder._llm("planner").model == coder._llm("reviewer").model == "qwen3:8b"   # planner/reviewer stay on qwen3
    assert coder._llm("python_dev").num_ctx == coder._llm("planner").num_ctx == 8192   # num_ctx never differs
    assert get_provider(default)._llm("python_dev").model == "qwen3:8b"                 # a coder model is never the default


def test_planner_keeps_a_given_human_contract():
    given = (ROOT / "examples" / "contracts" / "textstats.md").read_text(encoding="utf-8")
    prov = ScriptedProvider()
    skills = load_skills(ROOT / "skills")
    nodes = make_nodes(cfg(), prov, skills, enabled_workers(skills, cfg()), LocalSandbox(), "")
    out = nodes["planner"]({"task": "textstats", "contract": given})
    assert out["contract"] == given.strip() and "human-approved" in out["note"]
    assert not [p for p in prov.prompts if p["meta"].get("kind") == "contract"]         # the planner wrote none


def test_bench_runs_with_the_human_contract_and_writes_results(tmp_path, capsys):
    res = tmp_path / "results.csv"
    assert bench.main(["--tasks", "textstats", "--runs", "2", "--config", "baseline"], provider=ScriptedProvider(),
                      sandbox=sandbox(), results=res, runs_dir=tmp_path / "runs") == 0
    rows = bench.read_rows(res)
    assert [r["passed"] for r in rows] == ["1", "1"] and {r["contract"] for r in rows} == {"human"}
    assert {r["rounds"] for r in rows} == {"1"} and {r["failure"] for r in rows} == {""}   # fixed by the early fix, before wave 2
    assert rows[0]["config"] == "baseline" and rows[0]["task"] == "textstats" and float(rows[0]["seconds"]) >= 0
    out = capsys.readouterr().out
    assert "2/2 = 100%" in out and "run 1/2: PASS" in out
    assert (Path(rows[0]["out_dir"]) / "rounds" / "r1" / "pytest_output.txt").exists()
    # a second config appends to the same file; --report compares them
    bench.main(["--tasks", "textstats", "--runs", "1", "--config", "repeat_penalty"], provider=ScriptedProvider(),
               sandbox=sandbox(), results=res, runs_dir=tmp_path / "runs")
    capsys.readouterr()
    bench.main(["--report"], results=res)
    table = capsys.readouterr().out
    assert "baseline" in table and "repeat_penalty" in table and "2/2 = 100%" in table and "1/1 = 100%" in table
    bench.main(["--report", "--config", "repeat_penalty"], results=res)
    assert "baseline" not in capsys.readouterr().out


def test_bench_reports_the_most_common_failure(tmp_path, capsys):
    from crew.scripted import ANSWERS

    class NeverFixes(ScriptedProvider):      # the code owner keeps the bug: every run fails on the contract example
        def text(self, role, system, prompt, meta=None):
            if role == "python_dev" and (meta or {}).get("fix"):
                return ANSWERS[("core", False)]
            return super().text(role, system, prompt, meta)
    res = tmp_path / "r.csv"
    bench.main(["--tasks", "textstats", "--runs", "2", "--config", "baseline"], provider=NeverFixes(), sandbox=sandbox(),
               results=res, runs_dir=tmp_path / "runs")
    rows = bench.read_rows(res)
    assert [r["passed"] for r in rows] == ["0", "0"] and {r["failure"] for r in rows} == {"contract example"}
    assert {r["rounds"] for r in rows} == {"3"} and "contract example (2/2)" in capsys.readouterr().out


def test_bench_rejects_unknown_config_and_task(tmp_path):
    with pytest.raises(SystemExit):
        bench.main(["--tasks", "textstats", "--config", "nope"], results=tmp_path / "r.csv")
    with pytest.raises(SystemExit):
        bench.main(["--tasks", "nope", "--config", "baseline"], results=tmp_path / "r.csv")
    with pytest.raises(SystemExit):
        bench.main(["--tasks", "textstats"], results=tmp_path / "r.csv")                 # --config is required


def test_human_contracts_exist_and_are_runnable_doctests():
    for task in ("textstats", "csv_cleaner"):
        text = (ROOT / "examples" / "contracts" / f"{task}.md").read_text(encoding="utf-8")
        assert extract_examples(text).count(">>>") >= 8 and "## Package layout" in text and len(text) < 5500


# ---- benchmark: context-budget log --------------------------------------------------
def test_limit_hit_attributes_the_cut_off_to_the_right_limit():
    base = {"prompt_tokens": 3000, "answer_tokens": 900, "truncated": False, "invalid_files": 0, "num_predict": 4096}
    assert bench.limit_hit(base) == ""
    assert bench.limit_hit({**base, "prompt_tokens": 6500, "answer_tokens": 1692, "truncated": True}) == "ctx"          # window full
    assert bench.limit_hit({**base, "answer_tokens": 4096, "truncated": True}) == "num_predict"                         # loop hit the cap
    assert bench.limit_hit({**base, "invalid_files": 1}) == "invalid-python"
    assert bench.limit_hit({**base, "answer_tokens": 500, "truncated": True}) == "other-length"


def test_bench_logs_tokens_and_cutoffs_per_call(tmp_path, capsys):
    class Squeezed(ScriptedProvider):       # reports token counts; the test writer's first answer fills the window
        def text(self, role, system, prompt, meta=None):
            out = super().text(role, system, prompt, meta)
            if meta is not None:
                first_tests = role == "test_writer" and not meta.get("retry") and not meta.get("fix")
                meta.update(prompt_tokens=6600 if first_tests else 2500, answer_tokens=1592 if first_tests else 700,
                            truncated=first_tests, num_predict=4096)
            return out
    res = tmp_path / "results.csv"
    bench.main(["--tasks", "textstats", "--runs", "1", "--config", "baseline"], provider=Squeezed(), sandbox=sandbox(),
               results=res, runs_dir=tmp_path / "runs")
    row = bench.read_rows(res)[0]
    assert row["cutoff_any"] == "1" and row["truncated_calls"] == "1" and int(row["max_ctx_tok"]) == 6600 + 1592
    assert int(row["max_prompt_tok"]) == 6600 and int(row["calls"]) >= 5
    calls = bench.read_rows(tmp_path / "calls.csv")
    cut = [c for c in calls if c["limit_hit"]]
    assert [(c["skill"], c["limit_hit"]) for c in cut] == [("test_writer", "ctx")]
    assert {"worker", "round", "prompt_tokens", "answer_tokens", "ctx_tokens", "tokens_estimated"} <= set(calls[0])
    out = capsys.readouterr().out
    assert "CONTEXT BUDGET" in out and "test_writer" in out and "ctx x1" in out and "cut-off calls 1" in out
    bench.main(["--report"], results=res)
    assert "CONTEXT BUDGET" in capsys.readouterr().out


def test_without_model_token_counts_they_are_estimated_and_flagged(tmp_path, capsys):
    res = tmp_path / "r.csv"
    bench.main(["--tasks", "textstats", "--runs", "1", "--config", "baseline"], provider=ScriptedProvider(),
               sandbox=sandbox(), results=res, runs_dir=tmp_path / "runs")
    calls = bench.read_rows(tmp_path / "calls.csv")
    assert calls and all(c["tokens_estimated"] == "True" for c in calls) and int(calls[0]["prompt_tokens"]) > 0
    assert "estimated as chars/4" in capsys.readouterr().out


# ---- every file of the contract has an owner (the missing __init__.py bug) ---------------
def test_contract_files_are_read_from_the_package_layout():
    from crew.plan import contract_files
    text = (ROOT / "examples" / "contracts" / "csv_cleaner.md").read_text(encoding="utf-8")
    assert contract_files(text) == ["csvclean/__init__.py", "csvclean/core.py", "csvclean/cli.py",
                                    "tests/test_core.py", "tests/test_cli.py", "README.md"]
    assert contract_files("## Public API" + chr(10) + "- `x/y.py`: not layout") == []


def test_uncovered_contract_files_get_an_owner():
    from crew.plan import cover_contract_files
    contract = (ROOT / "examples" / "contracts" / "textstats.md").read_text(encoding="utf-8")
    plan = [sub("core", "python_dev", ["textstats/core.py"]), sub("cli", "python_dev", ["textstats/cli.py"]),
            sub("tests", "test_writer", ["tests/test_core.py"]), sub("docs", "docs_writer", [])]
    subs, notes = cover_contract_files(plan, contract)
    owner = {f: s["id"] for s in subs for f in s["files"]}
    assert owner["textstats/__init__.py"] == "core"            # same folder, a code subtask
    assert owner["tests/test_cli.py"] == "tests" and owner["README.md"] == "docs"
    assert "textstats/__init__.py" in next(s for s in subs if s["id"] == "core")["instructions"]
    assert len(notes) == 3
    again, notes2 = cover_contract_files(subs, contract)        # idempotent
    assert notes2 == []


def test_planner_adds_the_init_file_the_model_left_out():
    class NoInit(ScriptedProvider):
        def json(self, role, schema, system, prompt, meta=None):
            if schema is PlanOut:
                return PlanOut.model_validate({"subtasks": [
                    sub("core", "python_dev", ["textstats/core.py"]), sub("cli", "python_dev", ["textstats/cli.py"]),
                    sub("tests", "test_writer", ["tests/test_core.py", "tests/test_cli.py"]),
                    sub("docs", "docs_writer", ["README.md"])]})
            return super().json(role, schema, system, prompt, meta)
    given = (ROOT / "examples" / "contracts" / "textstats.md").read_text(encoding="utf-8")
    skills = load_skills(ROOT / "skills")
    nodes = make_nodes(cfg(), NoInit(), skills, enabled_workers(skills, cfg()), LocalSandbox(), "")
    out = nodes["planner"]({"task": "textstats", "contract": given})
    assert "textstats/__init__.py" in [f for s in out["subtasks"] for f in s["files"]]
    assert "added contract file textstats/__init__.py" in out["note"]


# ---- early contract fix (option 3) ----------------------------------------------------
def test_failing_contract_examples_are_fixed_before_the_test_writers_start(tmp_path):
    prov = ScriptedProvider()
    app, config = run_team(tmp_path, provider=prov, early_contract_fix=True)
    s = app.get_state(config).values
    agents = [t["agent"] for t in s["trace"]]
    assert agents[:15] == ["planner", "contract_review", "staff", "worker", "worker", "integrate", "contract_check",
                           "early_fix", "worker", "integrate", "contract_check", "wave2", "worker", "worker", "integrate"]
    assert s["status"] == "approved" and s["round"] == 1                       # no fix round was needed at all
    early = next(p for p in prov.prompts if p["meta"].get("fix"))              # the FIRST fix prompt...
    assert early["role"] == "python_dev" and "ground truth" in early["prompt"] and 'word_count("hello   world ")' in early["prompt"]
    assert "expected: 2" in early["prompt"] and "got: 4" in early["prompt"]    # ...carries the failing example text
    tw = next(p for p in prov.prompts if p["role"] == "test_writer")
    assert "len(text.split())" in tw["prompt"] and 'split(" ")' not in tw["prompt"]     # tests see the REPAIRED code
    assert [r["contract"] for r in s["rounds_log"]] == ["4/4 contract examples pass"]


def test_early_fix_runs_at_most_once_per_round(tmp_path):
    from crew.scripted import ANSWERS

    class NeverFixes(ScriptedProvider):
        def text(self, role, system, prompt, meta=None):
            if role == "python_dev" and (meta or {}).get("fix"):
                return ANSWERS[("core", False)]
            return super().text(role, system, prompt, meta)
    app, config = run_team(tmp_path, provider=NeverFixes(), early_contract_fix=True)
    s = app.get_state(config).values
    agents = [t["agent"] for t in s["trace"]]
    assert s["status"] == "failed" and s["round"] == 3
    assert agents.count("early_fix") == 3 and agents.count("contract_check") == 6          # one early fix per round, then on
    assert agents.count("wave2") == 2          # round 1, and round 3 when "same tests fail again" also asks the test owner


def test_early_fix_can_be_switched_off(tmp_path):
    app, config = run_team(tmp_path)                       # the helper pins early_contract_fix: false
    assert "early_fix" not in [t["agent"] for t in app.get_state(config).values["trace"]]
