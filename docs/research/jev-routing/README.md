# JEV model routing and decision layer: research and proposal

Researched 2026-12-01. This is research only. No production code changed.

Files in this folder:
- [decisions.md](decisions.md): the decision log.
- [interfaces.ts](interfaces.ts): the prototype's TypeScript interfaces. They type-check under `--strict`.
- `scripts/research/route_bench.py`: the offline measuring tool. It writes to a git-ignored SQLite file.

## Questions for Lance first (full list in §7)

**Answered 2026-12-01:**
- Q1: JEV is the TypeSafe model (J2, ruled).
- Q2: Claude Code runs on the $200/month plan, so session tokens cost no extra money. Prepaid credits with automatic refill pay only for direct API calls, such as JEV and the benchmark, and those keep hard caps. **Lance's time comes first, then money** (J28):
  - No usage-limit hit appears anywhere in eight months of RetroStation transcripts, so plan limits haven't cost time.
  - The $8,120 in §2 is a list-price equivalent, not money spent.
- Q3: the benchmark ran (§5.5).

The questions as first asked:

1. **Q1: What is JEV here?** I found no JEV codebase. "JEV" is TypeSafe's hosted decision model `jev-1.14.0`. Our one use of it was an RR-Charts second reader, dropped on 2026-11-05. I took the brief to mean: build a routing and decision layer around RetroStation's Claude Code development work, with JEV as one candidate tier. If you meant something else, §3–§4 change. §1 and the interfaces mostly don't.
2. **Q2: API prices or a subscription?** All dollars below are API list-price equivalents. On a subscription the goal becomes rate-limit headroom, not dollars.
3. **Q3: answered: "Run it" (2026-12-01).** T1 ran for $0.87. Results are in §5.5: JEV works as a cheap first-pass filter for drift, and nothing cheap works as the judge. The original question follows. **Q3: May the cut-down benchmark run?** Estimate: about $3.20, or $6.40 if Haiku fails and Sonnet has to be tried. I propose a $10 cap. This replaces the first plan's $88, because past sessions and published papers already answer most of it (§5.0). It sends diff hunks and ruling text to Anthropic and TypeSafe, and no prompts or answers of yours. Nothing has been sent so far.

## Findings in brief

- **The money is in session context, not in per-decision model choice.** Measured over 237 RetroStation sessions (2026-04-03 to 2026-12-01):
  - $8,120 at list prices: cache reads 49%, cache writes 35%, output 15%, fresh input 1%.
  - The figures are cross-checked against Claude Code's own `cost-state` totals: within 3% over 114 sessions.
- **Switching the main session's model per prompt loses money** (J15).
  - Of 1,305 all-Opus-5.5 prompts, switching one prompt to Sonnet 5.5 would have saved money on only 6.7% of them. That holds even with perfect foresight and quality ignored, and the total saving would be 3.1%.
  - Switching the costliest 10% would *lose* $134. Switching every prompt would lose $1,318.
  - The cause: caches are per model, and the median turn carries 302k tokens of context.
  - So route at session start and on delegated subtasks.
- **Small decisions cost almost nothing on any cheap tier, so automating them saves attention, not money.**
  - A ruling check is $0.0002–$0.0007 on JEV or Haiku 5.5. The median prompt costs $0.78.
  - JEV is the cheapest when each check sends a small, unique context (retrieved rulings): $0.03 against $0.11 for 200 checks.
  - Haiku 5.5 is cheaper when a large stable context repeats, because JEV has no caching: $0.24 against $0.14.
- **JEV's real offer is calibrated probabilities, and those are unproven on text.** In RR-Charts, where Jev and our reader disagreed, Jev's firm answers were right only 53–68% of the time.
- **The strongest model's past answers to your questions are already on record.** On 228 answered questions, Opus 5.5 marked an option "(Recommended)" with the full session in view, and you chose it 180 times (79%). On 22 questions you typed an answer of your own.
  - About one recommendation in five is overridden, so these decisions are genuinely yours. They stay with you (J18), and that part of the benchmark is dropped.
  - **79% is agreement, not correctness** (J22). Lance takes the recommendation when he's in a hurry and corrects it later. Recommendations were taken in a median 38 s, and 41 of 194 within 15 s per question; the other answers took 67–82 s. Work that follows a fast approval is where drift can get in unnoticed, so it is the first place a drift check should look.

## 1. Current state, with file references

### 1.1 JEV: what it is, and the only place it was used

