---
paths:
  - ".claude/rules/**"
---

# Rules Index

Each rule file loads when Claude reads or edits a file matching its `paths:` frontmatter.
`paths:` is the only key Claude Code reads; a rule without it loads in every session.
Files are sorted from broadest scope to narrowest.

| File | Paths | What it covers |
|---|---|---|
| [design-principles.md](design-principles.md) | `backend/**/*.py` | Core principles: composition, single-responsibility, Protocol-before-import, dependency counting |
| [error-handling.md](error-handling.md) | `backend/**/*.py` | Exception discipline: no bare `except`, no try/except as control flow, layered re-raising, retry rules |
| [refactoring-workflow.md](refactoring-workflow.md) | `backend/**/*.py` | Refactor sequence (Rename → Extract → Restructure → Generalize), function-shape thresholds (>4 params, >30 lines), test-first safety net |
| [design-pattern-signals.md](design-pattern-signals.md) | `backend/**/*.py` | When to reach for Strategy / Observer / Repository / CQRS / non-Singleton |
| [architecture-boundaries.md](architecture-boundaries.md) | `backend/routers/**/*.py` | Endpoints do exactly 3 things; no new wiring sites |
| [domain-layer-purity.md](domain-layer-purity.md) | `backend/domain/**/*.py` | Zero framework imports in domain; ports and adapters live outside it |

## Conventions

- One topic per file. If a rule could plausibly fit two files, it lives in
  exactly one — the others cross-reference.
- Rules are concrete and counter-example-driven, not vague principles.
- Glob scope should match where the rule is actually enforceable; don't
  hide a project-wide rule behind a layer-specific glob.
