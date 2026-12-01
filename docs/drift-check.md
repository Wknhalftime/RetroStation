# Drift check

`scripts/drift_check.py` flags places where the agreed rulings, the phase SPECs and the code have
drifted apart. Run it before opening a PR. It prints flags for Lance to review.

- It **never blocks**: it always exits 0, and no severity is "block" (J8).
- It **never edits**: no code, no ledger, no SPEC.
- It **makes no model calls**. Every check is deterministic (J29, J30).

The design comes from the JEV routing study (PR #276): decision J30 in
`docs/research/jev-routing/decisions.md`, README §5.7 and §5.8.

## Running it

```powershell
uv run python scripts/drift_check.py
```

| Option | What it does |
|---|---|
| `--ref REF` | Reads a git ref (`origin/feat/artist-model`, `cb5d022c`) without checking it out. The default is the working tree. |
| `--base BASE` | Lists only findings in this change: files changed since the merge base, rulings added or edited, and SPECs whose phase a changed file cites. The default is `master`. |
| `--all` | Lists every finding, not only the change. |
| `--specs-dir DIR` | Where the phase SPECs are. The default is the main checkout's `docs/superpowers/specs`. The SPECs are git-ignored, so a worktree has none of its own. |
| `--out FILE` | The findings file. The default is `drift/findings.jsonl` inside the git dir, so the run leaves the tree clean. |

**Output:**
- a summary on the console: counts per check, every flag in full, then a few info lines per check
- a JSON-lines findings file, one finding per line

## The findings file

Each line has the `DriftFinding` shape from `docs/research/jev-routing/interfaces.ts`:

```json
{"check": "ledger_hygiene", "severity": "flag", "path": "audit/rulings.jsonl:92",
 "rulingId": "AUD-R044", "summary": "AUD-R044 still says \"check pending: 0b\" …",
 "evidence": null}
```

The six fields keep their names from that file.

- **`check`** takes four new values, one per check below. `interfaces.ts` on #276 needs them added to `DriftCheckKind`.
- **`evidence`** is always `null`, because no model answers.
- **`path`** carries a line number as `file:line` when one is known.

## The four checks

| Check | Flag | Info | Pilot rows |
|---|---|---|---|
| `attribution` | A code comment or docstring crediting Lance with a design value or ruling ("the budget Lance approved"), with none of his words quoted. Also an ACTIVE ruling that cites D or R ids which its phase SPEC records next to the coordinator's own readings ("the coordinator's reading of D5", "ruled D55–D58 …; the coordinator took the mechanics"), when the ruling doesn't say which details are the coordinator's. The ids may be Lance's own answers. The flag asks which details around them are his. | The same claim in code with his words quoted. Every ACTIVE ruling that credits Lance ("Lance chose", `Lance, 2026-11-12: "…"`, "as recommended"). | D4, D5 |
| `untested_promise` | An ACTIVE ruling's named check (`Check: tests/x.py (3b)`) is not in the tree, and its phase is not listed as `check pending`. | An ACTIVE ruling that names no check. A SPEC decision row that no test cites by phase and id. A SPEC row that names a page ("Credit picks") which none of its pinning tests mention outside their imports. A SPEC's "Proved by" tests that are missing, listed once per SPEC. A SPEC phase that nothing in the tree proves or cites yet. | D1 (info) |
| `claimed_reuse` | A docstring or comment that says it applies another module's rule ("(2b's Unmapped page predicate)", "by `x`'s rule"), when the function never calls that module or refers to that name. | The same kind of claim used descriptively ("what `x`'s check finds"). | D2 |
| `ledger_hygiene` | A ruling that retires named code ("X is retired", "Retired in phase N, do not recreate: X") with an empty `supersedes`, while an older ACTIVE ruling still describes X as live. A `check pending: P` entry whose phase-P checks all exist. | `ARCHITECTURE.md` lines that still name retired code, except the Retired table's own rows and lines saying it is gone. | D6, D8 |

**How a phrase is resolved.** "Unmapped page" is matched by its capitalised words against backend
module names and against the first line of each module docstring. The modules those import count
too. There is no alias table, so no rule is written to hit a single pilot row.

**What it reads.**
- `audit/rulings.jsonl`
- the phase SPECs: `*phase-*-spec.md` tables with rows `D…`, `S…` and `E…`
- `backend/` and `scripts/` Python (comments and strings only, through `tokenize`)
- `frontend/src` sources
- `ARCHITECTURE.md`
- test files, for their names and the ids they cite. Findings never quote a test's body.

## What it can't catch

- **Behaviour.** Two examples from the pilot:
  - D3: the linker stops at the first link. Seeing it needs to know what `decide()` returns.
  - D1's substance: a released pick is never offered again. That spans two services and a migration.

  The per-phase agent audit (J30 part 2) covers these.
- **Prose retirements.** A retirement with no code name in it, such as D6's AUD-R080 part or D7's
  overridden "phase 4 brings a new work link".
- **Wording and scope.**
  - D10: "no credit" against "No credited artist".
  - D11: scope that no SPEC names.
  - D12: a SPEC never updated after an accepted answer.
  - D9: `ARCHITECTURE.md` contradicting itself.

## Tests

`tests/scripts/drift/` has one test file per check. They use the in-memory `Tree` fake in
`tests/fakes/drift_tree.py` and synthetic ledgers and SPECs. `test_cli.py` builds a throwaway git
repository to check the change scope and that the command exits 0 even when it can't run.

```powershell
uv run pytest tests/scripts/drift -n 0
```
