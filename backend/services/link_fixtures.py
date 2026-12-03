"""The link harness's frozen fixtures (artist model phase 4.2 PR 1, SPEC S6, E5; D3; design C7,
C12, C51; AUD-R095). PR 2's export writes them; ``scripts/link_harness.py`` reads them.

One JSON file per log name, holding its ``decide()`` input and what the harness counts it by:

- ``name``, ``plays`` and ``placeholder`` (C7: a placeholder's plays are left out of coverage);
- ``sample``: null, ``"random"`` (the gate's sample) or ``"sweep_made"`` (a link to an artist
  2a's sweep made, judged beside the 200, D3);
- ``labels``: performer key to ``"right"`` or ``"wrong"``, for the sample's automatic links;
- ``evidence``: the ``NameEvidence`` fields, candidates and MusicBrainz votes as plain JSON;
- ``expected`` (a named case only, C51): its decisions, each ``kind`` and ``performer``;
- ``gathered`` (an exported one, PR 2's D11): the ``LinkingThresholds`` it was gathered at. The
  harness refuses to run it at any others; a fixture with none (a named case, or one written by
  hand) runs at any.

A fixture is checked on load: a missing or mistyped field raises ``LinkFixtureError`` naming
the file and the field. ``fixture_doc`` writes the format back (PR 2's export).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any

from backend.domain.enums import LinkKind
from backend.domain.linking import (
    Candidate,
    Credit,
    LibraryTitle,
    LinkingThresholds,
    NameEvidence,
    NameFit,
    Performer,
    TitleVotes,
)

SAMPLES = frozenset({"random", "sweep_made"})
LABELS = frozenset({"right", "wrong"})


class LinkFixtureError(ValueError):
    """A fixture the harness can't read: its message names the file and the field."""


@dataclass(frozen=True)
class LinkFixture:
    path: Path
    name: str
    plays: int
    placeholder: bool
    sample: str | None
    labels: Mapping[str, str]
    evidence: NameEvidence
    expected: frozenset[tuple[LinkKind, str | None]] | None  # a named case's decisions (C51)
    # the thresholds an export gathered it at, field by field (D11)
    gathered: Mapping[str, int | float] | None = None


@dataclass(frozen=True)
class _Field:
    """Where a value sits: its file and its dotted field name, for the error."""

    path: Path
    name: str

    def at(self, key: str | int) -> _Field:
        if isinstance(key, int):
            return _Field(self.path, f"{self.name}[{key}]")
        return _Field(self.path, f"{self.name}.{key}" if self.name else key)

    def error(self, problem: str) -> LinkFixtureError:
        return LinkFixtureError(f"{self.path.name}: field '{self.name}' {problem}")


def _get[T](raw: object, key: str, kind: type[T], where: _Field) -> T:
    """raw[key], checked to be a *kind*."""
    field = where.at(key)
    if not isinstance(raw, dict) or key not in raw:
        raise field.error("is missing")
    return _checked(raw[key], kind, field)


def _checked[T](value: object, kind: type[T], field: _Field) -> T:
    if isinstance(value, bool) and kind is not bool or not isinstance(value, kind):
        raise field.error(f"should be {kind.__name__}")
    return value


def _optional_str(raw: object, key: str, where: _Field) -> str | None:
    field = where.at(key)
    if not isinstance(raw, dict) or key not in raw:
        raise field.error("is missing")
    value = raw[key]
    return None if value is None else _checked(value, str, field)


def _items[T](raw: object, key: str, kind: type[T], where: _Field) -> tuple[T, ...]:
    return tuple(_checked(v, kind, field) for v, field in _each(raw, key, where))


def load_fixtures(folder: Path) -> list[LinkFixture]:
    """Every fixture in *folder* and every folder under it, by path."""
    return [load_fixture(path) for path in sorted(folder.rglob("*.json"))]


def load_fixture(path: Path) -> LinkFixture:
    where = _Field(path, "")
    try:
        raw: object = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise LinkFixtureError(f"{path.name}: not JSON ({exc})") from exc
    name = _get(raw, "name", str, where)
    sample = _optional_str(raw, "sample", where)
    if sample is not None and sample not in SAMPLES:
        raise where.at("sample").error(f"should be one of {sorted(SAMPLES)}")
    return LinkFixture(
        path=path,
        name=name,
        plays=_get(raw, "plays", int, where),
        placeholder=_get(raw, "placeholder", bool, where),
        sample=sample,
        labels=_labels(raw, where),
        evidence=_evidence(_get(raw, "evidence", dict, where), name, where.at("evidence")),
        expected=_expected(raw, where),
        gathered=_gathered(raw, where),
    )


def _gathered(raw: object, where: _Field) -> Mapping[str, int | float] | None:
    """The recorded thresholds, field by field, as ``asdict`` gives them. Kept as a mapping:
    only ``build_thresholds`` constructs ``LinkingThresholds`` (S3)."""
    if not isinstance(raw, dict) or raw.get("gathered") is None:
        return None
    record = _get(raw, "gathered", dict, where)
    values: dict[str, int | float] = {}
    for item in fields(LinkingThresholds):
        kind: type[int] | type[float] = float if item.name == "near_miss" else int
        found = record.get(item.name)
        if isinstance(found, int) and not isinstance(found, bool) and kind is float:
            found = float(found)
        values[item.name] = _checked(found, kind, where.at("gathered").at(item.name))
    return values


