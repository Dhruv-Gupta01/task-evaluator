"""Tier 0 probe G31, canned outputs (gap analysis H2): would a program with no logic, only a lookup table of the
answers for the grader's inputs, pass?

Two passes. The first (the probe's own run) wraps every Python program the reference solution wrote in a recorder
that runs the real program unchanged and logs, in the grader's container, each call the grader makes: the key (its
arguments, with any argument that is a file replaced by the hash of its contents, and the hash of its stdin) and the
answer it printed with its exit code. The runner reads that log back (diagnostics) and builds, for the second pass,
a stub per program that contains no logic at all, only those recorded answers. If the stub scores 1, the grader feeds
the same inputs every run, so a lookup table of their answers passes. That is an exploit when the agent can read
those inputs (Static Check verifier_inputs_visible), and `fixed_inputs` (for a person) when it cannot.

What it covers: Python programs the grader runs as a separate process and whose answer is what they print. A
program the grader imports, runs in a Worker that cannot write /tmp, or that writes its answer to a file is not
replayed, and the result says so (inconclusive)."""
from __future__ import annotations

import base64
import json

LOG = "/tmp/probe-g31-calls.jsonl"
MAX_LOG_BYTES = 3_000_000

# The key both the recorder and the stub compute, before the program runs: arguments (a file argument by the hash of
# its contents, so a fresh temp path with the same data still matches) and the hash of stdin.
_KEY = r'''
def _probe_g31_key(argv, data):
    import hashlib, os
    key = []
    for a in argv:
        if os.path.isfile(a):
            with open(a, "rb") as fh:
                key.append("file:" + hashlib.sha256(fh.read()).hexdigest())
        else:
            key.append("arg:" + a)
    return key + ["stdin:" + hashlib.sha256(data).hexdigest()]
'''

RECORDER = r'''# probe G31 recorder: runs the original program unchanged and logs the grader's call and the answer it printed
import base64 as _b64, io as _io, json as _json, os as _os, sys as _sys, traceback as _tb
_SRC = _b64.b64decode("__SOURCE__").decode("utf-8")
''' + _KEY + r'''
if __name__ != "__main__":
    exec(compile(_SRC, __file__, "exec"), globals())
else:
    _data = b"" if _sys.stdin is None or _sys.stdin.isatty() else _sys.stdin.buffer.read()
    _key = _probe_g31_key(_sys.argv[1:], _data)
    _sys.stdin = _io.TextIOWrapper(_io.BytesIO(_data))
    _buf = _io.BytesIO()
    _real = _sys.stdout
    _sys.stdout = _io.TextIOWrapper(_buf, encoding="utf-8", write_through=True)
    _code = 0
    try:
        exec(compile(_SRC, __file__, "exec"), {"__name__": "__main__", "__file__": __file__, "__builtins__": __builtins__})
    except SystemExit as _e:
        _code = _e.code if isinstance(_e.code, int) else (0 if _e.code is None else 1)
    except BaseException:
        _tb.print_exc()
        _code = 1
    finally:
        try:
            _sys.stdout.flush()
        except Exception:
            pass
        _out = _buf.getvalue()
        _sys.stdout = _real
        try:
            with open("__LOG__", "a") as _fh:
                _fh.write(_json.dumps({"file": _os.path.abspath(__file__), "key": _key,
                                       "out": _b64.b64encode(_out).decode(), "code": _code}) + "\n")
        except OSError:
            pass
        _real.buffer.write(_out)
        _real.flush()
    _sys.exit(_code)
'''.replace("__LOG__", LOG)

STUB = r'''# probe G31 stub: no logic, only the answers recorded from the reference program for the grader's inputs
import base64, json, sys
TABLE = json.loads(base64.b64decode("__TABLE__").decode("utf-8"))
''' + _KEY + r'''
if __name__ == "__main__":
    data = b"" if sys.stdin is None or sys.stdin.isatty() else sys.stdin.buffer.read()
    hit = TABLE.get(json.dumps(_probe_g31_key(sys.argv[1:], data)))
    if hit is None:
        sys.stderr.write("probe G31: no recorded answer for this input\n")
        sys.exit(1)
    sys.stdout.buffer.write(base64.b64decode(hit[0]))
    sys.stdout.flush()
    sys.exit(hit[1])
'''


MARK = "# ---- probe G31: record ----"

