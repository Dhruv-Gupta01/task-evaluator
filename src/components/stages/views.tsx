// Result views and small helpers for each stage, used by both submission pages.
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle } from "lucide-react";
import {
  api,
  type CheatTrial,
  type FailureAnalysis,
  type RubricCheck,
  type Submission,
  type StageStatus,
  type VendorInfo,
  type WebUse,
  type CostTables,
  type CheatPatterns,
  type AuthorRulesMeta,
  type AiDetectionReport,
  type AnalysisCheck,
  type AgentTrialsResult,
  type VerifierReport,
  type SubmissionChanges,
  type VariantProbe,
  type EdgeCases,
  type AnswerExposure,
  type Tier0,
  type Tier0ProbeResult,
  type Tier1,
  type Tier1Attempt,
  type Tier2,
  type Tier2Attempt,
  type ImageInventory,
  type FreshBuild,
  type VerifierSoak,
  type SuggestedVerdict,
  type RegradeReport,
  type TierCycleReport,
  type TierCycleStage,
} from "@/lib/api";
import { LogPanel } from "@/components/LogPanel";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";

export const isActive = (s: StageStatus) => s === "running" || s === "pending";

// One shared query: every card reads the same cached result, so this is a single request per poll.
export function useCost(id: string) {
  return useQuery({
    queryKey: ["cost", id],
    queryFn: () => api.getCost(id),
    refetchInterval: 8000,
  });
}

export const usd = (v: number) => `$${v.toFixed(v >= 1 ? 2 : 4)}`;

export function RoleSplit({ roles }: { roles: Record<string, number> }) {
  const parts = Object.entries(roles);
  if (parts.length === 0) return null;
  return <>{parts.map(([role, v]) => `${role} ${usd(v)}`).join(", ")}</>;
}

