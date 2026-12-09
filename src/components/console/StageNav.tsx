// The two ways to move between stages: the progress gauge on top and the rail on the left.
import { Fragment, useState } from "react";
import { STATE_WORD, type Stage, type State } from "@/lib/console/stages";
import { cn } from "@/lib/utils";
import { FILL, StatusGlyph } from "./primitives";

const ORDER: State[] = ["fail", "look", "live", "idle", "pass"];

export type RailOrder = "status" | "run";

export function ProgressGauge({
  stages,
  selected,
  onSelect,
}: {
  stages: Stage[];
  selected: string;
  onSelect: (key: string) => void;
}) {
  // The name under the bar: the stage the pointer or keyboard is on, else the selected one.
  const [near, setNear] = useState<string | null>(null);
  const shown = near ?? selected;
  const half = stages.length / 2;
  return (
    <>
      <div className="mt-3 mb-5 flex h-5 gap-0.5" onMouseLeave={() => setNear(null)}>
        {stages.map((s, i) => (
          <Fragment key={s.key}>
            {i > 0 && stages[i - 1].phase !== s.phase && <span className="w-2 shrink-0" />}
            <button
              type="button"
              onClick={() => onSelect(s.key)}
              onMouseEnter={() => setNear(s.key)}
              onFocus={() => setNear(s.key)}
              onBlur={() => setNear(null)}
              aria-label={`${s.label}: ${STATE_WORD[s.state]}`}
              aria-current={s.key === selected || undefined}
              className="group relative h-5 min-w-1.5 flex-1"
            >
              <span
                className={cn(
                  "absolute inset-x-0 rounded-sm",
                  FILL[s.state],
                  s.key === selected
                    ? "inset-y-px ring-1 ring-ink"
                    : "inset-y-1.5 group-hover:inset-y-[3px]",
                )}
              />
              {s.key === shown && (
                <span
                  aria-hidden
                  className={cn(
                    "pointer-events-none absolute top-full z-10 mt-1 whitespace-nowrap text-xs font-medium text-ink",
                    i < half ? "left-0" : "right-0",
                  )}
                >
                  {s.label}
                  <span className="ml-1.5 font-normal text-ink-3">
                    {STATE_WORD[s.state].toLowerCase()}
                  </span>
                </span>
              )}
            </button>
          </Fragment>
        ))}
      </div>
      <div className="flex flex-wrap gap-x-4 text-xs text-ink-3">
        {ORDER.map((state) => {
          const n = stages.filter((s) => s.state === state).length;
          return n ? (
            <span key={state}>
              <b className="mr-1 font-mono font-semibold text-ink">{n}</b>
              {STATE_WORD[state].toLowerCase()}
            </span>
          ) : null;
        })}
      </div>
    </>
  );
}

export interface RailPage {
  key: string;
  label: string;
  state: State;
  short: string;
}

export function StageRail({
  pages,
  stages,
  selected,
  order,
  onOrder,
  onSelect,
}: {
  /** Whole-submission views, listed above the stages. */
  pages: RailPage[];
  stages: Stage[];
  selected: string;
  order: RailOrder;
  onOrder: (order: RailOrder) => void;
  onSelect: (key: string) => void;
}) {
  return (
    <nav aria-label="Stages" className="min-h-0 overflow-auto border-r p-2">
      <div className="mb-2 border-b pb-2">
        {pages.map((p) => (
          <RailRow key={p.key} item={p} selected={p.key === selected} onSelect={onSelect} />
        ))}
      </div>
      <div className="mb-1 flex rounded-[7px] bg-well p-0.5">
        {(["status", "run"] as const).map((o) => (
          <button
            key={o}
            type="button"
            aria-pressed={order === o}
            onClick={() => onOrder(o)}
            className={cn(
              "h-6 flex-1 rounded-[5px] text-xs",
              order === o ? "bg-raised text-ink" : "text-ink-3",
            )}
          >
            By {o === "status" ? "status" : "run order"}
          </button>
        ))}
      </div>
      {groupStages(stages, order).map(([title, list]) => (
        <details key={`${order}-${title}`} open>
          <summary className="flex cursor-pointer list-none justify-between px-2 pb-1 pt-3 text-[11px] font-semibold uppercase tracking-wider text-ink-3">
            <span>{title}</span>
            <span className="font-mono">{list.length}</span>
          </summary>
          {list.map((s) => (
            <RailRow key={s.key} item={s} selected={s.key === selected} onSelect={onSelect} />
          ))}
        </details>
      ))}
    </nav>
  );
}

function RailRow({
  item,
  selected,
  onSelect,
}: {
  item: RailPage;
  selected: boolean;
  onSelect: (key: string) => void;
}) {
  return (
    <button
      type="button"
      aria-current={selected}
      onClick={() => onSelect(item.key)}
      className={cn(
        "grid h-[30px] w-full grid-cols-[16px_1fr_auto] items-center gap-1.5 rounded-md px-2 text-left",
        selected ? "bg-raised font-medium text-ink" : "text-ink-2 hover:bg-plate",
      )}
    >
      <StatusGlyph state={item.state} />
      <span className="truncate">{item.label}</span>
      <small className="font-mono text-[11px] text-ink-4">{item.short}</small>
    </button>
  );
}

/** Rail groups in display order; also the order j / k walk through. */
export function groupStages(stages: Stage[], order: RailOrder): [string, Stage[]][] {
  const groups: [string, Stage[]][] =
    order === "status"
      ? ORDER.map((state) => [STATE_WORD[state], stages.filter((s) => s.state === state)])
      : [...new Set(stages.map((s) => s.phase))].map((p) => [
          p,
          stages.filter((s) => s.phase === p),
        ]);
  return groups.filter(([, list]) => list.length);
}
