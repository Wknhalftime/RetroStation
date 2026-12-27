---
paths:
  - "backend/**/*.py"
---

## Refactoring Discipline

Applied when a task involves "refactor", "clean up", "simplify", or "improve" — or when encountering functions >30 lines, deeply nested ifs (3+ levels), or names containing "and".

- Write tests covering ALL current observable behavior BEFORE changing a single line of production code. No safety net = no refactoring.
- Follow the sequence: Rename (clarify) → Extract (sub-functions) → Restructure (call graph) → Generalize (patterns). Never jump straight to a design pattern.
- >4 parameters on a function signature → group related params into a dataclass or config object.
- Tolerate temporary duplication. Two similar blocks that represent DIFFERENT domain concepts must not be merged — they will diverge. Only merge when both change for the same reason.
- Define ONE concrete stopping criterion before starting: "After this refactor, adding feature X requires only a new file with zero edits to existing code." Stop when achieved.
