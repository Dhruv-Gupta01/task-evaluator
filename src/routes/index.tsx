// The submissions list: one row per task (its newest upload), older uploads folded under it.
import { useEffect, useMemo, useRef, useState } from "react";
import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";

import { IdeaReviewCard } from "@/components/IdeaReviewCard";
import { ConsoleButton, FILL, Spinner, StatusGlyph, TEXT } from "@/components/console/primitives";
import { api, type StageStatus, type SubmissionListItem } from "@/lib/api";
import { STATE_WORD, type State } from "@/lib/console/stages";
import { useConsoleTheme } from "@/lib/console/theme";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/")({
  head: () => ({
    meta: [
      { title: "Submissions — Task Eval" },
      { name: "description", content: "Upload tasks and run evaluation stages." },
    ],
  }),
  component: SubmissionsPage,
});

const COLUMNS: { key: keyof SubmissionListItem; label: string; name: string }[] = [
  { key: "build_status", label: "Bld", name: "Validate & Build" },
  { key: "oracle_status", label: "Orc", name: "Oracle" },
  { key: "nop_status", label: "Nop", name: "Nop" },
  { key: "sufficiency_status", label: "Suf", name: "Instruction Sufficiency" },
];
// Agent Trials, the fifth gate, is the verdict: two agents failing is the good outcome, not a red mark.
const VERDICT: Record<string, { word: string; state: State }> = {
  submit: { word: "Submit", state: "pass" },
  easy: { word: "Too easy", state: "fail" },
  split: { word: "Split", state: "look" },
  running: { word: "Running", state: "live" },
  stopped: { word: "No verdict", state: "look" },
};
const HISTORY = 14;

const TO_STATE: Record<StageStatus, State> = {
  passed: "pass",
  failed: "fail",
  running: "live",
  pending: "live",
  "not-run": "idle",
};

function overall(s: SubmissionListItem): State {
  const states = COLUMNS.map((c) => TO_STATE[s[c.key] as StageStatus]);
  if (s.mini === "running" || states.includes("live")) return "live";
  if (states.includes("fail")) return "fail";
  return s.mini ? VERDICT[s.mini].state : "idle";
}

const OVERALL_WORD: Record<State, string> = {
  pass: "submit",
  fail: "a gate failed, or too easy",
  live: "running",
  look: "no verdict",
  idle: "not run",
};

