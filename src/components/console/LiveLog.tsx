// Live logs: what a running stage is writing right now (backend services/live_logs.py).
// LiveBox sits in the stage detail (one line per agent trial, and a Watch button);
// LiveLogViewer is the right-hand pane that follows one file as it grows.
import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, type LiveSource, type LiveTrial } from "@/lib/api";
import { ERROR_LINE } from "@/lib/console/log";
import type { State } from "@/lib/console/stages";
import { cn } from "@/lib/utils";
import { ConsoleButton, Spinner, StatusGlyph } from "./primitives";

/** Console stages whose runs write files the backend can follow (live_logs.STAGE_DIRS). */
export const LIVE_STAGES = new Set([
  "build",
  "fresh_build",
  "oracle",
  "nop",
  "agent_trials",
  "evidence_set",
  "cheat_trial",
  "tier0",
  "tier1",
  "tier2",
  "tier_cycle",
  "variant_probe",
  "weak_probe",
  "edge_cases",
  "hash_proof",
  "failure_analysis",
  "rubric_check",
  "regrade",
]);

const SHOWN_TRIALS = 6;
const MAX_CHARS = 2_000_000;

export function useLiveSources(id: string, stage: string, running: boolean) {
  return useQuery({
    queryKey: ["live", id, stage],
    queryFn: () => api.liveSources(id, stage),
    enabled: LIVE_STAGES.has(stage),
    refetchInterval: running ? 3000 : false,
    staleTime: running ? 0 : 30_000,
    retry: false,
  });
}

/** The file to open for a trial: its agent steps, else its trial log, else anything of it. */
function trialSource(trial: LiveTrial, sources: LiveSource[]) {
  const mine = sources.filter((s) => s.path.startsWith(`${trial.path}/`));
  return (
    mine.find((s) => s.kind === "Agent steps") ??
    mine.find((s) => s.kind === "Trial log") ??
    mine[0]
  );
}

/** The model has answered with nothing for this many steps in a row: worth a look (the backend stops it at 30). */
const STALL_WARN = 10;
const stalled = (t: LiveTrial) => !t.finished && (t.empty_steps ?? 0) >= STALL_WARN;

function StopTrial({
  id,
  path,
  label,
  stalled: isStalled,
}: {
  id: string;
  path: string;
  label: string;
  stalled: boolean;
}) {
  const [state, setState] = useState<"idle" | "sent" | "error">("idle");
  return (
    <ConsoleButton
      disabled={state === "sent"}
      title="Stop this one trial. The others keep running; it gets no reward and is left out of the pass rate."
      onClick={async () => {
        if (!window.confirm(`Stop ${label}? It will get no reward.`)) return;
        try {
          await api.stopTrial(id, path);
          setState("sent");
        } catch {
          setState("error");
        }
      }}
      className={cn("mx-2 shrink-0", isStalled && "text-amber-500")}
    >
      {state === "sent" ? "Stopping…" : state === "error" ? "Could not stop" : "Stop trial"}
    </ConsoleButton>
  );
}

const usd = (n: number) => `$${n.toFixed(n >= 1 ? 2 : 3)}`;

