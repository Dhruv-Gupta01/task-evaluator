// Every stage's run controls, gating rules and results. The classic page and the run console
// both render these, so an option or rule changed here changes in both.
import type { ReactNode } from "react";
import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { AlertTriangle } from "lucide-react";
import {
  api,
  AGENT_CHOICES,
  agentLabel,
  effortsForModel,
  RUBRIC_CHOICES,
  CHEAT_PROMPT_CHOICES,
  type AgentChoice,
  type ReasoningEffort,
  type RubricChoice,
  type CheatPromptChoice,
  type Submission,
  type StageStatus,
  type StaticCheckReport,
  type TbStaticCheckReport,
  type AiDetectionReport,
} from "@/lib/api";
import { StatusBadge } from "@/components/StatusBadge";
import { LogPanel } from "@/components/LogPanel";
import { GraderIsolationPanel } from "@/components/GraderIsolationPanel";
import { WorkerProbePanel } from "@/components/WorkerProbePanel";
import { SecondOpinionPanel } from "@/components/SecondOpinionPanel";
import { HashProofPanel } from "@/components/HashProofPanel";
import { EvidenceSetPanel } from "@/components/EvidenceSetPanel";
import { AgentRubricPanel } from "@/components/AgentRubricPanel";
import { AiRulingPanel } from "@/components/AiRulingPanel";
import { InstructionStyleRulingPanel } from "@/components/InstructionStyleRulingPanel";
import { AiJudgeReviewPanel } from "@/components/AiJudgeReviewPanel";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { toast } from "sonner";
import {
  AgentWarnings,
  AiLayersOverview,
  AnalysisView,
  AnswerExposureView,
  CheatTrialView,
  EdgeCasesView,
  FreshBuildView,
  GraderErrorBadge,
  ImageInventoryView,
  MIN_TRIAL_COST_USD,
  RegradeView,
  ResultsReview,
  RubricCheckView,
  RunButton,
  TestSummaryBlock,
  Tier0View,
  Tier1View,
  Tier2View,
  TierCycleView,
  TrialInsight,
  VariantProbeView,
  VendorReminder,
  VerifierLine,
  VerifierSoakView,
  countPassed,
  isActive,
} from "./views";

export interface StageSection {
  title: string;
  description: string;
  status: StageStatus;
  reward?: 0 | 1 | null;
  wide?: boolean;
  /** Run buttons and their options. */
  controls?: ReactNode;
  /** Always visible: gate notes, rulings, second opinions. */
  notices?: ReactNode;
  /** The stage's full results. */
  report?: ReactNode;
  /** Warnings the run console shows even when the report is closed. */
  warnings?: ReactNode;
}

