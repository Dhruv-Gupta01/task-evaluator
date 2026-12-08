// The middle column: what one stage found, its runs, and the checks they failed.
import { useState } from "react";
import type { StageSection } from "@/components/stages/useStageSections";
import { sharedFailures, type RunRow, type Stage } from "@/lib/console/stages";
import { cn } from "@/lib/utils";
import { LiveBox } from "./LiveLog";
import { CheckTape, ConsoleButton, StatusGlyph, StatusPill, TEXT } from "./primitives";

const HEADING = "mb-1.5 text-[11px] font-semibold uppercase tracking-wider text-ink-3";
const PREVIEW = 8;

export function StageDetail({
  stage,
  section,
  spent,
  meta,
  openRun,
  onOpenRun,
  onOpenLog,
  live,
}: {
  stage: Stage;
  /** Run controls and full results, shared with the classic page. */
  section?: StageSection;
  spent?: number;
  meta?: string;
  openRun: number | null;
  onOpenRun: (index: number) => void;
  onOpenLog: () => void;
  /** Live files of this stage: the submission, the file open in the right pane, and how to open one. */
  live?: { id: string; watching: string | null; onWatch: (path: string) => void };
}) {
  const summarised = stage.runs.length > 0 || stage.findings.length > 0;
  // Closed when the rows above already tell the story, open when the report is all there is.
  const [reportOpen, setReportOpen] = useState(!summarised);
  const hasReport =
    !!section?.report &&
    (section.status !== "not-run" || summarised || stage.key === "results_review");
  return (
    <main className="min-h-0 overflow-auto px-6 pb-12 pt-5">
      <div className="flex items-start gap-3">
        <div className="min-w-0 flex-1">
          <h2 className="text-lg font-semibold tracking-tight">{stage.label}</h2>
          <p className="max-w-[68ch] text-pretty text-ink-3">{stage.about}</p>
          {meta && <p className="font-mono text-xs text-ink-4 [overflow-wrap:anywhere]">{meta}</p>}
          {section && (
            <details className="mt-1 text-xs text-ink-3">
              <summary className="cursor-pointer hover:text-ink">What this check does</summary>
              <p className="mt-1 max-w-[68ch] text-pretty leading-relaxed">{section.description}</p>
            </details>
          )}
        </div>
        {spent != null && (
          <span className="font-mono text-xs text-ink-3" title="Recorded model spend on this stage">
            ${spent.toFixed(spent >= 1 ? 2 : 4)}
          </span>
        )}
        <StatusPill state={stage.state} />
      </div>

      {stage.notes.map((note) => (
        <p
          key={note}
          className={cn(
            "mt-3 whitespace-pre-wrap rounded-md px-3 py-2",
            // Amber only when there is something to look at.
            stage.state === "pass" ? "border" : "bg-look-soft",
          )}
        >
          {note}
        </p>
      ))}

      {(section?.controls || section?.notices) && (
        <section
          aria-label="Run options"
          className="run-options mt-4 flex flex-col gap-3 rounded-lg border bg-plate p-3 empty:hidden"
        >
          {section.controls}
          {section.notices}
        </section>
      )}

      {section?.warnings && (
        <div className="mt-4 overflow-hidden rounded-lg border empty:hidden">
          {section.warnings}
        </div>
      )}

      {stage.facts.length > 0 && (
        <dl className="mt-4 flex flex-wrap gap-6">
          {stage.facts.map(([label, value]) => (
            <div key={label}>
              <dt className="text-[11px] text-ink-3">{label}</dt>
              <dd className="font-mono text-lg font-semibold tracking-tight">{value}</dd>
            </div>
          ))}
        </dl>
      )}

      {live && stage.state === "live" && (
        <LiveBox
          id={live.id}
          stage={stage.key}
          running={true}
          watching={live.watching}
          onWatch={live.onWatch}
        />
      )}

      {stage.runs.length > 0 && <Runs runs={stage.runs} openRun={openRun} onOpenRun={onOpenRun} />}
      {stage.findings.length > 0 && stage.key !== "results_review" && <Findings stage={stage} />}

      {hasReport && (
        <section className="mt-7">
          <button
            type="button"
            aria-expanded={reportOpen}
            onClick={() => setReportOpen(!reportOpen)}
            className={cn(HEADING, "flex items-center gap-1.5 hover:text-ink")}
          >
            <span aria-hidden>{reportOpen ? "▾" : "▸"}</span> Full report
          </button>
          {reportOpen && (
            <div className="flex flex-col gap-3 border-t pt-3 empty:hidden">{section.report}</div>
          )}
        </section>
      )}

      {stage.log && (
        <ConsoleButton className="mt-7" onClick={onOpenLog}>
          Open {stage.label} log
        </ConsoleButton>
      )}

      {live && stage.state !== "live" && (
        <LiveBox
          id={live.id}
          stage={stage.key}
          running={false}
          watching={live.watching}
          onWatch={live.onWatch}
        />
      )}

      {stage.state === "idle" && !stage.log && !summarised && !hasReport && (
        <div className="mt-8 rounded-lg border border-dashed border-rule-strong p-8 text-center text-ink-3">
          <b className="mb-1 block text-sm text-ink">Not run yet</b>
          Results and logs appear here{section?.controls ? " once you run it" : ""}.
        </div>
      )}
    </main>
  );
}

