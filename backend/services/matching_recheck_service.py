"""The targeted re-check of undecided matching: its wave, its rewind, its fan-out set.

AUD-R022 D1/D2, spec 2026-10-05 §4.2, AUD-R029. Artists in needs_review or
auto_rejected go back to pending; songs in those two or manual_rejected do (a song the curator
rejected is re-checked without its rejected files), except a song held for review because its
name is rejected (needs_review / NAME_REJECTED), while its name is not auto_matched or
manual_matched (phase 4.3 R-1, AUD-R120: the hold is sticky). auto_matched and manual_matched
are never touched, nor is an artist the curator rejected.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from backend.domain.enums import RecheckScope
from backend.repositories.artist_linking import ArtistLinkingRepository
from backend.repositories.artist_wave import ArtistWaveRepository
from backend.repositories.broadcast_artists import BroadcastArtistRepository
from backend.repositories.broadcast_track_identities import BroadcastTrackIdentityRepository
from backend.repositories.library_files import LibraryFileRepository


@dataclass(frozen=True)
class RewindCounts:
    """How many undecided artists and songs one rewind returned to pending."""

    artists: int
    songs: int


def recheck_names(
    scope: RecheckScope,
    watermark: datetime | None,
    library_files: LibraryFileRepository,
    artist_linking: ArtistLinkingRepository,
    *,
    wave: ArtistWaveRepository | None = None,
) -> set[str] | None:
    """The normalized artist names in this re-check's wave; None means every undecided item.

    Scope ALL (the button) and the first run (no watermark) re-check everything. Otherwise the
    wave is the artists of files indexed or gone missing after the watermark, plus the artists
    linked to a MusicBrainz ID after it (AUD-R026, D15), so their undecided songs are re-scored
    against the new MBID, even when a later run linked them.

    With *wave*, it also takes the names those changes reach through artists: by tag or credit,
    merge group and active link, and by a proposed file (phase 4.4 PR 1, C28, AUD-R123). The
    re-check task always passes it.
    """
    if scope is RecheckScope.ALL or watermark is None:
        return None
    changed = library_files.normalized_artist_names_changed_since(watermark)
    names = changed | artist_linking.normalized_names_linked_since(watermark)
    return names if wave is None else names | wave.names_reaching_changes_since(watermark)


def rewind_wave(
    names: Collection[str] | None,
    artists: BroadcastArtistRepository,
    songs: BroadcastTrackIdentityRepository,
) -> RewindCounts:
    """Return the wave's undecided artists, then their undecided songs, then every song a
    MusicBrainz outage deferred, to pending.

    Names map to artist ids first, then artists rewind, then songs. A song held for review
    because its name is rejected stays, while its name is not auto_matched or manual_matched
    (phase 4.3 R-1, AUD-R120; ``rewind_undecided``). Status only: match rows
    stay, so the review screen keeps the old suggestion until a new result replaces it. None
    means everything; an empty collection means no artist or name-scoped song. Every
    MB_UNAVAILABLE song is rewound whatever the wave, even an empty one (AUD-R028, D16):
    MusicBrainz coming back changes no library file, so no wave can name it. It runs last, so
    a song the wave already rewound is counted once. DEFERRED_RETRY songs (written by an older
    run's artist cascade, retired by AUD-R116) keep artist matching's per-playlist reset.
    """
    artist_ids = None if names is None else artists.ids_by_normalized_names(names)
    rewound_artists = artists.rewind_undecided(names)
    rewound_songs = songs.rewind_undecided(artist_ids) + songs.rewind_mb_unavailable()
    return RewindCounts(artists=rewound_artists, songs=rewound_songs)


def playlists_with_pending_work(
    artists: BroadcastArtistRepository, songs: BroadcastTrackIdentityRepository
) -> set[UUID]:
    """Every playlist with a pending artist or song, rewound now or left by an earlier run."""
    return artists.playlist_ids_with_pending() | songs.playlist_ids_with_pending()
