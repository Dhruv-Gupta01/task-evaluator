"""Vendored lint rules and rubric at the pinned upstream commit, the lockfiles rule, warning-level
rubric criteria, and a rule that could not run never a pass."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from app.config import get_settings
from app.services import tb_static_checks, vendor_info
from app.services.tb_static_checks import TbCheckResult, TbStaticCheckReport

PINNED = "d67599388f60e132642ea8b428f31a2f7e3268cc"  # upstream d675993, 2026-12-09 (the lint rules; refreshed from 3ed8cf9 on 2026-12-10)
PINNED_IMAGE = "ubuntu:22.04@sha256:" + "b8b6ee6aa931ecd9d0d952abc34dc0e5f7c6a30c6bb71b079fe399fde0329c02"


def test_rules_are_the_pinned_upstream_set():
    info = vendor_info.lint_info()
    assert info["commit"] == PINNED
    default, opt_in = vendor_info.lint_rules()
    assert opt_in == ["terminal-bench/cpu-threads"]
    assert "unpinned-image" in default  # the one Harbor built-in upstream's dataset.toml turns on
    assert {"terminal-bench/lockfiles", "terminal-bench/image-digests", "terminal-bench/apt-pinning"} <= set(default)
    assert info["rules"] == len(default) + len(opt_in) == 25
    # The bash checks are gone; only the AI-detection script is left of the old folder.
    old = vendor_info.VENDOR_DIR / "tb_checks" / "scripts"
    assert sorted(p.name for p in old.iterdir()) == ["check_ai_detection.py"]


def test_rubric_has_38_criteria_two_of_them_warnings():
    info = vendor_info.rubric_info()
    assert info["commit"] == PINNED
    assert info["criteria"] == 38
    # upstream #2215 added dependency_lockfiles with no severity, so a failure of it is a real fail, not a warning
    assert info["warning_criteria"] == ["effective_instruction_length", "score_provenance"]
    assert 'name = "dependency_lockfiles"' in vendor_info.RUBRIC_FILE.read_text()


def _harbor_python() -> Path | None:
    try:
        tool_dir = subprocess.run(["uv", "tool", "dir"], capture_output=True, text=True, timeout=30).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None
    for rel in ("harbor/Scripts/python.exe", "harbor/bin/python"):
        if tool_dir and (Path(tool_dir) / rel).exists():
            return Path(tool_dir) / rel
    return None


def test_harbor_check_accepts_the_rubric_with_severity():
    python = _harbor_python()
    if python is None:
        pytest.skip("harbor is not installed as a uv tool")
    code = (
        "import json, sys\n"
        "from harbor.cli.quality_checker.models import load_rubric\n"
        "from harbor.analyze.models import build_check_response_model\n"
        "r = load_rubric(__import__('pathlib').Path(sys.argv[1]))\n"
        "model = build_check_response_model(r)\n"
        "print(json.dumps({'criteria': len(r.criteria), 'fields': sorted(model.model_fields)}))\n"
    )
    proc = subprocess.run(
        [str(python), "-c", code, str(vendor_info.RUBRIC_FILE)],
        capture_output=True, text=True, timeout=120, env={**os.environ, "PYTHONUTF8": "1"},
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["criteria"] == 38
    assert "dependency_lockfiles" in out["fields"]
    assert "score_provenance" in out["fields"]


def test_failed_warning_criterion_does_not_block():
    results = [{"checks": {
        "verifiable": {"outcome": "pass"},
        "score_provenance": {"outcome": "fail"},
        "anti_cheat_robustness": {"outcome": "fail"},
        "gpu_types": {"outcome": "not_applicable"},
    }}]
    summary = vendor_info.rubric_summary(results, ["effective_instruction_length", "score_provenance"])
    assert summary == {
        "blocking_fails": ["anti_cheat_robustness"],
        "warnings": ["score_provenance"],
        "passed": 1,
        "not_applicable": 1,
    }


@pytest.mark.parametrize(
    "results,expected",
    [
        ([TbCheckResult("a", True, "")], ("passed", 1)),
        ([TbCheckResult("a", True, ""), TbCheckResult("b", False, "", skipped=True)], ("failed", None)),
        ([TbCheckResult("a", False, ""), TbCheckResult("b", False, "", skipped=True)], ("failed", 0)),
    ],
)
def test_a_check_that_did_not_run_is_never_a_pass(results, expected):
    assert tb_static_checks.stage_outcome(TbStaticCheckReport(results=results)) == expected


def _task(root: Path, tests_dockerfile: str, env_from: str) -> Path:
    (root / "environment").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "solution").mkdir()
    (root / "task.toml").write_text('[task]\nname = "terminal-bench/fixture-task"\n')
    (root / "instruction.md").write_text("Do the thing.\n")
    (root / "environment" / "Dockerfile").write_text(f"FROM {env_from}\nWORKDIR /app\n")
    (root / "tests" / "Dockerfile").write_text(tests_dockerfile)
    (root / "tests" / "requirements.txt").write_text("pytest==8.4.1\n")
    (root / "tests" / "test.sh").write_text("#!/bin/bash\necho 1 > /logs/verifier/reward.txt\n")
    (root / "solution" / "solve.sh").write_text("#!/bin/bash\ntrue\n")
    return root


UNLOCKED = (
    f"FROM {PINNED_IMAGE}\n"
    "COPY requirements.txt /tmp/requirements.txt\n"
    "# the line below installs without a lock\n"
    "RUN pip install --require-hashes -r /tmp/requirements.txt\n"
    "COPY . /tests/\n"
)
NO_INSTALLS = f"FROM {PINNED_IMAGE}\nCOPY . /tests/\n"


def _by_name(report: TbStaticCheckReport) -> dict[str, TbCheckResult]:
    return {r.name: r for r in report.results}


def _real_lint() -> None:
    """These run the real `harbor lint` with the vendored rules: skipped without Harbor 0.28+."""
    from app.services import versions

    version = versions.harbor_version() if shutil.which(get_settings().harbor_bin) else None
    if not versions.at_least(version, tb_static_checks.HARBOR_MIN_FOR_LINT_RULES):
        pytest.skip(f"needs harbor {tb_static_checks.HARBOR_MIN_FOR_LINT_RULES}+ (found {version})")


@pytest.fixture(scope="module")
def unlocked_report(tmp_path_factory) -> TbStaticCheckReport:
    _real_lint()
    task = _task(tmp_path_factory.mktemp("unlocked") / "extracted", UNLOCKED, "ubuntu:22.04")
    return tb_static_checks.run_tb_static_checks(task)


def test_every_rule_runs(unlocked_report):
    default, opt_in = vendor_info.lint_rules()
    builtins = list(tb_static_checks.harbor_default_rules() or ())
    assert builtins  # upstream's lint job runs Harbor's default rules too
    assert sorted(r.name for r in unlocked_report.results) == sorted(set(default + opt_in + builtins))
    assert unlocked_report.skip_count == 0


def test_lockfiles_fails_at_the_install_line(unlocked_report):
    result = _by_name(unlocked_report)["terminal-bench/lockfiles"]
    assert not result.passed and not result.skipped
    assert "tests/Dockerfile:4" in result.output
    assert "uv export --locked" in result.output


def test_unpinned_from_is_reported(unlocked_report):
    # ubuntu:22.04 in environment/Dockerfile: Harbor's unpinned-image, which upstream turns on.
    result = _by_name(unlocked_report)["unpinned-image"]
    assert not result.passed
    assert "environment/Dockerfile:1" in result.output


def test_the_task_is_linted_under_its_declared_name(unlocked_report):
    # The upload sits in a folder called "extracted"; the rules see "fixture-task".
    assert _by_name(unlocked_report)["terminal-bench/task-package-name"].passed
    assert _by_name(unlocked_report)["terminal-bench/task-slug"].passed


def test_lockfiles_passes_without_installs(tmp_path):
    _real_lint()
    task = _task(tmp_path / "fixture-task", NO_INSTALLS, PINNED_IMAGE)
    report = tb_static_checks.run_tb_static_checks(task)
    assert _by_name(report)["terminal-bench/lockfiles"].passed
    assert _by_name(report)["unpinned-image"].passed
