// Shared pieces of the run console: status glyph and pill, the check tape, buttons.
import type { ButtonHTMLAttributes } from "react";
import { STATE_WORD, type Check, type State } from "@/lib/console/stages";
import { cn } from "@/lib/utils";

export const TEXT: Record<State, string> = {
  pass: "text-pass",
  fail: "text-fail",
  look: "text-look",
  live: "text-live",
  idle: "text-ink-4",
};

export const FILL: Record<State, string> = {
  pass: "bg-pass",
  fail: "bg-fail",
  look: "bg-look",
  live: "bg-live",
  idle: "bg-idle",
};

const GLYPH: Record<Exclude<State, "live">, string> = {
  pass: "✓",
  fail: "✗",
  look: "!",
  idle: "·",
};

export function Spinner() {
  return (
    <span className="inline-block size-2.5 rounded-full border-2 border-live-soft border-t-live motion-safe:animate-spin" />
  );
}

export function StatusGlyph({ state }: { state: State }) {
  return (
    <span
      role="img"
      aria-label={STATE_WORD[state]}
      className={cn(
        "inline-flex w-3 shrink-0 justify-center font-mono text-xs font-bold",
        TEXT[state],
      )}
    >
      {state === "live" ? <Spinner /> : GLYPH[state]}
    </span>
  );
}

export function StatusPill({ state }: { state: State }) {
  const soft: Record<State, string> = {
    pass: "bg-pass-soft",
    fail: "bg-fail-soft",
    look: "bg-look-soft",
    live: "bg-live-soft",
    idle: "bg-raised",
  };
  return (
    <span
      className={cn(
        "inline-flex h-[22px] items-center gap-1.5 whitespace-nowrap rounded-[5px] px-2 text-xs font-semibold",
        soft[state],
        state === "idle" ? "text-ink-3" : TEXT[state],
      )}
    >
      {state === "live" && <Spinner />}
      {STATE_WORD[state]}
    </span>
  );
}

/** One cell per verifier check, in the grader's order. Rows of tapes line up. */
export function CheckTape({ checks }: { checks: Check[] }) {
  if (!checks.length) {
    return (
      <span
        aria-hidden
        className="h-1.5 self-center opacity-60 [background:repeating-linear-gradient(90deg,var(--idle)_0_3px,transparent_3px_5px)]"
      />
    );
  }
  const failed = checks.filter((c) => !c.ok).length;
  return (
    <span
      role="img"
      aria-label={`${failed} of ${checks.length} checks failed`}
      className="@container min-w-0 overflow-hidden"
    >
      {/* Gaps only when there is room; a failed cell never shrinks out of sight. */}
      <span className="flex h-4 @[220px]:gap-px">
        {checks.map((c, i) => (
          <i
            key={i}
            title={`${c.name}: ${c.ok ? "passed" : "failed"}`}
            className={cn(
              "flex-1 rounded-[1px]",
              c.ok ? "min-w-0 bg-pass opacity-40" : "min-w-0.5 bg-fail",
            )}
          />
        ))}
      </span>
    </span>
  );
}

export function ConsoleButton({ className, ...props }: ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button
      type="button"
      className={cn(
        "inline-flex h-7 items-center whitespace-nowrap rounded-md border border-rule-strong px-2.5 text-xs text-ink-2 hover:bg-raised hover:text-ink active:scale-[0.97] disabled:pointer-events-none disabled:opacity-40",
        className,
      )}
      {...props}
    />
  );
}
