"""Link check: Lance's one page over the labelled sample (artist model phase 4.2 PR 2, SPEC S7;
D3, D6, D7, D8; design C23, M17; AUD-R043, AUD-R095).

The sample (``link_check_sample``) holds the automatic links a linker dry run drew: at random,
by names, until it holds 200, plus every automatic link to an artist 2a's sweep made (D3).
Claude labels each one right or wrong, sure or unsure, from a source the linker doesn't read
(D6), into ``link_check_labels``. Once every row is labelled, the first round opens
(``open_first_round``, which Claude's label import calls): every unsure label, every link whose
target is a sweep-made artist (D3's recompute, whatever the row's source or label), and 10
random sure ones.

- ``GET /api/v1/link-check`` reads the page: its state (``empty`` with no sample, ``labelling``
  while Claude's labels are under way, ``open`` while a round waits for Done, ``finished``), the
  round, the sample's size and how many rows Claude has labelled, and the rows to judge, each
  with its log name, its target, Claude's label and what it rests on, and its evidence.
- ``POST /api/v1/link-check/done`` takes the round and the rows Lance marked wrong; he marks only
  those. Every other row on the page is Lance's "right". A wrong sure label is a sure label
  of Claude's that Lance's differs from. The first one adds 10 more sure rows, once; a second
  shows the rest of the sample, and its Done finishes. Two in one round go straight to the rest.
- Done again for a round that is no longer open changes nothing (idempotent); a row that isn't
  on the page is refused (422), and so is Done while no round is open (409).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from backend.db.repositories.link_check import PgLinkCheckRepository
from backend.domain.link_check import SampleRow
from backend.services.link_check_service import SURE_SHOWN, open_first_round

PAGE = "/api/v1/link-check"
DONE = "/api/v1/link-check/done"

type Conn = psycopg.Connection[dict[str, Any]]


def _first(rows: Sequence[SampleRow], n: int) -> list[SampleRow]:
    """A deterministic pick for the tests' first round: the first *n*, by id."""
    return sorted(rows, key=lambda r: str(r.id))[:n]


def _wrong_first(rows: Sequence[SampleRow], n: int) -> list[SampleRow]:
    """A pick that takes the rows Claude labelled wrong first."""
    return sorted(rows, key=lambda r: (r.claude is None or r.claude.label != "wrong", str(r.id)))[
        :n
    ]


class _Sample:
    def __init__(self, conn: Conn) -> None:
        self.conn = conn

    def link(
        self,
        *,
        source: str = "random",
        label: str | None = "right",
        sure: bool = True,
        basis: Sequence[str] = ("artist_entry",),
        mbid: str | None = None,
    ) -> UUID:
        """One sampled automatic link of a fresh log name to *mbid* (a fresh one unless
        given), with Claude's label (none for None)."""
        name = self.conn.execute(
            """INSERT INTO broadcast_artists (original_name, normalized_name, match_status)
               VALUES ('NAME', %s, 'needs_review') RETURNING id""",
            (f"name {uuid4().hex}",),
        ).fetchone()
        assert name is not None
        mbid = mbid or str(uuid4())
        row = self.conn.execute(
            """INSERT INTO link_check_sample
                   (broadcast_artist_id, log_name, decision, target_key, target_mbid,
                    target_name, evidence, source)
               VALUES (%s, 'NAME', 'link', %s, %s, 'Target', %s, %s) RETURNING id""",
            (
                name["id"],
                f"mbid:{mbid}",
                mbid,
                Jsonb({"version": 1, "tier": "evidence", "signals": ["anchor"]}),
                source,
            ),
        ).fetchone()
        assert row is not None
        sample_id = UUID(str(row["id"]))
        if label is not None:
            self.conn.execute(
                """INSERT INTO link_check_labels (sample_id, label, labelled_by, sure, basis)
                   VALUES (%s, %s, 'claude', %s, %s)""",
                (sample_id, label, sure, list(basis)),
            )
        return sample_id

    def links(self, n: int, **kwargs: Any) -> list[UUID]:
        return [self.link(**kwargs) for _ in range(n)]

    def swept(self) -> str:
        """An MBID 2a's sweep made an artist for, by D3's recompute: its one present file holds
        it beside another real MBID."""
        mbid, partner = str(uuid4()), str(uuid4())
        for held in (mbid, partner):
            self.conn.execute(
                "INSERT INTO artists (id, name, sort_name, mbid) VALUES (%s, %s, %s, %s)",
                (f"artist-{uuid4()}", held[:8], held[:8], held),
            )
        self.conn.execute(
            """INSERT INTO library_files (file_path, file_status, artist_mbids, format)
               VALUES (%s, 'present', %s, 'flac')""",
            (f"D:/music/{uuid4()}.flac", [mbid, partner]),
        )
        return mbid

    def open(self) -> None:
        open_first_round(PgLinkCheckRepository(self.conn), _first)
        self.conn.commit()

    def lances(self) -> dict[UUID, str]:
        rows = self.conn.execute(
            "SELECT sample_id, label FROM link_check_labels WHERE labelled_by = 'lance'"
        ).fetchall()
        return {UUID(str(r["sample_id"])): r["label"] for r in rows}


