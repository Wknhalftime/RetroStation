"""The linker's evidence port: the locked fake against PostgreSQL (artist model phase 4.2 PR 2,
SPEC S2; D13; design C8, C32, C43, C67, M33; R-k).

``PgLinkEvidenceRepository`` reads what the linker's local sources need, and commits nothing:

- **played titles:** the log name's lines with a title, grouped by normalized title, their plays
  summed from ``station_identity_plays``, the title as its most played line logged it; most
  played first, ties by normalized title;
- **a file's credit** is its performance's credits (3a), in order: an artist by its id, or an
  MBID no artist holds yet. A performer's key is ``mbid:`` and the MBID when it has one (its
  own, or its artist's), else ``artist:`` and the artist's id; its name is the artist's, else
  the credited name;
- **Merge (M33):** an artist merged into another reads as the root its chain of merges ends at,
  in credits, in exact names and in C8's count; the catalog leaves merged artists out;
- **exact names (C43):** an artist's own normalized name, or one of its ``artist_names``;
- **C8's count (R-k's one read, for the linker; D13, Lance, 2026-12-01):** distinct acts per
  title, by the performance credits' keys and through Merge, each performer of a present file's
  credit once, and each act a log name playing the title is actively linked to once. 4.1's fill
  keeps its own SQL;
- **a title the log cut short** is asked as a prefix and matches every present library title it
  starts, by ``starts_with()``, so ``%``, ``_`` and a backslash are only themselves;
- a manual link is an active link of origin manual.

A missing file holds nothing, and neither do a placeholder (``SPECIAL_PURPOSE_MBIDS``) or an
unnamed stub (its name is its MBID): neither is in the catalog nor named. The shared cases use
only what the locked fake's builders express; the ``pg``-only cases are below them.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any, Protocol
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb

from backend.db.repositories.link_evidence import PgLinkEvidenceRepository
from backend.domain.linking import Credit, Performer, TitleActs
from backend.repositories.link_evidence import LinkEvidenceRepository
from backend.services.normalization import normalize_artist
from tests.fakes.link_evidence import FakeLinkEvidenceRepository

type Conn = psycopg.Connection[DictRow]

VARIOUS_ARTISTS = "89ad4ac3-39f7-470e-963a-56509c546377"

pytestmark = pytest.mark.integration


def _mbid() -> str:
    return str(uuid4())


class _World(Protocol):
    repo: LinkEvidenceRepository

    def artist(
        self,
        name: str,
        *,
        mbid: str | None = None,
        also: Sequence[str] = (),
        merged_into: Performer | None = None,
    ) -> Performer: ...

    def file(self, title: str, *performers: Performer) -> None: ...

    def name(self) -> UUID: ...

    def play(self, name_id: UUID, title: str, plays: int, original: str | None = None) -> None: ...

    def link_active(self, name_id: UUID, performer: Performer) -> None: ...

    def link_manual(self, name_id: UUID) -> None: ...


class _FakeWorld:
    def __init__(self) -> None:
        self.repo = FakeLinkEvidenceRepository()
        self._fake = self.repo

    def artist(
        self,
        name: str,
        *,
        mbid: str | None = None,
        also: Sequence[str] = (),
        merged_into: Performer | None = None,
    ) -> Performer:
        key = f"mbid:{mbid}" if mbid else f"artist:artist-{uuid4()}"
        survivor = None if merged_into is None else merged_into.key
        return self._fake.add_artist(key, name, also=also, merged_into=survivor)

    def file(self, title: str, *performers: Performer) -> None:
        self._fake.add_file(title, *performers)

    def name(self) -> UUID:
        return uuid4()

    def play(self, name_id: UUID, title: str, plays: int, original: str | None = None) -> None:
        self._fake.play(name_id, title, plays, original=original)

    def link_active(self, name_id: UUID, performer: Performer) -> None:
        self._fake.link_active(name_id, performer)

    def link_manual(self, name_id: UUID) -> None:
        self._fake.link_manual(name_id)


class _PgWorld:
    """The same world in the tables the adapter reads, by plain SQL."""

    def __init__(self, conn: Conn) -> None:
        self.conn = conn
        self.repo = PgLinkEvidenceRepository(conn)
        self._ids: dict[str, str] = {}  # performer key -> artists.id
        station = conn.execute(
            "INSERT INTO stations (call_letters, format_name) VALUES ('KLNK', 'AOR') RETURNING id"
        ).fetchone()
        assert station is not None
        self._station = station["id"]

    def artist(
        self,
        name: str,
        *,
        mbid: str | None = None,
        also: Sequence[str] = (),
        merged_into: Performer | None = None,
    ) -> Performer:
        artist_id = f"artist-{uuid4()}"
        self.conn.execute(
            """INSERT INTO artists (id, name, sort_name, normalized_name, mbid)
               VALUES (%s, %s, %s, %s, %s)""",
            (artist_id, name, name, normalize_artist(name), mbid),
        )
        for spelling in also:
            self.conn.execute(
                """INSERT INTO artist_names (artist_id, name, normalized_name, source)
                   VALUES (%s, %s, %s, 'tag')""",
                (artist_id, spelling, normalize_artist(spelling)),
            )
        if merged_into is not None:
            self.merge(artist_id, self._ids[merged_into.key])
        key = f"mbid:{mbid}" if mbid else f"artist:{artist_id}"
        self._ids[key] = artist_id
        return Performer(key, name)

    def merge(self, artist_id: str, primary_id: str) -> None:
        self.conn.execute(
            "INSERT INTO artist_merges (artist_id, primary_id) VALUES (%s, %s)",
            (artist_id, primary_id),
        )

    def file(
        self,
        title: str,
        *performers: Performer,
        present: bool = True,
        by_mbid: Sequence[tuple[str, str]] = (),
    ) -> None:
        """A file of the normalized *title* on its own work, its performance credited to
        *performers* (artists, by id) and then to *by_mbid* (MBID and credited name, D1)."""
        work_id = f"work-{uuid4()}"
        self.conn.execute("INSERT INTO works (id, title) VALUES (%s, %s)", (work_id, title))
        row = self.conn.execute(
            """INSERT INTO performances (work_id, version_type, length_ms)
               VALUES (%s, 'original', 200000) RETURNING id""",
            (work_id,),
        ).fetchone()
        assert row is not None
        performance_id = row["id"]
        position = 0
        for performer in performers:
            self.conn.execute(
                """INSERT INTO performance_credits
                       (performance_id, position, artist_id, mbid, credited_name, role)
                   SELECT %s, %s, a.id, a.mbid, a.name, 'main' FROM artists a WHERE a.id = %s""",
                (performance_id, position, self._ids[performer.key]),
            )
            position += 1
        for mbid, credited in by_mbid:
            self.conn.execute(
                """INSERT INTO performance_credits
                       (performance_id, position, mbid, credited_name, role)
                   VALUES (%s, %s, %s, %s, 'main')""",
                (performance_id, position, mbid, credited),
            )
            position += 1
        self.conn.execute(
            """INSERT INTO library_files
                   (file_path, file_status, missing_since, work_id, performance_id, track_title,
                    normalized_title, format, duration_ms)
               VALUES (%s, %s, %s, %s, %s, %s, %s, 'flac', 200000)""",
            (
                f"D:/music/{uuid4()}.flac",
                "present" if present else "missing",
                None if present else "2026-11-01T00:00:00Z",
                work_id,
                performance_id,
                title,
                title,
            ),
        )

    def name(self) -> UUID:
        row = self.conn.execute(
            """INSERT INTO broadcast_artists (original_name, normalized_name)
               VALUES (%s, %s) RETURNING id""",
            ("NAME", f"name {uuid4().hex}"),
        ).fetchone()
        assert row is not None
        return UUID(str(row["id"]))

    def play(self, name_id: UUID, title: str, plays: int, original: str | None = None) -> None:
        row = self.conn.execute(
            """INSERT INTO track_identities
                   (broadcast_artist_id, original_title, normalized_title, normalized_signature)
               VALUES (%s, %s, %s, %s) RETURNING id""",
            (name_id, original or title, title, uuid4().hex),
        ).fetchone()
        assert row is not None
        if plays:
            self.conn.execute(
                """INSERT INTO station_identity_plays (station_id, identity_id, play_count)
                   VALUES (%s, %s, %s)""",
                (self._station, row["id"], plays),
            )

    def link(self, name_id: UUID, artist_id: str, *, state: str, origin: str) -> None:
        self.conn.execute(
            """INSERT INTO log_name_links
                   (broadcast_artist_id, artist_id, mbid, state, origin, strength, evidence)
               SELECT %s, a.id, a.mbid, %s, %s, 100, %s FROM artists a WHERE a.id = %s""",
            (name_id, state, origin, Jsonb({"version": 0}), artist_id),
        )

    def link_active(self, name_id: UUID, performer: Performer) -> None:
        self.link(name_id, self._ids[performer.key], state="active", origin="automatic")

    def link_manual(self, name_id: UUID) -> None:
        held = self.artist("Somebody Else", mbid=_mbid())
        self.link(name_id, self._ids[held.key], state="active", origin="manual")

    def artist_id(self, performer: Performer) -> str:
        return self._ids[performer.key]


@pytest.fixture(params=["fake", "pg"])
def world(request: pytest.FixtureRequest) -> Iterator[Any]:
    if request.param == "fake":
        yield _FakeWorld()
        return
    migrated_db = request.getfixturevalue("migrated_db")
    with psycopg.connect(migrated_db, row_factory=dict_row) as conn:
        yield _PgWorld(conn)
        conn.rollback()


@pytest.fixture
def pg(migrated_db: str) -> Iterator[_PgWorld]:
    with psycopg.connect(migrated_db, row_factory=dict_row) as conn:
        yield _PgWorld(conn)
        conn.rollback()


def keys(credits: Sequence[Credit]) -> set[tuple[str, ...]]:
    return {tuple(p.key for p in c.performers) for c in credits}


# --- the shared cases: what the locked fake's builders express -----------------------------------


def test_played_titles_most_played_first(world: _World) -> None:
    name_id = world.name()
    world.play(name_id, "free bird", 10, original="Free Bird")
    world.play(name_id, "sweet home alabama", 30, original="Sweet Home Alabama")
    world.play(name_id, "simple man", 10, original="Simple Man")

    played = world.repo.played_titles(name_id)

    assert [(p.normalized_title, p.title, p.plays) for p in played] == [
        ("sweet home alabama", "Sweet Home Alabama", 30),
        ("free bird", "Free Bird", 10),
        ("simple man", "Simple Man", 10),
    ]


def test_played_titles_are_the_name_s_own(world: _World) -> None:
    name_id, other = world.name(), world.name()
    world.play(other, "free bird", 10)

    assert world.repo.played_titles(name_id) == []


def test_library_credits_are_the_distinct_credits_of_files_holding_a_title(world: _World) -> None:
    """C67: per title asked; a credit held by two files is one; a title nobody holds is
    absent."""
    skynyrd = world.artist("Lynyrd Skynyrd", mbid=_mbid())
    guest = world.artist("Guest Singer")
    world.file("free bird", skynyrd)
    world.file("free bird", skynyrd)
    world.file("free bird", skynyrd, guest)

    found = world.repo.library_credits(["free bird", "simple man"])

    assert set(found) == {"free bird"}
    assert keys(found["free bird"]) == {(skynyrd.key,), (skynyrd.key, guest.key)}
    assert {p.name for c in found["free bird"] for p in c.performers} == {
        "Lynyrd Skynyrd",
        "Guest Singer",
    }


def test_a_merged_artist_s_file_is_credited_to_its_survivor(world: _World) -> None:
    """M33."""
    keep = world.artist("Prince", mbid=_mbid())
    gone = world.artist("Prince", mbid=_mbid(), merged_into=keep)
    world.file("purple rain", gone)

    found = world.repo.library_credits(["purple rain"])

    assert keys(found["purple rain"]) == {(keep.key,)}


def test_a_cut_title_matches_every_title_it_starts(world: _World) -> None:
    """C67: the log's "..." title, asked as a prefix, keyed by the prefix."""
    gaye = world.artist("Marvin Gaye", mbid=_mbid())
    peas = world.artist("Black Eyed Peas", mbid=_mbid())
    world.file("lets get it on", gaye)
    world.file("lets get it started", peas)
    world.file("get it on", gaye)

    found = world.repo.library_credits([], prefixes=["lets get it"])

    assert set(found) == {"lets get it"}
    assert keys(found["lets get it"]) == {(gaye.key,), (peas.key,)}


