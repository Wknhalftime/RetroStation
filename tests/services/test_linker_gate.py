"""The linker's setting and its gate (artist model phase 4.2 PR 2, SPEC S5, E4; D5, D11, D16;
design C12, C16; AUD-R043, AUD-R095, AUD-R096).

``artist_linker`` is a ``user_settings`` key (R-a, no DDL): ``dry_run`` or ``linker``. With no
row the linker only dry-runs (D5: the code default stays ``dry_run`` in 4.2; staging sets
``linker`` by its row once the gate passes).

**The gate** reads the newest harness report: the one ``poe link-harness`` writes to
``audit/link-harness/<date>.json``, newest by the date in its name. It passes only when that
report's own gate passed, the report was made at the current thresholds (``build_thresholds``;
the report records the thresholds it ran at), and no named case failed. No report, or an
unreadable one, is no pass. It's checked twice (D16, Lance, 2026-12-01: "As recommended"):

- **on save:** ``save_setting``, the one write path of every setting (``PUT
  /api/v1/settings/{key}`` included), refuses ``linker`` unless the gate passes (S5, E4), so the
  linker stays dry-run and the feature doesn't merge. ``dry_run`` is always allowed; any other
  value is refused. A value the rule refused is never stored;
- **at every run:** ``linker_mode`` reads ``linker`` only while the gate passes at the run's
  thresholds, so a later failing report, a threshold change (whose run D11 refuses until the
  fixtures are re-exported) or a broken named case turns the linker back to its dry run. A
  stored value it doesn't know reads ``dry_run``, the cautious one.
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
from backend.domain.enums import LinkerMode
from backend.domain.linking import ARTIST_LINKER_SETTING, LinkingThresholds
from backend.domain.system import InvalidSettingError, SettingsError
from backend.services import link_gate
from backend.services.linker_service import linker_mode
from backend.services.repository_factory import build_thresholds
from backend.services.setting_rules import save_setting
from tests.fakes.user_settings import FakeUserSettingRepository

ROOT = Path(__file__).resolve().parents[2]


def current() -> LinkingThresholds:
    """The thresholds the app runs at, as the task and the save both build them."""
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


def stored(settings: FakeUserSettingRepository) -> str | None:
    found = settings.get(ARTIST_LINKER_SETTING)
    return None if found is None else found.value


def test_the_setting_is_artist_linker_and_the_reports_are_the_harness_s() -> None:
    """R-a: a user_settings key. The gate reads the folder the harness writes to by default."""
    assert ARTIST_LINKER_SETTING == "artist_linker"
    assert link_gate.REPORTS == ROOT / "audit" / "link-harness"
    assert {m.value for m in LinkerMode} == {"dry_run", "linker"}


def test_the_default_stays_dry_run(reports: Path) -> None:
    """D5: with no row, the linker only dry-runs, even with a passing report; the old stage
    keeps linking (C16)."""
    report(reports, "2026-12-01", passed=True)

    assert linker_mode(FakeUserSettingRepository(), current()) is LinkerMode.DRY_RUN


@pytest.mark.parametrize(
    ("value", "mode"),
    [
        ("dry_run", LinkerMode.DRY_RUN),
        ("linker", LinkerMode.LINKER),
        ("LINKER", LinkerMode.DRY_RUN),
        ("", LinkerMode.DRY_RUN),
        ("yes", LinkerMode.DRY_RUN),
    ],
)
def test_the_mode_is_read_from_the_row_and_a_strange_value_reads_dry_run(
    reports: Path, value: str, mode: LinkerMode
) -> None:
    """With the gate passing, the row decides. A value the rule never let in (written before
    it, or by hand) reads dry_run; ``linker`` reads linker only while the gate passes (D16,
    the next case)."""
    report(reports, "2026-12-01", passed=True)
    settings = FakeUserSettingRepository({ARTIST_LINKER_SETTING: value})

    assert linker_mode(settings, current()) is mode


def _other(thresholds: LinkingThresholds) -> LinkingThresholds:
    return replace(thresholds, common_acts=thresholds.common_acts + 1)


@pytest.mark.parametrize(
    ("newest", "mode"),
    [
        pytest.param({"passed": True}, LinkerMode.LINKER, id="a-pass-at-the-run-s-thresholds"),
        pytest.param({"passed": False}, LinkerMode.DRY_RUN, id="a-later-failing-report"),
        pytest.param({"passed": True, "other": True}, LinkerMode.DRY_RUN, id="other-thresholds"),
        pytest.param(
            {"passed": True, "named_failed": ["archies"]},
            LinkerMode.DRY_RUN,
            id="a-named-case-failing",
        ),
        pytest.param(None, LinkerMode.DRY_RUN, id="no-report"),
    ],
)
def test_the_gate_is_checked_at_every_run(
    reports: Path, newest: dict[str, Any] | None, mode: LinkerMode
) -> None:
    """D16: a stored ``linker`` runs the linker only while the newest report passes, at the
    thresholds this run uses, with no named case failing; otherwise the linker dry-runs."""
    thresholds = current()
    if newest is not None:
        report(
            reports,
            "2026-12-02",
            passed=newest["passed"],
            thresholds=_other(thresholds) if newest.get("other") else thresholds,
            named_failed=newest.get("named_failed", ()),
        )
    settings = FakeUserSettingRepository({ARTIST_LINKER_SETTING: "linker"})

    assert linker_mode(settings, thresholds) is mode


def test_the_run_compares_its_own_thresholds(reports: Path) -> None:
    """The run's thresholds are the ones it was handed: a report at others is no pass for it."""
    thresholds = current()
    report(reports, "2026-12-01", passed=True, thresholds=thresholds)
    settings = FakeUserSettingRepository({ARTIST_LINKER_SETTING: "linker"})

    assert linker_mode(settings, thresholds) is LinkerMode.LINKER
    assert linker_mode(settings, _other(thresholds)) is LinkerMode.DRY_RUN


