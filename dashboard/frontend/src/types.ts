export type TaskMode = "Ablation" | "Time-Machine" | "Rule-Mixer";

export type RepoName = "pallets/click" | "colinhacks/zod";

export type ScreenId = "home" | "inspector" | "arena";

export interface OverviewKPIs {
  verified_tasks: number;
  raw_candidates: number;
  gate_pass_validity_rate: number;
  avg_mutation_kill_score: number;
  repos_supported: string[];
  inspectable_bundles: number;
}

export interface FunnelStage {
  stage: string;
  count: number;
  rate: number;
  color: string;
  description: string;
}

export interface OverviewResponse {
  kpis: OverviewKPIs;
  funnel: FunnelStage[];
  options: {
    repos: string[];
    modes: TaskMode[];
    categories: string[];
  };
}

export interface GateStatus {
  status: "pass" | "controlled_fail" | "fail" | "pending";
  label: string;
  detail: string;
}

export interface MutationGateStatus extends GateStatus {
  score: number;
  killed: number;
  total: number;
  survived: number;
}

export interface ScrubbedSymbol {
  symbol: string;
  file: string;
  kind: string;
  reason: string;
  snippet: string;
}

export interface TaskBundle {
  id: string;
  repo: RepoName | string;
  mode: TaskMode;
  difficulty: "Medium" | "Hard" | "Expert";
  category: string;
  title: string;
  created_at: string;
  gates: {
    gate1_base_fail: GateStatus;
    gate2_gold_pass: GateStatus;
    gate3_regression_pass: GateStatus;
    mutation: MutationGateStatus;
  };
  problem_statement: string;
  scrubbed_symbols: ScrubbedSymbol[];
  patches: {
    base_patch: string;
    gold_patch: string;
    test_patch: string;
  };
}

export interface ModelBenchmark {
  model: string;
  provider: string;
  ablation_pass1: number;
  time_machine_pass1: number;
  rule_mixer_pass1: number;
  overall_pass1: number;
  regression_break_rate: number;
  avg_latency_s: number;
}

export interface FailureTaxonomyItem {
  category: string;
  count: number;
  percentage: number;
  color: string;
  description: string;
}

export interface FailedAutopsy {
  id: string;
  task_id: string;
  repo: string;
  mode: TaskMode;
  model: string;
  failure_category: string;
  summary: string;
  gold_patch: string;
  ai_generated_patch: string;
  traceback: string;
}

export interface BenchmarkResponse {
  models: ModelBenchmark[];
  failure_taxonomy: FailureTaxonomyItem[];
  autopsies: FailedAutopsy[];
}

export interface FactoryLogEntry {
  stage: string;
  level: "INFO" | "OK" | "AMBER" | "PASS" | "ERROR";
  timestamp: string;
  message: string;
}
