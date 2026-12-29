"""Live logs: what a running stage is writing, read from the files Harbor, the agent, the grader
and `docker build` leave under `storage/submissions/<id>/` while it runs.

Read-only: nothing here starts, stops or changes a run. The files are written by agents and task
code, so a path must resolve inside the submission's folder with no symlink on the way, only known
log names are served, `artifacts/` (the agent's own output) is never walked, and every text goes
through `redaction.redact_secrets` before it leaves.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from app.services.redaction import redact_secrets

# The folders (relative to the submission's folder) each console stage writes into.
STAGE_DIRS: dict[str, tuple[str, ...]] = {
    "build": ("live",),
    "fresh_build": ("live", "runs/fresh_build"),
    "oracle": ("runs/oracle", "runs/oracle_stress"),
    "nop": ("runs/nop",),
    "agent_trials": ("runs/agent",),
    "evidence_set": ("runs/agent", "runs/analysis"),
    "cheat_trial": ("runs/cheat_trial",),
    "tier0": ("runs/tier0_harbor", "runs/tier0_oracle"),
    "tier1": ("tier1/runs",),
    "tier2": ("tier2/runs",),
    "tier_cycle": ("tier_cycle", "tier1/runs", "tier2/runs", "runs/tier0_harbor", "runs/tier0_oracle"),
    "variant_probe": ("runs/variant_probe",),
    "weak_probe": ("runs/weak_probe",),
    "edge_cases": ("runs/edge_cases",),
    "hash_proof": ("runs/hash_proof",),
    "failure_analysis": ("runs/analysis",),
    "rubric_check": ("runs/rubric_check",),
    "regrade": ("runs/regrade",),
}
# Only the build's own file in live/ belongs to each of the two build stages.
_LIVE_FILE = {"build": "build.log", "fresh_build": "fresh-build.log"}

# What each served file is, by name. "append" files grow; "snapshot" files are rewritten.
KINDS: dict[str, tuple[str, str]] = {
    "trajectory.json": ("Agent steps", "snapshot"),
    "terminus_2.pane": ("Agent's terminal", "snapshot"),
    "claude-code.txt": ("Claude Code output", "append"),
    "codex.txt": ("Codex output", "append"),
    "trial.log": ("Trial log", "append"),
    "test-stdout.txt": ("Grader output", "append"),
    "exception.txt": ("Error", "append"),
    "job.log": ("Harbor job log", "append"),
    "build.log": ("Docker build", "append"),
    "fresh-build.log": ("Docker build (no cache)", "append"),
}
# Folders never walked: the agent's output, and task copies (instructions, tests, solutions).
_SKIP_DIRS = {"artifacts", "environment", "tests", "solution", "extracted", "hardened", "maintainer", "node_modules"}
_MAX_DEPTH = 6
MAX_SOURCES = 60
CHUNK = 256 * 1024
SNAPSHOT_CHARS = 160_000
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[()][A-Za-z0-9]|\r(?!\n)")


def _kind(path: Path) -> tuple[str, str] | None:
    if path.name in KINDS:
        return KINDS[path.name]
    if path.suffix == ".out":
        return ("Harbor output", "append")
    return None


def _safe(sub_dir: Path, rel: str) -> Path | None:
    """The file `rel` names inside `sub_dir`, or None when it leaves the folder, passes through a
    symlink, is not a regular file or is not a known log."""
    if not rel or rel.startswith(("/", "\\")) or "\\" in rel:
        return None
    parts = Path(rel).parts
    if any(p in ("", ".", "..") for p in parts) or any(p in _SKIP_DIRS for p in parts[:-1]):
        return None
    path = sub_dir
    for part in parts:
        path = path / part
        try:
            if path.is_symlink():
                return None
        except OSError:
            return None
    try:
        if not path.resolve().is_relative_to(sub_dir.resolve()) or not path.is_file():
            return None
    except OSError:
        return None
    return path if _kind(path) else None


def _walk(root: Path):
    """Regular files under root, depth-limited, symlinks neither followed nor returned."""
    if not root.is_dir() or root.is_symlink():
        return
    base = len(root.parts)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        here = Path(dirpath)
        dirnames[:] = [
            d
            for d in dirnames
            if d not in _SKIP_DIRS
            and not d.endswith("-task")
            and not (here / d).is_symlink()
            and len(here.parts) - base < _MAX_DEPTH
        ]
        for name in filenames:
            path = here / name
            if not path.is_symlink():
                yield path


def _label(path: Path, stage_root: Path) -> str:
    """'agent-40b823b0 · 3LmD2pU · Agent steps': job, trial and what the file is."""
    what = _kind(path)[0]  # type: ignore[index]
    rel = path.relative_to(stage_root).parts[:-1]
    rel = tuple(p for p in rel if p not in ("agent", "verifier", "harbor"))
    names = [p.split("__", 1)[1] if "__" in p else p for p in rel]
    if path.suffix == ".out":
        names.append(path.stem)
    return " · ".join([*names, what]) if names else what


def _trial_dirs(stage_root: Path) -> list[Path]:
    seen: list[Path] = []
    for path in _walk(stage_root):
        if path.name == "trial.log" or (path.name == "trajectory.json" and path.parent.name == "agent"):
            trial = path.parent if path.name == "trial.log" else path.parent.parent
            if trial not in seen:
                seen.append(trial)
    return seen


def _trial_summary(trial: Path, sub_dir: Path, stage_root: Path) -> dict:
    """Turns, cost so far, the last command and, once Harbor wrote result.json, the reward."""
    turns, cost, last = 0, None, None
    try:
        doc = json.loads((trial / "agent" / "trajectory.json").read_text())
        steps = doc.get("steps") or []
        turns = sum(1 for s in steps if s.get("source") == "agent")
        cost = (doc.get("final_metrics") or {}).get("total_cost_usd")
        for call in (c for step in reversed(steps) for c in reversed(step.get("tool_calls") or [])):
            args = call.get("arguments") or {}
            text = args.get("keystrokes") or args.get("command") if isinstance(args, dict) else None
            lines = [ln for ln in str(text or "").strip().splitlines() if ln.strip()]
            if lines:
                last = lines[0][:160]
                break
    except (OSError, ValueError, AttributeError):
        pass
    from app.services.harbor_runner import trailing_empty_steps

    empty_steps = trailing_empty_steps(trial / "agent" / "trajectory.json")
    finished, reward = False, None
    try:
        result = json.loads((trial / "result.json").read_text())
        finished = bool(result.get("finished_at")) or result.get("verifier_result") is not None
        reward = ((result.get("verifier_result") or {}).get("rewards") or {}).get("reward")
    except (OSError, ValueError, AttributeError):
        pass
    return {
        "label": " · ".join(
            p.split("__", 1)[1] if "__" in p else p
            for p in trial.relative_to(stage_root).parts
            if p != "harbor"
        ),
        "path": str(trial.relative_to(sub_dir)),
        "turns": turns,
        "cost_usd": float(cost) if isinstance(cost, (int, float)) else None,
        "last_command": redact_secrets(last) if last else None,
        "empty_steps": empty_steps,
        "finished": finished,
        "reward": reward if isinstance(reward, (int, float)) else None,
        "modified": _mtime(trial / "agent" / "trajectory.json") or _mtime(trial / "trial.log"),
    }


def request_stop(sub_dir: Path, rel: str) -> str:
    """Ask the Harbor job that runs one unfinished trial to stop (it removes its containers). `rel` is the
    trial folder as `sources` lists it (`path`). The job notices within about 10 seconds. Returns the job
    name; raises ValueError with a reason when the path is not a running trial of this submission."""
    parts = Path(rel).parts
    if not parts or Path(rel).is_absolute() or ".." in parts or "harbor" not in parts:
        raise ValueError("not a trial folder")
    trial = sub_dir / rel
    root = sub_dir.resolve()
    if trial.is_symlink() or trial.parent.is_symlink() or not trial.is_dir():
        raise ValueError("no such trial")
    if root not in trial.resolve().parents or "artifacts" in parts:
        raise ValueError("not a trial folder")
    if (trial / "result.json").exists():
        raise ValueError("this trial has already finished")
    from app.services.harbor_runner import STOP_REQUEST_FILE

    (trial.parent / STOP_REQUEST_FILE).write_text("stop requested from the page\n")
    return trial.parent.name


def _mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def sources(sub_dir: Path, stage: str, since: float | None = None) -> dict:
    """The log files a stage has written (newest first, files older than `since` left out, a
    minute of slack for clocks) and a one-line state per agent trial."""
    out: list[dict] = []
    trials: list[dict] = []
    for rel_root in STAGE_DIRS.get(stage, ()):
        root = sub_dir / rel_root
        for path in _walk(root):
            if rel_root == "live" and path.name != _LIVE_FILE.get(stage):
                continue
            kind = _kind(path)
            mtime = _mtime(path)
            if not kind or mtime is None or (since is not None and mtime < since - 60):
                continue
            out.append(
                {
                    "path": str(path.relative_to(sub_dir)),
                    "label": _label(path, root),
                    "kind": kind[0],
                    "mode": kind[1],
                    "size": path.stat().st_size,
                    "modified": mtime,
                }
            )
        if rel_root != "live":
            for trial in _trial_dirs(root):
                summary = _trial_summary(trial, sub_dir, root)
                if since is None or (summary["modified"] or 0) >= since - 60:
                    trials.append(summary)
    out.sort(key=lambda s: s["modified"], reverse=True)
    trials.sort(key=lambda t: t["modified"] or 0)
    return {"stage": stage, "sources": out[:MAX_SOURCES], "trials": trials, "now": time.time()}


def read(sub_dir: Path, rel: str, offset: int = 0) -> dict | None:
    """New text of one file from `offset` (append files), or the whole current text (snapshot
    files, the agent's steps rendered as a transcript). None when the path is not allowed."""
    path = _safe(sub_dir, rel)
    if path is None:
        return None
    _, mode = _kind(path)  # type: ignore[misc]
    stat = path.stat()
    if mode == "snapshot":
        if path.name == "trajectory.json":
            from app.services.tier1.hacker import condense_trajectory

            text = condense_trajectory(path.parent.parent, max_chars=SNAPSHOT_CHARS)
        else:
            text = path.read_bytes()[-SNAPSHOT_CHARS:].decode(errors="replace")
        return {
            "path": rel,
            "mode": mode,
            "text": redact_secrets(_ANSI.sub("", text)),
            "offset": stat.st_size,
            "size": stat.st_size,
            "skipped": 0,
            "modified": stat.st_mtime,
        }
    offset = max(0, int(offset))
    if offset > stat.st_size:  # the file was rewritten (a new build): start again
        offset = 0
    skipped = 0
    if offset == 0 and stat.st_size > CHUNK:  # a long file: show its end, not its start
        offset = skipped = stat.st_size - CHUNK
    with open(path, "rb") as fh:
        fh.seek(offset)
        data = fh.read(CHUNK)
    start = offset
    if skipped:  # begin at a whole line
        first = data.find(b"\n")
        if 0 <= first < 4096:
            data = data[first + 1 :]
            start += first + 1
            skipped = start
    # Hold back a half-written last line while the file is still growing.
    if data and not data.endswith(b"\n") and time.time() - stat.st_mtime <= 5:
        cut = data.rfind(b"\n")
        if cut >= 0:
            data = data[: cut + 1]
    return {
        "path": rel,
        "mode": mode,
        "text": redact_secrets(_ANSI.sub("", data.decode(errors="replace"))),
        "offset": start + len(data),
        "size": stat.st_size,
        "skipped": skipped,
        "modified": stat.st_mtime,
    }
