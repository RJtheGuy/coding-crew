"""Who should fix a failure? Read the pytest output and decide: the code owner or the test owner.

Rules (the order matters):
1. Collection errors and errors raised INSIDE a test file (NameError in a test,
   missing fixture, bad import in the test) -> the TEST owner.
   Exceptions, because the test writer could not fix them without breaking the contract:
   - the error comes from a non-test file (e.g. SyntaxError in the code) -> the CODE owner
   - the test imports a name/module that CONTRACT.md defines but the code lacks -> the CODE owner
2. Assertion failures (assert, pytest.raises not raised) and exceptions raised in
   code -> the CODE owner first.
3. contract_check.py runs the contract's examples first: failing examples go to the code owner, and when
   the code passes them all, assertion failures about covered functions go to the TEST owner first.
4. Stalled: if the last fix round changed nothing, or the same tests still fail, both sides are asked next round.
   The test owner may then change a test, but only if it contradicts CONTRACT.md.
"""
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath

HEADER = re.compile(r"^_{3,} (.+?) _{3,}$")
BANNER = re.compile(r"^={3,} (.+?) ={3,}$")
FRAME = re.compile(r"^(\S+\.py):(\d+):?(?: (\w+))?")      # "path.py:12: AssertionError" or "path.py:12: in func"
EXC = re.compile(r"^E\s+(\w+(?:Error|Exception|Exit|Warning)|assert|Failed)(?!\w)")
SYNTAX_FILE = re.compile(r'^E\s+File "([^"]+)", line \d+')
ASSERTION_LIKE = {"assert", "AssertionError", "Failed"}   # "Failed" = pytest.raises did not raise
TEST_SKILL = "test_writer"


@dataclass
class Issue:
    kind: str                       # "code" | "test"
    title: str                      # what failed, e.g. "tests/test_a.py::test_x"
    text: str                       # the pytest section (clipped)
    why: str                        # one-line reason for the routing
    code_paths: list[str] = field(default_factory=list)   # code files implicated
    test_paths: list[str] = field(default_factory=list)   # test files involved
    header: str = ""                # which instruction text the owner gets (default: its kind); see route()
    code_paths_secondary: list[str] = field(default_factory=list)   # code to ask too if the test owner stalls


def is_test_path(path: str) -> bool:
    p = PurePosixPath(path)
    return (p.name.startswith("test_") or p.name.endswith("_test.py") or p.name == "conftest.py"
            or "tests" in p.parts[:-1])


def _known(token: str, paths: set[str]) -> str | None:
    """Map a path printed by pytest (relative or absolute, maybe with backslashes) to a project file."""
    token = token.replace("\\", "/")
    if token.startswith("./"):
        token = token[2:]
    best = None
    for p in paths:
        if token == p or token.endswith("/" + p):
            if best is None or len(p) > len(best):
                best = p
    return best


def _in_contract(name: str, contract: str) -> bool:
    return bool(name) and re.search(rf"(?<![\w]){re.escape(name)}(?![\w])", contract) is not None


def _module_candidates(module: str) -> list[str]:
    base = module.replace(".", "/")
    return [base + ".py", base + "/__init__.py"]


def _sections(output: str) -> list[tuple[str, list[str]]]:
    out, title, lines = [], None, []
    for line in output.splitlines():
        h = HEADER.match(line)
        if h or BANNER.match(line):
            if title is not None:
                out.append((title, lines))
            title, lines = (h.group(1) if h else None), []
        elif title is not None:
            lines.append(line)
    if title is not None:
        out.append((title, lines))
    return out


def _imported_code(test_path: str, files: dict[str, str]) -> list[str]:
    found = []
    for mod in re.findall(r"^\s*(?:from|import)\s+([\w.]+)", files.get(test_path, ""), re.M):
        for cand in _module_candidates(mod):
            if cand in files and not is_test_path(cand) and cand not in found:
                found.append(cand)
    return found