@pytest.fixture
def sample(db_conn: Conn) -> _Sample:
    return _Sample(db_conn)


def ids(page: dict[str, Any]) -> set[UUID]:
    return {UUID(row["id"]) for row in page["rows"]}


def done(client: TestClient, page: dict[str, Any], *wrong: UUID) -> dict[str, Any]:
    answer = client.post(DONE, json={"round": page["round"], "wrong": [str(w) for w in wrong]})
    assert answer.status_code == 200, answer.text
    result: dict[str, Any] = answer.json()
    return result


def test_an_empty_sample_shows_nothing(client: TestClient) -> None:
    page = client.get(PAGE).json()

    assert (page["state"], page["round"], page["sample"], page["rows"]) == ("empty", None, 0, [])


def test_a_sample_claude_is_still_labelling_shows_its_progress(
    client: TestClient, sample: _Sample
) -> None:
    sample.links(2)
    sample.link(label=None)
    sample.conn.commit()

    page = client.get(PAGE).json()

    assert (page["state"], page["sample"], page["labelled"], page["rows"]) == (
        "labelling",
        3,
        2,
        [],
    )


def test_the_page_shows_every_unsure_label_and_10_sure_ones(
    client: TestClient, sample: _Sample
) -> None:
    """C23: the first round is every unsure label and 10 random sure ones."""
    sure = set(sample.links(25))
    unsure = set(sample.links(4, sure=False))
    sample.open()

    page = client.get(PAGE).json()

    assert (page["state"], page["round"], page["sample"], page["labelled"]) == ("open", 1, 29, 29)
    assert ids(page) >= unsure
    assert len(ids(page) & sure) == SURE_SHOWN == 10
    assert len(page["rows"]) == 14


def test_sweep_made_targets_always_shown(client: TestClient, sample: _Sample) -> None:
    """S7, D3: a link to an artist 2a's sweep made is always on the page, beside the 10 sure
    ones, even when Claude's label for it is sure."""
    sample.links(15)
    swept = set(sample.links(2, source="sweep_made", sure=True))
    sample.open()

    page = client.get(PAGE).json()

    assert ids(page) >= swept
    assert len(page["rows"]) == 12
    assert {row["source"] for row in page["rows"] if UUID(row["id"]) in swept} == {"sweep_made"}


def test_a_drawn_link_to_a_sweep_made_artist_is_always_shown(
    client: TestClient, sample: _Sample
) -> None:
    """S7, D3: the target decides, by D3's recompute, not the row's source. A randomly drawn
    name's link to a sweep-made artist is on round 1's page beside the 10 sure ones, even with
    a sure label, and stays random."""
    sample.links(15)
    drawn = sample.link(mbid=sample.swept(), sure=True)
    sample.open()

    page = client.get(PAGE).json()

    assert drawn in ids(page)
    assert len(page["rows"]) == 11
    assert {row["source"] for row in page["rows"] if UUID(row["id"]) == drawn} == {"random"}


def test_fewer_than_10_sure_ones_are_all_shown(client: TestClient, sample: _Sample) -> None:
    every = set(sample.links(6)) | set(sample.links(1, sure=False))
    sample.open()

    assert ids(client.get(PAGE).json()) == every


def test_each_row_carries_its_name_target_label_and_evidence(
    client: TestClient, sample: _Sample
) -> None:
    sample_id = sample.link(sure=False, basis=("recordings", "file_tags"))
    sample.open()

    [row] = client.get(PAGE).json()["rows"]

    expected = {
        "id": str(sample_id),
        "name": "NAME",
        "target_name": "Target",
        "source": "random",
        "label": "right",
        "sure": False,
        "basis": ["recordings", "file_tags"],
        "evidence": {"version": 1, "tier": "evidence", "signals": ["anchor"]},
    }
    assert {key: row.get(key) for key in expected} == expected
    assert row["target_mbid"]


def test_done_records_lance_s_label_for_every_row_on_the_page(
    client: TestClient, sample: _Sample
) -> None:
    """C23: Lance marks only the wrong ones; every other row on the page is his "right". A wrong
    unsure label isn't a wrong sure one, so the check is finished."""
    sample.links(12)
    wrong = sample.link(sure=False)
    sample.open()
    page = client.get(PAGE).json()

    after = done(client, page, wrong)

    lances = sample.lances()
    assert set(lances) == ids(page)
    assert {sample_id for sample_id, label in lances.items() if label == "wrong"} == {wrong}
    assert (after["state"], after["rows"]) == ("finished", [])


