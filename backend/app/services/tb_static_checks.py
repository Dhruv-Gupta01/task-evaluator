"""Terminal-Bench's own official static checks: the `harbor lint` rules upstream keeps in
scripts/lint/rules/ (vendored in vendor/tb_lint/, see PROVENANCE.md there) --
framework-compliance rules (canary present, verifier runs separately, task fields/README
sections valid, no absolute paths, lock files, ...) defined and maintained by the
Terminal-Bench project itself. Upstream replaced its 29 bash `check-*.sh` scripts with these
rules on 2026-12-02 (c409b20); they run through `harbor lint --dataset`.

The stage runs what upstream's blocking lint job runs: the `terminal-bench/*` rules, Harbor's own
default built-in rules (shared-verifier, unpinned-python-dependency, ...) and `unpinned-image`, which
upstream's dataset.toml turns on. So a green card means upstream's lint would accept the task.
Static Checks' `harbor_lint` then shows only Harbor's stricter, non-default findings, so nothing is
reported twice. A different, mostly non-overlapping rule set from static_checks.py's own
platform-specific hygiene checks -- both run, neither replaces the other."""
import json
import re
import shutil
import subprocess
import tempfile
import tomllib
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from app.config import get_settings, host_env_for_subprocess
from app.services import versions
from app.services.vendor_info import LINT_DIR, lint_info, lint_rules

_TASK_NAME_RE = re.compile(r"^([^/]+)/(.+)$")

DATASET = LINT_DIR / "dataset.toml"
RULES_DIR = LINT_DIR / "rules"
# `harbor lint --dataset` and dataset rules came with Harbor 0.28.0.
HARBOR_MIN_FOR_LINT_RULES = "0.28.0"



@dataclass
class TbCheckResult:
    name: str
    passed: bool
    output: str
    # The check could not run here (a tool it needs is not installed); neither a pass nor a fail.
    skipped: bool = False


@dataclass
class TbStaticCheckReport:
    results: list[TbCheckResult] = field(default_factory=list)

    @property
    def fail_count(self) -> int:
        return sum(1 for r in self.results if not r.passed and not r.skipped)

    @property
    def pass_count(self) -> int:
        return sum(1 for r in self.results if r.passed)

    @property
    def skip_count(self) -> int:
        return sum(1 for r in self.results if r.skipped)

    @property
    def ran_count(self) -> int:
        return self.pass_count + self.fail_count

    def as_text(self) -> str:
        lines = []
        for r in self.results:
            label = "NOT RUN" if r.skipped else "PASS" if r.passed else "FAIL"
            lines.append(f"[{label}] {r.name}")
            # Advisory rules (terminal-bench/cpu-threads) pass and show their findings as WARN lines.
            if r.output and (not r.passed or _WARN_LINE_RE.search(r.output)):
                lines.append(r.output.strip())
        return "\n".join(lines)


def stage_outcome(report: TbStaticCheckReport) -> tuple[str, int | None]:
    """(status, reward) for the stage. A check that could not run is never counted as a pass: the stage
    passes only when every check ran and none failed; with no failure but a check not run, reward is None."""
    if report.fail_count:
        return "failed", 0
    if report.skip_count:
        return "failed", None
    return "passed", 1




_WARN_LINE_RE = re.compile(r"^WARN ", re.M)


def _as_list(value) -> list:
    return value if isinstance(value, list) else [value]


def _number(value, divisor: float = 1) -> str:
    value = float(value) / divisor
    return str(int(value)) if value.is_integer() else str(value)


def expected_readme_metadata(task_root: Path) -> str | None:
    """The `## Task Metadata` block the task-fields rule compares the README
    with, built from task.toml the same way the rule builds it. The rule
    stops at the first mismatch, so an author fixing it one line at a time
    needs several runs; this shows every expected line at once. None when
    task.toml lacks a field the block needs (the script reports that itself)."""
    try:
        data = tomllib.loads((task_root / "task.toml").read_text())
        meta, agent, env = data["metadata"], data["agent"], data["environment"]
        names, emails = _as_list(meta["author_name"]), _as_list(meta["author_email"])
        author = ", ".join(f"{n} ({e})" for n, e in zip(names, emails))
        if meta.get("author_organization"):
            author += " | " + ", ".join(dict.fromkeys(_as_list(meta["author_organization"])))
        lines = [
            f"- **Author:** {author}",
            f"- **Category:** `{meta['category']}`",
            "- **Tags:** " + " ".join(f"<code>{t}</code>" for t in meta["tags"]),
            f"- **Expert time:** {_number(meta['expert_time_estimate_hours'])} hours",
            f"- **Agent timeout:** {_number(agent['timeout_sec'], 3600)} hours",
            f"- **CPUs:** {_number(env['cpus'])}",
            f"- **Memory:** {_number(env['memory_mb'], 1024)} GB",
        ]
        if env.get("gpus", 0):
            lines.append(f"- **GPUs:** {_number(env['gpus'])}")
    except (OSError, KeyError, TypeError, ValueError, tomllib.TOMLDecodeError):
        return None
    return "## Task Metadata\n\n" + "\n".join(lines)


