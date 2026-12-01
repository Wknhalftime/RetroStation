# JEV model routing and decision layer: research and proposal

Researched 2026-12-01. This is research only. No production code changed.

Files in this folder:
- [decisions.md](decisions.md): the decision log.
- [interfaces.ts](interfaces.ts): the prototype's TypeScript interfaces. They type-check under `--strict`.
- `scripts/research/route_bench.py`: the offline measuring tool.

## Read this first

1. **There is no JEV codebase to add a layer to.** "JEV" is TypeSafe's hosted decision model (`jev-1.14.0`).
   - It returns typed choices with probabilities, not text.
   - Our only use of it was an RR-Charts second reader. Lance dropped it on 2026-11-05.
   - RetroStation itself makes no model calls.

   I read the brief as follows: build a routing and decision framework around RetroStation's development work (the Claude Code sessions), with JEV as one candidate tier. That is assumption A1 and open question Q1. If it is wrong, section 1 still stands, and the router and drift interfaces don't depend on where prompts come from.

2. **The money is in session context, not in per-decision model choice.** Measured from 237 RetroStation sessions (2026-04-03 to 2026-12-01), at API list prices:
   - Total: $8,065. Cache reads are 49%, cache writes 35%, output 15%, fresh input 0.5%.
   - The median main-session turn carries a 302k-token context.
   - Switching that turn from Opus 5.5 to Sonnet 5.5 would cost $1.21 to rebuild the cache (1 h TTL), against $0.06 to read it on Opus. That is about 20 times more.

   So per-prompt routing of the main session loses money (decision J5). Routing pays at session start and on delegated subtasks.

3. **Small decisions are cheap enough to automate freely. What they save is Lance's attention, not dollars.**
   - A ruling-conformance check costs about $0.0007 on Haiku 5.5 and $0.0012 on JEV. The median main-session prompt costs $0.78.
   - The past sessions hold 171 `AskUserQuestion` calls (328 questions), every one answered. That is real ground truth for "would a cheap model have picked what Lance picked".

4. **JEV is not cheaper than Haiku 5.5 for this work.** JEV charges $0.042/MTok input with free output, but it has no prompt caching. Haiku 5.5 reads cached context at $0.01/MTok. For checks that repeat a large stable context (spec, rulings), Haiku costs less: $0.14 against $0.24 for 200 checks. JEV's case rests on calibrated probabilities, which are not yet shown on text (hypothesis H1).

5. **The benchmark is designed and costed but not run.**
   - Estimate: about $58 at list prices. I propose a $75 cap.
   - It would send diff hunks, ruling text, and past prompts and answers to Anthropic and TypeSafe. That needs Lance's yes (Q3).

## 1. Current state, with file references

### 1.1 JEV: what it is and where it has been used

