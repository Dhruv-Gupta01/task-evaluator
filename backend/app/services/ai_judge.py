"""AI-judged tasks: the grader asks a model for pass or fail instead of (or beside) code tests.

**They are not accepted** (decided with the user, 2026-12-08): a task a model grades fails and is blocked, with no
approval and no override. The author replaces the judge with code tests and uploads again. Detection is plain code,
no model: it reads the files under `tests/` for a Reward Kit judge (`[judge]` in a .toml, `LLMJudge`/`AgentJudge`),
a model library (Python, JavaScript) or a model provider's address in any code file. A judge reached through
another address is not seen.
"""
from __future__ import annotations

import re
import tomllib
from pathlib import Path

_PY_JUDGE_RE = re.compile(r"\b(LLMJudge|AgentJudge|JevJudge)\b|\brk\.judge\b")
_PY_MODEL_RE = re.compile(r"^\s*(?:import|from)\s+(openai|anthropic|litellm|google\.generativeai)\b", re.M)
_PY_CODE_CHECK_RE = re.compile(r"@(?:rk\.)?criterion\b|\brk\.(?:passes|file_exists|file_contains|command_succeeds)\b"
                               r"|^\s*def test_", re.M)
# A model provider's address, in any code file: a grader can call it with no library at all.
_MODEL_HOST_RE = re.compile(
    r"api\.(?:anthropic\.com|openai\.com|groq\.com|fireworks\.ai|mistral\.ai|cohere\.(?:ai|com)|together\.(?:xyz|ai)"
    r"|deepseek\.com|x\.ai)|generativelanguage\.googleapis|openrouter\.ai/api|openai\.azure\.com|bedrock-runtime\."
)
# A model library in JavaScript or TypeScript.
_JS_MODEL_RE = re.compile(
    r"""(?:require\(\s*|from\s+|import\(\s*|^\s*import\s+)['"](?:openai|@anthropic-ai/[\w-]+|@google/gener(?:ative-ai|ativeai)|"""
    r"""@google/genai|groq-sdk|@mistralai/[\w-]+|cohere-ai|litellm)['"]""", re.M)
_JS_SUFFIXES = (".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".jsx", ".tsx")
_CODE_SUFFIXES = (".py", ".sh", ".bash", ".rb", ".go", ".rs", ".java", ".kt", ".php", ".pl", *_JS_SUFFIXES)
SCAN_KIND = "ai_judge_scan"  # someone clicked "Check for AI judge"; the block never depends on it
BLOCKED = "AI-judged tasks are not accepted: replace the model judge with code tests and upload the task again"
_MATERIAL_CHARS = 20_000


def detect(task_root: Path) -> dict:
    """{judged, code_checks, files, models, direct_calls}. `judged` is any model deciding part of the grade;
    `code_checks` says deterministic checks exist beside it (otherwise the task is judged only)."""
    tests = task_root / "tests"
    files: list[str] = []
    models: list[str] = []
    code_checks = direct = False
    if tests.is_dir():
        for path in sorted(p for p in tests.rglob("*") if p.is_file() and not p.is_symlink()):
            rel = path.relative_to(task_root).as_posix()
            if path.suffix not in (".toml", *_CODE_SUFFIXES) or path.name == "pyproject.toml":
                continue
            if "node_modules" in path.parts or "vendor" in path.parts:
                continue  # third-party code, not the grader
            try:
                text = path.read_text(errors="replace")
            except OSError:
                continue
            if path.suffix == ".toml":
                try:
                    judge = tomllib.loads(text).get("judge")
                except tomllib.TOMLDecodeError:
                    continue
                if isinstance(judge, dict):
                    files.append(rel)
                    if judge.get("judge"):
                        models.append(str(judge["judge"]))
            elif path.suffix == ".py":
                if _PY_JUDGE_RE.search(text):
                    files.append(rel)
                elif _PY_MODEL_RE.search(text) or _MODEL_HOST_RE.search(text):
                    files.append(rel)
                    direct = True
                if _PY_CODE_CHECK_RE.search(text) and rel not in files:
                    code_checks = True
            elif _MODEL_HOST_RE.search(text) or (path.suffix in _JS_SUFFIXES and _JS_MODEL_RE.search(text)):
                files.append(rel)
                direct = True
    return {"judged": bool(files), "code_checks": code_checks, "files": files, "models": sorted(set(models)),
            "direct_calls": direct}


def is_judged(task_root: Path) -> bool:
    return detect(task_root)["judged"]


def material(task_root: Path, files: list[str]) -> list[dict]:
    """The files that call a model, so the card can show why the task is blocked."""
    out = []
    for rel in files[:6]:
        try:
            text = (task_root / rel).read_text(errors="replace")
        except OSError:
            continue
        out.append({"file": rel, "text": text[:_MATERIAL_CHARS], "clipped": len(text) > _MATERIAL_CHARS})
    return out


def static_findings(task_root: Path) -> list[tuple[str, str, str]]:
    """(check id, severity, message) for Static Checks; empty for a task no model grades."""
    found = detect(task_root)
    if not found["judged"]:
        return []
    return [("ai_judge_task", "fail",
             f"A model grades this task ({', '.join(found['files'][:6])}). {BLOCKED}.")]