def test_an_exact_name_is_an_artist_s_own_name_or_one_of_its_names(world: _World) -> None:
    """C43, M33: through artist_names, and through Merge to the survivor, once."""
    mellencamp = world.artist("John Mellencamp", mbid=_mbid(), also=("John Cougar",))
    keep = world.artist("Prince", mbid=_mbid())
    world.artist("Prince", mbid=_mbid(), merged_into=keep)

    assert world.repo.performers_named("john cougar") == [mellencamp]
    assert world.repo.performers_named("john mellencamp") == [mellencamp]
    assert world.repo.performers_named("prince") == [keep]
    assert world.repo.performers_named("nobody") == []


def test_the_catalog_leaves_merged_artists_out(world: _World) -> None:
    keep = world.artist("Prince", mbid=_mbid())
    world.artist("Prince", mbid=_mbid(), merged_into=keep)
    local = world.artist("Local Band")

    assert {p.key for p in world.repo.catalog()} == {keep.key, local.key}


def test_title_acts_counts_distinct_acts(world: _World) -> None:
    """C8: Run-D.M.C. feat. Aerosmith adds nothing to Aerosmith, and neither does a log name
    linked to Aerosmith; one act's title names it; a title nobody holds counts 0."""
    aerosmith = world.artist("Aerosmith", mbid=_mbid())
    rundmc = world.artist("Run-D.M.C.", mbid=_mbid())
    world.file("walk this way", aerosmith)
    world.file("walk this way", rundmc, aerosmith)
    world.file("dream on", aerosmith)
    linked = world.name()
    world.play(linked, "walk this way", 3)
    world.link_active(linked, aerosmith)

    acts = world.repo.title_acts(["walk this way", "dream on", "nobody's song"])

    assert acts["walk this way"] == TitleActs(count=2, sole=None)
    assert acts["dream on"] == TitleActs(count=1, sole=aerosmith.key)
    assert acts["nobody's song"] == TitleActs(count=0, sole=None)


