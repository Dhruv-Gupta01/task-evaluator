"""Idea Review's list of existing tasks covers upstream's current and retired tasks (scripts/build_existing_tasks.py)."""
import importlib.util
from pathlib import Path

from app.services import generators

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "build_existing_tasks.py"


def load_script():
    spec = importlib.util.spec_from_file_location("build_existing_tasks", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_list_has_current_and_retired_tasks_and_idea_review_reads_it():
    text = generators.EXISTING_TASKS.read_text(encoding="utf-8")
    assert "## Current tasks (`tasks/`, 52)" in text and "## Retired tasks (`legacy/`, 104" in text
    assert sum(1 for line in text.splitlines() if line.startswith("- ")) == 156
    assert "harbor-canary" not in text and "<!--" not in text
    assert "adaptive-rejection-sampler" in text  # a retired task still counts
    assert "orchestral-transcription" in text  # added upstream 2026-12-09 (01494da)


def test_a_task_line_has_its_category_and_first_sentence_without_the_canary(tmp_path):
    build = load_script()
    task = tmp_path / "tasks" / "demo-task"
    task.mkdir(parents=True)
    (task / "task.toml").write_text('[metadata]\ncategory = "Software"\nsubcategory = "Testing"\n')
    (task / "instruction.md").write_text("<!-- harbor-canary GUID x -->\n# Title\nFix the parser. Then more text.\n")
    assert build.task_line(task) == "- demo-task (Software / Testing): Fix the parser."
    (tmp_path / "legacy" / "old-task").mkdir(parents=True)
    (tmp_path / "legacy" / "old-task" / "task.toml").write_text("")
    assert build.lines_for(tmp_path / "legacy") == ["- old-task (no category):"]
    assert build.first_sentence("x" * 400).endswith("...")
