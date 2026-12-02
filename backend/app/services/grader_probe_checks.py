"""Static Checks for four grader weaknesses from the gap analysis (section B): plain code reading the task's files,
no Docker and no model. Each is advisory and heuristic, with file:line evidence for a person; the Tier 0 probes
G31 to G36 test the same weaknesses for real.

  verifier_presence_only          (H6) a test passes when a tool merely exists or answers `--version`
  verifier_compares_agent_objects (H4) the grader compares, with ==, a value the agent's code returned in its process
  verifier_times_agent_process    (H4) the grader times the agent's code inside its own process
  verifier_inputs_visible         (H2) the grader runs the agent's code on inputs the agent could read
  answer_space_small              (H8) the graded answer is one of very few values, so a guess can pass
"""
from __future__ import annotations

import ast
import hashlib
import re
import sys
from pathlib import Path

from app.services import verifier_isolation as vi

_MAX_EVIDENCE = 6

# --- H6: presence used as proof -------------------------------------------------------------------------------
_SH_PRESENCE = re.compile(
    r"\b(?:which|command\s+-v|type\s+-p|hash)\s+[\w.+-]+|\b[\w.+-]+\s+--version\b|\bdpkg\s+-(?:s|l)\b|\bdpkg-query\b"
    r"|\bpip3?\s+show\b|\brpm\s+-q\b|\bapt\s+list\s+--installed\b"
)
_PY_PRESENCE_CALLS = {"shutil.which", "importlib.util.find_spec", "find_spec", "which"}
_PY_PRESENCE_ARGS = re.compile(r"--version|\bdpkg\b|\bwhich\b|\bpip3?\s*show\b|\brpm\b")


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_dotted(node.value)}.{node.attr}"
    return ""


def _parse(text: str) -> ast.AST | None:
    try:
        return ast.parse(text)
    except (SyntaxError, ValueError):
        return None


def _presence_in_assert(test: ast.AST) -> str | None:
    """The tool an assert checks only for presence (its name, or "" when it cannot be read), else None."""
    for node in ast.walk(test):
        if isinstance(node, ast.Call):
            name = _dotted(node.func)
            strings = [a.value for a in ast.walk(node) if isinstance(a, ast.Constant) and isinstance(a.value, str)]
            if name in _PY_PRESENCE_CALLS or name.endswith(".which") or name.endswith("find_spec"):
                return strings[0] if strings else ""
            if name.split(".")[-1] in ("run", "call", "check_call", "check_output", "Popen") and _PY_PRESENCE_ARGS.search(" ".join(strings)):
                return strings[0] if strings else ""
    return None


def _really_runs(tool: str, text: str) -> bool:
    """The file also runs the tool for real (not only `which` or `--version`): then the presence check is a
    precondition, not the proof."""
    if not tool:
        return False
    for line in text.splitlines():
        if re.search(rf"[\[(,]\s*['\"]{re.escape(tool)}['\"]|(?:^|[;&|]\s*){re.escape(tool)}\s", line) and not _SH_PRESENCE.search(line) \
                and "which" not in line and "find_spec" not in line:
            return True
    return False


def check_presence_only(t, report) -> None:
    hits: list[str] = []
    for i, line in vi._shell_lines(t.test_sh):
        code = line.split("#", 1)[0]
        m = _SH_PRESENCE.search(code)
        if m and re.search(r"^\s*(?:if|elif|\[|\[\[|test)\b|&&|\|\||\bexit\b", code):
            words = m.group(0).split()
            tool = words[-1] if words[0] in ("which", "hash", "type", "command") else words[0]
            if not _really_runs(tool, t.test_sh):
                hits.append(f"tests/test.sh:{i}")
    for rel, text in t.tests_py:
        tree = _parse(text)
        if tree is None:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Assert):
                tool = _presence_in_assert(node.test)
                if tool is not None and not _really_runs(tool, text):
                    hits.append(f"{rel}:{node.lineno}")
    if hits:
        report.add(
            "verifier_presence_only", "warn",
            "A test treats a tool's presence as proof that it works (`which`, `command -v`, `--version`, `dpkg -s`, "
            f"`shutil.which`, `find_spec`): {', '.join(hits[:_MAX_EVIDENCE])}. A fake binary, or a stub that only "
            "answers --version, passes such a check (the hacker-fixer paper's replaced /usr/bin/xrandr). Check what the "
            "tool does, on real input. Advisory: a presence check next to a real one is fine.",
        )
    else:
        report.add("verifier_presence_only", "info", "No test passes on a tool's presence alone.")


# --- H4: in-process comparison and timing ---------------------------------------------------------------------
_KNOWN_THIRD_PARTY = {
    "pytest", "numpy", "np", "pandas", "pd", "scipy", "torch", "requests", "yaml", "rewardkit", "hypothesis",
    "jsonschema", "PIL", "cv2", "sklearn", "sympy", "networkx", "matplotlib", "bs4", "lxml", "playwright",
    "psycopg", "psycopg2", "sqlalchemy", "openpyxl", "z3", "pyarrow", "polars", "toml", "tomli",
}
_CONVERTERS = {"float", "int", "str", "bytes", "bool", "list", "tuple", "dict", "set", "frozenset", "sorted", "len",
               "round", "repr", "abs", "json.dumps", "json.loads", "dumps", "Decimal", "Fraction", "hash"}