def test_a_log_name_s_link_counts_as_an_act(world: _World) -> None:
    """C8: a title no file holds is held by the acts the log names playing it are linked to;
    two spellings linked to one act count once, and a merged artist is its survivor."""
    keep = world.artist("Prince", mbid=_mbid())
    gone = world.artist("Prince", mbid=_mbid(), merged_into=keep)
    for performer in (keep, gone):
        spelling = world.name()
        world.play(spelling, "sometimes it snows in april", 2)
        world.link_active(spelling, performer)

    acts = world.repo.title_acts(["sometimes it snows in april"])

    assert acts["sometimes it snows in april"] == TitleActs(count=1, sole=keep.key)


def test_title_acts_of_a_cut_title(world: _World) -> None:
    gaye = world.artist("Marvin Gaye", mbid=_mbid())
    peas = world.artist("Black Eyed Peas", mbid=_mbid())
    world.file("lets get it on", gaye)
    world.file("lets get it started", peas)

    acts = world.repo.title_acts([], prefixes=["lets get it"])

    assert acts["lets get it"] == TitleActs(count=2, sole=None)


def test_holds_manual_link(world: _World) -> None:
    manual, plain = world.name(), world.name()
    world.link_manual(manual)

    assert (world.repo.holds_manual_link(manual), world.repo.holds_manual_link(plain)) == (
        True,
        False,
    )


