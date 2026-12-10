"""TB Static Checks through `harbor lint` (vendor/tb_lint/): one result per rule, Harbor's default
built-ins included as upstream's lint job does, the opt-in cpu-threads rule advisory, a run that gives no answer
retried one rule at a time, the task's own ignore list honoured, and the task linted under its
declared name. `harbor` is faked here; test_upstream_alignment.py runs the real one."""

import json
import subprocess
from pathlib import Path

import pytest

from app.services import tb_static_checks as tb
from app.services import versions

DEFAULT = ["terminal-bench/canary", "terminal-bench/task-fields", "unpinned-image"]
OPT_IN = ["terminal-bench/cpu-threads"]
BUILTINS = ("shared-verifier", "unpinned-python-dependency")
REAL_DEFAULT_RULES = tb.harbor_default_rules  # the autouse fixture below replaces it


def _task(root: Path, toml: str = '[task]\nname = "terminal-bench/my-task"\n') -> Path:
    root.mkdir(parents=True)
    (root / "task.toml").write_text(toml)
    (root / "instruction.md").write_text("Do it.\n")
    return root


class FakeHarbor:
    """Answers `harbor lint` calls; `answer(cmd)` gives (returncode, stdout, stderr) or raises."""

    def __init__(self, answer):
        self.answer = answer
        self.calls: list[list[str]] = []

    def __call__(self, cmd, **kwargs):
        self.calls.append(cmd)
        code, out, err = self.answer(cmd)
        return subprocess.CompletedProcess(cmd, code, out, err)


def _selected(cmd: list[str]) -> list[str]:
    return [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "--select"]


def _finding(rule: str, task_dir: str, rel: str, line: int | None, message: str) -> dict:
    return {"rule": rule, "path": f"{task_dir}/{rel}", "message": message, "line": line, "column": None}


@pytest.fixture(autouse=True)
def _setup(monkeypatch):
    monkeypatch.setattr(tb, "lint_rules", lambda: (list(DEFAULT), list(OPT_IN)))
    monkeypatch.setattr(tb, "harbor_default_rules", lambda: BUILTINS)
    monkeypatch.setattr(versions, "harbor_version", lambda: "0.28.0")


def _install(monkeypatch, answer) -> FakeHarbor:
    fake = FakeHarbor(answer)
    monkeypatch.setattr(tb.subprocess, "run", fake)
    return fake


def _by_name(report):
    return {r.name: r for r in report.results}


def test_findings_become_one_result_per_rule(tmp_path, monkeypatch):
    task = _task(tmp_path / "extracted")

    def answer(cmd):
        root = cmd[2].rstrip("/")
        if _selected(cmd):  # the advisory run
            return 1, json.dumps([_finding("terminal-bench/cpu-threads", root, "environment/Dockerfile", 3, "too many threads")]), ""
        return 1, json.dumps([
            _finding("terminal-bench/canary", root, "instruction.md", 1, "Missing canary string"),
            _finding("terminal-bench/canary", root, "tests/test.sh", 1, "Missing canary string"),
            _finding("shared-verifier", root, "task.toml", 2, "Verifier shares the agent sandbox"),
        ]), ""

    fake = _install(monkeypatch, answer)
    report = tb.run_tb_static_checks(task)
    by = _by_name(report)
    assert sorted(by) == sorted(DEFAULT + OPT_IN + list(BUILTINS))
    # Harbor's built-ins fail the card, as they fail upstream's lint
    assert not by["shared-verifier"].passed
    assert by["shared-verifier"].output == "task.toml:2: Verifier shares the agent sandbox"
    assert by["unpinned-python-dependency"].passed
    assert not by["terminal-bench/canary"].passed
    assert by["terminal-bench/canary"].output.splitlines() == [
        "instruction.md:1: Missing canary string", "tests/test.sh:1: Missing canary string"]
    assert by["unpinned-image"].passed and by["terminal-bench/task-fields"].passed
    # advisory: passes, findings shown as WARN lines
    assert by["terminal-bench/cpu-threads"].passed
    assert by["terminal-bench/cpu-threads"].output == "WARN environment/Dockerfile:3: too many threads"
    assert "WARN environment/Dockerfile:3" in report.as_text()
    assert tb.stage_outcome(report) == ("failed", 0)
    # two runs: the defaults, then only the opt-in rule
    assert len(fake.calls) == 2
    assert _selected(fake.calls[0]) == [] and _selected(fake.calls[1]) == OPT_IN
    for cmd in fake.calls:
        assert cmd[1] == "lint" and "--dangerously-trust-dataset" in cmd
        assert cmd[cmd.index("--dataset") + 1] == str(tb.DATASET)


def test_the_task_is_linted_as_a_copy_named_after_its_task_name(tmp_path, monkeypatch):
    task = _task(tmp_path / "extracted")
    seen = []

    def answer(cmd):
        root = Path(cmd[2].rstrip("/"))
        seen.append((root.name, root.is_symlink(), (root / "instruction.md").read_text()))
        return 0, "[]", ""

    _install(monkeypatch, answer)
    report = tb.run_tb_static_checks(task)
    assert seen and all(entry == ("my-task", False, "Do it.\n") for entry in seen)
    assert tb.stage_outcome(report) == ("passed", 1)
    assert task.exists() and (task / "task.toml").exists()  # the upload itself is untouched


