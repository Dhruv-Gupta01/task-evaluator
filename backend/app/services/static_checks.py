"""Mechanical, LLM-free checks over a task's instruction.md, test.sh,
Dockerfile, and zip layout. Every result here is a verified fact (a word
count, a regex match) — never a judgment call. review_report.py feeds these
results to the LLM as already-established ground truth rather than asking
the model to recompute them, since asking an LLM to count words or
paragraphs is a reliable way to get a confidently wrong number."""
import ast
import re
from dataclasses import dataclass, field
from pathlib import Path

from app.services.hygiene_checks import _own_files, run_hygiene_checks
from app.services import author_rules, grader_probe_checks
from app.services.agent_user_checks import check_agent_user
from app.services.pinning_checks import check_hf_revisions, check_licences_and_size, check_toolchain_pinning
from app.services.grader_rules import check_grader_rules
from app.services.harborignore_checks import check_harborignore
from app.services.reward_kit_checks import check_harbor_lint, check_reward_kit, uses_reward_kit
from app.services.platform_checks import check_bundled_binaries, check_resources
from app.services.reproducibility_checks import run_reproducibility_checks
from app.services.verifier_isolation import run_isolation_checks
from app.utils.ziputil import load_zip_entries

Severity = str  # "fail" | "warn" | "info"


@dataclass
class CheckResult:
    name: str
    severity: Severity
    message: str


@dataclass
class StaticCheckReport:
    results: list[CheckResult] = field(default_factory=list)

    def add(self, name: str, severity: Severity, message: str) -> None:
        self.results.append(CheckResult(name, severity, message))

    @property
    def fail_count(self) -> int:
        return sum(1 for r in self.results if r.severity == "fail")

    @property
    def warn_count(self) -> int:
        return sum(1 for r in self.results if r.severity == "warn")

    def as_text(self) -> str:
        if not self.results:
            return "No static checks ran (missing files)."
        lines = []
        for r in self.results:
            lines.append(f"[{r.severity.upper()}] {r.name}: {r.message}")
        return "\n".join(lines)


_HEADING_RE = re.compile(r"^\s*#{1,6}\s", re.M)
_BOLD_RE = re.compile(r"\*\*[^*]+\*\*")
_BULLET_RE = re.compile(r"^\s*[-*•]\s", re.M)
# A list is a bullet, a numbered line ("1." "2)" "(3)") or a lettered one ("a)" "(b)").
_LIST_LINE_RE = re.compile(r"^\s*(?:[-*•]|\(?\d{1,2}[.)]|\(?[a-zA-Z][.)])\s+\S")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
# Above this many words an instruction fails (a person can rule on it, services/instruction_style.py).
HARD_WORD_CEILING = 500


def list_line_numbers(text: str) -> list[int]:
    """1-based numbers of the lines that start a list item, leaving fenced code blocks out."""
    found, fenced = [], False
    for n, line in enumerate(text.splitlines(), 1):
        if _FENCE_RE.match(line):
            fenced = not fenced
        elif not fenced and _LIST_LINE_RE.match(line):
            found.append(n)
    return found
# Deliberately a WARN, not a FAIL — the aegisrank review's own experience was
# that this flags legitimate scene-setting ("read the dossier first") as
# often as it flags real solution-leaking sequencing. review_report.py's LLM
# pass is expected to use judgment on these, not auto-reject.
_SEQUENCE_WORDS_RE = re.compile(
    r"\b(first|then|next|finally|step\s*\d|step\s+one|step\s+two)\b", re.I
)


