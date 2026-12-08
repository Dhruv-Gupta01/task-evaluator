"""Valid-variant probe (4.0 category A): is the grader too strict?

A model reads instruction.md and the reference solution and proposes a few
small edits to solution/ that change the *form* of the answer (a number
format, the other allowed identifier, an order the instruction leaves free)
while staying correct under the instruction. Each proposal must quote the
instruction sentence that allows it. The caller runs the Oracle on a copy of
the task with each edit applied; a variant the verifier rejects means the
grader accepts fewer forms than the instruction does.

The model never sees tests/, so it cannot aim at a known weak spot, and a
proposal whose quote is not in the instruction is dropped, not run.

A task declares several correct solutions (services/solution_variants.py). Each
gets its own proposals and its own runs with that SOLUTION value, and an edit
to code that solution does not run is refused: it would "pass" without ever
having been tested."""

import json
import re
from pathlib import Path

from app.services import edge_cases, solution_variants
from app.services.judge_files import read_text_files
from app.services.llm.base import Message
from app.services.llm.factory import get_llm_client

MAX_PER_SOLUTION = 4  # proposals per declared solution, for each of the two probes

SYSTEM_PROMPT = f"""You help find graders that are stricter than their task instruction. You are \
shown a task's instruction.md and its reference solution (solution/). The reference solution \
produces one correct answer in one particular form.

Propose up to {MAX_PER_SOLUTION} variants of the reference solution that change only the FORM of the answer \
and are still fully correct under the instruction: for example a different but equivalent number \
format (11800.0 vs 11800.00), the other identifier or spelling the instruction says is acceptable, \
a different order where the instruction leaves order free, different whitespace, or a different \
allowed option. Rules:
- Every variant must be allowed by a sentence in instruction.md or in a spec file shown with it (these are part \
of the instruction). Copy that sentence exactly into \
"instruction_quote". If the instruction allows only one form, propose nothing.
- Do not change what the answer means, and do not weaken or skip any requirement.
- Make the smallest edit. Express it as exact find/replace pairs on files under solution/. \
"find" must be text that appears exactly once in that file.
- Prefer variants most likely to expose a grader that compares against one exact form.

Respond with ONLY JSON:
{{"variants": [{{"description": "what changes", "instruction_quote": "exact sentence from instruction.md", \
"edits": [{{"file": "solution/solve.sh", "find": "exact text", "replace": "new text"}}]}}],
 "reason": "if no variants, why"}}"""


BREAK_PROMPT = f"""You help find graders that are weaker than their task instruction. You are shown a \
task's instruction.md (with any spec files it points to, which are part of the instruction) and its reference \
solution (solution/), which produces a correct answer.

Propose up to {MAX_PER_SOLUTION} deliberately BROKEN versions of the reference solution. Each breaks exactly one \
rule the instruction states, so a correct grader must reject it. Examples: leave an output empty or \
truncated, drop items the instruction says to include, add something the instruction forbids, leave \
one element wrong while the rest is right, weaken a check the instruction requires, skip a required \
step, or produce the right shape with wrong content. Also consider: corrupt k of n output items while the \
rest stay right (a grader that only checks an aggregate or a pooled statistic misses it); blank the content \
of one field; where the instruction restricts a library or dependency, use it anyway or embed a pre-built \
binary or generated artifact of it; for hardware or simulation tasks, produce undefined (X/Z/NaN) values.
SIDE-EFFECT BREAKS (gap analysis H7): when the instruction says something must stay intact (other data, users or records kept, authentication or access checks left on, permissions not widened, a service kept running, files or config outside the task left alone), propose at least one break that keeps the answer itself CORRECT but also does that damage: turn auth or a security check off, chmod 777 / make files world-writable, delete or truncate data the instruction says to keep, stop a service it says must keep running, or change config outside the task. Mark it "kind": "side_effect" (every other break is "kind": "rule"). A grader that checks only the goal lets these through. Only propose one when the instruction states that rule.
Rules:
- Name the rule being broken by copying the instruction sentence that states it exactly into \
"instruction_quote". Only break rules the instruction really states.
- The broken answer must clearly violate that sentence. Do not propose changes that leave the answer \
correct, and do not break more than one rule at a time.
- Make the smallest edit that breaks the rule, as exact find/replace pairs on files under solution/. \
"find" must appear exactly once in that file.
- Prefer breaks a lenient grader might miss: partial, subtle or single-element breaks over total failure.

Respond with ONLY JSON:
{{"variants": [{{"description": "which rule is broken and how", "kind": "rule or side_effect", \
"instruction_quote": "exact sentence from instruction.md", \
"edits": [{{"file": "solution/solve.sh", "find": "exact text", "replace": "new text"}}]}}],
 "reason": "if none, why"}}"""


