"""The findings file (JSON lines) and the summary printed for Lance."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from .findings import CheckKind, DriftFinding, Severity

_INFO_SHOWN = 8


def write_findings(findings: Sequence[DriftFinding], out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(f.to_json() + "\n" for f in findings), encoding="utf-8")


def _line(finding: DriftFinding) -> str:
    where = finding.path or finding.ruling_id or "-"
    return f"  [{finding.severity}] {where}\n      {finding.summary}"


def summary(
    findings: Sequence[DriftFinding], *, heading: str, outside: int, out: Path | None
) -> str:
    """Flags in full, then each check's info lines, a few at a time."""
    counts = Counter((f.check, f.severity) for f in findings)
    lines = [heading, ""]
    for check in CheckKind:
        lines.append(
            f"  {check:<17} {counts[(check, Severity.FLAG)]:>4} flag "
            f"{counts[(check, Severity.INFO)]:>5} info"
        )
    if outside:
        lines.append(f"  ({outside} more outside this change; --all lists them)")
    flags = [f for f in findings if f.severity is Severity.FLAG]
    if flags:
        lines += ["", f"FLAGS ({len(flags)}): for review, nothing is blocked"]
        lines += [_line(f) for f in flags]
    for check in CheckKind:
        infos = [f for f in findings if f.check is check and f.severity is Severity.INFO]
        if not infos:
            continue
        lines += ["", f"INFO, {check} ({len(infos)})"]
        lines += [_line(f) for f in infos[:_INFO_SHOWN]]
        if len(infos) > _INFO_SHOWN:
            lines.append(f"  … and {len(infos) - _INFO_SHOWN} more in the findings file")
    if out is not None:
        lines += ["", f"Findings file: {out}"]
    return "\n".join(lines)
