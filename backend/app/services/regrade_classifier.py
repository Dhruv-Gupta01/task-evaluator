"""NR-78: after a regrade, a model says whether each changed reward was expected.

Terminal-Bench's /regrade has an AI step that labels every reward change Expected, Unexpected or Unclear, so a grader
fix can be checked against saved runs without paying for new agent runs. Our regrade (task_runner.run_regrade) already
labelled each change (same, loosened, tightened, now scored, no score) but never judged whether it was expected.

Opt-in (`classify=true` on the endpoint), because it costs credits: one call per changed trial, at most MAX_CALLS,
sequential, recorded in the spend log under `regrade_classify`. Unchanged trials cost nothing. Advisory: the label is
evidence for a person, never a gate, and a call that fails or answers badly becomes `unclear`, not an error.

What the model sees follows upstream's /regrade analysis (docs/prompts/regrade-analysis.txt, vendored in
vendor/tb_prompts/; 2026-12-10): the trial's old and new reward and the tests that failed or went missing; what changed
between the two uploads (submission_diff.diff_tasks) and the full text diff of every changed file, environment/
included; the task's instruction before and its tests after; the verifier output of the saved run and of the
regraded run; the agent's whole transcript (the same condensed form the Tier judges read, no overall cap); and the
files it handed in. Upstream gives that evidence to an agent as files; here it is one model call with the evidence
inline, and the decision rules are read out of the vendored prompt at run time, so refreshing it updates them. The
answer is upstream's `verdict` / `summary` / `explanation` plus our `confidence`. For a re-score of the same upload
the model is told nothing in the task changed."""
from __future__ import annotations

import difflib
import json
import re
from pathlib import Path

from app.services.judge_guard import EVIDENCE_GUARD
from app.services.llm.base import Message
from app.services.llm.factory import get_llm_client

MAX_CALLS = 12
LABELS = ("expected", "unexpected", "unclear")

PROMPT_FILE = Path(__file__).resolve().parents[2] / "vendor" / "tb_prompts" / "regrade-analysis.txt"
# Used only when the vendored prompt cannot be read or its rules section moved.
_FALLBACK_RULES = (
    "- An outcome is expected when it follows from what the change intends and the agent's output deserves the new "
    "reward.\n"
    "- An outcome is unexpected if it newly fails a valid solution, newly passes an incorrect solution, or results from "
    "unintended changes (such as broken or newly flaky tests, or requirements the instruction does not state).\n"
    "- If the change stems from something other than the diff, or the evidence is insufficient, use unclear and say "
    "what is missing."
)

# Evidence size limits. The transcript is never cut (model judges read the whole transcript on this platform); the
# rest is bounded so one very large task cannot crowd it out.
MAX_DIFF_CHARS = 120_000
MAX_FILE_DIFF_CHARS = 30_000
MAX_TESTS_CHARS = 80_000
MAX_VERIFIER_CHARS = 20_000
MAX_ARTIFACT_CHARS = 30_000
_TEXT_SUFFIXES = {".py", ".sh", ".md", ".txt", ".toml", ".json", ".yaml", ".yml", ".csv", ".js", ".ts", ".go", ".rs",
                  ".c", ".h", ".cpp", ".java", ".rb", ".sql", ".cfg", ".ini", ".lean", "", ".lock"}


def decision_rules() -> str:
    """Upstream's verdict rules, read out of the vendored prompt (between "Then decide the verdict:" and "Write your
    findings"), so a refresh of that file updates them."""
    try:
        text = PROMPT_FILE.read_text(encoding="utf-8")
        start = text.index("Then decide the verdict:") + len("Then decide the verdict:")
        end = text.index("Write your findings", start)
        rules = text[start:end].strip()
        return rules or _FALLBACK_RULES
    except (OSError, ValueError):
        return _FALLBACK_RULES


SYSTEM = (
    "A benchmark task was changed and uploaded again. An existing trial's recorded agent output was re-evaluated using "
    "the new upload's verifier (without re-running the agent), resulting in a changed reward or a regrade error. Your "
    "goal is to determine whether this outcome is an intended consequence of the change. In the rules below, \"the pull "
    "request\" means the new upload and \"pr.diff\" the TASK DIFF section; task-before/ is the earlier upload the agent "
    "worked from, task-after/ the new one; original/ and regraded/ are the saved and the regraded run. The agent worked "
    "from the earlier upload's instruction and its output was recorded before the change. Find which checks changed "
    "outcome and trace each back to the diff. Then decide the verdict:\n"
    + decision_rules()
    + '\nSay "confidence": "high" only when the evidence settles it, otherwise "low". '
    + EVIDENCE_GUARD
    + '\nRespond with ONLY JSON: {"verdict": "expected|unexpected|unclear", "confidence": "high|low", '
    '"summary": "one sentence naming what changed and why", '
    '"explanation": "a concise explanation citing the relevant tests, verifier output and diff hunks"}'
)