export function LiveBox({
  id,
  stage,
  running,
  watching,
  onWatch,
}: {
  id: string;
  stage: string;
  running: boolean;
  watching: string | null;
  onWatch: (path: string) => void;
}) {
  const [all, setAll] = useState(false);
  const { data } = useLiveSources(id, stage, running);
  if (!data?.sources.length) return null;
  // Unfinished trials first, then the newest finished ones.
  const ordered = [
    ...data.trials.filter((t) => !t.finished),
    ...data.trials.filter((t) => t.finished).reverse(),
  ];
  const trials = all ? ordered : ordered.slice(0, SHOWN_TRIALS);
  const unfinished = ordered.find((t) => !t.finished);
  const newest = (unfinished && trialSource(unfinished, data.sources)) || data.sources[0];
  return (
    <section className="mt-6" aria-label="Live">
      <div className="mb-1.5 flex items-center gap-2">
        <h3 className="text-[11px] font-semibold uppercase tracking-wider text-ink-3">
          {running ? "Live" : "Files from the last run"}
        </h3>
        {running && <Spinner />}
        <span className="flex-1" />
        <ConsoleButton onClick={() => onWatch(newest.path)}>
          {running ? "Watch live" : "Open"} · {newest.kind}
        </ConsoleButton>
      </div>
      {trials.length > 0 && (
        <ul className="divide-y rounded-md border bg-plate">
          {trials.map((t) => {
            const source = trialSource(t, data.sources);
            const state: State = !t.finished
              ? "live"
              : t.reward == null
                ? "look"
                : t.reward >= 1
                  ? "pass"
                  : "fail";
            return (
              <li key={t.path} className="flex items-center">
                <button
                  type="button"
                  disabled={!source}
                  onClick={() => source && onWatch(source.path)}
                  className={cn(
                    "grid min-w-0 flex-1 grid-cols-[14px_minmax(0,1fr)_auto_auto_minmax(0,1.3fr)] items-center gap-x-3 px-3 py-1.5 text-left hover:bg-raised",
                    source && watching === source.path && "bg-raised",
                  )}
                >
                  <StatusGlyph state={state} />
                  <span className="truncate text-xs text-ink-2" title={t.label}>
                    {t.label}
                  </span>
                  <span className="font-mono text-[11px] text-ink-3">
                    {t.turns ? `${t.turns} turns` : ""}
                  </span>
                  <span className="font-mono text-[11px] text-ink-3">
                    {t.cost_usd != null ? usd(t.cost_usd) : ""}
                  </span>
                  <span
                    className={cn(
                      "truncate font-mono text-[11px]",
                      stalled(t) ? "text-amber-500" : "text-ink-4",
                    )}
                    title={t.last_command ?? undefined}
                  >
                    {t.finished
                      ? t.reward != null
                        ? `reward ${t.reward}`
                        : "finished, no reward"
                      : stalled(t)
                        ? `${t.empty_steps} empty replies in a row`
                        : t.last_command
                          ? `$ ${t.last_command}`
                          : "starting"}
                  </span>
                </button>
                {!t.finished && running && (
                  <StopTrial id={id} path={t.path} label={t.label} stalled={stalled(t)} />
                )}
              </li>
            );
          })}
        </ul>
      )}
      {ordered.length > SHOWN_TRIALS && (
        <button
          type="button"
          onClick={() => setAll(!all)}
          className="mt-1 text-xs text-ink-3 hover:text-ink"
        >
          {all ? "Show fewer" : `Show all ${ordered.length} trials`}
        </button>
      )}
    </section>
  );
}