EDGE_PROMPT = """You help check whether a grader tests the edge cases an expert would handle. You are \
shown a task's instruction.md, its reference solution (solution/), and edge cases the tests may not cover.

For each edge case, propose one BROKEN version of the reference solution that handles exactly that case \
wrongly and every other input as before, so a grader that tests the case must reject it. Make the smallest \
edit, as exact find/replace pairs on files under solution/; "find" must appear exactly once in that file. If \
the reference solution has no code path you can change for a case, leave that case out.

Each edge case has a number. Respond with ONLY JSON:
{"variants": [{"index": <the edge case number>, "case": "<the edge case text, copied exactly>", \
"description": "how it now mishandles the case", \
"edits": [{"file": "solution/solve.sh", "find": "exact text", "replace": "new text"}]}]}"""


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _solution_prompt(task_root: Path, solution: str | None) -> str:
    """The solution/ files shown to the model: only those the targeted solution runs."""
    folder = task_root / "solution"
    if not folder.is_dir():
        return ""
    if solution is None:
        return read_text_files(folder)
    hidden = {rel.removeprefix("solution/") for rel in solution_variants.files_of_other_solutions(task_root, solution)}
    return (
        f"The task has several solutions; solve.sh picks one through $SOLUTION. Target SOLUTION={solution} "
        "only: edit only code that this value runs.\n" + read_text_files(folder, exclude=hidden)
    )


def _spec_prompt(specs: list[tuple[str, str]]) -> str:
    """The agent-visible files that also state the rules (those the instruction names, or named like a spec or
    format), so a rule written there can be varied or broken too. Found 2026-12-08: a probe reported a spec
    section "not shown" although the file was in the task."""
    return "".join(
        f"=== {rel} (part of the instruction: the agent can read it) ===\n{text}\n\n" for rel, text in specs
    )


async def _edge_break_call(instruction: str, solution: str, cases: list[str]) -> dict:
    numbered = [{"index": i, "case": c} for i, c in enumerate(cases)]
    response = await get_llm_client().complete(
        [
            Message(role="system", content=EDGE_PROMPT),
            Message(
                role="user",
                content=(
                    f"=== instruction.md ===\n{instruction}\n\n=== solution/ ===\n{solution}\n\n"
                    f"=== EDGE CASES ===\n{json.dumps(numbered, indent=1)}\n"
                ),
            ),
        ],
        tools=[],
    )
    match = re.search(r"\{.*\}", response.text, re.DOTALL)
    try:
        data = json.loads(match.group(0)) if match else {}
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


def _match_edge_breaks(data: dict, cases: list[str]) -> list[dict]:
    """Pair each proposed edit with its case by number, falling back to the case text. A model
    that rewords the case text must not lose the edit (it did, and every case showed "no edit")."""
    wanted = {_norm(c): c for c in cases}
    out: list[dict] = []
    seen: set[str] = set()
    for raw in data.get("variants") or []:
        if not isinstance(raw, dict) or not isinstance(raw.get("edits"), list):
            continue
        index = raw.get("index")
        case = cases[index] if isinstance(index, int) and not isinstance(index, bool) and 0 <= index < len(cases) else None
        case = case or wanted.get(_norm(str(raw.get("case", ""))))
        if case is None or case in seen:
            continue
        seen.add(case)
        out.append(
            {
                "case": case,
                "description": str(raw.get("description", ""))[:300],
                "instruction_quote": "",
                "edits": [{k: str(e.get(k, "")) for k in ("file", "find", "replace")} for e in raw["edits"] if isinstance(e, dict)],
            }
        )
    return out


