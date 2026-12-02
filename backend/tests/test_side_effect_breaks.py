"""Gap analysis H7: passing by breaking something the tests ignore (auth turned off, chmod 777, unrelated data
deleted). The Weak-Answer probe asks for side-effect breaks and labels them; Sufficiency asks the same question of
the tests ([side-effects])."""
import asyncio
import json
from types import SimpleNamespace

from app.services import sufficiency_judge, task_runner, variant_probe
from tests.test_solution_variants import task

INSTRUCTION = "Fix the report endpoint. Keep authentication enabled for every route. Do not delete existing users."


def propose(tmp_path, monkeypatch, mode, variants):
    root = task(tmp_path, files={"solution/solve.sh": "sed -i s/bug/fix/ /app/app.py\n"})
    (root / "instruction.md").write_text(INSTRUCTION)
    seen = {}

    class Client:
        async def complete(self, messages, tools):
            seen["system"] = messages[0].content
            return SimpleNamespace(text=json.dumps({"variants": variants}))

    monkeypatch.setattr(variant_probe, "get_llm_client", Client)
    return asyncio.run(variant_probe.propose_variants(root, mode)), seen


EDIT = [{"file": "solution/solve.sh", "find": "sed -i s/bug/fix/ /app/app.py",
         "replace": "sed -i s/bug/fix/ /app/app.py && sed -i s/AUTH=1/AUTH=0/ /app/config"}]


def test_the_weak_answer_prompt_asks_for_side_effect_breaks(tmp_path, monkeypatch):
    out, seen = propose(tmp_path, monkeypatch, "broken", [
        {"description": "auth off, answer right", "kind": "side_effect",
         "instruction_quote": "Keep authentication enabled for every route.", "edits": EDIT},
        {"description": "wrong total", "kind": "rule", "instruction_quote": "Fix the report endpoint.", "edits": EDIT},
        {"description": "no kind given", "instruction_quote": "Fix the report endpoint.", "edits": EDIT},
        {"description": "made-up rule", "kind": "side_effect", "instruction_quote": "Never use chmod.", "edits": EDIT},
    ])
    assert "SIDE-EFFECT BREAKS" in seen["system"] and "chmod 777" in seen["system"]
    assert [v["kind"] for v in out["variants"]] == ["side_effect", "rule", "rule"]
    # a side-effect break still needs a rule the instruction really states
    assert out["dropped"] == [{"description": "made-up rule", "reason": "its quote is not in instruction.md"}]


def test_valid_variants_carry_no_kind(tmp_path, monkeypatch):
    out, seen = propose(tmp_path, monkeypatch, "valid", [
        {"description": "same answer, other form", "kind": "side_effect",
         "instruction_quote": "Fix the report endpoint.", "edits": EDIT}])
    assert "SIDE-EFFECT" not in seen["system"] and "kind" not in out["variants"][0]


def test_the_kind_reaches_the_probe_result(tmp_path, monkeypatch):
    root = task(tmp_path, files={"solution/solve.sh": "sed -i s/bug/fix/ /app/app.py\n"})

    async def run_single(*a, **k):
        return SimpleNamespace(reward=1.0, report={}, logs="")

    monkeypatch.setattr(task_runner.harbor_runner, "run_single", run_single)
    variant = {"description": "auth off", "kind": "side_effect", "instruction_quote": "q", "edits": EDIT}
    entry = asyncio.run(task_runner._run_variant(root, tmp_path / "runs", 0, variant, "broken", 10))
    assert entry["kind"] == "side_effect" and entry["status"] == "slipped_through"


def test_sufficiency_asks_about_side_effects():
    prompt = sufficiency_judge.SYSTEM_PROMPT
    assert "[side-effects]" in prompt and "authentication" in prompt and "must stay intact" in prompt