function Runs({
  runs,
  openRun,
  onOpenRun,
}: {
  runs: RunRow[];
  openRun: number | null;
  onOpenRun: (index: number) => void;
}) {
  const { graded, failures } = sharedFailures(runs);
  const [all, setAll] = useState(false);
  const row =
    "grid min-h-11 w-full grid-cols-[88px_88px_minmax(48px,1fr)_44px_52px] items-center gap-3 border-b px-2 text-left";

  return (
    <>
      <section className="mt-7">
        <h3 className={HEADING}>
          Runs{runs.some((r) => r.checks.length) && " · one cell per verifier check"}
        </h3>
        <div className="border-t">
          {runs.map((run, i) => {
            const cells = (
              <>
                <span className="flex items-center gap-1.5 whitespace-nowrap">
                  <StatusGlyph state={run.state} />
                  {run.name}
                </span>
                <span className={cn("whitespace-nowrap font-mono", TEXT[run.state])}>
                  {run.result}
                </span>
                <CheckTape checks={run.checks} />
                <span className="text-right font-mono text-xs text-ink-3">
                  {run.total != null && `${run.passed}/${run.total}`}
                </span>
                <span className="whitespace-nowrap text-right font-mono text-xs text-ink-3">
                  {run.time}
                </span>
              </>
            );
            return run.log ? (
              <button
                key={i}
                type="button"
                onClick={() => onOpenRun(i)}
                aria-label={`Open ${run.name} log`}
                className={cn(row, openRun === i ? "bg-raised" : "hover:bg-plate")}
              >
                {cells}
              </button>
            ) : (
              <div key={i} className={row}>
                {cells}
              </div>
            );
          })}
        </div>
      </section>

      {failures.length > 0 && (
        <section className="mt-7">
          <h3 className={HEADING}>
            {failures.length} check{failures.length > 1 && "s"} failed · most shared first
          </h3>
          {(all ? failures : failures.slice(0, PREVIEW)).map((f) => (
            <div
              key={f.name}
              className="grid grid-cols-[16px_minmax(0,1fr)_auto] gap-2 border-b p-2"
            >
              <StatusGlyph state="fail" />
              <div>
                <div className="font-mono text-xs [overflow-wrap:anywhere]">{f.name}</div>
                <div className="line-clamp-2 text-ink-3 [overflow-wrap:anywhere]">{f.message}</div>
              </div>
              <div className="flex max-w-40 flex-wrap items-start justify-end gap-0.5">
                {graded.map((run, i) => (
                  <span
                    key={i}
                    title={`${run.name}: ${f.runs.has(i) ? "failed" : "passed"}`}
                    className={cn(
                      "grid size-[18px] place-items-center rounded font-mono text-[10px] font-semibold",
                      f.runs.has(i) ? "bg-fail-soft text-fail" : "bg-raised text-ink-4",
                    )}
                  >
                    {i + 1}
                  </span>
                ))}
              </div>
            </div>
          ))}
          {failures.length > PREVIEW && (
            <ConsoleButton className="mt-2" onClick={() => setAll(!all)}>
              {all ? "Show fewer" : `Show all ${failures.length}`}
            </ConsoleButton>
          )}
        </section>
      )}
    </>
  );
}

function Findings({ stage }: { stage: Stage }) {
  const [all, setAll] = useState(false);
  const flagged = stage.findings.filter((f) => f.state !== "pass");
  const shown = all ? stage.findings : flagged.length ? flagged : stage.findings.slice(0, PREVIEW);
  return (
    <section className="mt-7">
      <h3 className={HEADING}>
        {flagged.length ? `${flagged.length} to look at · ` : ""}
        {stage.findings.length} check{stage.findings.length > 1 && "s"}
      </h3>
      {shown.map((f, i) => (
        <div
          key={`${f.name}-${i}`}
          className="grid grid-cols-[16px_minmax(0,1fr)] gap-2 border-b p-2"
        >
          <StatusGlyph state={f.state} />
          <div>
            <div className="font-mono text-xs [overflow-wrap:anywhere]">{f.name}</div>
            <div className="whitespace-pre-wrap text-ink-3 [overflow-wrap:anywhere]">
              {f.message}
            </div>
          </div>
        </div>
      ))}
      {(all || shown.length < stage.findings.length) && (
        <ConsoleButton className="mt-2" onClick={() => setAll(!all)}>
          {all ? "Show fewer" : `Show all ${stage.findings.length}`}
        </ConsoleButton>
      )}
    </section>
  );
}