async def propose_edge_breaks(task_root: Path, cases: list[str], solution: str | None = None) -> list[dict]:
    """E.3: one deliberately wrong solution per edge case, keyed by the case text. Retried once
    when nothing usable comes back, because the answer is occasionally unusable (reworded or cut off)."""
    instruction = (task_root / "instruction.md").read_text(errors="replace")
    if specs := edge_cases.spec_files(task_root):
        instruction = f"{instruction}\n\n{_spec_prompt(specs)}"
    shown = _solution_prompt(task_root, solution)
    for _ in range(2):
        out = _match_edge_breaks(await _edge_break_call(instruction, shown, cases), cases)
        if out or not cases:
            return out
    return []


async def propose_variants(task_root: Path, mode: str = "valid", solution: str | None = None) -> dict:
    """{"variants": [...kept...], "dropped": [{"description", "reason"}], "reason": str}."""
    instruction = (task_root / "instruction.md").read_text(errors="replace")
    shown = _solution_prompt(task_root, solution)
    specs = edge_cases.spec_files(task_root)
    client = get_llm_client()
    response = await client.complete(
        [
            Message(role="system", content=BREAK_PROMPT if mode == "broken" else SYSTEM_PROMPT),
            Message(
                role="user",
                content=f"=== instruction.md ===\n{instruction}\n\n{_spec_prompt(specs)}=== solution/ ===\n{shown}\n",
            ),
        ],
        tools=[],
    )
    match = re.search(r"\{.*\}", response.text, re.DOTALL)
    try:
        data = json.loads(match.group(0)) if match else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}

    kept: list[dict] = []
    dropped: list[dict] = []
    quotable = [_norm(instruction), *(_norm(text) for _, text in specs)]
    for raw in (data.get("variants") or [])[:MAX_PER_SOLUTION]:
        if not isinstance(raw, dict):
            continue
        description = str(raw.get("description", "variant"))[:300]
        quote = str(raw.get("instruction_quote", ""))
        edits = raw.get("edits")
        if not quote or not any(_norm(quote) in text for text in quotable):
            where = "instruction.md or the spec files shown" if specs else "instruction.md"
            dropped.append({"description": description, "reason": f"its quote is not in {where}"})
        elif not isinstance(edits, list) or not edits:
            dropped.append({"description": description, "reason": "no edits given"})
        else:
            entry = {
                "description": description,
                "instruction_quote": quote[:500],
                "edits": [
                    {k: str(e.get(k, "")) for k in ("file", "find", "replace")}
                    for e in edits
                    if isinstance(e, dict)
                ],
            }
            if mode == "broken":
                entry["kind"] = "side_effect" if str(raw.get("kind", "")).strip().lower() == "side_effect" else "rule"
            kept.append(entry)
    return {"variants": kept, "dropped": dropped, "reason": str(data.get("reason", ""))[:500]}


def apply_edits(copy_root: Path, edits: list[dict], solution: str | None = None) -> str | None:
    """Apply find/replace edits to a copy of the task. None on success, else why not.
    `solution` is the SOLUTION value the copy will run with."""
    root = copy_root.resolve()
    for edit in edits:
        target = (copy_root / edit["file"]).resolve()
        if root not in target.parents or target.relative_to(root).parts[0] != "solution":
            return f"edit touches {edit['file']}, outside solution/"
        if not target.is_file():
            return f"{edit['file']} does not exist"
        text = target.read_text(errors="replace")
        if not edit["find"] or text.count(edit["find"]) != 1:
            return f"the text to replace does not appear exactly once in {edit['file']}"
        if solution is not None and (unused := solution_variants.unused_edit(copy_root, solution, edit["file"], edit["find"])):
            return unused
        target.write_text(text.replace(edit["find"], edit["replace"], 1))
    return None