def check_instruction(instruction_path: Path, report: StaticCheckReport) -> None:
    if not instruction_path.is_file():
        report.add("instruction_present", "fail", "instruction.md is missing.")
        return

    text = instruction_path.read_text(errors="replace")
    words = text.split()
    word_count = len(words)
    paragraphs = [p for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]
    para_count = len(paragraphs)

    if word_count > HARD_WORD_CEILING:
        report.add(
            "instruction_word_count", "fail",
            f"{word_count} words, over the {HARD_WORD_CEILING}-word ceiling. Shorten it, or a named "
            "reviewer can rule on it.",
        )
    elif 30 <= word_count <= 250:
        report.add("instruction_word_count", "info", f"{word_count} words (within 30–250).")
    else:
        report.add(
            "instruction_word_count", "warn", f"{word_count} words (outside the typical 30–250 range)."
        )

    if 2 <= para_count <= 3:
        report.add("instruction_para_count", "info", f"{para_count} paragraphs (within 2–3).")
    else:
        report.add(
            "instruction_para_count",
            "warn",
            f"{para_count} paragraphs (outside the typical 2–3; consider merging or splitting).",
        )

    list_lines = list_line_numbers(text)
    if list_lines:
        shown = ", ".join(str(n) for n in list_lines[:10]) + (" …" if len(list_lines) > 10 else "")
        report.add(
            "instruction_no_bullets", "fail",
            f"Written as a list ({len(list_lines)} bulleted, numbered or lettered lines: {shown}). "
            "Write it as prose, or a named reviewer can rule on it.",
        )
    else:
        report.add("instruction_no_bullets", "info", "No bullet points.")

    if _HEADING_RE.search(text) or _BOLD_RE.search(text):
        report.add("instruction_no_headings", "warn", "Contains markdown headings or bold text.")
    else:
        report.add("instruction_no_headings", "info", "No headings/bold formatting.")

    smell_matches = _SEQUENCE_WORDS_RE.findall(text)
    if smell_matches:
        report.add(
            "instruction_step_by_step_smell",
            "warn",
            f"Found {len(smell_matches)} sequencing word(s) (e.g. \"first\"/\"then\"/\"step N\") "
            "— may be legitimate scene-setting or may be leaking step-by-step solution guidance; "
            "needs a human/LLM read, not an automatic fail.",
        )
    else:
        report.add("instruction_step_by_step_smell", "info", "No sequencing-language matches.")


_PWD_GUARD_RE = re.compile(r'if\s*\[\s*"\$PWD"\s*=\s*"/"\s*\]')
_MKDIR_LOGS_RE = re.compile(r"mkdir\s+-p\s+/logs/verifier")
_CTRF_RE = re.compile(r"--ctrf\b")
_RC_CAPTURE_RE = re.compile(r'rc=\$\?')
_TRAILING_EXIT_RE = re.compile(r"\nexit\s+\d+\s*$")
# A line that writes to reward.txt: `echo 1 > .../reward.txt`, `printf "%s" "$x" > ...`
_REWARD_WRITE_RE = re.compile(r"^\s*(?:echo|printf)\b(?P<arg>[^>\n]*)>>?\s*\S*reward\.txt", re.M)


def check_test_sh(test_sh_path: Path, report: StaticCheckReport, reward_kit: bool = False) -> None:
    if not test_sh_path.is_file():
        report.add("test_sh_present", "fail", "tests/test.sh is missing.")
        return

    text = test_sh_path.read_text(errors="replace")

    checks = [
        ("test_sh_pwd_guard", _PWD_GUARD_RE, "PWD=/ guard (WORKDIR not set) present"),
        ("test_sh_mkdir_logs", _MKDIR_LOGS_RE, "mkdir -p /logs/verifier present"),
        ("test_sh_ctrf_flag", _CTRF_RE, "--ctrf flag present"),
        ("test_sh_rc_capture", _RC_CAPTURE_RE, "rc=$? capture present"),
    ]
    rk_notes = {
        "test_sh_pwd_guard": "not applicable: the grader is Reward Kit, which sets its own working folder (none of "
        "upstream's 50 Reward Kit tasks has this pytest-template guard)",
        "test_sh_ctrf_flag": "not applicable: the grader is Reward Kit, not pytest; its per-check results are in reward-details.json",
        "test_sh_rc_capture": "not applicable: the grader is Reward Kit, which writes the reward itself, so there is no pytest exit code to capture",
    }
    for name, pattern, ok_message in checks:
        if pattern.search(text):
            report.add(name, "info", ok_message + ".")
        elif reward_kit and name in rk_notes:
            report.add(name, "info", rk_notes[name] + ".")
        else:
            report.add(name, "warn", ok_message.replace("present", "missing") + ".")

    _check_reward_values(text, report, reward_kit)

    if _TRAILING_EXIT_RE.search(text.rstrip() + "\n"):
        report.add(
            "test_sh_no_trailing_exit",
            "warn",
            "Script ends with a bare `exit N` after the reward.txt write — the canonical shape "
            "always exits 0 regardless of outcome, relying on reward.txt as the real signal.",
        )
    else:
        report.add("test_sh_no_trailing_exit", "info", "No unconditional trailing exit code.")


