import type { ReactNode } from "react";
import { createFileRoute, Link } from "@tanstack/react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft } from "lucide-react";
import { api, type Submission, type StageStatus } from "@/lib/api";
import { StatusBadge } from "@/components/StatusBadge";
import { PipelinePanel } from "@/components/PipelinePanel";
import { Button } from "@/components/ui/button";
import { useStageSections, type StageSection } from "@/components/stages/useStageSections";
import {
  AMBER_CARD_KEYS,
  CostCard,
  ChangesBanner,
  isActive,
  usd,
  useCost,
} from "@/components/stages/views";

export const Route = createFileRoute("/classic/$id")({
  head: ({ params }) => ({
    meta: [
      { title: `Submission ${params.id.slice(0, 8)} — Task Eval Dashboard` },
      { name: "description", content: "Submission evaluation stages and logs." },
      { name: "robots", content: "noindex" },
    ],
  }),
  component: SubmissionDetail,
});

function SubmissionDetail() {
  const { id } = Route.useParams();
  const qc = useQueryClient();

  const { data, error, isLoading } = useQuery({
    queryKey: ["submission", id],
    queryFn: () => api.getSubmission(id),
    refetchInterval: (q) => {
      const d = q.state.data as Submission | undefined;
      if (!d) return 3000;
      const any =
        d.build.status === "running" ||
        d.oracle.status === "running" ||
        d.nop.status === "running" ||
        d.agent_trials.status === "running" ||
        d.sufficiency.status === "running" ||
        d.sufficiency.status === "pending" ||
        isActive(d.sufficiency.second_opinion?.status ?? "not-run") ||
        isActive(d.edge_cases.second_opinion?.status ?? "not-run") ||
        isActive(d.weak_probe.second_opinion?.status ?? "not-run") ||
        isActive(d.failure_analysis.status) ||
        isActive(d.variant_probe.status) ||
        isActive(d.weak_probe.status) ||
        isActive(d.edge_cases.status) ||
        isActive(d.cheat_trial.status) ||
        isActive(d.rubric_check.status) ||
        isActive(d.answer_exposure.status) ||
        isActive(d.worker_probe?.status ?? "not-run") ||
        isActive(d.hash_proof?.status ?? "not-run") ||
        isActive(d.evidence_set?.status ?? "not-run") ||
        isActive(d.tier0.status) ||
        isActive(d.tier1.status) ||
        isActive(d.tier2.status) ||
        isActive(d.image_inventory.status) ||
        isActive(d.fresh_build.status) ||
        isActive(d.verifier_soak?.status ?? "not-run") ||
        isActive(d.regrade?.status ?? "not-run") ||
        (d.oracle.stress_runs ?? []).some((r) => r.reward == null && !r.logs) ||
        d.build.status === "pending";
      return any ? 2500 : false;
    },
  });

  // Any individual run (a check, a second opinion) also refreshes the Run checks page and the task list.
  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: ["pipeline", id] });
    void qc.invalidateQueries({ queryKey: ["submissions"] });
    return qc.invalidateQueries({ queryKey: ["submission", id] });
  };

  // What each card and trial has cost so far (the Cost card at the end; every card also shows its own figure).
  const { data: cost } = useCost(id);

  // Reward Kit: the Harbor version in use against what its Worker needs, and the version recorded.
  const { data: versions } = useQuery({
    queryKey: ["versions"],
    queryFn: () => api.versions(),
    staleTime: 5 * 60 * 1000,
    retry: false,
  });
  const { data: changes } = useQuery({
    queryKey: ["changes", id],
    queryFn: () => api.changes(id),
    staleTime: 60_000,
    retry: false,
  });

  const { sections, mEvidence } = useStageSections(id, data, invalidate);

  if (isLoading) {
    return (
      <PageShell>
        <div className="p-8 text-sm text-muted-foreground">Loading…</div>
      </PageShell>
    );
  }
  if (error || !data || !sections) {
    return (
      <PageShell>
        <div className="p-8 text-sm text-red-600">
          Failed to load: {(error as Error)?.message ?? "unknown error"}
        </div>
      </PageShell>
    );
  }

  const validated = data.files_ready === true;

  // `extra` is the panels this page nests inside a card; the agent card takes them before its list.
  const card = (key: keyof typeof sections, extra?: ReactNode) => {
    const { controls, notices, report, warnings: _, ...head }: StageSection = sections[key];
    return (
      <StageCard {...head}>
        {controls}
        {notices}
        {key === "agent_trials" && extra}
        {report}
        {key !== "agent_trials" && extra}
      </StageCard>
    );
  };

  return (
    <PageShell>
      <div className="mb-6">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <h1 className="text-2xl font-semibold tracking-tight">
              {data.task_name || "Untitled task"}
            </h1>
            <div className="mt-1 text-sm text-muted-foreground">
              <span className="font-mono">{data.id}</span> · uploaded {formatDate(data.uploaded_at)}
            </div>
            {versions && (
              <div
                className={`mt-0.5 text-xs ${versions.harbor.worker_supported === false ? "text-amber-600 dark:text-amber-400" : "text-muted-foreground"}`}
                title={versions.notes.join("\n")}
              >
                Harbor {versions.harbor.version} · Reward Kit {versions.reward_kit.pinned_version}{" "}
                (what Terminal-Bench 4.1 pins)
                {versions.harbor.worker_supported === false &&
                  ` · Reward Kit's Worker needs Harbor ${versions.harbor.min_for_reward_kit_worker}+`}
              </div>
            )}
          </div>
          <div className="flex items-center gap-2">
            <StatusBadge status={data.build.status} label="build" />
            {data.build.image_tag && (
              <span className="rounded bg-muted px-2 py-0.5 font-mono text-xs">
                {data.build.image_tag}
              </span>
            )}
            <Button
              variant="outline"
              size="sm"
              onClick={() => mEvidence.mutate()}
              disabled={mEvidence.isPending}
            >
              {mEvidence.isPending ? "Preparing…" : "Download Evidence"}
            </Button>
          </div>
        </div>
      </div>

      <PipelinePanel id={id} onChange={invalidate} />
      {changes?.against && changes.counts && <ChangesBanner changes={changes} />}
      {data.checksum.consistent === false && (
        <div className="mb-6 flex items-start gap-2 rounded-md border border-red-500/30 bg-red-500/10 p-3 text-sm text-red-700 dark:text-red-400">
          <span>
            <strong>Task version mismatch:</strong> {data.checksum.mismatched.join(", ")} ran
            against a different task checksum than the rest of this submission&apos;s runs (
            <span className="font-mono text-xs">{data.checksum.canonical}</span>). Every gate result
            here may describe a different task version, not one frozen submission — re-run the
            affected stages before trusting this report.
          </span>
        </div>
      )}

      {!validated && (
        <div className="mb-4 rounded-md border border-border bg-muted/40 p-3 text-sm">
          Start with <strong>Validate &amp; Build</strong> in step 1. Until the zip is unpacked, the
          checks and most buttons below are greyed out.
        </div>
      )}
      <div className="grid gap-4 md:grid-cols-2">
        <div className="md:col-span-2">
          <h2 className="text-lg font-semibold">1. Unpack and check the files</h2>
          <p className="text-xs text-muted-foreground">
            Start with Validate &amp; Build. The other checks here read only the unpacked files: no
            agent runs and no model cost.
          </p>
        </div>
        {card("build")}
        {card("ai_judge_review")}
        {card("static_checks", sections.hash_proof.controls)}
        {card("tb_static_checks")}
        {card("grader_isolation")}
        {card("leakage_scan")}
        {card("answer_exposure")}
        {card("ai_detection")}

        <div className="md:col-span-2">
          <h2 className="text-lg font-semibold">2. Run the task</h2>
          <p className="text-xs text-muted-foreground">
            Needs the image built. The Oracle runs every declared solution and gates everything in
            steps 3 and below; no model cost.
          </p>
        </div>
        {card("oracle")}
        {card("nop")}
        {card("image_inventory")}
        {card("fresh_build")}
        {card("verifier_soak")}
        {card("worker_probe")}

        <div className="md:col-span-2">
          <h2 className="text-lg font-semibold">3. Check the instruction and probe the grader</h2>
          <p className="text-xs text-muted-foreground">
            Needs a passing Oracle. The judges and Tiers 1 and 2 spend model credits.
          </p>
        </div>
        {card("sufficiency")}
        {card("edge_cases")}
        {card("rubric_check")}
        {card("variant_probe")}
        {card("weak_probe")}
        {card("tier0")}
        {card("tier1")}
        {card("tier2")}

        {/* All tiers */}
        <section className="rounded-lg border border-border p-4">
          <h3 className="font-semibold">{sections.tier_cycle.title}</h3>
          <p className="mt-1 text-xs text-muted-foreground">{sections.tier_cycle.description}</p>
          {sections.tier_cycle.controls}
          {sections.tier_cycle.report}
        </section>
        {card("cheat_trial")}

        <div className="md:col-span-2">
          <h2 className="text-lg font-semibold">Agent trials</h2>
          <p className="text-xs text-muted-foreground">
            Needs the image built and a passing Oracle. Agent trials and evidence sets spend real
            credits.
          </p>
        </div>
        {card(
          "agent_trials",
          <>
            {sections.evidence_set.controls}
            {sections.agent_rubric.controls}
          </>,
        )}

        <div className="md:col-span-2">
          <h2 className="text-lg font-semibold">After the agent trials</h2>
          <p className="text-xs text-muted-foreground">
            These read the agent trials&apos; results, so they stay greyed out until the trials have
            finished.
          </p>
        </div>
        {card("regrade")}
        {card("failure_analysis")}
        {card("review_report")}

        {sections.results_review.report}

        <CostCard cost={cost} />
      </div>
    </PageShell>
  );
}

