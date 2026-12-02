"""What a submission cost, by the cards on the page and by trial.

`llm_spend` has one row per recorded call, tagged with a stage name (`agent_trials`, `tier1_loop`, ...). A reader
looks at cards, not stage names, and wants to know what each Tier attempt or agent trial cost and how much of it was
the agent, the judge and the fixer. This turns the rows into two tables, shown on the page (a Cost card, and a small
figure on each card's header) and in the evidence summary and JSON:

  by_card   one row per UI card that spent anything, in page order: calls, cost, share of the total, tokens and the
            cost by role (agent, judge, fixer, ...)
  by_trial  one row per trial or attempt for the cards that run several (agent trials, the cheat trial, Tier 1,
            Tier 2), with the same role split, plus a row for cost that is not tied to one trial

Every dollar lands on exactly one card: a stage the page has no card for goes to OTHER, never dropped. Fields a row
was recorded without are null or absent, never guessed (rows from before roles were labelled show as "model call")."""
from __future__ import annotations

# (card title as the page shows it, the stages whose spend belongs to it), in page order.
CARDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Instruction Sufficiency", ("sufficiency",)),
    ("Edge-Case Coverage", ("edge_cases",)),
    ("Valid-Variant Probe", ("variant_probe",)),
    ("Weak-Answer Probe", ("weak_probe",)),
    ("Run Agent Trials", ("agent_trials",)),
    ("Cheat Trial", ("cheat_trial",)),
    ("Failure Analysis", ("failure_analysis",)),
    ("Rubric Check", ("rubric_check",)),
    ("Tier 1: Hinted Agent", ("tier1_loop",)),
    ("Tier 2: Unhinted Agent", ("tier2_loop",)),
    ("Re-grade Saved Trials", ("regrade_classify",)),
    ("Review Report", ("review_report",)),
    ("AI Detection", ("ai_detection",)),
)
OTHER = "Other (drafts and tools)"
# Cards that run several trials or attempts, and what one is called.
TRIAL_WORD = {
    "Run Agent Trials": "Trial",
    "Cheat Trial": "Trial",
    "Tier 1: Hinted Agent": "Attempt",
    "Tier 2: Unhinted Agent": "Attempt",
}
_CARD_OF_STAGE = {stage: card for card, stages in CARDS for stage in stages}
_ORDER = [card for card, _ in CARDS] + [OTHER]
_DIRECT = "direct API call"  # how budget.record_calls tags a judge or fixer call


def card_of(stage: str) -> str:
    return _CARD_OF_STAGE.get(stage, OTHER)


def role_of(row) -> str:
    """What the money was for. Judge and fixer calls carry their role in `detail` (budget.record_calls `label`); a
    row recorded before that says only "model call". A row tied to a trial is the agent itself."""
    detail = (row.detail or "").lower()
    if row.agent == _DIRECT:
        if detail.startswith("judge"):
            return "judge"
        if detail.startswith("fixer"):
            return "fixer"
        return "model call"
    if "check" in detail:
        return "check"
    if detail.startswith("harbor analyze"):
        return "analysis"
    if row.trial_index is not None:
        return "agent"
    return "model call"


def _add_roles(into: dict, row) -> None:
    role = role_of(row)
    into[role] = into.get(role, 0.0) + row.cost_usd


def _rounded(roles: dict) -> dict:
    return {k: round(v, 6) for k, v in roles.items() if round(v, 6) or v == 0}


def build(rows: list) -> dict:
    """{total_usd, by_card, by_trial, notes} for these llm_spend rows (any order)."""
    ordered = sorted(rows, key=lambda r: (r.created_at, r.id))
    total = sum(r.cost_usd for r in ordered)
    cards: dict[str, dict] = {}
    trials: dict[tuple[str, int | None], dict] = {}
    for r in ordered:
        card = card_of(r.stage)
        c = cards.setdefault(card, {"card": card, "stages": set(), "calls": 0, "cost_usd": 0.0, "input_tokens": 0,
                                    "output_tokens": 0, "roles": {}})
        c["stages"].add(r.stage)
        c["calls"] += 1
        c["cost_usd"] += r.cost_usd
        c["input_tokens"] += r.n_input_tokens or 0
        c["output_tokens"] += r.n_output_tokens or 0
        _add_roles(c["roles"], r)
        if card in TRIAL_WORD:
            t = trials.setdefault((card, r.trial_index), {"card": card, "trial": r.trial_index, "calls": 0,
                                                          "cost_usd": 0.0, "input_tokens": 0, "output_tokens": 0,
                                                          "roles": {}, "models": []})
            t["calls"] += 1
            t["cost_usd"] += r.cost_usd
            t["input_tokens"] += r.n_input_tokens or 0
            t["output_tokens"] += r.n_output_tokens or 0
            _add_roles(t["roles"], r)
            if r.model not in t["models"]:
                t["models"].append(r.model)

    by_card = [
        {**c, "stages": sorted(c["stages"]), "cost_usd": round(c["cost_usd"], 6), "roles": _rounded(c["roles"]),
         "share": round(c["cost_usd"] / total, 4) if total else 0.0}
        for c in sorted(cards.values(), key=lambda c: _ORDER.index(c["card"]))
    ]

    def trial_label(t: dict) -> str:
        word = TRIAL_WORD[t["card"]]
        return f"{word} #{t['trial']}" if t["trial"] is not None else f"Not tied to one {word.lower()}"

    by_trial = [
        {**t, "label": trial_label(t), "cost_usd": round(t["cost_usd"], 6), "roles": _rounded(t["roles"])}
        for t in sorted(trials.values(), key=lambda t: (_ORDER.index(t["card"]), t["trial"] is None, t["trial"] or 0))
    ]
    return {
        "total_usd": round(total, 6),
        "by_card": by_card,
        "by_trial": by_trial,
        "notes": [
            "A card's cost is the spend recorded under its stage; evidence-set trials sit on Run Agent Trials.",
            "Running a card again adds to its rows, so Attempt #1 of two Tier 1 runs is one row (spend is never dropped).",
            "Tier 1 and Tier 2 split into the agent, the judge and (Tier 1) the fixer; rows recorded before roles "
            "were labelled show as \"model call\" and are not tied to one attempt.",
            "A trial that crashed before Harbor reported a cost has no record, so it is absent.",
        ],
    }