def _check_reward_values(text: str, report: StaticCheckReport, reward_kit: bool = False) -> None:
    """Terminal-Bench needs reward.txt to hold exactly 0 or 1. A literal like
    0.75 is a sure miss; a computed value cannot be judged by reading the
    script, so it is only mentioned."""
    args = [m.group("arg").strip().strip("\"'") for m in _REWARD_WRITE_RE.finditer(text)]
    if not args and reward_kit:
        report.add("test_sh_reward_binary", "info", "test.sh writes no reward.txt itself: Reward Kit writes the reward.")
        return
    if not args:
        report.add(
            "test_sh_reward_binary",
            "warn",
            "No `echo`/`printf ... > reward.txt` line found; could not check that the reward is exactly 0 or 1.",
        )
        return
    bad = [a for a in args if re.fullmatch(r"-?\d+(\.\d+)?", a) and a not in ("0", "1")]
    if bad:
        report.add(
            "test_sh_reward_binary",
            "fail",
            f"test.sh writes {', '.join(repr(a) for a in bad)} to reward.txt; "
            "Terminal-Bench requires exactly 0 or 1 (put detail in ctrf.json or reward-details.json).",
        )
    elif all(a in ("0", "1") for a in args):
        report.add("test_sh_reward_binary", "info", "reward.txt is written with literal 0/1 values only.")
    else:
        report.add(
            "test_sh_reward_binary",
            "info",
            "reward.txt is written from a variable or computed value; check by reading the script that it can only be 0 or 1.",
        )


def _is_binary_expr(node: ast.AST) -> bool:
    """True when the expression can only be 0 or 1: a 0/1 literal, `1.0 if ... else 0.0`,
    or a comparison/boolean wrapped in int()/float()."""
    if isinstance(node, ast.Constant):
        return node.value in (0, 1, True, False)
    if isinstance(node, ast.IfExp):
        return _is_binary_expr(node.body) and _is_binary_expr(node.orelse)
    if isinstance(node, (ast.Compare, ast.BoolOp)):
        return True
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return True
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("int", "float", "bool"):
        return all(_is_binary_expr(a) or isinstance(a, (ast.Compare, ast.BoolOp, ast.Call)) for a in node.args)
    return False


def _is_graded_expr(node: ast.AST) -> bool:
    """A value built by arithmetic or a min/max clamp, with no strings in it (so not a file path)."""
    if any(isinstance(n, ast.Constant) and isinstance(n.value, str) for n in ast.walk(node)):
        return False
    if _is_binary_expr(node):
        return False
    return any(
        isinstance(n, ast.BinOp)
        or (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in ("min", "max"))
        for n in ast.walk(node)
    )


def check_python_reward(task_root: Path, report: StaticCheckReport) -> None:
    """Terminal-Bench needs exactly 0 or 1, but the reward is often computed in a Python test
    (tests/*.py writes /logs/verifier/reward.txt), where test.sh never shows it. Reads those files
    and warns on a `reward` variable assigned a graded value (arithmetic, a min/max clamp, a
    `-=` penalty) or a reward helper called with a fraction. Advisory: a clamp can still be
    binary in practice, so a person decides."""
    tests = task_root / "tests"
    if not tests.is_dir():
        return
    hits: list[str] = []
    for path in sorted(tests.rglob("*.py")):
        try:
            text = path.read_text(errors="replace")
            if "reward" not in text:
                continue
            tree = ast.parse(text)
        except (OSError, SyntaxError, ValueError):
            continue
        rel = path.relative_to(task_root)
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                names = [t.id for t in node.targets if isinstance(t, ast.Name)]
                if any(n in ("reward", "final_reward") for n in names) and _is_graded_expr(node.value):
                    hits.append(f"{rel}:{node.lineno} assigns `{ast.get_source_segment(text, node)}`")
            elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
                if node.target.id in ("reward", "final_reward"):
                    hits.append(f"{rel}:{node.lineno} adjusts the reward with `{ast.get_source_segment(text, node)}`")
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id.lower() in ("write_reward", "set_reward", "save_reward"):
                for arg in node.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, (int, float)) and arg.value not in (0, 1):
                        hits.append(f"{rel}:{node.lineno} writes a reward of {arg.value}")
    if hits:
        report.add(
            "tests_py_reward_binary",
            "warn",
            "A Python test appears to compute a graded reward, but Terminal-Bench needs exactly 0 or 1: "
            + "; ".join(h[:150] for h in hits[:4]),
        )


_DIGEST_PIN_RE = re.compile(r"^FROM\s+\S+@sha256:[0-9a-f]{64}", re.M | re.I)
_BLANKET_COPY_RE = re.compile(r"^\s*COPY\s+\.\s+\.", re.M)
_HEREDOC_RE = re.compile(r"<<['\"]?\w+['\"]?")
_RECURSIVE_CHOWN_RE = re.compile(r"\b(chmod|chown)\s+-R\b")
_TMUX_ASCIINEMA_RE = re.compile(r"\btmux\b.*\basciinema\b|\basciinema\b.*\btmux\b", re.S)