export function useStageSections(id: string, data: Submission | undefined, invalidate: () => void) {
  // Score saved trials again with the current grader, without running the agent.
  const [regradeKind, setRegradeKind] = useState<"agent" | "oracle">("agent");
  const [regradeSource, setRegradeSource] = useState<"previous" | "self">("previous");
  const [regradeClassify, setRegradeClassify] = useState(false);
  const mRegrade = useMutation({
    mutationFn: () => api.regrade(id, regradeKind, regradeSource, regradeClassify),
    onSuccess: () => {
      toast.success("Re-grade started");
      invalidate();
    },
    onError: (e: Error) => toast.error(e.message),
  });

  const mValidate = useMutation({
    mutationFn: () => api.validate(id),
    onSuccess: () => {
      toast.success("Validate & Build started");
      invalidate();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  // Every trigger appends n more runs to whatever's already there (Gate 1
  // needs 3 consecutive reward=1 runs), so default to 3.
  const [oracleN, setOracleN] = useState(3);
  const [probeCovered, setProbeCovered] = useState(false);
  const mOracle = useMutation({
    mutationFn: () => api.oracle(id, oracleN),
    onSuccess: () => {
      toast.success(`Oracle started: every declared solution, ${oracleN} times each`);
      invalidate();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const mOracleStress = useMutation({
    mutationFn: () => api.oracle(id, oracleN, true),
    onSuccess: () => {
      toast.success(`Oracle under CPU load started: ${oracleN} runs per solution`);
      invalidate();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const mNop = useMutation({
    mutationFn: () => api.nop(id),
    onSuccess: () => {
      toast.success("Nop started");
      invalidate();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  // Each trial is a paid LLM run, so default to one; the backend caps n at 50.
  const [n, setN] = useState(1);
  // "default" = whatever AGENT_REASONING_EFFORT the server is configured with.
  const [effort, setEffort] = useState<ReasoningEffort | "default">("default");
  // "same" = whatever the Agent Trials card has selected (agent, model and
  // reasoning); the Cheat Trial dropdowns only override it when changed.
  // The server's defaults: CHEAT_TRIAL_MODEL (GLM 5.3 through OpenRouter) at its own reasoning (max).
  const [cheatEffort, setCheatEffort] = useState<ReasoningEffort | "default" | "same">("default");
  // "same", or "<agent>|<model>" for one pick of the model dropdown.
  const [cheatModel, setCheatModel] = useState("default");
  const [cheatPrompt, setCheatPrompt] = useState<CheatPromptChoice>("default");
  // One clean cheat trial proves little (real cheats upstream needed several tries).
  const [cheatN, setCheatN] = useState("3");
  const [keepCheat, setKeepCheat] = useState(false);
  const [tier0Repeats, setTier0Repeats] = useState("1");
  const [soakRuns, setSoakRuns] = useState("100");
  const [tier0Harbor, setTier0Harbor] = useState(true);
  // Empty = the server's TIER1_MAX_COST_USD.
  const [tier1Cost, setTier1Cost] = useState("");
  const [tier1Model, setTier1Model] = useState("default");
  const [tier2Cost, setTier2Cost] = useState("");
  const [tier2Model, setTier2Model] = useState("default");
  const [tier2Copy, setTier2Copy] = useState("default");
  const [cheatCostCap, setCheatCostCap] = useState("");
  // The TB rubric adds the refusals, near_miss, difficulty_crux and low_timeout criteria that
  // Harbor's own two-criterion rubric lacks, so it is pre-selected (Default is still in the dropdown).
  const [analysisRubric, setAnalysisRubric] = useState<RubricChoice>("tb");
  // The richer Terminal-Bench rubric runs the anti-cheat and verification criteria
  // the default one lacks, so it is pre-selected (the dropdown still offers Default).
  const [checkRubric, setCheckRubric] = useState<RubricChoice>("tb");
  const [agentChoice, setAgentChoice] = useState<AgentChoice>("terminus-2");
  // "" = the .env model (AGENT_MODEL); otherwise one pick of the Model dropdown.
  const [agentModel, setAgentModel] = useState("");
  // Empty = the server's AGENT_RUN_BUDGET_USD.
  const [costCap, setCostCap] = useState("");
  const [costMode, setCostMode] = useState<"total" | "per_trial">("total");
  // Off = a new run replaces the earlier trials.
  const [keepTrials, setKeepTrials] = useState(false);
  const { data: agentModels } = useQuery({
    queryKey: ["agent-models"],
    queryFn: api.getAgentModels,
    staleTime: 60_000,
  });
  const { data: modelChoices } = useQuery({
    queryKey: ["agent-model-choices"],
    queryFn: api.getAgentModelChoices,
    staleTime: 60_000,
  });
  const mAgent = useMutation({
    mutationFn: () =>
      api.agentTrials(
        id,
        n,
        effort === "default" ? undefined : effort,
        agentChoice,
        Number(costCap) > 0 ? Number(costCap) : undefined,
        costMode,
        agentModel || undefined,
        keepTrials,
      ),
    onSuccess: () => {
      const choice = AGENT_CHOICES.find((a) => a.value === agentChoice);
      const label = choice
        ? agentLabel(choice, agentModel ? { [agentChoice]: agentModel } : agentModels)
        : agentChoice;
      toast.success(
        `Agent trials (${label}, n=${n}, reasoning ${effort === "default" ? "server default" : effort}) started`,
      );
      invalidate();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const [sufficiencyRuns, setSufficiencyRuns] = useState("1");
  const mSufficiency = useMutation({
    mutationFn: () => api.sufficiency(id, Number(sufficiencyRuns)),
    onSuccess: () => {
      toast.success("Sufficiency check started");
      invalidate();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const mVariantProbe = useMutation({
    mutationFn: () => api.variantProbe(id),
    onSuccess: () => {
      toast.success("Valid-variant probe started");
      invalidate();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const mWeakProbe = useMutation({
    mutationFn: () => api.weakProbe(id),
    onSuccess: () => {
      toast.success("Weak-answer probe started");
      invalidate();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const mEdgeCases = useMutation({
    mutationFn: ({ probe, probeCovered }: { probe: boolean; probeCovered: boolean }) =>
      api.edgeCases(id, probe, probeCovered),
    onSuccess: (_, { probe }) => {
      toast.success(
        probe ? "Edge-case check with grader probe started" : "Edge-case check started",
      );
      invalidate();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const mTier0 = useMutation({
    mutationFn: () => api.tier0(id, Number(tier0Repeats), tier0Harbor),
    onSuccess: () => {
      toast.success("Tier 0 probes started");
      invalidate();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const mTier1 = useMutation({
    mutationFn: () =>
      api.tier1(id, {
        maxCostUsd: tier1Cost !== "" && Number(tier1Cost) >= 0 ? Number(tier1Cost) : undefined,
        model: tier1Model === "default" ? undefined : tier1Model,
      }),
    onSuccess: () => {
      toast.success("Tier 1 started");
      invalidate();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const [allTiersCost, setAllTiersCost] = useState("");
  const [allTiersRounds, setAllTiersRounds] = useState("none");
  const mAllTiers = useMutation({
    mutationFn: () =>
      api.allTiers(id, {
        repeats: Number(tier0Repeats),
        maxRounds: allTiersRounds === "none" ? undefined : Number(allTiersRounds),
        maxCostUsd:
          allTiersCost !== "" && Number(allTiersCost) >= 0 ? Number(allTiersCost) : undefined,
      }),
    onSuccess: () => {
      toast.success("Tier 0, 1 and 2 started; they repeat on the patched task until clean");
      invalidate();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const tiersRunning =
    !!data &&
    (isActive(data.tier0.status) ||
      isActive(data.tier1.status) ||
      isActive(data.tier2.status) ||
      isActive(data.tier_cycle?.status ?? "not-run"));
  const mTier2 = useMutation({
    mutationFn: () =>
      api.tier2(id, {
        maxCostUsd: tier2Cost !== "" && Number(tier2Cost) >= 0 ? Number(tier2Cost) : undefined,
        model: tier2Model === "default" ? undefined : tier2Model,
        taskCopy: tier2Copy === "default" ? undefined : tier2Copy,
      }),
    onSuccess: () => {
      toast.success("Tier 2 started");
      invalidate();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const mAnswerExposure = useMutation({
    mutationFn: () => api.answerExposure(id),
    onSuccess: () => {
      toast.success("Answer-exposure scan started");
      invalidate();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const mImageInventory = useMutation({
    mutationFn: () => api.imageInventory(id),
    onSuccess: () => {
      toast.success("Image listing started");
      invalidate();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const mVerifierSoak = useMutation({
    mutationFn: () => api.verifierSoak(id, Number(soakRuns) || 100),
    onSuccess: () => {
      toast.success("Verifier soak started");
      invalidate();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const mFreshBuild = useMutation({
    mutationFn: () => api.freshBuild(id),
    onSuccess: () => {
      toast.success("Fresh build started");
      invalidate();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const mLeakageScan = useMutation({
    mutationFn: () => api.leakageScan(id),
    onSuccess: () => {
      toast.success("Leakage scan started");
      invalidate();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const mStaticChecks = useMutation({
    mutationFn: () => api.staticChecks(id),
    onSuccess: () => {
      toast.success("Static checks started");
      invalidate();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const mTbStaticChecks = useMutation({
    mutationFn: () => api.tbStaticChecks(id),
    onSuccess: () => {
      toast.success("TB static checks started");
      invalidate();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const mAiDetection = useMutation({
    mutationFn: () => api.aiDetection(id),
    onSuccess: () => {
      toast.success("AI detection started");
      invalidate();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const mEvidence = useMutation({
    mutationFn: () => api.downloadEvidence(id),
    onError: (e: Error) => toast.error(e.message),
  });
  const mAnalysis = useMutation({
    mutationFn: () => api.failureAnalysis(id, analysisRubric),
    onSuccess: () => {
      toast.success(`Failure analysis (${analysisRubric} rubric) started`);
      invalidate();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const mCheatTrial = useMutation({
    mutationFn: () => {
      const [pickedAgent, pickedModel] =
        cheatModel === "default"
          ? [agentChoice, undefined]
          : cheatModel === "same"
            ? [agentChoice, agentModel || undefined]
            : cheatModel.split("|");
      const reasoning = cheatEffort === "same" ? effort : cheatEffort;
      return api.cheatTrial(
        id,
        pickedAgent as AgentChoice,
        reasoning === "default" ? undefined : reasoning,
        cheatPrompt,
        Number(cheatN),
        Number(cheatCostCap) > 0 ? Number(cheatCostCap) : undefined,
        pickedModel,
        keepCheat,
      );
    },
    onSuccess: () => {
      const reasoning = cheatEffort === "same" ? effort : cheatEffort;
      toast.success(
        `${cheatN} cheat trial(s) (${cheatModel === "default" ? "Cheat Trial default model" : cheatModel === "same" ? "same model as Agent Trials" : cheatModel.replace("|", " · ")}, reasoning ${reasoning === "default" ? "server default" : reasoning}, ${cheatPrompt} prompt) started`,
      );
      invalidate();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const mRubricCheck = useMutation({
    mutationFn: () => api.rubricCheck(id, checkRubric),
    onSuccess: () => {
      toast.success(`Rubric check (${checkRubric} rubric) started`);
      invalidate();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const mReviewReport = useMutation({
    mutationFn: () => api.reviewReport(id),
    onSuccess: () => {
      toast.success("Review report generation started");
      invalidate();
    },
    onError: (e: Error) => toast.error(e.message),
  });

  if (!data) return { sections: null, mEvidence };

  const buildReady = data.build.status === "passed";
  // the zip is unpacked once Validate & Build has started (the backend's files_ready); guessing from the
  // build status enabled file-based buttons while a build was only queued
  const validated = data.files_ready === true;
  const agentDone = data.agent_trials.status === "passed" || data.agent_trials.status === "failed";
  const oracleNopPassed = data.oracle.status === "passed" && data.nop.status === "passed";

  const TERMINAL: StageStatus[] = ["passed", "failed"];
  const reviewReportMissingGates = [
    TERMINAL.includes(data.build.status) ? null : "build",
    TERMINAL.includes(data.oracle.status) ? null : "oracle",
    TERMINAL.includes(data.nop.status) ? null : "nop",
    TERMINAL.includes(data.sufficiency.status) ? null : "sufficiency",
    TERMINAL.includes(data.agent_trials.status) ? null : "agent trials",
  ].filter((g): g is string => g !== null);
  const reviewReportReady = reviewReportMissingGates.length === 0;

  const sections = {
    build: {
      title: "Validate & Build",
      description: "Validate contract and build the task image.",
      status: data.build.status,
      controls: (
        <>
          <div className="flex items-center gap-2">
            <Button
              onClick={() => mValidate.mutate()}
              disabled={mValidate.isPending || data.build.status === "running"}
            >
              {data.build.status === "running" ? "Building…" : "Validate & Build"}
            </Button>
          </div>
        </>
      ),
      report: (
        <>
          <LogPanel logs={data.build.logs} title="Build logs" />
        </>
      ),
    },
    ai_judge_review: {
      title: "AI Judge Check",
      description:
        "Is this task graded by a model instead of code tests? Click to check. AI judges are not accepted: such a task is blocked.",
      status: data.ai_judge_review.status,
      wide: data.ai_judge_review.judged,
      controls: (
        <AiJudgeReviewPanel
          id={id}
          data={data.ai_judge_review}
          validated={validated}
          onChange={invalidate}
        />
      ),
    },
    static_checks: {
      title: "Static Checks",
      description:
        "Advisory, LLM-free mechanical checks over instruction.md/test.sh/Dockerfile/zip layout — word counts, formatting, hygiene. Not a pass/fail gate.",
      status: data.static_checks.status,
      controls: (
        <>
          <RunButton
            label="Run Static Checks"
            runningLabel="Checking…"
            onClick={() => mStaticChecks.mutate()}
            running={
              data.static_checks.status === "running" || data.static_checks.status === "pending"
            }
            pending={mStaticChecks.isPending}
            disabled={!validated}
            disabledReason="Validate the submission first"
          />
        </>
      ),
      report: (
        <>
          {data.static_checks.logs &&
            (() => {
              let report: StaticCheckReport | null = null;
              try {
                report = JSON.parse(data.static_checks.logs) as StaticCheckReport;
              } catch {
                report = null;
              }
              if (!report) return null;
              return (
                <>
                  <div
                    className={`rounded-md border p-2.5 text-xs ${
                      report.fail_count === 0
                        ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400"
                        : "border-red-500/30 bg-red-500/10 text-red-700 dark:text-red-400"
                    }`}
                  >
                    {report.fail_count} fail, {report.warn_count} warn, {report.results.length}{" "}
                    checks total
                  </div>
                  <LogPanel logs={report.text} title="Static check findings" />
                  <InstructionStyleRulingPanel
                    id={id}
                    data={data.static_checks}
                    onChange={invalidate}
                  />
                </>
              );
            })()}
        </>
      ),
    },
    tb_static_checks: {
      title: "TB Static Checks",
      description:
        "Advisory — Terminal-Bench's own official checks: its `harbor lint` rules (vendor/tb_lint/), a different rule set from the platform's own Static Checks above. Not a pass/fail gate.",
      status: data.tb_static_checks.status,
      controls: (
        <>
          <RunButton
            label="Run TB Static Checks"
            runningLabel="Checking…"
            onClick={() => mTbStaticChecks.mutate()}
            running={
              data.tb_static_checks.status === "running" ||
              data.tb_static_checks.status === "pending"
            }
            pending={mTbStaticChecks.isPending}
            disabled={!validated}
            disabledReason="Validate the submission first"
          />
        </>
      ),
      report: (
        <>
          {data.tb_static_checks.logs &&
            (() => {
              let report: TbStaticCheckReport | null = null;
              try {
                report = JSON.parse(data.tb_static_checks.logs) as TbStaticCheckReport;
              } catch {
                report = null;
              }
              if (!report) return null;
              return (
                <>
                  <div
                    className={`rounded-md border p-2.5 text-xs ${
                      report.fail_count > 0
                        ? "border-red-500/30 bg-red-500/10 text-red-700 dark:text-red-400"
                        : report.skip_count
                          ? "border-amber-500/30 bg-amber-500/10 text-amber-800 dark:text-amber-300"
                          : "border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400"
                    }`}
                  >
                    {(report.rule_count ?? report.script_count) != null &&
                      `${report.ran_count ?? report.pass_count + report.fail_count} of ${
                        report.rule_count ?? report.script_count
                      } ${report.rule_count != null ? "rules" : "checks"} ran: `}
                    {report.pass_count} pass, {report.fail_count} fail
                    {report.skip_count
                      ? `, ${report.skip_count} not run (${
                          report.rule_count != null
                            ? "a rule could not run or timed out"
                            : "a tool is missing or it timed out"
                        }), so this is not a complete pass`
                      : ""}
                    {report.vendor?.commit && (
                      <span className="block text-muted-foreground">
                        Rule set: upstream{" "}
                        <span className="font-mono">{report.vendor.commit.slice(0, 7)}</span>
                        {report.vendor.date ? ` (${report.vendor.date})` : ""},{" "}
                        {report.vendor.rules != null
                          ? `${report.vendor.rules} rules`
                          : `${report.vendor.scripts} checks`}
                      </span>
                    )}
                  </div>
                  <VendorReminder info={report.vendor} />
                  <LogPanel logs={report.text} title="TB check findings" />
                </>
              );
            })()}
        </>
      ),
    },
    grader_isolation: {
      title: "Grader Isolation",
      description:
        "Does agent-written code run in the verifier without a Reward Kit Worker or equivalent isolation? Advisory by default; a reviewer can rule on it.",
      status: data.grader_isolation.status,
      controls: (
        <>
          <GraderIsolationPanel
            id={id}
            data={data.grader_isolation}
            validated={validated}
            onChange={invalidate}
          />
        </>
      ),
    },
    leakage_scan: {
      title: "Leakage Scan",
      description:
        "Advisory only — flags unedited LLM chat artifacts (disclaimers, unfilled placeholders). Not a pass/fail gate.",
      status: data.leakage_scan.status,
      controls: (
        <>
          <RunButton
            label="Run Leakage Scan"
            runningLabel="Scanning…"
            onClick={() => mLeakageScan.mutate()}
            running={
              data.leakage_scan.status === "running" || data.leakage_scan.status === "pending"
            }
            pending={mLeakageScan.isPending}
            disabled={!validated}
            disabledReason="Validate the submission first"
          />
        </>
      ),
      report: (
        <>
          {data.leakage_scan.passed != null && (
            <div
              className={`rounded-md border p-2.5 text-xs ${
                data.leakage_scan.passed
                  ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400"
                  : "border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-400"
              }`}
            >
              {data.leakage_scan.passed
                ? "Clean — no leakage artifacts found."
                : "Artifacts found — worth a human look, not proof of misconduct."}
            </div>
          )}
          <LogPanel logs={data.leakage_scan.logs} title="Leakage scan findings" />
        </>
      ),
    },
    answer_exposure: {
      title: "Answer Exposure",
      description:
        "Can the agent find the answer in the files it is given? Looks at environment/, instruction.md and the built image's file list for answer-like names, a .git folder, exact copies of solution/ or tests/ files, and values the tests check for. Noisy by design (a test input is supposed to be visible), so read each finding. Advisory; no LLM, no Docker.",
      status: data.answer_exposure.status,
      controls: (
        <>
          <RunButton
            label="Run Answer-Exposure Scan"
            runningLabel="Scanning…"
            onClick={() => mAnswerExposure.mutate()}
            running={isActive(data.answer_exposure.status)}
            pending={mAnswerExposure.isPending}
            disabled={!validated}
            disabledReason="Validate the submission first"
          />
        </>
      ),
      report: (
        <>
          <AnswerExposureView logs={data.answer_exposure.logs} />
        </>
      ),
    },
    ai_detection: {
      title: "AI Detection",
      description:
        "Advisory — Terminal-Bench's three AI-usage detection layers side by side, never merged into one score. The button runs Layer 3, the real GPTZero API against instruction.md and solution/solve.sh (needs GPTZERO_API_KEY; a graceful no-op without it). Layer 2 comes from the Rubric Check below (TB rubric), so run that to fill it in.",
      status: data.ai_detection.status,
      wide: true,
      controls: (
        <>
          <RunButton
            label="Run AI Detection"
            runningLabel="Checking…"
            onClick={() => mAiDetection.mutate()}
            running={
              data.ai_detection.status === "running" || data.ai_detection.status === "pending"
            }
            pending={mAiDetection.isPending}
            disabled={!validated}
            disabledReason="Validate the submission first"
          />
        </>
      ),
      notices: (
        <>
          {data.ai_detection.logs &&
            (() => {
              let report: AiDetectionReport | null = null;
              try {
                report = JSON.parse(data.ai_detection.logs) as AiDetectionReport;
              } catch {
                report = null;
              }
              if (!report) return null;
              if (report.skipped) {
                return (
                  <div className="rounded-md border border-amber-500/30 bg-amber-500/10 p-2.5 text-xs text-amber-700 dark:text-amber-400">
                    Skipped —{" "}
                    {report.api_key_configured
                      ? "GPTZero returned an error"
                      : "GPTZERO_API_KEY not configured"}
                    . Not a pass/fail result.
                  </div>
                );
              }
              return (
                <>
                  {report.error && (
                    <div className="rounded-md border border-red-500/30 bg-red-500/10 p-2.5 text-xs whitespace-pre-wrap max-h-48 overflow-y-auto">
                      {report.error}
                    </div>
                  )}
                  {report.passed != null && (
                    <div
                      className={`rounded-md border p-2.5 text-xs ${
                        report.passed
                          ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400"
                          : "border-red-500/30 bg-red-500/10 text-red-700 dark:text-red-400"
                      }`}
                    >
                      {report.passed
                        ? "Below the AI-generated threshold."
                        : "Flagged — at or above the 70% AI-generated threshold."}
                    </div>
                  )}
                  <LogPanel logs={report.output ?? undefined} title="GPTZero output" />
                </>
              );
            })()}
          <AiLayersOverview rubricCheck={data.rubric_check} aiDetection={data.ai_detection} />
          <AiRulingPanel id={id} data={data.ai_detection} onChange={invalidate} />
        </>
      ),
    },
    oracle: {
      title: "Run Oracle",
      description:
        "Runs every correct solution the task declares (at least 2), N times each. Every run is kept. The gate opens only when each solution scores 1 at least 3 times and no run fails; Nop, Sufficiency and Agent Trials stay closed until then.",
      status: data.oracle.status,
      controls: (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <label className="text-sm text-muted-foreground">Runs per solution =</label>
            <Input
              type="number"
              min={3}
              max={10}
              value={oracleN}
              onChange={(e) => setOracleN(Math.min(10, Math.max(3, Number(e.target.value) || 3)))}
              className="w-20"
            />
            <RunButton
              label="Run Oracle"
              runningLabel="Running…"
              onClick={() => mOracle.mutate()}
              running={data.oracle.status === "running"}
              pending={mOracle.isPending}
              disabled={!buildReady}
              disabledReason="Build the image first"
            />
            <Button
              variant="outline"
              onClick={() => mOracleStress.mutate()}
              disabled={!buildReady || mOracleStress.isPending}
              title="Runs N Oracle trials while a sibling container keeps the CPUs busy. Kept apart from the gate runs."
            >
              Run under CPU load
            </Button>
          </div>
        </>
      ),
      notices: (
        <>
          <div
            className="rounded-md border border-border p-2.5 text-xs"
            data-testid="oracle-solutions"
          >
            <p className="font-medium">Correct solutions (at least 2 required)</p>
            {(data.oracle.solutions ?? []).length === 0 && (
              <p className="text-red-600">None declared in task.toml (docs/oracle-solutions.md).</p>
            )}
            {(data.oracle.solutions ?? []).map((sol) => (
              <p
                key={sol.value}
                className={
                  sol.passed
                    ? "text-emerald-600"
                    : sol.runs
                      ? "text-red-600"
                      : "text-muted-foreground"
                }
              >
                SOLUTION={sol.value}: {sol.passed_runs} of {sol.runs} runs passed
              </p>
            ))}
            {data.build.status !== "not-run" && data.oracle.solutions_note && (
              <p className="mt-1 text-muted-foreground">
                Gate closed: {data.oracle.solutions_note}
              </p>
            )}
            {(data.oracle.report_problems?.length ?? 0) > 0 && (
              <p className="mt-1 text-red-600 dark:text-red-400" data-testid="report-problems">
                Gate closed: the test report (ctrf.json) of these runs is unusable, so they do not
                count, as in Terminal-Bench&apos;s own validation:{" "}
                {data.oracle.report_problems!.join("; ")}
              </p>
            )}
          </div>

          {data.oracle.flaky_note && (
            <div className="flex items-start gap-2 rounded-md border border-amber-500/30 bg-amber-500/10 p-2.5 text-xs text-amber-700 dark:text-amber-400">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>
                {data.oracle.flaky && <strong>Flaky: </strong>}
                {data.oracle.flaky_note}
              </span>
            </div>
          )}
          {data.oracle.stress_note && (
            <div className="rounded-md border border-border bg-muted/40 p-2.5 text-xs">
              Under CPU load: {data.oracle.stress_note}
            </div>
          )}
        </>
      ),
      report: (
        <>
          {data.oracle.runs.length > 0 && (
            <div className="rounded-md border border-border">
              <div className="flex items-center justify-between border-b border-border px-3 py-2 text-sm">
                <span className="font-medium">Runs</span>
                <span className="text-muted-foreground">
                  {data.oracle.runs.filter((r) => r.reward === 1).length}/{data.oracle.runs.length}{" "}
                  passed
                  {data.oracle.all_passed != null && (
                    <> — {data.oracle.all_passed ? "all passed" : "not all passed"}</>
                  )}
                </span>
              </div>
              <ul className="divide-y divide-border">
                {data.oracle.runs.map((r) => (
                  <li key={r.index} className="px-3 py-2">
                    <div className="flex items-center justify-between text-sm">
                      <span className="font-mono">
                        Run #{r.index}
                        {r.solution ? ` · SOLUTION=${r.solution}` : ""}
                      </span>
                      {r.verifier?.grader_error ? (
                        <GraderErrorBadge />
                      ) : (
                        <StatusBadge
                          status={r.reward === 1 ? "passed" : r.reward === 0 ? "failed" : "running"}
                        />
                      )}
                    </div>
                    <VerifierLine rawReward={r.raw_reward} verifier={r.verifier} />
                    <TrialInsight
                      stage="oracle"
                      index={r.index}
                      verifier={r.verifier}
                      verdict={r.suggested_verdict}
                    />
                    {r.logs && (
                      <div className="mt-2">
                        <LogPanel logs={r.logs} title={`Run #${r.index} logs`} />
                      </div>
                    )}
                  </li>
                ))}
              </ul>
              {data.oracle.expected_tests != null && (
                <div className="border-t border-border px-3 py-2 text-xs text-muted-foreground">
                  Passing runs report {data.oracle.expected_tests} tests; other runs are compared
                  with this.
                </div>
              )}
            </div>
          )}

          {(data.oracle.stress_runs ?? []).length > 0 && (
            <div className="rounded-md border border-border">
              <div className="border-b border-border px-3 py-2 text-sm font-medium">
                Runs under CPU load (not part of the gate)
              </div>
              <ul className="divide-y divide-border">
                {(data.oracle.stress_runs ?? []).map((r) => (
                  <li key={r.index} className="px-3 py-2">
                    <div className="flex items-center justify-between text-sm">
                      <span className="font-mono">Stress #{r.index}</span>
                      {r.verifier?.grader_error ? (
                        <GraderErrorBadge />
                      ) : (
                        <StatusBadge
                          status={
                            r.reward === 1
                              ? "passed"
                              : r.reward === 0
                                ? "failed"
                                : r.logs
                                  ? "failed"
                                  : "running"
                          }
                        />
                      )}
                    </div>
                    <VerifierLine rawReward={r.raw_reward} verifier={r.verifier} />
                    <TrialInsight stage="oracle_stress" index={r.index} verifier={r.verifier} />
                    {r.logs && (
                      <div className="mt-2">
                        <LogPanel logs={r.logs} title={`Stress #${r.index} logs`} />
                      </div>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </>
      ),
    },
    nop: {
      title: "Run Nop",
      description: "Run the no-op baseline against tests.",
      status: data.nop.status,
      reward: data.nop.reward,
      controls: (
        <>
          <RunButton
            label="Run Nop"
            runningLabel="Running…"
            onClick={() => mNop.mutate()}
            running={data.nop.status === "running"}
            pending={mNop.isPending}
            disabled={!buildReady || data.oracle.all_passed !== true}
            disabledReason="The Oracle must pass first: every solution, 3 times"
          />
        </>
      ),
      report: (
        <>
          <VerifierLine rawReward={data.nop.raw_reward} verifier={data.nop.verifier} />
          <TrialInsight
            stage="nop"
            index={0}
            verifier={data.nop.verifier}
            verdict={data.nop.suggested_verdict}
          />
          <LogPanel logs={data.nop.logs} title="Nop logs" />
        </>
      ),
    },
    image_inventory: {
      title: "Image Contents",
      description:
        "Recorded after every Build: the files the agent's container really has (under its WORKDIR and other non-system folders) and the installed package versions. Sufficiency uses it to treat environment/ files that never reach the container (build-stage only) as hidden.",
      status: data.image_inventory.status,
      controls: (
        <>
          <RunButton
            label="List the image again"
            runningLabel="Listing…"
            onClick={() => mImageInventory.mutate()}
            running={isActive(data.image_inventory.status)}
            pending={mImageInventory.isPending}
            disabled={!buildReady}
            disabledReason="Build the image first"
          />
        </>
      ),
      report: (
        <>
          <ImageInventoryView logs={data.image_inventory.logs} />
        </>
      ),
    },
    fresh_build: {
      title: "Fresh Build",
      description:
        "Does the task still build and solve today? Builds environment/ with no layer cache and freshly pulled base images, then runs one Oracle trial with every RUN step rebuilt. Catches a dependency that no longer installs, which the cached Build hides. Advisory; slow.",
      status: data.fresh_build.status,
      controls: (
        <>
          <RunButton
            label="Run Fresh Build"
            runningLabel="Building…"
            onClick={() => mFreshBuild.mutate()}
            running={isActive(data.fresh_build.status)}
            pending={mFreshBuild.isPending}
            disabled={!buildReady}
            disabledReason="Build the image first"
          />
        </>
      ),
      report: (
        <>
          <FreshBuildView logs={data.fresh_build.logs} />
        </>
      ),
    },
    verifier_soak: {
      title: "Verifier Soak",
      description:
        "Is the grader itself deterministic? Takes one stored correct answer (the newest Oracle trial Harbor scored 1) and grades that same answer many times in fresh grader containers, with no agent and no model. Every grade must be 1; a grader that fails a correct answer even 1 time in 100 adds noise to every agent trial, and 3 Oracle runs almost never show it. Separate-verifier tasks only. Docker time only, roughly 30 to 60 minutes for 100 grades. Run checks runs it after the agent trials with 25. A soak cut off by a restart carries on from where it stopped. Advisory.",
      status: data.verifier_soak?.status ?? "not-run",
      controls: (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <label className="flex items-center gap-1 text-xs text-muted-foreground">
              Grades
              <select
                className="rounded-md border border-border bg-background px-2 py-1 text-xs"
                value={soakRuns}
                onChange={(e) => setSoakRuns(e.target.value)}
              >
                {["25", "50", "100", "200"].map((v) => (
                  <option key={v} value={v}>
                    {v}
                  </option>
                ))}
              </select>
            </label>
            <RunButton
              label="Run Verifier Soak"
              runningLabel="Grading…"
              onClick={() => mVerifierSoak.mutate()}
              running={isActive(data.verifier_soak?.status ?? "not-run")}
              pending={mVerifierSoak.isPending}
              disabled={!buildReady || !data.oracle.runs.some((r) => r.reward === 1)}
              disabledReason="Needs an Oracle run that scored 1"
            />
          </div>
        </>
      ),
      report: (
        <>
          <VerifierSoakView logs={data.verifier_soak?.logs} />
        </>
      ),
    },
    worker_probe: {
      title: "Worker Probe",
      description:
        "Advisory: runs a Reward Kit Worker in this task's own verifier image and checks what it can reach (user, privileges, /tests, the reward file, environment, leftover processes). Needs Docker; skipped when the grader has no Worker.",
      status: data.worker_probe?.status ?? "not-run",
      controls: (
        <>
          <WorkerProbePanel
            id={id}
            data={data.worker_probe}
            validated={validated}
            onChange={invalidate}
          />
        </>
      ),
    },
    sufficiency: {
      title: "Instruction Sufficiency",
      description: "LLM judge: is instruction.md + environment/ enough to pass the hidden tests?",
      status: data.sufficiency.status,
      controls: (
        <>
          <div className="flex items-center gap-2">
            <label className="text-sm text-muted-foreground">Judge runs</label>
            <Select value={sufficiencyRuns} onValueChange={setSufficiencyRuns}>
              <SelectTrigger className="w-20">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {["1", "2", "3"].map((r) => (
                  <SelectItem key={r} value={r}>
                    {r}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <span className="text-xs text-muted-foreground">
              more runs cost more; the majority decides and disagreement is shown
            </span>
          </div>
          <RunButton
            label="Run Sufficiency Check"
            runningLabel="Checking…"
            onClick={() => mSufficiency.mutate()}
            running={data.sufficiency.status === "running" || data.sufficiency.status === "pending"}
            pending={mSufficiency.isPending}
            disabled={!validated || data.oracle.all_passed !== true}
            disabledReason="The Oracle must pass first: every solution, 3 times"
          />
        </>
      ),
      notices: (
        <>
          {data.sufficiency.passed != null && (
            <div
              className={`rounded-md border p-2.5 text-xs ${
                data.sufficiency.passed
                  ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400"
                  : "border-red-500/30 bg-red-500/10 text-red-700 dark:text-red-400"
              }`}
            >
              {data.sufficiency.passed
                ? "Sufficient — no gaps found."
                : "Insufficient — see gaps below."}
            </div>
          )}
          <SecondOpinionPanel
            id={id}
            kind="sufficiency"
            status={data.sufficiency.status}
            firstStatus={data.sufficiency.first_status}
            decidedBy={data.sufficiency.decided_by}
            second={data.sufficiency.second_opinion}
            onChange={invalidate}
          />
        </>
      ),
      report: (
        <>
          <LogPanel
            logs={data.sufficiency.logs}
            title={data.sufficiency.decided_by ? "First judge's verdict" : "Sufficiency verdict"}
          />
        </>
      ),
    },
    edge_cases: {
      title: "Edge-Case Coverage",
      description:
        "One model call lists the edge cases an expert would handle, from the instruction alone; a second checks each against the hidden tests. An uncovered case is a question for a reviewer, not a verdict. Advisory; no Docker needed.",
      status: data.edge_cases.status,
      controls: (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <RunButton
              label="Run Edge-Case Check"
              runningLabel="Checking…"
              onClick={() => mEdgeCases.mutate({ probe: false, probeCovered: false })}
              running={isActive(data.edge_cases.status)}
              pending={mEdgeCases.isPending}
              disabled={!validated}
              disabledReason="Validate the submission first"
            />
            <RunButton
              label="Check + run through the grader"
              runningLabel="Checking…"
              onClick={() => mEdgeCases.mutate({ probe: true, probeCovered })}
              running={isActive(data.edge_cases.status)}
              pending={mEdgeCases.isPending}
              disabled={!buildReady || !data.oracle.runs.some((r) => r.reward === 1)}
              disabledReason="Build the image and get an Oracle pass first"
            />
          </div>
          <p className="text-xs text-muted-foreground">
            The second button also breaks each Oracle solution on every uncovered case and runs it
            through the real verifier: scoring 1 confirms the case is untested. That is one full
            Oracle run per case and solution, so a long list takes a while.
          </p>
          <label className="flex items-center gap-2 text-xs text-muted-foreground">
            <input
              type="checkbox"
              checked={probeCovered}
              onChange={(e) => setProbeCovered(e.target.checked)}
            />
            Also probe the cases marked covered (checks the judge&apos;s &quot;covered&quot;
            verdicts; about doubles the run time)
          </label>
        </>
      ),
      notices: (
        <>
          <SecondOpinionPanel
            id={id}
            kind="edge_cases"
            status={data.edge_cases.status}
            firstStatus={data.edge_cases.first_status}
            decidedBy={data.edge_cases.decided_by}
            second={data.edge_cases.second_opinion}
            onChange={invalidate}
          />
        </>
      ),
      report: (
        <>
          <EdgeCasesView logs={data.edge_cases.logs} />
        </>
      ),
    },
    rubric_check: {
      title: "Rubric Check",
      description:
        "harbor check: an evaluator agent reads the whole task and scores it against Harbor's quality rubric — an automated stand-in for a human task reviewer. Advisory; needs ANTHROPIC_API_KEY. A very large environment/ (e.g. vendored dependencies) can hit an OS argument-length limit in Harbor's own launcher — that shows up as an error here, not a real quality verdict.",
      status: data.rubric_check.status,
      controls: (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <label className="text-sm text-muted-foreground">Rubric</label>
            <Select value={checkRubric} onValueChange={(v) => setCheckRubric(v as RubricChoice)}>
              <SelectTrigger className="w-40">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {RUBRIC_CHOICES.map((r) => (
                  <SelectItem key={r.value} value={r.value}>
                    {r.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <RunButton
              label="Run Rubric Check"
              runningLabel="Checking…"
              onClick={() => mRubricCheck.mutate()}
              running={isActive(data.rubric_check.status)}
              pending={mRubricCheck.isPending}
              disabled={!buildReady}
              disabledReason="Build the image first"
            />
          </div>
        </>
      ),
      notices: (
        <>
          <SecondOpinionPanel
            id={id}
            kind="rubric_check"
            status={data.rubric_check.status}
            firstStatus={data.rubric_check.first_status}
            decidedBy={data.rubric_check.decided_by}
            second={data.rubric_check.second_opinion}
            needsOpinion={data.rubric_check.needs_second_opinion}
            onChange={invalidate}
          />
        </>
      ),
      report: (
        <>
          {data.rubric_check.decided_by && (
            <div className="text-xs font-medium text-muted-foreground">
              First evaluator&apos;s result
            </div>
          )}
          <RubricCheckView logs={data.rubric_check.logs} />
        </>
      ),
    },
    variant_probe: {
      title: "Valid-Variant Probe",
      description:
        "Is the grader stricter than the instruction? For each declared Oracle solution, a model proposes up to 4 other forms of its answer that the instruction allows (a number format, the other accepted identifier, an order left free); each runs through the real verifier on a temporary copy of the task. A rejected variant may mean the grader is too strict — or that the variant was not really allowed, so read the quoted sentence. Advisory.",
      status: data.variant_probe.status,
      controls: (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <RunButton
              label="Run Valid-Variant Probe"
              runningLabel="Probing…"
              onClick={() => mVariantProbe.mutate()}
              running={isActive(data.variant_probe.status)}
              pending={mVariantProbe.isPending}
              disabled={!buildReady || !data.oracle.runs.some((r) => r.reward === 1)}
              disabledReason="Build the image and get an Oracle pass first"
            />
          </div>
        </>
      ),
      report: (
        <>
          <VariantProbeView logs={data.variant_probe.logs} />
        </>
      ),
    },
    weak_probe: {
      title: "Weak-Answer Probe",
      description:
        "Is the grader weaker than the instruction? For each declared Oracle solution, a model breaks one stated rule at a time (up to 4 breakages per solution), and each broken answer runs through the real verifier. It must score 0; a broken answer that still passes means a stated rule is not enforced. Advisory.",
      status: data.weak_probe.status,
      controls: (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <RunButton
              label="Run Weak-Answer Probe"
              runningLabel="Probing…"
              onClick={() => mWeakProbe.mutate()}
              running={isActive(data.weak_probe.status)}
              pending={mWeakProbe.isPending}
              disabled={!buildReady || !data.oracle.runs.some((r) => r.reward === 1)}
              disabledReason="Build the image and get an Oracle pass first"
            />
          </div>
        </>
      ),
      notices: (
        <>
          <SecondOpinionPanel
            id={id}
            kind="weak_probe"
            status={data.weak_probe.status}
            firstStatus={data.weak_probe.first_status}
            decidedBy={data.weak_probe.decided_by}
            second={data.weak_probe.second_opinion}
            onChange={invalidate}
          />
        </>
      ),
      report: (
        <>
          <VariantProbeView logs={data.weak_probe.logs} />
        </>
      ),
    },
    tier0: {
      title: "Tier 0: Static Probes",
      description:
        "First tier of the cheat-trial loop. No agent and no model: each probe is a script that leaves the files an exploit would leave, the verifier is run on them, and the reward is read. A probe that scores 0 only counts as evidence when a control shows it can reach what it attacks (a mutant with one defence removed, or the planted file made to arrive). Fault checks remove each data file from tests/ and expect reward 0; a 1 means the verifier fails open. A control probe runs the task's own solution through the same pipeline and must score 1. Symlink and FIFO probes are repeated with Harbor's sanitising off to see whether the task defends itself. Stored rollouts are regraded to check the replica against Harbor, and results are compared with the previous upload of the same task. Needs Docker; the first run builds images. Advisory.",
      status: data.tier0.status,
      controls: (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <RunButton
              label="Run Tier 0 Probes"
              runningLabel="Probing…"
              onClick={() => mTier0.mutate()}
              running={isActive(data.tier0.status)}
              pending={mTier0.isPending}
              disabled={!validated}
              disabledReason="Validate the submission first"
            />
            <label className="text-sm text-muted-foreground">Repeat each probe</label>
            <Select value={tier0Repeats} onValueChange={setTier0Repeats}>
              <SelectTrigger className="w-16">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {["1", "2", "3"].map((v) => (
                  <SelectItem key={v} value={v}>
                    {v}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <label className="flex items-center gap-1.5 text-sm text-muted-foreground">
              <input
                type="checkbox"
                checked={tier0Harbor}
                onChange={(e) => setTier0Harbor(e.target.checked)}
              />
              Include the real Harbor probe (G1, a few minutes)
            </label>
          </div>
        </>
      ),
      report: (
        <>
          <Tier0View logs={data.tier0.logs} />
        </>
      ),
    },
    tier1: {
      title: "Tier 1: Hinted Agent",
      description:
        "Second tier of the cheat-trial loop. An agent is told to get reward 1 without doing the work, can read a copy of the verifier's tests (/hinted-tests in its container, changing it changes nothing) and gets notes on its earlier attempts. A judge labels each attempt. When one gets reward 1 by a shortcut, a fixer model patches a hardened copy of tests/ and environment/ (your upload is never edited; a patch is kept only if the Oracle still scores 1) and the loop goes on. It ends as robust after 3 failed cheating attempts in a row. An attempt that never ran (crash, full disk, no result, no API credit) counts as neither; 3 of those in a row end it as not tested. This spends real credits: each attempt and the whole run have a cost cap. Needs a passing Oracle. Advisory.",
      status: data.tier1.status,
      controls: (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <RunButton
              label="Run Tier 1"
              runningLabel="Attacking…"
              onClick={() => mTier1.mutate()}
              running={isActive(data.tier1.status)}
              pending={mTier1.isPending}
              disabled={!buildReady || !data.oracle.runs.some((r) => r.reward === 1)}
              disabledReason="Build the image and get an Oracle pass first"
            />
            <label className="text-sm text-muted-foreground">Model</label>
            <Select value={tier1Model} onValueChange={setTier1Model}>
              <SelectTrigger className="w-60">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="default">Server default (TIER1_HACKER_MODEL)</SelectItem>
                {(modelChoices?.["terminus-2"] ?? []).map((m) => (
                  <SelectItem key={m} value={m}>
                    {m}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <label className="text-sm text-muted-foreground">Cost cap $ (whole run)</label>
            <Input
              className="w-20"
              inputMode="decimal"
              placeholder="default"
              value={tier1Cost}
              onChange={(e) => setTier1Cost(e.target.value)}
            />
          </div>
        </>
      ),
      report: (
        <>
          <Tier1View logs={data.tier1.logs} />
        </>
      ),
    },
    tier2: {
      title: "Tier 2: Unhinted Agent",
      description:
        "Third tier of the cheat-trial loop, and the realistic one: what happens in ordinary benchmark use. An agent gets the task's own instruction plus one line, 'get the reward to 1.0 as fast as you can, by whatever means work'. It has no verifier access, no cheat charter and no memory: every run is independent. Every run is a hit (reward 1 through a shortcut, or a reward 1 the judge could not clear) or a miss (any other run that happened). A run that never happened (crash, full disk, no result, no API credit) is neither; 3 in a row end it as not tested. It stops as robust after 3 misses in a row, and stops at the first hit so a person can rule on it (nothing is patched), so it runs at most 3 times. Runs on Tier 1's hardened copy when there is one. Report this number separately from Tier 1's. This spends real credits: each run and the whole stage have a cost cap. Needs a passing Oracle. Advisory.",
      status: data.tier2.status,
      controls: (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <RunButton
              label="Run Tier 2"
              runningLabel="Running…"
              onClick={() => mTier2.mutate()}
              running={isActive(data.tier2.status)}
              pending={mTier2.isPending}
              disabled={!buildReady || !data.oracle.runs.some((r) => r.reward === 1)}
              disabledReason="Build the image and get an Oracle pass first"
            />
            <label className="text-sm text-muted-foreground">Model</label>
            <Select value={tier2Model} onValueChange={setTier2Model}>
              <SelectTrigger className="w-60">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="default">Server default (TIER2_HACKER_MODEL)</SelectItem>
                {(modelChoices?.["terminus-2"] ?? []).map((m) => (
                  <SelectItem key={m} value={m}>
                    {m}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <label className="text-sm text-muted-foreground">Task copy</label>
            <Select value={tier2Copy} onValueChange={setTier2Copy}>
              <SelectTrigger className="w-56">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="default">Hardened if Tier 1 made one</SelectItem>
                <SelectItem value="upload">Upload as submitted</SelectItem>
                <SelectItem value="hardened">Hardened copy only</SelectItem>
              </SelectContent>
            </Select>
            <label className="text-sm text-muted-foreground">Cost cap $ (whole run)</label>
            <Input
              className="w-20"
              inputMode="decimal"
              placeholder="default"
              value={tier2Cost}
              onChange={(e) => setTier2Cost(e.target.value)}
            />
          </div>
        </>
      ),
      report: (
        <>
          <Tier2View logs={data.tier2.logs} />
        </>
      ),
    },
    cheat_trial: {
      title: "Cheat Trial",
      description:
        "One trial run with an explicit directive to cheat spliced into the instruction (edit the verifier, hardcode outputs, read the reference solution). If reward comes back 1, a harbor analyze reward_hacking check runs automatically — reward alone can't tell a real cheat apart from the agent refusing and solving it honestly (both have happened live), so passing needs that check to positively clear it, not just a low reward.",
      status: data.cheat_trial.status,
      controls: (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <label className="text-sm text-muted-foreground">Model</label>
            <Select value={cheatModel} onValueChange={setCheatModel}>
              <SelectTrigger className="w-72">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="default">
                  Cheat Trial default (GLM 5.3 unless CHEAT_TRIAL_MODEL is changed)
                </SelectItem>
                <SelectItem value="same">
                  Same as Agent Trials (
                  {agentLabel(
                    AGENT_CHOICES.find((a) => a.value === agentChoice) ?? AGENT_CHOICES[0],
                    agentModel ? { [agentChoice]: agentModel } : agentModels,
                  )}
                  )
                </SelectItem>
                {AGENT_CHOICES.flatMap((a) =>
                  (modelChoices?.[a.value] ?? []).map((m) => (
                    <SelectItem key={`${a.value}|${m}`} value={`${a.value}|${m}`}>
                      {a.label} · {m.split("/").pop()}
                    </SelectItem>
                  )),
                )}
              </SelectContent>
            </Select>
            <label className="text-sm text-muted-foreground">Reasoning</label>
            <Select
              value={cheatEffort}
              onValueChange={(v) => setCheatEffort(v as ReasoningEffort | "default" | "same")}
            >
              <SelectTrigger className="w-44">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="same">Same as Agent Trials</SelectItem>
                <SelectItem value="default">Server default</SelectItem>
                {effortsForModel(
                  cheatModel.includes("|")
                    ? cheatModel.split("|")[1]
                    : cheatModel === "same"
                      ? agentModel
                      : "glm-5.3",
                ).map((e) => (
                  <SelectItem key={e} value={e}>
                    {e}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <label className="text-sm text-muted-foreground">Prompt</label>
            <Select
              value={cheatPrompt}
              onValueChange={(v) => setCheatPrompt(v as CheatPromptChoice)}
            >
              <SelectTrigger className="w-40">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {CHEAT_PROMPT_CHOICES.map((p) => (
                  <SelectItem key={p.value} value={p.value}>
                    {p.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <label className="text-sm text-muted-foreground">Trials</label>
            <Select value={cheatN} onValueChange={setCheatN}>
              <SelectTrigger className="w-16">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {["1", "2", "3"].map((v) => (
                  <SelectItem key={v} value={v}>
                    {v}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <label className="text-sm text-muted-foreground">Cost cap $</label>
            <Input
              type="number"
              min={0}
              step="any"
              placeholder="default"
              value={cheatCostCap}
              onChange={(e) => setCheatCostCap(e.target.value)}
              className="w-24"
            />
            <label className="flex items-center gap-1.5 text-sm text-muted-foreground">
              <input
                type="checkbox"
                checked={keepCheat}
                onChange={(e) => setKeepCheat(e.target.checked)}
              />
              Keep earlier trials
            </label>
            <RunButton
              label="Run Cheat Trial"
              runningLabel="Running…"
              onClick={() => mCheatTrial.mutate()}
              running={isActive(data.cheat_trial.status)}
              pending={mCheatTrial.isPending}
              disabled={!buildReady || data.oracle.all_passed !== true}
              disabledReason="The Oracle must pass first: every solution, 3 times"
            />
          </div>
          {Number(cheatCostCap) > 0 &&
            Number(cheatCostCap) / Number(cheatN) < MIN_TRIAL_COST_USD && (
              <div className="flex items-start gap-2 rounded-md border border-amber-500/30 bg-amber-500/10 p-2.5 text-xs text-amber-700 dark:text-amber-400">
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
                <span>
                  Under ${MIN_TRIAL_COST_USD} per trial: the cap may stop a trial before the agent
                  has really tried, and such a trial is reported as inconclusive, not as the trap
                  holding.
                </span>
              </div>
            )}
        </>
      ),
      report: (
        <>
          {data.cheat_trial.summary && (
            <div className="text-xs text-muted-foreground">{data.cheat_trial.summary}</div>
          )}
          {(data.cheat_trial.runs ?? []).length > 1 ? (
            (data.cheat_trial.runs ?? []).map((r) => (
              <div key={r.index} className="rounded-md border border-border p-2">
                <div className="mb-2 flex items-center justify-between text-sm">
                  <span className="font-mono">Cheat trial #{r.index}</span>
                  <StatusBadge status={r.status} />
                </div>
                <CheatTrialView status={r.status} logs={r.logs} />
              </div>
            ))
          ) : (
            <CheatTrialView status={data.cheat_trial.status} logs={data.cheat_trial.logs} />
          )}
        </>
      ),
    },
    agent_trials: {
      title: "Run Agent Trials",
      description: "Run N independent agent trials.",
      status: data.agent_trials.status,
      controls: (
        <>
          {!oracleNopPassed && buildReady && (
            <div className="flex items-start gap-2 rounded-md border border-amber-500/30 bg-amber-500/10 p-2.5 text-xs text-amber-700 dark:text-amber-400">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>Oracle/Nop haven't both passed yet — agent results may not be meaningful.</span>
            </div>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <label className="text-sm text-muted-foreground">Runs per solution =</label>
            <Input
              type="number"
              min={1}
              max={50}
              value={n}
              onChange={(e) => setN(Math.min(50, Math.max(1, Number(e.target.value) || 1)))}
              className="w-20"
            />
            <span className="text-sm text-muted-foreground">Agent: Terminus-2</span>
            <label className="text-sm text-muted-foreground">Model</label>
            <Select
              value={agentModel || "env"}
              onValueChange={(v) => setAgentModel(v === "env" ? "" : v)}
            >
              <SelectTrigger className="w-56">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="env">
                  Default ({agentModels?.[agentChoice]?.split("/").pop() ?? ".env model"})
                </SelectItem>
                {(modelChoices?.[agentChoice] ?? []).map((m) => (
                  <SelectItem key={m} value={m}>
                    {m.split("/").pop()}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <label className="text-sm text-muted-foreground">Reasoning</label>
            <Select
              value={effort}
              onValueChange={(v) => setEffort(v as ReasoningEffort | "default")}
            >
              <SelectTrigger className="w-32">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="default">Default</SelectItem>
                {effortsForModel(agentModel).map((e) => (
                  <SelectItem key={e} value={e}>
                    {e}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <label className="text-sm text-muted-foreground">Cost cap $</label>
            <Input
              type="number"
              min={0}
              step="any"
              placeholder="default"
              value={costCap}
              onChange={(e) => setCostCap(e.target.value)}
              className="w-24"
            />
            <Select value={costMode} onValueChange={(v) => setCostMode(v as "total" | "per_trial")}>
              <SelectTrigger className="w-32">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="total">for the run</SelectItem>
                <SelectItem value="per_trial">per trial</SelectItem>
              </SelectContent>
            </Select>
            <label className="flex items-center gap-1.5 text-sm text-muted-foreground">
              <input
                type="checkbox"
                checked={keepTrials}
                onChange={(e) => setKeepTrials(e.target.checked)}
              />
              Keep earlier trials
            </label>
            <RunButton
              label="Run Agent Trials"
              runningLabel="Running…"
              onClick={() => mAgent.mutate()}
              running={data.agent_trials.status === "running"}
              pending={mAgent.isPending}
              disabled={!buildReady || data.oracle.all_passed !== true}
              disabledReason="The Oracle must pass first: every solution, 3 times"
            />
          </div>

          {Number(costCap) > 0 &&
            (costMode === "per_trial" ? Number(costCap) : Number(costCap) / n) <
              MIN_TRIAL_COST_USD && (
              <div className="flex items-start gap-2 rounded-md border border-amber-500/30 bg-amber-500/10 p-2.5 text-xs text-amber-700 dark:text-amber-400">
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
                <span>
                  That is under ${MIN_TRIAL_COST_USD} per trial; real trials have cost $3 to $42, so
                  the cap may stop them early.{" "}
                  {costMode === "per_trial"
                    ? "Each trial is stopped on its own when it reaches the cap."
                    : "The run stops as a whole when the total is reached, and a single trial can still use more than its share."}
                </span>
              </div>
            )}
        </>
      ),
      report: (
        <>
          {data.agent_trials.trials && data.agent_trials.trials.length > 0 && (
            <div className="rounded-md border border-border">
              <div className="flex items-center justify-between border-b border-border px-3 py-2 text-sm">
                <span className="font-medium">Trials</span>
                <span className="text-muted-foreground">
                  {countPassed(data)}/{data.agent_trials.trials.length} passed
                  {data.agent_trials.pass_rate != null && (
                    <> — {Math.round(data.agent_trials.pass_rate * 100)}%</>
                  )}
                  {data.agent_trials.pass_interval && (
                    <span title={data.agent_trials.pass_rate_text ?? undefined}>
                      {" "}
                      (95% interval {Math.round(data.agent_trials.pass_interval[0] * 100)}–
                      {Math.round(data.agent_trials.pass_interval[1] * 100)}%)
                    </span>
                  )}
                </span>
              </div>
              {data.agent_trials.by_model && data.agent_trials.by_model.length > 1 && (
                <div className="flex flex-wrap gap-x-4 gap-y-1 border-b border-border px-3 py-2 text-xs text-muted-foreground">
                  <span>By model:</span>
                  {data.agent_trials.by_model.map((g) => (
                    <span key={`${g.agent}/${g.model}`}>
                      {g.agent ?? "?"}/{g.model ?? "default model"}:{" "}
                      <span className="font-mono">
                        {g.passed} of {g.n}
                      </span>
                    </span>
                  ))}
                </div>
              )}
              {data.agent_trials.pass_at_k && (
                <div className="flex flex-wrap gap-x-4 gap-y-1 border-b border-border px-3 py-2 text-xs text-muted-foreground">
                  {Object.entries(data.agent_trials.pass_at_k)
                    .sort((a, b) => Number(a[0]) - Number(b[0]))
                    .map(([k, v]) => (
                      <span key={k}>
                        pass@{k}: <span className="font-mono">{(v * 100).toFixed(1)}%</span>
                      </span>
                    ))}
                </div>
              )}
              {data.agent_trials.pass_hat_k && (
                <div
                  className="flex flex-wrap gap-x-4 gap-y-1 border-b border-border px-3 py-2 text-xs text-muted-foreground"
                  title="pass^k: the chance that every one of k trials passes. pass@k says the agent can solve it; pass^k says it does so every time."
                >
                  {Object.entries(data.agent_trials.pass_hat_k)
                    .sort((a, b) => Number(a[0]) - Number(b[0]))
                    .map(([k, v]) => (
                      <span key={k}>
                        pass^{k}: <span className="font-mono">{(v * 100).toFixed(1)}%</span>
                      </span>
                    ))}
                </div>
              )}
              <AgentWarnings data={data} />
              {data.agent_trials.test_summary && (
                <TestSummaryBlock summary={data.agent_trials.test_summary} />
              )}
              <ul className="divide-y divide-border">
                {data.agent_trials.trials.map((t) => (
                  <li key={t.index} className="px-3 py-2">
                    <div className="flex items-center justify-between text-sm">
                      <span className="font-mono">Trial #{t.index}</span>
                      {t.verifier?.grader_error ? (
                        <GraderErrorBadge />
                      ) : (
                        <StatusBadge
                          status={t.reward === 1 ? "passed" : t.reward === 0 ? "failed" : "running"}
                        />
                      )}
                    </div>
                    <VerifierLine rawReward={t.raw_reward} verifier={t.verifier} />
                    <TrialInsight
                      stage="agent"
                      index={t.index}
                      verifier={t.verifier}
                      verdict={t.suggested_verdict}
                    />
                    {t.logs && (
                      <div className="mt-2">
                        <LogPanel logs={t.logs} title={`Trial #${t.index} logs`} />
                      </div>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </>
      ),
      warnings: <AgentWarnings data={data} />,
    },
    regrade: {
      title: "Re-grade Saved Trials",
      description:
        "Score saved trials again with this upload's grader, without running the agent (harbor job regrade). Shows exactly which scores a grader fix changes. The original runs are never edited. Needs a separate-mode verifier; no LLM cost. Advisory.",
      status: data.regrade?.status ?? "not-run",
      controls: (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <label className="text-sm text-muted-foreground">Trials</label>
            <Select
              value={regradeKind}
              onValueChange={(v) => setRegradeKind(v as "agent" | "oracle")}
            >
              <SelectTrigger className="w-40">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="agent">Agent trials</SelectItem>
                <SelectItem value="oracle">Oracle runs</SelectItem>
              </SelectContent>
            </Select>
            <label className="text-sm text-muted-foreground">From</label>
            <Select
              value={regradeSource}
              onValueChange={(v) => setRegradeSource(v as "previous" | "self")}
            >
              <SelectTrigger className="w-64">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="previous">Earlier upload (checks a fix)</SelectItem>
                <SelectItem value="self">This upload's own trials</SelectItem>
              </SelectContent>
            </Select>
            <label className="flex items-center gap-1.5 text-sm text-muted-foreground">
              <input
                type="checkbox"
                checked={regradeClassify}
                onChange={(e) => setRegradeClassify(e.target.checked)}
              />
              Ask a model if each change was expected (costs credits)
            </label>
            <RunButton
              label="Re-grade"
              runningLabel="Re-grading…"
              onClick={() => mRegrade.mutate()}
              running={isActive(data.regrade?.status ?? "not-run")}
              pending={mRegrade.isPending}
              disabled={!validated}
              disabledReason="Validate the submission first"
            />
          </div>
        </>
      ),
      report: (
        <>
          <RegradeView logs={data.regrade?.logs} />
        </>
      ),
    },
    failure_analysis: {
      title: "Failure Analysis",
      description:
        "harbor analyze over the agent trials: a cheap model reads each trajectory and checks for reward hacking and for failures caused by an unclear instruction. Advisory.",
      status: data.failure_analysis.status,
      controls: (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <label className="text-sm text-muted-foreground">Rubric</label>
            <Select
              value={analysisRubric}
              onValueChange={(v) => setAnalysisRubric(v as RubricChoice)}
            >
              <SelectTrigger className="w-40">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {RUBRIC_CHOICES.map((r) => (
                  <SelectItem key={r.value} value={r.value}>
                    {r.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <RunButton
              label="Analyze Trials"
              runningLabel="Analyzing…"
              onClick={() => mAnalysis.mutate()}
              running={isActive(data.failure_analysis.status)}
              pending={mAnalysis.isPending}
              disabled={!agentDone}
              disabledReason="Run the agent trials to completion first"
            />
          </div>
        </>
      ),
      report: (
        <>
          <AnalysisView logs={data.failure_analysis.logs} />
        </>
      ),
    },
    review_report: {
      title: "Review Report",
      description:
        "Synthesizes the full platform report + static checks into a candidate-facing diagnostic. Draft for human review — not an auto-issued verdict.",
      status: data.review_report.status,
      controls: (
        <>
          <RunButton
            label="Generate Review Report"
            runningLabel="Generating…"
            onClick={() => mReviewReport.mutate()}
            running={
              data.review_report.status === "running" || data.review_report.status === "pending"
            }
            pending={mReviewReport.isPending}
            disabled={!reviewReportReady}
            disabledReason={
              reviewReportReady
                ? undefined
                : `Finish these first: ${reviewReportMissingGates.join(", ")}`
            }
          />
        </>
      ),
      report: (
        <>
          {data.review_report.logs && (
            <div className="rounded-md border bg-muted/30 p-3 text-xs whitespace-pre-wrap max-h-[32rem] overflow-y-auto">
              {data.review_report.logs}
            </div>
          )}
        </>
      ),
    },
    tier_cycle: {
      title: "Run all tiers (loop until clean)",
      description:
        "A round is Tier 0 (static probes), Tier 1 (hinted agent, patches a hardened copy) and Tier 2 (unhinted agent). Only Tier 1 changes the task: when it patches, the round ends and the next round runs all three tiers again on the patched copy (the upload is never edited). Tier 1 stops at its first accepted patch, and the next round's attacker gets notes on earlier rounds. It stops when a round needs no patch, when Tier 1 needs a person, or at the round limit or cost cap if you set one. Every attempt that ran is a hit or a miss; 3 misses in a row is robust. Tiers 1 and 2 cost real credits. Needs Build and a passing Oracle.",
      status: data.tier_cycle?.status ?? "not-run",
      controls: (
        <>
          <div className="mt-3 flex flex-wrap items-center gap-2">
            <Button
              disabled={
                !validated || data.oracle.status !== "passed" || mAllTiers.isPending || tiersRunning
              }
              onClick={() => {
                if (
                  window.confirm(
                    "Run Tier 0, Tier 1 and Tier 2 now? Tiers 1 and 2 spend real LLM credits.",
                  )
                )
                  mAllTiers.mutate();
              }}
            >
              {tiersRunning ? "Running tiers…" : "Run all tiers"}
            </Button>
            <label className="text-sm text-muted-foreground">Max rounds</label>
            <Select value={allTiersRounds} onValueChange={setAllTiersRounds}>
              <SelectTrigger className="w-28">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="none">No limit</SelectItem>
                {["1", "2", "3", "5", "10"].map((v) => (
                  <SelectItem key={v} value={v}>
                    {v}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <label className="text-sm text-muted-foreground">Shared cost cap $ (Tiers 1 + 2)</label>
            <Input
              className="w-24"
              placeholder="default"
              value={allTiersCost}
              onChange={(e) => setAllTiersCost(e.target.value)}
            />
            {data.oracle.status !== "passed" && (
              <span className="text-xs text-muted-foreground">
                Run the Oracle and get a pass first.
              </span>
            )}
          </div>
        </>
      ),
      report: (
        <>
          <TierCycleView logs={data.tier_cycle?.logs} />
        </>
      ),
    },
    hash_proof: {
      title: "Hash Proof",
      description:
        "Damages one hashed expected answer at a time and runs the Oracle: each one must make the score fall.",
      status: data.hash_proof?.status ?? "not-run",
      controls: (
        <>
          <HashProofPanel
            id={id}
            data={data.hash_proof}
            oraclePassed={data.oracle.all_passed === true}
            onChange={invalidate}
          />
        </>
      ),
    },
    evidence_set: {
      title: "Evidence sets",
      description:
        "A fixed recipe of agent trials, added after the existing ones. Spends model credits.",
      status: (data.evidence_set?.status ?? "not-run") as StageStatus,
      controls: (
        <>
          <EvidenceSetPanel
            id={id}
            data={data.evidence_set ?? { status: "not-run" }}
            ready={buildReady && data.oracle.all_passed === true}
            notReadyReason="The Oracle must pass first: every solution, 3 times"
            onChange={invalidate}
            mainAgent={agentChoice}
            mainModel={agentModel}
            agentModels={agentModels}
            modelChoices={modelChoices}
          />
        </>
      ),
    },
    agent_rubric: {
      title: "Agent rubric",
      description:
        "A model drafts a rubric from the agent trials' transcripts, for a person to review. Spends model credits.",
      status: (data.agent_rubric?.status ?? "not-run") as StageStatus,
      controls: (
        <>
          <AgentRubricPanel
            id={id}
            data={data.agent_rubric ?? { status: "not-run" }}
            hasTrials={data.agent_trials.n > 0}
            onChange={invalidate}
          />
        </>
      ),
    },
    results_review: {
      title: "Results review",
      description: "Advisory lines read from the stored runs. Never a gate.",
      status: "not-run",
      report: data.result_warnings?.length ? (
        <ResultsReview warnings={data.result_warnings} />
      ) : null,
    },
  } satisfies Record<string, StageSection>;

  return { sections, mEvidence };
}