def classify(output: str, files: dict[str, str], contract: str = "") -> list[Issue]:
    """One Issue per failing test / collection error in the pytest output."""
    paths = set(files)
    issues: list[Issue] = []
    for title, lines in _sections(output):
        text = "\n".join(lines).strip()
        clipped = text if len(text) <= 1400 else text[:500] + "\n  [...]\n" + text[-800:]
        exc, frames = "", []                  # frames: project files in the traceback, outermost first
        for ln in lines:
            norm = ln.replace("\\", "/")
            m, f = FRAME.match(norm), SYNTAX_FILE.match(norm)
            token = m.group(1) if m else (f.group(1) if f else None)
            hit = _known(token, paths) if token else None
            if hit:
                frames.append(hit)
            if m and m.group(3) and m.group(3) != "in":
                exc = m.group(3)              # the final frame names the exception
        if not exc:
            exc = next((EXC.match(ln).group(1) for ln in reversed(lines) if EXC.match(ln)), "")
        deepest = frames[-1] if frames else None
        collecting = re.match(r"ERROR collecting (\S+)", title)
        setup = re.match(r"ERROR at (?:setup|teardown) of (\S+)", title)
        test_file = (_known(collecting.group(1), paths) if collecting else None) or \
                    next((f for f in frames if is_test_path(f)), None)
        name = title if not collecting else f"collecting {collecting.group(1)}"
        tpaths = [test_file] if test_file else []

        if collecting or setup:
            msg = next((ln for ln in reversed(lines) if EXC.match(ln)), "")
            missing_name = re.search(r"cannot import name '(\w+)' from '([\w.]+)'", msg)
            missing_mod = re.search(r"No module named '([\w.]+)'", msg)
            if missing_name and _in_contract(missing_name.group(1), contract):
                issues.append(Issue("code", name, clipped,
                                    f"test imports {missing_name.group(1)!r}, which CONTRACT.md defines but the code lacks",
                                    _module_candidates(missing_name.group(2))[:1], tpaths))
            elif missing_mod and (_in_contract(missing_mod.group(1), contract)
                                  or any(_in_contract(c, contract) for c in _module_candidates(missing_mod.group(1)))):
                issues.append(Issue("code", name, clipped,
                                    f"module {missing_mod.group(1)!r} is in CONTRACT.md but does not exist",
                                    _module_candidates(missing_mod.group(1))[:1], tpaths))
            elif deepest and not is_test_path(deepest):
                issues.append(Issue("code", name, clipped, f"error raised inside {deepest}", [deepest], tpaths))
            else:
                issues.append(Issue("test", name, clipped,
                                    "collection/setup error in the test file" if collecting else "fixture/setup error in the test file",
                                    [], tpaths))
            continue

        if exc in ASSERTION_LIKE and not (deepest and not is_test_path(deepest)):
            implicated = _imported_code(test_file, files) if test_file else []
            issues.append(Issue("code", name, clipped, "assertion failed: the code does not do what the test expects",
                                implicated, tpaths))
        elif deepest and is_test_path(deepest):
            issues.append(Issue("test", name, clipped, f"{exc or 'error'} raised inside the test file {deepest}",
                                [], [deepest]))
        else:
            issues.append(Issue("code", name, clipped, f"{exc or 'error'} raised in {deepest or 'the code'}",
                                [deepest] if deepest else [], tpaths))
    return issues


def route(issues: list[Issue], owners: dict[str, str], team: list[dict], stalled: bool = False,
          summary: str = "") -> tuple[dict[str, str], list[str]]:
    """Issues -> {worker: feedback text}, plus a short log of routing decisions."""
    code_workers = [m["worker"] for m in team if m.get("wave", 1) == 1]
    test_workers = [m["worker"] for m in team if m["skill"] == TEST_SKILL]
    fb: dict[str, list[str]] = {}
    log: list[str] = []

    def add(worker: str, issue: Issue, role: str):
        header = {
            "code": "These tests FAIL. The tests are right unless they contradict CONTRACT.md: change YOUR CODE so "
                    "the behaviour matches CONTRACT.md and the tests. Do not rename anything CONTRACT.md names.",
            "test": "There is an ERROR in YOUR TEST FILE (not an assertion about the code). Fix that error. Do NOT "
                    "change what a test expects unless it contradicts CONTRACT.md.",
            "contract": "An executable example in CONTRACT.md FAILS on your code. The contract examples are the "
                        "ground truth: change YOUR CODE so every example gives exactly the expected result. Keep "
                        "the names and signatures CONTRACT.md lists.",
            "test_arbitrated": "The CODE passes every executable example in CONTRACT.md, so the code is the ground "
                               "truth here. These tests disagree with it. If a test contradicts an example in "
                               "CONTRACT.md or is simply wrong, fix the TEST. If you are sure the test is right, "
                               "answer NO CHANGES.",
            "test_second": "These tests STILL fail after the developer's fix attempt. Check each failing test "
                           "against CONTRACT.md and for mistakes in the test itself (bad fixture data, wrong "
                           "expectation): if the test contradicts CONTRACT.md or is wrong, fix the test; "
                           "otherwise answer NO CHANGES.",
            "code_second": "These tests STILL fail after the test owner's fix attempt. If the code does not follow "
                           "CONTRACT.md or the failing test, change YOUR CODE; otherwise answer NO CHANGES.",
        }[role]
        block = f"[{issue.title}] {issue.why}\n{issue.text}"
        parts = fb.setdefault(worker, [])
        if header not in parts:          # each kind of instruction once, right before its first failure
            parts.append(header)
        parts.append(block)

    for i in issues:
        primary = i.kind
        code_paths = i.code_paths or i.code_paths_secondary
        code_targets = sorted({owners[p] for p in code_paths if p in owners}) or code_workers
        test_targets = sorted({owners[p] for p in i.test_paths if p in owners}) or test_workers
        targets = code_targets if primary == "code" else test_targets
        log.append(f"{i.title}: {primary} owner {targets} ({i.why})")
        for w in targets:
            add(w, i, i.header or primary)
        if stalled and i.header != "contract":
            other = test_targets if primary == "code" else code_targets
            for w in other:
                if w not in targets:
                    add(w, i, "test_second" if primary == "code" else "code_second")
                    log.append(f"  stalled: also asking {w}")
    text = {}
    for w, parts in fb.items():
        body = "\n\n".join(parts)
        text[w] = (f"Tests: {summary}\n" if summary else "") + (body if len(body) <= 3500 else body[:3500] + "\n[...cut]")
    return text, log