# --- PostgreSQL only: shapes the locked fake can't build ----------------------------------------


def test_a_missing_file_holds_nothing(pg: _PgWorld) -> None:
    skynyrd = pg.artist("Lynyrd Skynyrd", mbid=_mbid())
    pg.file("free bird", skynyrd, present=False)

    assert pg.repo.library_credits(["free bird"]) == {}
    assert pg.repo.title_acts(["free bird"])["free bird"] == TitleActs(count=0, sole=None)


def test_a_credit_no_artist_holds_is_its_mbid_and_credited_name(pg: _PgWorld) -> None:
    """3a's D1: an MBID no artist holds yet is credited by MBID."""
    mbid = _mbid()
    pg.file("hello", by_mbid=[(mbid, "Kai")])

    [credit] = pg.repo.library_credits(["hello"])["hello"]

    assert credit.performers == (Performer(f"mbid:{mbid}", "Kai"),)
    assert pg.repo.title_acts(["hello"])["hello"] == TitleActs(count=1, sole=f"mbid:{mbid}")


def test_an_mbid_credit_held_by_an_artist_is_that_artist_s(pg: _PgWorld) -> None:
    """A credit by MBID that an artist now holds reads as that artist: one act, one key."""
    mbid = _mbid()
    kai = pg.artist("Kai", mbid=mbid)
    pg.file("hello", by_mbid=[(mbid, "KAI")])
    pg.file("hello", kai)

    [credit] = pg.repo.library_credits(["hello"])["hello"]
    assert credit.performers == (kai,)
    assert pg.repo.title_acts(["hello"])["hello"] == TitleActs(count=1, sole=kai.key)


