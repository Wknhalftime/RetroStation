"""Characterisation snapshot for AUD-015 / AUD-040 (gate 1).

Locks the persisted state, returned work_ids and MB client call sequence
for ``match_identities_for_playlist``. Written before its loose-parameter
signature was grouped into frozen repos/threshold dataclasses (PR #96, the
PLR0913 findings AUD-015 / AUD-040).

Every captured value must stay byte-identical: all fixture ids are fixed
(``_uid``), never ``uuid4()``, so re-running this file never perturbs the
snapshot on its own.

Phase 4.3 PR 1 retired two scenarios this file held: the old artist stage's
(``match_artists_for_playlist`` over the retired engines, S8; the stage is
the linker, characterised by its harness), and song matching's Tier 0
mapping rule (S6). Every other line of the snapshot stays as it was.

Scenario coverage (per the audit plan):
  match_identities_for_playlist - Tier 1 Step A (local MBID lookup)
    auto-match / ambiguous-gap / low-confidence, Tier 1 Step B (MB
    recording search), Tier 1 Step C (name fallback for a local-only
    canonical target), Tier 2 fuzzy fallback for an unresolved artist,
    MISSING_MATCH_RECORD, NO_LOCAL_FILES, and an orphaned identity.
"""

from __future__ import annotations

from uuid import UUID

from syrupy.assertion import SnapshotAssertion

from backend.domain.broadcast import BroadcastArtist, BroadcastTrackIdentity
from backend.domain.catalog import Artist
from backend.domain.enums import CatalogSource, MatchStatus
from backend.domain.library import AudioMetadata, LibraryFile
from backend.services.identity_matching_service import (
    IdentityMatchingRepos,
    match_identities_for_playlist,
)
from backend.services.normalization import (
    compute_normalized_signature,
    normalize_artist,
    normalize_title,
)
from backend.services.title_scoring import broadcast_title_variants
from tests.fakes.artists import FakeArtistRepository
from tests.fakes.broadcast_artists import FakeBroadcastArtistRepository
from tests.fakes.broadcast_track_identities import FakeBroadcastTrackIdentityRepository
from tests.fakes.library_files import FakeLibraryFileRepository
from tests.fakes.log_name_links import FakeLogNameLinkRepository
from tests.fakes.matches import FakeMatchRepository
from tests.fakes.mb_client import FakeMbClient
from tests.matching_seed import seed_link


def _uid(n: int) -> UUID:
    """Deterministic UUID so fixture ids (and thus the snapshot) never drift."""
    return UUID(int=n)


def _lib_file(
    file_id: UUID,
    path: str,
    *,
    artist_mbid: str | None = None,
    recording_mbid: str | None = None,
    track_title: str | None = None,
    artist_name: str = "Metallica",
    normalized_artist_name: str = "metallica",
    work_id: str | None = None,
    recording_id: str | None = None,
) -> LibraryFile:
    normalized_title = normalize_title(track_title) if track_title else None
    return LibraryFile(
        id=file_id,
        file_path=path,
        format="flac",
        recording_id=recording_id,
        work_id=work_id,
        audio=AudioMetadata(
            artist_mbid=artist_mbid,
            recording_mbid=recording_mbid,
            track_title=track_title,
            normalized_title=normalized_title,
            artist_name=artist_name,
            normalized_artist_name=normalized_artist_name,
        ),
    )


def _identity(
    identity_id: UUID,
    artist_id: UUID,
    title: str,
    artist_normalized_name: str,
) -> BroadcastTrackIdentity:
    norm_title = normalize_title(title)
    norm_sig = compute_normalized_signature(artist_normalized_name, norm_title)
    return BroadcastTrackIdentity(
        id=identity_id,
        broadcast_artist_id=artist_id,
        original_title=title,
        normalized_title=norm_title,
        normalized_signature=norm_sig,
    )


# ---------------------------------------------------------------------------
# match_identities_for_playlist
# ---------------------------------------------------------------------------