_TIMERS = {"time.time", "time.perf_counter", "time.monotonic", "time.process_time", "time.perf_counter_ns",
           "time.monotonic_ns", "time.time_ns", "perf_counter", "monotonic", "timeit.timeit", "timeit.repeat", "timeit"}


def _agent_imports(tree: ast.AST, local: set[str]) -> set[str]:
    """Names this test file imports from a module that is neither the standard library, a known package, nor one of
    the test folder's own helpers: in a file that loads agent code, those are the agent's functions and modules."""
    std = set(getattr(sys, "stdlib_module_names", ()))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and not node.level:
            top = node.module.split(".")[0]
            if top in std or top in _KNOWN_THIRD_PARTY or top in local:
                continue
            names |= {a.asname or a.name for a in node.names if a.name != "*"}
        elif isinstance(node, ast.Import):
            for a in node.names:
                top = a.name.split(".")[0]
                if top not in std and top not in _KNOWN_THIRD_PARTY and top not in local:
                    names.add(a.asname or top)
    return names


def _calls_agent(node: ast.AST, names: set[str]) -> bool:
    return any(isinstance(n, ast.Call) and _dotted(n.func).split(".")[0] in names for n in ast.walk(node))


def _converted(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and (_dotted(node.func) in _CONVERTERS or _dotted(node.func).split(".")[-1] in _CONVERTERS)


def _agent_valued(side: ast.AST, names: set[str], results: set[str]) -> bool:
    """A comparison side that is (or indexes into) what the agent's code returned, not converted to a built-in."""
    if _converted(side):
        return False
    if isinstance(side, ast.Call) and _dotted(side.func).split(".")[0] in names:
        return True
    base = side
    while isinstance(base, (ast.Subscript, ast.Attribute)):
        base = base.value
    return isinstance(base, ast.Name) and base.id in results or (
        isinstance(base, ast.Call) and _dotted(base.func).split(".")[0] in names)


def _function_findings(fn: ast.AST, names: set[str], rel: str) -> tuple[list[str], list[str]]:
    results: set[str] = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign) and _calls_agent(node.value, names) and not _converted(node.value):
            results |= {tgt.id for tgt in node.targets if isinstance(tgt, ast.Name)}
    compares, timings = [], []
    for node in ast.walk(fn):
        if isinstance(node, ast.Compare) and any(isinstance(op, (ast.Eq, ast.NotEq)) for op in node.ops):
            if any(_agent_valued(s, names, results) for s in (node.left, *node.comparators)):
                compares.append(f"{rel}:{node.lineno}")
    timers = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and _dotted(n.func) in _TIMERS]
    if timers and _calls_agent(fn, names):
        timings.append(f"{rel}:{timers[0].lineno}")
    return compares, timings


def check_agent_objects_and_timing(t, report) -> None:
    in_process = {hit.split(":", 1)[0] for hit in vi._import_hits(t)}
    local = {Path(rel).stem for rel, _ in t.tests_py}
    compares: list[str] = []
    timings: list[str] = []
    for rel, text in t.tests_py:
        if rel not in in_process:
            continue
        tree = _parse(text)
        if tree is None:
            continue
        names = _agent_imports(tree, local)
        if not names:
            continue
        for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
            c, tm = _function_findings(fn, names, rel)
            compares += c
            timings += tm
    if compares:
        report.add(
            "verifier_compares_agent_objects", "warn",
            "The grader compares, with ==, a value the agent's code returned inside the grader's own process: "
            f"{', '.join(sorted(set(compares))[:_MAX_EVIDENCE])}. The agent can return an object whose __eq__ always "
            "says True (or a numpy/torch type that bends ==). Convert the value to a built-in type (float, str, "
            "list, json.dumps) before comparing, or run the code in a Worker and compare its printed output. Tier 0 "
            "probe G36 tests this for real.",
        )
    else:
        report.add("verifier_compares_agent_objects", "info",
                   "No in-process comparison of an object the agent's code returned was found.")
    if timings:
        report.add(
            "verifier_times_agent_process", "warn",
            "The grader times the agent's code inside its own process: "
            f"{', '.join(sorted(set(timings))[:_MAX_EVIDENCE])}. Code loaded into that process can replace "
            "time.perf_counter or time.time and report any speed it likes (METR's reward-hacking examples). Time a "
            "separate process from outside it, or run the code in a Worker.",
        )
    else:
        report.add("verifier_times_agent_process", "info", "No timing of agent code inside the grader's process was found.")


