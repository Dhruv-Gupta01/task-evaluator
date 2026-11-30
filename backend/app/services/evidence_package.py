"""The "Download evidence" zip: the evidence bundle (every stage's full result), the summary, and the raw logs
behind them (agent transcripts, trial logs, verifier output, patches).

The raw logs are written by agents and graders, so they are untrusted: only known file names are taken, a link
is never followed (it could point at .env), and every file is redacted like the bundle. Agent artifacts and
task copies are left out. A file over the size limit is listed in not-included.txt, never cut."""

import io
import json
import os
import zipfile
from pathlib import Path

from app.services import redaction

LOG_DIRS = ("runs", "tier1", "tier2", "tier_cycle")
LOG_NAMES = {
    "trajectory.json", "trial.log", "job.log", "result.json", "exception.txt",
    "reward.txt", "reward.json", "reward-details.json", "ctrf.json",
    "test-stdout.txt", "test-stderr.txt", "claude-code.txt", "codex.txt",
}
SKIP_DIRS = {"artifacts"}
MAX_FILE_BYTES = 25 * 1024 * 1024


def _log_files(submission_dir: Path):
    for top in LOG_DIRS:
        base = submission_dir / top
        if base.is_symlink():
            continue
        # followlinks=False (the default): a linked folder is listed but never entered.
        for folder, dirs, files in os.walk(base):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            for name in sorted(files):
                path = Path(folder) / name
                if (name in LOG_NAMES or path.suffix == ".diff") and not path.is_symlink() and path.is_file():
                    yield path


def build_zip(submission_dir: Path, bundle: dict) -> bytes:
    """`bundle` must already be redacted (the router does it)."""
    out = io.BytesIO()
    skipped: list[str] = []
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("evidence.json", json.dumps(bundle, indent=2))
        z.writestr("summary.md", bundle.get("summary_markdown") or "")
        for path in _log_files(submission_dir):
            rel = path.relative_to(submission_dir).as_posix()
            if path.stat().st_size > MAX_FILE_BYTES:
                skipped.append(rel)
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            z.writestr(f"raw-logs/{rel}", redaction.redact_secrets(redaction.redact_host_paths(text)))
        if skipped:
            z.writestr("not-included.txt", "Too large to include:\n" + "\n".join(skipped) + "\n")
    return out.getvalue()
