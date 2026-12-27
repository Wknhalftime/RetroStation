"""In-memory SongLinkRewindRepository (artist model phase 4.3 PR 2a, SPEC D13; AUD-R121).

It works only through the public methods of the fakes it is given: the songs
(``FakeBroadcastTrackIdentityRepository``, which holds the playlists that play each song), the
log names and, when a test lists names, the not-an-artist list. A rewound song keeps its
``rejected_file_ids`` (the song fake's status write keeps them). The fake holds no match rows;
the Pg adapter keeps them, which ``tests/integration/test_song_link_rewind_pg.py`` pins.

The listed-name rule and the undecided statuses exist here a second time, beside the song fake's
``rewind_undecided``: that fake is locked, and D13's rewind is a narrower one (it leaves
``manual_rejected`` alone, D15(a)), so it gets its own port rather than a change to the old one.
"""

from __future__ import annotations

from collections.abc import Collection
from uuid import UUID

from backend.domain.enums import MatchStatus
from backend.repositories.broadcast_artists import BroadcastArtistRepository
from backend.repositories.log_name_placeholders import LogNamePlaceholderRepository
from backend.repositories.song_link_rewind import SongLinkRewindRepository
from tests.fakes.broadcast_track_identities import FakeBroadcastTrackIdentityRepository

# What a link reopens (D13, D15(a)): song matching's own undecided results, never Lance's.
_REOPENED = (MatchStatus.NEEDS_REVIEW, MatchStatus.AUTO_REJECTED)


class FakeSongLinkRewind(SongLinkRewindRepository):
    def __init__(
        self,
        songs: FakeBroadcastTrackIdentityRepository,
        names: BroadcastArtistRepository,
        placeholders: LogNamePlaceholderRepository | None = None,
    ) -> None:
        self._songs = songs
        self._names = names
        self._placeholders = placeholders
        self.rewound_names: list[UUID] = []

    def rewind_on_link(self, broadcast_artist_id: UUID) -> int:
        self.rewound_names.append(broadcast_artist_id)
        if self._listed(broadcast_artist_id):
            return 0
        rewound = 0
        for song in self._songs.get_for_artist(broadcast_artist_id):
            if song.match_status in _REOPENED:
                self._songs.update_match_status(song.id, MatchStatus.PENDING, None)
                rewound += 1
        return rewound

    def playlists_with_pending_songs(self, broadcast_artist_ids: Collection[UUID]) -> set[UUID]:
        wanted = {name_id for name_id in broadcast_artist_ids if not self._listed(name_id)}
        if not wanted:
            return set()
        return {
            playlist_id
            for playlist_id in self._songs.playlist_ids_with_pending()
            if any(
                song.broadcast_artist_id in wanted
                for song in self._songs.get_pending_for_playlist(playlist_id)
            )
        }

    def _listed(self, broadcast_artist_id: UUID) -> bool:
        if self._placeholders is None:
            return False
        name = self._names.get_by_id(broadcast_artist_id)
        return name is not None and bool(self._placeholders.listed([name.normalized_name]))