**TypeSafe "System One" API**, read 2026-12-01 from docs.typesafe.ai/models.md and /go/*:
- `POST https://api.typesafe.ai/v1/systemone` takes `model`, `state` and `questions`.
- Question types: Choice (up to 255 options), Score (up to 10 levels), Noul (a yes-probability), and Box (images, 1.14 only).
- Each answer carries `probabilities` and a `confidence`. The docs say "Calibration is measured across groups of predictions; it does not guarantee that an individual answer is correct."
- Context: 64k tokens per request and 32k per question. A "Danger-Zone" header raises this to 262k, "slower and less accurate".
- Price: $0.042 per million input tokens. Output is free.
- No caching, no batch endpoint, no determinism guarantee, and no latency figures.
- SDKs: Python (`typesafe_sdk`) and TypeScript (`@typesafe-ai/sdk`).

**The only integration**, RR-Charts, removed in `3dd9da5`, still in git history at `2359d56`:
- **Prompts** are module constants and builders in `rrdb/second_read.py`: `CONTEXT` and `KINDS`, `_positions()`, `station_options()`, and `questions()`.
- **The model call** is in `answers_for()`: `client.system_one(state={"row": Image(png)}, questions=qs, model=MODEL, extra_headers=IMAGE_HEADER)`, with 8 worker threads.
- **State:**
  - A JSON answer cache keyed by the SHA-1 of each crop's PNG bytes, at `data/second_read/<date>.jev-1.14.0.json`, written atomically every 200 calls.
  - In-memory spend and error counters. A run stops at `max_dollars` or after 3 consecutive API errors.
  - Decisions written to the `airplay.flag` and `airplay.source` columns by `apply_decisions()`.
- **The driver** is `second_read_issue.py`. It has `--dry-run` (row count and cost estimate), `--limit` (a sample run that writes nothing) and `--max-dollars`.
- **The outcome** is in RR-Charts `reports/typesafe_test.md`:
  - Clean rows: 98/100.
  - Damaged rows: it answered "unreadable" honestly.
  - Where Jev and our reader disagreed, Jev's firm answers were right 53–68% of the time, against 91–100% for our reader.
  - Dropped on Lance's rule: "if it is too trusting compared to our own tool, abandon it."
- **Leftover caches**: RR-Charts `scratch/typesafe_answers/1990-02-16.jev-1.14.0.json` and `1990-02-23.jev-1.14.0.json`. These are image-OCR answers, so they are no use as a routing benchmark.

The four patterns worth keeping from it:
- the content-hash answer cache
- the dry-run estimate
- the dollar cap
- stopping after repeated errors

### 1.2 RetroStation: where prompts, model calls and state live

- **No model calls in the product.** A grep of `backend/` for `anthropic`, `typesafe_sdk` and `api.anthropic` found nothing.
- **Prompts** are Lance's Claude Code turns, stored as transcripts under `~/.claude/projects/D--PythonStuff-RetroStation*/**/*.jsonl`:
  - 1,618 files, 2,071 distinct typed prompts, 186k assistant message lines.
  - The median prompt is 38 characters, the p90 530.
- **Model calls** happen in four places:
  - the main session, whose model and effort the user picks
  - subagents, which take their model from the Agent tool's `model` parameter, then frontmatter, then `CLAUDE_CODE_SUBAGENT_MODEL`, then the parent's model
  - the advisor
  - `prompt` and `agent` hooks, which take a `model` field
- **What Claude Code lets a router change** (code.claude.com/docs/en/hooks and /sub-agents, read 2026-12-01):
  - `UserPromptSubmit` can block a prompt or add context. It "can't replace the prompt", and no field changes the model.
  - `PreModelSwitch` can only allow or deny a switch.
  - `PreToolUse` `updatedInput` "replaces a tool's arguments before it runs". No tool is excluded, so it should be able to rewrite the Agent tool's `model`. I haven't tested that.
- **State:**
  - transcripts
  - memory (`~/.claude/projects/D--PythonStuff-RetroStation/memory/`)
  - `.claude/CLAUDE.md` (3.8k characters) and `.claude/rules/*.md` (9.5k)
  - `ARCHITECTURE.md` (23k)
  - `audit/rulings.jsonl`, the rules ledger: 84 rulings (31 ACTIVE, 28 ACTIVE-fixed, 20 ACTIVE-no-change, 4 PROPOSED, 1 SUPERSEDED), about 76k characters, roughly 19k tokens at 4 characters a token
  - `.claude/frozen-tests.json`, the hashes of locked acceptance tests

### 1.3 Drift checks that already exist (deterministic)

These are the CI jobs in `.github/workflows/ci.yml`:
- `ruff check` and `ruff format --check`
- `lint-imports`: the import-linter contracts in `pyproject.toml`, `[tool.importlinter]`
- `poe events-check`: the event graph checked against `audit/event-graph.baseline.json`
- `poe lint-proposed` and `poe types`
- `mypy backend --strict`
- `pytest --cov-fail-under=80`
- frontend `typecheck`, `test` and `build`

There is also a live gate: the PreToolUse guard `.claude/hooks/frozen_tests_guard.py` blocks any command that names a frozen test or the guard itself. It fired during this research when I tried to read `settings.local.json`.

**The gap:** only 4 of the 84 rulings name a check. The rest are natural-language decisions that nothing verifies.

## 2. Measurements

All measured offline by `route_bench.py`. Nothing was sent anywhere. Dollars are API list-price equivalents, not what Lance pays if he is on a subscription (Q2).

### 2.1 Model tiers and prices, checked 2026-12-01

Sources: platform.claude.com/docs/en/about-claude/pricing and models/overview (docs.claude.com redirects to these), and docs.typesafe.ai/models.md.

| Tier | Model | Input $/MTok | Cache read | Cache write 5m / 1h | Output | Latency (docs) |
|---|---|---|---|---|---|---|
| decision | `jev-1.14.0` | 0.042 | no cache | none | free | not published |
| small | `claude-haiku-5-5` | 0.10 (0.50 over 100k) | 0.01 | 0.125 / 0.20 | 0.50 | Fastest |
| mid | `claude-sonnet-5-5` | 2 | 0.10 | 2.50 / 4 | 10 | Fast |
| strong | `claude-opus-5-5` | 4 | 0.20 | 5 / 8 | 20 | Moderate |
| top | `claude-fable-5-2` | 8 | 0.20 | 10 / 16 | 40 | Moderate |

- Sonnet 5.5 costs exactly half of Opus 5.5 in every category.
- The Batch API is 50% off. Caches are per model.
- Minimum cacheable prompt: 512 tokens on all the current models above.

### 2.2 Where the $8,065 went

| Split | Figures |
|---|---|
| By model | Opus 5.5 $5,878 · Opus 4.7 $1,037 · Sonnet 5 $354 · Fable 5.1 $271 · Opus 4.6 $252 · Sonnet 5.5 $112 · the rest $162 |
| By category | cache read $3,947 · cache write $2,852 · output $1,223 · fresh input $43 |
| By effort | high $3,754 · xhigh $2,726 · unrecorded $1,442 · medium $131 · low $13 |
| Subagents (sidechain) | $2,560 (32%), of which $1,953 is Opus 5.5 |
| Per prompt (main session) | p50 $0.78 · p90 $5.40 · p95 $8.05 · the top 10% of prompts are 51% of attributed spend |

### 2.3 The cost of switching model mid-session

- Main-session Opus 5.5 context per turn: p50 302k tokens, p90 662k.
- At the p50, reading the cache on Opus costs $0.061. Rebuilding it on Sonnet 5.5 costs $1.21 (1 h TTL) or $0.76 (5 min).
- One routed turn therefore costs 12–20 times the cache read it replaces, before any saving on output.

### 2.4 Prompt repeat rate (the ceiling on a prompt cache)

- Of 1,005 prompts of 40 characters or more, 1.29% repeat an earlier one once case and spacing are ignored.
- H4's threshold was 5%, so a prompt-level answer cache is not worth building (J9).
- A content-hash cache for decision tasks is still worth having, because a re-run re-asks identical (hunk, ruling) pairs.

### 2.5 Decisions put to Lance

- 171 `AskUserQuestion` calls, 328 questions, all answered.
- The headers are spread thin: the most common is "Scope", 9 times. Most decisions are one-offs, so a lookup table of past answers won't cover them, but they are labelled data for H5.

### 2.6 What I could not measure

- Any model's quality on any task (nothing was run).
- JEV latency, and whether JEV bills the state once per request or once per question.
- Whether `PreToolUse` `updatedInput` really rewrites the Agent tool's `model`.
- The subagent spend by subagent type (the transcripts' sidechain files don't carry the type in the fields harvested).
- Lance's actual bill.

## 3. Options

### 3.1 Routing approaches

Costs are per routing decision, using the measured sizes: a prompt context of about 1k tokens, and a 25k-token stable context for checks.

| Approach | Cost / latency per decision | Expected savings | Failure modes | How to evaluate | Risk | Effort |
|---|---|---|---|---|---|---|
| **A. Rule-based** (task kind, path, read-only vs writing; e.g. Explore goes to Haiku, frozen-test questions go to the hook) | $0, under 1 ms | Subagent spend: up to about $980 of the $1,953 Opus 5.5 subagent spend at Sonnet prices, more at Haiku, if quality holds | Rules go stale; misses new task shapes | Agreement of the routed tier's answer with Opus on the typed set; how often a rule fires | Low | S |
| **B. Small classifier = JEV Choice** ("which tier?", with probabilities) | about $0.00004, latency unknown | Same pool as A, on the cases rules miss | Overconfident (RR-Charts); no caching; a third vendor | Calibration curve (H1), agreement, escalation rate | Medium | S |
| **C. LLM as router** (Haiku 5.5, structured output) | about $0.0001–0.0007, under 1 s | Same as B | Router cost and latency on every task; self-reported confidence isn't calibrated | As B, plus cost of the router itself | Low–Med | S |
| **D. Cascade** (cheap first, escalate on low calibrated confidence or failed checks) | 1 call, or 2–3 on escalation | For typed decisions: most calls stay cheap if the escalation rate stays under 30% (H2). **Not for main-session turns** (§2.3) | A wrong but confident cheap answer never escalates; for agentic work, failure shows up late (tests fail, Lance corrects) | Agreement with Opus, escalation rate, cost per *completed* task | Medium | M |
| **E. Embedding similarity to cached answers** | Embedding call plus a lookup; Anthropic has no embeddings endpoint | Capped at about 1.3% hits on prompts (§2.4) | Stale answers when repo state changes; a fourth vendor | Hit rate, and staleness on replay | High | M |
| **F. One model, effort routing** (Opus 5.5 at low or medium for routine work) | $0, keeps the cache | Output is 15% of spend and high+xhigh are 80% of it, so the reachable cut is part of the output and thinking share, plus fewer turns | Lower effort can need more turns | Same typed set, Opus-high against Opus-low agreement and cost per task (J12) | Low | S |
| **G. Session-start routing** (suggest model and effort before a session starts, by task type) | One cheap classification per session | Main-session Opus 5.5 spend outside subagents is about $3,925. Moving a routine share *f* of sessions to Sonnet saves about $1,960·*f* | Wrong guess for a whole session; the user can override | Label 100 past sessions by outcome; compare | Low | S |

### 3.2 Drift-detection approaches

| Approach | Catches | Cost | Failure modes | Evaluate by | Risk | Effort |
|---|---|---|---|---|---|---|
| **1. Structural checks** against the agreed types and schemas (snapshots of the domain dataclasses, the OpenAPI schema, the migration list; alongside the existing event-graph baseline) | Changed fields, endpoints or tables nobody agreed | $0 (CI) | Snapshot churn; people rubber-stamp re-baselines | Seeded changes caught; false alarms per PR | Low | S |
| **2. Type-level tests and lint rules** (mypy strict, import-linter, ruff; new contracts per ruling where one can be expressed) | Layer breaks, forbidden imports, banned patterns | $0 | Only what a rule can express | Seeded violations caught | Low | S per rule |
| **3. Ledger checks** (give each ruling a machine-checkable `checks` list: test ids, grep patterns, import contracts) | A ruling's mechanical part | $0 once written | Only 4 of 84 have one today; writing them is the work | Share of active rulings with a passing check | Low | M (one-off) |
| **4. Sampled LLM-judge reviews under a budget** (retrieve the 3–5 rulings relevant to a hunk; a cheap tier judges every hunk; Opus reviews every flag and a random 5% of passes) | Natural-language ruling and spec drift | Cheap tier about $0.0007 per hunk–ruling pair; Opus about $0.05 per review; capped daily | False flags wear trust; a missed violation looks like a pass | Recall on seeded violations (the parents of the 28 ACTIVE-fixed rulings' fix commits); precision on clean PRs (H3) | Medium | M |

### 3.3 Other frequent small judgments to take off Lance's plate

Ordered by how much the memory and rules show each one costs today.
- **Already deterministic, just not wired up as one check:**
  - "Is this failure pre-existing?" Re-run the failing test on `master` (`feedback_test_failure_baseline`).
  - "Does a peer session own these changes?" ListAgents before git operations.
  - "Is this memory note stale?" Grep that the named file or function still exists.
  - "Is the PR title conventional?" A regex.
  - "Is this branch based on `master`?"
- **Cheap judge, then flag:**
  - "Does this backend change need an `ARCHITECTURE.md` update?" CLAUDE.md requires one in the same PR.
  - "Which rulings apply to this file?" Retrieval, then the judge.
  - "Is this question one Lance has already ruled?" Search the ledger and the decision logs before asking.
- **Predict, don't decide:** pre-select the likely answer in `AskUserQuestion` (H5). Lance still clicks it.

## 4. Recommended design

**Use rules first, a cheap tier for typed decisions, and Opus for references and samples. Route whole sessions and subtasks, never single main-session turns. Drift checks flag and never block.**

```mermaid
flowchart LR
    IN["Task in<br/>(prompt, subtask, diff hunk, pending question)"] --> R0
    subgraph S0["0 · Avoid the call"]
        R0["Exact cache<br/>(content hash + model + stable-context hash)"] -->|miss| R1["Stored rules<br/>(ledger checks, routing rules)"]
        R1 -->|no rule| R2["Deterministic tools<br/>(ruff, mypy, lint-imports,<br/>events-check, git, grep)"]
    end
    R0 -->|hit| OUT
    R1 -->|answered| OUT
    R2 -->|answered| OUT
    R2 -->|needs judgment| RT["1 · Router<br/>rules → cheap classifier<br/>(Haiku 5.5; JEV only if H1 passes)"]
    RT --> T1["2 · Tier<br/>small: Haiku 5.5<br/>mid: Sonnet 5.5<br/>strong: Opus 5.5"]
    T1 -->|calibrated confidence<br/>below threshold| T1
    T1 --> DC["3 · Drift check<br/>structural + lint + frozen tests (always)<br/>ruling judge on hunks (cheap tier)<br/>Opus on flags + 5% sample (budgeted)"]
    DC --> OUT["4 · Output<br/>answer + findings as flags<br/>for Lance's review"]
    OUT -. store .-> R0
```

### 4.1 Where each piece runs

| Step | Mechanism | Why there |
|---|---|---|
| Session routing (G) | A `route` command or a `SessionStart` note that suggests a model and effort. A `UserPromptSubmit` hook may only *add a suggestion* | No hook can change the session model, and per-turn switching costs 12–20x (§2.3) |
| Subtask routing (A, then C) | A `PreToolUse` hook on the Agent tool that rewrites `model` from the routing rules (needs the `updatedInput` check, Q5) | A subtask starts with a fresh context, so it loses no cache |
| Typed decisions (D) | A library call: `Resolver[]`, then `Router`, then `Cascade` (`interfaces.ts`) | A closed answer set makes escalation and agreement measurable |
| Drift (1–4) | CI for 1–3. A `Stop` hook or a pre-PR command for 4, writing findings to the PR description or a report | Flag only (J8). Budget enforced in the checker |

## 5. Evaluation plan

### 5.1 Hypotheses and thresholds (fixed before any run)

| ID | Hypothesis | Pass | Fail means |
|---|---|---|---|
| H0 | (measured) Model switches inside a session cost more in cache than they save | Shown by §2.3 | Already passed. Per-turn routing is out (J5) |
| H1 | JEV's confidence is calibrated on text decisions | Expected calibration error ≤ 0.05, **and** answers with confidence ≥ 0.9 agree with the reference ≥ 95% on T1 and T3 | JEV is never a gate or an end-of-chain tier (J7) |
| H2 | A cheap tier plus escalation matches Opus on typed decisions for much less | Agreement ≥ 90%, cost ≤ 40% of all-Opus, escalation ≤ 30% | Use Opus at low effort (F) instead |
| H3 | A cheap ruling judge finds real violations | Recall ≥ 90% on seeded violations, precision ≥ 50% on clean hunks | Drift stays deterministic plus Opus samples only |
| H4 | (measured) Prompts repeat enough to cache | ≥ 5% repeats | Failed at 1.29%. No prompt cache (J9) |
| H5 | A cheap model predicts Lance's own choice in `AskUserQuestion` | ≥ 80% top-1 against his real answers, ≥ 95% on the questions it marks confident | Questions stay as they are: no pre-selection |
| H6 | Opus 5.5 at low effort matches Opus at high on typed decisions | Agreement ≥ 95% at ≤ 50% cost | A cascade has to beat F to be worth building |

### 5.2 Benchmark sets, all from real history

- **T1, ruling conformance.** Pairs of (diff hunk, ruling).
  - Positives: the code just before each fix commit of the 28 ACTIVE-fixed rulings.
  - Negatives: random hunks from merged PRs.
  - Reference: Opus 5.5 at high effort, with 10% spot-checked by Lance.
  - 200 tasks.
- **T2, tier needed.** 200 sampled past prompts with their session outcome.
  - Reference: Opus judging which tier would have sufficed, plus whether Lance had to correct the work.
  - This is the weakest label of the three. I'll report it with that caveat.
- **T3, Lance's choice.** The 328 harvested `AskUserQuestion` questions, each with a short context window.
  - Reference: **Lance's real answer**, not a model's. This is the only set with ground truth from a person.

### 5.3 Metrics per arm

The arms are JEV, Haiku 5.5, Sonnet 5.5, the Opus 5.5 reference, Opus at low effort, and the cascade.

For each, measure:
- agreement with the reference
- calibration (a reliability curve)
- cost per task and per completed task
- latency (p50 and p95)
- escalation rate

Results go to the `route_bench.sqlite` `runs` table, extended with the `BenchRow` shape in `interfaces.ts`.

### 5.4 Cost estimate (`route_bench.py estimate`, list prices of 2026-12-01)

| Set | Tasks | JEV | Haiku | Sonnet | Opus ref | Total |
|---|---|---|---|---|---|---|
| T1 | 200 | $0.24 | $0.14 | $3.36 | $9.52 | $13.26 |
| T3 | 328 | | | | | $31.70 |
| T2 | 200 | | | | | about $13 (same shape as T1) |
| **All** | | | | | | **about $58. Proposed cap: $75** |

The JEV figure assumes state is billed once per request. If it is billed per question, its cost multiplies by the number of questions.

## 6. Minimal prototype spec

1. **Extend `route_bench.py`** with:
   - a `build` subcommand that writes T1, T2 and T3 tasks to SQLite from git history, the ledger and the harvested asks
   - a `run --arm X --max-dollars N --dry-run` subcommand, modelled on RR-Charts' `answers_for` (content-hash cache, dollar cap, stop after 3 errors, an observer for every call)
   - a `report` subcommand that computes the H1–H6 verdicts from stored rows

   The Anthropic calls use the official SDK (`anthropic`) with structured outputs. The JEV calls use `typesafe_sdk`. Model IDs are pinned (`jev-1.14.0`, never `jev-latest`).
2. **Interfaces** are in [interfaces.ts](interfaces.ts):
   - `Resolver` and `AnswerCache`
   - `Router`, `RoutingRule` and `RouteDecision`
   - `TierRunner`, `Calibration` and `Cascade`
   - `DriftChecker`, `DriftFinding` (severity `info` or `flag`, never `block`) and `RulingRetriever`
   - `Budget`, `DecisionObserver` and `BenchRow`
3. **Out of scope until the hypotheses pass:**
   - the `PreToolUse` Agent-model hook
   - the Stop-hook drift judge
   - any change to `audit/rulings.jsonl`

## 7. Open questions for Lance, ranked by how much each changes the design

1. **Q1: What is JEV here?** I took it to mean TypeSafe's Jev model, with the framework built around RetroStation's Claude Code work. If you mean a different JEV project, or a different "incoming prompts" stream (say, an app you're building that calls models), sections 3 and 4 change. Section 1 doesn't, and the interfaces mostly don't.
2. **Q2: Do you pay API prices or a subscription?** On a subscription the goal moves from dollars to rate-limit headroom and speed, and session routing (G) matters more than per-decision savings.
3. **Q3: May the benchmark send data out, within a $75 cap?** It would send diff hunks, ruling text, sampled past prompts and your past `AskUserQuestion` answers to Anthropic, and the same to TypeSafe for the JEV arm. Without TypeSafe the JEV arm drops out, and so does H1.
4. **Q4: May a drift finding ever block?** For example, a Stop hook that keeps a session going until a flag is answered. My default is flag only (J8).
5. **Q5: May I test `PreToolUse` `updatedInput` on the Agent tool's `model`?** It is a settings change in a throwaway session. It decides whether subtask routing can be automatic or only advised.
6. **Q6: Which implementation language?** TypeScript, as the interfaces are written, or Python to match the repo's hooks, CI and tooling. I'd pick Python, keeping `interfaces.ts` as the contract.
7. **Q7: Should rulings get a machine-checkable `checks` field (option 3)?** It changes the ledger's format, and the ledger is yours.
