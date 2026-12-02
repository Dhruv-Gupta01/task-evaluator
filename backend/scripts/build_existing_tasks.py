"""Rebuild backend/vendor/tb_prompts/existing-tasks.md, the list Idea Review checks a new task idea against.

    uv run python scripts/build_existing_tasks.py --commit <sha>             # clones upstream into a temp folder
    uv run python scripts/build_existing_tasks.py --repo-dir <checkout>      # reads a checkout you already have

Upstream keeps its current tasks in tasks/ and the ones it retired in legacy/ (on 2026-11-21, 15 tasks that frontier
models solve every time were moved there for TB5). A new idea must differ from both, so both are listed, in two sections. Each line is the task's
folder name, category / subcategory from task.toml, and the first sentence of its instruction.md (clipped), the
same format the list had before. The file is rebuilt from scratch every time, never edited by hand.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

UPSTREAM = "https://github.com/harbor-framework/terminal-bench"
OUT = Path(__file__).resolve().parents[1] / "vendor" / "tb_prompts" / "existing-tasks.md"
MAX_SENTENCE = 240


def first_sentence(text: str) -> str:
    """The instruction's first sentence, without HTML comments (upstream puts its canary GUID in one) and headings."""
    text = re.sub(r"<!--.*?-->", " ", text, flags=re.S)
    text = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    flat = " ".join(text.split())
    match = re.search(r"(.+?[.!?])(?:\s|$)", flat)
    sentence = match.group(1) if match else flat
    return sentence if len(sentence) <= MAX_SENTENCE else sentence[:MAX_SENTENCE].rstrip() + "..."


def task_line(folder: Path) -> str | None:
    toml_path, instruction = folder / "task.toml", folder / "instruction.md"
    if not toml_path.is_file():
        return None
    try:
        meta = tomllib.loads(toml_path.read_text(encoding="utf-8")).get("metadata") or {}
    except (tomllib.TOMLDecodeError, UnicodeDecodeError):
        meta = {}
    category = " / ".join(str(meta[k]) for k in ("category", "subcategory") if meta.get(k)) or "no category"
    sentence = first_sentence(instruction.read_text(encoding="utf-8", errors="replace")) if instruction.is_file() else ""
    return f"- {folder.name} ({category}): {sentence}".rstrip()


def lines_for(root: Path) -> list[str]:
    if not root.is_dir():
        return []
    return [line for d in sorted(p for p in root.iterdir() if p.is_dir()) if (line := task_line(d))]


def build(repo: Path) -> str:
    sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "--short=7", "HEAD"], capture_output=True, text=True).stdout.strip()
    date = subprocess.run(["git", "-C", str(repo), "log", "-1", "--format=%cs"], capture_output=True, text=True).stdout.strip()
    current, legacy = lines_for(repo / "tasks"), lines_for(repo / "legacy")
    return "\n".join([
        "# Existing Terminal Bench tasks",
        "",
        f"Source: upstream `tasks/` and `legacy/` folders at commit {sha} ({date}), rebuilt by "
        "`backend/scripts/build_existing_tasks.py`. Each line: name (category / subcategory): first sentence of its "
        "instruction. A proposal must differ from all of these, including the retired ones.",
        "",
        f"## Current tasks (`tasks/`, {len(current)})",
        "",
        *current,
        "",
        f"## Retired tasks (`legacy/`, {len(legacy)}: no longer in the current set, but a new idea must still differ from them)",
        "",
        *legacy,
        "",
    ])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--repo-dir", type=Path, help="an upstream checkout, already at the commit you want")
    source.add_argument("--commit", help="clone upstream and use this commit")
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()
    if args.repo_dir:
        text = build(args.repo_dir)
    else:
        with tempfile.TemporaryDirectory(prefix="tb-upstream-") as tmp:
            for cmd in (["git", "clone", "-q", UPSTREAM, tmp], ["git", "-C", tmp, "checkout", "-q", args.commit]):
                if subprocess.run(cmd, capture_output=True).returncode:
                    print("failed:", " ".join(cmd), file=sys.stderr)
                    return 2
            text = build(Path(tmp))
    args.out.write_text(text, encoding="utf-8")
    print(f"wrote {args.out} ({sum(1 for line in text.splitlines() if line.startswith('- '))} tasks)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
