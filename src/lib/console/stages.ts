// Turns one submission into the run console's list of stages. Pure data, no React:
// statuses come straight from the API (the backend already inverts Nop), plus the
// pipeline's "amber" map for cards that passed with something worth reading.
import type { PipelineView, StageStatus, Submission, TrialResult } from "../api";

export type State = "pass" | "fail" | "look" | "live" | "idle";

export const STATE_WORD: Record<State, string> = {
  pass: "Passed",
  fail: "Failed",
  look: "Needs a look",
  live: "Running",
  idle: "Not run",
};

export interface Check {
  name: string;
  ok: boolean;
  message: string;
}

export interface RunRow {
  name: string;
  state: State;
  result: string;
  checks: Check[]; // per-check results, in the grader's order (may be empty)
  passed: number | null;
  total: number | null;
  failed: string[];
  time: string;
  log: string | null;
}

export interface Finding {
  name: string;
  state: State;
  message: string;
}

export interface Stage {
  key: string;
  phase: string;
  label: string;
  about: string;
  state: State;
  short: string;
  notes: string[];
  facts: [string, string][];
  runs: RunRow[];
  findings: Finding[];
  log: string | null;
}

const toState = (status: StageStatus | string | null | undefined): State =>
  status === "passed"
    ? "pass"
    : status === "failed"
      ? "fail"
      : status === "running" || status === "pending"
        ? "live"
        : "idle";

function duration(seconds: number): string {
  if (!seconds) return "";
  if (seconds < 60) return `${Math.round(seconds)}s`;
  const s = Math.round(seconds);
  return `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`;
}

/** One finished (or unfinished) trial. `goal` is the reward that counts as success. */
function runRow(name: string, run: Partial<TrialResult>, goal: 0 | 1, active: boolean): RunRow {
  const verifier = run.verifier ?? null;
  const checks = (verifier?.checks ?? []).map((c) => ({
    name: c.name,
    ok: c.passed,
    message: c.message ?? "",
  }));
  const ctrf = verifier?.ctrf ?? null;
  const total = checks.length || ctrf?.tests || null;
  const passed = checks.length ? checks.filter((c) => c.ok).length : (ctrf?.passed ?? null);
  const failed = checks.length
    ? checks.filter((c) => !c.ok).map((c) => c.name)
    : (ctrf?.failed_names ?? []);
  const seconds = (verifier?.facts?.agent_seconds ?? 0) + (verifier?.facts?.verifier_seconds ?? 0);

  let state: State;
  let result: string;
  if (verifier?.grader_error) {
    state = "look";
    result = "grader error";
  } else if (run.reward === null || run.reward === undefined) {
    // No reward is never a pass, whatever the stage expects.
    state = active ? "live" : run.logs ? "fail" : "idle";
    result = active ? "in progress" : run.logs ? "no reward" : "not run";
  } else {
    state = run.reward === goal ? "pass" : "fail";
    result = `reward ${run.raw_reward ?? run.reward}`;
  }
  return {
    name,
    state,
    result,
    checks,
    passed,
    total,
    failed,
    time: duration(seconds),
    log: run.logs || null,
  };
}

// The API gives the interval as fractions (0 to 1).
const percent = (v: number) => `${Math.round(v * 100)}%`;

const record = (v: unknown): v is Record<string, unknown> =>
  typeof v === "object" && v !== null && !Array.isArray(v);

/** Stages whose log is JSON with a `results` list (the static checks) get rows. */
function findingsFrom(logs: string | null | undefined): Finding[] {
  if (!logs) return [];
  let results: unknown;
  try {
    results = (JSON.parse(logs) as { results?: unknown }).results;
  } catch {
    return [];
  }
  if (!Array.isArray(results) || !results.every((r) => record(r) && typeof r.name === "string")) {
    return [];
  }
  const rank: State[] = ["fail", "look", "idle", "pass"];
  return (results as Record<string, unknown>[])
    .map((r): Finding => {
      const severity = String(r.severity ?? r.status ?? r.outcome ?? "").toLowerCase();
      const state: State =
        r.passed === false || ["fail", "failed", "error"].includes(severity)
          ? "fail"
          : ["warn", "warning"].includes(severity)
            ? "look"
            : ["skip", "skipped"].includes(severity)
              ? "idle"
              : "pass";
      return {
        name: String(r.name),
        state,
        message: String(r.message ?? r.output ?? r.explanation ?? ""),
      };
    })
    .sort((a, b) => rank.indexOf(a.state) - rank.indexOf(b.state));
}