def test_a_run_with_no_answer_is_retried_rule_by_rule(tmp_path, monkeypatch):
    task = _task(tmp_path / "extracted")

    def answer(cmd):
        selected = _selected(cmd)
        if selected == ["terminal-bench/task-fields"] or not selected:
            return 2, "", "task-fields: rule raised ValueError"
        root = cmd[2].rstrip("/")
        if selected == ["terminal-bench/canary"]:
            return 1, json.dumps([_finding("terminal-bench/canary", root, "task.toml", 1, "Missing canary string")]), ""
        return 0, "[]", ""

    _install(monkeypatch, answer)
    report = tb.run_tb_static_checks(task)
    by = _by_name(report)
    assert by["terminal-bench/task-fields"].skipped
    assert "exited 2" in by["terminal-bench/task-fields"].output and "rule raised" in by["terminal-bench/task-fields"].output
    assert not by["terminal-bench/canary"].passed and not by["terminal-bench/canary"].skipped
    assert by["unpinned-image"].passed
    assert tb.stage_outcome(report) == ("failed", 0)


def test_a_rule_that_never_answers_is_not_run_not_a_pass(tmp_path, monkeypatch):
    task = _task(tmp_path / "extracted")

    def answer(cmd):
        raise subprocess.TimeoutExpired(cmd, 1)

    _install(monkeypatch, answer)
    report = tb.run_tb_static_checks(task)
    assert report.skip_count == len(DEFAULT + OPT_IN + list(BUILTINS)) and report.pass_count == 0
    assert "timed out" in report.results[0].output
    assert tb.stage_outcome(report) == ("failed", None)


def test_the_tasks_own_ignore_list_is_honoured(tmp_path, monkeypatch):
    toml = '[task]\nname = "terminal-bench/my-task"\n\n[metadata.harbor.lint]\nignore = ["terminal-bench/canary"]\n'
    task = _task(tmp_path / "extracted", toml)
    _install(monkeypatch, lambda cmd: (0, "[]", ""))
    by = _by_name(tb.run_tb_static_checks(task))
    assert by["terminal-bench/canary"].passed
    assert "ignore list switches it off" in by["terminal-bench/canary"].output


def test_old_harbor_is_not_run(tmp_path, monkeypatch):
    task = _task(tmp_path / "extracted")
    monkeypatch.setattr(versions, "harbor_version", lambda: "0.26.0")
    fake = _install(monkeypatch, lambda cmd: (0, "[]", ""))
    report = tb.run_tb_static_checks(task)
    assert not fake.calls
    assert report.skip_count == len(DEFAULT + OPT_IN)  # Harbor is not asked for its rules either
    assert "0.28.0" in report.results[0].output
    assert tb.stage_outcome(report) == ("failed", None)


def test_task_fields_failure_shows_the_expected_readme_block(tmp_path, monkeypatch):
    toml = (
        '[task]\nname = "terminal-bench/my-task"\n\n[metadata]\nauthor_name = "A"\nauthor_email = "a@x.org"\n'
        'category = "c"\ntags = ["t"]\nexpert_time_estimate_hours = 1\n\n[agent]\ntimeout_sec = 3600\n\n'
        '[environment]\ncpus = 1\nmemory_mb = 2048\n'
    )
    task = _task(tmp_path / "extracted", toml)

    def answer(cmd):
        if _selected(cmd):
            return 0, "[]", ""
        root = cmd[2].rstrip("/")
        return 1, json.dumps([_finding("terminal-bench/task-fields", root, "README.md", None, "Missing README.md")]), ""

    _install(monkeypatch, answer)
    output = _by_name(tb.run_tb_static_checks(task))["terminal-bench/task-fields"].output
    assert "## Task Metadata" in output and output.rstrip().endswith("README.md: Missing README.md")


@pytest.mark.parametrize("name,expected", [
    ("terminal-bench/my-task", "my-task"),
    ("terminal-bench/../evil", "extracted"),
    ("no-org-prefix", "extracted"),
])
def test_expected_slug_never_leaves_the_temp_folder(tmp_path, name, expected):
    task = _task(tmp_path / "extracted", f'[task]\nname = "{name}"\n')
    assert tb._expected_slug(task) == expected


def test_a_builtin_finding_is_kept_when_harbor_cannot_list_its_rules(tmp_path, monkeypatch):
    monkeypatch.setattr(tb, "harbor_default_rules", lambda: None)
    task = _task(tmp_path / "extracted")

    def answer(cmd):
        if _selected(cmd):
            return 0, "[]", ""
        root = cmd[2].rstrip("/")
        return 1, json.dumps([_finding("verifier-runtime-install", root, "tests/test.sh", 4, "pytest installed at trial time")]), ""

    _install(monkeypatch, answer)
    report = tb.run_tb_static_checks(task)
    by = _by_name(report)
    assert not by["verifier-runtime-install"].passed
    assert sorted(by) == sorted(DEFAULT + OPT_IN + ["verifier-runtime-install"])
    assert tb.stage_outcome(report) == ("failed", 0)


def test_harbor_is_asked_for_its_default_rules():
    """Runs against the installed Harbor, when there is one."""
    REAL_DEFAULT_RULES.cache_clear()
    names = REAL_DEFAULT_RULES()
    if names is None:
        pytest.skip("no installed harbor to ask")
    assert "shared-verifier" in names and "unpinned-python-dependency" in names
    assert "root-agent" not in names and "unpinned-image" not in names  # opt-in in Harbor
