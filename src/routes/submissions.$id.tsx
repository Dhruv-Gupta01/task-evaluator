// The submission page ("run console"). Its run controls and result views are the same ones the
// older card layout at /classic/$id uses (components/stages).
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { createFileRoute, Link } from "@tanstack/react-router";
import { useEffect, useMemo, useRef, useState } from "react";

import { LiveLogViewer } from "@/components/console/LiveLog";
import { LogViewer } from "@/components/console/LogViewer";
import { ConsoleButton, FILL, Spinner } from "@/components/console/primitives";
import { StageDetail } from "@/components/console/StageDetail";
import {
  groupStages,
  ProgressGauge,
  StageRail,
  type RailOrder,
  type RailPage,
} from "@/components/console/StageNav";
import { PipelinePanel } from "@/components/PipelinePanel";
import { useStageSections, type StageSection } from "@/components/stages/useStageSections";
import { ChangesBanner, CostCard, useCost } from "@/components/stages/views";
import { api } from "@/lib/api";
import { useConsoleTheme } from "@/lib/console/theme";
import { buildStages, hasActiveWork, verdict, type Stage, type State } from "@/lib/console/stages";
import { cn } from "@/lib/utils";

interface ConsoleSearch {
  stage?: string;
  run?: number;
  log?: boolean;
  live?: string;
}

export const Route = createFileRoute("/submissions/$id")({
  validateSearch: (search: Record<string, unknown>): ConsoleSearch => ({
    stage: typeof search.stage === "string" ? search.stage : undefined,
    run:
      Number.isInteger(Number(search.run)) && search.run !== undefined
        ? Number(search.run)
        : undefined,
    log: search.log === true || search.log === "true" || undefined,
    live: typeof search.live === "string" && search.live ? search.live : undefined,
  }),
  head: ({ params }) => ({
    meta: [
      { title: `Submission ${params.id.slice(0, 8)} — Task Eval` },
      { name: "robots", content: "noindex" },
    ],
  }),
  component: RunConsole,
});

const PIPELINE_STATE: Record<string, State> = {
  "not-run": "idle",
  running: "live",
  stopped: "fail",
  done: "pass",
  cancelled: "look",
  interrupted: "look",
};

