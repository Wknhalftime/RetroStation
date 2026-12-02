"""Link check's sample and its labels (artist model phase 4.2 PR 2, SPEC S7; D3, D6; design
C23; migration 0059).

``link_check_sample`` holds the sample's automatic links and the round of Link check that first
showed each one; ``link_check_labels`` holds each row's labels, at most one by Claude and one by
Lance (a second by the same labeller replaces the first). ``sweep_made`` is D3's recompute: the
performer keys of the artists 2a's sweep made.
"""

from abc import ABC, abstractmethod
from collections.abc import Collection, Sequence
from uuid import UUID

from backend.domain.link_check import Label, SampleLink, SampleRow


class LinkCheckRepository(ABC):
    @abstractmethod
    def add_sample(self, links: Sequence[SampleLink]) -> list[UUID]:
        """Add *links* to the sample; their ids, in order."""
        ...

    @abstractmethod
    def rows(self) -> list[SampleRow]:
        """Every row of the sample, with its labels."""
        ...

    @abstractmethod
    def add_label(self, sample_id: UUID, label: Label) -> None:
        """Store *label*, replacing the row's earlier one by the same labeller."""
        ...

    @abstractmethod
    def show(self, sample_ids: Collection[UUID], shown_round: int) -> None:
        """Put the rows not yet shown on the page of *shown_round*."""
        ...

    @abstractmethod
    def sweep_made(self) -> frozenset[str]:
        """D3: the ``mbid:`` keys of the artists whose MBID only present files holding several
        real MBIDs carry."""
        ...