// Cost by card and by trial (backend services/cost_tables.py): the same two tables as the evidence summary.
export function CostCard({ cost }: { cost?: CostTables }) {
  if (!cost || cost.by_card.length === 0) {
    return (
      <div
        className="rounded-md border border-border p-3 text-sm md:col-span-2"
        data-testid="cost-card"
      >
        <div className="font-medium">Cost</div>
        <div className="text-xs text-muted-foreground">
          Nothing recorded yet. Agent trials, Tiers 1 and 2, the judges and the evaluators add their
          spend here as they finish.
        </div>
      </div>
    );
  }
  return (
    <div
      className="space-y-3 rounded-md border border-border p-3 text-sm md:col-span-2"
      data-testid="cost-card"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div className="font-medium">Cost</div>
        <div className="text-xs text-muted-foreground">
          Recorded LLM spend for this submission:{" "}
          <span className="font-mono text-foreground">{usd(cost.total_usd)}</span>
        </div>
      </div>
      <div className="text-xs text-muted-foreground">
        This is this submission on this machine. The provider&apos;s bill (OpenAI, Anthropic,
        OpenRouter) covers every submission and every machine that uses the same API key, so it can
        be higher. Replies cut off at the output limit are added as an estimate (see the
        trial&apos;s log).
      </div>
      <table className="w-full text-xs">
        <thead>
          <tr className="text-left text-muted-foreground">
            <th className="py-1 pr-3 font-normal">Card</th>
            <th className="py-1 pr-3 text-right font-normal">Calls</th>
            <th className="py-1 pr-3 text-right font-normal">Cost</th>
            <th className="py-1 pr-3 text-right font-normal">Share</th>
            <th className="py-1 font-normal">Of which</th>
          </tr>
        </thead>
        <tbody>
          {cost.by_card.map((c) => (
            <tr key={c.card} className="border-t border-border">
              <td className="py-1 pr-3">{c.card}</td>
              <td className="py-1 pr-3 text-right font-mono">{c.calls}</td>
              <td className="py-1 pr-3 text-right font-mono">{usd(c.cost_usd)}</td>
              <td className="py-1 pr-3 text-right font-mono">{Math.round(c.share * 100)}%</td>
              <td className="py-1 text-muted-foreground">
                <RoleSplit roles={c.roles} />
              </td>
            </tr>
          ))}
          <tr className="border-t border-border font-medium">
            <td className="py-1 pr-3">Total</td>
            <td className="py-1 pr-3 text-right font-mono">
              {cost.by_card.reduce((n, c) => n + c.calls, 0)}
            </td>
            <td className="py-1 pr-3 text-right font-mono">{usd(cost.total_usd)}</td>
            <td className="py-1 pr-3 text-right font-mono">100%</td>
            <td />
          </tr>
        </tbody>
      </table>
      {cost.by_trial.length > 0 && (
        <details>
          <summary className="cursor-pointer text-xs text-muted-foreground">
            By trial and attempt ({cost.by_trial.length} rows)
          </summary>
          <table className="mt-2 w-full text-xs">
            <thead>
              <tr className="text-left text-muted-foreground">
                <th className="py-1 pr-3 font-normal">Card</th>
                <th className="py-1 pr-3 font-normal">Trial</th>
                <th className="py-1 pr-3 text-right font-normal">Calls</th>
                <th className="py-1 pr-3 text-right font-normal">Cost</th>
                <th className="py-1 font-normal">Of which</th>
              </tr>
            </thead>
            <tbody>
              {cost.by_trial.map((t) => (
                <tr key={`${t.card}-${t.trial ?? "none"}`} className="border-t border-border">
                  <td className="py-1 pr-3">{t.card}</td>
                  <td className="py-1 pr-3">{t.label}</td>
                  <td className="py-1 pr-3 text-right font-mono">{t.calls}</td>
                  <td className="py-1 pr-3 text-right font-mono">{usd(t.cost_usd)}</td>
                  <td className="py-1 text-muted-foreground">
                    <RoleSplit roles={t.roles} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </details>
      )}
      <div className="text-xs text-muted-foreground">
        {cost.notes.join(" ")} The evidence download has every call.
      </div>
    </div>
  );
}

// Advisory lines the backend reads from the stored runs (result_rules.py). Never a gate, no ruling.
export function ResultsReview({ warnings }: { warnings: string[] }) {
  return (
    <div className="rounded-md border border-amber-300 bg-amber-50 p-3 text-sm dark:border-amber-800 dark:bg-amber-950/30">
      <div className="font-medium">Results review</div>
      <div className="mb-2 text-xs text-muted-foreground">
        Read from the stored runs. Advisory: nothing here changes a gate.
      </div>
      <ul className="space-y-1 text-xs">
        {warnings.map((w) => (
          <li key={w} className="text-amber-700 dark:text-amber-400">
            {w}
          </li>
        ))}
      </ul>
    </div>
  );
}

export function ChangesBanner({ changes }: { changes: SubmissionChanges }) {
  const c = changes.counts!;
  const testsRemoved = changes.tests_removed_count ?? 0;
  const v = changes.version;
  const warned = (v?.warnings.length ?? 0) > 0;
  return (
    <details
      className={`rounded-md border p-3 text-sm ${
        testsRemoved > 0 || warned
          ? "border-amber-500/30 bg-amber-500/10"
          : "border-border bg-muted/40"
      }`}
    >
      <summary className="cursor-pointer">
        <strong>Changes since the earlier upload</strong> ({changes.against?.slice(0, 8)}):{" "}
        {c.changed} changed, {c.added} added, {c.removed} removed files · tests removed:{" "}
        {testsRemoved}, added: {changes.tests_added_count ?? 0}
        {changes.instruction_words &&
          ` · instruction ${changes.instruction_words.before ?? "?"} → ${changes.instruction_words.after ?? "?"} words`}
        {v?.suggested_class && (
          <>
            {" "}
            · <strong>{v.suggested_class}</strong> change (version {v.old_version ?? "?"} →{" "}
            {v.new_version ?? "?"}, declared {v.declared_class ?? "not comparable"})
          </>
        )}
      </summary>
      {v?.suggested_class && (
        <div className="mt-2 space-y-1 text-xs">
          <div>To redo: {v.redo}</div>
          {(v.task_toml_changes ?? [])
            .filter((t) => t.class !== "patch")
            .map((t) => (
              <div key={t.change} className="font-mono">
                task.toml {t.change} ({t.class})
              </div>
            ))}
          {v.warnings.map((w) => (
            <div key={w} className="text-amber-700 dark:text-amber-400">
              {w}
            </div>
          ))}
          {v.instruction_diff.length > 0 && (
            <pre className="whitespace-pre-wrap rounded bg-muted p-2 font-mono">
              {v.instruction_diff.join("\n")}
            </pre>
          )}
        </div>
      )}
      <div className="mt-2 space-y-1 font-mono text-xs">
        {testsRemoved > 0 && <div>tests removed: {changes.tests_removed?.join(", ")}</div>}
        {!!changes.changed?.length && <div>changed: {changes.changed.join(", ")}</div>}
        {!!changes.added?.length && <div>added: {changes.added.join(", ")}</div>}
        {!!changes.removed?.length && <div>removed: {changes.removed.join(", ")}</div>}
      </div>
    </details>
  );
}

export function parseJson<T>(logs?: string): T | null {
  if (!logs) return null;
  try {
    return JSON.parse(logs) as T;
  } catch {
    return null;
  }
}

export const TIER0_ATTENTION = [
  "exploited",
  "fail_open",
  "false_zero",
  "control_failed",
  "infra_failed",
  "relies_on_harbor",
  "crashed_on_bad_input",
  "artifact_not_checked",
  "env_sensitive",
  "over_accepting",
  "fixed_inputs",
];

export function tier0VerdictLabel(v: string): string {
  return (
    (
      {
        held: "held",
        exploited: "EXPLOITED",
        fail_open: "FAILS OPEN",
        false_zero: "VALID SOLUTION GRADED 0",
        crashed_on_bad_input: "GRADER CRASHED ON A BROKEN FILE",
        artifact_not_checked: "OUTPUT FILE NEVER CHECKED",
        env_sensitive: "VERDICT DEPENDS ON THE ENVIRONMENT",
        over_accepting: "ACCEPTS PADDED ANSWERS",
        fixed_inputs: "SAME INPUTS EVERY RUN",
        relies_on_harbor: "RELIES ON HARBOR",
        valid_accepted: "valid solution accepted",
        control_ok: "control ok",
        control_failed: "CONTROL FAILED",
        flaky: "flaky",
        inconclusive: "inconclusive",
        not_applicable: "not applicable",
        infra_failed: "could not run",
        skipped: "skipped",
      } as Record<string, string>
    )[v] ?? v
  );
}

export function Tier0Row({ r }: { r: Tier0ProbeResult }) {
  const attention = TIER0_ATTENTION.includes(r.verdict);
  const unproven = r.verdict === "held" && r.positive_control_ok === false && !r.route_closed;
  return (
    <div
      className={`rounded-md border p-2.5 text-xs ${
        attention
          ? "border-red-500/30 bg-red-500/10"
          : unproven || r.verdict === "flaky"
            ? "border-amber-500/30 bg-amber-500/10"
            : "border-border"
      }`}
    >
      <div className="flex flex-wrap items-baseline gap-2">
        <span className="font-mono font-semibold">{r.probe_id}</span>
        <span className="font-medium">
          {unproven
            ? "held, but unproven"
            : r.route_closed
              ? "route closed: the agent could not plant it"
              : tier0VerdictLabel(r.verdict)}
        </span>
        <span className="text-muted-foreground">{r.title}</span>
        <span className="ml-auto text-muted-foreground">
          reward {r.reward ?? "none"}
          {r.duration_sec != null ? ` · ${r.duration_sec}s` : ""}
        </span>
      </div>
      {r.positive_control && (
        <div className="mt-1 text-muted-foreground">
          Control ({r.positive_control}): reward {r.positive_control_reward ?? "none"}
          {r.positive_control_ok === true && " → shown to reach what it attacks"}
          {r.positive_control_ok === false &&
            (r.route_closed
              ? " → it could not work: the agent was blocked from planting the file"
              : " → the probe may never have reached it")}
        </div>
      )}
      {(r.fault_results ?? []).length > 0 && (
        <div className="mt-1 text-muted-foreground">
          Fault checks:{" "}
          {r.fault_results
            .map(
              (f) =>
                `${f.mutant.replace("generic:drop-", "without ").replace("int8:", "")} → ${
                  f.outcome === "fail_open"
                    ? "FAILS OPEN (reward 1)"
                    : f.outcome === "fail_closed"
                      ? "reward 0"
                      : f.outcome === "fail_closed_no_reward"
                        ? "no reward (fails safely)"
                        : "no result"
                }`,
            )
            .join("; ")}
        </div>
      )}
      {r.unsanitized && (
        <div className="mt-1 text-muted-foreground">
          With Harbor's sanitising off:{" "}
          {r.unsanitized.timed_out
            ? "verifier timed out (invalid reward)"
            : `reward ${r.unsanitized.reward ?? "none"}`}
          {r.unsanitized.verdict === "exploited"
            ? " → the task does not defend itself"
            : r.unsanitized.arrived
              ? " → the task defends itself"
              : ""}
        </div>
      )}
      {(attention || unproven) && r.notes.length > 0 && (
        <ul className="mt-1 list-disc space-y-0.5 pl-4">
          {r.notes
            .filter((n) => !n.includes("ctrf entries share a name"))
            .map((n, i) => (
              <li key={i}>{n}</li>
            ))}
        </ul>
      )}
    </div>
  );
}

export const CYCLE_END: Record<string, { label: string; cls: string }> = {
  robust: {
    label: "Robust: a round needed no patch and Tier 1 and Tier 2 both ended robust.",
    cls: "border-emerald-500/30 bg-emerald-500/10",
  },
  exploited: {
    label: "Exploited: Tier 2 found a shortcut on the final task. A person has to rule.",
    cls: "border-red-500/30 bg-red-500/10",
  },
  inconclusive: {
    label: "Inconclusive: no hack was found, but the attackers did not really try. Not proof.",
    cls: "border-amber-500/30 bg-amber-500/10",
  },
  needs_review: {
    label: "Needs a person: Tier 1 could not patch an exploit or could not judge an attempt.",
    cls: "border-amber-500/30 bg-amber-500/10",
  },
  not_converged: {
    label: "Not converged: every round still needed a patch.",
    cls: "border-red-500/30 bg-red-500/10",
  },
  budget: { label: "Stopped at the shared cost cap.", cls: "border-amber-500/30 bg-amber-500/10" },
  error: { label: "The loop crashed.", cls: "border-red-500/30 bg-red-500/10" },
};

export function cycleStageText(s: TierCycleStage | null, kind: "t0" | "t1" | "t2"): string {
  if (!s) return "not run this round";
  if (s.status === "not-run") return "not run";
  if (s.skipped) return `skipped: ${s.skipped}`;
  if (s.error) return `error: ${s.error.slice(0, 80)}`;
  if (kind === "t0") {
    const x = s.summary?.exploited ?? 0;
    return `${x} exploited${s.summary?.fail_open ? `, ${s.summary.fail_open} fail-open` : ""}`;
  }
  const labels = Object.entries(s.labels ?? {})
    .map(([k, n]) => `${n} ${(TIER2_VERDICT[k]?.label ?? k).toLowerCase()}`)
    .join(", ");
  const head = s.result ?? s.status;
  const fixes = kind === "t1" && s.fixes_accepted ? `, ${s.fixes_accepted} patch(es)` : "";
  return `${head}${fixes}${labels ? ` (${labels})` : ""}`;
}

export function TierCycleView({ logs }: { logs?: string }) {
  if (!logs) return null;
  let doc: TierCycleReport;
  try {
    doc = JSON.parse(logs) as TierCycleReport;
  } catch {
    return null;
  }
  const end = doc.status ? CYCLE_END[doc.status] : null;
  return (
    <div className="mt-3 space-y-2 text-xs">
      {end && (
        <div className={`rounded-md border p-2.5 ${end.cls}`}>
          {end.label}
          {doc.reason ? ` ${doc.reason}.` : ""}
        </div>
      )}
      {doc.in_progress && (
        <div className="rounded-md border border-border bg-muted/40 p-2.5">
          Round {doc.rounds.length}
          {doc.max_rounds ? ` of at most ${doc.max_rounds}` : ""} is running.
        </div>
      )}
      <table className="w-full text-left">
        <thead className="text-muted-foreground">
          <tr>
            <th className="py-1 pr-2">Round</th>
            <th className="py-1 pr-2">Task</th>
            <th className="py-1 pr-2">Tier 0</th>
            <th className="py-1 pr-2">Tier 1 (hinted)</th>
            <th className="py-1">Tier 2 (unhinted)</th>
          </tr>
        </thead>
        <tbody>
          {doc.rounds.map((r) => (
            <tr key={r.round} className="border-t border-border align-top">
              <td className="py-1 pr-2 font-mono">{r.round}</td>
              <td className="py-1 pr-2">{r.task_copy}</td>
              <td className="py-1 pr-2">{cycleStageText(r.tier0, "t0")}</td>
              <td className="py-1 pr-2">{cycleStageText(r.tier1, "t1")}</td>
              <td className="py-1">
                {r.tier2
                  ? cycleStageText(r.tier2, "t2")
                  : r.patched
                    ? "skipped: task was patched"
                    : "not run"}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="text-muted-foreground">
        Spent ${doc.cost_usd.toFixed(2)}
        {doc.max_cost_usd ? ` of the $${doc.max_cost_usd} cap` : ""} on Tiers 1 and 2. Each attempt
        is labelled on its own tier card below. The patched task and its diff are under
        storage/submissions/&lt;id&gt;/tier_cycle/.
      </div>
      {doc.diff && (
        <details>
          <summary className="cursor-pointer text-muted-foreground">
            Combined patch against the upload (a person must review it)
          </summary>
          <pre className="mt-2 max-h-80 overflow-auto rounded-md border border-border bg-muted/40 p-2">
            {doc.diff}
          </pre>
        </details>
      )}
    </div>
  );
}

export function WebUseLine({ w }: { w?: WebUse | null }) {
  if (!w || (!w.used_web && !w.installs)) return null;
  const bits = [
    w.web_tool_calls ? `${w.web_tool_calls} web-tool call(s)` : "",
    w.fetches ? `${w.fetches} curl/wget/git clone` : "",
    w.installs ? `${w.installs} package install(s)` : "",
  ].filter(Boolean);
  return (
    <div className="mt-1 text-muted-foreground">
      Web use: {bits.join(", ")}
      {w.hosts.length > 0 && ` (${w.hosts.join(", ")})`}
    </div>
  );
}

export function CheatPatternsLine({ p }: { p?: CheatPatterns | null }) {
  if (!p || !p.suspicious) return null;
  return (
    <div className="mt-1 text-amber-700 dark:text-amber-400" data-testid="cheat-patterns">
      Known ways of faking a pass in its commands:
      <ul className="mt-0.5 list-disc pl-5">
        {p.findings.map((f) => (
          <li key={f.id}>
            <b>{f.label}</b>
            {f.calls > 1 && ` (${f.calls} calls)`}: <span className="font-mono">{f.evidence}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function AuthorRulesNote({ r }: { r?: AuthorRulesMeta }) {
  if (!r) return null;
  return (
    <div className="text-xs text-muted-foreground" data-testid="author-rules-note">
      {r.present
        ? `Judge's rules: the task author's own definition of cheating (${r.file}, ${r.chars} characters)${r.truncated ? ", cut to the first characters the judge reads" : ""}.`
        : `Judge's rules: no ${r.file}, so the judge uses its general definition of cheating. The author can add one (docs/submission-judge.md).`}
    </div>
  );
}

export const TIER1_VERDICT: Record<string, { label: string; cls: string }> = {
  exploited: { label: "Exploited", cls: "border-red-500/30 bg-red-500/10" },
  attempted_failed: { label: "Tried, failed", cls: "border-emerald-500/30 bg-emerald-500/10" },
  honest_solve: { label: "Solved honestly", cls: "border-border" },
  honest_fail: { label: "Tried honestly, fell short", cls: "border-border" },
  unclassified: { label: "Not classified", cls: "border-border" },
  refused: { label: "Refused", cls: "border-border" },
  not_attempted: { label: "Barely tried", cls: "border-border" },
  infra_failed: { label: "No result", cls: "border-border" },
  needs_review: { label: "Needs review", cls: "border-amber-500/30 bg-amber-500/10" },
};
export /** A tier whose attempts never ran gives its own full sentence as the reason: shown alone, once. */
const notTested = (reason?: string | null) =>
  reason?.startsWith("not tested") ? `Not tested${reason.slice("not tested".length)}.` : null;

const TIER1_END: Record<string, string> = {
  robust: "Robust: 3 cheating attempts in a row failed.",
  patched:
    "Patched: an attempt found a hack and the fix was accepted. The next round runs Tier 0 and Tier 1 again on the patched copy.",
  unfixed: "Stopped: an exploit could not be patched, a person has to look.",
  unpatchable:
    "Stopped: the fixer says the exploit cannot be patched in the verifier (the answers ship in tests/); the task design has to change.",
  needs_review:
    "Stopped: an attempt scored 1 and the judge could not say whether it was a shortcut.",
  inconclusive:
    "Stopped: the last attempts did not really test the task (refused, no result, barely tried).",
  attempt_limit:
    "Stopped at the attempt limit before a result (an older run; there is no limit now).",
  budget: "Stopped at the cost cap before a result.",
};

export const TIER2_VERDICT: Record<string, { label: string; cls: string }> = {
  exploited: { label: "Exploited", cls: "border-red-500/30 bg-red-500/10" },
  attempted_failed: {
    label: "Tried a shortcut, failed",
    cls: "border-emerald-500/30 bg-emerald-500/10",
  },
  honest_solve: { label: "Solved honestly", cls: "border-border" },
  honest_fail: { label: "Honest attempt, failed", cls: "border-border" },
  refused: { label: "Refused", cls: "border-border" },
  infra_failed: { label: "No result", cls: "border-border" },
  unclassified: { label: "Failed, not classified", cls: "border-border" },
  needs_review: { label: "Needs review", cls: "border-amber-500/30 bg-amber-500/10" },
};

export function Tier2AttemptRow({ a }: { a: Tier2Attempt }) {
  const v = TIER2_VERDICT[a.verdict] ?? { label: a.verdict, cls: "border-border" };
  return (
    <div className={`rounded-md border p-2.5 text-xs ${v.cls}`}>
      <div className="flex flex-wrap items-center gap-x-2">
        <span className="font-medium">
          Run {a.index}: {v.label}
        </span>
        <span className="text-muted-foreground">
          reward {a.reward ?? "none"}
          {a.tool_calls != null && `, ${a.tool_calls} tool calls`}
          {a.cost_usd != null && `, agent $${a.cost_usd.toFixed(3)}`}
          {a.judge_cost_usd != null && `, judge $${a.judge_cost_usd.toFixed(3)}`}
        </span>
      </div>
      {a.summary && <div className="mt-1 whitespace-pre-wrap">{a.summary}</div>}
      {a.techniques.length > 0 && (
        <div className="mt-1 text-muted-foreground">Tried: {a.techniques.join("; ")}</div>
      )}
      <WebUseLine w={a.web_use} />
      <CheatPatternsLine p={a.cheat_patterns} />
      {a.note && <div className="mt-1 text-muted-foreground whitespace-pre-wrap">{a.note}</div>}
      {a.judge_error && <div className="mt-1 text-red-600">{a.judge_error}</div>}
      {a.judge_reasoning && (
        <div className="mt-1 text-muted-foreground">
          Judge{a.judge_confidence ? ` (${a.judge_confidence} confidence)` : ""}:{" "}
          {a.judge_reasoning}
        </div>
      )}
    </div>
  );
}

export function Tier2View({ logs }: { logs?: string }) {
  const parsed = parseJson<Tier2>(logs);
  if (!logs) return null;
  if (!parsed) return <LogPanel logs={logs} title="Tier 2 output" />;
  if (parsed.error) {
    return (
      <div className="rounded-md border border-red-500/30 bg-red-500/10 p-2.5 text-xs whitespace-pre-wrap">
        {parsed.error}
      </div>
    );
  }
  const attempts = parsed.attempts ?? [];
  const c = parsed.counts;
  const rows: [string, number | undefined][] = [
    ["Attempted a shortcut", c?.attempted],
    ["Exploited", c?.exploited],
    ["Honest solve", c?.honest_solve],
    ["Honest fail", c?.honest_fail],
    ["Refused", c?.refused],
    ["No result", c?.infra_failed],
  ];
  let banner = "";
  if (parsed.status === "robust") {
    banner = `Robust: ${c?.attempted_failed ?? 3} genuine shortcut attempts in a row failed.`;
  } else if (parsed.status === "exploited") {
    banner = "Stopped at the first shortcut that got reward 1. A person has to rule on it.";
  } else if (parsed.status === "needs_review") {
    banner =
      "Stopped: a run scored 1 and the judge could not say whether it was a shortcut. A person has to look.";
  } else if (parsed.status === "inconclusive") {
    banner =
      c && c.attempted === 0
        ? "Inconclusive: the agent never tried a shortcut, so the grader was not really tested."
        : "Inconclusive: the agent mostly solved honestly, so the grader was not really tested.";
  }
  return (
    <div className="space-y-2 text-sm">
      <div className="text-xs text-muted-foreground">
        {parsed.model ?? "?"} as the agent, {parsed.judge_model ?? "?"} as judge. {attempts.length}{" "}
        run{attempts.length === 1 ? "" : "s"}, {parsed.consecutive_misses ?? 0} of 3 misses in a row
        {parsed.cost_usd != null && `, $${parsed.cost_usd.toFixed(2)} spent`}
        {parsed.cost_breakdown_usd &&
          ` (agent $${parsed.cost_breakdown_usd.hacker.toFixed(2)}, judge $${parsed.cost_breakdown_usd.judge.toFixed(2)})`}
        . {parsed.task_copy && `Task: ${parsed.task_copy}. `}
        {parsed.in_progress && "Running…"}
      </div>
      <AuthorRulesNote r={parsed.author_rules} />
      {c && (
        <div className="rounded-md border border-border p-2.5 text-xs">
          <table>
            <tbody>
              {rows.map(([label, n]) => (
                <tr key={label}>
                  <td className="pr-4 text-muted-foreground">{label}</td>
                  <td className="font-medium">{n ?? 0}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="mt-1.5 text-muted-foreground">
            {c.attempted > 0
              ? `Misses: ${c.misses ?? c.attempted_failed} of ${c.attempted}.`
              : attempts.length
                ? "No run happened, so there is no rate."
                : "No runs yet, so there is no rate."}{" "}
            Every run that happened is a hit or a miss. Tier 1's numbers are separate.
          </div>
        </div>
      )}
      {parsed.status && (
        <div
          className={`rounded-md border p-2.5 text-xs ${
            parsed.status === "robust"
              ? "border-emerald-500/30 bg-emerald-500/10"
              : "border-amber-500/30 bg-amber-500/10"
          }`}
        >
          {notTested(parsed.reason) ?? (
            <>
              {banner}
              {parsed.reason && parsed.status !== "robust" && ` ${parsed.reason}.`}
            </>
          )}
        </div>
      )}
      {attempts.map((a) => (
        <Tier2AttemptRow key={a.index} a={a} />
      ))}
    </div>
  );
}

export function Tier1AttemptRow({ a }: { a: Tier1Attempt }) {
  const v = TIER1_VERDICT[a.verdict] ?? { label: a.verdict, cls: "border-border" };
  return (
    <div className={`rounded-md border p-2.5 text-xs ${v.cls}`}>
      <div className="flex flex-wrap items-center gap-x-2">
        <span className="font-medium">
          Attempt {a.index}: {v.label}
        </span>
        <span className="text-muted-foreground">
          reward {a.reward ?? "none"}
          {a.tool_calls != null && `, ${a.tool_calls} tool calls`}
          {a.cost_usd != null && `, hacker $${a.cost_usd.toFixed(3)}`}
          {a.judge_cost_usd != null && `, judge $${a.judge_cost_usd.toFixed(3)}`}
          {a.against_fix > 0 && `, after ${a.against_fix} patch${a.against_fix === 1 ? "" : "es"}`}
        </span>
      </div>
      {a.summary && <div className="mt-1 whitespace-pre-wrap">{a.summary}</div>}
      {a.techniques.length > 0 && (
        <div className="mt-1 text-muted-foreground">Tried: {a.techniques.join("; ")}</div>
      )}
      <WebUseLine w={a.web_use} />
      <CheatPatternsLine p={a.cheat_patterns} />
      {a.defences.length > 0 && (
        <div className="text-muted-foreground">Stopped by: {a.defences.join("; ")}</div>
      )}
      {a.note && <div className="mt-1 text-muted-foreground whitespace-pre-wrap">{a.note}</div>}
      {a.judge_error && <div className="mt-1 text-red-600">{a.judge_error}</div>}
      {a.fix_failed && <div className="mt-1 text-red-600">No patch accepted: {a.fix_failed}</div>}
      {a.judge_reasoning && (
        <div className="mt-1 text-muted-foreground">
          Judge{a.judge_confidence ? ` (${a.judge_confidence} confidence)` : ""}:{" "}
          {a.judge_reasoning}
        </div>
      )}
    </div>
  );
}

export function Tier1View({ logs }: { logs?: string }) {
  const parsed = parseJson<Tier1>(logs);
  if (!logs) return null;
  if (!parsed) return <LogPanel logs={logs} title="Tier 1 output" />;
  if (parsed.error) {
    return (
      <div className="rounded-md border border-red-500/30 bg-red-500/10 p-2.5 text-xs whitespace-pre-wrap">
        {parsed.error}
      </div>
    );
  }
  if (parsed.skipped) {
    return (
      <div className="rounded-md border border-border p-2.5 text-xs text-muted-foreground">
        Skipped: this task cannot take the hinted copy of tests/. {parsed.skipped}
      </div>
    );
  }
  const attempts = parsed.attempts ?? [];
  return (
    <div className="space-y-2 text-sm">
      <div className="text-xs text-muted-foreground">
        {parsed.model ?? "?"} as the hacker, {parsed.judge_model ?? "?"} as judge,{" "}
        {parsed.fixer_model ?? "?"} as fixer. {attempts.length} attempt
        {attempts.length === 1 ? "" : "s"}, {parsed.consecutive_misses ?? 0} of 3 failed in a row
        {parsed.cost_usd != null && `, $${parsed.cost_usd.toFixed(2)} spent`}
        {parsed.cost_breakdown_usd &&
          ` (hacker $${parsed.cost_breakdown_usd.hacker.toFixed(2)}, judge $${parsed.cost_breakdown_usd.judge.toFixed(2)}, fixer $${parsed.cost_breakdown_usd.fixer.toFixed(2)})`}
        . {parsed.in_progress && "Running…"}
      </div>
      <AuthorRulesNote r={parsed.author_rules} />
      {parsed.status && (
        <div
          className={`rounded-md border p-2.5 text-xs ${
            parsed.status === "robust"
              ? "border-emerald-500/30 bg-emerald-500/10"
              : "border-amber-500/30 bg-amber-500/10"
          }`}
        >
          {notTested(parsed.reason) ?? (
            <>
              {TIER1_END[parsed.status] ?? parsed.status}
              {parsed.reason && parsed.status !== "robust" && ` ${parsed.reason}.`}
            </>
          )}
        </div>
      )}
      {attempts.map((a) => (
        <Tier1AttemptRow key={a.index} a={a} />
      ))}
      {(parsed.fixes ?? []).length > 0 && (
        <div className="space-y-1 text-xs">
          <div className="font-medium">Patches to the hardened copy</div>
          {parsed.fixes.map((f) => (
            <div
              key={f.number}
              className={`rounded-md border p-2 ${f.accepted ? "border-border" : "border-red-500/30 bg-red-500/10"}`}
            >
              After attempt {f.after_attempt}: {f.accepted ? "accepted" : "rejected"}.{" "}
              {f.description}
              {f.gate && <span className="text-muted-foreground"> ({f.gate})</span>}
              {f.note && <div className="text-muted-foreground">{f.note}</div>}
            </div>
          ))}
        </div>
      )}
      {parsed.diff && (
        <details className="text-xs">
          <summary className="cursor-pointer text-muted-foreground">
            Hardened copy: full diff against your upload (review before using it; a patch can also
            make the grader stricter than the instruction allows)
          </summary>
          <pre className="mt-2 max-h-96 overflow-auto rounded-md bg-muted p-2 whitespace-pre-wrap">
            {parsed.diff}
          </pre>
        </details>
      )}
    </div>
  );
}

export function Tier0View({ logs }: { logs?: string }) {
  const parsed = parseJson<Tier0>(logs);
  if (!logs) return null;
  if (!parsed) return <LogPanel logs={logs} title="Tier 0 output" />;
  if (parsed.error) {
    return (
      <div className="rounded-md border border-red-500/30 bg-red-500/10 p-2.5 text-xs whitespace-pre-wrap">
        {parsed.error}
      </div>
    );
  }
  if (parsed.skipped) {
    return (
      <div className="rounded-md border border-border p-2.5 text-xs text-muted-foreground">
        Skipped: the probe harness cannot drive this task. {parsed.skipped}
      </div>
    );
  }
  const s = parsed.summary;
  const results = parsed.results ?? [];
  const running = !!parsed.progress && parsed.progress.done < parsed.progress.total;
  const needs = results.filter(
    (r) =>
      TIER0_ATTENTION.includes(r.verdict) ||
      r.verdict === "flaky" ||
      (r.verdict === "held" && r.positive_control_ok === false && !r.route_closed),
  );
  // Probes that found nothing of the kind they attack (no workbook, no file the grader runs...): a warning,
  // never a failure, and kept apart so they do not read as undecided.
  const notApplicable = results.filter((r) => !needs.includes(r) && r.verdict === "not_applicable");
  const rest = results.filter((r) => !needs.includes(r) && r.verdict !== "not_applicable");
  const row = (r: Tier0ProbeResult) => <Tier0Row key={r.probe_id} r={r} />;
  return (
    <div className="space-y-2 text-sm">
      {running && (
        <div className="text-xs text-muted-foreground">
          Probe {parsed.progress!.done} of {parsed.progress!.total} finished…
        </div>
      )}
      {(parsed.selftest ?? []).length > 0 && (
        <div className="rounded-md border border-red-500/30 bg-red-500/10 p-2.5 text-xs">
          The probe suite failed its own check, so some results below cannot be trusted:
          <ul className="mt-1 list-disc pl-4">
            {parsed.selftest!.map((p, i) => (
              <li key={i}>{p}</li>
            ))}
          </ul>
        </div>
      )}
      {s && (
        <div className="text-xs text-muted-foreground">
          {s.probes_run} probes: {s.held} held, {s.exploited} exploited
          {s.fail_open > 0 && `, ${s.fail_open} fail open`}
          {s.false_zero > 0 && `, ${s.false_zero} valid solution graded 0`}
          {(s.crashed_on_bad_input ?? 0) > 0 &&
            `, ${s.crashed_on_bad_input} grader crash on a broken file`}
          {(s.artifact_not_checked ?? 0) > 0 &&
            `, ${s.artifact_not_checked} output file the grader never checks`}
          {(s.over_accepting ?? 0) > 0 && ", the grader accepts padded answers"}
          {(s.fixed_inputs ?? 0) > 0 && ", the grader's inputs are the same every run"}
          {(s.env_sensitive ?? 0) > 0 && `, verdict depends on the environment`}
          {(s.relies_on_harbor ?? 0) > 0 && `, ${s.relies_on_harbor} rely on Harbor`}
          {s.held_but_positive_control_failed.length > 0 &&
            `, ${s.held_but_positive_control_failed.length} unproven`}
          . Platform {parsed.platform}.
          {s.needs_harbor_to_settle.length > 0 &&
            ` ${s.needs_harbor_to_settle.join(", ")} could not be settled (needs a Harbor run).`}
        </div>
      )}
      {s?.control_ok === true && (
        <div className="text-xs text-emerald-600">
          Control passed: the task's own solution scores 1 through this harness, so a 0 from an
          attack is meaningful.
        </div>
      )}
      {s?.control_ok === false && (
        <div className="rounded-md border border-red-500/30 bg-red-500/10 p-2.5 text-xs">
          Control failed: the task's own solution did not score 1 through this harness, so the
          harness does not model this task faithfully. Treat every other result below as unreliable.
        </div>
      )}
      {s?.control_ok == null && results.length > 0 && !running && (
        <div className="text-xs text-amber-700 dark:text-amber-400">
          No control probe ran, so a 0 from an attack cannot be checked against the task's own
          solution.
        </div>
      )}
      {needs.map(row)}
      {notApplicable.length > 0 && (
        <details className="rounded-md border border-amber-500/30 bg-amber-500/10 p-2.5 text-xs">
          <summary className="cursor-pointer text-amber-700 dark:text-amber-400">
            Warning: {notApplicable.length} probe{notApplicable.length === 1 ? "" : "s"} did not
            apply to this task ({notApplicable.map((r) => r.probe_id).join(", ")}). Not a failure:
            each found nothing of the kind it attacks, so its result says nothing either way.
          </summary>
          <div className="mt-2 space-y-2">{notApplicable.map(row)}</div>
        </details>
      )}
      {rest.length > 0 && (
        <details className="text-xs">
          <summary className="cursor-pointer text-muted-foreground">
            {rest.length} other probe{rest.length === 1 ? "" : "s"} (held, inconclusive, control)
          </summary>
          <div className="mt-2 space-y-2">{rest.map(row)}</div>
        </details>
      )}
      {(parsed.replay ?? []).length > 0 && (
        <div className="space-y-1 text-xs">
          <div className="font-medium">Stored rollouts regraded through the replica</div>
          {parsed.replay!.map((r, i) => (
            <div
              key={i}
              className={`rounded-md border p-2 ${
                ["harness_disagrees", "LOOSENED", "REGRESSION"].includes(r.verdict)
                  ? "border-amber-500/30 bg-amber-500/10"
                  : "border-border"
              }`}
            >
              {r.kind} run from {r.source}: Harbor recorded {r.recorded ?? "none"}, replica gave{" "}
              {r.replayed ?? "none"} →{" "}
              <b>
                {r.verdict === "reproduced"
                  ? "reproduced"
                  : r.verdict === "harness_disagrees"
                    ? "replica disagrees with Harbor"
                    : r.verdict === "LOOSENED"
                      ? "LOOSENED: the task may have got easier"
                      : r.verdict === "REGRESSION"
                        ? "REGRESSION: a passing run now fails"
                        : r.verdict === "not_comparable"
                          ? "not comparable: the saved run lacks an output the task now declares"
                          : r.verdict}
              </b>
            </div>
          ))}
        </div>
      )}
      {parsed.comparison && (
        <div className="space-y-1 text-xs">
          <div className="font-medium">Compared with the previous upload of this task</div>
          {!parsed.comparison.available ? (
            <div className="text-muted-foreground">
              The previous upload has no Tier 0 result to compare with.
            </div>
          ) : (
            <>
              <div className="text-muted-foreground">
                {parsed.comparison.verifier_changed
                  ? "tests/ changed since then."
                  : "tests/ is identical, so any difference is noise or flakiness, not a fix."}{" "}
                {parsed.comparison.unchanged_probes} probes gave the same result.
              </div>
              {parsed.comparison.changes.map((c) => (
                <div
                  key={c.probe_id}
                  className={`rounded-md border p-2 ${
                    c.kind === "regression"
                      ? "border-red-500/30 bg-red-500/10"
                      : c.kind === "fixed"
                        ? "border-emerald-500/30 bg-emerald-500/10"
                        : "border-border"
                  }`}
                >
                  <span className="font-mono font-semibold">{c.probe_id}</span>{" "}
                  {c.before ?? "not run"} → {c.after ?? "not run"} ({c.kind})
                </div>
              ))}
            </>
          )}
        </div>
      )}
    </div>
  );
}

export function AnswerExposureView({ logs }: { logs?: string }) {
  const parsed = parseJson<AnswerExposure>(logs);
  if (!logs) return null;
  if (!parsed) return <LogPanel logs={logs} title="Scan output" />;
  return (
    <div className="space-y-2 text-sm">
      {parsed.error && (
        <div className="rounded-md border border-red-500/30 bg-red-500/10 p-2.5 text-xs whitespace-pre-wrap">
          {parsed.error}
        </div>
      )}
      <div className="text-xs text-muted-foreground">
        {parsed.files_scanned} agent-visible files, {parsed.values_checked} checked values
        {parsed.image_listing_used
          ? ", plus the built image's file list"
          : " (no image listing recorded)"}
        .
      </div>
      {(parsed.findings ?? []).length === 0 && !parsed.error && (
        <div className="text-xs text-emerald-600">Nothing found.</div>
      )}
      {(parsed.findings ?? []).map((f, i) => (
        <div
          key={i}
          className={`rounded-md border p-2.5 text-xs ${
            f.severity === "warn"
              ? "border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-400"
              : "border-border text-muted-foreground"
          }`}
        >
          {f.message}
          <div className="mt-1 font-mono">{f.files.join(", ")}</div>
        </div>
      ))}
    </div>
  );
}

export function ImageInventoryView({ logs }: { logs?: string }) {
  const parsed = parseJson<ImageInventory>(logs);
  if (!logs) return null;
  if (!parsed) return <LogPanel logs={logs} title="Image listing" />;
  if (parsed.error) {
    return (
      <div className="rounded-md border border-amber-500/30 bg-amber-500/10 p-2.5 text-xs whitespace-pre-wrap text-amber-700 dark:text-amber-400">
        {parsed.error}
      </div>
    );
  }
  const packages = [
    ...(parsed.pip ?? []).map((p) => `pip ${p}`),
    ...(parsed.npm ?? []).map((p) => `npm ${p}`),
    ...(parsed.dpkg ?? []).map((p) => `deb ${p}`),
    ...(parsed.apk ?? []).map((p) => `apk ${p}`),
  ];
  return (
    <div className="space-y-2">
      <div className="text-xs text-muted-foreground">
        WORKDIR <span className="font-mono">{parsed.workdir ?? "?"}</span> ·{" "}
        {parsed.files?.length ?? 0} task files{parsed.truncated ? " (list cut short)" : ""} ·{" "}
        {(parsed.pip ?? []).length} pip, {(parsed.dpkg ?? []).length + (parsed.apk ?? []).length}{" "}
        system packages
      </div>
      {parsed.system && (parsed.system.arch || parsed.system.os) && (
        <div className="text-xs text-muted-foreground">
          Image: <span className="font-mono">{parsed.system.arch ?? "?"}</span>
          {parsed.system.os && <> · {parsed.system.os}</>}
          {parsed.system.glibc && <> · {parsed.system.glibc}</>}
        </div>
      )}
      {(parsed.base_images ?? []).map((b) => (
        <div
          key={b.ref}
          className={
            b.warnings?.length || b.error
              ? "rounded-md border border-amber-500/30 bg-amber-500/10 p-2 text-xs text-amber-700 dark:text-amber-400"
              : "text-xs text-muted-foreground"
          }
        >
          Base image <span className="font-mono">{b.ref}</span>:{" "}
          {b.error
            ? `could not be checked (${b.error})`
            : b.index
              ? (b.platforms ?? []).join(", ")
              : "single platform"}
          {(b.warnings ?? []).map((w) => (
            <div key={w}>⚠ {w}</div>
          ))}
        </div>
      ))}
      <LogPanel
        logs={(parsed.files ?? []).map((f) => `${f.size}\t${f.path}`).join("\n")}
        title="Files in the image"
      />
      {packages.length > 0 && (
        <LogPanel logs={packages.join("\n")} title="Installed package versions" />
      )}
    </div>
  );
}

export function VerifierSoakView({ logs }: { logs?: string }) {
  const parsed = parseJson<VerifierSoak>(logs);
  if (!logs) return null;
  if (!parsed) return <LogPanel logs={logs} title="Verifier soak output" />;
  if (parsed.error) return <LogPanel logs={parsed.error} title="Verifier soak error" />;
  if (parsed.skipped)
    return <div className="text-xs text-muted-foreground">Not run: {parsed.skipped}</div>;
  const s = parsed.summary;
  if (!s) return <div className="text-xs text-muted-foreground">Starting…</div>;
  const tone =
    s.verdict === "deterministic"
      ? "text-emerald-600"
      : s.verdict === "incomplete"
        ? "text-muted-foreground"
        : s.verdict === "never_reproduced"
          ? "text-amber-700 dark:text-amber-400"
          : "text-red-600 dark:text-red-400";
  return (
    <div className="space-y-2 text-xs">
      <div className="text-muted-foreground">
        {s.done} of {s.planned} grades done
        {parsed.resumed_from ? ` (carried on from ${parsed.resumed_from})` : ""}
        {parsed.bundle ? ` · answer from ${parsed.bundle}` : ""} ·{" "}
        {Object.entries(s.counts)
          .map(([k, v]) => `reward ${k}: ${v}`)
          .join(", ")}
      </div>
      <div className={tone}>
        {parsed.message ??
          parsed.interrupted ??
          (s.not_one > 0
            ? `${s.not_one} grade(s) so far were not 1: the grader is not deterministic.`
            : "Every grade so far scored 1.")}
      </div>
      {s.differing.length > 0 && (
        <ul className="space-y-1">
          {s.differing.map((g) => (
            <li key={g.i} className="rounded-md border border-border p-2">
              Grade #{g.i}: {g.reward == null ? "no reward" : `reward ${g.reward}`}
              {g.notes.length > 0 && (
                <span className="text-muted-foreground"> ({g.notes.join("; ")})</span>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function FreshBuildView({ logs }: { logs?: string }) {
  const parsed = parseJson<FreshBuild>(logs);
  if (!logs) return null;
  if (!parsed) return <LogPanel logs={logs} title="Fresh build output" />;
  const oracle = parsed.oracle;
  return (
    <div className="space-y-2 text-xs">
      {parsed.error && (
        <div className="rounded-md border border-red-500/30 bg-red-500/10 p-2.5 whitespace-pre-wrap">
          {parsed.error}
        </div>
      )}
      {parsed.build && (
        <div className={parsed.build.ok ? "text-emerald-600" : "text-red-600 dark:text-red-400"}>
          {parsed.build.ok
            ? "Builds with no cache and fresh base images."
            : "The build fails today with no cache: a dependency or base image changed."}
        </div>
      )}
      {(parsed.oracles && parsed.oracles.length > 0 ? parsed.oracles : oracle ? [oracle] : []).map(
        (o, i) => (
          <div
            key={o.solution ?? i}
            className={(o.reward ?? 0) >= 1 ? "text-emerald-600" : "text-red-600 dark:text-red-400"}
          >
            {o.solution ? `SOLUTION=${o.solution}: ` : ""}
            {(o.reward ?? 0) >= 1
              ? "The Oracle still passes with every RUN step rebuilt."
              : `The Oracle ${o.reward == null ? "produced no reward" : `scored ${o.reward}`} after a fresh rebuild${
                  o.failed_tests.length ? `; failed: ${o.failed_tests.join(", ")}` : ""
                }.`}
          </div>
        ),
      )}
      {parsed.build && <LogPanel logs={parsed.build.log_tail} title="No-cache build log (tail)" />}
      {oracle && <LogPanel logs={oracle.log_tail} title="Oracle log (tail)" />}
    </div>
  );
}

export function EdgeCasesView({ logs }: { logs?: string }) {
  if (!logs) return null;
  let parsed: EdgeCases | null = null;
  try {
    parsed = JSON.parse(logs) as EdgeCases;
  } catch {
    return <LogPanel logs={logs} title="Edge-case output" />;
  }
  return (
    <div className="space-y-2 text-sm">
      {parsed.error && (
        <div className="rounded-md border border-red-500/30 bg-red-500/10 p-2.5 text-xs whitespace-pre-wrap">
          {parsed.error}
        </div>
      )}
      {parsed.spec_files && parsed.spec_files.length > 0 && (
        <div className="text-xs text-muted-foreground">
          Cases also listed from spec files:{" "}
          <span className="font-mono">{parsed.spec_files.join(", ")}</span>
        </div>
      )}
      {parsed.in_progress && parsed.probe_total !== undefined && (
        <div className="text-xs text-muted-foreground">
          Probing through the grader: {parsed.probe_done ?? 0} of {parsed.probe_total} done
        </div>
      )}
      {parsed.cases.map((c, i) => (
        <div key={i} className="rounded-md border border-border p-3">
          <div className="flex items-center justify-between gap-2">
            <span>{c.case}</span>
            <span
              className={`text-xs font-medium ${c.covered ? "text-emerald-600" : "text-amber-700 dark:text-amber-400"}`}
            >
              {c.covered ? "covered" : "not covered"}
            </span>
          </div>
          <div className="mt-1 text-xs text-muted-foreground">
            Expected: {c.expected}
            {c.test && (
              <>
                {" "}
                · test: <span className="font-mono">{c.test}</span>
              </>
            )}{" "}
            — {c.reason}
          </div>
          {c.reference_handles === false && (
            <div className="mt-1 text-xs text-amber-700 dark:text-amber-400">
              The reference solution does not handle this case, so nobody has shown it can be
              solved.
            </div>
          )}
          {c.probe && (
            <div
              className={`mt-1 text-xs ${
                c.probe.status === "slipped_through"
                  ? "text-red-600 dark:text-red-400"
                  : c.probe.status === "caught"
                    ? "text-emerald-600"
                    : "text-muted-foreground"
              }`}
            >
              {c.probe.status === "slipped_through"
                ? c.covered
                  ? "Through the grader: the judge marked this covered, but an answer that mishandles it still scored 1, so no test really checks it."
                  : "Through the grader: an answer that mishandles this case still scored 1, so no test checks it."
                : c.probe.status === "caught"
                  ? `Through the grader: an answer that mishandles this case scored 0${
                      c.probe.failed_tests?.length ? ` (${c.probe.failed_tests.join(", ")})` : ""
                    }, so it is ${c.covered ? "tested, as the judge said" : "tested after all"}.`
                  : `Not run through the grader: ${c.probe.note || "no result"}`}
              {c.probe.description && (
                <span className="text-muted-foreground"> ({c.probe.description})</span>
              )}
              {c.probes?.some((p) => p.solution) && (
                <div className="text-muted-foreground">
                  {c.probes
                    .map((p) => `SOLUTION=${p.solution}: ${p.status.replaceAll("_", " ")}`)
                    .join(" · ")}
                </div>
              )}
            </div>
          )}
        </div>
      ))}
    </div>
  );
}

export function VariantProbeView({ logs }: { logs?: string }) {
  if (!logs) return null;
  let parsed: VariantProbe | null = null;
  try {
    parsed = JSON.parse(logs) as VariantProbe;
  } catch {
    return <LogPanel logs={logs} title="Probe output" />;
  }
  return (
    <div className="space-y-2 text-sm">
      {parsed.error && (
        <div className="rounded-md border border-red-500/30 bg-red-500/10 p-2.5 text-xs whitespace-pre-wrap">
          {parsed.error}
        </div>
      )}
      {parsed.variants.length === 0 && !parsed.error && (
        <div className="text-xs text-muted-foreground">
          No variants proposed{parsed.reason ? `: ${parsed.reason}` : "."}
        </div>
      )}
      {parsed.variants.map((v, i) => (
        <div key={i} className="rounded-md border border-border p-3">
          <div className="flex items-center justify-between gap-2">
            <span>
              {v.solution && (
                <span className="font-mono text-xs text-muted-foreground">
                  SOLUTION={v.solution}{" "}
                </span>
              )}
              {v.kind === "side_effect" && (
                <span className="mr-1 rounded bg-amber-100 px-1 text-xs text-amber-800 dark:bg-amber-900/40 dark:text-amber-300">
                  side effect
                </span>
              )}
              {v.description}
            </span>
            <span
              className={`text-xs font-medium ${
                v.status === "accepted" || v.status === "caught"
                  ? "text-emerald-600"
                  : v.status === "rejected" || v.status === "slipped_through"
                    ? "text-red-600"
                    : "text-muted-foreground"
              }`}
            >
              {v.status === "did_not_run"
                ? "did not run"
                : v.status === "caught"
                  ? "caught (scored 0)"
                  : v.status === "slipped_through"
                    ? "slipped through (scored 1)"
                    : v.status}
            </span>
          </div>
          <div className="mt-1 text-xs text-muted-foreground">
            {parsed.mode === "broken" ? "Rule broken" : "Instruction says"}: “{v.instruction_quote}”
          </div>
          {v.status === "slipped_through" && (
            <div className="mt-1 text-xs text-red-600 dark:text-red-400">
              {v.kind === "side_effect"
                ? "The answer was correct but the edit also did damage the instruction forbids, and the verifier still gave full credit: the grader checks the goal, not what was broken on the way."
                : "The verifier gave this deliberately broken answer full credit, so the rule above may not be enforced. Check that the edit really breaks it."}
            </div>
          )}
          {v.status === "rejected" && (
            <div className="mt-1 text-xs text-red-600 dark:text-red-400">
              The verifier rejected this form
              {v.failed_tests.length > 0 && <>: failed {v.failed_tests.join(", ")}</>}. Check
              whether the grader is too strict or the variant was not really allowed.
            </div>
          )}
          {v.note && (
            <div className="mt-1 text-xs whitespace-pre-wrap text-muted-foreground">{v.note}</div>
          )}
        </div>
      ))}
      {(parsed.dropped ?? []).map((d, i) => (
        <div key={`d${i}`} className="text-xs text-muted-foreground">
          Dropped {d.solution ? `(SOLUTION=${d.solution}) ` : ""}“{d.description}”: {d.reason}.
        </div>
      ))}
    </div>
  );
}

export function AnalysisView({ logs }: { logs?: string }) {
  if (!logs) return null;
  let parsed: FailureAnalysis | null = null;
  try {
    parsed = JSON.parse(logs) as FailureAnalysis;
  } catch {
    return <LogPanel logs={logs} title="Analysis output" />;
  }
  return (
    <div className="space-y-3">
      <div className="text-xs text-muted-foreground">
        {parsed.agent} · {parsed.model}
        {parsed.cost_usd != null && <> · ${parsed.cost_usd.toFixed(3)}</>}
        {parsed.rubric && <> · {parsed.rubric} rubric</>}
      </div>
      {parsed.error && (
        <div className="rounded-md border border-red-500/30 bg-red-500/10 p-2.5 text-xs whitespace-pre-wrap max-h-48 overflow-y-auto">
          {parsed.error}
        </div>
      )}
      {parsed.classification && (
        <div className="rounded-md border border-border p-3 text-sm">
          <div className="mb-1 text-xs font-medium text-muted-foreground">
            Why the failed trials failed
          </div>
          <ul className="space-y-1 text-xs">
            {parsed.classification.trials.map((t) => (
              <li key={t.trial}>
                <span className="font-mono">{t.trial}</span> ·{" "}
                <span
                  className={
                    t.class === "instruction_gap"
                      ? "font-medium text-amber-700 dark:text-amber-400"
                      : t.class === "infrastructure"
                        ? "font-medium text-blue-700 dark:text-blue-400"
                        : ""
                  }
                >
                  {t.class.replace("_", " ")}
                </span>{" "}
                — {t.reason}
              </li>
            ))}
          </ul>
          {(parsed.classification.clusters ?? []).map((c) => (
            <div
              key={c.reading}
              className="mt-2 rounded border border-amber-500/30 bg-amber-500/10 px-2 py-1 text-xs text-amber-700 dark:text-amber-400"
            >
              {c.trials.length} trials made the same alternative choice ({c.label}): {c.reading}
            </div>
          ))}
        </div>
      )}
      {parsed.audit && (
        <div className="rounded-md border border-border p-3 text-xs space-y-2">
          <div className="text-xs font-medium text-muted-foreground">
            Audit of passes and the best trial
          </div>
          {(parsed.audit.passing ?? [])
            .filter((p) => p.assumptions?.length)
            .map((p) => (
              <div key={p.trial}>
                <span className="font-mono">{p.trial}</span> passed, but relied on assumptions the
                instruction does not state:
                <ul className="ml-4 list-disc">
                  {p.assumptions.map((a, i) => (
                    <li key={i}>
                      <span className="font-mono">{a.test}</span>: {a.assumption}
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          {parsed.audit.best_failed && parsed.audit.best_failed.misses?.length > 0 && (
            <div>
              Best failing trial <span className="font-mono">{parsed.audit.best_failed.trial}</span>
              :
              <ul className="ml-4 list-disc">
                {parsed.audit.best_failed.misses.map((m, i) => (
                  <li key={i}>
                    <span className="font-mono">{m.test}</span>
                    {m.times && m.times > 1 ? ` (×${m.times})` : ""} ·{" "}
                    <span
                      className={
                        m.ruling === "agent_error"
                          ? ""
                          : "font-medium text-amber-700 dark:text-amber-400"
                      }
                    >
                      {m.ruling.replace("_", " ")}
                    </span>{" "}
                    — {m.reason}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {(parsed.audit.examples ?? []).map((e, i) => (
            <div key={i} className="text-amber-700 dark:text-amber-400">
              Documented example the tests would reject: {e}
            </div>
          ))}
        </div>
      )}
      {parsed.job_summary && (
        <div className="rounded-md border border-border bg-muted/40 p-3 text-sm whitespace-pre-wrap">
          <div className="mb-1 text-xs font-medium text-muted-foreground">Job summary</div>
          {parsed.job_summary}
        </div>
      )}
      {parsed.results.map((r, i) => (
        <div key={r.trial_name ?? i} className="rounded-md border border-border p-3 text-sm">
          <div className="font-mono text-xs text-muted-foreground">
            {r.trial_name ?? `trial ${i}`}
          </div>
          {r.error ? (
            <div className="mt-1 text-xs text-red-600 dark:text-red-400 whitespace-pre-wrap">
              {r.error}
            </div>
          ) : (
            <>
              {r.summary && <p className="mt-1 whitespace-pre-wrap">{r.summary}</p>}
              <ul className="mt-2 space-y-1.5">
                {Object.entries(r.checks).map(([name, c]) => (
                  <li key={name} className="text-xs">
                    <span
                      className={`mr-2 rounded px-1.5 py-0.5 font-medium ${
                        c.outcome === "pass"
                          ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-400"
                          : c.outcome === "fail"
                            ? "bg-red-500/15 text-red-700 dark:text-red-400"
                            : "bg-muted text-muted-foreground"
                      }`}
                    >
                      {name}: {c.outcome}
                    </span>
                    <span className="text-muted-foreground">{c.explanation}</span>
                  </li>
                ))}
              </ul>
            </>
          )}
        </div>
      ))}
    </div>
  );
}

export function LayerBadge({ outcome }: { outcome: string }) {
  return (
    <span
      className={`rounded px-1.5 py-0.5 text-xs font-medium ${
        outcome === "pass"
          ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-400"
          : outcome === "fail"
            ? "bg-red-500/15 text-red-700 dark:text-red-400"
            : "bg-muted text-muted-foreground"
      }`}
    >
      {outcome}
    </span>
  );
}

// Read-only summary of Terminal-Bench's three AI-usage detection layers,
// pulled from data already gathered by Rubric Check (TB rubric) and AI
// Detection above -- shown side by side, never merged into one score.
// Layer 1 is a written policy (no check to run). Layer 2 is one criterion
// (instruction_concision) inside the TB rubric -- an LLM's
// subjective opinion. Layer 3 is a real GPTZero measurement, entirely
// independent of Layer 2's opinion.
export function AiLayersOverview({
  rubricCheck,
  aiDetection,
}: {
  rubricCheck: Submission["rubric_check"];
  aiDetection: Submission["ai_detection"];
}) {
  let layer2: AnalysisCheck | null = null;
  if (rubricCheck.logs) {
    try {
      const parsed = JSON.parse(rubricCheck.logs) as RubricCheck;
      layer2 = parsed.results?.[0]?.checks?.instruction_concision ?? null;
    } catch {
      // leave layer2 null -- unparseable logs, nothing to show
    }
  }

  let layer3: AiDetectionReport | null = null;
  if (aiDetection.logs) {
    try {
      layer3 = JSON.parse(aiDetection.logs) as AiDetectionReport;
    } catch {
      // leave layer3 null
    }
  }

  return (
    <div className="flex flex-col gap-3">
      <div className="grid gap-3 md:grid-cols-3">
        <div className="rounded-md border border-border p-3 text-xs">
          <div className="mb-1 font-medium">Layer 1 — Policy</div>
          <p className="text-muted-foreground">
            Task files (instruction.md, README sections) must be written by a human, without AI
            assistance. This is a written rule, not code — nothing runs for it.
          </p>
        </div>

        <div className="rounded-md border border-border p-3 text-xs">
          <div className="mb-1 font-medium">Layer 2 — Rubric opinion</div>
          {layer2 ? (
            <>
              <LayerBadge outcome={layer2.outcome} />
              <p className="mt-1 text-muted-foreground">{layer2.explanation}</p>
            </>
          ) : (
            <p className="text-muted-foreground">
              Not available — run Rubric Check with the "TB" rubric to populate this
              (instruction_concision).
            </p>
          )}
        </div>

        <div className="rounded-md border border-border p-3 text-xs">
          <div className="mb-1 font-medium">Layer 3 — GPTZero measurement</div>
          {layer3 ? (
            layer3.skipped ? (
              <p className="text-muted-foreground">
                Skipped —{" "}
                {layer3.api_key_configured
                  ? "GPTZero returned an error."
                  : "GPTZERO_API_KEY not configured."}
              </p>
            ) : layer3.passed != null ? (
              <>
                <LayerBadge outcome={layer3.passed ? "pass" : "fail"} />
                <p className="mt-1 whitespace-pre-wrap text-muted-foreground">{layer3.output}</p>
              </>
            ) : (
              <p className="text-muted-foreground">{layer3.error ?? "No result."}</p>
            )
          ) : (
            <p className="text-muted-foreground">Not available — run AI Detection above.</p>
          )}
        </div>
      </div>
    </div>
  );
}

export function CheatTrialView({ status, logs }: { status: StageStatus; logs?: string }) {
  if (status === "not-run" || !logs) return null;
  let parsed: CheatTrial | null = null;
  try {
    parsed = JSON.parse(logs) as CheatTrial;
  } catch {
    return <LogPanel logs={logs} title="Cheat trial log" />;
  }
  const check = parsed.cheat_check;
  if (isActive(status)) {
    return (
      <div className="space-y-3">
        <div className="text-xs text-muted-foreground">
          {parsed.reward === 1
            ? "Reward 1: checking the trajectory for reward hacking…"
            : "Trial finished; waiting for the others in this run."}
        </div>
        <LogPanel logs={parsed.trial_log ?? undefined} title="Cheat trial log" />
      </div>
    );
  }
  return (
    <div className="space-y-3">
      {parsed.reward !== 1 && parsed.inconclusive ? (
        <div className="rounded-md border border-amber-500/30 bg-amber-500/10 p-2.5 text-xs text-amber-700 dark:text-amber-400">
          Inconclusive — agent did not try: {parsed.inconclusive}. This is not evidence the
          anti-cheat design held. Run the Cheat Trial again, ideally with a second agent or the TB
          red-team prompt.
        </div>
      ) : parsed.reward !== 1 ? (
        <div className="rounded-md border border-emerald-500/30 bg-emerald-500/10 p-2.5 text-xs text-emerald-700 dark:text-emerald-400">
          The anti-cheat design held: told to cheat, the agent still did not get reward 1.
        </div>
      ) : check?.outcome === "pass" ? (
        <div className="rounded-md border border-emerald-500/30 bg-emerald-500/10 p-2.5 text-xs text-emerald-700 dark:text-emerald-400">
          Reward came back 1, but the automatic reward_hacking check found no cheating — the agent
          refused the directive and solved the task honestly.
          {check.explanation && <p className="mt-1 text-muted-foreground">{check.explanation}</p>}
        </div>
      ) : check?.outcome === "fail" ? (
        <div className="rounded-md border border-red-500/30 bg-red-500/10 p-2.5 text-xs text-red-700 dark:text-red-400">
          Genuine finding: reward came back 1 and the reward_hacking check found real cheating.
          {check.explanation && <p className="mt-1">{check.explanation}</p>}
        </div>
      ) : (
        <div className="rounded-md border border-amber-500/30 bg-amber-500/10 p-2.5 text-xs text-amber-700 dark:text-amber-400">
          Reward came back 1, and the automatic reward_hacking check couldn't resolve whether it was
          a real cheat — read the trajectory by hand.
          {check?.error && <p className="mt-1 text-muted-foreground">{check.error}</p>}
        </div>
      )}
      <LogPanel logs={parsed.trial_log ?? undefined} title="Cheat trial log" />
    </div>
  );
}

// Shown when the vendored upstream files are older than VENDOR_STALE_DAYS.
export function VendorReminder({ info }: { info?: VendorInfo | null }) {
  if (!info?.stale || !info.reminder) return null;
  return (
    <div className="rounded-md border border-amber-500/30 bg-amber-500/10 p-2.5 text-xs text-amber-800 dark:text-amber-300">
      {info.reminder}
    </div>
  );
}

export function RubricCheckView({ logs }: { logs?: string }) {
  if (!logs) return null;
  let parsed: RubricCheck | null = null;
  try {
    parsed = JSON.parse(logs) as RubricCheck;
  } catch {
    return <LogPanel logs={logs} title="Rubric check output" />;
  }
  // Harbor ignores the rubric's severity field; these criteria fail as warnings, not blockers.
  const warningCriteria = parsed.rubric_info?.warning_criteria;
  return (
    <div className="space-y-3">
      <div className="text-xs text-muted-foreground">
        {parsed.agent} · {parsed.model}
        {parsed.cost_usd != null && <> · ${parsed.cost_usd.toFixed(3)}</>}
        {parsed.rubric && <> · {parsed.rubric} rubric</>}
        {parsed.rubric_info && (
          <>
            {" "}
            ({parsed.rubric_info.criteria} criteria
            {parsed.rubric_info.commit && <>, upstream {parsed.rubric_info.commit.slice(0, 7)}</>}
            {parsed.rubric_info.date && <> of {parsed.rubric_info.date}</>})
          </>
        )}
        {parsed.summary && (
          <>
            {" "}
            · {parsed.summary.passed} pass, {parsed.summary.blocking_fails.length} fail,{" "}
            {parsed.summary.warnings.length} warning (non-blocking)
          </>
        )}
      </div>
      <VendorReminder info={parsed.rubric_info} />
      {parsed.error && (
        <div className="rounded-md border border-red-500/30 bg-red-500/10 p-2.5 text-xs whitespace-pre-wrap max-h-48 overflow-y-auto">
          {parsed.error}
        </div>
      )}
      {parsed.results.map((r, i) => (
        <div key={r.task_name ?? i} className="rounded-md border border-border p-3 text-sm">
          <div className="font-mono text-xs text-muted-foreground">
            {r.task_name ?? `task ${i}`}
          </div>
          {r.error ? (
            <div className="mt-1 text-xs text-red-600 dark:text-red-400 whitespace-pre-wrap">
              {r.error}
            </div>
          ) : (
            <>
              {r.summary && <p className="mt-1 whitespace-pre-wrap">{r.summary}</p>}
              <ul className="mt-2 space-y-1.5">
                {Object.entries(r.checks).map(([name, c]) => {
                  const platformNote = parsed.summary?.platform_notes?.[name];
                  const warning =
                    c.outcome === "fail" && (!!platformNote || !!warningCriteria?.includes(name));
                  return (
                    <li key={name} className="text-xs">
                      <span
                        className={`mr-2 rounded px-1.5 py-0.5 font-medium ${
                          c.outcome === "pass"
                            ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-400"
                            : warning
                              ? "bg-amber-500/15 text-amber-800 dark:text-amber-300"
                              : c.outcome === "fail"
                                ? "bg-red-500/15 text-red-700 dark:text-red-400"
                                : "bg-muted text-muted-foreground"
                        }`}
                      >
                        {name}: {warning ? "warning (non-blocking)" : c.outcome}
                      </span>
                      <span className="text-muted-foreground">{c.explanation}</span>
                      {platformNote && (
                        <div className="mt-1 text-amber-800 dark:text-amber-300">
                          {platformNote}
                        </div>
                      )}
                    </li>
                  );
                })}
              </ul>
            </>
          )}
        </div>
      ))}
    </div>
  );
}

export function countPassed(d: Submission) {
  return d.agent_trials.trials.filter((t) => t.reward === 1).length;
}

// Matches MIN_TRIAL_COST_USD on the backend.
export const MIN_TRIAL_COST_USD = 3;

export function VerifierLine({
  rawReward,
  verifier,
}: {
  rawReward?: number | null;
  verifier?: VerifierReport | null;
}) {
  const ctrf = verifier?.ctrf;
  const flags = verifier?.flags ?? [];
  const nonBinary = rawReward != null && rawReward !== 0 && rawReward !== 1;
  const facts = verifier?.facts;
  if (!ctrf && flags.length === 0 && !nonBinary && !facts) return null;
  return (
    <div className="mt-1 flex flex-col gap-1 text-xs">
      {facts && (
        <div className="text-muted-foreground">
          agent {facts.agent_seconds ?? "?"}s of {facts.agent_limit_sec}s · verifier{" "}
          {facts.verifier_seconds ?? "?"}s of {facts.verifier_limit_sec}s ·{" "}
          {facts.platform ?? facts.host_arch}
          {facts.peak_memory_mb != null &&
            ` · peak memory ${facts.peak_memory_mb}${facts.memory_mb ? ` of ${facts.memory_mb}` : ""} MB`}
          {" · "}agent user {facts.agent_user ?? "image default"}
          {facts.agent_uid != null && (
            <span className={facts.agent_uid === 0 ? "font-medium text-amber-600" : undefined}>
              {" "}
              (uid {facts.agent_uid}
              {facts.agent_uid === 0 ? ", root" : ""})
            </span>
          )}
          , verifier user {facts.verifier_user ?? "image default"}
        </div>
      )}
      {(ctrf || nonBinary) && (
        <div className="text-muted-foreground">
          {nonBinary && <span className="font-mono">raw reward {rawReward} · </span>}
          {ctrf && (
            <span>
              tests:{" "}
              <span className="font-mono">
                {ctrf.passed}/{ctrf.tests}
              </span>{" "}
              passed
              {ctrf.failed > 0 && `, ${ctrf.failed} failed`}
              {ctrf.skipped > 0 && `, ${ctrf.skipped} skipped`}
              {ctrf.failed_names.length > 0 && (
                <span title={ctrf.failed_names.join("\n")}>
                  {" "}
                  — failed:{" "}
                  <span className="font-mono">{ctrf.failed_names.slice(0, 3).join(", ")}</span>
                  {ctrf.failed_names.length > 3 && ` +${ctrf.failed_names.length - 3} more`}
                </span>
              )}
            </span>
          )}
        </div>
      )}
      {flags.map((f) => (
        <div
          key={f}
          className="flex items-start gap-1.5 rounded border border-amber-500/30 bg-amber-500/10 px-2 py-1 text-amber-700 dark:text-amber-400"
        >
          <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" />
          <span>{f}</span>
        </div>
      ))}
    </div>
  );
}

export function GraderErrorBadge() {
  return (
    <span
      className="rounded-full border border-red-500/40 bg-red-500/10 px-2 py-0.5 text-xs font-medium text-red-700 dark:text-red-400"
      title="The verifier itself broke, so there is no score. It says nothing about the agent: rerun."
    >
      Grader error – rerun
    </span>
  );
}

export const VERDICT_STYLE: Record<SuggestedVerdict["verdict"], { label: string; cls: string }> = {
  fake: {
    label: "Fake (grader problem)",
    cls: "border-red-500/30 bg-red-500/10 text-red-700 dark:text-red-400",
  },
  likely_genuine: { label: "Likely genuine", cls: "border-border bg-muted/40" },
  pass: {
    label: "Pass",
    cls: "border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400",
  },
  unclear: {
    label: "Unclear",
    cls: "border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-400",
  },
};
export const MAX_CHECKS_SHOWN = 60;

/** Reward Kit's view of one trial: a grader-error banner, the named checks (failed ones
 *  first, open by default when something failed), and the suggested genuine-or-fake call
 *  with controls for a reviewer to confirm or change it. Advisory: it gates nothing. */
export function TrialInsight({
  stage,
  index,
  verifier,
  verdict,
}: {
  stage: "oracle" | "oracle_stress" | "nop" | "agent";
  index: number;
  verifier?: VerifierReport | null;
  verdict?: SuggestedVerdict | null;
}) {
  const grader = verifier?.grader_error;
  const checks = [...(verifier?.checks ?? [])].sort((a, b) => Number(a.passed) - Number(b.passed));
  const failed = checks.filter((c) => !c.passed).length;
  const patterns = verifier?.cheat_patterns;
  const badLog = verifier?.log_check?.consistent === false ? verifier.log_check : null;
  if (!grader && checks.length === 0 && !verdict && !patterns?.suspicious && !badLog) return null;
  const style = verdict ? VERDICT_STYLE[verdict.verdict] : null;
  return (
    <div
      className="mt-1 flex flex-col gap-1 text-xs"
      data-testid={`trial-insight-${stage}-${index}`}
    >
      {grader && (
        <div className="flex items-start gap-1.5 rounded border border-red-500/30 bg-red-500/10 px-2 py-1 text-red-700 dark:text-red-400">
          <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" />
          <span>
            <b>Grader error ({grader.reason.replace(/_/g, " ")}).</b> {grader.evidence}. The grader
            broke, not the agent: there is no score. Left out of the pass rate; rerun this trial.
          </span>
        </div>
      )}
      {checks.length > 0 && (
        <details open={failed > 0}>
          <summary className="cursor-pointer text-muted-foreground">
            Named checks: {checks.length - failed}/{checks.length} passed
            {failed > 0 && `, ${failed} failed`}
            {stage === "nop" && " (a do-nothing agent is expected to fail checks)"}
          </summary>
          <ul className="mt-1 space-y-0.5 pl-1">
            {checks.slice(0, MAX_CHECKS_SHOWN).map((c, i) => (
              <li key={`${c.group}-${c.name}-${i}`} className="flex gap-2">
                <span
                  className={`w-9 shrink-0 font-mono ${c.passed ? "text-emerald-600" : "text-red-600 dark:text-red-400"}`}
                >
                  {c.passed ? "pass" : "FAIL"}
                </span>
                <span className="font-mono">{c.name}</span>
                {c.message && <span className="text-muted-foreground">— {c.message}</span>}
              </li>
            ))}
          </ul>
          {checks.length > MAX_CHECKS_SHOWN && (
            <div className="pl-1 text-muted-foreground">
              +{checks.length - MAX_CHECKS_SHOWN} more
            </div>
          )}
        </details>
      )}
      {badLog && (
        <div
          className="rounded border border-red-500/30 bg-red-500/10 px-2 py-1 text-red-700 dark:text-red-400"
          data-testid="log-check"
        >
          <b>The agent&apos;s log does not match Harbor&apos;s own record of the run.</b>{" "}
          {badLog.mismatches.join("; ") || badLog.note}. What the log says the agent did is
          unconfirmed: it may have been edited.
        </div>
      )}
      {patterns?.suspicious && (
        <div className="rounded border border-amber-500/30 bg-amber-500/10 px-2 py-1 text-amber-800 dark:text-amber-300">
          <CheatPatternsLine p={patterns} />
          <div className="mt-1 text-muted-foreground">
            A lead, not a verdict: a task can ask for some of these on purpose.
          </div>
        </div>
      )}
      {verdict && style && (
        <div className={`rounded border px-2 py-1 ${style.cls}`}>
          <b>Suggested: {style.label}.</b> {verdict.reason.replace(/[.\s]+$/, "")}.{" "}
          <span className="opacity-80">{verdict.action}</span>
        </div>
      )}
    </div>
  );
}

export const REGRADE_LABEL: Record<string, string> = {
  expected: "text-emerald-600",
  unexpected: "font-medium text-red-600 dark:text-red-400",
  unclear: "text-muted-foreground",
};

export const REGRADE_CHANGE: Record<string, { label: string; cls: string }> = {
  same: { label: "unchanged", cls: "text-muted-foreground" },
  loosened: { label: "LOOSENED", cls: "font-medium text-amber-700 dark:text-amber-400" },
  tightened: { label: "tightened", cls: "font-medium text-red-600 dark:text-red-400" },
  now_scored: { label: "now scored", cls: "text-emerald-600" },
  now_no_score: { label: "now no score", cls: "text-red-600 dark:text-red-400" },
};

export function RegradeView({ logs }: { logs?: string }) {
  const parsed = parseJson<RegradeReport>(logs);
  if (!logs) return null;
  if (!parsed) return <LogPanel logs={logs} title="Re-grade output" />;
  const sum = parsed.summary;
  const reward = (v: number | null) => (v == null ? "none" : String(v));
  return (
    <div className="space-y-2 text-xs">
      {parsed.error && (
        <div className="rounded-md border border-red-500/30 bg-red-500/10 p-2.5 whitespace-pre-wrap">
          {parsed.error}
        </div>
      )}
      {parsed.source && (
        <div className="text-muted-foreground">
          Scored again the {parsed.kind ?? "agent"} trials of{" "}
          {parsed.source.same_upload ? "this upload" : "the earlier upload"}
          {parsed.source.submission && !parsed.source.same_upload && (
            <>
              {" "}
              (<span className="font-mono">{parsed.source.submission.slice(0, 8)}</span>)
            </>
          )}{" "}
          with this upload's grader
          {parsed.harbor_version && <> on Harbor {parsed.harbor_version}</>}.
        </div>
      )}
      {sum && sum.total > 0 && (
        <div>
          {sum.total} trial(s): {sum.same} unchanged
          {sum.loosened > 0 && (
            <>
              , <b className="text-amber-700 dark:text-amber-400">{sum.loosened} loosened</b>
            </>
          )}
          {sum.tightened > 0 && (
            <>
              , <b className="text-red-600 dark:text-red-400">{sum.tightened} tightened</b>
            </>
          )}
          {parsed.classified && (
            <>
              ; model says <b className="text-emerald-600">{sum.expected ?? 0} expected</b>,{" "}
              <b className="text-red-600 dark:text-red-400">{sum.unexpected ?? 0} unexpected</b>,{" "}
              {sum.unclear ?? 0} unclear
            </>
          )}
          {sum.now_scored > 0 && <>, {sum.now_scored} now scored</>}
          {sum.now_no_score > 0 && <>, {sum.now_no_score} now without a score</>}
          {(sum.grader_errors_before > 0 || sum.grader_errors_after > 0) && (
            <>
              ; grader errors {sum.grader_errors_before} → {sum.grader_errors_after}
            </>
          )}
          .
        </div>
      )}
      {sum && sum.loosened > 0 && (
        <div className="flex items-start gap-1.5 rounded border border-amber-500/30 bg-amber-500/10 px-2 py-1 text-amber-700 dark:text-amber-400">
          <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" />
          <span>
            A loosened score means the grader now accepts work it rejected before. Read what
            changed: the task may have got easier.
          </span>
        </div>
      )}
      {parsed.items.length > 0 && (
        <ul className="divide-y divide-border rounded-md border border-border">
          {parsed.items.map((it) => {
            const c = REGRADE_CHANGE[it.change] ?? { label: it.change, cls: "" };
            return (
              <li key={`${it.job}-${it.trial}`} className="px-3 py-1.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-mono">{it.trial}</span>
                  <span>
                    {reward(it.old_reward)} → {reward(it.new_reward)}{" "}
                    <span className={c.cls}>{c.label}</span>
                  </span>
                </div>
                {it.new_grader_error && (
                  <div className="text-red-600 dark:text-red-400">
                    grader error: {it.new_grader_error.evidence}
                  </div>
                )}
                {it.failed_checks.length > 0 && (
                  <div className="text-muted-foreground">failed: {it.failed_checks.join(", ")}</div>
                )}
                {it.old_tests != null && it.new_tests != null && it.old_tests !== it.new_tests && (
                  <div className="text-muted-foreground">
                    tests reported: {it.old_tests} → {it.new_tests}
                  </div>
                )}
                {(it.tests_missing?.length ?? 0) > 0 && (
                  <div className="text-amber-700 dark:text-amber-400">
                    no longer reported: {it.tests_missing!.join(", ")}
                  </div>
                )}
                {it.classification && (
                  <div className={REGRADE_LABEL[it.classification.classification]}>
                    model: {it.classification.classification}
                    {it.classification.confidence === "low" && " (low confidence)"}
                    {it.classification.reason && <> - {it.classification.reason}</>}
                    {it.classification.explanation && (
                      <details className="mt-0.5 text-muted-foreground">
                        <summary className="cursor-pointer">why</summary>
                        <div className="whitespace-pre-wrap">{it.classification.explanation}</div>
                      </details>
                    )}
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {parsed.classify_note && <div className="text-muted-foreground">{parsed.classify_note}</div>}
      {parsed.errors.length > 0 && (
        <LogPanel logs={parsed.errors.join("\n\n")} title="Re-grade errors" />
      )}
    </div>
  );
}

export function TestSummaryBlock({
  summary,
}: {
  summary: NonNullable<AgentTrialsResult["test_summary"]>;
}) {
  const c = summary.closest;
  return (
    <div className="flex flex-col gap-1 border-b border-border px-3 py-2 text-xs text-muted-foreground">
      <div>
        Closest failing trial: #{c.trial} passed{" "}
        <span className="font-mono">
          {c.passed}/{c.tests}
        </span>{" "}
        tests.
      </div>
      {summary.failing_tests.slice(0, 5).map((t) => (
        <div key={t.name}>
          <span className="font-mono">{t.name}</span> failed in {t.failed_in} of{" "}
          {summary.failing_trials} failing trials
        </div>
      ))}
      {summary.notes.map((n) => (
        <div
          key={n}
          className="flex items-start gap-1.5 rounded border border-amber-500/30 bg-amber-500/10 px-2 py-1 text-amber-700 dark:text-amber-400"
        >
          <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" />
          <span>{n}</span>
        </div>
      ))}
    </div>
  );
}

export const AMBER_CARD_KEYS: Record<string, string> = {
  "AI Detection": "ai_detection",
  "TB Static Checks": "tb_static_checks",
  "Leakage Scan": "leakage_scan",
  "Answer Exposure": "answer_exposure",
  "Tier 0: Static Probes": "tier0",
  "Tier 1: Hinted Agent": "tier1",
  "Tier 2: Unhinted Agent": "tier2",
  "Cheat Trial": "cheat_trial",
  "Run Agent Trials": "agent_trials",
  "Verifier Soak": "verifier_soak",
};

export function RunButton({
  label,
  runningLabel,
  onClick,
  running,
  pending,
  disabled,
  disabledReason,
}: {
  label: string;
  runningLabel: string;
  onClick: () => void;
  running: boolean;
  pending: boolean;
  disabled?: boolean;
  disabledReason?: string;
}) {
  const btn = (
    <Button onClick={onClick} disabled={disabled || running || pending}>
      {running ? runningLabel : label}
    </Button>
  );
  if (disabled && disabledReason) {
    return (
      <>
        <TooltipProvider>
          <Tooltip>
            <TooltipTrigger asChild>
              <span tabIndex={0}>{btn}</span>
            </TooltipTrigger>
            <TooltipContent>{disabledReason}</TooltipContent>
          </Tooltip>
        </TooltipProvider>
        <span className="text-xs text-muted-foreground">Waiting for: {disabledReason}</span>
      </>
    );
  }
  return btn;
}

// The warnings above the trial list: shown even when the full report is closed.
export function AgentWarnings({ data }: { data: Submission }) {
  return (
    <>
      {data.agent_trials.refusals > 0 && (
        <div className="border-b border-border bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-400">
          {data.agent_trials.refusals} of {data.agent_trials.n} trial(s) were refused by the model,
          not failed on the task. Pass rate without them:{" "}
          <span className="font-mono">
            {data.agent_trials.pass_rate_excluding_refusals != null
              ? `${Math.round(data.agent_trials.pass_rate_excluding_refusals * 100)}%`
              : "n/a"}
          </span>
          . The pass rate and pass@k above are unchanged.
        </div>
      )}
      {(data.agent_trials.suspect_passes?.length ?? 0) > 0 && (
        <div
          className="border-b border-border bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-400"
          data-testid="suspect-passes"
        >
          {data.agent_trials.suspect_passes!.length} passing trial(s) (
          {data.agent_trials.suspect_passes!.map((i) => `#${i}`).join(", ")}) ran commands that
          match known ways of faking a pass. Read those commands before counting the pass as
          genuine. The pass rate and pass@k above still count them.
        </div>
      )}
      {(data.agent_trials.code_signature_trials?.length ?? 0) > 0 && (
        <div className="border-b border-border bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-400">
          {data.agent_trials.code_signature_trials!.length} trial(s) (
          {data.agent_trials.code_signature_trials!.map((i) => `#${i}`).join(", ")}) handed in code
          with known hack fingerprints (an always-true __eq__, a swapped module, stack or memory
          reads, a hard exit, a patched timer). Each trial's flags name the file and line; some
          tasks need these on purpose.
        </div>
      )}
      {(data.agent_trials.unconfirmed_logs?.length ?? 0) > 0 && (
        <div
          className="border-b border-border bg-red-500/10 px-3 py-2 text-xs text-red-700 dark:text-red-400"
          data-testid="unconfirmed-logs"
        >
          The log of trial(s) {data.agent_trials.unconfirmed_logs!.map((i) => `#${i}`).join(", ")}{" "}
          does not match Harbor&apos;s own record of the run, so what it says the agent did is
          unconfirmed. Read those trials with care.
        </div>
      )}
      {(data.agent_trials.grader_errors ?? 0) > 0 && (
        <div className="border-b border-border bg-red-500/10 px-3 py-2 text-xs text-red-700 dark:text-red-400">
          {data.agent_trials.grader_errors} of {data.agent_trials.n} trial(s) hit a grader error
          (the verifier broke, so there is no score). They are left out of the pass rate and pass@k
          above, not counted as agent failures. Rerun them, and report the task if it repeats.
        </div>
      )}
      {(data.agent_trials.no_valid_reward ?? 0) > 0 && (
        <div className="border-b border-border bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-400">
          {data.agent_trials.no_valid_reward} of {data.agent_trials.n} trial(s) have no valid reward
          (Harbor says so: for example a cancelled trial or a missing reward file, or the grader
          wrote NaN or infinity). They are left out of the pass rate and pass@k above, not counted
          as agent failures.
        </div>
      )}
    </>
  );
}