function RunConsole() {
  const { id } = Route.useParams();
  const search = Route.useSearch();
  const navigate = Route.useNavigate();
  const { theme, toggle } = useConsoleTheme();
  const [order, setOrder] = useState<RailOrder>("status");
  const [wide, setWide] = useState(false);
  const searchRef = useRef<HTMLInputElement>(null);

  const submission = useQuery({
    queryKey: ["submission", id],
    queryFn: () => api.getSubmission(id),
    refetchInterval: (q) => (!q.state.data || hasActiveWork(q.state.data) ? 2500 : 15000),
  });
  const pipeline = useQuery({
    queryKey: ["pipeline", id],
    queryFn: () => api.pipeline(id),
    // Quick while the pipeline runs or any single check is running, so a second opinion run from its own card
    // shows on the Run checks page as soon as it ends.
    refetchInterval: (q) =>
      q.state.data?.state === "running" || (submission.data && hasActiveWork(submission.data))
        ? 3000
        : 15000,
  });
  const changes = useQuery({
    queryKey: ["changes", id],
    queryFn: () => api.changes(id),
    staleTime: 60_000,
    retry: false,
  });

  const versions = useQuery({
    queryKey: ["versions"],
    queryFn: () => api.versions(),
    staleTime: 5 * 60 * 1000,
    retry: false,
  });
  const { data: cost } = useCost(id);

  const qc = useQueryClient();
  // Any individual run (a check, a second opinion) also refreshes the Run checks page and the task list.
  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: ["pipeline", id] });
    void qc.invalidateQueries({ queryKey: ["submissions"] });
    return qc.invalidateQueries({ queryKey: ["submission", id] });
  };
  const data = submission.data;
  // Holds every run option (models, caps, repeats), so choices survive moving between stages.
  const { sections, mEvidence } = useStageSections(id, data, invalidate);
  const stages = useMemo(
    () => (data ? buildStages(data, pipeline.data) : []),
    [data, pipeline.data],
  );

  // Until the reader picks a stage, show what is running, else the first problem.
  const fallback = useRef<string>(undefined);
  if (!fallback.current && stages.length) {
    fallback.current = (
      stages.find((s) => s.state === "live") ??
      stages.find((s) => s.state === "fail") ??
      stages.find((s) => s.state === "look") ??
      stages[0]
    ).key;
  }
  const stage: Stage | undefined =
    stages.find((s) => s.key === search.stage) ?? stages.find((s) => s.key === fallback.current);

  const view = ["pipeline", "cost", "changes"].find((v) => v === search.stage);
  const current = view ?? stage?.key ?? "";
  const openRun = view ? null : (search.run ?? null);
  const live = view ? null : (search.live ?? null);
  const log =
    view || live
      ? null
      : openRun != null
        ? stage?.runs[openRun]?.log
        : search.log
          ? stage?.log
          : null;
  const logTitle = stage
    ? openRun != null
      ? `${stage.label} · ${stage.runs[openRun]?.name}`
      : stage.label
    : "";

  const show = (next: ConsoleSearch) => navigate({ search: next, replace: true });
  const select = (key: string) => {
    setWide(false);
    show({ stage: key });
  };
  const closeLog = () => {
    setWide(false);
    show({ stage: current });
  };

  // j / k walk the rail, f jumps between problems, / searches the log, Esc closes it.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      // An open dropdown or tooltip handles its own keys and marks Escape as used.
      if (e.metaKey || e.ctrlKey || e.altKey || e.defaultPrevented || !stage) return;
      if (e.key === "Escape") {
        (document.activeElement as HTMLElement | null)?.blur();
        closeLog();
        return;
      }
      const typing = "input, textarea, select, [role=combobox], [role=listbox], [role=option]";
      if (e.target instanceof HTMLElement && e.target.closest(typing)) return;
      if (e.key === "/" && log) {
        e.preventDefault();
        searchRef.current?.focus();
      } else if (e.key === "j" || e.key === "k") {
        const keys = groupStages(stages, order).flatMap(([, list]) => list.map((s) => s.key));
        const at = keys.indexOf(current) + (e.key === "j" ? 1 : -1);
        select(keys[(at + keys.length) % keys.length]);
      } else if (e.key === "f") {
        const keys = stages
          .filter((s) => s.state === "fail" || s.state === "look")
          .map((s) => s.key);
        if (keys.length) select(keys[(keys.indexOf(current) + 1) % keys.length]);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  if (!data || !stage || !sections) {
    return (
      <div className="console grid h-screen place-items-center text-[13px]" data-theme={theme}>
        {submission.error ? (
          <div className="text-center">
            <p className="text-fail">Could not load this submission: {submission.error.message}</p>
            <ConsoleButton className="mt-3" onClick={() => submission.refetch()}>
              Try again
            </ConsoleButton>
          </div>
        ) : (
          <p className="flex items-center gap-2 text-ink-3">
            <Spinner /> Loading submission
          </p>
        )}
      </div>
    );
  }

  const { headline, detail } = verdict(stages);
  const running = stages.filter((s) => s.state === "live");
  const against = changes.data?.against && changes.data.counts ? changes.data : null;
  const testsRemoved = against?.tests_removed_count ?? 0;
  const changeWarnings = [
    ...(testsRemoved
      ? [
          `${testsRemoved} test${testsRemoved > 1 ? "s were" : " was"} removed since the earlier upload.`,
        ]
      : []),
    ...(against?.version?.warnings ?? []),
  ];
  const section = (sections as Record<string, StageSection>)[stage.key];
  const spent = cost?.by_card.find((c) => c.card === section?.title)?.cost_usd;
  const total = cost?.by_card.reduce((sum, c) => sum + c.cost_usd, 0);
  const pages: RailPage[] = [
    {
      key: "pipeline",
      label: "Run checks",
      state: PIPELINE_STATE[pipeline.data?.state ?? "not-run"] ?? "idle",
      short: "",
    },
    { key: "cost", label: "Cost", state: "idle", short: total ? `$${total.toFixed(2)}` : "" },
  ];

  return (
    <div
      className="console grid h-screen grid-rows-[48px_auto_minmax(0,1fr)_32px] overflow-hidden text-[13px] leading-[1.45]"
      data-theme={theme}
    >
      <header className="flex min-w-0 items-center gap-3 border-b px-4">
        <span className="min-w-0 truncate text-ink-3">
          <Link to="/" className="hover:text-ink">
            Submissions
          </Link>
          &nbsp;&nbsp;/&nbsp;&nbsp;
          <b className="font-semibold text-ink">{data.task_name || "Untitled task"}</b>
        </span>
        <span className="font-mono text-[11px] text-ink-4" title={data.id}>
          {data.id.slice(0, 8)}
        </span>
        <span className="hidden text-xs text-ink-4 lg:inline">
          uploaded {new Date(data.uploaded_at).toLocaleString()}
        </span>
        <span className="flex-1" />
        <Link
          to="/classic/$id"
          params={{ id }}
          className="whitespace-nowrap text-xs text-ink-3 hover:text-ink"
        >
          Classic page
        </Link>
        <ConsoleButton onClick={toggle}>{theme === "dark" ? "Light" : "Dark"}</ConsoleButton>
        <ConsoleButton onClick={() => mEvidence.mutate()} disabled={mEvidence.isPending}>
          {mEvidence.isPending ? "Preparing…" : "Download evidence"}
        </ConsoleButton>
        <button
          type="button"
          onClick={() => select("pipeline")}
          className="inline-flex h-7 items-center whitespace-nowrap rounded-md bg-ink px-2.5 text-xs font-semibold text-bench active:scale-[0.97]"
        >
          Run checks
        </button>
      </header>

      <section className="border-b px-4 pb-3 pt-4">
        <h1 className="text-balance text-[22px] font-semibold leading-tight tracking-tight">
          {headline}
        </h1>
        <p className="mt-0.5 text-ink-3">
          {detail}
          {against && (
            <>
              {" "}
              <button
                type="button"
                onClick={() => select("changes")}
                className="underline decoration-rule-strong underline-offset-2 hover:text-ink"
              >
                Compared with {against.against!.slice(0, 8)}:{" "}
                {against.counts!.changed + against.counts!.added + against.counts!.removed} files
                differ.
              </button>
            </>
          )}
        </p>
        {changeWarnings.length > 0 && (
          <p className="mt-2 whitespace-pre-line rounded-md bg-look-soft px-3 py-2">
            {changeWarnings.join("\n")}
          </p>
        )}
        {data.checksum.consistent === false && (
          <p className="mt-2 rounded-md bg-fail-soft px-3 py-2">
            <b>Task version mismatch:</b> {data.checksum.mismatched.join(", ")} ran against a
            different copy of the task. Re-run them before trusting these results.
          </p>
        )}
        {data.files_ready !== true && (
          <p className="mt-2 rounded-md border px-3 py-2">
            Start with{" "}
            <button
              type="button"
              onClick={() => select("build")}
              className="font-semibold underline"
            >
              Validate &amp; Build
            </button>
            . Until the zip is unpacked, most checks stay greyed out.
          </p>
        )}
        <ProgressGauge stages={stages} selected={current} onSelect={select} />
      </section>

      <div
        className={cn(
          "relative grid min-h-0",
          !log && !live
            ? "grid-cols-[248px_minmax(0,1fr)]"
            : wide
              ? "grid-cols-[248px_minmax(0,1fr)]"
              : "grid-cols-[248px_minmax(0,1fr)] xl:grid-cols-[248px_minmax(0,1fr)_minmax(420px,46%)]",
        )}
      >
        <StageRail
          pages={pages}
          stages={stages}
          selected={current}
          order={order}
          onOrder={setOrder}
          onSelect={select}
        />
        {/* Stays mounted so the options typed into it are kept. */}
        <div
          className={cn(
            "run-options min-h-0 overflow-auto px-6 pb-12 pt-5",
            view !== "pipeline" && "hidden",
          )}
        >
          <PipelinePanel id={id} onChange={invalidate} />
        </div>
        {(view === "cost" || view === "changes") && (
          <div className="min-h-0 overflow-auto px-6 pb-12 pt-5">
            {view === "cost" ? (
              <CostCard cost={cost} />
            ) : against ? (
              <ChangesBanner changes={against} />
            ) : (
              <p className="text-ink-3">There is no earlier upload of this task to compare with.</p>
            )}
          </div>
        )}
        {!view && (
          <StageDetail
            key={stage.key}
            stage={stage}
            section={section}
            spent={spent}
            meta={stage.key === "build" ? (data.build.image_tag ?? undefined) : undefined}
            openRun={openRun}
            onOpenRun={(run) => show({ stage: stage.key, run })}
            onOpenLog={() => show({ stage: stage.key, log: true })}
            live={{
              id,
              watching: live,
              onWatch: (path) => show({ stage: stage.key, live: path }),
            }}
          />
        )}
        {live && (
          <div
            className={cn(
              "z-20 grid min-h-0 min-w-0",
              wide
                ? "absolute inset-y-0 left-[248px] right-0"
                : "absolute inset-y-0 right-0 w-[min(640px,94vw)] shadow-2xl xl:static xl:w-auto xl:shadow-none",
            )}
          >
            <LiveLogViewer
              key={live}
              id={id}
              stage={stage.key}
              path={live}
              running={stage.state === "live"}
              wide={wide}
              onPick={(path) => show({ stage: stage.key, live: path })}
              onWide={() => setWide(!wide)}
              onClose={closeLog}
            />
          </div>
        )}
        {log && (
          <div
            className={cn(
              "z-20 grid min-h-0 min-w-0",
              wide
                ? "absolute inset-y-0 left-[248px] right-0"
                : "absolute inset-y-0 right-0 w-[min(640px,94vw)] shadow-2xl xl:static xl:w-auto xl:shadow-none",
            )}
          >
            <LogViewer
              key={`${stage.key}-${openRun}`}
              title={logTitle}
              log={log}
              wide={wide}
              searchRef={searchRef}
              onWide={() => setWide(!wide)}
              onClose={closeLog}
            />
          </div>
        )}
      </div>

      <footer className="flex items-center gap-3 overflow-hidden whitespace-nowrap border-t bg-plate px-4 text-xs text-ink-3">
        {running.length ? (
          running.map((s) => (
            <button
              key={s.key}
              type="button"
              onClick={() => select(s.key)}
              className="flex items-center gap-2 hover:text-ink"
            >
              <Spinner />
              <b className="font-medium text-ink">{s.label}</b>
              {s.short && <span className="font-mono">{s.short}</span>}
              <span className="flex gap-[3px]">
                {s.runs.map((r, i) => (
                  <i key={i} className={cn("h-1.5 w-4 rounded-sm", FILL[r.state])} />
                ))}
              </span>
            </button>
          ))
        ) : (
          <b className="font-medium text-ink">Nothing running</b>
        )}
        <span className="flex-1" />
        {submission.isError && (
          <span className="text-fail">Connection lost, showing the last data</span>
        )}
        {versions.data && (
          <span
            className={cn(
              "hidden font-mono text-[11px] xl:inline",
              versions.data.harbor.worker_supported === false ? "text-look" : "text-ink-4",
            )}
            title={versions.data.notes.join("\n")}
          >
            Harbor {versions.data.harbor.version} · Reward Kit{" "}
            {versions.data.reward_kit.pinned_version}
          </span>
        )}
        <span className="hidden lg:inline">
          <Key>j</Key> <Key>k</Key> stages · <Key>f</Key> next problem · <Key>/</Key> search log ·{" "}
          <Key>esc</Key> close
        </span>
      </footer>
    </div>
  );
}

function Key({ children }: { children: string }) {
  return (
    <kbd className="rounded border border-rule-strong px-1 font-mono text-[11px]">{children}</kbd>
  );
}
