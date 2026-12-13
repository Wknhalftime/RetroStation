"""The local MusicBrainz copy: its settings, its port, and the reader that queries it (AUD-R107).

The copy is Lance's musicbrainz-docker database mirror (schema ``musicbrainz``, replicated
daily). ``PgMirrorReader`` answers lookups by MBID in the shapes ``MusicBrainzApiClient``
returns, the client's own slim functions included, so a caller cannot tell the two apart.
Every session is read-only. Every psycopg error is mapped here: a lost or refused connection to
``MirrorUnavailableError``, anything else (a schema upgrade renaming a column) to
``MirrorSchemaError``.

The copy's MBID lookups follow merges through the ``*_gid_redirect`` tables, as the API's 301
does; its by-MBID batches leave a merged MBID out, as the search index does.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, LiteralString, Protocol, cast

import psycopg
from psycopg.rows import dict_row

from backend.config import Settings
from backend.domain.system import MirrorSchemaError, MirrorUnavailableError
from backend.services.mb_client import _slim_artist, _slim_recording
from backend.services.mb_types import MbArtist, MbRecording

_CONNECT_TIMEOUT_S = 3
_APPLICATION_NAME = "retrostation-mirror"

type Row = dict[str, Any]


@dataclass(frozen=True)
class MirrorConfig:
    """Where the local copy is and how to log in. The password is in no repr or str."""

    host: str
    port: int
    dbname: str
    user: str
    password: str = field(repr=False)


def missing_mirror_keys(settings: Settings) -> list[str]:
    """The ``MB_MIRROR_*`` keys a local copy needs that are unset or empty, by name only."""
    password = settings.mb_mirror_password
    present = {
        "MB_MIRROR_HOST": bool(settings.mb_mirror_host),
        "MB_MIRROR_USER": bool(settings.mb_mirror_user),
        "MB_MIRROR_PASSWORD": password is not None and bool(password.get_secret_value()),
    }
    return [key for key, is_set in present.items() if not is_set]


def mirror_config(settings: Settings) -> MirrorConfig | None:
    """The local copy's config, or None unless host, user and password are all set."""
    if missing_mirror_keys(settings):
        return None
    assert settings.mb_mirror_host is not None  # missing_mirror_keys checked all three
    assert settings.mb_mirror_user is not None
    assert settings.mb_mirror_password is not None
    return MirrorConfig(
        host=settings.mb_mirror_host,
        port=settings.mb_mirror_port,
        dbname=settings.mb_mirror_db,
        user=settings.mb_mirror_user,
        password=settings.mb_mirror_password.get_secret_value(),
    )


def connect_kwargs(config: MirrorConfig) -> dict[str, object]:
    """psycopg's connect arguments: a short timeout, and read-only by default."""
    return {
        "host": config.host,
        "port": config.port,
        "dbname": config.dbname,
        "user": config.user,
        "password": config.password,
        "connect_timeout": _CONNECT_TIMEOUT_S,
        "application_name": _APPLICATION_NAME,
        "options": "-c default_transaction_read_only=on",
    }


class MirrorReaderPort(Protocol):
    """Reads the local copy. ``None`` or a missing key means the copy doesn't know the MBID,
    which is never an answer for the caller: the API decides "unknown" (D1)."""

    def artist(self, mbid: str) -> dict[str, Any] | None: ...
    def recording(self, mbid: str) -> dict[str, Any] | None: ...
    def release(self, mbid: str) -> dict[str, Any] | None: ...
    def recordings_by_mbids(self, mbids: Sequence[str]) -> dict[str, dict[str, Any]]: ...
    def artists_by_mbids(self, mbids: Sequence[str]) -> dict[str, dict[str, Any]]: ...
    def aliases_by_mbids(self, mbids: Sequence[str]) -> dict[str, list[dict[str, Any]]]: ...
    def replicated_at(self) -> datetime | None: ...
    def close(self) -> None: ...


def _mapped_error(
    error: psycopg.Error, password: str
) -> MirrorUnavailableError | MirrorSchemaError:
    """*error* as the domain's: a connection that is lost or refused is unavailable, any other
    error is the schema's. The message never carries the password."""
    message = str(error)
    if password:
        message = message.replace(password, "***")
    if isinstance(error, psycopg.OperationalError):
        return MirrorUnavailableError(f"the local MusicBrainz copy is not reachable: {message}")
    return MirrorSchemaError(f"the local MusicBrainz copy answered an error: {message}")


