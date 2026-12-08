# Design system: run console

## Who and what

A task reviewer waiting on long Docker and agent runs. They need to find what failed and why.
Feel: a quiet instrument panel. Dense, calm, terminal-adjacent. Reference: CI run pages
(Buildkite), not leaderboards.

## Signature

The **check tape**: one cell per verifier check, in the grader's order, so rows of runs line up
and shared failures read as vertical stripes.

## Tokens (`src/styles.css`, scoped to `.console`; always `oklch`)

- Surfaces: `bench` (page) < `plate` (log drawer, activity bar) < `raised` (selected); `well` for logs and inputs.
- Text: `ink`, `ink-2`, `ink-3`, `ink-4`.
- Borders: `rule`, `rule-strong` (buttons). Depth is borders only; the one shadow is the overlaid log drawer.
- Status: `pass`, `fail`, `look`, `live`, `idle`, plus `-soft` fills. **Colour means status and nothing else.**
- Primary action: `bg-ink text-bench`. No accent colour.
- Dark is the default; light is a toggle.

## Type and spacing

- System sans for text; mono with tabular figures for IDs, numbers, check names and logs.
- Sizes: 11 (section labels, uppercase, tracked), 12, 13 (base), 18 (stage title), 22 (verdict).
- 4px base. Buttons 28px high, rail rows 30px, run rows 44px. Radius 5 to 8px.

## Layout

48px top bar, verdict with progress gauge, then rail (248px) | stage | log drawer (46%,
overlays below the `xl` breakpoint), 32px activity bar.

## Components (`src/components/console/`)

`StatusGlyph`, `StatusPill`, `CheckTape`, `ConsoleButton`, `ProgressGauge`, `StageRail`,
`StageDetail`, `LogViewer`. Stage mapping is pure data in `src/lib/console/stages.ts`.

Run controls, gating rules and full result views are shared with the classic page, in
`src/components/stages/` (`useStageSections`, `views`). `styles.css` points the usual app colour
names at the console tokens, so shared pieces need no console variants. Add a control there, not
in either page.

## Stage page order

Header (name, cost, status), why it needs a look, run options, warnings, facts, runs, findings,
full report (open when nothing above summarises it), log. "Run all checks", "Cost" and "changes
since the earlier upload" are views of their own, listed above the stages.

## Rules

- Lists and rows with dividers, not grids of cards.
- A run with no reward is never shown as passed.
- No button that does nothing: add a control only once it works.

## Run checks panel
`RunGroupsPanel.tsx`: one row per group (state summary, expandable stage list with dependencies), a Run button per group that stays disabled until earlier groups are done, the container limit beside it. Model groups ask before starting.

## Pages (step 4, 2026-12-08)
- `/` submissions list: a table, one row per task showing its newest upload (id, age, seven stage glyphs: five gates then Leakage and Report), a history strip of every upload (oldest left, colour = gates overall), older uploads folded under a chevron. Filter with `/`, drop a zip anywhere.
- `/submissions/$id` is the run console; `/classic/$id` the old cards; `/console/$id` redirects.
- Theme choice is shared through `src/lib/console/theme.ts`.
