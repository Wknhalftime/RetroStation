"""In-memory LinkCheckRepository (artist model phase 4.2 PR 2, SPEC S7; D3, D6; design C23).

``link_check_sample`` holds the sample's automatic links (each with its log name, target and
evidence, and whether it was drawn at random or is a link to an artist 2a's sweep made), and
the round of Link check that first showed it. ``link_check_labels`` holds each row's labels: at
most one by Claude (right or wrong, sure or unsure, and what it rests on, D6) and one by Lance;
a second label by the same labeller replaces the first. ``sweep_made`` is D3's recompute: the
keys of the artists 2a's sweep made, which the fake is given.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import replace
from uuid import UUID, uuid4

from backend.domain.enums import LabelledBy
from backend.domain.link_check import Label, SampleLink, SampleRow
from backend.repositories.link_check import LinkCheckRepository


class FakeLinkCheckRepository(LinkCheckRepository):
    def __init__(self, sweep_made: Collection[str] = ()) -> None:
        self._rows: dict[UUID, SampleRow] = {}
        self._sweep_made = frozenset(sweep_made)

    def add_sample(self, links: Sequence[SampleLink]) -> list[UUID]:
        ids: list[UUID] = []
        for link in links:
            row = SampleRow(id=uuid4(), link=link, shown_round=None, claude=None, lance=None)
            self._rows[row.id] = row
            ids.append(row.id)
        return ids

    def rows(self) -> list[SampleRow]:
        return list(self._rows.values())

    def add_label(self, sample_id: UUID, label: Label) -> None:
        row = self._rows[sample_id]
        if label.labelled_by is LabelledBy.CLAUDE:
            self._rows[sample_id] = replace(row, claude=label)
        else:
            self._rows[sample_id] = replace(row, lance=label)

    def show(self, sample_ids: Collection[UUID], shown_round: int) -> None:
        for sample_id in sample_ids:
            row = self._rows[sample_id]
            if row.shown_round is None:
                self._rows[sample_id] = replace(row, shown_round=shown_round)

    def sweep_made(self) -> frozenset[str]:
        return self._sweep_made
