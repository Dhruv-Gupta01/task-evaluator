// "Run checks" in six groups, each with its own button, plus the machine-wide container limit.
// Inside a group the backend starts each stage as soon as what it waits for is done; the container
// limit decides how many run at once. A red card stops new starts (services/pipeline.py).
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import {
  api,
  type PipelineGroup,
  type PipelineModelStage,
  type PipelineOptions,
  type PipelineStage,
  type PipelineView,
} from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { NumberField } from "@/components/NumberField";

const MARK: Record<PipelineStage["state"], { icon: string; tone: string; text: string }> = {
  waiting: { icon: "○", tone: "text-muted-foreground", text: "waiting" },
  "not-run": { icon: "·", tone: "text-muted-foreground", text: "not run" },
  running: { icon: "●", tone: "text-sky-600 dark:text-sky-400", text: "running" },
  passed: { icon: "✓", tone: "text-emerald-600 dark:text-emerald-400", text: "passed" },
  amber: { icon: "!", tone: "text-amber-600 dark:text-amber-400", text: "needs a look" },
  failed: { icon: "✗", tone: "text-red-600 dark:text-red-400", text: "failed" },
  overridden: { icon: "↷", tone: "text-amber-600 dark:text-amber-400", text: "continued past" },
  skipped: { icon: "–", tone: "text-muted-foreground", text: "skipped" },
};

const STATE_TEXT = {
  "not-run": "Not run yet",
  running: "Running",
  stopped: "Stopped at a failed check",
  done: "Finished",
  cancelled: "Cancelled",
  interrupted: "Interrupted by a backend restart",
};

const MODEL_GROUPS = new Set(["pre_model", "tiers", "agents", "post_model"]);
const FINISHED = new Set(["passed", "amber", "overridden", "skipped"]);

