"""Show how the vendored Terminal-Bench checks differ from upstream's current ones.

    uv run python backend/scripts/diff_vendored_checks.py

Clones upstream (shallow) into a temp dir and compares scripts/lint/rules/ with
backend/vendor/tb_lint/rules/, the lint section of tasks/dataset.toml with
backend/vendor/tb_lint/dataset.toml, scripts/checks/check_ai_detection.py with its copy in
backend/vendor/tb_checks/scripts/, and docs/prompts/ with backend/vendor/tb_prompts/.
It only prints: update the vendored files and PROVENANCE.md by hand after reading
the differences, so a refresh never changes results unnoticed.
"""

import difflib
import subprocess
import tomllib
import sys
import tempfile
from pathlib import Path

UPSTREAM = "https://github.com/harbor-framework/terminal-bench"
VENDOR = Path(__file__).resolve().parents[1] / "vendor"
PAIRS = (
    ("scripts/lint/rules", VENDOR / "tb_lint" / "rules"),
    ("docs/prompts", VENDOR / "tb_prompts"),
)
# Single files whose upstream folder holds other files the platform does not use.
FILES = (("scripts/checks/check_ai_detection.py", VENDOR / "tb_checks" / "scripts" / "check_ai_detection.py"),)


def _lint_section(path: Path, rules_path: str) -> dict | None:
    """A dataset.toml's [metadata.harbor.lint], with its rules path made comparable."""
    try:
        lint = tomllib.loads(path.read_text())["metadata"]["harbor"]["lint"]
    except (OSError, KeyError, TypeError, tomllib.TOMLDecodeError):
        return None
    return {**lint, "rules": ["<rules>" if r == rules_path else r for r in lint.get("rules", [])]}


def _show(label: str, a: str, b: str) -> None:
    print(f"CHANGED: {label}")
    diff = difflib.unified_diff(a.splitlines(), b.splitlines(), "vendored", "upstream", lineterm="", n=1)
    print("\n".join(list(diff)[:40]), "\n")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="tb-upstream-") as tmp:
        clone = subprocess.run(["git", "clone", "--depth", "1", "-q", UPSTREAM, tmp], capture_output=True, text=True)
        if clone.returncode:
            print(f"clone failed: {clone.stderr.strip()}")
            return 2
        head = subprocess.run(["git", "-C", tmp, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        print(f"upstream HEAD: {head}\n(see PROVENANCE.md in the vendor folders for the pinned commit)\n")
        changed = 0
        for upstream_dir, local_dir in PAIRS:
            up, local = Path(tmp) / upstream_dir, local_dir
            up_files = {p.name for p in up.iterdir() if p.is_file()} if up.is_dir() else set()
            local_files = {p.name for p in local.iterdir() if p.is_file() and p.name != "PROVENANCE.md"}
            for name in sorted(up_files - local_files):
                print(f"NEW upstream: {upstream_dir}/{name}")
                changed += 1
            for name in sorted(local_files - up_files):
                print(f"REMOVED upstream: {upstream_dir}/{name}")
                changed += 1
            for name in sorted(up_files & local_files):
                a, b = (local / name).read_text(errors="replace"), (up / name).read_text(errors="replace")
                if a != b:
                    changed += 1
                    _show(f"{upstream_dir}/{name}", a, b)
        for upstream_file, local_file in FILES:
            up = Path(tmp) / upstream_file
            if not up.is_file():
                print(f"REMOVED upstream: {upstream_file}")
                changed += 1
            elif up.read_text(errors="replace") != local_file.read_text(errors="replace"):
                changed += 1
                _show(upstream_file, local_file.read_text(errors="replace"), up.read_text(errors="replace"))
        ours = _lint_section(VENDOR / "tb_lint" / "dataset.toml", "rules")
        theirs = _lint_section(Path(tmp) / "tasks" / "dataset.toml", "../scripts/lint/rules")
        if ours != theirs:
            changed += 1
            print(f"CHANGED: tasks/dataset.toml [metadata.harbor.lint]\n  vendored: {ours}\n  upstream: {theirs}\n")
        print(f"{changed} file(s) differ." if changed else "Vendored files match upstream.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