def test_match_identities_for_playlist_full_scenario_snapshot(
    snapshot: SnapshotAssertion,
) -> None:
    playlist_id = _uid(2000)

    broadcast_artist_repo = FakeBroadcastArtistRepository()
    identity_repo = FakeBroadcastTrackIdentityRepository()
    match_repo = FakeMatchRepository()
    lib_repo = FakeLibraryFileRepository()
    catalog_repo = FakeArtistRepository()
    links = FakeLogNameLinkRepository()

    def _register_artist(
        idx: int, name: str, status: MatchStatus = MatchStatus.AUTO_MATCHED
    ) -> BroadcastArtist:
        artist = BroadcastArtist(
            id=_uid(idx),
            original_name=name,
            normalized_name=normalize_artist(name),
            match_status=status,
        )
        broadcast_artist_repo.upsert(artist)
        return artist

    def _resolve(artist: BroadcastArtist, target_id: str) -> None:
        seed_link(links, catalog_repo, artist.id, target_id)

    # -- Tier 1 Step A: auto-match --------------------------------------------
    step_a_auto_artist = _register_artist(2, "Step A Auto Band")
    _resolve(step_a_auto_artist, "mbid-step-a-auto")
    step_a_auto_file = _lib_file(
        _uid(12),
        "/music/step_a_auto/master.flac",
        artist_mbid="mbid-step-a-auto",
        track_title="Master Of Puppets",
        artist_name=step_a_auto_artist.original_name,
        normalized_artist_name=step_a_auto_artist.normalized_name,
        work_id="work-master-of-puppets",
    )
    lib_repo.upsert(step_a_auto_file)
    step_a_auto_identity = _identity(
        _uid(22), step_a_auto_artist.id, "Master Of Puppets", step_a_auto_artist.normalized_name
    )
    identity_repo.upsert(step_a_auto_identity)
    identity_repo.register_playlist_identity(playlist_id, step_a_auto_identity.id)

    # -- Tier 1 Step A: ambiguous gap (two close local candidates) -----------
    step_a_ambiguous_artist = _register_artist(3, "Step A Ambiguous Band")
    _resolve(step_a_ambiguous_artist, "mbid-step-a-ambiguous")
    ambig_file_a = _lib_file(
        _uid(13),
        "/music/step_a_ambiguous/a.flac",
        artist_mbid="mbid-step-a-ambiguous",
        track_title="The Sandman Enters",
        artist_name=step_a_ambiguous_artist.original_name,
        normalized_artist_name=step_a_ambiguous_artist.normalized_name,
    )
    ambig_file_b = _lib_file(
        _uid(14),
        "/music/step_a_ambiguous/b.flac",
        artist_mbid="mbid-step-a-ambiguous",
        track_title="Enter Sandman Deluxe",
        artist_name=step_a_ambiguous_artist.original_name,
        normalized_artist_name=step_a_ambiguous_artist.normalized_name,
    )
    lib_repo.upsert(ambig_file_a)
    lib_repo.upsert(ambig_file_b)
    step_a_ambiguous_identity = _identity(
        _uid(23),
        step_a_ambiguous_artist.id,
        "Enter Sandman",
        step_a_ambiguous_artist.normalized_name,
    )
    identity_repo.upsert(step_a_ambiguous_identity)
    identity_repo.register_playlist_identity(playlist_id, step_a_ambiguous_identity.id)

    # -- Tier 1 Step A: low confidence (single weak local candidate) ---------
    step_a_lowconf_artist = _register_artist(4, "Step A Lowconf Band")
    _resolve(step_a_lowconf_artist, "mbid-step-a-lowconf")
    lowconf_file = _lib_file(
        _uid(15),
        "/music/step_a_lowconf/x.flac",
        artist_mbid="mbid-step-a-lowconf",
        track_title="Sandman Anthem Live Version",
        artist_name=step_a_lowconf_artist.original_name,
        normalized_artist_name=step_a_lowconf_artist.normalized_name,
    )
    lib_repo.upsert(lowconf_file)
    step_a_lowconf_identity = _identity(
        _uid(24), step_a_lowconf_artist.id, "Enter Sandman", step_a_lowconf_artist.normalized_name
    )
    identity_repo.upsert(step_a_lowconf_identity)
    identity_repo.register_playlist_identity(playlist_id, step_a_lowconf_identity.id)

    # -- Tier 1 Step B: MB recording search ------------------------------------
    step_b_artist = _register_artist(5, "Step B Band")
    _resolve(step_b_artist, "mbid-step-b")
    step_b_identity = _identity(_uid(25), step_b_artist.id, "One", step_b_artist.normalized_name)
    identity_repo.upsert(step_b_identity)
    identity_repo.register_playlist_identity(playlist_id, step_b_identity.id)
    step_b_search_title = broadcast_title_variants(step_b_identity.original_title)[0]
    step_b_file = _lib_file(
        _uid(16),
        "/music/step_b/one.flac",
        recording_mbid="rec-step-b",
        track_title="One",
        artist_name=step_b_artist.original_name,
        normalized_artist_name=step_b_artist.normalized_name,
    )
    lib_repo.upsert(step_b_file)
    mb_client = FakeMbClient(
        recording_searches={
            ("mbid-step-b", step_b_search_title): [{"id": "rec-step-b"}],
        }
    )

    # -- Tier 1 Step C: name fallback (local-only canonical target) ----------
    step_c_artist = _register_artist(6, "Step C Band")
    step_c_local_catalog_id = "local-catalog-step-c"
    catalog_repo.upsert(
        Artist(
            id=step_c_local_catalog_id,
            name=step_c_artist.original_name,
            sort_name=step_c_artist.original_name,
            mbid=None,
            origin=CatalogSource.LOCAL,
            normalized_name=step_c_artist.normalized_name,
            needs_enhancement=False,
        )
    )
    _resolve(step_c_artist, step_c_local_catalog_id)
    step_c_file = _lib_file(
        _uid(17),
        "/music/step_c/song.flac",
        track_title="Step C Song",
        artist_name=step_c_artist.original_name,
        normalized_artist_name=step_c_artist.normalized_name,
    )
    lib_repo.upsert(step_c_file)
    step_c_identity = _identity(
        _uid(26), step_c_artist.id, "Step C Song", step_c_artist.normalized_name
    )
    identity_repo.upsert(step_c_identity)
    identity_repo.register_playlist_identity(playlist_id, step_c_identity.id)

    # -- Tier 2: fuzzy fallback for an unresolved artist ----------------------
    tier2_artist = _register_artist(7, "Tier2 Band", status=MatchStatus.PENDING)
    tier2_file = _lib_file(
        _uid(18),
        "/music/tier2/x.flac",
        track_title="Sandman Anthem Live Version",
        artist_name=tier2_artist.original_name,
        normalized_artist_name=tier2_artist.normalized_name,
    )
    lib_repo.upsert(tier2_file)
    tier2_identity = _identity(
        _uid(27), tier2_artist.id, "Enter Sandman", tier2_artist.normalized_name
    )
    identity_repo.upsert(tier2_identity)
    identity_repo.register_playlist_identity(playlist_id, tier2_identity.id)

    # -- NO_LOCAL_FILES: resolved artist, nothing anywhere matches -----------
    no_candidates_artist = _register_artist(8, "Ghost Band")
    _resolve(no_candidates_artist, "mbid-no-candidates")
    no_candidates_identity = _identity(
        _uid(28), no_candidates_artist.id, "Nonexistent Song", no_candidates_artist.normalized_name
    )
    identity_repo.upsert(no_candidates_identity)
    identity_repo.register_playlist_identity(playlist_id, no_candidates_identity.id)

    # -- MISSING_MATCH_RECORD: resolved status but no match row --------------
    missing_record_artist = _register_artist(9, "Missing Record Band")
    missing_record_identity = _identity(
        _uid(29),
        missing_record_artist.id,
        "Some Song",
        missing_record_artist.normalized_name,
    )
    identity_repo.upsert(missing_record_identity)
    identity_repo.register_playlist_identity(playlist_id, missing_record_identity.id)

    # -- Orphaned identity: no BroadcastArtist row at all ---------------------
    orphaned_identity = _identity(_uid(30), _uid(9999), "Orphan Song", "orphan band")
    identity_repo.upsert(orphaned_identity)
    identity_repo.register_playlist_identity(playlist_id, orphaned_identity.id)

    work_ids = match_identities_for_playlist(
        playlist_id=playlist_id,
        repos=IdentityMatchingRepos(
            track_identity_repo=identity_repo,
            broadcast_artist_repo=broadcast_artist_repo,
            match_repo=match_repo,
            library_file_repo=lib_repo,
            catalog_repo=catalog_repo,
            link_repo=links,
        ),
        mb_client=mb_client,
    )

    def _line_work(library_file_id: UUID | None) -> str | None:
        """A line's work is its file's work: a match stores none since 3b PR 5b (S7)."""
        line_file = lib_repo.get_by_id(library_file_id) if library_file_id else None
        return line_file.work_id if line_file is not None else None

    def _identity_state(identity_id: UUID) -> dict[str, object]:
        stored = identity_repo.get_by_id(identity_id)
        assert stored is not None
        persisted = match_repo.get_by_identity(identity_id)
        return {
            "match_status": stored.match_status.value,
            "match_tier": stored.match_tier.value if stored.match_tier else None,
            "reason_code": stored.reason_code.value if stored.reason_code else None,
            "reason_detail": stored.reason_detail,
            "match": (
                {
                    "library_file_id": str(persisted.library_file_id),
                    "confidence_score": persisted.confidence_score,
                    "match_tier": persisted.match_tier.value,
                    "work_id": _line_work(persisted.library_file_id),
                }
                if persisted is not None
                else None
            ),
        }

    result = {
        "work_ids": sorted(work_ids),
        "step_a_auto_identity": _identity_state(step_a_auto_identity.id),
        "step_a_ambiguous_identity": _identity_state(step_a_ambiguous_identity.id),
        "step_a_lowconf_identity": _identity_state(step_a_lowconf_identity.id),
        "step_b_identity": _identity_state(step_b_identity.id),
        "step_c_identity": _identity_state(step_c_identity.id),
        "tier2_identity": _identity_state(tier2_identity.id),
        "no_candidates_identity": _identity_state(no_candidates_identity.id),
        "missing_record_identity": _identity_state(missing_record_identity.id),
        "orphaned_identity": _identity_state(orphaned_identity.id),
        "mb_client_calls": sorted(mb_client.calls),
    }

    assert result == snapshot