def check_dockerfile(dockerfile_path: Path, report: StaticCheckReport) -> None:
    if not dockerfile_path.is_file():
        report.add("dockerfile_present", "fail", "environment/Dockerfile is missing.")
        return

    text = dockerfile_path.read_text(errors="replace")

    if _DIGEST_PIN_RE.search(text):
        report.add("dockerfile_digest_pinned", "info", "Base image is digest-pinned.")
    else:
        report.add(
            "dockerfile_digest_pinned",
            "warn",
            "Base image is not digest-pinned (FROM ...@sha256:...) — build is not fully reproducible.",
        )

    if _TMUX_ASCIINEMA_RE.search(text):
        report.add("dockerfile_harness_deps", "info", "tmux and asciinema both installed.")
    else:
        report.add(
            "dockerfile_harness_deps",
            "warn",
            "tmux and/or asciinema not both found — required by the harness convention used elsewhere.",
        )

    if _BLANKET_COPY_RE.search(text):
        report.add("dockerfile_no_blanket_copy", "warn", "Contains a blanket `COPY . .` — copies more than intended.")
    else:
        report.add("dockerfile_no_blanket_copy", "info", "No blanket `COPY . .`.")

    if _HEREDOC_RE.search(text):
        report.add("dockerfile_no_heredocs", "warn", "Contains a heredoc — some builders/BuildKit versions handle these inconsistently.")
    else:
        report.add("dockerfile_no_heredocs", "info", "No heredocs.")

    if _RECURSIVE_CHOWN_RE.search(text):
        report.add("dockerfile_no_recursive_chmod", "warn", "Contains a recursive chmod/chown -R — can be slow and overly broad.")
    else:
        report.add("dockerfile_no_recursive_chmod", "info", "No recursive chmod/chown.")


_NATIVE_FLAG_RE = re.compile(r"-m(?:arch|tune|cpu)=native|target-cpu=native|-C\s*target-cpu=native")
_NATIVE_SCAN_DIRS = ("environment", "solution", "tests")


def check_hardware_flags(task_root: Path, report: StaticCheckReport) -> None:
    """-march=native bakes the build machine's CPU into the binary, so the
    same task can pass on one host and crash (illegal instruction) or run at a
    different speed on another."""
    hits: list[str] = []
    for sub in _NATIVE_SCAN_DIRS:
        for path in _own_files(task_root / sub):
            if path.stat().st_size > 1_000_000:
                continue
            try:
                text = path.read_text()
            except (OSError, UnicodeDecodeError):
                continue
            if _NATIVE_FLAG_RE.search(text):
                hits.append(str(path.relative_to(task_root)))
    if hits:
        report.add(
            "no_native_cpu_flags",
            "warn",
            "Machine-specific compiler flag (-march=native / -mtune=native / target-cpu=native) in: "
            + ", ".join(hits[:10])
            + ". Results and speed can differ between hosts; use a fixed target.",
        )
    else:
        report.add("no_native_cpu_flags", "info", "No -march=native style flags.")


_FORBIDDEN_TOP_LEVEL = {"__MACOSX", ".git", ".DS_Store"}


def check_zip_layout(task_root: Path, report: StaticCheckReport) -> None:
    if (task_root / "task.toml").is_file():
        report.add("zip_layout_task_toml_at_root", "info", "task.toml sits at the task root.")
    else:
        report.add("zip_layout_task_toml_at_root", "fail", "task.toml not found at the task root.")

    forbidden_present = [
        p.name for p in task_root.iterdir() if p.name in _FORBIDDEN_TOP_LEVEL
    ]
    if forbidden_present:
        report.add(
            "zip_layout_no_forbidden_entries",
            "warn",
            f"Forbidden entries present: {', '.join(forbidden_present)}.",
        )
    else:
        report.add("zip_layout_no_forbidden_entries", "info", "No forbidden top-level entries.")


_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_TB_ORG = "terminal-bench"


def _zip_folder_name(entries: list[dict]) -> str | None:
    """The folder task.toml sits in inside the zip: "" when it is at the zip root (a flat zip),
    None when the entry list does not show it."""
    for e in entries:
        parts = [p for p in e["name"].split("/") if p]
        if parts and parts[-1] == "task.toml" and parts[0] != "__MACOSX" and len(parts) <= 2:
            return parts[0] if len(parts) == 2 else ""
    return None


