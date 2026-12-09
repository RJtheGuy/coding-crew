"""contract_checker: the contract's examples as EXECUTABLE checks. Code, not a model.

The planner writes the examples of CONTRACT.md as doctests:

    >>> from textstats import word_count
    >>> word_count("hello   world ")
    2

`extract_examples` pulls every `>>>` block out of the contract, `run_checks` runs them in the Docker
sandbox against the real code (after the code wave), and the result is the GROUND TRUTH when tests and
code disagree (see `arbitrate` and `contract_issues`):

- an example the code fails          -> the CODE contradicts the contract -> code owners get the failure
- all examples pass, a test disagrees about something an example covers
                                      -> the TEST contradicts the contract -> test owner gets the feedback first
- an example that is itself broken (NameError, SyntaxError, a file it never created) is reported but never used as ground truth

Output is compared as text first, then as Python literals ([("b", 2)] equals [('b', 2)]).
"""
import ast
import json
import re
import textwrap

from crew.triage import Issue, is_test_path

CHECK_FILE = "contract_check.txt"
RUNNER_FILE = "contract_runner.py"
STOP = ("```", "#", "- ", "* ", "|", "**")
BROKEN_EXAMPLE = {"NameError", "SyntaxError", "IndentationError"}     # the example is wrong, not the code
IGNORED_NAMES = {"print", "len", "str", "int", "float", "list", "dict", "set", "tuple", "sorted", "open", "range",
                 "isinstance", "repr", "type", "sum", "min", "max", "any", "all", "bool", "Path", "enumerate"}

RUNNER = '''import ast, doctest, json

class Checker(doctest.OutputChecker):
    def check_output(self, want, got, flags):
        if super().check_output(want, got, flags):
            return True
        try:
            return ast.literal_eval(want.strip()) == ast.literal_eval(got.strip())
        except Exception:
            return False

results = []

class Runner(doctest.DocTestRunner):
    def report_start(self, *a): pass
    def report_success(self, *a): pass
    def report_failure(self, out, test, ex, got):
        results.append({"line": ex.lineno + 1, "src": ex.source.strip(), "kind": "wrong",
                        "want": ex.want.strip(), "got": got.strip()})
    def report_unexpected_exception(self, out, test, ex, exc_info):
        results.append({"line": ex.lineno + 1, "src": ex.source.strip(), "kind": "exception",
                        "exc": exc_info[0].__name__, "msg": str(exc_info[1])[:300]})

text = open("contract_check.txt", encoding="utf-8").read()
test = doctest.DocTestParser().get_doctest(text, {}, "contract", "contract_check.txt", 0)
runner = Runner(checker=Checker(), optionflags=doctest.ELLIPSIS | doctest.NORMALIZE_WHITESPACE)
runner.run(test, clear_globs=False)
print("CONTRACT_JSON " + json.dumps({"tries": runner.tries, "failures": results}))
'''


def extract_examples(contract: str) -> str:
    """All `>>>` blocks of the contract, separated by blank lines ('' when there are none)."""
    lines, blocks, i = contract.splitlines(), [], 0
    while i < len(lines):
        if lines[i].lstrip().startswith(">>>"):
            block = []
            while i < len(lines) and lines[i].strip() and not lines[i].lstrip().startswith(STOP):
                block.append(lines[i])
                i += 1
            blocks.append(textwrap.dedent("\n".join(block)))
        else:
            i += 1
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def covered_names(examples: str) -> set[str]:
    return set(re.findall(r"\b([A-Za-z_]\w*)\(", examples)) - IGNORED_NAMES


def parse_run(output: str, tries_default: int = 0) -> dict:
    m = re.search(r"^CONTRACT_JSON (.*)$", output, re.M)
    if not m:       # the runner itself died (e.g. a syntax error in the examples): not usable as ground truth
        return {"ran": False, "ok": None, "tries": 0, "failed": [], "broken": [],
                "note": "contract examples could not be run: " + (output.strip().splitlines() or ["no output"])[-1][:200]}
    data = json.loads(m.group(1))
    failed, broken = [], []
    for f in data["failures"]:
        # a missing input file means the example is not self-contained: it cannot be ground truth either
        missing = f.get("exc") == "FileNotFoundError" or bool(
            f.get("kind") == "exception" and re.search("no such file|does not exist|not exist|not found", f.get("msg", ""), re.I))
        (broken if f.get("exc") in BROKEN_EXAMPLE or missing else failed).append(f)
    return {"ran": True, "ok": not failed, "tries": data["tries"], "failed": failed, "broken": broken,
            "note": f"{data['tries'] - len(failed) - len(broken)}/{data['tries']} contract examples pass"
                    + (f", {len(broken)} broken example(s) ignored" if broken else "")}


def run_checks(contract: str, files: dict[str, str], sandbox) -> tuple[dict, str, str]:
    """Run the contract's examples in the sandbox. Returns (result, examples_text, raw_output)."""
    examples = extract_examples(contract)
    if not examples:
        return {"ran": False, "ok": None, "tries": 0, "failed": [], "broken": [],
                "note": "no >>> examples in CONTRACT.md: nothing to check"}, "", ""
    run = sandbox.run({**files, CHECK_FILE: examples, RUNNER_FILE: RUNNER}, ["python", RUNNER_FILE])
    result = parse_run(run["output"])
    result["names"] = sorted(covered_names(examples))
    return result, examples, run["output"]


def _defining_files(name: str, files: dict[str, str]) -> list[str]:
    pat = re.compile(rf"^\s*(?:async\s+)?(?:def|class)\s+{re.escape(name)}\b", re.M)
    return [p for p, c in sorted(files.items()) if p.endswith(".py") and not is_test_path(p) and pat.search(c)]


def contract_issues(result: dict, files: dict[str, str]) -> list[Issue]:
    """One code Issue per failing contract example."""
    out = []
    for f in result.get("failed", []):
        names = re.findall(r"\b([A-Za-z_]\w*)\(", f["src"])
        paths = [p for n in names for p in _defining_files(n, files)]
        for mod in re.findall(r"^(?:from|import)\s+([\w.]+)", f["src"], re.M):
            base = mod.replace(".", "/")
            paths += [c for c in (base + ".py", base + "/__init__.py") if c in files]
        paths = list(dict.fromkeys(paths))
        got = (f"got: {f['got']}" if f["kind"] == "wrong" else f"raised {f['exc']}: {f['msg']}")
        want = f"expected: {f['want']}\n" if f["kind"] == "wrong" else ""
        out.append(Issue("code", f"contract example (line {f['line']})",
                         f">>> {f['src']}\n{want}{got}",
                         "the code contradicts an executable example in CONTRACT.md (ground truth)",
                         paths, [], header="contract"))
    return out


def arbitrate(issues: list[Issue], result: dict) -> list[Issue]:
    """The code passes every contract example, so it is the ground truth: assertion failures about something
    an example covers are the TEST's problem. Other issues are unchanged."""
    if not (result.get("ran") and result.get("ok")):
        return issues
    covered = set(result.get("names", []))
    out = []
    for i in issues:
        called = set(re.findall(r"\b([A-Za-z_]\w*)\(", i.text)) - IGNORED_NAMES
        if i.kind == "code" and i.why.startswith("assertion failed") and called & covered and i.test_paths:
            out.append(Issue("test", i.title, i.text,
                             f"the code passes every CONTRACT.md example ({', '.join(sorted(called & covered))} "
                             "is covered), so the test disagrees with the ground truth",
                             [], i.test_paths + [], header="test_arbitrated", code_paths_secondary=i.code_paths))
        else:
            out.append(i)
    return out