**TypeSafe "System One" API**, read 2026-12-01 from docs.typesafe.ai/models.md and /go/*:
- `POST https://api.typesafe.ai/v1/systemone` takes `model`, `state` and `questions`.
- Question types: Choice (up to 255 options), Score (up to 10 levels), Noul (a yes-probability), and Box (images, 1.14 only).
- Each answer carries `probabilities` and a `confidence`. The docs say "Calibration is measured across groups of predictions; it does not guarantee that an individual answer is correct."
- Context: 64k tokens per request and 32k per question. A "Danger-Zone" header raises this to 262k, "slower and less accurate".
- Price: $0.042 per million input tokens. Output is free.
- No caching, no batch endpoint, no determinism guarantee, and no published latency.
- SDKs: Python (`typesafe_sdk`) and TypeScript (`@typesafe-ai/sdk`).

**RR-Charts' second reader**, removed in `3dd9da5`, still in history at `2359d56`:
- **Prompts** are module constants and builders in `rrdb/second_read.py`: `CONTEXT` and `KINDS`, `_positions()`, `station_options()`, and `questions()`.
- **The call** is in `answers_for()`: `client.system_one(state={"row": Image(png)}, questions=qs, model=MODEL, extra_headers=IMAGE_HEADER)`, on 8 threads.
- **State:**
  - A JSON answer cache keyed by the SHA-1 of each crop's bytes (`data/second_read/<date>.jev-1.14.0.json`), written atomically every 200 calls.
  - In-memory spend and error counters. A run stops at `max_dollars` or after 3 consecutive errors.
  - `airplay.flag` and `airplay.source`, written by `apply_decisions()`.
- **The driver** is `second_read_issue.py`: `--dry-run` for an estimate, `--limit` for a sample that writes nothing, and `--max-dollars`.
- **The result** is in RR-Charts `reports/typesafe_test.md`:
  - 98 of 100 clean rows read correctly.
  - On damaged rows it answered "unreadable" honestly.
  - Where the two readers disagreed, Jev's firm answers were right 53–68% of the time and ours 91–100%.
  - Dropped on Lance's rule: "if it is too trusting compared to our own tool, abandon it."
- **Leftover answers**: `scratch/typesafe_answers/1990-02-16.jev-1.14.0.json` and `1990-02-23.jev-1.14.0.json`. These are image OCR, so they are no use as a routing benchmark.

**Worth keeping:** the content-hash cache, the dry-run estimate, the dollar cap, and stopping after repeated errors.

### 1.2 RetroStation: prompts, model calls, state

- **No model calls in the repo.** A grep of `backend/`, `frontend/src/` and `scripts/` for `anthropic` and `typesafe` imports found nothing.
- **Prompts** are Claude Code turns, stored under `~/.claude/projects/D--PythonStuff-RetroStation*/**/*.jsonl`:
  - 1,618 files; 2,058 distinct prompts Lance typed or pasted.
  - The count keeps `turnOrigin` "human" or unset, and leaves out task notifications, app turns and messages from other sessions.
  - The median prompt is 37 characters, the p90 465. The long ones are pasted logs and briefs.
- **Model calls** happen in four places:
  - the main session, whose model and effort the user picks
  - subagents, which take their model from the Agent tool's `model` parameter, then frontmatter, then `CLAUDE_CODE_SUBAGENT_MODEL`, then the parent's model
  - the advisor, recorded inside a message's `usage.iterations`
  - `prompt` and `agent` hooks, which take a `model` field
- **What Claude Code lets a router change** (code.claude.com/docs/en/hooks and /sub-agents, read 2026-12-01):
  - `UserPromptSubmit` "can't replace the prompt; it only injects `additionalContext`", and no field changes the model.
  - `PreModelSwitch` only allows or denies a switch.
  - `PreToolUse` `updatedInput` "replaces a tool's arguments before it runs" and excludes no tool, so it should be able to rewrite the Agent tool's `model`. Untested.
- **State:**
  - transcripts, and memory (`~/.claude/projects/D--PythonStuff-RetroStation/memory/`)
  - `.claude/CLAUDE.md` (3.8k characters) and `.claude/rules/*.md` (9.5k)
  - `ARCHITECTURE.md` (23k)
  - `audit/rulings.jsonl`: 84 records (31 ACTIVE, 28 ACTIVE-fixed, 20 ACTIVE-no-change, 4 PROPOSED, 1 SUPERSEDED), about 76k characters, roughly 19k tokens
  - `.claude/frozen-tests.json`
- **The ACTIVE-fixed records are audit findings with fix commits.** For example, AUD-001 says "Fixed by PR #88 … as a2c0a8e". Commits `a2c0a8e`, `4fc286f` and `e2ff585` exist in this repo.

### 1.3 Drift checks that already exist (deterministic)

These are the CI jobs in `.github/workflows/ci.yml`:
- `ruff check` and `ruff format --check`
- `lint-imports`: the contracts in `pyproject.toml`, `[tool.importlinter]`
- `poe events-check`: the event graph checked against `audit/event-graph.baseline.json`
- `poe lint-proposed` and `poe types`
- `mypy backend --strict`
- `pytest --cov-fail-under=80`
- frontend `typecheck`, `test` and `build`

There is also a live gate: the PreToolUse guard `.claude/hooks/frozen_tests_guard.py`. It blocked this study's attempt to read `settings.local.json`.

**The gap:** only 4 of the 84 ledger records name a check. The rest are natural-language decisions that nothing verifies.

## 2. Measurements

All measured offline by `route_bench.py`. No API was called and nothing left the machine. Dollars are API list-price equivalents.

### 2.1 Tiers and prices, checked 2026-12-01

Sources: platform.claude.com/docs/en/about-claude/pricing and models/overview (docs.claude.com redirects there), and docs.typesafe.ai/models.md.

| Tier | Model | Input $/MTok | Cache read | Cache write 5m / 1h | Output | Latency (docs) |
|---|---|---|---|---|---|---|
| decision | `jev-1.14.0` | 0.042 | no cache | none | free | not published |
| small | `claude-haiku-5-5` | 0.10 (0.50 over 100k) | 0.01 | 0.125 / 0.20 | 0.50 | Fastest |
| mid | `claude-sonnet-5-5` | 2 | 0.10 | 2.50 / 4 | 10 | Fast |
| strong | `claude-opus-5-5` | 4 | 0.20 | 5 / 8 | 20 | Moderate |
| top | `claude-fable-5-2` | 8 | 0.20 | 10 / 16 | 40 | Moderate |

- Sonnet 5.5 costs exactly half of Opus 5.5 in every category.
- The Batch API is 50% off. Caches are per model.
- The minimum cacheable prompt is 512 tokens on all models above.
- The tool's Fable 5.1 and 5 cache-write prices are inferred (1.25x and 2x of base input), because the page doesn't list them.

### 2.2 Where the $8,120 went

| Split | Figures |
|---|---|
| By model | Opus 5.5 $5,834 · Opus 4.7 $1,037 · Sonnet 5 $354 · Fable 5.1 $271 · Opus 4.6 $252 · Sonnet 5.5 $112 · Fable 5.2 (advisor) $98 · the rest $162 |
| By category | cache read $3,950 · cache write $2,853 · output $1,234 · fresh input $83 |
| By effort | high $3,764 · xhigh $2,770 · unrecorded $1,442 · medium $131 · low $13 |
| Subagents | $2,570 (32%), of which Opus 5.5 is $1,949 |
| Main-session prompts | p50 $0.78 · p90 $5.42 · p95 $8.14 · the top 10% of prompts are 51% of attributed spend |
| Cross-check | 114 sessions with a Claude Code `cost-state` over $1: ours $6,323 against Claude Code's $6,149 (1.03x). Most sessions are within 5%. Two are 1.6x, where a resumed session restarted the `cost-state` counter. |

### 2.3 Per-prompt model switching: break-even

**The model.** For each all-Opus-5.5 main-session prompt:
- The first API message re-writes its whole context on Sonnet 5.5 (1 h TTL) instead of reading it.
- The rest run at Sonnet prices.
- Returning to Opus re-writes the tokens added during the prompt.
- This is per prompt (one user turn and all the API messages it caused), not per message.

**The results.**
- Context per main-session message: p50 302k tokens, p90 662k.
- 1,305 prompts, costing $2,456.
- A switch would have saved money on 87 of them (6.7%). With perfect foresight, switching exactly those saves $75, or 3.1%, before any loss of quality.
- Switching the top 10% by cost: −$134. Switching every prompt: −$1,318.

### 2.4 Prompt repeat rate (the ceiling on a prompt cache)

- 1.31% of 992 prompts of 40 characters or more repeat an earlier one once case and spacing are ignored.
- H4 needed 5%, so it failed. There will be no prompt-level answer cache (J9).
- The content-hash cache for decision tasks stays, because re-runs repeat identical (hunk, ruling) pairs.

### 2.5 Decisions put to Lance

- 171 `AskUserQuestion` calls and 328 questions.
- 169 calls returned answers. One failed validation, and one lost its permission stream.
- 297 answers parse to an option.
- 278 questions put a "(Recommended)" option first. Lance picked the first option in 213 of 297 (72%), and 194 of those 213 were labelled "(Recommended)".
- The headers are spread thin: the top one, "Scope", appears 9 times. A lookup table of past answers won't cover new questions.
- **The asking model's recommendation against Lance's choice:**
  - Opus 5.5: 180 of 228 (79%). Opus 4.7: 9 of 19.
  - Overall: 194 of 255 questions that carried a recommendation (76%).
  - On 22 questions Lance typed his own answer.
- **Time to answer, per question:**

  | Answer | n | Median | Within 15 s |
  |---|---|---|---|
  | Took the recommendation | 194 | 38 s | 41 (21%) |
  | Chose another listed option | 39 | 67 s | 6 (15%) |
  | Typed own answer | 34 | 82 s | 0 |
  | No recommendation offered | 30 | 42 s | 4 (13%) |

  Lance says he sometimes takes the recommendation because he is in a hurry, and says no or asks for clarification later. So agreement measures his clicks, not whether the choice was right (J22).

### 2.6 Not measured

- Any model's quality on our tasks.
- JEV latency on our inputs. Third-party figures for jev-1.13.0 are 0.36 s mean and 233 ms median (§5.0).
- Whether JEV bills the state once per request or once per question.
- Whether `updatedInput` rewrites the Agent tool's `model`.
- Subagent spend by subagent type.
- Lance's real bill.

## 3. Options

### 3.1 Routing approaches

| Approach | Cost / latency per decision | Expected savings (measured pool) | Failure modes | Evaluate by | Risk | Effort |
|---|---|---|---|---|---|---|
| **A. Rule-based** (task kind, read-only vs writing, path; e.g. Explore goes to Haiku) | $0, under 1 ms | Subagents: up to about $975 of the $1,949 Opus 5.5 subagent spend at Sonnet prices, more at Haiku, if quality holds | Rules go stale; new task shapes slip past | Routed-tier agreement with Opus on typed sets; how often each rule fires | Low | S |
| **B. Small classifier = JEV Choice** ("which tier?", with probabilities) | about $0.00004, latency unknown | The cases rules miss, same pool as A | Overconfidence (RR-Charts); a third vendor | Calibration curve (H1), agreement, escalation rate | Medium | S |
| **C. LLM as router** (Haiku 5.5, structured output) | about $0.0001–0.0007, under 1 s | Same as B | Self-reported confidence isn't calibrated | As B, plus the router's own cost | Low–Med | S |
| **D. Cascade** (cheap first, escalate on low calibrated confidence or a failed check) | 1 call, or 2–3 on escalation | Typed decisions only. **Not main-session turns** (§2.3) | A confident wrong answer never escalates; agentic failures surface late | Agreement, escalation rate, cost per *completed* task | Medium | M |
| **E. Embedding similarity to cached answers** | Embedding call plus a lookup; Anthropic has no embeddings endpoint | Capped by the 1.31% repeat rate (§2.4) | Stale answers after repo changes; another vendor | Hit rate, staleness on replay | High | M |
| **F. One model, effort routing** (Opus 5.5 at low or medium for routine work) | $0, keeps the cache | Output is 15% of spend, and high plus xhigh are 80% of it. The reachable cut is part of the output and thinking share, plus fewer turns | Low effort may need more turns | Opus-high against Opus-low agreement and cost (H6, J12) | Low | S |
| **G. Session-start routing** (suggest a model and effort per session from the task) | One cheap classification per session | Main-session Opus 5.5 is $3,885. Moving a routine share *f* of sessions to Sonnet saves about $1,940·*f* | A wrong guess lasts a whole session; the user can override | Label 100 past sessions by outcome | Low | S |

### 3.2 Drift-detection approaches

| Approach | Catches | Cost | Failure modes | Evaluate by | Risk | Effort |
|---|---|---|---|---|---|---|
| **1. Structural checks** against the agreed types and schemas (snapshots of the domain dataclasses, OpenAPI and the migration list, like the event-graph baseline) | Fields, endpoints or tables nobody agreed | $0 (CI) | Snapshot churn; re-baselines get rubber-stamped | Seeded changes caught; false alarms per PR | Low | S |
| **2. Type-level tests and lint rules** (mypy strict, import-linter, ruff; a contract per ruling where one can be expressed) | Layer breaks, forbidden imports, banned patterns | $0 | Only what a rule can express | Seeded violations caught | Low | S per rule |
| **3. Ledger checks** (a machine-checkable `checks` list on each ruling: test ids, grep patterns, contracts) | The mechanical part of a ruling | $0 once written | 4 of 84 have one today | Share of active rulings with a passing check | Low | M (one-off) |
| **4. Sampled LLM-judge reviews under a budget** (retrieve 3–5 relevant rulings per hunk; a cheap tier judges every pair; Opus reviews every flag plus a random 5% of passes) | Natural-language ruling and spec drift | About $0.0002–0.0007 per pair cheap, about $0.05 per Opus review, capped daily | False flags wear trust; a missed violation looks like a pass | Recall and precision on T1 (H3) | Medium | M |

### 3.3 Other frequent small judgments

- **Deterministic today, just not wired together:**
  - "Is this failure pre-existing?" Re-run it on `master`.
  - "Does a peer session own these changes?" ListAgents before git operations.
  - "Is this memory note stale?" Grep that the named file or function still exists.
  - The conventional PR title.
  - The branch base.
- **Cheap judge, then flag:**
  - "Does this backend change need an `ARCHITECTURE.md` update?" CLAUDE.md requires one in the same PR.
  - "Which rulings apply to this file?"
  - "Has Lance already ruled this?" Search the ledger and the decision logs before asking.
- **Re-check fast approvals (J22):** when a recommendation is taken within 15 s, tag the decision, and have the drift check compare the resulting work with the spec at the next PR. This catches a rushed "yes" before it piles up.
- **Pilot target:** the artist-model work (`feat/artist-model`, week 4, design and phase SPECs in the main checkout's git-ignored `docs/superpowers/specs/`). Lance has said he no longer knows what it is doing. A read-only drift audit there is the first real use of the checker, and its findings become labelled T1 data.

## 4. Recommended design

**Use rules first, a cheap tier for typed decisions, and Opus for references and samples. Route whole sessions and subtasks, never single main-session turns. Drift findings flag and never block.**

The brief's order is router → cache/tools → tier. Here the router's first stage *is* the cache, rules and tools lookup, because a hash lookup is free and the classifier step is not.

```mermaid
flowchart LR
    IN["Task in<br/>(session start, subtask, diff hunk, pending question)"] --> R0
    subgraph RT["1 · Router"]
        R0["Exact cache<br/>(content hash + model + stable-context hash)"] -->|miss| R1["Stored rules<br/>(routing rules, ledger checks)"]
        R1 -->|no rule| R2["Deterministic tools<br/>(ruff, mypy, lint-imports,<br/>events-check, git, grep)"]
        R2 -->|needs judgment| R3["Cheap classifier<br/>Haiku 5.5; JEV only if H1 passes"]
    end
    R0 -->|hit| OUT
    R1 -->|answered| OUT
    R2 -->|answered| OUT
    R3 --> T1["2 · Tier<br/>small: Haiku 5.5<br/>mid: Sonnet 5.5<br/>strong: Opus 5.5"]
    T1 -->|calibrated confidence<br/>below threshold| T1
    T1 --> DC["3 · Drift check<br/>structural + lint + frozen tests (always)<br/>ruling judge per hunk (cheap tier)<br/>Opus on flags + 5% sample (budgeted)"]
    DC --> OUT["4 · Output<br/>answer + findings as flags<br/>for Lance's review"]
    OUT -. store .-> R0
```

### 4.1 Where each piece runs

| Step | Mechanism | Why there |
|---|---|---|
| Session routing (G) | A `route` command or `SessionStart` note that suggests a model and effort. `UserPromptSubmit` may only add a suggestion | No hook changes the session model, and per-prompt switching loses money (§2.3) |
| Subtask routing (A, then C) | A `PreToolUse` hook on the Agent tool that rewrites `model` from the rules (needs Q5) | A subtask starts with a fresh context and loses no cache |
| Typed decisions (D) | Library: `Resolver[]`, then `Router`, then `Cascade` (`interfaces.ts`) | A closed answer set makes agreement and escalation measurable |
| Drift (1–4) | CI for 1–3. A `Stop` hook or pre-PR command for 4, findings into the PR body or a report | Flag only (J8). The checker enforces the budget |

## 5. Evaluation plan

### 5.0 What history and published benchmarks already answer

Testing should cover only what neither source settles.

**From our own history (free, already measured):**
- **What the strong model says about Lance's questions.** Opus 5.5's past recommendations are on record, made with full session context. Lance took them 79% of the time (§2.5), but some of those were rushed clicks, so the true agreement is lower and can't be read from the clicks (J22). Either way, auto-deciding would be wrong at least one time in five. **T3 and H5 are dropped** (J18).
- **Which hunks broke a rule.** The 28 ACTIVE-fixed findings name their fix commits, and the audit and Lance already judged those. The positives in T1 need no model reference.
- **Whether a mid-session switch pays.** It doesn't (§2.3, J15).

**From published work** (read 2026-12-01; the Jev papers cover jev-1.13.0, not the 1.14.0 we would use):
- **Jev's calibration on generic text decisions** is studied:
  - [arXiv 2609.37647](https://arxiv.org/abs/2609.37647) ran 37 datasets: pooled Choice ECE 0.028, with miscalibration "almost always overconfidence", selective prediction working, and $9.15 for 346k requests at 0.36 s mean.
  - [TypedBench, arXiv 2610.11392](https://arxiv.org/abs/2610.11392) used policy-rule tasks and found it "systematically underconfident" and "wording-sensitive": the wording alone moved accuracy 24 points, and its probabilities can do worse than its top answer when errors have unequal costs. It stays accurate up to 30k-token states, with a 233 ms median.
  - **What carries over:** Jev is roughly calibrated, the direction of error varies by task, and the prompt wording matters more than the model. So our test runs 3 wordings, and confidence stays a signal, never a gate (J7 stands).
  - **What doesn't:** neither paper tested code, diffs, Claude baselines or jev-1.14.0.
- **Routing in general:**
  - [RouterBench](https://arxiv.org/abs/2403.12031) (2024, older models) found a 2–5x cost spread at similar quality on stateless tasks.
  - [LLMRouterBench](https://arxiv.org/abs/2601.07206) (2026, 33 models) found many routers, including OpenRouter, don't beat simply using the best single model.
  - Both test single calls with no cache, which is the opposite of our sessions. They support J12 (beat the single-model baseline first) and add nothing about session routing.
- **Measuring judges:** [Reliability without Validity, arXiv 2606.19544](https://arxiv.org/abs/2606.19544) shows raw agreement overstates judge quality. **We report Cohen's κ** (chance-corrected), not raw agreement (J19). [CodeJudgeBench](https://arxiv.org/abs/2507.10535) judges whether code is correct, not whether it follows a project's rules, so it doesn't stand in for T1.

**What is left to test:**
1. Does a cheap tier (JEV or Haiku 5.5) judge *our* ruling conformance on *our* diffs? (T1, H2, H3, H1 on our domain)
2. Does session-start routing (G) hold up? This is better tested as a live trial than simulated: routine sessions start on Sonnet 5.5 for two weeks, and we count corrections against Opus sessions, from the transcripts (J20). It costs nothing extra.

### 5.1 Hypotheses and thresholds (fixed before any run)

| ID | Hypothesis | Pass | If it fails |
|---|---|---|---|
| H0 | (measured) Switching the main session's model per prompt saves money | ≥ 20% of prompts save money on a switch | **Failed: 6.7%, 3.1% of cost even with perfect foresight.** Per-prompt routing is out (J15) |
| H1 | JEV's confidence is calibrated on text decisions | Expected calibration error ≤ 0.05, **and** answers with confidence ≥ 0.9 agree with the reference ≥ 95% on T1 and T3 | JEV never gates or ends a chain (J7) |
| H2 | A cheap tier plus escalation matches Opus on typed decisions for much less | Agreement ≥ 90% **and** ≥ 10 points above the majority-class baseline, cost ≤ 40% of all-Opus, escalation ≤ 30% | Use Opus at low effort (F) instead |
| H3 | A cheap ruling judge finds violations | Recall ≥ 90% with the 95% interval's lower bound ≥ 80%, precision ≥ 50% on a balanced set | Drift stays deterministic plus Opus samples |
| H4 | (measured) Prompts repeat enough to cache | ≥ 5% | **Failed: 1.31%.** No prompt cache (J9) |
| ~~H5~~ | ~~A cheap model predicts Lance's choice~~ | Dropped (J18): Opus's own past recommendations already match only 79% | Questions stay with Lance |
| ~~H6~~ | ~~Opus at low effort matches Opus at high on typed decisions~~ | Dropped for typed decisions: they cost under $0.05 even on Opus, so the cascade-or-effort choice is worth cents. Effort routing (F) is tested in the session trial (J20) | |
| H7 | Session-start routing: routine sessions on Sonnet 5.5 need no more corrections than routine sessions on Opus | Correction rate per session (Lance redirecting or undoing work, counted from transcripts) within 1.25x of Opus, over two weeks | Sessions stay on Opus. Use effort (F) only |

### 5.2 Benchmark sets, from real history

- **T1, ruling and finding conformance.** Pairs of (diff hunk, ruling).
  - Positives: the hunks a fix commit changed, taken from that commit's parent. The 28 ACTIVE-fixed findings name their fix commits; three checked so far exist.
  - That gives roughly 28 findings' worth of positives. Recall of 26/28 has a 95% Wilson interval of 77–98%, so 28 can't show ≥ 90%. I'll add seeded violations, such as a forbidden import or a removed guard, to reach about 100 positives.
  - Scored balanced against 100 random hunks from merged PRs, with the majority baseline reported.
  - Reference: history for the positives (the fix commits). Opus 5.5 at high effort only where the cheap arms disagree with history, plus a 10% sample of negatives, with Lance spot-checking.
  - Each cheap arm runs 3 prompt wordings, because TypedBench found wording moves Jev 24 points.
- ~~**T2, tier needed**~~ is replaced by the live session trial H7. A model's guess at which tier "would have sufficed" is weaker evidence than real sessions run on that tier (J20).
- ~~**T3, Lance's choice**~~ is dropped (J18).

### 5.3 Metrics per arm

The arms run in order: JEV and Haiku 5.5 first, Sonnet 5.5 only if both fail H3, and Opus only as a reference on disagreements. The cascade is simulated from the stored rows, at no extra cost.

For each, measure:
- Cohen's κ against the reference, and the margin over the majority baseline (raw agreement too, but not as the headline)
- calibration (a reliability curve)
- cost per task and per completed task
- latency (p50 and p95)
- escalation rate

Results go to the `runs` table in `route_bench.sqlite`, in the `BenchRow` shape from `interfaces.ts`.

### 5.4 Cost estimate (`route_bench.py estimate`, list prices of 2026-12-01)

**As built** (`route_bench.py build`, 2026-12-01):
- **The tasks.** Each of the 28 ACTIVE-fixed audit findings becomes one *pair* of tasks. Both carry the same finding text, with every sentence about the fix removed so the text doesn't give the answer away:
  - the code its fix commit changed, as it was **before** the fix: history says "violates";
  - the same code **after** the fix: history says "conforms".
- **Total.** 56 tasks, 28 violating and 28 conforming. The majority baseline is 50%.
- **Arms.** JEV and Haiku 5.5 run 3 wordings each (168 calls apiece). Opus 5.5 is the reference, asked only where a cheap arm disagreed with history, plus a 10% sample.
- **Dry-run cost.** JEV $0.016, Haiku $0.071, Opus at most $2.18. Total under $2.30.
- **The limits.**
  - With 28 positives, recall of 26/28 has a 95% interval of 77–98%, so H3 can only pass at 28/28 or 27/28.
  - The finding text often quotes the offending line. That makes "before" easier to spot than a real drift check would find it.

**First plan, kept for reference:** T1 only, with retrieved rulings (0 cached + 4k fresh tokens per task, 200 tasks).

| Arm | Runs | Cost |
|---|---|---|
| JEV, 3 wordings | 600 | $0.10 |
| Haiku 5.5, 3 wordings | 600 | $0.33 |
| Opus 5.5 reference on about 60 disagreements and sampled negatives | 60 | $2.76 |
| Sonnet 5.5, only if JEV and Haiku both fail H3 | 200 | ($3.20) |
| **Total** | | **about $3.20, at most $6.40. Proposed cap: $10** |

The session trial (H7) costs nothing beyond normal work: it may well save money.

*Superseded first plan* (T1+T2+T3 on five arms each): about $88, cap $110. See J17.

The JEV figures assume state is billed once per request.

### 5.5 T1 results (run 2026-12-01, $0.87 in all)

The task set is the 56 tasks described in §5.4: the code before and after each of 28 fixes, labelled by history.

| Arm / wording | Accuracy | κ | Recall (95% CI) | Precision | "Unclear" | ECE | Accuracy at conf ≥ 0.9 (coverage) | p50 latency | $/task |
|---|---|---|---|---|---|---|---|---|---|
| JEV w1 | 0.73 | 0.47 | **0.96 (0.82–0.99)** | 0.68 | 2% | 0.10 | 0.93 (25%) | **119 ms** | **$0.00009** |
| JEV w2 | 0.71 | 0.45 | 0.89 (0.73–0.96) | 0.69 | 4% | 0.15 | 1.00 (13%) | 118 ms | $0.00009 |
| JEV w3 | 0.71 | 0.46 | 0.89 (0.73–0.96) | 0.71 | 5% | 0.16 | 1.00 (13%) | 116 ms | $0.00009 |
| Haiku 5.5 low, w1–w3 | 0.46–0.55 | 0.22–0.35 | 0.25–0.46 | 0.91–1.00 | 38–39% | 0.19–0.24 | 1.00 (11–18%) | 1.2 s | $0.00034 |
| Haiku 5.5 medium, w1–w3 | 0.61–0.70 | 0.41–0.52 | 0.46–0.64 | 0.93–1.00 | 27–32% | 0.08–0.14 | 0.82–1.00 (18–25%) | 1.5–2.2 s | $0.00043 |
| Opus 5.5 high, w1 (43 harder tasks*) | 0.91 | 0.83 | 0.91 (0.73–0.98) | 0.95 | 7% | 0.11 | 1.00 (19%) | 3.0 s | $0.017 |

\*Opus ran on every task a cheap arm got wrong, plus a 10% sample. Its set is harder than the full 56, so its row is not directly comparable to the others.

**Hypotheses:**
- **H1, JEV calibrated on our domain: failed.**
  - ECE was 0.10–0.16, against a threshold of 0.05.
  - Its firm answers (confidence ≥ 0.9) were right 93–100% of the time, but only 13–25% of answers were that firm.
  - Its low-confidence answers (mean 0.3) were still right 53% of the time, so it is underconfident at the low end, as TypedBench found.
  - J7 stands: JEV's confidence is a signal, not a gate.
- **H2, a cheap tier matches Opus: failed** for every cheap arm. The best was JEV at 73%, against the 90% needed.
- **H3, a cheap judge finds violations:**
  - JEV w1 **passed**: 27 of 28 violations found, the 95% interval's lower bound 82%, precision 68%.
  - JEV w2 and w3 **failed** narrowly: 25/28, lower bound 73%.
  - Haiku failed at both effort levels. It answers "unclear" instead of committing, though it is nearly always right when it does commit.
  - The pass rests on one wording and 28 positives, so it is promising, not settled.
- **Wording sensitivity** was much smaller than TypedBench's 24 points: JEV moved 2 points, Haiku 9.
- **Label quality is good.**
  - Opus disagreed with history on 4 of 43 tasks.
  - Three of those were "unclear": AUD-066 on both sides, and AUD-011 before. The code shown didn't contain enough to judge.
  - One was a real disagreement: AUD-051 after, which Opus called "violates" at confidence 0.6.
  - No API errors.

**What this means for the design** (J24, J25):
- JEV fits as a **recall-first filter**: wording w1, run on every hunk–ruling pair, at 0.12 s and $0.0001 a check.
  - A JEV "conforms" is final. That missed 1 violation of 28 here.
  - A JEV "violates" goes to Opus to confirm before Lance sees it.
- Here JEV flagged 40 of 56 tasks, but half the tasks were violations by construction. In real diffs most code conforms. JEV cleared 54% of conforming tasks, so Opus would review roughly half the hunks instead of all of them, at a cost of about 4% of violations slipping through.
- Haiku 5.5 is out as a drift judge at low and medium effort. Its "violates" answers are reliable (precision 0.93–1.00), so it could serve as a second opinion, but that wasn't tested as a pipeline.
- No Sonnet arm was run. The plan ran Sonnet only if both cheap arms failed H3, and JEV w1 passed.

**Still not shown:**
- How it does on real drift: rulings in plain language, rather than audit findings with a proof line.
- Results with more than 28 positives.
- JEV 1.14 on wordings beyond these three.

The artist-model drift audit's labelled findings are the next test set.

### 5.6 What saves Lance's time (J28)

Lance, 2026-12-01: "Money isn't the only thing I'm saving, time." On the $200/month plan, the order is: his attention, then waiting time, then plan limits (none hit), then API-credit dollars.

- **Catch drift early.** This is the biggest time saver. Reconstructing week-4 work ("I really don't know what it's doing") costs more of Lance's time than any model bill. The drift layer runs on every change:
  - JEV takes 0.12 s, costs $0.0001 a check, and is paid from credits.
  - Opus confirms each flag inside Claude Code, through a hook, an agent or `claude -p`. That runs on the plan, so it costs no extra money and waits on no one.
- **Fewer, labelled questions (J23).** Lance spent roughly 4 hours over eight months answering 297 questions. That figure is per-question medians times counts, and leaves out the cost of switching context. Each question that has a sensible default is one fewer interruption.
- **Re-check fast approvals (J22).** A rushed "yes" costs time later, when the work it led to has to be undone.
- **Session routing (H7) only pays in speed.** Sonnet 5.5 is rated "Fast" against Opus 5.5's "Moderate", but every correction it causes costs Lance more than the seconds it saves. H7 is now scored on corrections and time-to-done per routine session, not dollars. With no limits being hit, it is low priority unless Opus feels slow.

### 5.7 Pilot: artist-model drift audit (2026-12-01)

The full report is [pilot/artist-model-drift-2026-12.md](pilot/artist-model-drift-2026-12.md). It was done by hand by six reviewers, with independent verifiers. I re-checked the three code findings at `cb5d022c`.

- **What was built mostly matches what was agreed.** All 70 re-checked "conforms" citations held.
- **Two code gaps, both in 3a Credit picks, neither live:**
  - D1: a released pick is never offered again.
  - D2: "(Album Version)" counts as a version.
- **One design rule not built as written:** D3, the linker stops at the first link.
- **The rest is paperwork.**
- **Nothing from the artist model runs on dev.** All of it lands at the phase 7 cutover.

**Where drift actually got in** (J29). This is the drift checker's target list:
1. **Ruling text that claims Lance's approval** for details he OK'd only as a permission, or that the coordinator filled in after a fast "yes": D4 (4.1 caps) and D5 (3b mechanics).
2. **A ruled behaviour that a later phase re-implements its own way:** D2.
3. **A SPEC promise that no test pins:** D1 ("goes back on Credit picks").

Fast answers were always built *as answered*. Drift came from what was added around them.

The report's 94 labelled lines become the next T1 set: real rulings in plain language, on real code.

### 5.8 Second test: plain-language rules on the artist-model code (2026-12-01, $0.71)

- **The set:** 75 tasks from the pilot audit's labels (`route_bench.py build --pilot …`), at `cb5d022c`.
  - 5 drifts and 70 verified conformances, close to how often drift really turns up. The majority baseline is 93%.
  - Each task is the agreed rule text plus the cited code, 20 lines either side.
  - The audit's own notes were left out, because they give away the answer.

| Arm | Drifts caught (95% CI) | False flags on conforming code | Cleared | "Unclear" | κ | p50 |
|---|---|---|---|---|---|---|
| JEV, rule wording r1 | **2 of 5** (0.12–0.77) | 5.7% | 77% | 16% | 0.11 | 109 ms |
| JEV, finding wording w1 | 3 of 5 | 21% | 66% | 12% | 0.10 | 108 ms |
| Opus 5.5 high, r1 | 3 of 5 | **0%** | 66% | 35% | 0.18 | 2.9 s |

**Which drifts were caught:**
- Both models caught the *textual* drifts: the stale `matches.work_id` text in `ARCHITECTURE.md` (D6), and "no credit" against the ruled "No credited artist" (D10).
- **JEV missed all three behavioural drifts the audit flagged:** D1 (a released pick never re-offered), D2 (the version test) and D3 (the linker's stop rule).
- Opus caught D2 and answered "unclear" on D1 and D3. Neither can be seen in a 40-line window: D1 spans two services and a migration, and D3 depends on what `decide()` returns.
- Opus's 35% "unclear" rate says the same thing about the window: too little code to judge.

**Verdict.** **H3 fails on real rules** for JEV, with recall 0.40. The T1 pass (§5.5) was inflated by finding text that quotes the offending line, as §5.4 warned. A per-hunk cheap filter catches wording drift, not behavioural drift. The pilot audit found the behavioural drift with agents reading the SPEC and several files at once.

The cascade (JEV, then Opus on anything JEV doesn't clear) would send Opus 18 of 75 tasks, put no false flags in front of Lance, and catch only 2 of 5 drifts.

**What the drift checker becomes** (J30, superseding J24):
1. **Deterministic checks on every PR**, at no cost: the three J29 targets.
   - Ledger or SPEC text that attributes a detail to Lance when he only gave permission. Compare quoted "Lance's words" with the session transcripts.
   - A SPEC promise with no test that names it. D1 would have been caught.
   - A docstring that claims "uses X's rule" while the code doesn't call X. D2 would have been caught.
   - Rulings missing `supersedes`, and stale `check pending` entries.
2. **An agent audit per phase or PR, on the plan.** This is the pilot's method, at no extra cost: readers with the SPEC and repo access, then verifiers who try to refute each finding. It found every flag in §5.7 at no cost to Lance's attention until the report.
3. **JEV only as an optional wording check.** It is not on the path that catches the drift that matters.

## 6. Minimal prototype spec

1. **Extend `route_bench.py`** with:
   - `build`: writes the T1, T2 and T3 tasks to SQLite from git history, the ledger and the harvested asks
   - `run --arm X --max-dollars N --dry-run`: content-hash cache, dollar cap, stop after 3 errors, an observer on every call (the RR-Charts pattern)
   - `report`: the H1–H6 verdicts with baselines and intervals

   Anthropic calls use the official `anthropic` SDK with structured outputs. JEV calls use `typesafe_sdk`. IDs are pinned: `jev-1.14.0`, never `jev-latest`.
2. **Interfaces** are in [interfaces.ts](interfaces.ts):
   - `Resolver` and `AnswerCache`
   - `Router`, `RoutingRule` and `RouteDecision`
   - `TierRunner`, `Calibration` and `Cascade`
   - `DriftChecker`, `DriftFinding` (severity `info` or `flag`, never `block`) and `RulingRetriever`
   - `Budget`, `DecisionObserver` and `BenchRow`
3. **Out of scope until the hypotheses pass:**
   - the Agent-model hook
   - the Stop-hook drift judge
   - any change to `audit/rulings.jsonl`

## 7. Open questions, ranked by how much each changes the design

Each question says why it is asked:
- **[Unsure]:** I couldn't settle it from the evidence.
- **[Gap]:** I found a conflict or loophole.
- **[Your call]:** only you can decide.
- **[Permission]:** the rules need your yes.

None of these came from a loophole. Q6 and Q7 had sensible defaults, so I decided them (J23).

1. **Q1 [Unsure]: What is JEV here?** The brief described a codebase that doesn't exist. See the top of this page.
2. **Q2 [Unsure]: API prices or a subscription?** Only you know, and it decides whether the goal is dollars or rate limits.
3. **Q3 [Permission]: May the cut-down benchmark run, sending diff hunks and ruling text out, with a $10 cap?** It spends money and sends your code to outside services. Without TypeSafe the JEV arm drops out, and so does H1.
4. **Q3b [Your call]: Will you run the two-week session trial (H7)?** Routine sessions would start on Sonnet 5.5. It changes how you work.
5. **Q4 [Your call]: May a drift finding ever block?** My default is flag only (J8), so you can leave it.
6. **Q5 [Permission]: May I test `PreToolUse` `updatedInput` on the Agent tool's `model`, in a throwaway session?** It changes Claude Code settings. It isn't needed until subtask routing is built.
7. ~~Q6: implementation language~~: decided, Python, with `interfaces.ts` as the contract (J23).
8. ~~Q7: a `checks` field on ledger records~~: deferred until drift option 3 is built. The ledger is yours, so it will come back as a proposal then (J23).
