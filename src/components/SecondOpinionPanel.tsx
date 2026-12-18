import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { toast } from "sonner";
import { api, type SecondOpinion, type StageStatus } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { RubricCheckView } from "@/components/stages/views";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";

const active = (s?: StageStatus) => s === "pending" || s === "running";

// Instruction Sufficiency and Edge-Case Coverage are each judged by one cheap model, which can raise false
// positives. After a check fails, a person can ask a stronger model; its verdict then decides what the
// stage shows, and the first model's verdict stays on record (services/second_opinion.py). Rubric Check is
// offered one when its evaluator scored nothing or failed a blocking criterion (`needsOpinion`).
export function SecondOpinionPanel({
  id,
  kind,
  status,
  firstStatus,
  decidedBy,
  second,
  needsOpinion,
  onChange,
}: {
  id: string;
  kind: "sufficiency" | "edge_cases" | "weak_probe" | "rubric_check";
  status: StageStatus;
  firstStatus?: StageStatus | null;
  decidedBy?: string | null;
  second?: SecondOpinion | null;
  needsOpinion?: boolean;
  onChange: () => void;
}) {
  const models = useQuery({
    queryKey: ["second-opinion-models"],
    queryFn: api.secondOpinionModels,
  });
  const [picked, setPicked] = useState<string | null>(null);
  const [runs, setRuns] = useState("1");
  const model = picked ?? models.data?.default ?? "";
  const running = active(second?.status);
  // The first check failed, whatever the stage shows now (a cleared check shows "passed").
  const firstFailed =
    kind === "rubric_check" ? !!needsOpinion : status === "failed" || firstStatus === "failed";
  const label = {
    sufficiency: "Instruction Sufficiency",
    edge_cases: "Edge-Case Coverage",
    weak_probe: "The weak-answer probe",
    rubric_check: "Rubric Check",
  }[kind];

  const run = useMutation({
    mutationFn: () =>
      kind === "sufficiency"
        ? api.sufficiencySecondOpinion(id, model || undefined, Number(runs))
        : kind === "edge_cases"
          ? api.edgeCasesSecondOpinion(id, model || undefined)
          : kind === "rubric_check"
            ? api.rubricCheckSecondOpinion(id, model || undefined)
            : api.weakProbeSecondOpinion(id, model || undefined),
    onSuccess: () => {
      toast.success(`Second opinion started on ${model || "the default model"}`);
      onChange();
    },
    onError: (e: Error) => toast.error(e.message),
  });

  if (!firstFailed && !second) return null;

  return (
    <div className="space-y-2 rounded-md border border-dashed p-3">
      <div className="text-sm font-medium">Second opinion</div>
      {firstFailed && (
        <>
          <p className="text-xs text-muted-foreground">
            {kind === "rubric_check"
              ? "Rubric Check is scored by one evaluator model, which can end without writing its result file (nothing scored) or fail criteria wrongly. Run harbor check again, whole, on a stronger model with the same rubric: once it has scored the criteria, its scores decide what the card shows (with a note saying who scored it); the first run stays below."
              : kind === "weak_probe"
                ? "A changed copy of the solution scored full marks. That score is a fact; what a model decided is that the change breaks a rule. Ask another model: if it finds every such change is behaviour the task allows, the stage shows as passed (with a note saying who cleared it); the probe's own result stays below."
                : `${label} is judged by one cheap model, which can raise false positives. Run it again on another model: if that model finds nothing, the stage shows as passed (with a note saying who cleared it); the first model's verdict stays below.`}
            {kind === "edge_cases" &&
              " Only the cases the first model called uncovered are asked again, and a case the real grader already confirmed stays uncovered."}
          </p>
          <div className="flex flex-wrap items-center gap-2">
            <Select value={model} onValueChange={setPicked}>
              <SelectTrigger className="w-56">
                <SelectValue placeholder="Model" />
              </SelectTrigger>
              <SelectContent>
                {(models.data?.choices ?? []).map((m) => (
                  <SelectItem key={m} value={m}>
                    {m}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {kind === "sufficiency" && (
              <>
                <label className="text-xs text-muted-foreground">Judge runs</label>
                <Select value={runs} onValueChange={setRuns}>
                  <SelectTrigger className="w-20">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {["1", "2", "3"].map((r) => (
                      <SelectItem key={r} value={r}>
                        {r}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </>
            )}
            <Button
              variant="outline"
              onClick={() => run.mutate()}
              disabled={running || run.isPending || !model}
            >
              {running ? "Asking…" : second?.model ? "Ask again" : "Run second opinion"}
            </Button>
            <span className="text-xs text-muted-foreground">
              costs credits{models.data ? ` · effort ${models.data.reasoning_effort}` : ""}
            </span>
          </div>
        </>
      )}

      {second?.error && (
        <div className="rounded-md border border-amber-500/30 bg-amber-500/10 p-2.5 text-xs text-amber-700 dark:text-amber-400">
          The second opinion did not finish, so the first verdict stands: {second.error.slice(-300)}
        </div>
      )}

      {decidedBy && kind === "rubric_check" && (
        <div className="rounded-md border border-emerald-500/30 bg-emerald-500/10 p-2.5 text-xs text-emerald-700 dark:text-emerald-400">
          {firstStatus === "failed"
            ? `Scored by ${decidedBy}: the first evaluator scored nothing, so ${decidedBy}'s scores are the result.`
            : `Scored by ${decidedBy}: the first evaluator failed blocking criteria, so ${decidedBy}'s scores are the result.`}
        </div>
      )}

      {decidedBy && kind !== "rubric_check" && (
        <div
          className={`rounded-md border p-2.5 text-xs ${
            status === "passed"
              ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400"
              : "border-red-500/30 bg-red-500/10 text-red-700 dark:text-red-400"
          }`}
        >
          {status === "passed"
            ? `Cleared by ${decidedBy}: the first model failed this check and ${decidedBy} found nothing left to report.`
            : `Confirmed by ${decidedBy}: the first model failed this check and ${decidedBy} still reports problems.`}
        </div>
      )}

      {kind === "sufficiency" && second?.agreement && <Agreement second={second} />}
      {kind === "rubric_check" && second && !second.error && second.results?.length ? (
        <RubricRecheck second={second} />
      ) : null}
      {kind === "edge_cases" && second && !second.error && <EdgeRecheck second={second} />}
      {kind === "weak_probe" && second && !second.error && <WeakReview second={second} />}
    </div>
  );
}

function List({ title, items, tone }: { title: string; items: string[]; tone: string }) {
  if (!items.length) return null;
  return (
    <div>
      <div className={`text-xs font-medium ${tone}`}>
        {title} ({items.length})
      </div>
      <ul className="ml-4 list-disc space-y-0.5 text-xs">
        {items.map((g, i) => (
          <li key={i}>{g}</li>
        ))}
      </ul>
    </div>
  );
}

function Agreement({ second }: { second: SecondOpinion }) {
  const a = second.agreement!;
  return (
    <div className="space-y-2">
      {second.verdict && <p className="text-xs text-muted-foreground">{second.verdict}</p>}
      <List title="Raised by both models" items={a.both} tone="text-red-600 dark:text-red-400" />
      <List
        title={`Raised by the first judge only${a.first_only.length ? " (not confirmed)" : ""}`}
        items={a.first_only}
        tone="text-amber-600 dark:text-amber-400"
      />
      <List
        title={`Raised by ${second.model ?? "the second model"} only`}
        items={a.second_only}
        tone="text-amber-600 dark:text-amber-400"
      />
      {!a.both.length && !a.first_only.length && !a.second_only.length && (
        <p className="text-xs text-muted-foreground">No gaps from either model.</p>
      )}
    </div>
  );
}

function EdgeRecheck({ second }: { second: SecondOpinion }) {
  const rows = second.rechecked ?? [];
  const kept = second.kept ?? [];
  if (!rows.length && !kept.length) return null;
  return (
    <div className="space-y-2">
      <p className="text-xs text-muted-foreground">
        {second.resolved ?? 0} of {rows.length} uncovered case(s) are covered after all
        {kept.length ? `; ${kept.length} stay uncovered because the grader confirmed them` : ""}.
      </p>
      <ul className="space-y-1.5">
        {rows.map((r, i) => (
          <li key={i} className="rounded-md border p-2 text-xs">
            <div className="flex items-start justify-between gap-2">
              <span>{r.case}</span>
              <span
                className={`shrink-0 font-medium ${
                  r.covered
                    ? "text-emerald-600 dark:text-emerald-400"
                    : "text-red-600 dark:text-red-400"
                }`}
              >
                {r.covered ? `covered${r.test ? ` by ${r.test}` : ""}` : "still uncovered"}
              </span>
            </div>
            {r.reason && <div className="mt-0.5 text-muted-foreground">{r.reason}</div>}
          </li>
        ))}
        {kept.map((k, i) => (
          <li key={`k${i}`} className="rounded-md border border-red-500/30 p-2 text-xs">
            <div className="flex items-start justify-between gap-2">
              <span>{k.case}</span>
              <span className="shrink-0 font-medium text-red-600 dark:text-red-400">
                stays uncovered
              </span>
            </div>
            <div className="mt-0.5 text-muted-foreground">{k.reason}</div>
          </li>
        ))}
      </ul>
    </div>
  );
}

const VERDICT = {
  violation: { text: "real gap: breaks a rule", tone: "text-red-600 dark:text-red-400" },
  allowed: { text: "false alarm: allowed", tone: "text-emerald-600 dark:text-emerald-400" },
  unclear: { text: "unclear", tone: "text-amber-600 dark:text-amber-400" },
};

function WeakReview({ second }: { second: SecondOpinion }) {
  const rows = second.reviews ?? [];
  if (!rows.length) return null;
  return (
    <ul className="space-y-1.5">
      {rows.map((r, i) => (
        <li key={i} className="rounded-md border p-2 text-xs">
          <div className="flex items-start justify-between gap-2">
            <span>{r.description}</span>
            <span className={`shrink-0 font-medium ${VERDICT[r.verdict].tone}`}>
              {VERDICT[r.verdict].text}
            </span>
          </div>
          {r.quote && <div className="mt-1 border-l-2 pl-2 italic">{r.quote}</div>}
          {r.reason && <div className="mt-0.5 text-muted-foreground">{r.reason}</div>}
        </li>
      ))}
    </ul>
  );
}

function RubricRecheck({ second }: { second: SecondOpinion }) {
  const a = second.agreement;
  return (
    <div className="space-y-2">
      {a && (
        <>
          {!a.first_scored && (
            <p className="text-xs text-muted-foreground">
              The first evaluator scored nothing, so there is nothing to compare.
            </p>
          )}
          <List
            title="Blocking criteria failed by both models"
            items={a.both}
            tone="text-red-600 dark:text-red-400"
          />
          <List
            title={`Failed by the first evaluator only${a.first_only.length ? " (not confirmed)" : ""}`}
            items={a.first_only}
            tone="text-amber-600 dark:text-amber-400"
          />
          <List
            title={`Failed by ${second.model ?? "the second model"} only`}
            items={a.second_only}
            tone="text-amber-600 dark:text-amber-400"
          />
        </>
      )}
      <div className="text-xs font-medium">{second.model ?? "Second model"}&apos;s scores</div>
      <RubricCheckView logs={JSON.stringify(second)} />
    </div>
  );
}
