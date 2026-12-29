// The mini version: four gates, one Claude Code and one Codex run, one verdict (backend services/mini.py).
import { useRef, useState } from "react";
import { createFileRoute, Link } from "@tanstack/react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";

import { LiveBox, LiveLogViewer } from "@/components/console/LiveLog";
import { LogViewer } from "@/components/console/LogViewer";
import { ConsoleButton, Spinner, StatusGlyph } from "@/components/console/primitives";
import {
  api,
  type MiniOptions,
  type MiniPick,
  type MiniRun,
  type MiniTrial,
  type Submission,
} from "@/lib/api";
import type { State } from "@/lib/console/stages";
import { useConsoleTheme } from "@/lib/console/theme";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/mini/$id")({
  head: () => ({ meta: [{ title: "Qualify task — Task Eval" }] }),
  component: MiniPage,
});

const GATE_STATE: Record<string, State> = {
  passed: "pass",
  amber: "look",
  failed: "fail",
  running: "live",
};
const TRIAL_STATE: Record<MiniTrial["result"], State> = {
  pass: "pass",
  fail: "fail",
  invalid: "look",
  running: "live",
};
const TRIAL_WORD: Record<MiniTrial["result"], string> = {
  pass: "solved it",
  fail: "did not solve it",
  invalid: "no valid result",
  running: "running",
};

const shortModel = (model: string) => model.split("/").pop();

function minutes(t: MiniTrial) {
  if (!t.started_at) return "";
  const end = t.finished_at ? new Date(t.finished_at).getTime() : Date.now();
  const m = Math.max(0, Math.round((end - new Date(t.started_at).getTime()) / 60000));
  return m >= 60 ? `${Math.floor(m / 60)}h ${m % 60}m` : `${m}m`;
}

function headline(run: MiniRun): { title: string; detail: string; state: State } {
  if (run.state === "running") {
    const gate = run.gates.find((g) => g.state === "running");
    const agents = run.trials.filter((t) => t.result === "running");
    const what = agents.length
      ? agents.map((t) => t.label).join(" and ")
      : (gate?.label ?? "the next step");
    return {
      title: `Running ${what}`,
      detail: "You can close this page. The run carries on.",
      state: "live",
    };
  }
  const tiebreak = run.trials.some((t) => t.tiebreak);
  if (run.decision === "submit")
    return {
      title: "Submit this idea",
      detail: tiebreak
        ? "The agents split, and the one that solved it failed the second time."
        : "Every gate passed and neither agent solved it.",
      state: "pass",
    };
  if (run.decision === "easy")
    return {
      title: "Too easy",
      detail: tiebreak
        ? "The agents split, and the one that solved it did so again."
        : "Both agents solved it.",
      state: "fail",
    };
  if (run.stop)
    return {
      title: run.stop.gate === "run" || run.stop.gate === "agents" ? "No verdict yet" : "Stopped",
      detail: run.stop.reason,
      state: run.stop.gate === "run" || run.stop.gate === "agents" ? "look" : "fail",
    };
  return {
    title: "Not run yet",
    detail: "Runs the four gates, then each agent once.",
    state: "idle",
  };
}

const same = (a: MiniOptions, b: MiniOptions) => {
  const flat = (o: MiniOptions) =>
    [
      o.judge.model,
      o.judge.effort,
      o.second?.model,
      o.second?.effort,
      ...o.agents.flatMap((p) => [p.agent, p.model, p.effort]),
    ].join("|");
  return flat(a) === flat(b);
};

/** The sentence in an API error, without the status line and JSON around it. */
function errorText(e: Error) {
  const at = e.message.indexOf("{");
  if (at < 0) return e.message;
  try {
    const { detail } = JSON.parse(e.message.slice(at)) as { detail: unknown };
    return typeof detail === "string" ? detail : e.message;
  } catch {
    return e.message;
  }
}

