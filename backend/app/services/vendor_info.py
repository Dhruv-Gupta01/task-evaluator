"""Which upstream rule set the vendored Terminal-Bench files come from, read from the
files themselves so no count or commit is hard-coded anywhere else (K12)."""

import re
import tomllib
from datetime import UTC, date, datetime
from pathlib import Path

from app.config import get_settings

VENDOR_DIR = Path(__file__).resolve().parents[2] / "vendor"
LINT_DIR = VENDOR_DIR / "tb_lint"
RUBRIC_FILE = VENDOR_DIR / "tb_prompts" / "task-implementation.toml"
DIFF_SCRIPT = "backend/scripts/diff_vendored_checks.py"


def _provenance(folder: Path, today: date | None = None) -> dict:
    info: dict = {"commit": None, "date": None, "age_days": None, "stale": False, "reminder": None}
    try:
        text = (folder / "PROVENANCE.md").read_text(encoding="utf-8")
    except OSError:
        return info
    m = re.search(r"Commit:\s*`([0-9a-f]{7,40})`(?:\s*\(([\d-]+)\))?", text)
    if not m:
        return info
    info["commit"], info["date"] = m.group(1), m.group(2)
    if info["date"]:
        try:
            pinned = date.fromisoformat(info["date"])
        except ValueError:
            return info
        info["age_days"] = ((today or datetime.now(UTC).date()) - pinned).days
        limit = get_settings().vendor_stale_days
        if limit and info["age_days"] > limit:
            info["stale"] = True
            info["reminder"] = (
                f"The vendored upstream commit is {info['age_days']} days old (limit {limit}). "
                f"Run `uv run python {DIFF_SCRIPT}` to see what upstream changed."
            )
    return info


_RULE_RE = re.compile(r"@rule\((.*?)\)\s*\ndef ", re.S)
_NAME_RE = re.compile(r'name\s*=\s*"([^"]+)"')


def lint_rules() -> tuple[list[str], list[str]]:
    """(rules that run by default, opt-in rules), read from the vendored rule files and the
    vendored dataset.toml's extend-select. An opt-in rule (`enabled=False`, i.e.
    terminal-bench/cpu-threads) is advisory upstream: its CI runs it in a non-blocking job."""
    default: list[str] = []
    opt_in: list[str] = []
    for path in sorted((LINT_DIR / "rules").glob("*.py")):
        for block in _RULE_RE.findall(path.read_text(encoding="utf-8")):
            m = _NAME_RE.search(block)
            if m:
                (opt_in if re.search(r"enabled\s*=\s*False", block) else default).append(m.group(1))
    try:
        lint = tomllib.loads((LINT_DIR / "dataset.toml").read_text())["metadata"]["harbor"]["lint"]
        default += [name for name in lint.get("extend-select", []) if name not in default]
    except (OSError, KeyError, TypeError, tomllib.TOMLDecodeError):
        pass
    return sorted(default), sorted(opt_in)


def lint_info(today: date | None = None) -> dict:
    """Commit, date, age and the number of Terminal-Bench lint rules that run (the default ones
    plus the opt-in advisory ones)."""
    info = _provenance(LINT_DIR, today)
    default, opt_in = lint_rules()
    info["rules"] = len(default) + len(opt_in)
    return info


def rubric_info(today: date | None = None) -> dict:
    """Commit, date, age, the number of [[criteria]] in the vendored TB rubric and the
    names of its warning-level criteria (`severity = "warning"`)."""
    info = _provenance(RUBRIC_FILE.parent, today)
    try:
        criteria = tomllib.loads(RUBRIC_FILE.read_text(encoding="utf-8")).get("criteria") or []
    except (OSError, tomllib.TOMLDecodeError):
        criteria = []
    info["criteria"] = len(criteria)
    info["warning_criteria"] = sorted(c["name"] for c in criteria if c.get("severity") == "warning")
    return info


def rubric_summary(results: list[dict], warning_criteria: list[str],
                   platform_notes: dict[str, str] | None = None) -> dict:
    """Sorts `harbor check` outcomes by severity (G2b). Harbor 0.23.0 ignores the
    rubric's `severity` field and reports a plain fail, so a failed warning-level
    criterion is moved to `warnings` here: it is shown, but it does not block.
    `platform_notes` does the same for a criterion the platform's own code shows to be unfounded, and records why."""
    summary: dict = {"blocking_fails": [], "warnings": [], "passed": 0, "not_applicable": 0}
    warn = set(warning_criteria)
    for result in results:
        for name, check in (result.get("checks") or {}).items():
            outcome = check.get("outcome") if isinstance(check, dict) else None
            if outcome == "fail":
                note = (platform_notes or {}).get(name)
                if note:
                    summary.setdefault("platform_notes", {})[name] = note
                summary["warnings" if note or name in warn else "blocking_fails"].append(name)
            elif outcome == "pass":
                summary["passed"] += 1
            elif outcome == "not_applicable":
                summary["not_applicable"] += 1
    return summary