def test_a_chain_of_merges_ends_at_its_root(pg: _PgWorld) -> None:
    """M33, E4 of 2a: a merge into an artist that is itself merged reads as the chain's root."""
    root = pg.artist("Prince", mbid=_mbid())
    middle = pg.artist("Prince", mbid=_mbid(), merged_into=root)
    first = pg.artist("Prince", mbid=_mbid(), merged_into=middle)
    pg.file("purple rain", first)

    assert keys(pg.repo.library_credits(["purple rain"])["purple rain"]) == {(root.key,)}
    assert pg.repo.performers_named("prince") == [root]
    assert pg.repo.title_acts(["purple rain"])["purple rain"] == TitleActs(1, root.key)


@pytest.mark.parametrize(
    ("prefix", "held", "not_held"),
    [
        ("100% pure", "100% pure love", "1000 pure love"),
        ("a_b", "a_b song", "axb song"),
        ("ac\\dc", "ac\\dc live", "acxdc live"),
    ],
)
def test_a_cut_title_is_matched_literally(
    pg: _PgWorld, prefix: str, held: str, not_held: str
) -> None:
    """``starts_with()``: LIKE's wildcards and its escape are only themselves."""
    act = pg.artist("Act", mbid=_mbid())
    other = pg.artist("Other", mbid=_mbid())
    pg.file(held, act)
    pg.file(not_held, other)

    assert keys(pg.repo.library_credits([], prefixes=[prefix])[prefix]) == {(act.key,)}


def test_placeholders_and_unnamed_stubs_are_neither_named_nor_in_the_catalog(pg: _PgWorld) -> None:
    """C7: a special-purpose artist is no performer; an unnamed stub (its name its MBID) has
    no name to match until enrichment names it."""
    pg.artist("Various Artists", mbid=VARIOUS_ARTISTS)
    stub_mbid = _mbid()
    pg.conn.execute(
        "INSERT INTO artists (id, name, sort_name, mbid) VALUES (%s, %s, %s, %s)",
        (f"artist-{uuid4()}", stub_mbid, stub_mbid, stub_mbid),
    )
    band = pg.artist("Band", mbid=_mbid())

    assert pg.repo.performers_named("various artists") == []
    assert {p.key for p in pg.repo.catalog()} == {band.key}


def test_only_an_active_link_counts_as_an_act(pg: _PgWorld) -> None:
    """C8: a suggested or rejected link is no act."""
    act = pg.artist("Act", mbid=_mbid())
    for state in ("suggested", "rejected"):
        name_id = pg.name()
        pg.play(name_id, "song", 1)
        pg.link(name_id, pg.artist_id(act), state=state, origin="automatic")

    assert pg.repo.title_acts(["song"])["song"] == TitleActs(count=0, sole=None)


def test_a_title_s_lines_are_summed_and_named_by_the_most_played(pg: _PgWorld) -> None:
    name_id = pg.name()
    pg.play(name_id, "free bird", 4, original="Free Bird (Live)")
    pg.play(name_id, "free bird", 9, original="Free Bird")
    pg.play(name_id, "", 50, original="")

    assert [(p.normalized_title, p.title, p.plays) for p in pg.repo.played_titles(name_id)] == [
        ("free bird", "Free Bird", 13)
    ]


def test_an_inactive_manual_link_is_no_manual_link(pg: _PgWorld) -> None:
    """C18: Unmatch rejects every link, the manual one too; the name then holds none."""
    name_id = pg.name()
    act = pg.artist("Act", mbid=_mbid())
    pg.link(name_id, pg.artist_id(act), state="rejected", origin="manual")

    assert pg.repo.holds_manual_link(name_id) is False