def test_refuses_flip(reports: Path) -> None:
    """E4: the newest report fails the gate, so ``linker`` is refused with the settings error
    naming the setting, and the stored value doesn't change: the linker stays dry-run."""
    report(reports, "2026-12-01", passed=False)
    settings = FakeUserSettingRepository({ARTIST_LINKER_SETTING: "dry_run"})

    with pytest.raises(InvalidSettingError) as refused:
        save_setting(settings, ARTIST_LINKER_SETTING, "linker")

    assert isinstance(refused.value, SettingsError)
    assert ARTIST_LINKER_SETTING in str(refused.value)
    assert stored(settings) == "dry_run"


@pytest.mark.parametrize(
    ("other", "named_failed"),
    [pytest.param(True, (), id="other-thresholds"), pytest.param(False, ("kai",), id="named")],
)
def test_the_save_needs_the_same_gate(
    reports: Path, other: bool, named_failed: tuple[str, ...]
) -> None:
    """D16: a passing report made at other thresholds, or with a named case failing, opens
    nothing on save either."""
    thresholds = current()
    report(
        reports,
        "2026-12-01",
        passed=True,
        thresholds=_other(thresholds) if other else thresholds,
        named_failed=named_failed,
    )
    settings = FakeUserSettingRepository()

    with pytest.raises(InvalidSettingError):
        save_setting(settings, ARTIST_LINKER_SETTING, "linker")

    assert stored(settings) is None


def test_a_passing_report_lets_the_linker_on(reports: Path) -> None:
    report(reports, "2026-12-01", passed=True)
    settings = FakeUserSettingRepository()

    saved = save_setting(settings, ARTIST_LINKER_SETTING, "linker")

    assert (saved.key, saved.value) == (ARTIST_LINKER_SETTING, "linker")
    assert linker_mode(settings, current()) is LinkerMode.LINKER


@pytest.mark.parametrize(
    ("older", "newer", "allowed"),
    [
        pytest.param(True, False, False, id="an-older-pass-doesn't-count"),
        pytest.param(False, True, True, id="a-newer-pass-does"),
    ],
)
def test_the_newest_report_decides(reports: Path, older: bool, newer: bool, allowed: bool) -> None:
    """Newest by the date in its name: a tuning run that fails after a pass closes the gate."""
    report(reports, "2026-11-30", passed=older)
    report(reports, "2026-12-02", passed=newer)
    settings = FakeUserSettingRepository()

    if allowed:
        save_setting(settings, ARTIST_LINKER_SETTING, "linker")
    else:
        with pytest.raises(InvalidSettingError):
            save_setting(settings, ARTIST_LINKER_SETTING, "linker")

    assert stored(settings) == ("linker" if allowed else None)


def test_no_report_refuses_the_flip(reports: Path) -> None:
    settings = FakeUserSettingRepository()

    with pytest.raises(InvalidSettingError):
        save_setting(settings, ARTIST_LINKER_SETTING, "linker")

    assert stored(settings) is None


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
def test_an_unreadable_newest_report_refuses_the_flip(reports: Path, text: str) -> None:
    """The cautious reading: a report the gate can't read is no pass, on save and at a run."""
    report(reports, "2026-11-30", passed=True)
    (reports / "2026-12-01.json").write_text(text, encoding="utf-8")
    settings = FakeUserSettingRepository()

    with pytest.raises(InvalidSettingError):
        save_setting(settings, ARTIST_LINKER_SETTING, "linker")
    held = FakeUserSettingRepository({ARTIST_LINKER_SETTING: "linker"})
    assert linker_mode(held, current()) is LinkerMode.DRY_RUN


def test_dry_run_is_always_allowed(reports: Path) -> None:
    """Turning the linker back to dry-run needs no report."""
    settings = FakeUserSettingRepository({ARTIST_LINKER_SETTING: "linker"})

    save_setting(settings, ARTIST_LINKER_SETTING, "dry_run")

    assert stored(settings) == "dry_run"


@pytest.mark.parametrize("value", ["", "Linker", "on", "true", " linker"])
def test_any_other_value_is_refused(reports: Path, value: str) -> None:
    report(reports, "2026-12-01", passed=True)
    settings = FakeUserSettingRepository()

    with pytest.raises(InvalidSettingError) as refused:
        save_setting(settings, ARTIST_LINKER_SETTING, value)

    assert ARTIST_LINKER_SETTING in str(refused.value)
    assert stored(settings) is None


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