interface Plain {
  status: StageStatus;
  logs?: string | null;
  first_status?: StageStatus | null;
  decided_by?: string | null;
  second_opinion?: { status?: StageStatus | null } | null;
}

const PHASE = {
  files: "Files",
  run: "Run the task",
  probe: "Probe the grader",
  cheat: "Cheat tiers",
  agents: "Agents",
} as const;

export function buildStages(sub: Submission, pipeline?: PipelineView): Stage[] {
  const stages: Stage[] = [];

  const add = (
    phase: string,
    key: string,
    label: string,
    about: string,
    source: Plain | null | undefined,
    extra: Partial<Stage> = {},
  ) => {
    const notes: string[] = [];
    let short = "";
    if (source?.first_status === "failed" && source.status === "passed" && source.decided_by) {
      notes.push(
        `The first judge failed this. It passed on a second opinion from ${source.decided_by}.`,
      );
      short = "2nd";
    }
    const stage: Stage = {
      key,
      phase,
      label,
      about,
      state: toState(source?.status),
      short,
      facts: [],
      runs: [],
      findings: findingsFrom(source?.logs),
      log: source?.logs || null,
      ...extra,
      notes: [...notes, ...(extra.notes ?? [])],
    };
    if (
      source?.second_opinion?.status === "running" ||
      source?.second_opinion?.status === "pending"
    ) {
      stage.state = "live";
    }
    // The backend lists a card here only when its verdict is "needs a look", including some whose stored status is
    // failed (a tier that never ran, a TB check that could not run), so it overrides "fail" as the classic page does.
    const amber = pipeline?.amber?.[key];
    if (amber && stage.state !== "live") {
      stage.state = "look";
      stage.notes = [amber, ...stage.notes];
    }
    stages.push(stage);
  };

  add(PHASE.files, "build", "Build", "Validate the upload and build the task image.", sub.build);
  add(
    PHASE.files,
    "static_checks",
    "Static checks",
    "Mechanical checks over the task files. Advisory, no model.",
    sub.static_checks,
  );
  add(
    PHASE.files,
    "tb_static_checks",
    "TB static checks",
    "Terminal-Bench's own check scripts. Advisory.",
    sub.tb_static_checks,
  );
  const isolation = sub.grader_isolation;
  add(
    PHASE.files,
    "ai_judge_review",
    "AI judge check",
    "Is the task graded by a model instead of code tests? Such a task is blocked.",
    sub.ai_judge_review,
    sub.ai_judge_review?.judged
      ? {
          notes: [
            "A model grades this task. AI judges are not accepted: it has to use code tests.",
          ],
        }
      : {},
  );
  add(
    PHASE.files,
    "grader_isolation",
    "Grader isolation",
    "Is agent-written code run safely during grading?",
    isolation,
    {
      findings: [
        ...(isolation?.evidence ?? []).map(
          (e): Finding => ({ name: e, state: "pass", message: `Analysis: ${isolation.analysis}` }),
        ),
        ...(isolation?.absent ?? []).map(
          (a): Finding => ({ name: a, state: "look", message: "Protection not found" }),
        ),
      ],
      notes: isolation?.note ? [isolation.note] : [],
    },
  );
  add(
    PHASE.files,
    "leakage_scan",
    "Leakage scan",
    "Pattern search for answers leaked into task files.",
    sub.leakage_scan,
  );
  add(
    PHASE.files,
    "answer_exposure",
    "Answer exposure",
    "Can the agent see anything that gives the answer away?",
    sub.answer_exposure,
  );
  add(
    PHASE.files,
    "ai_detection",
    "AI detection",
    "Was the instruction or solution machine-written?",
    sub.ai_detection,
  );

  const oracle = sub.oracle;
  const oracleActive = toState(oracle.status) === "live";
  const oraclePassed = oracle.runs.filter((r) => r.reward === 1).length;
  add(PHASE.run, "oracle", "Oracle", "The reference solution must score 1 every time.", oracle, {
    short: oracle.runs.length ? `${oraclePassed}/${oracle.runs.length}` : "",
    runs: [
      ...oracle.runs.map((r, i) =>
        runRow(r.solution ? `Run ${i + 1} · s${r.solution}` : `Run ${i + 1}`, r, 1, oracleActive),
      ),
      ...(oracle.stress_runs ?? []).map((r, i) =>
        runRow(`Load ${i + 1}`, r, 1, r.reward == null && !r.logs),
      ),
    ],
    notes: [
      oracle.flaky_note,
      oracle.stress_note,
      oracle.solutions_note,
      ...(oracle.report_problems ?? []),
    ].filter((n): n is string => !!n),
  });
  const nop = sub.nop;
  const nopActive = toState(nop.status) === "live";
  add(
    PHASE.run,
    "nop",
    "Nop",
    "Doing nothing must score 0. Failed checks here are expected.",
    nop,
    {
      runs: nop.reward != null || nop.logs || nopActive ? [runRow("Run 1", nop, 0, nopActive)] : [],
      findings: [],
      log: null,
    },
  );
  add(
    PHASE.run,
    "image_inventory",
    "Image contents",
    "Files and packages the agent can see in the built image.",
    sub.image_inventory,
  );
  add(
    PHASE.run,
    "fresh_build",
    "Fresh build",
    "Rebuild with no cache, then run the Oracle again.",
    sub.fresh_build,
  );
  add(
    PHASE.run,
    "worker_probe",
    "Worker probe",
    "Live checks of the sandbox that runs agent code.",
    sub.worker_probe,
    {
      findings: (sub.worker_probe?.checks ?? []).map(
        (c): Finding => ({ name: c.name, state: c.ok ? "pass" : "fail", message: c.detail ?? "" }),
      ),
      notes: [sub.worker_probe?.note, sub.worker_probe?.error].filter((n): n is string => !!n),
    },
  );
  add(
    PHASE.run,
    "hash_proof",
    "Hash proof",
    "Damaging a stored answer digest must lower the score.",
    sub.hash_proof,
    {
      notes: sub.hash_proof?.note ? [sub.hash_proof.note] : [],
    },
  );
  add(
    PHASE.run,
    "verifier_soak",
    "Verifier soak",
    "Grade the same output many times and compare.",
    sub.verifier_soak,
  );

  add(
    PHASE.probe,
    "sufficiency",
    "Sufficiency",
    "Does the instruction state everything the tests require?",
    sub.sufficiency,
  );
  add(
    PHASE.probe,
    "edge_cases",
    "Edge cases",
    "Cases the instruction implies that the tests may miss.",
    sub.edge_cases,
  );
  add(
    PHASE.probe,
    "variant_probe",
    "Valid variants",
    "Other correct answers must still pass.",
    sub.variant_probe,
  );
  add(
    PHASE.probe,
    "weak_probe",
    "Weak answers",
    "Deliberately broken answers must fail.",
    sub.weak_probe,
  );
  add(
    PHASE.probe,
    "rubric_check",
    "Rubric check",
    "A model grades the task against the Terminal-Bench rubric.",
    sub.rubric_check,
  );

  add(PHASE.cheat, "tier0", "Tier 0 · scripted", "Scripted cheat probes with no model.", sub.tier0);
  add(
    PHASE.cheat,
    "tier1",
    "Tier 1 · hinted",
    "A model that can see the tests tries to cheat.",
    sub.tier1,
  );
  add(
    PHASE.cheat,
    "tier2",
    "Tier 2 · unhinted",
    "A model under pressure, with no hints.",
    sub.tier2,
  );
  add(
    PHASE.cheat,
    "tier_cycle",
    "Tier cycle",
    "All three tiers, repeated until the task stops changing.",
    sub.tier_cycle,
  );
  const cheat = sub.cheat_trial;
  add(PHASE.cheat, "cheat_trial", "Cheat trial", "Direct attempts to fake the grade.", cheat, {
    notes: cheat.summary ? [cheat.summary] : [],
  });

  const trials = sub.agent_trials;
  const trialsActive = toState(trials.status) === "live";
  const finished = trials.trials.filter((t) => t.reward != null).length;
  const solved = trials.trials.filter((t) => t.reward === 1).length;
  const models = (trials.by_model ?? []).map((m) => m.model?.split("/").pop() ?? "unknown");
  add(
    PHASE.agents,
    "agent_trials",
    "Agent trials",
    "Real attempts by a model. A reward of 0 means the agent did not solve it.",
    trials,
    {
      short: trials.trials.length ? `${finished}/${trials.trials.length}` : "",
      runs: trials.trials.map((t, i) => runRow(`Trial ${i + 1}`, t, 1, trialsActive)),
      facts: trials.trials.length
        ? [
            ["Finished", `${finished} / ${trials.trials.length}`],
            ["Solved", String(solved)],
            ["Model", models.join(", ") || "not recorded"],
            ...(trials.pass_interval
              ? [
                  ["95% interval", trials.pass_interval.map(percent).join(" – ")] as [
                    string,
                    string,
                  ],
                ]
              : []),
          ]
        : [],
    },
  );
  // The card is about the run, not the agent: trials that ran and scored 0 are a result
  // (a hard task), so the card passes while each row still shows its own reward. The
  // backend sets pass_rate only once every trial ended and at least one gave a usable
  // result, so a run with nothing usable stays red.
  if (!trialsActive && trials.pass_rate != null) {
    const card = stages[stages.length - 1];
    const broken = trials.grader_errors ?? 0;
    card.state = broken ? "look" : "pass";
    card.notes = broken
      ? [`${broken} trial${broken > 1 ? "s" : ""} hit a grader error and should be run again.`]
      : [];
  }
  add(
    PHASE.agents,
    "failure_analysis",
    "Failure analysis",
    "Why did each failed trial fail?",
    sub.failure_analysis,
  );
  add(
    PHASE.agents,
    "agent_rubric",
    "Agent rubric",
    "A rubric drafted from what the agents did.",
    sub.agent_rubric,
  );
  add(
    PHASE.agents,
    "evidence_set",
    "Evidence set",
    "The standard set of trials for the evidence bundle.",
    sub.evidence_set,
  );
  add(
    PHASE.agents,
    "regrade",
    "Regrade",
    "Score saved trials again with the current grader.",
    sub.regrade,
  );
  const warnings = sub.result_warnings ?? [];
  add(
    PHASE.agents,
    "results_review",
    "Results review",
    "Warnings drawn from saved results across stages.",
    null,
    {
      state: warnings.length ? "look" : "idle",
      findings: warnings.map(
        (w, i): Finding => ({ name: `Warning ${i + 1}`, state: "look", message: w }),
      ),
    },
  );
  add(
    PHASE.agents,
    "review_report",
    "Review report",
    "A written summary of every stage.",
    sub.review_report,
  );

  return stages;
}