def _mirror_errors[**P, R](read: Callable[P, R]) -> Callable[P, R]:
    """Map every psycopg error raised by a reader method into the mirror family."""

    @functools.wraps(read)
    def mapped(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return read(*args, **kwargs)
        except psycopg.Error as error:
            raise _mapped_error(error, "") from error

    return mapped


# --- SQL: every query starts from a unique gid index or a primary key -------------------------

# An MBID's row id, following a merge's gid redirect to the survivor.
_RESOLVE: dict[str, LiteralString] = {
    "artist": """
        SELECT COALESCE(
            (SELECT id FROM musicbrainz.artist WHERE gid = %(gid)s::uuid),
            (SELECT new_id FROM musicbrainz.artist_gid_redirect WHERE gid = %(gid)s::uuid)
        ) AS id
    """,
    "recording": """
        SELECT COALESCE(
            (SELECT id FROM musicbrainz.recording WHERE gid = %(gid)s::uuid),
            (SELECT new_id FROM musicbrainz.recording_gid_redirect WHERE gid = %(gid)s::uuid)
        ) AS id
    """,
    "release": """
        SELECT COALESCE(
            (SELECT id FROM musicbrainz.release WHERE gid = %(gid)s::uuid),
            (SELECT new_id FROM musicbrainz.release_gid_redirect WHERE gid = %(gid)s::uuid)
        ) AS id
    """,
}

_ARTISTS = """
    SELECT a.gid::text AS id, a.name, a.sort_name, a.comment
    FROM musicbrainz.artist a
"""

_CREDITS = """
    SELECT acn.artist_credit, acn.name, acn.join_phrase,
           a.gid::text AS artist_id, a.name AS artist_name, a.sort_name, a.comment
    FROM musicbrainz.artist_credit_name acn
    JOIN musicbrainz.artist a ON a.id = acn.artist
    WHERE acn.artist_credit = ANY(%s)
    ORDER BY acn.artist_credit, acn.position
"""

_WORK_RELATIONS = """
    SELECT lrw.entity0 AS recording, lt.name AS type, lt.gid::text AS type_id,
           w.gid::text AS work_id, w.name AS work_title, w.comment AS work_comment,
           ARRAY(
               SELECT lat.name
               FROM musicbrainz.link_attribute la
               JOIN musicbrainz.link_attribute_type lat ON lat.id = la.attribute_type
               WHERE la.link = l.id
               ORDER BY lat.name
           ) AS attributes
    FROM musicbrainz.l_recording_work lrw
    JOIN musicbrainz.link l ON l.id = lrw.link
    JOIN musicbrainz.link_type lt ON lt.id = l.link_type
    JOIN musicbrainz.work w ON w.id = lrw.entity1
    WHERE lrw.entity0 = ANY(%s)
    ORDER BY lrw.entity0, lrw.link_order, lrw.id
"""

_RECORDINGS = """
    SELECT r.id AS row_id, r.gid::text AS id, r.name AS title, r.length, r.comment,
           r.artist_credit, r.video
    FROM musicbrainz.recording r
"""

_RELEASE = """
    SELECT rl.id AS row_id, rl.gid::text AS id, rl.name AS title, rl.comment, rl.artist_credit
    FROM musicbrainz.release rl
    WHERE rl.id = %s
"""

# Data tracks and a pregap (position 0) are outside ws/2's "tracks", as here.
_RELEASE_TRACKS = """
    SELECT m.id AS medium_id, m.position AS medium_position, m.name AS medium_title,
           mf.name AS format,
           t.gid::text AS track_id, t.position AS track_position, t.number,
           t.name AS track_title, t.length AS track_length, t.artist_credit AS track_credit,
           r.id AS rec_row, r.gid::text AS rec_id, r.name AS rec_title, r.length AS rec_length,
           r.comment AS rec_comment, r.artist_credit AS rec_credit, r.video
    FROM musicbrainz.medium m
    LEFT JOIN musicbrainz.medium_format mf ON mf.id = m.format
    LEFT JOIN musicbrainz.track t
        ON t.medium = m.id AND t.position > 0 AND NOT t.is_data_track
    LEFT JOIN musicbrainz.recording r ON r.id = t.recording
    WHERE m.release = %s
    ORDER BY m.position, t.position
"""

_RECORDING_RELEASES = """
    SELECT DISTINCT t.recording, rl.gid::text AS release_id
    FROM musicbrainz.track t
    JOIN musicbrainz.medium m ON m.id = t.medium
    JOIN musicbrainz.release rl ON rl.id = m.release
    WHERE t.recording = ANY(%s)
    ORDER BY t.recording, release_id
"""

_ALIASES = """
    SELECT a.gid::text AS id, al.name, al.sort_name, al.locale, al.primary_for_locale,
           alt.name AS type
    FROM musicbrainz.artist a
    LEFT JOIN musicbrainz.artist_alias al ON al.artist = a.id
    LEFT JOIN musicbrainz.artist_alias_type alt ON alt.id = al.type
    WHERE a.gid = ANY(%s::uuid[])
    ORDER BY a.gid, al.id
"""

_REPLICATED_AT = "SELECT last_replication_date FROM musicbrainz.replication_control LIMIT 1"


def _artist_shape(row: Row) -> dict[str, Any]:
    """An artist as ``lookup_artist`` and the batch return it (``_slim_artist``)."""
    full = {
        "id": row["id"],
        "name": row["name"],
        "sort-name": row["sort_name"],
        "disambiguation": row["comment"] or "",
    }
    return dict(_slim_artist(cast(MbArtist, full)))


def _credit_part(row: Row) -> dict[str, Any]:
    return {
        "name": row["name"],
        "joinphrase": row["join_phrase"] or "",
        "artist": {
            "id": row["artist_id"],
            "name": row["artist_name"],
            "sort-name": row["sort_name"],
            "disambiguation": row["comment"] or "",
        },
    }


def _relation(row: Row) -> dict[str, Any]:
    return {
        "type": row["type"],
        "type-id": row["type_id"],
        "target-type": "work",
        "direction": "forward",
        "attributes": list(row["attributes"] or []),
        "work": {
            "id": row["work_id"],
            "title": row["work_title"],
            "disambiguation": row["work_comment"] or "",
        },
    }


def _recording_shape(
    row: Row, credits: dict[int, list[dict[str, Any]]], relations: dict[int, list[dict[str, Any]]]
) -> dict[str, Any]:
    """A recording as ``lookup_recording`` returns it (artist credits and work relations)."""
    return {
        "id": row["id"],
        "title": row["title"],
        "length": row["length"],
        "disambiguation": row["comment"] or "",
        "video": bool(row["video"]),
        "artist-credit": credits.get(row["artist_credit"], []),
        "relations": relations.get(row["row_id"], []),
    }


class PgMirrorReader:
    """``MirrorReaderPort`` on the local copy, through one read-only autocommit connection."""

    def __init__(self, conn: psycopg.Connection[Row]) -> None:
        self._conn = conn

    @staticmethod
    def open(config: MirrorConfig) -> PgMirrorReader:
        """Connect to the copy; a refused or timed-out connect is ``MirrorUnavailableError``."""
        try:
            conn: psycopg.Connection[Row] = psycopg.connect(
                **cast(dict[str, Any], connect_kwargs(config)),
                autocommit=True,
                row_factory=dict_row,
            )
        except psycopg.Error as error:
            raise _mapped_error(error, config.password) from None
        return PgMirrorReader(conn)

    def close(self) -> None:
        self._conn.close()

    @_mirror_errors
    def session_read_only(self) -> bool:
        """Whether this session refuses writes (``default_transaction_read_only``)."""
        row = self._conn.execute("SHOW transaction_read_only").fetchone()
        return row is not None and row["transaction_read_only"] == "on"

    @_mirror_errors
    def replicated_at(self) -> datetime | None:
        """When the copy last applied a replication packet: its data date."""
        row = self._conn.execute(_REPLICATED_AT).fetchone()
        return None if row is None else cast(datetime | None, row["last_replication_date"])

    def _resolve(self, table: str, mbid: str) -> int | None:
        """The row id of *mbid* in *table*, following a merge's gid redirect."""
        row = self._conn.execute(_RESOLVE[table], {"gid": mbid}).fetchone()
        return None if row is None else cast(int | None, row["id"])

    def _credits(self, credit_ids: Sequence[int]) -> dict[int, list[dict[str, Any]]]:
        credits: dict[int, list[dict[str, Any]]] = {}
        if not credit_ids:
            return credits
        for row in self._conn.execute(_CREDITS, (list(set(credit_ids)),)):
            credits.setdefault(row["artist_credit"], []).append(_credit_part(row))
        return credits

    def _work_relations(self, recording_rows: Sequence[int]) -> dict[int, list[dict[str, Any]]]:
        relations: dict[int, list[dict[str, Any]]] = {}
        if not recording_rows:
            return relations
        for row in self._conn.execute(_WORK_RELATIONS, (list(set(recording_rows)),)):
            relations.setdefault(row["recording"], []).append(_relation(row))
        return relations

    @_mirror_errors
    def artist(self, mbid: str) -> dict[str, Any] | None:
        row_id = self._resolve("artist", mbid)
        if row_id is None:
            return None
        row = self._conn.execute(_ARTISTS + " WHERE a.id = %s", (row_id,)).fetchone()
        return None if row is None else _artist_shape(row)

    @_mirror_errors
    def recording(self, mbid: str) -> dict[str, Any] | None:
        row_id = self._resolve("recording", mbid)
        if row_id is None:
            return None
        row = self._conn.execute(_RECORDINGS + " WHERE r.id = %s", (row_id,)).fetchone()
        if row is None:
            return None
        return _recording_shape(
            row, self._credits([row["artist_credit"]]), self._work_relations([row_id])
        )

    @_mirror_errors
    def release(self, mbid: str) -> dict[str, Any] | None:
        """A release as ``lookup_release`` returns it: its credit, and each medium's tracks with
        their recordings, credits and work relations."""
        row_id = self._resolve("release", mbid)
        if row_id is None:
            return None
        release = self._conn.execute(_RELEASE, (row_id,)).fetchone()
        if release is None:
            return None
        rows = self._conn.execute(_RELEASE_TRACKS, (row_id,)).fetchall()
        credit_ids = [release["artist_credit"]]
        credit_ids += [r["track_credit"] for r in rows if r["track_credit"] is not None]
        credit_ids += [r["rec_credit"] for r in rows if r["rec_credit"] is not None]
        credits = self._credits(credit_ids)
        relations = self._work_relations([r["rec_row"] for r in rows if r["rec_row"] is not None])
        media: dict[int, dict[str, Any]] = {}
        for row in rows:
            medium = media.setdefault(
                row["medium_id"],
                {
                    "position": row["medium_position"],
                    "format": row["format"],
                    "title": row["medium_title"] or "",
                    "tracks": [],
                },
            )
            if row["track_id"] is None:
                continue
            recording = {
                "row_id": row["rec_row"],
                "id": row["rec_id"],
                "title": row["rec_title"],
                "length": row["rec_length"],
                "comment": row["rec_comment"],
                "artist_credit": row["rec_credit"],
                "video": row["video"],
            }
            medium["tracks"].append(
                {
                    "id": row["track_id"],
                    "position": row["track_position"],
                    "number": row["number"],
                    "title": row["track_title"],
                    "length": row["track_length"],
                    "artist-credit": credits.get(row["track_credit"], []),
                    "recording": _recording_shape(recording, credits, relations),
                }
            )
        for medium in media.values():
            medium["track-count"] = len(medium["tracks"])
        return {
            "id": release["id"],
            "title": release["title"],
            "disambiguation": release["comment"] or "",
            "artist-credit": credits.get(release["artist_credit"], []),
            "media": list(media.values()),
        }

    @_mirror_errors
    def recordings_by_mbids(self, mbids: Sequence[str]) -> dict[str, dict[str, Any]]:
        """Recordings as ``search_recordings_by_mbids`` returns them (``_slim_recording``)."""
        if not mbids:
            return {}
        rows = self._conn.execute(
            _RECORDINGS + " WHERE r.gid = ANY(%s::uuid[])", (list(mbids),)
        ).fetchall()
        credits = self._credits([r["artist_credit"] for r in rows])
        releases: dict[int, list[dict[str, str]]] = {}
        if rows:
            for row in self._conn.execute(_RECORDING_RELEASES, ([r["row_id"] for r in rows],)):
                releases.setdefault(row["recording"], []).append({"id": row["release_id"]})
        found: dict[str, dict[str, Any]] = {}
        for row in rows:
            full = {
                "id": row["id"],
                "title": row["title"],
                "length": row["length"],
                "disambiguation": row["comment"] or "",
                "artist-credit": credits.get(row["artist_credit"], []),
                "releases": releases.get(row["row_id"], []),
            }
            found[row["id"]] = dict(_slim_recording(cast(MbRecording, full)))
        return found

    @_mirror_errors
    def artists_by_mbids(self, mbids: Sequence[str]) -> dict[str, dict[str, Any]]:
        if not mbids:
            return {}
        rows = self._conn.execute(_ARTISTS + " WHERE a.gid = ANY(%s::uuid[])", (list(mbids),))
        return {row["id"]: _artist_shape(row) for row in rows}

    @_mirror_errors
    def aliases_by_mbids(self, mbids: Sequence[str]) -> dict[str, list[dict[str, Any]]]:
        """Each known artist's aliases as the search index sends them: ``primary`` is true or
        null, never false. An artist with none maps to ``[]``."""
        if not mbids:
            return {}
        found: dict[str, list[dict[str, Any]]] = {}
        for row in self._conn.execute(_ALIASES, (list(mbids),)):
            aliases = found.setdefault(row["id"], [])
            if row["name"] is None:
                continue
            aliases.append(
                {
                    "name": row["name"],
                    "sort-name": row["sort_name"],
                    "type": row["type"],
                    "locale": row["locale"],
                    "primary": True if row["primary_for_locale"] else None,
                }
            )
        return found
