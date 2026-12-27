from __future__ import annotations

from collections.abc import Collection
from typing import Any
from uuid import UUID

import psycopg

from backend.db.repositories._pg_utils import (
    format_embedding,
    parse_embedding,
    translate_lost_connection,
)
from backend.domain.broadcast import BroadcastStorageError, BroadcastTrackIdentity
from backend.domain.enums import MatchStatus, MatchTier, ReasonCode
from backend.domain.matching import NAME_MATCHED_STATUSES, SONG_UNDECIDED_STATUSES
from backend.repositories.broadcast_track_identities import BroadcastTrackIdentityRepository
from backend.repositories.song_link_rewind import SongLinkRewindRepository
from backend.services.matching_reasons import format_deferred_retry

# The line (``ti``) is not under a name on the not-an-artist list (phase 1c, C7): no run
# song-matches such a line, so the re-check's rewinds pass it by and it is no pending work.
_NOT_LISTED = """NOT EXISTS (SELECT 1 FROM broadcast_artists ba
                              JOIN log_name_placeholders ph
                                ON ph.normalized_name = ba.normalized_name
                             WHERE ba.id = ti.broadcast_artist_id)"""

# The line (``ti``) is not a song held for review because its name is rejected
# (needs_review / NAME_REJECTED, phase 4.3 R-1) while that name is still not matched: the
# hold is sticky (Lance, 2026-12-24: "Do the recommended"), so a re-check leaves the song in
# review until the curator decides it or its name is matched, and then Tier 1 decides it.
# IS NOT DISTINCT FROM keeps the predicate true or false for a NULL reason, so a needs_review
# song with no reason is still rewound. Trusted enum values, never user input.
_MATCHED_NAMES = ", ".join(f"'{status.value}'" for status in NAME_MATCHED_STATUSES)
_NOT_HELD = f"""NOT (ti.match_status = '{MatchStatus.NEEDS_REVIEW.value}'
                 AND ti.reason_code IS NOT DISTINCT FROM '{ReasonCode.NAME_REJECTED.value}'
                 AND NOT EXISTS (SELECT 1 FROM broadcast_artists ba
                                  WHERE ba.id = ti.broadcast_artist_id
                                    AND ba.match_status IN ({_MATCHED_NAMES})))"""
# The line (``ti``) is held for review because its name is rejected, whatever the name is
# now: deleting its file keeps the hold (Lance, 2026-12-24: "Keep the hold"); a re-check
# then decides by _NOT_HELD. In an UPDATE's SET it reads the row as the write finds it.
_HELD = f"""(ti.match_status = '{MatchStatus.NEEDS_REVIEW.value}'
             AND ti.reason_code IS NOT DISTINCT FROM '{ReasonCode.NAME_REJECTED.value}')"""
# What a link reopens (phase 4.3 PR 2a, D13, D15(a)): song matching's own undecided results,
# never Lance's (manual_rejected), unlike SONG_UNDECIDED_STATUSES, a re-check's rewind.
_REOPENED_BY_LINK: tuple[MatchStatus, ...] = (MatchStatus.NEEDS_REVIEW, MatchStatus.AUTO_REJECTED)