function took(stage: { started_at?: string | null; finished_at?: string | null }) {
  if (!stage.started_at) return "";
  const end = stage.finished_at ? new Date(stage.finished_at).getTime() : Date.now();
  const s = Math.max(0, Math.round((end - new Date(stage.started_at).getTime()) / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

/** What still keeps a group from starting: stages of earlier groups not finished, or red. */
function blockers(groups: PipelineGroup[], at: number, overridden: Set<string>): string[] {
  return groups
    .slice(0, at)
    .flatMap((g) => g.stages)
    .filter(
      (s) =>
        !FINISHED.has(s.state) &&
        !overridden.has(s.key) &&
        // Regrade only applies when there is an earlier upload; not running it is fine.
        !(s.key === "regrade" && s.state === "not-run"),
    )
    .map((s) => s.label);
}

function Containers() {
  const qc = useQueryClient();
  const slots = useQuery({
    queryKey: ["container-slots"],
    queryFn: api.containerSlots,
    refetchInterval: 5000,
  });
  const [draft, setDraft] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: (n: number) => api.setContainerSlots(n),
    onSuccess: (data) => {
      qc.setQueryData(["container-slots"], data);
      setDraft(null);
      toast.success(`Up to ${data.max_containers} container(s) at once`);
    },
    onError: (e: Error) => toast.error(e.message),
  });
  if (!slots.data) return null;
  const value = draft ?? String(slots.data.max_containers);
  const n = Number(value);
  const max = slots.data.max_allowed ?? 16;
  const valid = Number.isInteger(n) && n >= 1 && n <= max;
  return (
    <div className="flex flex-wrap items-center gap-2 text-sm">
      <label htmlFor="max-containers" className="text-muted-foreground">
        Containers at once
      </label>
      <Input
        id="max-containers"
        type="number"
        min={1}
        max={max}
        className="h-8 w-16"
        value={value}
        onChange={(e) => setDraft(e.target.value)}
        onKeyDown={(e) => e.key === "Enter" && valid && save.mutate(n)}
      />
      {draft !== null && draft !== String(slots.data.max_containers) && (
        <Button
          size="sm"
          variant="outline"
          disabled={!valid || save.isPending}
          onClick={() => save.mutate(n)}
        >
          Save
        </Button>
      )}
      <span className="text-xs text-muted-foreground">
        {slots.data.in_use} in use · {slots.data.waiting} waiting · for this whole machine
        {slots.data.saved == null && ` (the .env default)`}
      </span>
    </div>
  );
}

const KIND_TEXT: Record<PipelineModelStage["kind"], string> = {
  judge: "judge call",
  evaluator: "Terminus-2 evaluator",
  agent: "Terminus-2 agent",
};

type Limits = NonNullable<PipelineOptions["limits"]>;

/** One model picker per check that calls a model; "Default" sends nothing, so the .env setting applies.
 * Agent checks also get a cost and a turns cap for each trial (0 = no cap). */
function ModelPickers({
  picked,
  limits,
  disabled,
  onPick,
  onLimit,
}: {
  picked: Record<string, string>;
  limits: Limits;
  disabled: boolean;
  onPick: (key: string, model: string) => void;
  onLimit: (key: string, field: "cost" | "turns", value: number) => void;
}) {
  const models = useQuery({ queryKey: ["pipeline-models"], queryFn: api.pipelineModels });
  if (!models.data) return null;
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-baseline gap-2">
        <span className="text-xs font-medium uppercase text-muted-foreground">Models</span>
        <span className="text-xs text-muted-foreground">
          Default is the .env setting for that check. A pick applies to the next run from this panel
          only.
        </span>
      </div>
      <div className="grid gap-x-6 gap-y-1.5 text-sm xl:grid-cols-2">
        {models.data.stages.map((s) => (
          <div key={s.key} className="flex flex-wrap items-center gap-2">
            <span className="w-44 shrink-0">
              {s.label}
              <span className="block text-[11px] text-muted-foreground">{KIND_TEXT[s.kind]}</span>
            </span>
            <select
              aria-label={`${s.label} model`}
              className="h-8 min-w-0 flex-1 rounded-md border bg-background px-2 text-sm"
              value={picked[s.key] ?? ""}
              disabled={disabled}
              onChange={(e) => onPick(s.key, e.target.value)}
            >
              <option value="">Default: {s.default}</option>
              {s.choices
                .filter((m) => m !== s.default)
                .map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
            </select>
            {s.limits && (
              <>
                <label className="flex items-center gap-1 text-xs text-muted-foreground">
                  $/trial
                  <NumberField
                    className="h-8 w-16"
                    min={0}
                    step="any"
                    value={limits[s.key]?.cost ?? s.limits.cost}
                    disabled={disabled}
                    onValue={(n) => n >= 0 && onLimit(s.key, "cost", n)}
                  />
                </label>
                <label className="flex items-center gap-1 text-xs text-muted-foreground">
                  turns
                  <NumberField
                    className="h-8 w-16"
                    min={0}
                    step={1}
                    value={limits[s.key]?.turns ?? s.limits.turns}
                    disabled={disabled}
                    onValue={(n) => Number.isInteger(n) && n >= 0 && onLimit(s.key, "turns", n)}
                  />
                </label>
              </>
            )}
          </div>
        ))}
      </div>
      <p className="text-xs text-muted-foreground">
        $/trial and turns are per trial (per attempt for Tier 1 and Tier 2); 0 means no cap. A trial
        that reaches its cost cap is stopped alone and the next one still runs. Agent Trials also
        keep the whole-run cap below.
      </p>
    </div>
  );
}

function GroupRow({
  group,
  index,
  data,
  blocked,
  busy,
  onRun,
}: {
  group: PipelineGroup;
  index: number;
  data: PipelineView;
  blocked: string[];
  busy: boolean;
  onRun: () => void;
}) {
  const [open, setOpen] = useState(group.in_run && data.state === "running");
  const count = (state: string) => group.stages.filter((s) => s.state === state).length;
  const done = group.stages.filter((s) => FINISHED.has(s.state)).length;
  const live = count("running");
  const red = count("failed");
  const look = count("amber");
  const total = group.stages.length;
  const model = MODEL_GROUPS.has(group.key);
  const summary =
    total === 0
      ? "switched off below"
      : [
          `${done} of ${total} finished`,
          live && `${live} running`,
          red && `${red} failed`,
          look && `${look} to look at`,
        ]
          .filter(Boolean)
          .join(" · ");
  const tone = red
    ? MARK.failed
    : live
      ? MARK.running
      : look
        ? MARK.amber
        : done === total && total
          ? MARK.passed
          : MARK["not-run"];

  return (
    <li className="py-2">
      <div className="flex flex-wrap items-center gap-3">
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
          className="flex min-w-0 flex-1 items-center gap-2 text-left"
        >
          <span className={`w-3 text-center ${tone.tone}`}>{tone.icon}</span>
          <span className="font-medium">
            {index + 1}. {group.label}
          </span>
          <span className="truncate text-xs text-muted-foreground">{summary}</span>
        </button>
        {model && <span className="text-xs text-muted-foreground">spends model credit</span>}
        <Button
          size="sm"
          variant={blocked.length ? "outline" : "default"}
          disabled={busy || total === 0 || blocked.length > 0}
          title={blocked.length ? `Waits for: ${blocked.join(", ")}` : undefined}
          onClick={onRun}
        >
          {done || red ? "Run again" : "Run"}
        </Button>
      </div>
      {blocked.length > 0 && !busy && total > 0 && (
        <p className="ml-5 mt-0.5 text-xs text-muted-foreground">
          Waits for{" "}
          {blocked.length > 4
            ? `${blocked.slice(0, 4).join(", ")} and ${blocked.length - 4} more`
            : blocked.join(", ")}
        </p>
      )}
      {open && total > 0 && (
        <ul className="ml-5 mt-2 space-y-0.5 text-sm">
          {group.stages.map((s) => (
            <li key={s.key}>
              <div className="flex items-center gap-2">
                <span className={`w-3 text-center ${MARK[s.state].tone}`}>
                  {MARK[s.state].icon}
                </span>
                <span className="flex-1">
                  {s.label}
                  <span className="ml-2 text-xs text-muted-foreground">
                    {s.alone
                      ? "runs alone, after the rest of this group"
                      : s.after.length
                        ? `after ${s.after.join(", ")}`
                        : ""}
                    {!s.containers && `${s.alone || s.after.length ? " · " : ""}no container`}
                  </span>
                </span>
                <span className={`text-xs ${MARK[s.state].tone}`}>{MARK[s.state].text}</span>
                <span className="w-12 text-right text-xs text-muted-foreground">{took(s)}</span>
              </div>
              {s.reason && ["amber", "failed", "skipped", "waiting"].includes(s.state) && (
                <div className="ml-5 text-xs text-muted-foreground">{s.reason}</div>
              )}
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}

export function RunGroupsPanel({
  id,
  data,
  onChange,
}: {
  id: string;
  data: PipelineView & { groups: PipelineGroup[] };
  onChange: () => void;
}) {
  const qc = useQueryClient();
  const [options, setOptions] = useState<PipelineOptions | null>(null);
  const [name, setName] = useState("");
  const [reason, setReason] = useState("");
  const chosen = options ?? data.options;
  const running = data.state === "running";
  const set = (patch: Partial<PipelineOptions>) => setOptions({ ...chosen, ...patch });
  const label = (key: string) =>
    data.groups.flatMap((g) => g.stages).find((s) => s.key === key)?.label ?? key;
  const overridden = new Set(data.overrides.map((o) => o.stage));

  const act = useMutation({
    mutationFn: ({
      what,
      groups,
    }: {
      what: "start" | "resume" | "continue" | "cancel";
      groups?: string;
    }) =>
      what === "start"
        ? api.pipelineStart(id, chosen, groups)
        : what === "resume"
          ? api.pipelineResume(id)
          : what === "continue"
            ? api.pipelineContinue(id, name, reason)
            : api.pipelineCancel(id),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["pipeline", id] });
      onChange();
    },
    onError: (e: Error) => toast.error(e.message),
  });

  const start = (groups: string, model: boolean) => {
    if (model && !window.confirm("This spends model credits. Start it?")) return;
    act.mutate({ what: "start", groups });
  };
  const anyModel = data.groups.some((g) => MODEL_GROUPS.has(g.key) && g.stages.length);
  const firstBlocked = blockers(data.groups, 0, overridden);
  const noOverride = data.stop?.stages.includes("ai_judge_review") ?? false;

  return (
    <section className="space-y-4 rounded-lg border p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="font-semibold">Run checks</h2>
          <p className="max-w-[70ch] text-xs text-muted-foreground">
            Five groups, in order. Each one starts only when the groups before it finished with no
            red card. Inside a group, every check starts as soon as what it needs is done, as many
            at once as the container limit allows. A red card stops new starts; what is running
            finishes.
          </p>
        </div>
        <div className="flex items-center gap-2 text-sm">
          <span className="font-medium">{STATE_TEXT[data.state]}</span>
          <Button
            size="sm"
            disabled={running || act.isPending || firstBlocked.length > 0}
            onClick={() => start("all", anyModel)}
          >
            Run all six
          </Button>
        </div>
      </div>

      <Containers />

      <ol className="divide-y border-y">
        {data.groups.map((g, i) => (
          <GroupRow
            key={g.key}
            group={g}
            index={i}
            data={data}
            blocked={blockers(data.groups, i, overridden)}
            busy={running || act.isPending}
            onRun={() => start(g.key, MODEL_GROUPS.has(g.key))}
          />
        ))}
      </ol>

      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
        <span className="text-xs font-medium uppercase text-muted-foreground">Options</span>
        {(
          [
            ["include_hash_proof", "Hash Proof (slow)"],
            ["include_cheat", "Cheat tiers and trial"],
            ["include_agent_trials", "Agent Trials"],
          ] as const
        ).map(([key, text]) => (
          <label key={key} className="flex items-center gap-1.5">
            <input
              type="checkbox"
              checked={chosen[key] ?? false}
              disabled={running}
              onChange={(e) => set({ [key]: e.target.checked })}
            />
            {text}
          </label>
        ))}
        {(
          [
            ["agent_trials_n", "Trials"],
            ["agent_time_limit_min", "Minutes per trial"],
            ["agent_max_cost_usd", "Trials cost cap $"],
          ] as const
        ).map(([key, text]) => (
          <label key={key} className="flex items-center gap-1.5">
            {text}
            <NumberField
              className="h-8 w-20"
              value={chosen[key]}
              disabled={running || !chosen.include_agent_trials}
              onValue={(n) => set({ [key]: n })}
            />
          </label>
        ))}
      </div>

      <ModelPickers
        picked={chosen.models ?? {}}
        limits={chosen.limits ?? {}}
        disabled={running}
        onLimit={(key, field, value) =>
          set({
            limits: {
              ...(chosen.limits ?? {}),
              [key]: { ...(chosen.limits?.[key] ?? {}), [field]: value },
            },
          })
        }
        onPick={(key, model) => {
          const next = { ...(chosen.models ?? {}) };
          if (model) next[key] = model;
          else delete next[key];
          set({ models: next });
        }}
      />

      {(running || ["stopped", "cancelled", "interrupted"].includes(data.state)) && (
        <div className="flex flex-wrap gap-2">
          {["stopped", "cancelled", "interrupted"].includes(data.state) && (
            <Button
              variant="outline"
              size="sm"
              onClick={() => act.mutate({ what: "resume" })}
              disabled={act.isPending}
            >
              Resume
            </Button>
          )}
          {running && (
            <Button
              variant="outline"
              size="sm"
              onClick={() => act.mutate({ what: "cancel" })}
              disabled={act.isPending}
            >
              Stop starting new checks
            </Button>
          )}
        </div>
      )}

      {data.state === "stopped" && data.stop && (
        <div className="space-y-2 rounded-md border border-red-500/30 bg-red-500/10 p-3 text-sm">
          <ul className="space-y-1">
            {data.stop.stages.map((key) => (
              <li key={key}>
                <span className="font-medium">{label(key)}</span>: {data.stop!.reasons[key]}
              </li>
            ))}
          </ul>
          {noOverride ? (
            <p className="text-xs">
              This one cannot be skipped: AI judges are not accepted. The task has to use code tests
              and be uploaded again.
            </p>
          ) : (
            <p className="text-xs">
              Check it on its card. After a re-run or a second opinion, press Resume. To carry on
              without that, record who decided and why:
            </p>
          )}
          <div className={`flex flex-wrap items-center gap-2 ${noOverride ? "hidden" : ""}`}>
            <Input
              className="h-8 w-40"
              placeholder="Your name"
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
            <Input
              className="h-8 min-w-64 flex-1"
              placeholder="Why it is safe to continue"
              value={reason}
              onChange={(e) => setReason(e.target.value)}
            />
            <Button
              variant="outline"
              size="sm"
              disabled={!name.trim() || !reason.trim() || act.isPending}
              onClick={() => act.mutate({ what: "continue" })}
            >
              Continue anyway
            </Button>
          </div>
        </div>
      )}

      {data.overrides.length > 0 && (
        <ul className="text-xs text-muted-foreground">
          {data.overrides.map((o, i) => (
            <li key={i}>
              {label(o.stage)} continued past by {o.name}: {o.reason}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
