# JEV routing study: decision log

[Back to the study](README.md)

This log belongs to the study. It is separate from `audit/rulings.jsonl` and uses no AUD-R numbers.
The ledger is Lance's, and this study only reads it.

**Statuses:**
- **Ruled:** settled for this study. Later sessions don't reopen it unless new evidence names it.
- **Superseded:** reversed. The entry names what replaced it.
- **Provisional:** my default, waiting on an open question in the README.

The **By** column says who decided. "Claude" means a research decision made in this session. "Lance" means
his own words, quoted with the place they're recorded.

| ID | Date | Status | By | Decision | Evidence / reason |
|---|---|---|---|---|---|
| J1 | 2026-12-01 | Superseded by J2 | Claude | JEV is a codebase whose prompt-building and model-call code can be mapped. | This was the brief's framing. The search found no such code. |
| J2 | 2026-12-01 | Provisional (Q1) | Claude | "JEV" means TypeSafe's Jev models (`jev-1.14.0` / `jev-latest`, System One API). The framework to build is a routing and decision layer around RetroStation's development work, with JEV as one tier. | The only JEV anywhere on the machine is RR-Charts `rrdb/second_read.py` at `2359d56` (removed in `3dd9da5`) and its answer caches. RetroStation has no model calls in `backend/`. |
| J3 | 2026-12-01 | Ruled | Claude | No paid benchmark runs this pass. Only the offline harvest and profile ran. | The brief says to estimate and ask first. A run would send prompt, diff and ruling text to TypeSafe and Anthropic (Q3). |
| J4 | 2026-12-01 | Ruled | Claude | The benchmark covers typed decisions only (closed answer sets). Open-ended coding turns are out. | "Agreement with the strongest model" is only defined when answers can be compared exactly. |
| J5 | 2026-12-01 | Superseded by J15 | Claude | Don't switch the main session's model per prompt, because one message's cache rewrite on Sonnet ($1.21) is about 20 times its cache read on Opus ($0.06). | This compared the wrong quantities: one rewrite against one read, ignoring that the rest of the prompt runs at half price. The advisor's review caught it. |
| J6 | 2026-12-01 | Ruled | Claude | Deterministic checks come first, and a model judges only what they can't express: mostly natural-language rulings. | The repo already enforces types, lint, import contracts, the event graph and frozen tests. Only 4 of 84 rulings name a check. |
| J7 | 2026-12-01 | Ruled | Claude | JEV's confidence may not gate, end an escalation, or clear a flag until H1 passes on text tasks. | RR-Charts: where Jev and our reader disagreed, Jev's firm answers were right 53–68% of the time (`reports/typesafe_test.md`). The image input it used was marked not production-ready, so text may differ in either direction. |
| J8 | 2026-12-01 | Provisional (Q4) | Claude | Drift findings flag and never block. | Two inputs. Lance's RR-Charts rule (2026-11-05, `reports/typesafe_test.md`): "if it is too trusting compared to our own tool, abandon it". And the memory note "Human stays in review": a trial may only widen Lance's review window, never auto-decide. That note is unconfirmed as a ruling for this study. |
| J9 | 2026-12-01 | Ruled | Claude | The cache is an exact content-hash answer cache. No embedding-similarity cache. | Coding answers depend on repo state, so a "similar" prompt's answer goes stale. Anthropic has no embeddings endpoint, which would add a third vendor. The measured repeat rate is in README §2.4. |
| J10 | 2026-12-01 | Ruled | Claude | Prices are a snapshot taken 2026-12-01 from platform.claude.com (docs.claude.com redirects there) and docs.typesafe.ai. Re-check before any run. | The brief asked for this. The skill's cached table is from 2026-11-03 and matched. |
| J11 | 2026-12-01 | Ruled | Claude | The measuring tool is Python (`scripts/research/route_bench.py`) and the interfaces are TypeScript, as asked (`interfaces.ts`). | The repo's tooling, hooks and CI are Python. The brief asked for TS interfaces. The implementation language is open (Q6). |
| J12 | 2026-12-01 | Ruled | Claude | Before any multi-model cascade, measure the single-model baseline: Opus 5.5 at lower effort on the same tasks. | Caches are model-scoped. Anthropic's guidance is that lower effort on the newest model often matches older models at high effort, so a cascade has to beat that, not all-Opus-at-high. |
| J13 | 2026-12-01 | Ruled | Claude | Harvested prompt text stays in `docs/research/jev-routing/data/` (git-ignored) and is never committed. | It is Lance's private session text. |
| J14 | 2026-12-01 | Ruled | Claude | A "prompt" is a user turn whose `turnOrigin` is "human" or unset. Task notifications, app turns and other sessions' messages are left out. Advisor iterations are priced as their own model. | The first harvest counted every such turn as Lance's. 39 messages carried advisor iterations on another model. |
| J15 | 2026-12-01 | Ruled | Claude | Don't switch the main session's model per prompt. Route at session start, or route delegated subtasks (subagents, hooks, scripts), which start with a fresh context. | Per-prompt break-even (README §2.3): of 1,305 all-Opus-5.5 prompts, a switch to Sonnet 5.5 saves money on only 6.7%. That is 3.1% of their cost even with perfect foresight. Switching the costliest 10% loses $134. Separately, no Claude Code hook can change the session model. |
| J16 | 2026-12-01 | Ruled | Claude | The H2, H3 and H5 thresholds are set against baselines: the majority class for H2 and H3, and "always pick the first option" (72%) for H5. T3 strips "(Recommended)" labels and shuffles options. | 278 of 328 past questions put a "(Recommended)" option first, and Lance picked the first option in 213 of the 297 answered. |