def test_one_wrong_sure_label_adds_10_more_once(client: TestClient, sample: _Sample) -> None:
    """C23: Lance marks a sure label wrong, so 10 more sure ones join, once: their Done, with
    none wrong, finishes the check."""
    sample.links(30)
    sample.open()
    first = client.get(PAGE).json()
    marked = next(iter(ids(first)))

    second = done(client, first, marked)

    assert (second["state"], second["round"], len(second["rows"])) == ("open", 2, 10)
    assert not ids(second) & ids(first)
    assert done(client, second)["state"] == "finished"
    assert set(sample.lances()) == ids(first) | ids(second)


def test_a_second_wrong_sure_label_shows_the_rest_of_the_sample(
    client: TestClient, sample: _Sample
) -> None:
    """C23: a second wrong sure label means Claude's sure labels aren't trusted: every row not
    yet on a page is shown, and that round's Done finishes."""
    every = set(sample.links(30))
    sample.open()
    first = client.get(PAGE).json()
    second = done(client, first, next(iter(ids(first))))

    third = done(client, second, next(iter(ids(second))))

    assert (third["state"], third["round"]) == ("open", 3)
    assert ids(third) == every - ids(first) - ids(second)
    assert done(client, third)["state"] == "finished"
    assert set(sample.lances()) == every


def test_two_wrong_sure_labels_at_once_show_the_rest(client: TestClient, sample: _Sample) -> None:
    every = set(sample.links(30))
    sample.open()
    first = client.get(PAGE).json()

    after = done(client, first, *sorted(ids(first))[:2])

    assert (after["state"], after["round"]) == ("open", 3)
    assert ids(after) == every - ids(first)


def test_an_unmarked_wrong_sure_label_is_a_wrong_sure_label(
    client: TestClient, sample: _Sample
) -> None:
    """Claude was sure the link is wrong; Lance leaves it unmarked, so it's right: Claude's sure
    label was wrong, and 10 more sure ones join."""
    sample.links(30)
    claude_wrong = sample.link(label="wrong", sure=True)
    open_first_round(PgLinkCheckRepository(sample.conn), _wrong_first)
    sample.conn.commit()
    first = client.get(PAGE).json()
    assert claude_wrong in ids(first)

    after = done(client, first)

    assert (after["state"], after["round"]) == ("open", 2)


def test_a_claude_wrong_row_kept_wrong_is_agreement(client: TestClient, sample: _Sample) -> None:
    """D17: the page starts a row Claude labelled wrong ticked Wrong, so Done posts it among the
    wrong ones; Lance's label is then wrong, the same as Claude's, which is no wrong sure label,
    and the check is finished."""
    sample.links(30)
    claude_wrong = sample.link(label="wrong", sure=True)
    open_first_round(PgLinkCheckRepository(sample.conn), _wrong_first)
    sample.conn.commit()
    first = client.get(PAGE).json()
    assert {row["label"] for row in first["rows"] if UUID(row["id"]) == claude_wrong} == {"wrong"}

    after = done(client, first, claude_wrong)

    assert (after["state"], after["rows"]) == ("finished", [])
    assert sample.lances()[claude_wrong] == "wrong"


def test_done_is_idempotent(client: TestClient, sample: _Sample) -> None:
    """Done twice for the same round is one Done: the second changes nothing."""
    sample.links(12)
    wrong = sample.link(sure=False)
    sample.open()
    page = client.get(PAGE).json()

    once = done(client, page, wrong)
    labels = sample.lances()
    twice = done(client, page, wrong)

    assert twice == once
    assert sample.lances() == labels


def test_done_names_only_rows_on_the_page(client: TestClient, sample: _Sample) -> None:
    """A row of the sample that isn't on the page, or no row at all, is refused, and nothing
    is written."""
    every = set(sample.links(13))
    sample.open()
    off_page = sorted(every - ids(client.get(PAGE).json()), key=str)[0]

    for wrong in (off_page, uuid4()):
        answer = client.post(DONE, json={"round": 1, "wrong": [str(wrong)]})
        assert answer.status_code == 422

    assert sample.lances() == {}


def test_done_while_no_round_is_open_is_refused(client: TestClient, sample: _Sample) -> None:
    sample.link(label=None)
    sample.conn.commit()

    answer = client.post(DONE, json={"round": 1, "wrong": []})

    assert answer.status_code == 409
    assert sample.lances() == {}
