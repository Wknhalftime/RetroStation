"""The link-change port's fake against its PostgreSQL adapter (artist model phase 5 PR 2, SPEC S5,
E4; AUD-R128).

``LinkChangeRepository`` reads what ``plan_link_change`` needs and holds the log name for the
action; it writes nothing (the cascade port's ``reopen_lines`` and ``delete_matches_of_lines``
do). Each case runs on the fake (``tests/fakes/link_changes.py``) and on PostgreSQL.

- ``lines_of``: every line of the name and no other, with its status, its plays, whether the match
  it plays is to a same-name file, and who that file's own performance credits. The match is the
  one ``play_file_resolution`` plays: to a file, the highest score first, then the oldest. An
  artist is its catalog id: the credit's own, else that of the artist holding the credit's MBID,
  else ``mbid:<the MBID>``. Another performance of the same work never counts.
- ``primaries``: each merged artist among those asked and the root of its group; no other.
- ``lock_name``: whether the log name exists.

On PostgreSQL ``lock_name`` holds the name's row, and ``lines_of(..., lock=True)`` its lines, until
the transaction ends (E4, AUD-R018).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.rows import dict_row

from backend.db.repositories.link_changes import PgLinkChangeRepository
from backend.domain.broadcast import (
    BroadcastArtist,
    BroadcastPlayEvent,
    BroadcastPlaylist,
    BroadcastStation,
    BroadcastTrackIdentity,
)
from backend.domain.catalog import Artist, ArtistMerge, MergeArtist
from backend.domain.enums import EnrichmentStatus, MatchStatus, MatchTier, TargetType
from backend.domain.library import AudioMetadata, LibraryFile
from backend.domain.link_change import LinkChangeLine
from backend.domain.matching import Match
from backend.repositories.broadcast_artists import BroadcastArtistRepository
from backend.repositories.broadcast_track_identities import BroadcastTrackIdentityRepository
from backend.repositories.library_files import LibraryFileRepository
from backend.repositories.link_changes import LinkChangeRepository
from backend.repositories.matches import MatchRepository
from backend.services.normalization import normalize_artist
from backend.services.repository_factory import RepositoryFactory
from tests.fakes.artist_cascade import FakeArtistCascadeRepository
from tests.fakes.artist_merges import FakeArtistMergeRepository
from tests.fakes.artists import FakeArtistRepository
from tests.fakes.broadcast_artists import FakeBroadcastArtistRepository
from tests.fakes.broadcast_play_events import FakeBroadcastPlayEventRepository
from tests.fakes.broadcast_track_identities import FakeBroadcastTrackIdentityRepository
from tests.fakes.library_files import FakeLibraryFileRepository
from tests.fakes.link_changes import FakeFileCredits, FakeLinkChangeRepository
from tests.fakes.matches import FakeMatchRepository
from tests.integration import credit_picks_seed as seed

_EPOCH = datetime(2026, 10, 1, tzinfo=UTC)
AUTO = MatchStatus.AUTO_MATCHED


@dataclass(frozen=True)
class Ports:
    changes: LinkChangeRepository
    names: BroadcastArtistRepository
    songs: BroadcastTrackIdentityRepository
    matches: MatchRepository
    files: LibraryFileRepository
    play: Callable[[UUID, int], None]
    artist: Callable[[str | None], str]
    """A catalog artist holding that MBID; its id."""
    credit: Callable[[UUID, list[str], list[str]], None]
    """Give the file a performance of its own, credited to artists by id, then by MBID alone. On
    PostgreSQL its work has a second performance too, with no file, credited to NOBODY_HERE."""
    merge: Callable[[str, str], None]


NOBODY_HERE = "0e000000-0000-4000-8000-00000000000f"


def _fake_ports() -> Ports:
    names = FakeBroadcastArtistRepository()
    songs = FakeBroadcastTrackIdentityRepository()
    matches = FakeMatchRepository()
    files = FakeLibraryFileRepository()
    plays = FakeBroadcastPlayEventRepository()
    catalog = FakeArtistRepository()
    credits = FakeFileCredits()
    merges = FakeArtistMergeRepository()
    playlist = uuid4()

    def play(song_id: UUID, times: int) -> None:
        for n in range(times):
            plays.create(
                BroadcastPlayEvent(
                    id=uuid4(),
                    identity_id=song_id,
                    playlist_id=playlist,
                    played_at=_EPOCH + timedelta(minutes=n),
                )
            )

    def artist(mbid: str | None) -> str:
        artist_id = f"artist-{uuid4()}"
        catalog.upsert(Artist(id=artist_id, name="Someone", sort_name="Someone", mbid=mbid))
        merges.artists[artist_id] = MergeArtist(artist_id, "Someone", mbid)
        return artist_id

    def credit(file_id: UUID, artist_ids: list[str], mbids: list[str]) -> None:
        for artist_id in artist_ids:
            credits.credit(file_id, artist_id=artist_id)
        for mbid in mbids:
            credits.credit(file_id, mbid=mbid)

    return Ports(
        changes=FakeLinkChangeRepository(
            names=names,
            cascade=FakeArtistCascadeRepository(
                names=names, songs=songs, matches=matches, files=files, plays=plays
            ),
            catalog=catalog,
            credits=credits,
            merges=merges,
        ),
        names=names,
        songs=songs,
        matches=matches,
        files=files,
        play=play,
        artist=artist,
        credit=credit,
        merge=lambda a, b: merges.add_merge(ArtistMerge(artist_id=a, primary_id=b)),
    )


def _pg_ports(conn: psycopg.Connection[Any]) -> Ports:
    factory = RepositoryFactory(conn)
    station = factory.broadcast_stations.create(BroadcastStation(id=uuid4(), call_letters="KLNK"))
    playlists = [
        factory.broadcast_playlists.create(
            BroadcastPlaylist(
                id=uuid4(), name=f"{n}.csv", content_hash=uuid4().hex, station_id=station.id
            )
        ).id
        for n in range(2)
    ]

    def play(song_id: UUID, times: int) -> None:
        for n in range(times):
            factory.broadcast_events.create(
                BroadcastPlayEvent(
                    id=uuid4(),
                    identity_id=song_id,
                    playlist_id=playlists[n % 2],  # plays on two playlists all count
                    played_at=_EPOCH + timedelta(minutes=n),
                )
            )

    def artist(mbid: str | None) -> str:
        artist_id = f"artist-{uuid4()}"
        conn.execute(
            "INSERT INTO artists (id, name, sort_name, mbid) VALUES (%s, 'Someone', 'Someone', %s)",
            (artist_id, mbid),
        )
        return artist_id

    def credit(file_id: UUID, artist_ids: list[str], mbids: list[str]) -> None:
        work_id = seed.work(conn, "Song")
        conn.execute("UPDATE library_files SET work_id = %s WHERE id = %s", (work_id, file_id))
        seed.performance(conn, work_id, [], by_mbid=[NOBODY_HERE])
        seed.performance(conn, work_id, [file_id], credit=artist_ids, by_mbid=mbids)

    return Ports(
        changes=PgLinkChangeRepository(conn),
        names=factory.broadcast_artists,
        songs=factory.broadcast_identities,
        matches=factory.matches,
        files=factory.library_files,
        play=play,
        artist=artist,
        credit=credit,
        merge=lambda a, b: seed.merge(conn, a, b),
    )


@pytest.fixture(params=["fake", pytest.param("pg", marks=pytest.mark.integration)])
def ports(request: pytest.FixtureRequest) -> Iterator[Ports]:
    if request.param == "fake":
        yield _fake_ports()
        return
    migrated_db: str = request.getfixturevalue("migrated_db")
    with psycopg.connect(migrated_db, row_factory=dict_row) as conn:
        yield _pg_ports(conn)
        conn.rollback()


# --- seeds ----------------------------------------------------------------------------------------


def _name(ports: Ports, spelling: str = "Two Acts") -> UUID:
    return ports.names.upsert(
        BroadcastArtist(
            id=uuid4(), original_name=spelling, normalized_name=normalize_artist(spelling)
        )
    ).id


def _line(ports: Ports, name_id: UUID, status: MatchStatus = AUTO, *, plays: int = 0) -> UUID:
    song = ports.songs.upsert(
        BroadcastTrackIdentity(
            id=uuid4(),
            broadcast_artist_id=name_id,
            original_title="Song",
            normalized_title="song",
            normalized_signature=uuid4().hex,
        )
    )
    if status != MatchStatus.PENDING:
        ports.songs.update_match_status(song.id, status, None, None, None)
    ports.play(song.id, plays)
    return song.id


def _file(
    ports: Ports,
    spelling: str = "Elsewhere",
    *,
    credit: list[str] | None = None,
    by_mbid: list[str] | None = None,
) -> UUID:
    file_id = ports.files.upsert(
        LibraryFile(
            id=uuid4(),
            file_path=f"/music/{uuid4().hex}.flac",
            format="flac",
            enrichment_status=EnrichmentStatus.PENDING,
            audio=AudioMetadata(
                track_title="Song",
                artist_name=spelling,
                normalized_artist_name=normalize_artist(spelling),
            ),
        )
    ).id
    if credit is not None or by_mbid is not None:
        ports.credit(file_id, credit or [], by_mbid or [])
    return file_id


def _match(
    ports: Ports,
    line_id: UUID,
    file_id: UUID | None,
    score: float = 0.9,
    created_at: datetime = _EPOCH,
) -> None:
    ports.matches.create(
        Match(
            id=uuid4(),
            confidence_score=score,
            match_tier=MatchTier.LOCAL_FILE_FUZZY,
            identity_id=line_id,
            library_file_id=file_id,
            target_type=TargetType.LIBRARY_FILE,
            created_at=created_at,
        )
    )


def _lines(ports: Ports, name_id: UUID, *, lock: bool = False) -> dict[UUID, LinkChangeLine]:
    return {line.identity_id: line for line in ports.changes.lines_of(name_id, lock=lock)}


# --- lines_of -------------------------------------------------------------------------------------


def test_lines_of_reads_every_line_of_the_name_and_no_other(ports: Ports) -> None:
    name = _name(ports)
    lines = {status: _line(ports, name, status, plays=n) for n, status in enumerate(MatchStatus)}
    _line(ports, _name(ports, "Another Act"), plays=5)

    read = _lines(ports, name)

    assert {i: (line.status, line.plays) for i, line in read.items()} == {
        line: (status, n) for n, (status, line) in enumerate(lines.items())
    }
    assert {line.credited for line in read.values()} == {frozenset()}


def test_a_name_with_no_lines_and_an_unknown_name_read_empty(ports: Ports) -> None:
    assert ports.changes.lines_of(_name(ports)) == []
    assert ports.changes.lines_of(uuid4()) == []


def test_a_credit_is_read_by_id_then_by_the_artist_holding_its_mbid_then_by_its_mbid(
    ports: Ports,
) -> None:
    name = _name(ports)
    by_id = ports.artist("0e000000-0000-4000-8000-000000000001")
    holder = ports.artist("0e000000-0000-4000-8000-000000000002")
    unheld = "0e000000-0000-4000-8000-000000000003"
    line = _line(ports, name)
    _match(
        ports,
        line,
        _file(ports, credit=[by_id], by_mbid=["0e000000-0000-4000-8000-000000000002", unheld]),
    )

    assert _lines(ports, name)[line].credited == {by_id, holder, f"mbid:{unheld}"}


def test_only_the_files_own_performance_counts(ports: Ports) -> None:
    """A file with no performance credits nobody, whatever its tags or its work's others."""
    name = _name(ports)
    act = ports.artist(None)
    credited, plain = _line(ports, name), _line(ports, name)
    _match(ports, credited, _file(ports, credit=[act]))
    _match(ports, plain, _file(ports))

    read = _lines(ports, name)

    assert read[credited].credited == {act}
    assert read[plain].credited == frozenset()