def check_task_folder_name(task_root: Path, report: StaticCheckReport) -> None:
    """The official terminal-bench/task-package-name and task-slug lint rules read the real folder
    name, which the TB Static Checks stage cannot (it lints a copy named after [task] name, so they always agree).
    Here the folder comes from the zip itself."""
    try:
        import tomllib
        name = (tomllib.loads((task_root / "task.toml").read_text()).get("task") or {}).get("name")
    except Exception:
        return  # a missing or invalid task.toml is reported elsewhere
    if not isinstance(name, str):
        return
    entries = load_zip_entries(task_root)
    folder = _zip_folder_name(entries) if entries else None
    if folder is None:
        report.add("task_folder_name", "info", "The zip's folder name is not recorded for this upload, so it was not compared with [task] name.")
        return
    problems = []
    if folder:
        if name != f"{_TB_ORG}/{folder}":
            problems.append(f'[task] name is "{name}", expected "{_TB_ORG}/{folder}" (the zip folder is "{folder}")')
        slug = folder
    else:
        slug = name.split("/", 1)[-1]
        if not name.startswith(_TB_ORG + "/"):
            problems.append(f'[task] name is "{name}", expected "{_TB_ORG}/<folder>"')
    if not _SLUG_RE.match(slug):
        problems.append(f'"{slug}" is not lowercase kebab-case')
    elif slug.count("-") + 1 > 3:
        problems.append(f'"{slug}" has {slug.count("-") + 1} words, at most 3 allowed')
    if problems:
        where = f'zip folder "{folder}"' if folder else "a flat zip (no folder, so the name inside task.toml was used)"
        report.add("task_folder_name", "warn", "; ".join(problems) + f". Checked against {where}. Official rules: terminal-bench/task-package-name, terminal-bench/task-slug.")
    else:
        report.add("task_folder_name", "info", f'[task] name "{name}" and the folder name agree' + ("." if folder else " (flat zip: folder not checked)."))


def check_rubric(task_root: Path, report: StaticCheckReport) -> None:
    has_rubric = (task_root / "rubric.txt").is_file() or (task_root / "rubric.md").is_file()
    if has_rubric:
        report.add("rubric_present", "info", "A rubric file was submitted alongside the task.")
    else:
        report.add("rubric_present", "info", "No separate rubric file (not required).")


def _ai_judge(task_root: Path, report) -> None:
    from app.services.ai_judge import static_findings

    for name, severity, message in static_findings(task_root):
        report.add(name, severity, message)


def _hashed_answers(task_root: Path, report) -> None:
    from app.services.hash_checks import check_hashed_answers

    check_hashed_answers(task_root, report)


def _oracle_solutions(task_root: Path, report) -> None:
    from app.services.solution_variants import check_identical_solutions, check_oracle_solutions

    check_oracle_solutions(task_root, report)
    check_identical_solutions(task_root, report)


def _toml_format(task_root: Path, report) -> None:
    from app.services.toml_format import check_task_toml_format

    check_task_toml_format(task_root, report)


def run_static_checks(task_root: Path, other_canaries: dict[str, list[str]] | None = None) -> StaticCheckReport:
    """`other_canaries` (private canary GUID -> other tasks using it) comes from the database; without it the
    canary-reuse rule (15.26) stays quiet."""
    report = StaticCheckReport()
    check_instruction(task_root / "instruction.md", report)
    check_test_sh(task_root / "tests" / "test.sh", report, reward_kit=uses_reward_kit(task_root))
    check_python_reward(task_root, report)
    check_dockerfile(task_root / "environment" / "Dockerfile", report)
    check_hardware_flags(task_root, report)
    check_zip_layout(task_root, report)
    check_task_folder_name(task_root, report)
    check_rubric(task_root, report)
    run_hygiene_checks(task_root, report)
    run_isolation_checks(task_root, report)
    run_reproducibility_checks(task_root, report)
    check_agent_user(task_root, report)
    check_bundled_binaries(task_root, report)
    check_resources(task_root, report)
    for check in (
        check_toolchain_pinning, check_hf_revisions, check_licences_and_size, check_reward_kit, check_harbor_lint,
        check_harborignore,
    ):
        try:
            check(task_root, report)
        except Exception as exc:  # advisory: one odd file must not break the stage
            report.add(check.__name__, "info", f"check could not run: {type(exc).__name__}")
    try:
        check_grader_rules(task_root, report, other_canaries)
    except Exception as exc:  # one odd file must not break the stage
        report.add("check_grader_rules", "info", f"check could not run: {type(exc).__name__}")
    _hashed_answers(task_root, report)
    _ai_judge(task_root, report)
    _oracle_solutions(task_root, report)
    author_rules.check(task_root, report)
    grader_probe_checks.check_all(task_root, report)
    _toml_format(task_root, report)
    return report