function ago(iso: string, now: number) {
  const s = Math.max(0, (now - new Date(iso).getTime()) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  if (s < 86400 * 14) return `${Math.floor(s / 86400)}d ago`;
  return new Date(iso).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

interface Task {
  name: string;
  uploads: SubmissionListItem[]; // newest first
}

function SubmissionsPage() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const { theme, toggle } = useConsoleTheme();
  const fileRef = useRef<HTMLInputElement>(null);
  const filterRef = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);
  const [filter, setFilter] = useState("");
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [idea, setIdea] = useState(false);

  const { data, isLoading, error, refetch, isFetching } = useQuery({
    queryKey: ["submissions"],
    queryFn: api.listSubmissions,
    refetchInterval: 5000,
  });

  const upload = useMutation({
    mutationFn: (file: File) => api.uploadSubmission(file),
    onSuccess: ({ id }) => {
      toast.success("Uploaded");
      void qc.invalidateQueries({ queryKey: ["submissions"] });
      void navigate({ to: "/mini/$id", params: { id } });
    },
    onError: (e: Error) => toast.error(`Upload failed: ${e.message}`),
  });

  const handleFiles = (files: FileList | null) => {
    const file = files?.[0];
    if (!file) return;
    if (!file.name.endsWith(".zip")) {
      toast.error("Upload a .zip file");
      return;
    }
    upload.mutate(file);
  };

  const tasks = useMemo<Task[]>(() => {
    const by = new Map<string, SubmissionListItem[]>();
    for (const s of data ?? []) {
      const name = s.task_name || s.id;
      by.set(name, [...(by.get(name) ?? []), s]);
    }
    return [...by]
      .map(([name, uploads]) => ({
        name,
        uploads: uploads.sort((a, b) => b.uploaded_at.localeCompare(a.uploaded_at)),
      }))
      .sort((a, b) => b.uploads[0].uploaded_at.localeCompare(a.uploads[0].uploaded_at));
  }, [data]);

  const needle = filter.trim().toLowerCase();
  const shown = needle
    ? tasks.filter(
        (t) =>
          t.name.toLowerCase().includes(needle) || t.uploads.some((u) => u.id.startsWith(needle)),
      )
    : tasks;
  const running = (data ?? []).filter((s) => overall(s) === "live").length;

  // "/" focuses the filter.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "/" || e.metaKey || e.ctrlKey || e.defaultPrevented) return;
      if (e.target instanceof HTMLElement && e.target.closest("input, textarea")) return;
      e.preventDefault();
      filterRef.current?.focus();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const flip = (name: string) => {
    const next = new Set(open);
    if (next.has(name)) next.delete(name);
    else next.add(name);
    setOpen(next);
  };
  const now = Date.now();

  return (
    <div
      className="console relative min-h-screen text-[13px] leading-[1.45]"
      data-theme={theme}
      onDragOver={(e) => {
        e.preventDefault();
        setDragging(true);
      }}
      onDragLeave={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDragging(false);
      }}
      onDrop={(e) => {
        e.preventDefault();
        setDragging(false);
        handleFiles(e.dataTransfer.files);
      }}
    >
      <header className="sticky top-0 z-10 flex h-12 items-center gap-3 border-b bg-bench px-4">
        <b className="font-semibold">Submissions</b>
        <span className="text-xs text-ink-4">
          {data
            ? `${tasks.length} tasks · ${data.length} uploads${running ? ` · ${running} running` : ""}`
            : ""}
        </span>
        <span className="flex-1" />
        <input
          ref={filterRef}
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          onKeyDown={(e) => e.key === "Escape" && (setFilter(""), e.currentTarget.blur())}
          placeholder="Filter tasks   /"
          aria-label="Filter tasks by name or upload id"
          className="h-7 w-56 rounded-md border border-rule-strong bg-well px-2.5 text-xs text-ink placeholder:text-ink-4 focus:outline-none focus-visible:border-live"
        />
        <ConsoleButton onClick={() => setIdea(!idea)} aria-expanded={idea}>
          Review an idea
        </ConsoleButton>
        <ConsoleButton onClick={toggle}>{theme === "dark" ? "Light" : "Dark"}</ConsoleButton>
        <input
          ref={fileRef}
          type="file"
          accept=".zip,application/zip"
          className="hidden"
          onChange={(e) => {
            handleFiles(e.target.files);
            e.target.value = "";
          }}
        />
        <button
          type="button"
          onClick={() => fileRef.current?.click()}
          disabled={upload.isPending}
          className="inline-flex h-7 items-center gap-2 whitespace-nowrap rounded-md bg-ink px-2.5 text-xs font-semibold text-bench active:scale-[0.97] disabled:opacity-60"
        >
          {upload.isPending && <Spinner />}
          {upload.isPending ? "Uploading" : "Upload zip"}
        </button>
      </header>

      <main className="mx-auto max-w-[1180px] px-4 pb-16 pt-5">
        {idea && (
          <div className="mb-5 [&>div]:mb-0 [&>div]:bg-plate">
            <IdeaReviewCard />
          </div>
        )}

        {isLoading ? (
          <p className="flex items-center gap-2 py-16 text-ink-3">
            <Spinner /> Loading submissions
          </p>
        ) : error ? (
          <div className="py-16">
            <p className="text-fail">Could not load submissions: {(error as Error).message}</p>
            <ConsoleButton className="mt-3" onClick={() => refetch()} disabled={isFetching}>
              Try again
            </ConsoleButton>
          </div>
        ) : !tasks.length ? (
          <button
            type="button"
            onClick={() => fileRef.current?.click()}
            className="w-full rounded-lg border border-dashed border-rule-strong py-16 text-ink-3 hover:text-ink"
          >
            No submissions yet. Drop a task zip anywhere on this page, or click to choose one.
          </button>
        ) : (
          <div role="table" aria-label="Submissions by task" className="rounded-lg border bg-plate">
            <Row head>
              <span role="columnheader" className="pl-7">
                Task
              </span>
              <span role="columnheader">Upload</span>
              <span role="columnheader">When</span>
              {COLUMNS.map((c) => (
                <span key={c.key} role="columnheader" title={c.name} className="text-center">
                  {c.label}
                </span>
              ))}
              <span role="columnheader">Verdict</span>
              <span role="columnheader" title="Every upload of the task, oldest on the left">
                History
              </span>
            </Row>
            {shown.map((t) => (
              <TaskRows
                key={t.name}
                task={t}
                open={
                  open.has(t.name) ||
                  (needle.length > 0 &&
                    t.uploads.length > 1 &&
                    t.uploads.slice(1).some((u) => u.id.startsWith(needle)))
                }
                onFlip={() => flip(t.name)}
                now={now}
              />
            ))}
            {!shown.length && <p className="px-4 py-6 text-ink-3">No task matches “{filter}”.</p>}
          </div>
        )}
        <p className="mt-3 text-xs text-ink-4">
          Drop a task zip anywhere on this page to upload it. A task qualifies when Build, Oracle,
          Nop and Sufficiency pass and neither Claude Code nor Codex solves it.
        </p>
      </main>

      {dragging && (
        <div className="pointer-events-none fixed inset-3 z-30 grid place-items-center rounded-xl border-2 border-dashed border-live bg-bench/85 text-sm font-semibold">
          Drop the task zip to upload it
        </div>
      )}
    </div>
  );
}

