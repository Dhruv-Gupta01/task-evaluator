// The log drawer: folded sections, search with next / previous, jump to errors.
// Off-screen lines are skipped by the browser (content-visibility), so long logs stay quick.
import { useDeferredValue, useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { ERROR_LINE, logSections } from "@/lib/console/log";
import { cn } from "@/lib/utils";
import { ConsoleButton } from "./primitives";

function download(text: string, name: string) {
  const url = URL.createObjectURL(new Blob([text], { type: "text/plain" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  URL.revokeObjectURL(url);
}

const escapeRegExp = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

export function LogViewer({
  title,
  log,
  wide,
  searchRef,
  onWide,
  onClose,
}: {
  title: string;
  log: string;
  wide: boolean;
  searchRef: RefObject<HTMLInputElement | null>;
  onWide: () => void;
  onClose: () => void;
}) {
  const sections = useMemo(() => logSections(log), [log]);
  const [query, setQuery] = useState("");
  const [current, setCurrent] = useState(0);
  const [wrap, setWrap] = useState(true);
  const [closed, setClosed] = useState<Set<string>>(() => new Set(["Setup"]));
  const errorAt = useRef(-1);
  const body = useRef<HTMLDivElement>(null);
  const needle = useDeferredValue(query);

  // Number every match once, so "next" can find it by index.
  const { matcher, firstHit, total } = useMemo(() => {
    const matcher = needle ? new RegExp(`(${escapeRegExp(needle)})`, "gi") : null;
    const firstHit: number[][] = [];
    let total = 0;
    sections.forEach((section) => {
      firstHit.push(
        section.lines.map((line) => {
          const start = total;
          if (matcher) total += line.split(matcher).length >> 1;
          return start;
        }),
      );
    });
    return { matcher, firstHit, total };
  }, [needle, sections]);

  const hitsIn = (s: number) => {
    const end = s + 1 < sections.length ? firstHit[s + 1][0] : total;
    return end - firstHit[s][0];
  };

  const reveal = (el: Element | null | undefined) => {
    if (!el) return;
    const details = el.closest("details");
    if (details) details.open = true;
    el.scrollIntoView({ block: "center" });
  };

  useEffect(() => setCurrent(0), [needle]);
  useEffect(() => {
    if (needle) reveal(body.current?.querySelector(`[data-hit="${current}"]`));
  }, [needle, current]);

  const step = (d: number) => total && setCurrent((c) => (c + d + total) % total);
  const nextError = () => {
    const errors = body.current?.querySelectorAll("[data-error]");
    if (!errors?.length) return;
    errorAt.current = (errorAt.current + 1) % errors.length;
    reveal(errors[errorAt.current]);
  };
  const isOpen = (title: string, s: number) =>
    needle ? hitsIn(s) > 0 : sections.length === 1 || !closed.has(title);
  const anyOpen = sections.some((s, i) => isOpen(s.title, i));

  return (
    <aside aria-label="Log" className="flex min-h-0 min-w-0 flex-col border-l bg-plate">
      <div className="flex items-center gap-2 border-b px-3 py-2">
        <b className="min-w-0 flex-1 truncate font-semibold">{title}</b>
        <ConsoleButton onClick={onWide}>{wide ? "Shrink" : "Expand"}</ConsoleButton>
        <ConsoleButton onClick={onClose} aria-label="Close log">
          ✕
        </ConsoleButton>
      </div>
      <div className="flex flex-wrap items-center gap-1 border-b px-2 py-1.5">
        <input
          ref={searchRef}
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && step(e.shiftKey ? -1 : 1)}
          placeholder="Search this log  ( / )"
          aria-label="Search log"
          className="h-7 min-w-32 flex-1 rounded-md border bg-well px-2 text-ink placeholder:text-ink-4"
        />
        <span className="min-w-14 text-center font-mono text-[11px] text-ink-3" aria-live="polite">
          {needle ? (total ? `${current + 1}/${total}` : "no match") : ""}
        </span>
        <ConsoleButton onClick={() => step(-1)} disabled={!total} aria-label="Previous match">
          ↑
        </ConsoleButton>
        <ConsoleButton onClick={() => step(1)} disabled={!total} aria-label="Next match">
          ↓
        </ConsoleButton>
        <ConsoleButton onClick={nextError}>Next error</ConsoleButton>
        <ConsoleButton
          onClick={() => setClosed(anyOpen ? new Set(sections.map((s) => s.title)) : new Set())}
        >
          {anyOpen ? "Collapse all" : "Expand all"}
        </ConsoleButton>
        <ConsoleButton onClick={() => setWrap(!wrap)}>{wrap ? "No wrap" : "Wrap"}</ConsoleButton>
        <ConsoleButton
          onClick={() => {
            setClosed(new Set());
            requestAnimationFrame(() => {
              if (body.current) body.current.scrollTop = body.current.scrollHeight;
            });
          }}
        >
          End
        </ConsoleButton>
        <ConsoleButton onClick={() => download(log, `${title.replace(/\W+/g, "-")}.log`)}>
          Save
        </ConsoleButton>
      </div>
      <div
        ref={body}
        tabIndex={0}
        className="min-h-0 flex-1 overflow-auto bg-well pb-6 font-mono text-xs leading-[1.6]"
      >
        {sections.map((section, s) => (
          <details key={`${section.title}-${s}`} open={isOpen(section.title, s)}>
            <summary
              onClick={(e) => {
                e.preventDefault();
                setClosed((old) => {
                  const next = new Set(old);
                  if (!next.delete(section.title)) next.add(section.title);
                  return next;
                });
              }}
              className="sticky top-0 z-10 flex cursor-pointer list-none gap-2 border-b bg-raised px-3 py-1 text-[11px] font-semibold uppercase tracking-wider"
            >
              <span className="text-ink-4">{isOpen(section.title, s) ? "▾" : "▸"}</span>
              {section.title}
              <span className="ml-auto font-normal text-ink-4">{section.lines.length} lines</span>
            </summary>
            {section.lines.map((line, i) => {
              const error = ERROR_LINE.test(line);
              return (
                <div
                  key={i}
                  data-error={error || undefined}
                  className={cn(
                    "grid grid-cols-[48px_minmax(0,1fr)] [contain-intrinsic-size:auto_19px] [content-visibility:auto]",
                    error && "bg-fail-soft",
                  )}
                >
                  <span className="select-none pr-3 text-right text-ink-4">
                    {section.start + i}
                  </span>
                  <span
                    className={cn(
                      "pr-3",
                      error ? "text-ink" : "text-ink-2",
                      wrap ? "whitespace-pre-wrap [overflow-wrap:anywhere]" : "whitespace-pre",
                    )}
                  >
                    {!matcher
                      ? line || " "
                      : line.split(matcher).map((part, p) => {
                          if (!(p % 2)) return part;
                          const hit = firstHit[s][i] + (p >> 1);
                          return (
                            <mark
                              key={p}
                              data-hit={hit}
                              className={cn(
                                "rounded-sm bg-look text-bench",
                                hit === current && "outline-2 outline-ink",
                              )}
                            >
                              {part}
                            </mark>
                          );
                        })}
                  </span>
                </div>
              );
            })}
          </details>
        ))}
      </div>
    </aside>
  );
}
