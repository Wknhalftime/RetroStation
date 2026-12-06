// Prototype interfaces for the JEV routing and drift layer (docs/research/jev-routing/README.md).
// A spec, not production code: nothing imports this file. No `any`; inputs from outside are
// `unknown` and narrowed by the adapter that receives them.

// ---------- shared ----------------------------------------------------------------------------

/** The model tiers a task can land on. `deterministic` means no model call at all. */
export type Tier = "deterministic" | "jev" | "small" | "mid" | "strong";

/** Concrete model IDs, pinned (never an alias: an alias moves and shifts confidence). */
export interface TierModels {
  readonly jev: "jev-1.14.0";
  readonly small: "claude-haiku-5-5";
  readonly mid: "claude-sonnet-5-5";
  readonly strong: "claude-opus-5-5";
}

/** Typed decisions only: an answer from a closed set, so agreement is well defined. */
export interface DecisionTask {
  readonly id: string; // content hash of kind + inputs: the cache key
  readonly kind: TaskKind;
  readonly question: string;
  readonly options: readonly string[]; // closed answer set, at most 255 (JEV's Choice limit)
  readonly context: TaskContext;
}

export type TaskKind =
  | "tier_for_prompt" // which tier should handle this prompt or subtask
  | "ruling_conformance" // does this diff hunk contradict this ruling
  | "spec_conformance" // does this change match the agreed spec / ARCHITECTURE.md
  | "user_choice"; // which option of an AskUserQuestion Lance would pick

export interface TaskContext {
  readonly stable: string; // spec, rulings, rules: cacheable prefix
  readonly fresh: string; // the diff hunk or prompt: changes per task
  readonly refs: readonly string[]; // file paths and ruling ids the task is about
}

export interface Answer {
  readonly choice: string; // one of task.options
  readonly confidence: number; // 0..1, as the source reports it; not trusted until calibrated
  readonly tier: Tier;
  readonly model: string | null; // null for deterministic answers
  readonly costUsd: number;
  readonly latencyMs: number;
  readonly source: AnswerSource;
}

export type AnswerSource = "exact_cache" | "rule" | "tool" | "model";

// ---------- step 0: avoid the call -----------------------------------------------------------

/** Each resolver answers without a model or declines with null. Tried in order, cheapest first. */
export interface Resolver {
  readonly name: string;
  resolve(task: DecisionTask): Promise<Answer | null>;
}

/** Content-hash cache. Keyed by task.id plus the model and the hash of the stable context, so an
 *  edited ruling or a new model version never serves an old answer. */
export interface AnswerCache extends Resolver {
  store(task: DecisionTask, answer: Answer): Promise<void>;
}

// ---------- step 1: route --------------------------------------------------------------------

export interface RouteDecision {
  readonly tier: Exclude<Tier, "deterministic">;
  readonly reason: string; // the rule id or classifier output that chose it
  readonly escalateBelow: number; // escalate when the tier's calibrated confidence is under this
}

export interface Router {
  route(task: DecisionTask): Promise<RouteDecision>;
}

/** One rule of the rule-based router. Rules run before any classifier. */
export interface RoutingRule {
  readonly id: string;
  matches(task: DecisionTask): boolean;
  readonly tier: Exclude<Tier, "deterministic">;
}

// ---------- step 2: run on a tier, escalate --------------------------------------------------

export interface TierRunner {
  readonly tier: Exclude<Tier, "deterministic">;
  answer(task: DecisionTask): Promise<Answer>;
}

/** Maps raw confidence to measured accuracy for one (tier, task kind), fitted on the benchmark.
 *  Until a calibration exists for a pair, `calibrated` returns null and the pair may not end an
 *  escalation chain on its own (it escalates). */
export interface Calibration {
  calibrated(tier: Tier, kind: TaskKind, raw: number): number | null;
}

export interface Cascade {
  /** Runs the routed tier; escalates one tier at a time while calibrated confidence is below the
   *  route's threshold, stopping at `strong` or when the budget refuses. */
  run(task: DecisionTask, route: RouteDecision): Promise<CascadeResult>;
}

export interface CascadeResult {
  readonly final: Answer;
  readonly attempts: readonly Answer[]; // every tier tried, in order
  readonly escalated: boolean;
}

// ---------- step 3: drift check --------------------------------------------------------------

/** A ruling from audit/rulings.jsonl, read-only. The ledger stays Lance's; this layer never
 *  writes to it. */
export interface Ruling {
  readonly id: string; // e.g. "AUD-R103"
  readonly status: "ACTIVE" | "ACTIVE-fixed" | "ACTIVE-no-change" | "PROPOSED" | "SUPERSEDED";
  readonly ruling: string;
  readonly refs: readonly string[];
  readonly supersedes: readonly string[];
}

export interface ChangeSet {
  readonly baseRef: string; // e.g. "master"
  readonly headRef: string;
  readonly hunks: readonly DiffHunk[];
}

export interface DiffHunk {
  readonly path: string;
  readonly header: string;
  readonly text: string; // chunked to fit JEV's 32k-per-question limit with its context
}

export type DriftCheckKind =
  | "structural" // types, schemas, migrations, import contracts: deterministic
  | "lint" // ruff, mypy --strict, lint-imports, events-check: deterministic
  | "frozen_tests" // .claude/frozen-tests.json hashes: deterministic
  | "ruling" // natural-language ruling conformance: model-judged
  | "sampled_review"; // strong-model review of a random sample under budget

export interface DriftFinding {
  readonly check: DriftCheckKind;
  readonly severity: "info" | "flag"; // never "block": this layer widens review, it never gates
  readonly path: string | null;
  readonly rulingId: string | null;
  readonly summary: string;
  readonly evidence: Answer | null; // the model answer behind a model-judged finding
}

export interface DriftChecker {
  readonly kind: DriftCheckKind;
  check(change: ChangeSet, rulings: readonly Ruling[]): Promise<readonly DriftFinding[]>;
}

/** Picks the rulings a hunk could touch (by path refs and keywords) so a judge sees a few
 *  rulings, not the whole ~19k-token ledger. Deterministic. */
export interface RulingRetriever {
  relevant(hunk: DiffHunk, rulings: readonly Ruling[]): readonly Ruling[];
}

// ---------- budget and observation -----------------------------------------------------------

export interface Budget {
  /** False once the period's spend would pass the cap; the caller then stops and reports. */
  allow(estimateUsd: number): boolean;
  charge(actualUsd: number): void;
}

/** Observer for every model call (per the agent-pipeline rule: no logging inside agents). */
export interface DecisionObserver {
  onAnswer(task: DecisionTask, answer: Answer): void;
  onEscalation(task: DecisionTask, from: Answer, toTier: Tier): void;
  onBudgetStop(task: DecisionTask, spentUsd: number): void;
}

/** Benchmark record, one row per (task, arm), written to SQLite by route_bench. */
export interface BenchRow {
  readonly taskId: string;
  readonly kind: TaskKind;
  readonly arm: string; // "jev" | "haiku" | "sonnet" | "opus-reference" | "cascade" | ...
  readonly answer: Answer;
  readonly reference: string | null; // Opus answer, or Lance's real choice for user_choice
  readonly agrees: boolean | null;
}