function logOf(data: Submission | undefined, key: string): string {
  if (!data) return "";
  if (key === "build") return data.build.logs ?? "";
  if (key === "nop") return data.nop.logs ?? "";
  if (key === "sufficiency") {
    const second = data.sufficiency.second_opinion;
    const first = data.sufficiency.logs ?? "";
    if (!second) return first;
    const gaps = second.gaps?.length
      ? `\n\nGaps found:\n${second.gaps.map((g) => `- ${g}`).join("\n")}`
      : "";
    const answer = second.error ?? `${second.verdict || "No gap found."}${gaps}`;
    return `===== first judge =====\n${first}\n\n===== second opinion: ${second.model ?? ""} =====\n${answer}`;
  }
  if (key === "oracle")
    return data.oracle.runs
      .map((r) => `===== run ${r.index + 1} =====\n${r.logs ?? ""}`)
      .join("\n\n");
  const index = Number(key.replace("trial-", ""));
  return data.agent_trials.trials.find((t) => t.index === index)?.logs ?? "";
}

function MiniPage() {
  const { id } = Route.useParams();
  const qc = useQueryClient();
  const { theme, toggle } = useConsoleTheme();
  const [cap, setCap] = useState("");
  const [picked, setPicked] = useState<MiniOptions | null>(null);
  const [log, setLog] = useState<{ key: string; title: string } | null>(null);
  const [live, setLive] = useState<string | null>(null);
  const [wide, setWide] = useState(false);
  const searchRef = useRef<HTMLInputElement>(null);

  const mini = useQuery({
    queryKey: ["mini", id],
    queryFn: () => api.getMini(id),
    refetchInterval: (q) => (q.state.data?.state === "running" ? 3000 : 15000),
  });
  const run = mini.data;
  const running = run?.state === "running";
  const options = picked ?? run?.options;
  // Full logs are large, so they are read only once one is open.
  const full = useQuery({
    queryKey: ["submission", id],
    queryFn: () => api.getSubmission(id),
    enabled: !!log,
    refetchInterval: log && running ? 5000 : false,
  });

  const refresh = () => qc.invalidateQueries({ queryKey: ["mini", id] });
  const capValue = cap.trim() ? Number(cap) : undefined;
  const capBad = capValue !== undefined && !(capValue > 0);
  const start = useMutation({
    mutationFn: (fresh: boolean) => api.startMini(id, options!, fresh, capValue),
    onSuccess: () => {
      setPicked(null);
      void refresh();
    },
  });
  const stop = useMutation({
    mutationFn: () => api.cancelMini(id),
    onSuccess: refresh,
    onError: (e: Error) => toast.error(`Could not stop: ${e.message}`),
  });

  if (!run || !options)
    return (
      <div className="console min-h-screen p-6 text-[13px]" data-theme={theme}>
        {mini.error ? (
          <>
            <p className="text-fail">Could not load this task: {(mini.error as Error).message}</p>
            <ConsoleButton className="mt-3" onClick={() => mini.refetch()}>
              Try again
            </ConsoleButton>
          </>
        ) : (
          <p className="flex items-center gap-2 text-ink-3">
            <Spinner /> Loading
          </p>
        )}
      </div>
    );

  const head = headline(run);
  const changed = !same(options, run.options);
  const label = (agent: string) =>
    run.choices.harnesses.find((h) => h.key === agent)?.label ?? agent;
  const incomplete = [options.judge, options.second, ...options.agents].some(
    (p) => p && !p.model.trim(),
  );
  const liveStage = run.trials.some((t) => t.result === "running")
    ? "agent_trials"
    : run.gates.find((g) => g.state === "running")?.key;
  const boxStage = liveStage ?? (run.trials.length ? "agent_trials" : undefined);
  const openLog = (key: string, title: string) => {
    setLive(null);
    setLog({ key, title });
  };
  const askStart = (fresh: boolean) => {
    const text = `This runs ${options.agents.map((a) => `${label(a.agent)} (${shortModel(a.model)}, ${a.effort})`).join(" and ")} with ${
      capValue ? `a cap of $${capValue} per agent run` : "no cost cap"
    }. Start?`;
    if (window.confirm(text)) start.mutate(fresh);
  };
  const pane = log || (live && boxStage);

  return (
    <div
      className="console grid h-screen grid-rows-[48px_minmax(0,1fr)] overflow-hidden text-[13px] leading-[1.45]"
      data-theme={theme}
    >
      <header className="flex min-w-0 items-center gap-3 border-b px-4">
        <span className="min-w-0 truncate text-ink-3">
          <Link to="/" className="hover:text-ink">
            Submissions
          </Link>
          &nbsp;&nbsp;/&nbsp;&nbsp;
          <b className="font-semibold text-ink">{run.task_name || "Untitled task"}</b>
        </span>
        <span className="font-mono text-[11px] text-ink-4" title={id}>
          {id.slice(0, 8)}
        </span>
        <span className="flex-1" />
        <Link
          to="/submissions/$id"
          params={{ id }}
          className="whitespace-nowrap text-xs text-ink-3 hover:text-ink"
        >
          All checks
        </Link>
        <ConsoleButton onClick={toggle}>{theme === "dark" ? "Light" : "Dark"}</ConsoleButton>
      </header>

      <div
        className={cn(
          "relative grid min-h-0",
          pane && !wide && "lg:grid-cols-[minmax(0,1fr)_minmax(420px,48%)]",
        )}
      >
        <main className={cn("min-h-0 overflow-auto", pane && (wide ? "hidden" : "max-lg:hidden"))}>
          <div className="mx-auto max-w-[760px] px-6 pb-16 pt-6">
            <h1 className="flex items-center gap-2.5 text-[22px] font-semibold leading-tight tracking-tight">
              <StatusGlyph state={head.state} />
              {head.title}
            </h1>
            <p className="mt-1 whitespace-pre-line text-ink-3 [overflow-wrap:anywhere]">
              {head.detail}
            </p>

            <div className="mt-4 flex flex-wrap items-center gap-2">
              {running ? (
                <ConsoleButton onClick={() => stop.mutate()} disabled={stop.isPending}>
                  {stop.isPending ? "Stopping…" : "Stop"}
                </ConsoleButton>
              ) : (
                <>
                  {(!run.decision || changed) && (
                    <button
                      type="button"
                      onClick={() => askStart(false)}
                      disabled={start.isPending || incomplete || capBad}
                      className="inline-flex h-7 items-center rounded-md bg-ink px-2.5 text-xs font-semibold text-bench active:scale-[0.97] disabled:opacity-40"
                    >
                      {run.state === "not-run"
                        ? "Run"
                        : changed
                          ? "Run with these settings"
                          : "Run again"}
                    </button>
                  )}
                  {run.trials.length > 0 && (
                    <ConsoleButton
                      onClick={() => askStart(true)}
                      disabled={start.isPending || incomplete || capBad}
                      title="Passed gates are kept. Both agents run again and the earlier results stop counting."
                    >
                      Repeat both agents
                    </ConsoleButton>
                  )}
                  <label className="ml-1 flex items-center gap-1.5 text-xs text-ink-3">
                    Cap per agent run $
                    <input
                      value={cap}
                      onChange={(e) => setCap(e.target.value)}
                      inputMode="decimal"
                      placeholder="none"
                      aria-invalid={capBad}
                      className={cn(
                        "h-7 w-16 rounded-md border border-rule-strong bg-well px-2 font-mono text-xs text-ink placeholder:text-ink-4",
                        capBad && "border-fail",
                      )}
                    />
                  </label>
                </>
              )}
            </div>
            {start.error && (
              <p role="alert" className="mt-3 rounded-md bg-fail-soft px-3 py-2">
                Could not start: {errorText(start.error as Error)}
              </p>
            )}

            {!running && (
              <Settings
                run={run}
                value={options}
                onChange={(next) => {
                  start.reset();
                  setPicked(next);
                }}
              />
            )}

            <h2 className="mb-1.5 mt-7 text-[11px] font-semibold uppercase tracking-wider text-ink-3">
              Gates
            </h2>
            <ol className="divide-y rounded-md border bg-plate">
              {run.gates.map((g) => (
                <li key={g.key}>
                  <Line
                    state={GATE_STATE[g.state] ?? "idle"}
                    name={g.label}
                    note={
                      g.reason ?? g.note ?? (g.key === "oracle" ? "One solution, three runs" : "")
                    }
                    disabled={g.state === "not-run"}
                    selected={log?.key === g.key}
                    onClick={() => openLog(g.key, g.label)}
                  />
                </li>
              ))}
            </ol>

            <h2 className="mb-1.5 mt-6 text-[11px] font-semibold uppercase tracking-wider text-ink-3">
              Agent trials
            </h2>
            <ol className="divide-y rounded-md border bg-plate">
              {options.agents.map((a, slot) =>
                run.trials.some((t) => t.slot === slot && !t.tiebreak) ? null : (
                  <li key={slot}>
                    <Line
                      state="idle"
                      name={label(a.agent)}
                      model={`${shortModel(a.model)} · ${a.effort}`}
                      disabled
                    />
                  </li>
                ),
              )}
              {run.trials.map((t) => (
                <li key={t.run_index}>
                  <Line
                    state={TRIAL_STATE[t.result]}
                    name={`${t.label}${t.tiebreak ? ", second run" : ""}`}
                    model={`${shortModel(t.model)} · ${t.effort}`}
                    note={[
                      TRIAL_WORD[t.result],
                      minutes(t),
                      t.cost_usd != null ? `$${t.cost_usd.toFixed(2)}` : "",
                    ]
                      .filter(Boolean)
                      .join(" · ")}
                    selected={log?.key === `trial-${t.run_index}`}
                    onClick={() => openLog(`trial-${t.run_index}`, `${t.label} log`)}
                  />
                  {t.notes.map((n) => (
                    <p key={n} className="px-3 pb-2 pl-[38px] text-xs text-look">
                      {n}
                    </p>
                  ))}
                </li>
              ))}
            </ol>
            <p className="mt-2 text-xs text-ink-4">
              Both fail: submit. Both solve it: too easy. A split runs the agent that solved it once
              more, and that run decides.
            </p>

            {boxStage && (
              <LiveBox
                id={id}
                stage={boxStage}
                running={!!running}
                watching={live}
                onWatch={(path) => {
                  setLog(null);
                  setLive(path);
                }}
              />
            )}
          </div>
        </main>

        {log && (
          <LogViewer
            key={log.key}
            title={log.title}
            log={full.data ? logOf(full.data, log.key) || "No log yet." : "Loading…"}
            wide={wide}
            searchRef={searchRef}
            onWide={() => setWide(!wide)}
            onClose={() => {
              setLog(null);
              setWide(false);
            }}
          />
        )}
        {!log && live && boxStage && (
          <LiveLogViewer
            id={id}
            stage={boxStage}
            path={live}
            running={!!running}
            wide={wide}
            onPick={setLive}
            onWide={() => setWide(!wide)}
            onClose={() => {
              setLive(null);
              setWide(false);
            }}
          />
        )}
      </div>
    </div>
  );
}