def _labels(raw: object, where: _Field) -> dict[str, str]:
    labels = _get(raw, "labels", dict, where)
    for key, label in labels.items():
        if not isinstance(key, str) or label not in LABELS:
            raise where.at("labels").at(str(key)).error(f"should be one of {sorted(LABELS)}")
    return dict(labels)


def _expected(raw: object, where: _Field) -> frozenset[tuple[LinkKind, str | None]] | None:
    if not isinstance(raw, dict) or "expected" not in raw:
        return None
    decisions = _get(raw, "expected", list, where)
    found: set[tuple[LinkKind, str | None]] = set()
    for i, item in enumerate(decisions):
        field = where.at("expected").at(i)
        kind = _get(item, "kind", str, field)
        if kind not in set(LinkKind):
            raise field.at("kind").error(f"should be one of {sorted(LinkKind)}")
        found.add((LinkKind(kind), _optional_str(item, "performer", field)))
    return frozenset(found)


def _evidence(raw: object, name: str, where: _Field) -> NameEvidence:
    return NameEvidence(
        name=name,
        words=_items(raw, "words", str, where),
        candidates=tuple(_candidate(c, field) for c, field in _each(raw, "candidates", where)),
        musicbrainz=tuple(_votes(v, field) for v, field in _each(raw, "musicbrainz", where)),
        manual=_get(raw, "manual", bool, where),
        waiting=_get(raw, "waiting", bool, where),
    )


def _each(raw: object, key: str, where: _Field) -> list[tuple[object, _Field]]:
    """The items of the list raw[key], each with its field."""
    items = _get(raw, key, list, where)
    return [(item, where.at(key).at(i)) for i, item in enumerate(items)]


def _credit(raw: object, where: _Field) -> Credit:
    return Credit(
        tuple(
            Performer(_get(p, "key", str, field), _get(p, "name", str, field))
            for p, field in _each(raw, "performers", where)
        )
    )


def _candidate(raw: object, where: _Field) -> Candidate:
    fit = _get(raw, "fit", dict, where)
    at_fit = where.at("fit")
    library = tuple(
        LibraryTitle(_get(t, "title", str, field), _get(t, "acts", int, field))
        for t, field in _each(raw, "library_titles", where)
    )
    return Candidate(
        credit=_credit(raw, where),
        fit=NameFit(
            explained=frozenset(_items(fit, "explained", int, at_fit)),
            exact=_get(fit, "exact", bool, at_fit),
            fuzzy=_get(fit, "fuzzy", bool, at_fit),
            leftovers=_items(fit, "leftovers", str, at_fit),
            bystanders=frozenset(_items(fit, "bystanders", str, at_fit)),
        ),
        library_titles=library,
    )


def _votes(raw: object, where: _Field) -> TitleVotes:
    return TitleVotes(
        title=_get(raw, "title", str, where),
        acts=_get(raw, "acts", int, where),
        holder=_optional_str(raw, "holder", where),
        hits=tuple(
            (_credit(h, field), _get(h, "hits", int, field))
            for h, field in _each(raw, "hits", where)
        ),
    )


# --- writing (PR 2's export) ----------------------------------------------------------------------


def _credit_json(credit: Credit) -> dict[str, Any]:
    return {"performers": [{"key": p.key, "name": p.name} for p in credit.performers]}


def evidence_json(evidence: NameEvidence) -> dict[str, Any]:
    """*evidence* in the fixture's format; ``load_fixture`` reads it back equal."""
    return {
        "words": list(evidence.words),
        "manual": evidence.manual,
        "waiting": evidence.waiting,
        "candidates": [
            {
                **_credit_json(c.credit),
                "fit": {
                    "explained": sorted(c.fit.explained),
                    "exact": c.fit.exact,
                    "fuzzy": c.fit.fuzzy,
                    "leftovers": list(c.fit.leftovers),
                    "bystanders": sorted(c.fit.bystanders),
                },
                "library_titles": [{"title": t.title, "acts": t.acts} for t in c.library_titles],
            }
            for c in evidence.candidates
        ],
        "musicbrainz": [
            {
                "title": v.title,
                "acts": v.acts,
                "holder": v.holder,
                "hits": [{**_credit_json(credit), "hits": n} for credit, n in v.hits],
            }
            for v in evidence.musicbrainz
        ],
    }


@dataclass(frozen=True)
class FixtureRecord:
    """What an exported fixture holds besides its evidence."""

    name_id: str
    name: str
    plays: int
    placeholder: bool
    sample: str | None
    labels: Mapping[str, str]


def fixture_doc(
    record: FixtureRecord, evidence: NameEvidence, gathered: LinkingThresholds
) -> dict[str, Any]:
    """One exported fixture: *record*, *evidence* and the thresholds it was gathered at (D11)."""
    return {
        "id": record.name_id,
        "name": record.name,
        "plays": record.plays,
        "placeholder": record.placeholder,
        "sample": record.sample,
        "labels": dict(record.labels),
        "gathered": asdict(gathered),
        "evidence": evidence_json(evidence),
    }
