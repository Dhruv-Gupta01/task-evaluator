import { useEffect, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { toast } from "sonner";
import { api, type PipelineOptions, type PipelineStage } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { NumberField } from "@/components/NumberField";
import { RunGroupsPanel } from "@/components/RunGroupsPanel";

const MARK: Record<PipelineStage["state"], { icon: string; tone: string; text: string }> = {
  waiting: { icon: "○", tone: "text-muted-foreground", text: "waiting" },
  "not-run": { icon: "○", tone: "text-muted-foreground", text: "not run" },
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

function took(stage: PipelineStage) {
  if (!stage.started_at) return "";
  const end = stage.finished_at ? new Date(stage.finished_at).getTime() : Date.now();
  const s = Math.max(0, Math.round((end - new Date(stage.started_at).getTime()) / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

export function PipelinePanel({ id, onChange }: { id: string; onChange: () => void }) {
  const query = useQuery({
    queryKey: ["pipeline", id],
    queryFn: () => api.pipeline(id),
    refetchInterval: (q) => (q.state.data?.state === "running" ? 3000 : 15000),
  });
  const slots = useQuery({
    queryKey: ["container-slots"],
    queryFn: api.containerSlots,
    refetchInterval: 5000,
    enabled: query.data?.state === "running",
  });
  const [options, setOptions] = useState<PipelineOptions | null>(null);
  const [name, setName] = useState("");
  const [reason, setReason] = useState("");
  const data = query.data;
  const chosen = options ?? data?.options;

  // the stage cards below are a separate query: refresh them whenever a stage changes state
  const signature = [...(data?.stages ?? []), ...(data?.groups ?? []).flatMap((g) => g.stages)]
    .map((s) => s.state)
    .join();
  useEffect(() => {
    onChange();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [signature]);

  const act = useMutation({
    mutationFn: (what: "start" | "resume" | "continue" | "cancel") =>
      what === "start"
        ? api.pipelineStart(id, chosen!)
        : what === "resume"
          ? api.pipelineResume(id)
          : what === "continue"
            ? api.pipelineContinue(id, name, reason)
            : api.pipelineCancel(id),
    onSuccess: () => {
      void query.refetch();
      onChange();
    },
    onError: (e: Error) => toast.error(e.message),
  });

  if (!data || !chosen) return null;
  // A backend with the five group buttons; the panel below is for an older backend, which would
  // ignore a group and run everything.
  if (data.groups)
    return <RunGroupsPanel id={id} data={{ ...data, groups: data.groups }} onChange={onChange} />;
  const running = data.state === "running";
  const set = (patch: Partial<PipelineOptions>) => setOptions({ ...chosen, ...patch });
  const label = (key: string) => data.stages.find((s) => s.key === key)?.label ?? key;

  return (
    <section className="space-y-3 rounded-lg border p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="font-semibold">Run all checks</h2>
          <p className="text-xs text-muted-foreground">
            Checks without a model first, then the ones that use one. The first red check stops the
            run; amber ones are noted and it carries on. (The running backend is older than the
            group buttons; restart it from this branch to get them.)
          </p>
        </div>
        <div className="text-sm">
          <span className="font-medium">{STATE_TEXT[data.state]}</span>
          {running && slots.data && (
            <span className="ml-2 text-xs text-muted-foreground">
              containers {slots.data.in_use}/{slots.data.max_containers} · {slots.data.waiting}{" "}
              waiting
            </span>
          )}
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
        {(
          [
            ["include_cheat", "Cheat tiers and trial"],
            ["include_agent_trials", "Agent Trials"],
            ["include_hash_proof", "Hash Proof (slow)"],
          ] as const
        ).map(([key, text]) => (
          <label key={key} className="flex items-center gap-1.5">
            <input
              type="checkbox"
              checked={chosen[key]}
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

      <div className="flex flex-wrap gap-2">
        <Button onClick={() => act.mutate("start")} disabled={running || act.isPending}>
          {data.state === "not-run" ? "Run all" : "Run all again"}
        </Button>
        {["stopped", "cancelled", "interrupted"].includes(data.state) && (
          <Button variant="outline" onClick={() => act.mutate("resume")} disabled={act.isPending}>
            Resume
          </Button>
        )}
        {running && (
          <Button variant="outline" onClick={() => act.mutate("cancel")} disabled={act.isPending}>
            Cancel
          </Button>
        )}
      </div>

      {data.state === "stopped" && data.stop && (
        <div className="space-y-2 rounded-md border border-red-500/30 bg-red-500/10 p-3 text-sm">
          <ul className="space-y-1">
            {data.stop.stages.map((key) => (
              <li key={key}>
                <span className="font-medium">{label(key)}</span>: {data.stop!.reasons[key]}
              </li>
            ))}
          </ul>
          {data.stop.stages.includes("ai_judge_review") ? (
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
          <div
            className={`flex flex-wrap items-center gap-2 ${
              data.stop.stages.includes("ai_judge_review") ? "hidden" : ""
            }`}
          >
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
              onClick={() => act.mutate("continue")}
            >
              Continue anyway
            </Button>
          </div>
        </div>
      )}

      {data.stages.length > 0 && (
        <div className="grid gap-4 md:grid-cols-3">
          {[1, 2, 3].map((phase) => (
            <div key={phase}>
              <div className="mb-1 text-xs font-medium uppercase text-muted-foreground">
                {phase === 1
                  ? "Phase 1 · no model"
                  : phase === 2
                    ? "Phase 2 · model"
                    : "Last · no model"}
              </div>
              <ul className="space-y-0.5 text-sm">
                {data.stages
                  .filter((s) => s.phase === phase)
                  .map((s) => (
                    <li key={s.key}>
                      <div className="flex items-center gap-2">
                        <span className={`w-3 text-center ${MARK[s.state].tone}`}>
                          {MARK[s.state].icon}
                        </span>
                        <span className="flex-1">{s.label}</span>
                        <span className={`text-xs ${MARK[s.state].tone}`}>
                          {MARK[s.state].text}
                        </span>
                        <span className="w-12 text-right text-xs text-muted-foreground">
                          {took(s)}
                        </span>
                      </div>
                      {s.reason && (s.state === "amber" || s.state === "failed") && (
                        <div className="ml-5 text-xs text-muted-foreground">{s.reason}</div>
                      )}
                    </li>
                  ))}
              </ul>
            </div>
          ))}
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