function Line({
  state,
  name,
  model,
  note,
  disabled,
  selected,
  onClick,
}: {
  state: State;
  name: string;
  model?: string;
  note?: string;
  disabled?: boolean;
  selected?: boolean;
  onClick?: () => void;
}) {
  return (
    <button
      type="button"
      disabled={disabled}
      onClick={onClick}
      title={disabled ? undefined : "Open the log"}
      className={cn(
        "flex min-h-11 w-full items-center gap-3 px-3 py-2 text-left enabled:hover:bg-raised",
        selected && "bg-raised",
      )}
    >
      <StatusGlyph state={state} />
      <span className="shrink-0 font-medium text-ink">{name}</span>
      {model && <span className="shrink-0 font-mono text-[11px] text-ink-4">{model}</span>}
      <span className="min-w-0 flex-1 truncate text-right text-xs text-ink-3" title={note}>
        {note}
      </span>
    </button>
  );
}

const FIELD =
  "h-7 min-w-0 rounded-md border border-rule-strong bg-well px-1.5 text-xs text-ink focus:outline-none focus-visible:border-live";
const OTHER = "other";

/** Who judges and who runs. Starts at the last run's picks, or the defaults. */
function Settings({
  run,
  value,
  onChange,
}: {
  run: MiniRun;
  value: MiniOptions;
  onChange: (next: MiniOptions) => void;
}) {
  const { harnesses, judges, efforts } = run.choices;
  // Part of the pickers' keys, so a reset also closes their "Other model…" boxes.
  const [resets, setResets] = useState(0);
  const setAgent = (slot: number, patch: Partial<MiniOptions["agents"][number]>) =>
    onChange({
      ...value,
      agents: value.agents.map((a, i) => (i === slot ? { ...a, ...patch } : a)),
    });
  return (
    <section className="mt-7" aria-label="Models">
      <div className="mb-1.5 flex items-center gap-2">
        <h2 className="flex-1 text-[11px] font-semibold uppercase tracking-wider text-ink-3">
          Models
        </h2>
        {!same(value, run.defaults) && (
          <button
            type="button"
            onClick={() => {
              onChange(run.defaults);
              setResets(resets + 1);
            }}
            className="text-xs text-ink-3 hover:text-ink"
          >
            Reset to defaults
          </button>
        )}
      </div>
      <div key={resets} className="divide-y rounded-md border bg-plate">
        <SettingRow name="Sufficiency judge">
          <ModelPicker
            label="Sufficiency judge"
            models={judges}
            efforts={efforts}
            value={value.judge}
            onChange={(judge) => onChange({ ...value, judge })}
          />
        </SettingRow>
        <SettingRow name="If it fails, ask">
          <ModelPicker
            label="Second opinion"
            models={judges}
            efforts={efforts}
            value={value.second}
            onChange={(second) => onChange({ ...value, second })}
            onNone={() => onChange({ ...value, second: null })}
            fallbackEffort={run.defaults.second?.effort}
          />
        </SettingRow>
        {value.agents.map((a, slot) => (
          <SettingRow
            key={slot}
            name={
              <select
                value={a.agent}
                aria-label={`Agent ${slot + 1} harness`}
                onChange={(e) => {
                  const agent = e.target.value;
                  const models = harnesses.find((h) => h.key === agent)?.models ?? [];
                  setAgent(slot, {
                    agent,
                    model: models.includes(a.model) ? a.model : (models[0] ?? a.model),
                  });
                }}
                className={cn(FIELD, "w-full")}
              >
                {harnesses.map((h) => (
                  <option key={h.key} value={h.key}>
                    {h.label}
                  </option>
                ))}
              </select>
            }
          >
            <ModelPicker
              key={a.agent}
              label={`Agent ${slot + 1}`}
              models={harnesses.find((h) => h.key === a.agent)?.models ?? []}
              efforts={efforts}
              value={a}
              onChange={(pick) => setAgent(slot, pick)}
            />
          </SettingRow>
        ))}
      </div>
    </section>
  );
}

