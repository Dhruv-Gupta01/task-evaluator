import json
from pathlib import Path

from app.services import instruction_style
from app.services.static_checks import HARD_WORD_CEILING, StaticCheckReport, check_instruction, list_line_numbers


def _run(tmp_path: Path, text: str) -> dict[str, str]:
    p = tmp_path / "instruction.md"
    p.write_text(text)
    report = StaticCheckReport()
    check_instruction(p, report)
    return {r.name: r.severity for r in report.results}


def test_numbered_lettered_and_bullet_lists_fail(tmp_path):
    assert _run(tmp_path, "Do this:\n1. one\n2. two\n")["instruction_no_bullets"] == "fail"
    assert _run(tmp_path, "Do this:\n(a) one\nb) two\n")["instruction_no_bullets"] == "fail"
    assert _run(tmp_path, "Do this:\n- one\n")["instruction_no_bullets"] == "fail"


def test_prose_and_code_blocks_are_not_lists(tmp_path):
    prose = "Write a tool. It reads 3.5 values and\nwrites 2 files.\n"
    assert _run(tmp_path, prose)["instruction_no_bullets"] == "info"
    fenced = "Run it:\n```\n1. not a list\n```\n"
    assert list_line_numbers(fenced) == []


def test_hard_word_ceiling(tmp_path):
    assert _run(tmp_path, "word " * (HARD_WORD_CEILING + 1))["instruction_word_count"] == "fail"
    assert _run(tmp_path, "word " * 400)["instruction_word_count"] == "warn"


def _logs(*fails):
    return json.dumps({"results": [{"name": n, "severity": "fail", "message": "x"} for n in fails]})


def test_ruling_clears_only_a_style_only_failure():
    ok = {"ruling": "approved", "fingerprint": "f"}
    style = _logs("instruction_no_bullets")
    assert instruction_style.effective("failed", style, ok, "f") == ("passed", False)
    assert instruction_style.effective("failed", style, {**ok, "ruling": "disapproved"}, "f") == ("failed", False)
    assert instruction_style.effective("failed", style, ok, "other") == ("failed", True)
    assert instruction_style.effective("failed", _logs("instruction_no_bullets", "task_toml_format"), ok, "f")[0] == "failed"
    assert instruction_style.effective("failed", _logs("task_toml_format"), ok, "f") == ("failed", False)
    assert instruction_style.effective("failed", style, None, "f") == ("failed", False)