_PLACEHOLDER_RE = re.compile(r"\bREPLACE_WITH_[A-Z0-9_]+")


def placeholders(task_root: Path) -> list[str]:
    """`REPLACE_WITH_...` template values left in the files authors fill in."""
    found: list[str] = []
    for rel in ("task.toml", "README.md", "instruction.md"):
        path = task_root / rel
        if path.is_file():
            for name in dict.fromkeys(_PLACEHOLDER_RE.findall(path.read_text(errors="replace"))):
                found.append(f"{name} in {rel}")
    return found


def _explain_task_fields(task_root: Path, output: str) -> str:
    notes: list[str] = []
    left = placeholders(task_root)
    if left:
        notes.append(
            "Template placeholders are still in the task: " + ", ".join(left)
            + ". Replace them first; an 'invalid GitHub username' failure below is usually this."
        )
    expected = expected_readme_metadata(task_root)
    if expected:
        notes.append(
            "README.md must contain exactly these lines, built from task.toml (the script below "
            "stops at the first mismatch):\n\n" + expected
        )
    return "\n\n".join(notes + [output]) if notes else output


def _expected_slug(task_root: Path) -> str:
    """The folder name to lint the task under. terminal-bench/task-package-name and
    terminal-bench/task-slug read the task folder's own name -- meaningful for
    Terminal-Bench's own layout (tasks/<slug>/), but this platform always extracts into a
    generic submissions/{id}/extracted/ folder. So the slug is read back out of task.toml's
    declared [task] name ("terminal-bench/<slug>") and the task is copied into a folder of
    that name. That makes those two rules unable to fail, so
    static_checks.check_task_folder_name repeats them against the real folder in the zip.
    Falls back to task_root's own basename if task.toml can't be read."""
    try:
        data = tomllib.loads((task_root / "task.toml").read_text())
        name = (data.get("task") or {}).get("name", "")
        m = _TASK_NAME_RE.match(name)
        if m and "/" not in m.group(2) and m.group(2) not in (".", ".."):
            return m.group(2)
    except (OSError, tomllib.TOMLDecodeError):
        pass
    return task_root.name


def rules() -> tuple[list[str], list[str]]:
    """(rules that run by default, opt-in advisory rules); see vendor_info.lint_rules."""
    return lint_rules()


_BUILTIN_CODE = (
    "import json\n"
    "from harbor.lint.builtin import BUILTIN_RULES\n"
    "print(json.dumps(sorted(str(r.name) for r in BUILTIN_RULES if r.enabled)))\n"
)