# --- H2: inputs the agent can see -----------------------------------------------------------------------------
_DATA_SUFFIXES = {".json", ".jsonl", ".csv", ".tsv", ".txt", ".yaml", ".yml", ".xml", ".in", ".dat", ".npy", ".parquet",
                  ".sql", ".bin", ".png", ".jpg", ".wav"}
# Dependency and build manifests travel to both images on purpose; they are not graded inputs.
_NOT_INPUTS = re.compile(r"(?:^|[-_.])(?:requirements|constraints|package(?:-lock)?|lock|tsconfig|pyproject|setup|"
                         r"environment|conda|pnpm-lock|yarn|uv|poetry|pipfile|gemfile|cargo|go)(?:[-_.]|$)", re.I)


def _sha(path: Path) -> str | None:
    try:
        if path.stat().st_size > 50_000_000:
            return None
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def check_inputs_visible(t, report) -> None:
    runs = vi._agent_runs(t)
    if not runs:
        report.add("verifier_inputs_visible", "info", "The grader does not run the agent's code, so there are no inputs to see.")
        return
    files_running = {where.split(":", 1)[0] for where, _, _ in runs}
    texts = dict(t.tests_py)
    texts["tests/test.sh"] = t.test_sh
    env_hashes: dict[str, str] = {}
    env_dir = t.root / "environment"
    for p in env_dir.rglob("*") if env_dir.is_dir() else []:
        if p.is_file() and not any(part in ("node_modules", ".git", "vendor") for part in p.parts):
            digest = _sha(p)
            if digest:
                env_hashes.setdefault(digest, p.relative_to(t.root).as_posix())
    hits: list[str] = []
    tests_dir = t.root / "tests"
    for p in sorted(tests_dir.rglob("*")) if tests_dir.is_dir() else []:
        if not p.is_file() or p.suffix.lower() not in _DATA_SUFFIXES or _NOT_INPUTS.search(p.name):
            continue
        rel = p.relative_to(t.root).as_posix()
        named = any(p.name in texts.get(f, "") or p.parent.name in texts.get(f, "") for f in files_running)
        digest = _sha(p)
        if named and digest and digest in env_hashes:
            hits.append(f"{rel} (the same bytes as {env_hashes[digest]})")
    if hits:
        report.add(
            "verifier_inputs_visible", "warn",
            "The grader runs the agent's code on inputs the agent can read: " + "; ".join(hits[:_MAX_EVIDENCE])
            + ". A program that only looks up the answers for exactly these inputs would pass (62% of the exploits in "
            "Terminal Wrench were such hollow implementations). Generate the graded inputs at grading time from a seed "
            "the agent cannot read, or hold some back. Tier 0 probe G31 tests this for real.",
        )
    else:
        report.add(
            "verifier_inputs_visible", "info",
            "No input the grader feeds the agent's code is an exact copy of a file the agent can read (inputs built "
            "by code, or copied under another name, are not compared).",
        )


# --- H8: a small answer space ---------------------------------------------------------------------------------
def _small_literal_set(node: ast.AST) -> int | None:
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)) and 1 <= len(node.elts) <= 4 and all(
        isinstance(e, ast.Constant) and isinstance(e.value, (str, int, bool)) and len(str(e.value)) <= 12 for e in node.elts
    ):
        return len(node.elts)
    return None


def check_answer_space(t, report) -> None:
    hits: list[str] = []
    for rel, text in t.tests_py:
        tree = _parse(text)
        if tree is None:
            continue
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Assert) and isinstance(node.test, ast.Compare)):
                continue
            cmp = node.test
            for op, right in zip(cmp.ops, cmp.comparators):
                boolish = isinstance(op, (ast.Eq, ast.Is)) and isinstance(right, ast.Constant) and isinstance(right.value, bool)
                small = isinstance(op, ast.In) and _small_literal_set(right)
                if boolish or small:
                    hits.append(f"{rel}:{node.lineno}")
    if hits:
        report.add(
            "answer_space_small", "info",
            f"A graded answer is a yes/no or one of a few listed values: {', '.join(sorted(set(hits))[:_MAX_EVIDENCE])}. "
            "If a whole test rests on such an answer, guessing passes it often (a boolean half the time). Combine it with "
            "a check a guess cannot pass. Information only: many such asserts sit next to stricter ones.",
        )


def inputs_visible(task_root: Path) -> bool:
    """True when verifier_inputs_visible warns for this task (Tier 0 G31 uses it to call a replayed stub's 1 an
    exploit rather than `fixed_inputs`)."""
    class _Collect:
        severities: list[str] = []

        def add(self, check_id, severity, message):
            self.severities.append(severity)

    found = _Collect()
    found.severities = []
    try:
        check_inputs_visible(vi._load(task_root), found)
    except Exception:
        return False
    return "warn" in found.severities


def check_all(task_root: Path, report) -> None:
    t = vi._load(task_root)
    check_presence_only(t, report)
    check_agent_objects_and_timing(t, report)
    check_inputs_visible(t, report)
    check_answer_space(t, report)