@translate_lost_connection(BroadcastStorageError)
class PgBroadcastTrackIdentityRepository(
    BroadcastTrackIdentityRepository, SongLinkRewindRepository
):
    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn

    def _row_to_model(self, row: dict[str, Any]) -> BroadcastTrackIdentity:
        rc = row.get("reason_code")
        return BroadcastTrackIdentity(
            id=row["id"],
            broadcast_artist_id=row["broadcast_artist_id"],
            original_title=row["original_title"],
            normalized_title=row["normalized_title"],
            normalized_signature=row["normalized_signature"],
            match_status=MatchStatus(row["match_status"]),
            match_tier=(MatchTier(row["match_tier"]) if row.get("match_tier") else None),
            created_at=row["created_at"],
            embedding=parse_embedding(row.get("embedding")),
            reason_code=ReasonCode(rc) if rc else None,
            reason_detail=row.get("reason_detail"),
            rejected_file_ids=tuple(row.get("rejected_file_ids") or ()),
        )

    def upsert(self, identity: BroadcastTrackIdentity) -> BroadcastTrackIdentity:
        self._conn.execute(
            """INSERT INTO track_identities
               (id, broadcast_artist_id, original_title, normalized_title,
                normalized_signature, match_status)
               VALUES (%s, %s, %s, %s, %s, %s)
               ON CONFLICT (normalized_signature) DO NOTHING""",
            (
                identity.id,
                identity.broadcast_artist_id,
                identity.original_title,
                identity.normalized_title,
                identity.normalized_signature,
                identity.match_status.value,
            ),
        )
        row = self._conn.execute(
            "SELECT * FROM track_identities WHERE normalized_signature = %s",
            (identity.normalized_signature,),
        ).fetchone()
        if row is None:
            raise RuntimeError("Row not found after INSERT")
        return self._row_to_model(row)

    def get_by_id(self, identity_id: UUID) -> BroadcastTrackIdentity | None:
        row = self._conn.execute(
            "SELECT * FROM track_identities WHERE id = %s", (identity_id,)
        ).fetchone()
        return self._row_to_model(row) if row else None

    def get_by_signature(self, normalized_signature: str) -> BroadcastTrackIdentity | None:
        row = self._conn.execute(
            "SELECT * FROM track_identities WHERE normalized_signature = %s",
            (normalized_signature,),
        ).fetchone()
        return self._row_to_model(row) if row else None

    def get_for_artist(self, broadcast_artist_id: UUID) -> list[BroadcastTrackIdentity]:
        rows = self._conn.execute(
            "SELECT * FROM track_identities WHERE broadcast_artist_id = %s",
            (broadcast_artist_id,),
        ).fetchall()
        return [self._row_to_model(r) for r in rows]

    def get_pending_for_playlist(self, playlist_id: UUID) -> list[BroadcastTrackIdentity]:
        # No filter on broadcast_artists.match_status: BroadcastToLocalStrategy
        # handles the unresolved-artist path (artist PENDING/NEEDS_REVIEW) and
        # gating the SQL on AUTO/MANUAL artists would strand those identities
        # with no matching path ever running in production.
        # EXISTS instead of DISTINCT, and no embedding column: matching never reads the
        # vector (AUD-R020), and DISTINCT li.* sorted it and parsed it per song (~200 ms a
        # stage on the 2026-10-18 profile).
        # Ordered, or the rows come in table order, which any UPDATE of a song changes. Not by
        # created_at: it defaults to now(), so the songs of one transaction all tie.
        rows = self._conn.execute(
            """SELECT li.id, li.broadcast_artist_id, li.original_title, li.normalized_title,
                      li.normalized_signature, li.match_status, li.match_tier, li.created_at,
                      li.reason_code, li.reason_detail, li.rejected_file_ids
                 FROM track_identities li
                WHERE li.match_status = %s
                  AND EXISTS (
                      SELECT 1 FROM play_events le
                       WHERE le.identity_id = li.id AND le.playlist_id = %s
                  )
                ORDER BY (SELECT min(le.played_at) FROM play_events le
                           WHERE le.identity_id = li.id AND le.playlist_id = %s),
                         li.id""",
            (MatchStatus.PENDING.value, playlist_id, playlist_id),
        ).fetchall()
        return [self._row_to_model(r) for r in rows]

    def get_unembedded_for_playlist(self, playlist_id: UUID) -> list[BroadcastTrackIdentity]:
        rows = self._conn.execute(
            """SELECT DISTINCT li.* FROM track_identities li
               JOIN play_events le ON le.identity_id = li.id
               WHERE le.playlist_id = %s AND li.embedding IS NULL""",
            (playlist_id,),
        ).fetchall()
        return [self._row_to_model(r) for r in rows]

    def update_match_status(
        self,
        identity_id: UUID,
        status: MatchStatus,
        tier: MatchTier | None,
        reason_code: ReasonCode | None = None,
        reason_detail: str | None = None,
    ) -> None:
        self._conn.execute(
            """UPDATE track_identities
               SET match_status = %s, match_tier = %s,
                   reason_code = %s, reason_detail = %s
               WHERE id = %s""",
            (
                status.value,
                tier.value if tier is not None else None,
                reason_code,
                reason_detail,
                identity_id,
            ),
        )

    def release_to_review(self, identity_id: UUID, held_detail: str) -> None:
        # One statement, so the held test reads the row as the write finds it (phase 4.3 R-1).
        self._conn.execute(
            f"""UPDATE track_identities ti
               SET match_status = %s, match_tier = NULL,
                   reason_code = CASE WHEN {_HELD} THEN ti.reason_code ELSE %s END,
                   reason_detail = CASE WHEN {_HELD} THEN %s ELSE NULL END
               WHERE ti.id = %s""",
            (
                MatchStatus.NEEDS_REVIEW.value,
                ReasonCode.LIBRARY_FILE_REMOVED.value,
                held_detail,
                identity_id,
            ),
        )

    def update_match_status_if_pending(
        self,
        identity_id: UUID,
        status: MatchStatus,
        tier: MatchTier | None,
        reason_code: ReasonCode | None = None,
        reason_detail: str | None = None,
        rejected_file_ids_read: Collection[UUID] | None = None,
        artist_status_read: MatchStatus | None = None,
    ) -> bool:
        # One statement, so a decision committed by another connection between the
        # worker's read and this write is seen here and wins (AUD-R018). The same goes for
        # a file rejected since the read (docs/tla/MatchingStatus.tla, NoRejectedStaleWrite).
        read = None if rejected_file_ids_read is None else list(rejected_file_ids_read)
        # And for an artist linked or rejected since the read: the song's artist must still
        # have the status the worker scored it with (tests/integration/test_stale_artist_link_pg).
        artist_read = None if artist_status_read is None else artist_status_read.value
        cur = self._conn.execute(
            """UPDATE track_identities
               SET match_status = %s, match_tier = %s,
                   reason_code = %s, reason_detail = %s
               WHERE id = %s AND match_status = %s
                 AND (%s::uuid[] IS NULL
                      OR (rejected_file_ids @> %s::uuid[]
                          AND rejected_file_ids <@ %s::uuid[]))
                 AND (%s::text IS NULL
                      OR EXISTS (
                          SELECT 1 FROM broadcast_artists ba
                           WHERE ba.id = track_identities.broadcast_artist_id
                             AND ba.match_status = %s))""",
            (
                status.value,
                tier.value if tier is not None else None,
                reason_code,
                reason_detail,
                identity_id,
                MatchStatus.PENDING.value,
                read,
                read,
                read,
                artist_read,
                artist_read,
            ),
        )
        return cur.rowcount == 1

    def update_embedding(self, identity_id: UUID, embedding: list[float]) -> None:
        self._conn.execute(
            "UPDATE track_identities SET embedding = %s WHERE id = %s",
            (format_embedding(embedding), identity_id),
        )

    def bulk_reject_by_artist(self, broadcast_artist_id: UUID) -> None:
        # The flipped songs lose their match rows in the same statement: a re-check keeps
        # match rows when it rewinds, and a rejected song must not show an old suggestion
        # (spec 2026-10-05 §4.2).
        self._conn.execute(
            """WITH flipped AS (
                   UPDATE track_identities
                      SET match_status = %s, match_tier = %s,
                          reason_code = NULL, reason_detail = NULL
                    WHERE broadcast_artist_id = %s AND match_status = %s
                RETURNING id
               )
               DELETE FROM matches WHERE identity_id IN (SELECT id FROM flipped)""",
            (
                MatchStatus.AUTO_REJECTED.value,
                MatchTier.UNCLASSIFIED.value,
                broadcast_artist_id,
                MatchStatus.PENDING.value,
            ),
        )

    def bulk_defer_by_artist(self, broadcast_artist_id: UUID) -> int:
        # As bulk_reject_by_artist: a deferred song must not keep an old suggestion.
        cur = self._conn.execute(
            """WITH flipped AS (
                   UPDATE track_identities
                      SET match_status = %s, match_tier = %s,
                          reason_code = %s, reason_detail = %s
                    WHERE broadcast_artist_id = %s AND match_status = %s
                RETURNING id
               ),
               dropped AS (
                   DELETE FROM matches WHERE identity_id IN (SELECT id FROM flipped)
               )
               SELECT count(*) AS changed FROM flipped""",
            (
                MatchStatus.NEEDS_REVIEW.value,
                MatchTier.UNCLASSIFIED.value,
                ReasonCode.DEFERRED_RETRY.value,
                format_deferred_retry(),
                broadcast_artist_id,
                MatchStatus.PENDING.value,
            ),
        )
        row = cur.fetchone()
        return int(row["changed"]) if row else 0

    def reset_deferred_by_artist_ids(self, artist_ids: list[UUID]) -> int:
        if not artist_ids:
            return 0
        # match_tier = NULL matches the initial state of freshly-ingested
        # PENDING rows (the column has no default and inserts omit it).
        # Setting UNCLASSIFIED here would drift telemetry/queries that
        # check tier on PENDING rows.
        cur = self._conn.execute(
            """UPDATE track_identities
               SET match_status = %s, match_tier = NULL,
                   reason_code = NULL, reason_detail = NULL
               WHERE broadcast_artist_id = ANY(%s)
                 AND match_status = %s
                 AND reason_code = %s""",
            (
                MatchStatus.PENDING.value,
                artist_ids,
                MatchStatus.NEEDS_REVIEW.value,
                ReasonCode.DEFERRED_RETRY.value,
            ),
        )
        return cur.rowcount

    def rewind_undecided(self, artist_ids: Collection[UUID] | None) -> int:
        # A line of a name on the not-an-artist list is never rewound (phase 1c, C7; Lance,
        # 2026-11-03): no run song-matches it, so it keeps its state. Nor is a song held for
        # review while its rejected name is not matched (phase 4.3 R-1, _NOT_HELD).
        wanted = None if artist_ids is None else list(artist_ids)
        if wanted is not None and not wanted:
            return 0
        cur = self._conn.execute(
            f"""UPDATE track_identities ti
               SET match_status = %s, match_tier = NULL,
                   reason_code = NULL, reason_detail = NULL
               WHERE ti.match_status = ANY(%s)
                 AND (%s::uuid[] IS NULL OR ti.broadcast_artist_id = ANY(%s::uuid[]))
                 AND {_NOT_LISTED}
                 AND {_NOT_HELD}""",
            (
                MatchStatus.PENDING.value,
                [status.value for status in SONG_UNDECIDED_STATUSES],
                wanted,
                wanted,
            ),
        )
        return cur.rowcount

    def rewind_mb_unavailable(self) -> int:
        # Every song a MusicBrainz outage deferred, whatever its artist (AUD-R028, D16), but one
        # of a name on the not-an-artist list (phase 1c, C7). The status guard keeps a decided
        # song that still carries the reason where it is.
        cur = self._conn.execute(
            f"""UPDATE track_identities ti
               SET match_status = %s, match_tier = NULL,
                   reason_code = NULL, reason_detail = NULL
               WHERE ti.match_status = %s AND ti.reason_code = %s
                 AND {_NOT_LISTED}""",
            (
                MatchStatus.PENDING.value,
                MatchStatus.NEEDS_REVIEW.value,
                ReasonCode.MB_UNAVAILABLE.value,
            ),
        )
        return cur.rowcount

    def playlist_ids_with_pending(self) -> set[UUID]:
        # A pending line of a name on the not-an-artist list is no work (phase 1c, C7).
        rows = self._conn.execute(
            f"""SELECT DISTINCT pe.playlist_id
                 FROM play_events pe
                 JOIN track_identities ti ON ti.id = pe.identity_id
                WHERE ti.match_status = %s AND {_NOT_LISTED}""",
            (MatchStatus.PENDING.value,),
        ).fetchall()
        return {row["playlist_id"] for row in rows}

    def rewind_on_link(self, broadcast_artist_id: UUID) -> None:
        # D13 (phase 4.3 PR 2a): the name is matched now, so its songs song matching left
        # undecided go back to pending in every playlist, held ones too (no _NOT_HELD: the
        # coordinator's ruling on ask 5, 2026-12-27). Never manual_rejected (D15(a), Lance
        # 2026-12-27: "Ask me first"), nor a line of a listed name (C7, as rewind_undecided).
        # Status only: the match rows and rejected_file_ids stay (AUD-R022, D15(b)).
        self._conn.execute(
            f"""UPDATE track_identities ti
               SET match_status = %s, match_tier = NULL,
                   reason_code = NULL, reason_detail = NULL
               WHERE ti.broadcast_artist_id = %s
                 AND ti.match_status = ANY(%s)
                 AND {_NOT_LISTED}""",
            (
                MatchStatus.PENDING.value,
                broadcast_artist_id,
                [status.value for status in _REOPENED_BY_LINK],
            ),
        )

    def playlists_with_pending_songs(self, broadcast_artist_ids: Collection[UUID]) -> set[UUID]:
        # D13 (phase 4.3 PR 2a): the playlists the artist task queues song matching for after
        # a link. A pending line of a name on the not-an-artist list is no work (phase 1c, C7).
        wanted = list(broadcast_artist_ids)
        if not wanted:
            return set()
        rows = self._conn.execute(
            f"""SELECT DISTINCT pe.playlist_id
                 FROM play_events pe
                 JOIN track_identities ti ON ti.id = pe.identity_id
                WHERE ti.match_status = %s
                  AND ti.broadcast_artist_id = ANY(%s::uuid[])
                  AND {_NOT_LISTED}""",
            (MatchStatus.PENDING.value, wanted),
        ).fetchall()
        return {row["playlist_id"] for row in rows}