@lru_cache
def harbor_default_rules() -> tuple[str, ...] | None:
    """Harbor's own built-in lint rules that run by default, asked of the installed Harbor
    (its interpreter sits next to the `harbor` program in its uv tool folder). None when that
    cannot be done; findings of those rules are then still shown, only rules without a finding
    are not listed as passed."""
    exe = shutil.which(get_settings().harbor_bin)
    if not exe:
        return None
    folder = Path(exe).resolve().parent
    python = next((folder / n for n in ("python", "python3", "python.exe") if (folder / n).is_file()), None)
    if python is None:
        return None
    try:
        proc = subprocess.run([str(python), "-I", "-c", _BUILTIN_CODE], capture_output=True, text=True,
                              timeout=60, env=host_env_for_subprocess())
        names = json.loads(proc.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None
    return tuple(n for n in names if isinstance(n, str)) or None


def _task_ignores(task_root: Path) -> set[str]:
    """Rules the task's own [metadata.harbor.lint] ignore list switches off. Upstream CI
    honours it, so this stage does too, and says so."""
    try:
        data = tomllib.loads((task_root / "task.toml").read_text())
        ignore = data["metadata"]["harbor"]["lint"].get("ignore") or []
    except (OSError, KeyError, TypeError, AttributeError, tomllib.TOMLDecodeError):
        return set()
    return {name for name in ignore if isinstance(name, str)}


@dataclass
class _Lint:
    findings: list[dict] | None  # None: the run gave no answer
    error: str = ""


def _lint(task: Path, extra: list[str]) -> _Lint:
    """One `harbor lint` run with the vendored dataset rules. Exit 0 = no findings, 1 = findings,
    2 = Harbor could not lint (a rule raised, a compose file it cannot load, a bad option)."""
    timeout = get_settings().tb_check_timeout_sec
    cmd = [
        get_settings().harbor_bin, "lint", f"{task}/", "--dataset", str(DATASET),
        "--dangerously-trust-dataset", "--output-format", "json", *extra,
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=host_env_for_subprocess())
    except subprocess.TimeoutExpired:
        return _Lint(None, f"timed out after {timeout}s on this machine (raise TB_CHECK_TIMEOUT_SEC)")
    except OSError as exc:
        return _Lint(None, f"`harbor` could not be started: {exc}")
    if proc.returncode in (0, 1):
        try:
            findings = json.loads(proc.stdout or "[]")
            if isinstance(findings, list):
                return _Lint(findings)
        except json.JSONDecodeError:
            pass
    detail = (proc.stderr or proc.stdout or "").strip().splitlines()
    return _Lint(None, f"`harbor lint` exited {proc.returncode}: {detail[-1] if detail else 'no output'}")


def _where(finding: dict, root: Path) -> str:
    path = str(finding.get("path") or "")
    try:
        path = Path(path).resolve().relative_to(root.resolve()).as_posix()
    except (ValueError, OSError):
        pass
    line = finding.get("line")
    return f"{path}:{line}" if path and line else path


def _result(name: str, findings: list[dict], root: Path, task_root: Path, advisory: bool) -> TbCheckResult:
    lines = [f"{_where(f, root)}: {f.get('message', '')}".lstrip(": ") for f in findings]
    if advisory:
        return TbCheckResult(name, True, "\n".join(f"WARN {line}" for line in lines))
    output = "\n".join(lines)
    if lines and name == "terminal-bench/task-fields":
        output = _explain_task_fields(task_root, output)
    return TbCheckResult(name, not lines, output)


def run_tb_static_checks(task_root: Path) -> TbStaticCheckReport:
    """Runs Terminal-Bench's vendored lint rules on task_root through `harbor lint`, as
    upstream CI (.github/workflows/lint-tasks.yml) does: one run for the default rules
    (blocking upstream: the terminal-bench/* rules, Harbor's default built-ins and
    unpinned-image) and one for the opt-in advisory rules (cpu-threads, non-blocking
    upstream). Each result is one rule: passed when it has no finding.

    The task is linted as a copy in a folder named after its [task] name (see
    _expected_slug): `harbor lint` resolves symlinks, so a link would not do. If a run
    gives no answer (a rule raised, a timeout), every rule of that run is retried on its own,
    so one broken rule shows "not run" and the others still report."""
    report = TbStaticCheckReport()
    default, opt_in = rules()
    if not default and not opt_in:
        report.results.append(TbCheckResult("vendor_missing", False, f"no lint rules found in {RULES_DIR}"))
        return report
    version = versions.harbor_version()
    if versions.at_least(version, HARBOR_MIN_FOR_LINT_RULES) is False:
        why = (f"not run: Terminal-Bench's lint rules need Harbor {HARBOR_MIN_FOR_LINT_RULES} or newer "
               f"(`harbor lint --dataset`); this machine has {version}")
        report.results.extend(TbCheckResult(name, False, why, skipped=True) for name in default + opt_in)
        return report

    # Harbor's default built-ins run in the same `harbor lint` call; ask Harbor which they are.
    default = sorted(set(default) | set(harbor_default_rules() or ()))
    ignored = _task_ignores(task_root)
    with tempfile.TemporaryDirectory(prefix="tb-lint-") as tmp:
        root = Path(tmp) / _expected_slug(task_root)
        # symlinks=True: a link in the task is copied as a link, never followed out of it.
        shutil.copytree(task_root, root, symlinks=True)
        for names, advisory in ((default, False), (opt_in, True)):
            names = [n for n in names if n not in ignored]
            if not names:
                continue
            # Opt-in rules run only when selected; selecting on the command line also replaces the
            # defaults, so that run holds just them.
            extra = [arg for n in names for arg in ("--select", n)] if advisory else []
            run = _lint(root, extra)
            if run.findings is not None and not advisory:
                # A rule that reported but is not in the list (Harbor's built-ins, when Harbor could
                # not be asked for them) still gets its result: a finding is never dropped.
                known = set(names) | set(opt_in) | ignored
                names = names + sorted({str(f.get("rule")) for f in run.findings if f.get("rule")} - known)
            for name in names:
                if run.findings is not None:
                    found = [f for f in run.findings if f.get("rule") == name]
                else:
                    alone = _lint(root, ["--select", name])
                    if alone.findings is None:
                        report.results.append(TbCheckResult(name, False, f"not run: {alone.error}", skipped=True))
                        continue
                    found = [f for f in alone.findings if f.get("rule") == name]
                report.results.append(_result(name, found, root, task_root, advisory))
    for name in sorted(ignored & set(default + opt_in)):
        report.results.append(
            TbCheckResult(name, True, "not checked: this task's own [metadata.harbor.lint] ignore list switches it off, "
                                      "which upstream CI honours too")
        )
    report.results.sort(key=lambda r: r.name)
    return report


def vendor_info() -> dict:
    """The upstream commit the vendored lint rules come from, its age, a reminder to diff
    against upstream when it is old, and how many rules run, so every result says which rule
    set it ran."""
    return lint_info()