def test_the_file_and_the_credit_are_those_of_the_match_the_line_plays(ports: Ports) -> None:
    name = _name(ports, "TWO ACTS")
    act = ports.artist(None)
    lines = {
        key: _line(ports, name)
        for key in ("best_is_credited", "best_is_same_name", "tie_oldest_wins", "no_file")
    }
    _match(ports, lines["best_is_credited"], _file(ports, credit=[act]), score=0.95)
    _match(ports, lines["best_is_credited"], _file(ports, "Two Acts"), score=0.80)
    _match(ports, lines["best_is_same_name"], _file(ports, credit=[act]), score=0.80)
    _match(ports, lines["best_is_same_name"], _file(ports, "Two Acts"), score=0.95)
    later = _EPOCH + timedelta(hours=1)
    _match(ports, lines["tie_oldest_wins"], _file(ports, "Two Acts"), created_at=later)
    _match(ports, lines["tie_oldest_wins"], _file(ports, credit=[act]), created_at=_EPOCH)
    _match(ports, lines["no_file"], None)

    read = _lines(ports, name)

    assert {k: (read[i].same_name, read[i].credited) for k, i in lines.items()} == {
        "best_is_credited": (False, {act}),
        "best_is_same_name": (True, frozenset()),
        "tie_oldest_wins": (False, {act}),
        "no_file": (False, frozenset()),
    }


