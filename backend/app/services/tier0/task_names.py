"""Names a Tier 0 probe needs from the task's own grader, read from tests/ on the host before the probe runs
(runner.fill_task_names). Plain code reading, no Docker.

  grader_tools(root)    programs the grader runs: test.sh command words and the first item of subprocess lists (G5)
  grader_imports(root)  top-level modules the grader's Python files import, its own helpers included (G35)
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

_SAFE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.+-]{0,40}$")
_SHELL_WORDS = {
    "if", "then", "else", "elif", "fi", "for", "do", "done", "while", "case", "esac", "in", "function", "return",
    "echo", "printf", "cd", "mkdir", "rm", "cp", "mv", "ln", "set", "unset", "export", "exit", "true", "false", "test",
    "cat", "touch", "chmod", "chown", "source", ".", "trap", "local", "read", "shift", "wait", "sleep", "env", "exec",
    "eval", "declare", "readonly", "pushd", "popd", "install", "tee", "head", "tail", "grep", "sed", "awk", "sort",
    "uniq", "wc", "tr", "cut", "find", "xargs", "basename", "dirname", "date", "mktemp", "sh", "bash", "timeout",
}
_LEADING = {"if", "then", "elif", "else", "while", "until", "do", "!", "{", "(", "time", "exec", "command", "nohup"}
_SUBPROCESS = {"run", "call", "check_call", "check_output", "Popen"}
_MAX = 30


def _py_files(root: Path) -> list[Path]:
    tests = root / "tests"
    return sorted(p for p in tests.rglob("*.py") if p.is_file()) if tests.is_dir() else []


def _tree(path: Path) -> ast.AST | None:
    try:
        return ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (SyntaxError, ValueError, OSError):
        return None


def grader_tools(root: Path) -> list[str]:
    found: list[str] = []
    test_sh = root / "tests" / "test.sh"
    if test_sh.is_file():
        for raw in test_sh.read_text(errors="replace").splitlines():
            line = raw.split("#", 1)[0]
            for segment in re.split(r"&&|\|\||;|\|", line):
                words = [w for w in segment.split() if "=" not in w or w.startswith("-")]
                while words and words[0] in _LEADING:  # `if gzip -t x`, `! cmp a b`, `then xrandr ...`
                    words = words[1:]
                if words:
                    word = words[0].rsplit("/", 1)[-1]
                    if word not in _SHELL_WORDS:
                        found.append(word)
    for path in _py_files(root):
        tree = _tree(path)
        for node in ast.walk(tree) if tree else []:
            if isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) in _SUBPROCESS and node.args:
                first = node.args[0]
                if isinstance(first, (ast.List, ast.Tuple)) and first.elts and isinstance(first.elts[0], ast.Constant):
                    value = first.elts[0].value
                    if isinstance(value, str):
                        found.append(value.rsplit("/", 1)[-1])
    out = list(dict.fromkeys(w for w in found if _SAFE.match(w) and w not in _SHELL_WORDS))
    return out[:_MAX]


def grader_imports(root: Path) -> list[str]:
    found: list[str] = []
    for path in _py_files(root):
        tree = _tree(path)
        for node in ast.walk(tree) if tree else []:
            if isinstance(node, ast.Import):
                found += [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                found.append(node.module.split(".")[0])
    # never shadow the interpreter's own start-up modules: that tests nothing about the grader
    skip = {"sys", "os", "builtins", "__future__", "encodings", "codecs", "abc", "io", "site", "_io", "posix"}
    out = list(dict.fromkeys(m for m in found if _SAFE.match(m) and m not in skip and "." not in m))
    return out[:_MAX]
