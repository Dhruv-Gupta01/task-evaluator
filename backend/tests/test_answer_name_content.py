"""A file named like an answer is only a lead: the contents decide (Answer Exposure, `answer_like_name`)."""
from pathlib import Path

from app.services import answer_exposure

SECRET = "9876543210123"


def task(root: Path, visible: str) -> Path:
    (root / "environment" / "regression").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "environment" / "regression" / "expected_reg_report.json").write_text(visible)
    (root / "tests" / "test_x.py").write_text(f"def test_a():\n    assert result == {SECRET}\n")
    return root


def kinds(root: Path) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for f in answer_exposure.scan(root)["findings"]:
        out.setdefault(f["kind"], set()).add(f["severity"])
    return out


def test_a_name_alone_is_info(tmp_path):
    found = kinds(task(tmp_path, '{"note": "a layout example", "rows": []}'))
    assert found["answer_like_name"] == {"info"}


def test_a_file_that_holds_an_expected_value_is_a_warning(tmp_path):
    found = kinds(task(tmp_path, f'{{"total": {SECRET}}}'))
    assert "warn" in found["answer_like_name"]