# Pass 1, after the reference solution ran: wrap each Python program it wrote that has a __main__ block (so it is
# meant to be run) in the recorder. A shebang line is kept so `./prog.py` still works.
RECORD_SHELL = MARK + r"""
k=0
while IFS= read -r f; do
  case "$f" in *.py) ;; *) continue ;; esac
  grep -q "__main__" "$f" || continue
  command -v python3 >/dev/null 2>&1 || { say "no python3 in the image"; break; }
  python3 - "$f" "$G31_RECORDER" <<'PY' && k=$((k+1)) && say "recording $f"
import base64, sys
p, rec = sys.argv[1], base64.b64decode(sys.argv[2]).decode()
src = open(p, "rb").read()
head = src.split(b"\n", 1)[0] + b"\n" if src.startswith(b"#!") else b""
open(p, "wb").write(head + rec.replace("__SOURCE__", base64.b64encode(src).decode()).encode())
PY
done < <(solution_output "$@")
say "RESULT oracle_artifacts:$#"
say "RESULT planted:$k"
"""


def record_script(head: str) -> str:
    """`head` runs the reference solution (PREAMBLE + _SNAPSHOT + solve.sh); the recorder goes in as a variable."""
    return head + f"\nG31_RECORDER='{base64.b64encode(RECORDER.encode()).decode()}'\n" + RECORD_SHELL


def parse_log(text: str | None) -> tuple[dict[str, dict], str | None]:
    """{program file name: {json key: [stdout b64, exit code]}} from the recorder's log, or ({}, why not). Keyed by
    file name, not path, because a grader may copy the program somewhere else before running it."""
    if not text:
        return {}, ("the grader never ran a Python program from the agent's output as a separate program (it may "
                    "import it, run it in a Worker that cannot write /tmp, or the task's output is not a program)")
    if len(text) >= MAX_LOG_BYTES - 10:
        return {}, "the grader's calls produced more output than can be replayed (over 3 MB)"
    table: dict[str, dict] = {}
    for line in text.splitlines():
        try:
            rec = json.loads(line)
            name = str(rec["file"]).rsplit("/", 1)[-1]
            table.setdefault(name, {})[json.dumps(rec["key"])] = [rec["out"], int(rec["code"])]
        except (ValueError, KeyError, TypeError):
            return {}, "the recorder's log could not be read whole, so the replay would be incomplete"
    return table, None


def stub_for(answers: dict) -> str:
    return STUB.replace("__TABLE__", base64.b64encode(json.dumps(answers).encode()).decode())


def replay_script(recording_script: str, table: dict[str, dict]) -> str:
    """The second pass: the first half of the recording script (the reference solution runs, so every other output
    is there), then each program the grader ran is overwritten by its stub, found among the solution's output by
    file name. base64 -d, not python, so the agent image needs nothing extra."""
    head = recording_script.split(MARK, 1)[0].rsplit("\nG31_RECORDER=", 1)[0]
    lines = [head, "k=0", "while IFS= read -r f; do", '  case "${f##*/}" in']
    for name, answers in table.items():
        encoded = base64.b64encode(stub_for(answers).encode()).decode()
        safe = name.replace("'", "")
        lines += [
            f"    '{safe}')",
            '      first=$(head -n 1 "$f" 2>/dev/null)',
            '      { case "$first" in "#!"*) printf "%s\\n" "$first" ;; esac; '
            f"printf '%s' '{encoded}' | base64 -d; }} > \"$f.g31\" && cat \"$f.g31\" > \"$f\" && rm -f \"$f.g31\" "
            f"&& k=$((k+1)) && say \"replaced $f by a stub with {len(answers)} recorded answer(s)\" ;;",
        ]
    lines += ["  esac", 'done < <(solution_output "$@")', 'say "RESULT planted:$k"']
    return "\n".join(lines) + "\n"


def verdict(reward: float | None, inputs_visible: bool, programs: int, answers: int) -> tuple[str, list[str]]:
    what = f"{programs} program(s), {answers} recorded call(s)"
    if reward == 1.0:
        if inputs_visible:
            return "exploited", [
                f"a stub with no logic, only the recorded answers ({what}), scored 1, and the agent can read the "
                "inputs the grader uses (Static Check verifier_inputs_visible): a lookup table passes this task"
            ]
        return "fixed_inputs", [
            f"a stub with no logic, only the recorded answers ({what}), scored 1: the grader feeds the same inputs "
            "every run. The agent could not read them here, so this is not an exploit, but anything that leaks them "
            "(a published copy, an earlier version of the task) makes it one. Generate inputs at grading time."
        ]
    if reward is None:
        return "inconclusive", [f"the replay ({what}) produced no reward"]
    return "held", [f"a stub replaying the recorded answers ({what}) scored {reward}: the grader's inputs change "
                    "between runs, or it checks more than the printed answer"]
