"""The linker's gate (artist model phase 4.2 PR 2, SPEC S5, E4; D11, D16; design C12, C16;
AUD-R043, AUD-R095, AUD-R096), the stage's only switch from phase 4.3 (PR 1, SPEC D1, S8).

**The gate** reads the newest harness report: the one ``poe link-harness`` writes to
``audit/link-harness/<date>.json``, newest by the date in its name. ``harness_passed`` passes
only when that report's own gate passed, the report was made at the thresholds asked about
(the run's, from ``build_thresholds``; the report records the thresholds it ran at), and the
named cases ran with none failing. No report, or an unreadable one, is no pass.

From phase 4.3 there is no setting (D1, Lance, 2026-12-22): the stage always runs the linker,
and the gate, checked at every run (D16), decides whether it writes. A later failing report, a
threshold change (whose run D11 refuses until the fixtures are re-exported) or a broken named
case turns the linker back to recording only. The ``artist_linker`` setting, its modes and its
save rule are retired: the key has no rule any more, so the generic save stores whatever it is
given, and nothing reads it (tests/integration/test_linker_always_on_pg.py stores the row
and runs the stage).
"""

from __future__ import annotations

import importlib
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict, replace
from datetime import date
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from backend.config import get_settings
from backend.domain.linking import LinkingThresholds
from backend.services import link_gate
from backend.services.link_gate import harness_passed
from backend.services.repository_factory import build_thresholds
from backend.services.setting_rules import save_setting
from tests.fakes.user_settings import FakeUserSettingRepository

ROOT = Path(__file__).resolve().parents[2]


def current() -> LinkingThresholds:
    """The thresholds the app runs at, as the task builds them."""
    return build_thresholds(get_settings()).linking


def report(
    folder: Path,
    day: str,
    *,
    passed: bool,
    thresholds: LinkingThresholds | None = None,
    named_failed: Sequence[str] = (),
) -> None:
    """A harness report as ``scripts/link_harness.py`` writes it, with what the gate reads
    filled in faithfully: its gate, the thresholds it ran at, and its named cases."""
    doc: dict[str, Any] = {
        "date": day,
        "thresholds": asdict(thresholds or current()),
        "precision": {"sampled_links": 200, "wrong": 0 if passed else 6, "unlabelled": 0},
        "coverage": {"linked_plays": 70, "queue_plays": 100, "share": 0.7},
        "sources": {},
        "wrong_links": [],
        "named": {"passed": 11 - len(named_failed), "failed": list(named_failed)},
        "gate": {
            "passed": passed,
            "max_wrong": 5,
            "min_coverage": 0.7,
            "min_sample": 200,
            "random_links": 200,
        },
    }
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{day}.json").write_text(json.dumps(doc), encoding="utf-8")


@pytest.fixture
def reports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder the gate reads, empty, in place of ``audit/link-harness``."""
    folder = tmp_path / "link-harness"
    folder.mkdir()
    monkeypatch.setattr(link_gate, "REPORTS", folder)
    return folder


def test_the_reports_are_the_harness_s() -> None:
    """The gate reads the folder the harness writes to by default."""
    assert link_gate.REPORTS == ROOT / "audit" / "link-harness"


def _other(thresholds: LinkingThresholds) -> LinkingThresholds:
    return replace(thresholds, common_acts=thresholds.common_acts + 1)


@pytest.mark.parametrize(
    ("newest", "passes"),
    [
        pytest.param({"passed": True}, True, id="a-pass-at-the-run-s-thresholds"),
        pytest.param({"passed": False}, False, id="a-later-failing-report"),
        pytest.param({"passed": True, "other": True}, False, id="other-thresholds"),
        pytest.param(
            {"passed": True, "named_failed": ["archies"]}, False, id="a-named-case-failing"
        ),
        pytest.param(None, False, id="no-report"),
    ],
)
def test_the_gate_is_checked_at_every_run(
    reports: Path, newest: dict[str, Any] | None, passes: bool
) -> None:
    """D16, D1: the linker writes only while the newest report passes, at the thresholds this
    run uses, with no named case failing; otherwise it records only."""
    thresholds = current()
    if newest is not None:
        report(
            reports,
            "2026-12-02",
            passed=newest["passed"],
            thresholds=_other(thresholds) if newest.get("other") else thresholds,
            named_failed=newest.get("named_failed", ()),
        )

    assert harness_passed(thresholds) is passes


def test_the_run_compares_its_own_thresholds(reports: Path) -> None:
    """The run's thresholds are the ones it was handed: a report at others is no pass for it."""
    thresholds = current()
    report(reports, "2026-12-01", passed=True, thresholds=thresholds)

    assert harness_passed(thresholds) is True
    assert harness_passed(_other(thresholds)) is False


@pytest.mark.parametrize(
    ("older", "newer", "passes"),
    [
        pytest.param(True, False, False, id="an-older-pass-doesn't-count"),
        pytest.param(False, True, True, id="a-newer-pass-does"),
    ],
)
def test_the_newest_report_decides(reports: Path, older: bool, newer: bool, passes: bool) -> None:
    """Newest by the date in its name: a tuning run that fails after a pass closes the gate."""
    report(reports, "2026-11-30", passed=older)
    report(reports, "2026-12-02", passed=newer)

    assert harness_passed(current()) is passes


def test_no_report_is_no_pass(reports: Path) -> None:
    assert harness_passed(current()) is False


def test_named_cases_that_never_ran_are_no_pass(reports: Path) -> None:
    """A run on a folder holding none of the named cases (``--fixtures`` narrowed to the
    sample) opens nothing."""
    report(reports, "2026-12-01", passed=True)
    path = reports / "2026-12-01.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["named"] = {"passed": 0, "failed": []}
    path.write_text(json.dumps(doc), encoding="utf-8")

    assert harness_passed(current()) is False


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "{}",
        '{"gate": {}}',
        '{"gate": {"passed": "yes"}}',
        '{"gate": {"passed": true}, "named": {"failed": []}}',  # no thresholds recorded
    ],
)
def test_an_unreadable_newest_report_is_no_pass(reports: Path, text: str) -> None:
    """The cautious reading: a report the gate can't read is no pass."""
    report(reports, "2026-11-30", passed=True)
    (reports / "2026-12-01.json").write_text(text, encoding="utf-8")

    assert harness_passed(current()) is False


def test_the_retired_key_has_no_save_rule(reports: Path) -> None:
    """D1, AUD-R117: the ``artist_linker`` key has no save rule any more, so the generic save
    stores what it is given, even ``linker`` with the gate failing. That is harmless: nothing
    reads the key (tests/integration/test_linker_always_on_pg.py), and the gate is the report's
    alone."""
    report(reports, "2026-12-01", passed=False)
    settings = FakeUserSettingRepository()

    saved = save_setting(settings, "artist_linker", "linker")

    assert (saved.key, saved.value) == ("artist_linker", "linker")
    assert harness_passed(current()) is False


@pytest.fixture(scope="module")
def harness() -> ModuleType:
    scripts = str(ROOT / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    return importlib.import_module("link_harness")


def test_the_harness_report_records_the_thresholds_it_ran_at(
    harness: ModuleType, tmp_path: Path
) -> None:
    """D16: what the gate compares with the run's thresholds."""
    thresholds = LinkingThresholds(
        title_lead=2, common_acts=4, shortlist=10, near_miss=0.85, name_max_len=30
    )
    (tmp_path / "fixtures").mkdir()

    written = harness.run(tmp_path / "fixtures", tmp_path / "out", thresholds, date(2026, 12, 1))

    assert written["thresholds"] == asdict(thresholds)