function SettingRow({ name, children }: { name: React.ReactNode; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-[136px_minmax(0,1fr)] items-center gap-3 px-3 py-2">
      <span className="text-xs text-ink-2">{name}</span>
      <div className="flex min-w-0 gap-2">{children}</div>
    </div>
  );
}

function ModelPicker({
  label,
  models,
  efforts,
  value,
  onChange,
  onNone,
  fallbackEffort = "medium",
}: {
  label: string;
  models: string[];
  efforts: string[];
  value: MiniPick | null;
  onChange: (pick: MiniPick) => void;
  onNone?: () => void;
  fallbackEffort?: string;
}) {
  // A model that is not in the list is typed; "typing" keeps the box open while it is still empty.
  const [typing, setTyping] = useState(false);
  const custom = !!value && (typing || !models.includes(value.model));
  const effort = value?.effort ?? fallbackEffort;
  return (
    <>
      <select
        value={!value ? "" : custom ? OTHER : value.model}
        aria-label={`${label} model`}
        onChange={(e) => {
          const model = e.target.value;
          setTyping(model === OTHER);
          if (!model) onNone?.();
          else onChange({ model: model === OTHER ? "" : model, effort });
        }}
        className={cn(FIELD, custom ? "w-32" : "flex-1")}
      >
        {onNone && <option value="">Nobody (no second opinion)</option>}
        {models.map((m) => (
          <option key={m} value={m}>
            {shortModel(m)}
          </option>
        ))}
        <option value={OTHER}>Other model…</option>
      </select>
      {custom && (
        <input
          value={value.model}
          onChange={(e) => onChange({ model: e.target.value.trim(), effort })}
          placeholder="provider/model"
          aria-label={`${label} model name`}
          className={cn(FIELD, "flex-1 font-mono")}
        />
      )}
      {value && (
        <select
          value={effort}
          aria-label={`${label} reasoning`}
          onChange={(e) => onChange({ model: value.model, effort: e.target.value })}
          className={cn(FIELD, "w-24")}
        >
          {efforts.map((x) => (
            <option key={x} value={x}>
              {x}
            </option>
          ))}
        </select>
      )}
    </>
  );
}