export function LiveLogViewer({
  id,
  stage,
  path,
  running,
  wide,
  onPick,
  onWide,
  onClose,
}: {
  id: string;
  stage: string;
  path: string;
  running: boolean;
  wide: boolean;
  onPick: (path: string) => void;
  onWide: () => void;
  onClose: () => void;
}) {
  const { data: list } = useLiveSources(id, stage, running);
  const source = list?.sources.find((s) => s.path === path);
  const [text, setText] = useState("");
  const [skipped, setSkipped] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [follow, setFollow] = useState(true);
  const [wrap, setWrap] = useState(true);
  const offset = useRef(0);
  const body = useRef<HTMLDivElement>(null);
  const atEnd = useRef(true);
  const following = useRef(follow);
  following.current = follow;
  // A finished stage's file is read once; only a running one is asked again every 2 s.
  const stillRunning = useRef(running);
  stillRunning.current = running;
  const readNow = useRef<() => Promise<void>>(async () => {});

  // Read the file again every 2 s: only what came after the last read for a growing file,
  // the whole text for one that is rewritten.
  useEffect(() => {
    let stop = false;
    offset.current = 0;
    setText("");
    setSkipped(0);
    setError(null);
    const tick = async () => {
      try {
        const chunk = await api.liveRead(id, path, offset.current);
        if (stop) return;
        setError(null);
        if (chunk.mode === "snapshot") setText(chunk.text);
        else if (chunk.offset < offset.current) setText(chunk.text);
        else if (chunk.text) setText((old) => (old + chunk.text).slice(-MAX_CHARS));
        if (chunk.skipped) setSkipped(chunk.skipped);
        offset.current = chunk.offset;
      } catch (e) {
        if (!stop) setError((e as Error).message);
      }
    };
    readNow.current = tick;
    void tick();
    const timer = setInterval(() => following.current && stillRunning.current && void tick(), 2000);
    return () => {
      stop = true;
      clearInterval(timer);
    };
  }, [id, path]);

  // One last read when the stage finishes, for the lines written at the end.
  const wasRunning = useRef(running);
  useEffect(() => {
    if (wasRunning.current && !running) void readNow.current();
    wasRunning.current = running;
  }, [running]);

  // Stay at the bottom while following, unless the reader scrolled up.
  useEffect(() => {
    const el = body.current;
    if (el && follow && atEnd.current) el.scrollTop = el.scrollHeight;
  }, [text, follow]);

  const lines = text.split("\n");
  if (lines.at(-1) === "") lines.pop();
  return (
    <aside aria-label="Live log" className="flex min-h-0 min-w-0 flex-col border-l bg-plate">
      <div className="flex items-center gap-2 border-b px-3 py-2">
        {running && follow ? <Spinner /> : null}
        <b className="min-w-0 flex-1 truncate font-semibold">
          {source?.label ?? path.split("/").slice(-2).join("/")}
        </b>
        <ConsoleButton onClick={onWide}>{wide ? "Shrink" : "Expand"}</ConsoleButton>
        <ConsoleButton onClick={onClose} aria-label="Close live log">
          ✕
        </ConsoleButton>
      </div>
      <div className="flex flex-wrap items-center gap-1 border-b px-2 py-1.5">
        <select
          value={path}
          onChange={(e) => onPick(e.target.value)}
          aria-label="Which file"
          className="h-7 min-w-0 flex-1 rounded-md border bg-well px-2 text-xs text-ink"
        >
          {!source && <option value={path}>{path}</option>}
          {list?.sources.map((s) => (
            <option key={s.path} value={s.path}>
              {s.label}
            </option>
          ))}
        </select>
        <ConsoleButton onClick={() => setFollow(!follow)} aria-pressed={follow}>
          {follow ? "Pause" : "Follow"}
        </ConsoleButton>
        <ConsoleButton onClick={() => setWrap(!wrap)}>{wrap ? "No wrap" : "Wrap"}</ConsoleButton>
        <ConsoleButton
          onClick={() => {
            atEnd.current = true;
            if (body.current) body.current.scrollTop = body.current.scrollHeight;
          }}
        >
          End
        </ConsoleButton>
      </div>
      <div
        ref={body}
        tabIndex={0}
        onScroll={(e) => {
          const el = e.currentTarget;
          atEnd.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
        }}
        className="min-h-0 flex-1 overflow-auto bg-well pb-6 font-mono text-xs leading-[1.6]"
      >
        {skipped > 0 && (
          <p className="border-b px-3 py-1 text-[11px] text-ink-4">
            The first {Math.round(skipped / 1024)} KB are not shown; this is the end of the file.
          </p>
        )}
        {source?.mode === "snapshot" && (
          <p className="border-b px-3 py-1 text-[11px] text-ink-4">
            {source.kind === "Agent steps"
              ? "The agent's messages and commands so far, rewritten after every turn."
              : "The agent's terminal screen as it is now."}
          </p>
        )}
        {error && <p className="px-3 py-2 text-fail">Could not read this file: {error}</p>}
        {!error && !lines.length && <p className="px-3 py-2 text-ink-4">Nothing written yet.</p>}
        {lines.map((line, i) => {
          const bad = ERROR_LINE.test(line);
          return (
            <div
              key={i}
              className={cn(
                "grid grid-cols-[48px_minmax(0,1fr)] [contain-intrinsic-size:auto_19px] [content-visibility:auto]",
                bad && "bg-fail-soft",
              )}
            >
              <span className="select-none pr-3 text-right text-ink-4">{i + 1}</span>
              <span
                className={cn(
                  "pr-3",
                  bad ? "text-ink" : "text-ink-2",
                  wrap ? "whitespace-pre-wrap [overflow-wrap:anywhere]" : "whitespace-pre",
                )}
              >
                {line || " "}
              </span>
            </div>
          );
        })}
      </div>
    </aside>
  );
}