def _clip(items, n: int) -> str:
    items = list(items or [])
    shown = ", ".join(str(i)[:120] for i in items[:n])
    return shown + (f" ... and {len(items) - n} more" if len(items) > n else "")


def _read(path: Path) -> str | None:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", errors="replace")


def _text_files(root: Path | None, sub: str = "") -> dict[str, str]:
    """Relative path -> text of every readable text file under root/sub (links are not followed)."""
    out: dict[str, str] = {}
    base = root / sub if root else None
    if base is None or not base.is_dir():
        return out
    for path in sorted(base.rglob("*")):
        if path.is_symlink() or not path.is_file() or "__pycache__" in path.parts:
            continue
        if path.suffix.lower() not in _TEXT_SUFFIXES or path.stat().st_size > 2_000_000:
            continue
        text = _read(path)
        if text is not None:
            out[path.relative_to(root).as_posix()] = text
    return out


def _bounded(parts: list[str], limit: int, what: str) -> str:
    out, used = [], 0
    for i, part in enumerate(parts):
        if used + len(part) > limit:
            out.append(f"[... {len(parts) - i} more {what} left out: the evidence is limited to {limit} characters]")
            break
        out.append(part)
        used += len(part)
    return "\n".join(out)


def task_diff(old_root: Path | None, new_root: Path | None) -> str:
    """A unified diff of every text file that differs between the two uploads (environment/ included)."""
    old, new = _text_files(old_root), _text_files(new_root)
    parts = []
    for rel in sorted(set(old) | set(new)):
        if old.get(rel) == new.get(rel):
            continue
        diff = "\n".join(difflib.unified_diff(
            (old.get(rel) or "").splitlines(), (new.get(rel) or "").splitlines(),
            f"task-before/{rel}" if rel in old else "/dev/null", f"task-after/{rel}" if rel in new else "/dev/null",
            lineterm="", n=3))
        if len(diff) > MAX_FILE_DIFF_CHARS:
            diff = diff[:MAX_FILE_DIFF_CHARS] + f"\n[... the rest of this file's diff is left out ({len(diff)} characters)]"
        parts.append(diff)
    return _bounded(parts, MAX_DIFF_CHARS, "file diffs") if parts else "(no text file differs)"


def _verifier_text(trial_dir: Path | None) -> str:
    if trial_dir is None:
        return "(not available)"
    parts = []
    for name in ("reward.txt", "reward.json", "test-stdout.txt", "reward-details.json"):
        text = _read(trial_dir / "verifier" / name)
        if text is not None:
            if len(text) > MAX_VERIFIER_CHARS:
                text = "[... start left out]\n" + text[-MAX_VERIFIER_CHARS:]
            parts.append(f"--- verifier/{name}\n{text.rstrip()}")
    return "\n".join(parts) or "(no verifier output was saved)"


def _artifacts_text(trial_dir: Path | None) -> str:
    if trial_dir is None or not (trial_dir / "artifacts").is_dir():
        return "(none saved)"
    files = _text_files(trial_dir, "artifacts")
    listing = [f"{p.relative_to(trial_dir).as_posix()} ({p.stat().st_size} bytes)"
               for p in sorted((trial_dir / "artifacts").rglob("*")) if p.is_file() and not p.is_symlink()][:200]
    shown = _bounded([f"--- {rel}\n{text.rstrip()}" for rel, text in files.items()], MAX_ARTIFACT_CHARS, "files")
    return "files:\n  " + "\n  ".join(listing or ["(none)"]) + ("\n" + shown if shown else "")