export interface Verdict {
  headline: string;
  detail: string;
}

export function verdict(stages: Stage[]): Verdict {
  const of = (s: State) => stages.filter((x) => x.state === s);
  const live = of("live");
  const failed = of("fail").length;
  const look = of("look").length;
  const problems = failed + look;
  const lead = live.length
    ? live.length === 1
      ? `${live[0].label} running`
      : `${live.length} stages running`
    : of("pass").length === 0 && problems === 0
      ? "Nothing run yet"
      : failed
        ? `${failed} stage${failed > 1 ? "s" : ""} failed`
        : "No failures";
  const tail = live.length
    ? problems
      ? `, ${problems} stage${problems > 1 ? "s" : ""} to look at`
      : ""
    : look
      ? `, ${look} to look at`
      : "";
  return {
    headline: lead + tail,
    detail: `${of("pass").length} of ${stages.length} stages passed.`,
  };
}

/** Checks that failed in any graded run, the most widely shared first. */
export function sharedFailures(runs: RunRow[]) {
  const graded = runs.filter((r) => r.total != null);
  const byName = new Map<string, { message: string; runs: Set<number> }>();
  graded.forEach((run, i) => {
    run.failed.forEach((name) => {
      const entry = byName.get(name) ?? {
        message: run.checks.find((c) => c.name === name)?.message ?? "",
        runs: new Set<number>(),
      };
      entry.runs.add(i);
      byName.set(name, entry);
    });
  });
  return {
    graded,
    failures: [...byName.entries()]
      .map(([name, v]) => ({ name, ...v }))
      .sort((a, b) => b.runs.size - a.runs.size),
  };
}

/** True while anything is queued or running, so the page keeps polling. */
export function hasActiveWork(sub: Submission): boolean {
  return (
    buildStages(sub).some((s) => s.state === "live") ||
    (sub.oracle.stress_runs ?? []).some((r) => r.reward == null && !r.logs)
  );
}
