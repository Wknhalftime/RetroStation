"""Flag drift between Lance's rulings, the phase SPECs and the code, before a PR.

    uv run python scripts/drift_check.py [--ref REF] [--base master] [--all]

Read-only and deterministic: no model calls, no edits, and it always exits 0 (J8, J30). See
docs/drift-check.md.
"""

from __future__ import annotations

import sys

from drift.cli import main

if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    sys.exit(main())