function Row({
  head,
  child,
  className,
  children,
  onClick,
}: {
  head?: boolean;
  child?: boolean;
  className?: string;
  children: React.ReactNode;
  onClick?: () => void;
}) {
  return (
    <div
      role="row"
      onClick={onClick}
      className={cn(
        "grid grid-cols-[minmax(0,1fr)_76px_72px_repeat(4,30px)_96px_148px] items-center gap-x-2 px-3",
        head
          ? "h-8 border-b text-[11px] font-medium uppercase tracking-wide text-ink-4"
          : child
            ? "h-8 cursor-pointer border-t bg-well text-ink-3 hover:bg-raised"
            : "h-10 cursor-pointer hover:bg-raised",
        className,
      )}
    >
      {children}
    </div>
  );
}

function TaskRows({
  task,
  open,
  onFlip,
  now,
}: {
  task: Task;
  open: boolean;
  onFlip: () => void;
  now: number;
}) {
  const navigate = useNavigate();
  const [latest, ...older] = task.uploads;
  const go = (id: string) => navigate({ to: "/mini/$id", params: { id } });
  return (
    <div role="rowgroup" className="border-b last:border-b-0">
      <Row onClick={() => go(latest.id)}>
        <span role="cell" className="flex min-w-0 items-center gap-1">
          {older.length ? (
            <button
              type="button"
              aria-expanded={open}
              aria-label={`${open ? "Hide" : "Show"} ${older.length} earlier uploads of ${task.name}`}
              onClick={(e) => {
                e.stopPropagation();
                onFlip();
              }}
              className="grid size-6 shrink-0 place-items-center rounded text-ink-4 hover:bg-plate hover:text-ink"
            >
              <span className={cn("text-[10px] transition-transform", open && "rotate-90")}>▶</span>
            </button>
          ) : (
            <span className="w-6 shrink-0" />
          )}
          <Link
            to="/mini/$id"
            params={{ id: latest.id }}
            onClick={(e) => e.stopPropagation()}
            className="truncate font-medium text-ink"
          >
            {task.name}
          </Link>
          {older.length > 0 && (
            <span className="shrink-0 text-xs text-ink-4">{task.uploads.length} uploads</span>
          )}
        </span>
        <UploadCells s={latest} now={now} />
        <History uploads={task.uploads} />
      </Row>
      {open &&
        older.map((u, i) => (
          <Row key={u.id} child onClick={() => go(u.id)}>
            <span role="cell" className="truncate pl-7 text-xs">
              <Link
                to="/mini/$id"
                params={{ id: u.id }}
                onClick={(e) => e.stopPropagation()}
                className="hover:text-ink"
              >
                Upload {task.uploads.length - 1 - i}
              </Link>
            </span>
            <UploadCells s={u} now={now} />
            <span role="cell" />
          </Row>
        ))}
    </div>
  );
}

function UploadCells({ s, now }: { s: SubmissionListItem; now: number }) {
  return (
    <>
      <span role="cell" className="font-mono text-[11px] text-ink-4" title={s.id}>
        {s.id.slice(0, 8)}
      </span>
      <span
        role="cell"
        className="text-xs text-ink-3"
        title={new Date(s.uploaded_at).toLocaleString()}
      >
        {ago(s.uploaded_at, now)}
      </span>
      {COLUMNS.map((c) => {
        const state = TO_STATE[s[c.key] as StageStatus];
        return (
          <span
            key={c.key}
            role="cell"
            title={`${c.name}: ${STATE_WORD[state].toLowerCase()}`}
            className="flex justify-center"
          >
            <StatusGlyph state={state} />
          </span>
        );
      })}
      <span
        role="cell"
        className={cn("text-xs", s.mini ? TEXT[VERDICT[s.mini].state] : "text-ink-4")}
      >
        {s.mini ? VERDICT[s.mini].word : "—"}
      </span>
    </>
  );
}

function History({ uploads }: { uploads: SubmissionListItem[] }) {
  const recent = uploads.slice(0, HISTORY).reverse();
  return (
    <span role="cell" className="flex items-center gap-[3px]">
      {uploads.length > HISTORY && (
        <span className="mr-0.5 text-[10px] text-ink-4">+{uploads.length - HISTORY}</span>
      )}
      {recent.map((u, i) => {
        const state = overall(u);
        return (
          <i
            key={u.id}
            title={`${u.id.slice(0, 8)} · ${new Date(u.uploaded_at).toLocaleString()} · ${OVERALL_WORD[state]}`}
            className={cn(
              "h-3.5 w-1.5 rounded-[1px]",
              FILL[state],
              i === recent.length - 1 ? "opacity-100" : "opacity-70",
            )}
          />
        );
      })}
    </span>
  );
}
