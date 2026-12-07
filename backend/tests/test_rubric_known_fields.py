"""The TB rubric's `task_toml_schema` criterion judges field names against a list written into its own guidance,
which lacks Harbor fields this platform requires (`environment.network_mode`) and the platform's own
`metadata.oracle_solutions`. Found on collab-editor-desync (2026-12-01): a task that follows the platform's rules
got a blocking fail. Code decides instead: when every field is one Harbor knows or the platform requires, that
failure is shown as a non-blocking warning with the reason. An invented field still blocks."""

from pathlib import Path

import pytest

from app.services import toml_format, vendor_info

SAMPLE = Path(__file__).resolve().parents[2] / "examples" / "smoke-task" / "task.toml"
FAILED = [{"checks": {"task_toml_schema": {"outcome": "fail"}, "other": {"outcome": "fail"}}}]


def _task(tmp_path, old="", new=""):
    text = SAMPLE.read_text()
    if old:
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    (tmp_path / "task.toml").write_text(text)
    return tmp_path


def test_a_task_that_follows_the_platform_rules_gets_a_note(tmp_path):
    note = toml_format.known_fields_note(_task(tmp_path))
    assert note and "oracle_solutions" in note and "network_mode" in note


@pytest.mark.parametrize("old,new", [
    ("gpus = 0\n", 'gpus = 0\nskills = "x"\n'),                       # invented, in a Harbor section
    ('category = "Software"\n', 'category = "Software"\nnotes = "x"\n'),   # invented metadata field
    ("[metadata]\n", '[task]\nname = "a/b"\nprerequisites = "x"\n\n[metadata]\n'),  # invented [task] field
    ("artifacts = ", 'estimated_difficulty = "hard"\nartifacts = '),  # invented at the top level
])
def test_an_invented_field_gets_no_note(tmp_path, old, new):
    assert toml_format.known_fields_note(_task(tmp_path, old, new)) is None


def test_an_unreadable_task_toml_gets_no_note(tmp_path):
    assert toml_format.known_fields_note(tmp_path) is None


def test_the_noted_criterion_becomes_a_warning_and_says_why():
    summary = vendor_info.rubric_summary(FAILED, [], {"task_toml_schema": "why"})
    assert summary["blocking_fails"] == ["other"]
    assert summary["warnings"] == ["task_toml_schema"]
    assert summary["platform_notes"] == {"task_toml_schema": "why"}


def test_without_a_note_it_still_blocks():
    summary = vendor_info.rubric_summary(FAILED, [], {})
    assert summary["blocking_fails"] == ["task_toml_schema", "other"] and "platform_notes" not in summary


def test_a_note_changes_nothing_when_the_criterion_passed():
    summary = vendor_info.rubric_summary([{"checks": {"task_toml_schema": {"outcome": "pass"}}}], [],
                                         {"task_toml_schema": "why"})
    assert summary["passed"] == 1 and summary["warnings"] == [] and "platform_notes" not in summary