function PageShell({ children }: { children: React.ReactNode }) {
  return (
    <div className="min-h-screen bg-background">
      <div className="mx-auto max-w-6xl px-6 py-8">
        <div className="mb-4 flex items-center gap-4 text-sm text-muted-foreground">
          <Link to="/" className="inline-flex items-center gap-1.5 hover:text-foreground">
            <ArrowLeft className="h-4 w-4" /> All submissions
          </Link>
          <ClassicNewPageLink />
        </div>
        {children}
      </div>
    </div>
  );
}

// The older card layout, kept for now; the submission page is /submissions/$id.
function ClassicNewPageLink() {
  const { id } = Route.useParams();
  return (
    <Link to="/submissions/$id" params={{ id }} className="hover:text-foreground">
      Back to the run console
    </Link>
  );
}

function StageCard({
  title,
  description,
  status,
  reward,
  wide,
  children,
}: {
  title: string;
  description: string;
  status: StageStatus;
  reward?: 0 | 1 | null;
  wide?: boolean;
  children: React.ReactNode;
}) {
  const { id } = Route.useParams();
  const { data: cost } = useCost(id);
  const spent = cost?.by_card.find((c) => c.card === title)?.cost_usd;
  // Some "failed" results show no real problem: those cards say "Needs a look" in amber, with why.
  const { data: pipeline } = useQuery({
    queryKey: ["pipeline", id],
    queryFn: () => api.pipeline(id),
  });
  const look = AMBER_CARD_KEYS[title] ? pipeline?.amber[AMBER_CARD_KEYS[title]] : undefined;
  return (
    <div
      className={`flex flex-col gap-3 rounded-lg border border-border bg-card p-4${wide ? " md:col-span-2" : ""}`}
    >
      <div className="flex items-start justify-between gap-2">
        <div>
          <h3 className="text-base font-semibold">{title}</h3>
          <p className="text-xs text-muted-foreground">{description}</p>
        </div>
        <div className="flex items-center gap-2">
          {spent != null && (
            <span
              className="font-mono text-xs text-muted-foreground"
              title="Recorded LLM spend on this card so far"
              data-testid="card-cost"
            >
              {usd(spent)}
            </span>
          )}
          {reward != null && (
            <span className="rounded bg-muted px-2 py-0.5 font-mono text-xs">reward {reward}</span>
          )}
          {look && status !== "running" && status !== "pending" ? (
            <span
              className="rounded-full border border-amber-500/40 bg-amber-500/10 px-2.5 py-0.5 text-xs font-medium text-amber-700 dark:text-amber-400"
              title={look}
            >
              Needs a look
            </span>
          ) : (
            <StatusBadge status={status} />
          )}
        </div>
      </div>
      {look && <p className="text-xs text-amber-700 dark:text-amber-400">{look}</p>}
      {children}
    </div>
  );
}

function formatDate(iso: string) {
  try {
    return new Date(iso).toLocaleString();
  } catch {
    return iso;
  }
}