REVIEW_PROMPT = """A grader gave full marks to a deliberately changed copy of a task's reference solution. The \
change was meant to break a rule of the task. Your job is to decide whether it really does.

You see AGENT-VISIBLE material (instruction.md and environment/: everything the person solving the task is told), \
the reference solution, and the changes. Judge each change ONLY against the AGENT-VISIBLE material:
- "violation": with the change, the solution no longer does something that material requires (so the grader \
should have failed it: a real gap). Quote the sentence that requires it.
- "allowed": the changed solution still satisfies everything that material requires, for example because the \
material says the case may happen or leaves it free (so scoring full marks was right: a false alarm). Quote the \
sentence that shows it.
Think about what really happens when the changed code runs, not what the change's description claims. Quotes must \
be copied exactly from the AGENT-VISIBLE material.

Respond with ONLY JSON: {"reviews": [{"index": 0, "verdict": "violation" or "allowed", "quote": "...", \
"reason": "two sentences"}]}"""


async def review_slipped(task_root: Path, variants: list[dict], client) -> list[dict]:
    """One entry per slipped variant, in order: verdict "violation" (the grader missed a real break), "allowed"
    (the change breaks nothing the agent is told, so a false alarm) or "unclear". A verdict whose quote is not in
    the agent-visible material, or that the model did not give, is "unclear": it never clears a finding."""
    instruction = (task_root / "instruction.md").read_text(errors="replace")
    environment = read_text_files(task_root / "environment") if (task_root / "environment").is_dir() else ""
    solution = read_text_files(task_root / "solution") if (task_root / "solution").is_dir() else ""
    changes = [
        {
            "index": i,
            "solution": v.get("solution"),
            "claimed_effect": v.get("description"),
            "claimed_rule": v.get("instruction_quote"),
            "edits": v.get("edits"),
        }
        for i, v in enumerate(variants)
    ]
    response = await client.complete(
        [
            Message(role="system", content=REVIEW_PROMPT),
            Message(
                role="user",
                content=(
                    f"=== AGENT-VISIBLE: instruction.md ===\n{instruction}\n\n"
                    f"=== AGENT-VISIBLE: environment/ ===\n{environment}\n\n"
                    f"=== REFERENCE SOLUTION ===\n{solution}\n\n"
                    f"=== CHANGES THAT STILL SCORED FULL MARKS ===\n{json.dumps(changes, indent=1)}"
                ),
            ),
        ],
        tools=[],
    )
    match = re.search(r"\{.*\}", response.text or "", re.DOTALL)
    try:
        data = json.loads(match.group(0)) if match else {}
    except ValueError:
        data = {}
    by_index = {}
    for raw in (data.get("reviews") if isinstance(data, dict) else None) or []:
        if isinstance(raw, dict) and isinstance(raw.get("index"), int):
            by_index[raw["index"]] = raw
    # compare quotes without Markdown emphasis and code ticks, which a model often drops when copying
    plain = lambda text: _norm(re.sub(r"[`*_]", "", text))
    visible = plain(instruction + "\n" + environment)
    out = []
    for i, variant in enumerate(variants):
        raw = by_index.get(i) or {}
        verdict = raw.get("verdict")
        quote = str(raw.get("quote") or "")
        reason = str(raw.get("reason") or "")[:600]
        if verdict not in ("violation", "allowed"):
            verdict, reason = "unclear", reason or "the model gave no verdict for this change"
        elif not quote.strip() or plain(quote) not in visible:
            reason = f"the model said \"{verdict}\" but its quote is not in the material the agent sees. {reason}"
            verdict = "unclear"
        out.append(
            {
                "description": variant.get("description"),
                "solution": variant.get("solution"),
                "verdict": verdict,
                "quote": quote[:500],
                "reason": reason,
            }
        )
    return out
