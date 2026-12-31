"""Which log names a change reaches through artists (artist model phase 4.4 PR 1, SPEC S0, S1, C28;
AUD-R123). Two reads for the re-checks of song matching; the port never writes."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Collection
from datetime import datetime
from uuid import UUID


class ArtistWaveRepository(ABC):
    @abstractmethod
    def names_reaching_changes_since(self, when: datetime) -> set[str]:
        """The normalized log names a library change after *when* may give, or cost, a file.

        Two ways, in one set, whatever the name's own status:

        - by link: a file indexed or gone missing after *when*, its artists (its artist and
          album-artist MBID tags, and the credits of its work's performances, by artist id, or by
          MBID on a credit with no artist id), their merge groups, and every name with an active
          link into one. An artist the linker gave its MBID after *when* counts as changed too.
        - by proposal: a name with a needs_review song that shows such a file, or another file of
          its work. This is how a file that lost its credit still reaches its old act's name.

        Known gaps; Re-run Matching covers each:

        - a song tied against a retagged file of another work, while it shows neither;
        - a song showing another copy of a work the retagged file has since left: only the file's
          work as it is now is looked up;
        - a missing file purged before the wave runs;
        - a file whose work changed with no new ``indexed_at``: ``update_work_id``,
          ``move_files_of_works`` and the missing-file remap leave it as it was;
        - an artist given its MBID by the MusicBrainz upsert, which stamps no lookup.
        """
        ...

    @abstractmethod
    def matched_names_with_open_songs(self, artist_ids: Collection[str]) -> set[UUID]:
        """The log names, by id, whose songs a Merge or Unmerge of these artists may change: each
        auto_matched or manual_matched, with an active link into the merge group of one of them
        as the groups stand now, and with a pending, needs_review or auto_rejected song. No
        artists: none."""
        ...