# --- primaries and the name -----------------------------------------------------------------------


def test_primaries_gives_each_merged_artist_its_root(ports: Ports) -> None:
    root, middle, leaf, alone = (ports.artist(None) for _ in range(4))
    ports.merge(leaf, middle)
    ports.merge(middle, root)

    asked = [root, middle, leaf, alone, "mbid:0e000000-0000-4000-8000-000000000003"]

    assert ports.changes.primaries(asked) == {middle: root, leaf: root}
    assert ports.changes.primaries([leaf]) == {leaf: root}
    assert ports.changes.primaries([]) == {}


def test_lock_name_says_whether_the_name_exists(ports: Ports) -> None:
    assert ports.changes.lock_name(_name(ports)) is True
    assert ports.changes.lock_name(uuid4()) is False


# --- the locks (PostgreSQL) -----------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.parametrize("lock", ["name", "lines"])
def test_each_lock_holds_its_rows_until_the_transaction_ends(migrated_db: str, lock: str) -> None:
    """The name's lock keeps a second action out (E4); the lines' lock, a matcher's write."""
    with (
        psycopg.connect(migrated_db, row_factory=dict_row) as action,
        # The timeout is the connection's own, so a rollback never clears it.
        psycopg.connect(
            migrated_db, row_factory=dict_row, options="-c lock_timeout=200ms"
        ) as other,
    ):
        ports = _pg_ports(action)
        name = _name(ports)
        line = _line(ports, name, MatchStatus.PENDING)
        action.commit()
        table, row_id = (
            ("broadcast_artists", name) if lock == "name" else ("track_identities", line)
        )
        write = f"UPDATE {table} SET match_status = 'auto_matched' WHERE id = %s"

        if lock == "name":
            assert ports.changes.lock_name(name)
        else:
            assert set(_lines(ports, name, lock=True)) == {line}
        with pytest.raises(psycopg.errors.LockNotAvailable):
            other.execute(write, (row_id,))
        other.rollback()
        action.rollback()

        # A plain read, as the preview's, holds nothing.
        _lines(ports, name)
        other.execute(write, (row_id,))
        other.rollback()
        action.rollback()