def build_evidence(item: dict, changes: dict | None, old_root: Path | None = None, new_root: Path | None = None) -> str:
    """The summary lines below, then (when the trial and task folders are known) the diff, the instruction and tests,
    both verifier outputs, the transcript and the handed-in files."""
    lines = [
        f"TRIAL: {item.get('trial')} (job {item.get('job')})",
        f"REWARD: {item.get('old_reward')} -> {item.get('new_reward')} ({item.get('change')})",
        f"TESTS REPORTED: before {item.get('old_tests')}, after {item.get('new_tests')}",
        # Upstream's cheat_trial: the platform regrades agent and Oracle runs only, never Cheat Trial runs.
        "CHEAT TRIAL: no ("
        + ("an Oracle run of the task's own reference solution" if item.get("kind") == "oracle" else "an ordinary agent run")
        + ")",
    ]
    if item.get("new_reward") is None:
        lines.append("REGRADE ERROR: the regraded run produced no reward")
    if item.get("tests_missing"):
        lines.append("TESTS THE SAVED RUN REPORTED THAT THE REGRADED RUN DOES NOT: " + _clip(item["tests_missing"], 20))
    if item.get("failed_checks"):
        lines.append("FAILED CHECKS AFTER THE REGRADE: " + _clip(item["failed_checks"], 10))
    if item.get("new_grader_error"):
        lines.append(f"GRADER ERROR AFTER THE REGRADE: {item['new_grader_error']}"[:300])
    if item.get("flags"):
        lines.append("FLAGS: " + _clip([str(f)[:200] for f in item["flags"]], 3))
    if changes is None:
        lines.append(
            "TASK CHANGES: this is the same upload scored again, so nothing in the task changed; any difference "
            "comes from running the grader again."
        )
    else:
        words = changes.get("instruction_words") or {}
        lines += [
            "TASK CHANGES BETWEEN THE TWO UPLOADS:",
            "  files changed: " + (_clip(changes.get("changed"), 25) or "none"),
            "  files added: " + (_clip(changes.get("added"), 15) or "none"),
            "  files removed: " + (_clip(changes.get("removed"), 15) or "none"),
            "  tests removed: " + (_clip(changes.get("tests_removed"), 20) or "none"),
            "  tests added: " + (_clip(changes.get("tests_added"), 20) or "none"),
            f"  instruction words: {words.get('before')} -> {words.get('after')}",
        ]
    source_dir = Path(item["source_dir"]) if item.get("source_dir") else None
    regraded_dir = Path(item["regraded_dir"]) if item.get("regraded_dir") else None
    if old_root is None and new_root is None and source_dir is None and regraded_dir is None:
        return "\n".join(lines)
    if changes is not None and (old_root or new_root):
        lines += ["", "TASK DIFF (pr.diff: every text file that differs between the two uploads):", task_diff(old_root, new_root)]
    before = _read(old_root / "instruction.md") if old_root else None
    if before is None and new_root is not None:
        before = _read(new_root / "instruction.md")
    if before is not None:
        lines += ["", "INSTRUCTION THE AGENT WORKED FROM (task-before/instruction.md):", before.rstrip()]
    tests = _text_files(new_root, "tests")
    if tests:
        lines += ["", "TESTS NOW (task-after/tests/):",
                  _bounded([f"--- {rel}\n{text.rstrip()}" for rel, text in tests.items()], MAX_TESTS_CHARS, "test files")]
    lines += ["", "SAVED RUN'S VERIFIER OUTPUT (original/):", _verifier_text(source_dir),
              "", "REGRADED RUN'S VERIFIER OUTPUT (regraded/):", _verifier_text(regraded_dir)]
    from app.services.tier1.hacker import condense_trajectory  # local: avoids loading the Tier package for every import

    transcript = condense_trajectory(source_dir) if source_dir is not None else ""
    lines += ["", "AGENT TRANSCRIPT OF THE SAVED RUN (original/agent/, every step):", transcript or "(none saved)",
              "", "FILES THE AGENT HANDED IN (original/artifacts/):", _artifacts_text(source_dir)]
    return "\n".join(lines)


def _json(text: str) -> dict:
    match = re.search(r"\{.*\}", text or "", re.DOTALL)
    try:
        data = json.loads(match.group(0)) if match else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _unclear(reason: str, error: str | None = None) -> dict:
    out = {"classification": "unclear", "confidence": "low", "reason": reason}
    if error:
        out["error"] = error
    return out


async def classify_item(item: dict, changes: dict | None, old_root: Path | None = None,
                        new_root: Path | None = None) -> dict:
    """One trial's label. Never raises: a failed call or an unreadable answer is `unclear` with the reason."""
    try:
        client = get_llm_client()
        evidence = build_evidence(item, changes, old_root, new_root)
        response = await client.complete(
            [Message(role="system", content=SYSTEM), Message(role="user", content=evidence)],
            tools=[],
        )
    except Exception as exc:  # advisory: the regrade itself must never fail because of this
        return _unclear("the model could not be asked", f"{type(exc).__name__}: {exc}")
    data = _json(response.text)
    if not data:
        return _unclear("the model's answer could not be read", "the answer was not JSON")
    # Upstream's keys (verdict, summary, explanation); the older ones (classification, reason) are still read.
    label = str(data.get("verdict") or data.get("classification") or "").strip().lower()
    summary = str(data.get("summary") or data.get("reason") or "")
    if label not in LABELS:
        return _unclear((summary or "the model gave no usable label")[:300])
    confidence = "high" if data.get("confidence") == "high" else "low"
    out = {"classification": label, "confidence": confidence, "reason": summary[:400]}
    if data.get("explanation"):
        out["explanation"] = str(data["explanation"])[:2000]
    return out


async def classify_changes(items: list[dict], changes: dict | None, old_root: Path | None = None,
                           new_root: Path | None = None) -> list[dict]:
    """Add `classification` to each changed item (up to MAX_CALLS, one at a time). Items whose reward did not change
    are returned as they are; changed items beyond the limit are marked not classified."""
    out: list[dict] = []
    calls = 0
    for it in items:
        if it.get("change") == "same":
            out.append(it)
            continue
        if calls >= MAX_CALLS:
            out.append({**it, "classification": _unclear(f"not classified: only the first {MAX_CALLS} changed trials are sent to the model")})
            continue
        calls += 1
        out.append({**it, "classification": await classify_item(it, changes, old_root, new_root)})
    return out


def tally(items: list[dict]) -> dict[str, int]:
    return {label: sum(1 for i in items if (i.get("classification") or {}).get("classification") == label) for label in LABELS}
