from __future__ import annotations

import copy
import functools
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, cast
from uuid import uuid4

import httpx
import structlog
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from backend.domain.catalog import MusicBrainzId
from backend.domain.system import MusicBrainzCache, MusicBrainzHoldError
from backend.repositories.musicbrainz_cache import MusicBrainzCacheRepository
from backend.services import mb_clock
from backend.services.mb_endpoint import MUSICBRAINZ_ORG, MbEndpoint
from backend.services.mb_retry_after import (
    LOGGED_RETRY_AFTER,
    RetryAfterHeard,
    RetryAfterObserver,
    until_of,
)
from backend.services.mb_types import (
    MbAlias,
    MbArtist,
    MbArtistAliases,
    MbArtistResult,
    MbCreditPart,
    MbNameTitleHit,
    MbNameTitleResult,
    MbRecording,
    MbRelease,
)

logger = structlog.get_logger()

# Reports progress through a batch: (done, total, mbid just answered).
type Progress = Callable[[int, int, str], None]

# Blocks until it is this client's turn to call MusicBrainz (test seam, like ``transport``).
type WaitTurn = Callable[[], None]

# --- Module-level constants ---
# The website's base URL; a client's requests go to its endpoint's (AUD-R108).
_MUSICBRAINZ_API = MUSICBRAINZ_ORG.base_url
# MusicBrainz's "name/version ( contact )" form: the project's public repo, no email (4.1 D24).
_USER_AGENT = "RetroStation/0.1.0 ( https://github.com/Wknhalftime/RetroStation )"
_CACHE_TTL_DAYS = 30
# MusicBrainz caps search results at 100 per request.
_SEARCH_BATCH_SIZE = 100
# Marker stored for an MBID the search index does not know, so it is not asked again.
_NOT_IN_INDEX = "not_in_index"
# Hits kept per name + title search (phase 4.1, S2): enough for 4.2's runner-up, and for C68's
# "hits scoring 90 or more agree", a step 4.4 dropped (AUD-R124). A fixed number, so it needs
# no place in the cache key.
_NAME_TITLE_LIMIT = 25

# Lucene special characters that must be escaped inside a query term.
# See https://musicbrainz.org/doc/MusicBrainz_API/Search#Lucene_Search_Syntax.
_LUCENE_SPECIALS = r'+-&|!(){}[]^"~*?:\/'


def _lucene_escape(value: str) -> str:
    """Escape Lucene special characters so a user string is a literal term."""
    return "".join(("\\" + ch) if ch in _LUCENE_SPECIALS else ch for ch in value)


def _no_turn() -> None:
    """An unpaced endpoint's turn (AUD-R108): none, so the website's hold never stops it."""


def _turn_at_pace(turn: WaitTurn, seconds: float) -> WaitTurn:
    """*turn*, taken at a pace of *seconds* on the machine-wide clock (AUD-R097)."""

    def turn_at_pace() -> None:
        with mb_clock.paced(seconds):
            turn()

    return turn_at_pace


def _is_transient_status(status: int) -> bool:
    """A refusal worth another try later: 429, or a 5xx."""
    return status == 429 or status >= 500


def _is_transient_mb_error(exc: BaseException) -> bool:
    """Return True for HTTP errors that are transient and worth retrying (429, 5xx)."""
    return isinstance(exc, httpx.HTTPStatusError) and _is_transient_status(exc.response.status_code)


class MusicBrainzClientProtocol(Protocol):
    """Protocol for MusicBrainz API clients (production + test doubles).

    `live_fetches` / `cache_hits` are monotonic counters incremented per call.
    Callers snapshot them around a phase to report `mb_task_summary` metrics
    (cache hit ratio, live-API volume). Test doubles start at 0 and need not
    increment them — the metrics they emit will just all be deltas of 0.
    """

    live_fetches: int
    cache_hits: int

    def search_artist(self, name: str) -> list[MbArtistResult]: ...
    def lookup_artist(self, mbid: str) -> MbArtist | None: ...
    def lookup_release(self, mbid: str) -> MbRelease | None: ...
    def lookup_recording(self, mbid: str) -> MbRecording | None: ...
    def search_recording(
        self, artist_mbid: str, title: str, limit: int = 10
    ) -> list[MbRecording]: ...
    def search_recordings_by_mbids(self, mbids: Sequence[str]) -> dict[str, MbRecording]: ...
    def search_artists_by_mbids(
        self, mbids: Sequence[str], *, on_progress: Progress | None = None
    ) -> dict[str, MbArtist]: ...
    def lookup_recordings(
        self, mbids: Sequence[str], *, on_progress: Progress | None = None
    ) -> dict[str, MbRecording | None]: ...
    def search_recordings_by_name_title(
        self, name_words: Sequence[str], title: str
    ) -> MbNameTitleResult: ...
    def search_artist_aliases_by_mbids(self, mbids: Sequence[str]) -> dict[str, list[MbAlias]]: ...
    def lookup_release_for_links(self, mbid: str) -> MbRelease | None: ...


_LUCENE_OPERATORS = frozenset({"AND", "OR", "NOT"})


def _name_word_term(word: str) -> str:
    """One required name word, Lucene-escaped. A word that reads as an operator (AND, OR, NOT
    in any case) or holds whitespace is quoted as a phrase, so it stays one required term."""
    escaped = _lucene_escape(word)
    if word.upper() in _LUCENE_OPERATORS or any(ch.isspace() for ch in word):
        return f'"{escaped}"'
    return escaped


def _name_title_query(name_words: Sequence[str], title: str) -> str:
    """Every name word required, the title as a phrase (the probe's lesson, C46); the title
    alone when the name gives no words (E5)."""
    phrase = f'recording:"{_lucene_escape(title)}"'
    if not name_words:
        return phrase
    return f"artist:({' AND '.join(_name_word_term(w) for w in name_words)}) AND {phrase}"


def name_title_key(name_words: Sequence[str], title: str) -> str:
    """The cache key ``search_recordings_by_name_title`` writes (the fill plans by it)."""
    return f"recording-name-title:{' '.join(w.lower() for w in name_words)}:{title.lower()}"


def recording_search_key(artist_mbid: str, title: str, limit: int = 10) -> str:
    """The cache key ``search_recording`` writes: song matching's, and C18's (phase 4.1)."""
    # `limit` is part of the key so a later call asking for more results doesn't reuse a
    # truncated response from an earlier call.
    return f"recording-search:{artist_mbid}:{title.lower()}:{limit}"


_ALIASES_KEY_PREFIX = "artist-aliases"


def aliases_key(mbid: str) -> str:
    """The cache key ``search_artist_aliases_by_mbids`` writes per artist (phase 4.1, D3)."""
    return f"{_ALIASES_KEY_PREFIX}:{mbid}"


def _slim_credit_part(part: dict[str, Any]) -> MbCreditPart:
    artist = part.get("artist") or {}
    return {
        "name": part.get("name", ""),
        "joinphrase": part.get("joinphrase") or "",
        "artist": cast(Any, {k: artist[k] for k in ("id", "name") if k in artist}),
    }


def _slim_name_title_hit(hit: dict[str, Any]) -> MbNameTitleHit:
    """What is kept of a name + title hit: its score and its whole credit, joining words
    included (``_slim_recording`` keeps neither); releases, ISRCs and tags are dropped. The
    linker reads only the credit (AUD-R095)."""
    slim: dict[str, Any] = {
        "id": hit.get("id"),
        "score": hit.get("score", 0),
        "title": hit.get("title", ""),
    }
    if hit.get("length") is not None:
        slim["length"] = hit["length"]
    if hit.get("disambiguation"):
        slim["disambiguation"] = hit["disambiguation"]
    slim["artist-credit"] = [_slim_credit_part(p) for p in hit.get("artist-credit", [])]
    return cast(MbNameTitleHit, slim)


def _slim_aliases(hit: MbArtistAliases) -> MbArtistAliases:
    """An artist search hit cut down to its id and its aliases (D3)."""
    raw = cast(dict[str, Any], hit)
    aliases: list[MbAlias] = [
        {
            "name": alias.get("name", ""),
            "sort-name": alias.get("sort-name", ""),
            "type": alias.get("type"),
            "locale": alias.get("locale"),
            "primary": alias.get("primary"),
        }
        for alias in raw.get("aliases", [])
        if isinstance(alias, dict)
    ]
    return {"id": str(raw.get("id", "")), "aliases": aliases}


def _slim_recording(recording: MbRecording) -> MbRecording:
    """Keep only what enrichment reads from a search hit.

    A raw hit runs to tens of kilobytes (every release the recording appears
    on, aliases, tags); 100 of those per batch cost more to read back from
    the cache than the network did. Releases keep only their id.
    """
    slim: dict[str, Any] = {"id": recording.get("id"), "title": recording.get("title", "")}
    if recording.get("length") is not None:
        slim["length"] = recording["length"]
    if recording.get("disambiguation"):
        slim["disambiguation"] = recording["disambiguation"]  # e.g. "live, 1988-08-19"
    credits: list[dict[str, Any]] = []
    for credit in recording.get("artist-credit", []):
        artist = credit.get("artist") or {}
        credits.append(
            {
                "name": credit.get("name"),
                "artist": {k: artist.get(k) for k in ("id", "name", "sort-name") if k in artist},
            }
        )
    slim["artist-credit"] = credits
    slim["releases"] = [
        {"id": release["id"]} for release in recording.get("releases", []) if release.get("id")
    ]
    return cast(MbRecording, slim)


def _well_formed(entity: str, mbids: Sequence[str]) -> list[MusicBrainzId]:
    """Distinct well-formed MBIDs in input order; malformed ones are logged and dropped."""
    wanted: list[MusicBrainzId] = []
    for raw in dict.fromkeys(mbids):
        parsed = MusicBrainzId.parse(raw)
        if parsed is None:
            logger.warning("malformed_mbid_skipped", entity=entity, mbid=raw)
        else:
            wanted.append(parsed)
    return wanted


def _slim_artist(hit: MbArtist) -> MbArtist:
    """Keep the four fields anything reads from an artist.

    A search hit carries aliases, tags, area and life-span that nothing
    reads. ``lookup_artist`` caches the same shape, so one cache row serves
    both paths.
    """
    slim: dict[str, Any] = {"id": hit.get("id"), "name": hit.get("name", "")}
    if "sort-name" in hit:
        slim["sort-name"] = hit["sort-name"]
    if hit.get("disambiguation"):
        slim["disambiguation"] = hit["disambiguation"]
    return cast(MbArtist, slim)


@dataclass(frozen=True)
class _SearchableEntity[T]:
    """What differs between entity types in a search-by-MBIDs batch."""

    path: str  # URL segment and payload key stem, e.g. "recording"
    id_field: str  # Lucene field holding the MBID, e.g. "rid"
    key_prefix: str  # cache key prefix, e.g. "recording-by-mbid"
    entity_type: str  # cache row entity_type, e.g. "recording-search"
    slim: Callable[[T], T]
    negative_cache: bool  # True: cache {_NOT_IN_INDEX: True} for IDs the index lacks


_RECORDINGS = _SearchableEntity[MbRecording](
    "recording", "rid", "recording-by-mbid", "recording-search", _slim_recording, True
)
# Artists share the cache key and row shape of ``lookup_artist``; an unknown id is not
# cached, because the direct lookup (which also follows merges) is the fallback.
_ARTISTS = _SearchableEntity[MbArtist]("artist", "arid", "artist", "artist", _slim_artist, False)
# The same artist search, keeping only the aliases, under its own key (phase 4.1, D3). An unknown
# id is cached as unknown: the fill has no fallback to ask instead.
_ARTIST_ALIASES = _SearchableEntity[MbArtistAliases](
    "artist", "arid", _ALIASES_KEY_PREFIX, _ALIASES_KEY_PREFIX, _slim_aliases, True
)


class MusicBrainzApiClient:
    """MusicBrainz API client with caching, rate limiting, and exponential-backoff retry.

    Threading contract
    ------------------
    This client is designed for **cross-thread sequential** use, not concurrent
    use. It is safe for the instance (and its backing resources) to be touched
    from different threads as long as at most one thread uses it at a time.

    The contract is:

    - Calls from the Huey sync worker (single thread).
    - Calls from FastAPI sync generator dependencies whose setup, yielded body,
      and teardown may each land on a different anyio threadpool worker, and
      whose handlers may further dispatch the call through ``asyncio.to_thread``.

    This holds today because:

    - ``psycopg`` (v3) sync ``Connection`` objects have no thread-local state
      and their operations are protected by an internal lock, so serial use
      across threads is supported.
    - ``httpx.Client`` is documented as safe to share across threads.

    Request pacing is machine-wide, not per process: every client waits its turn on
    the shared clock in ``mb_clock``, so the API and the worker together stay within
    MusicBrainz's rate limit. MusicBrainz's Retry-After, on any answer, holds that clock
    until the time it asks for, whatever it says (AUD-R105): every caller's turn waits it
    out, or past ``mb_clock.HOLD_LIMIT_S`` stops with ``MusicBrainzHoldError``. Each value
    heard goes to the client's observer (``LOGGED_RETRY_AFTER`` unless given another).

    Where requests go is the client's ``endpoint`` (AUD-R108): musicbrainz.org unless given
    another. Pacing and Retry-After belong to the website: a client on an unpaced endpoint (the
    local search service, ``mb_endpoint.local_endpoint``) takes no turn on the clock, at any
    cadence, and never reads, sets or reports a hold. Every row a client writes records its
    endpoint's name as its ``source``.

    If a future change swaps either backing resource for a driver that enforces
    a creator-thread check or relies on thread-local state (stdlib ``sqlite3``
    with ``check_same_thread=True``, some ODBC drivers, etc.), the call sites
    in ``backend/dependencies.py::get_mb_client`` and the Huey tasks that build
    a client (``backend/tasks/identity_matching_tasks.py``,
    ``artist_linking_tasks.py``, ``cache_fill_tasks.py`` and the enrichment and
    credit-backfill tasks) must be revisited — either by pinning the client to
    a single thread, or by constructing a fresh client per thread.
    """

    def __init__(
        self,
        cache_repo: MusicBrainzCacheRepository,
        ttl_days: int = _CACHE_TTL_DAYS,
        transport: httpx.BaseTransport | None = None,
        wait_turn: WaitTurn | None = None,
        *,
        observer: RetryAfterObserver | None = None,
        endpoint: MbEndpoint = MUSICBRAINZ_ORG,
    ) -> None:
        self._cache = cache_repo
        self._ttl_days = ttl_days
        self._endpoint = endpoint
        # ``wait_turn`` is a test seam; production paces on the machine-wide clock, and an
        # unpaced endpoint takes no turn (AUD-R108).
        if wait_turn is not None:
            self._wait_turn = wait_turn
        else:
            self._wait_turn = mb_clock.wait_turn if endpoint.paced else _no_turn
        # Told of each Retry-After heard (AUD-R105); a view shares its client's.
        self._observer = observer if observer is not None else LOGGED_RETRY_AFTER
        # ``transport`` is a test seam (httpx.MockTransport); production leaves
        # it None so the client's own settings, redirects included, apply.
        self._http = httpx.Client(
            headers={"User-Agent": _USER_AGENT, "Accept": "application/json"},
            timeout=endpoint.timeout_s,
            transport=transport,
            # A merged MBID answers 301 to the surviving entity; follow it so
            # the lookup returns that entity instead of failing every run.
            follow_redirects=True,
        )
        # Per-instance request counters; callers may snapshot these around a
        # phase to emit summary metrics (cache hit ratio, live-API volume).
        # Incremented across all methods uniformly.
        self.cache_hits: int = 0
        self.live_fetches: int = 0
        # Every HTTP attempt, a retry and a refused one included (phase 4.1 PR 2b, D9): what a
        # fill run reports as its requests.
        self.requests_sent: int = 0

    def __enter__(self) -> MusicBrainzApiClient:
        return self

    @property
    def endpoint(self) -> MbEndpoint:
        """Where this client's requests go, and the rules of that place (AUD-R108)."""
        return self._endpoint

    def with_attempts(
        self, attempts: int, *, cadence_s: float | None = None
    ) -> MusicBrainzApiClient:
        """A view of this client whose calls stop after *attempts* tries (phase 4.1 PR 2b, D10).

        The view shares this client's cache, HTTP client and clock (AUD-R102's one door), and
        leaves this client as it was: ``_fetch``'s own decorator keeps its 3 tries for every
        other caller. The view's counters start from 0. Closing the client closes the view.

        Given *cadence_s*, the view takes its turns on the clock at that pace instead of the
        clock's 1.1 s (the cache fill's ``pace_seconds``, AUD-R097; back at 1.1 s since 4.1 D23);
        this client and every other caller keep 1.1 s. One view carries both: ``_fetch`` is bound
        to the view, so views don't chain. The cadence applies to a paced endpoint only: a view on
        an unpaced one takes no turn at any cadence (AUD-R108).
        """
        view = copy.copy(self)
        decorated: Any = type(self)._fetch  # tenacity's wrapper; retry_with copies its policy
        fetch = decorated.retry_with(stop=stop_after_attempt(attempts))
        view._fetch = functools.partial(fetch, view)  # type: ignore[method-assign]
        if cadence_s is not None and self._endpoint.paced:
            view._wait_turn = _turn_at_pace(self._wait_turn, cadence_s)
        view.cache_hits = 0
        view.live_fetches = 0
        view.requests_sent = 0
        return view

    def __exit__(self, *_: object) -> None:
        self._http.close()

    def _cache_write(
        self,
        *,
        cache_key: str,
        entity_type: str,
        entity_mbid: str,
        response_data: dict[str, Any],
        ttl_days: int | None = None,
    ) -> None:
        """Build a MusicBrainzCache row, persist it, and emit a DEBUG log.

        Factored out so every cache-write site emits the same observable
        event (`mb_cache_set`) without copy-pasting the construction block.
        *ttl_days*, when given, replaces the client's TTL for this row.
        """
        entry = self._cache_entry(
            cache_key=cache_key,
            entity_type=entity_type,
            entity_mbid=entity_mbid,
            response_data=response_data,
            ttl_days=ttl_days,
        )
        self._cache.set(entry)
        logger.debug(
            "mb_cache_set",
            cache_key=cache_key,
            entity_type=entity_type,
            expires_at=entry.expires_at.isoformat(),
        )

    def _cache_entry(
        self,
        *,
        cache_key: str,
        entity_type: str,
        entity_mbid: str,
        response_data: dict[str, Any],
        ttl_days: int | None = None,
    ) -> MusicBrainzCache:
        """A row this client answered: kept *ttl_days* (the client's TTL when None), its
        ``source`` the endpoint's name (AUD-R108)."""
        now = datetime.now(tz=UTC)
        return MusicBrainzCache(
            id=uuid4(),
            cache_key=cache_key,
            entity_type=entity_type,
            entity_mbid=entity_mbid,
            response_data=response_data,
            cached_at=now,
            expires_at=now + timedelta(days=self._ttl_days if ttl_days is None else ttl_days),
            source=self._endpoint.name,
        )

    def _search_ttl_days(self, hits: Sequence[object]) -> int | None:
        """The TTL of a routed search's answer (AUD-R108): the endpoint's for an empty one where
        it keeps empties apart (the local index lags the database), else the client's."""
        return self._endpoint.empty_ttl_days if not hits else None

    @retry(
        retry=retry_if_exception(_is_transient_mb_error),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=30),
        reraise=True,
    )
    def _fetch(self, url: str, params: dict[str, str]) -> httpx.Response:
        """Rate-limited HTTP GET; raises HTTPStatusError on any non-2xx response.

        Decorated with tenacity retry: up to 3 attempts with exponential backoff
        (2–30s) on transient errors (429, 5xx).  Non-transient errors (e.g. 404)
        are re-raised immediately without retrying. Every answer's Retry-After is
        obeyed through the clock's hold (AUD-R105), which each try's turn waits out. An unpaced
        endpoint's answer (AUD-R108) is never heard that way: the hold is the website's.

        Raises:
            MusicBrainzHoldError: the hold is longer than a turn waits out, met at the
                turn (no request), or asked for by this 429 or 5xx (no second try).
        """
        # Pre-fetch debug log: if a request hangs at the rate limiter or in the
        # HTTP call, the post-call info logs never fire. Emitting here makes
        # the in-flight request visible in a DEBUG trail without spamming INFO.
        logger.debug("mb_api_fetch_start", url=url, params=params)
        self._wait_turn()
        self.requests_sent += 1
        response = self._http.get(url, params=params)
        in_force = self._heed_retry_after(response) if self._endpoint.paced else None
        if (
            in_force is not None
            and in_force.too_long
            and _is_transient_status(response.status_code)
        ):
            raise MusicBrainzHoldError(in_force.until)
        response.raise_for_status()
        return response

    def _heed_retry_after(self, response: httpx.Response) -> mb_clock.Hold | None:
        """Hold the machine-wide clock until the time the answer's Retry-After asks for, and
        report what was heard; the hold in force after (``None`` when no header, or none)."""
        value = response.headers.get("Retry-After")
        if value is None:
            return None
        asked = until_of(value, mb_clock.now())
        in_force = mb_clock.hold(asked) if asked is not None else mb_clock.held()
        self._observer.heard(
            RetryAfterHeard(
                status=response.status_code,
                value=value,
                asked=asked,
                held_until=None if in_force is None else in_force.until,
            )
        )
        return in_force

    def search_artist(self, name: str) -> list[MbArtistResult]:
        """Search MusicBrainz for artists matching name.

        Results are cached in the local MusicBrainz cache as a transparent
        read-through side-effect. This is intentional (cache-aside pattern).
        """
        cache_key = f"artist-search:{name.lower()}"

        cached_entry = self._cache.get(cache_key)
        if cached_entry is not None:
            self.cache_hits += 1
            logger.debug("mb_cache_hit", cache_key=cache_key)
            return cast(list[MbArtistResult], cached_entry.response_data.get("artists", []))

        self.live_fetches += 1
        response = self._fetch(
            f"{self._endpoint.base_url}/artist/",
            {"query": name, "fmt": "json", "limit": "10"},
        )
        response_payload: dict[str, object] = response.json()

        self._cache_write(
            cache_key=cache_key,
            entity_type="artist-search",
            entity_mbid="",
            response_data=dict(response_payload),
        )

        artists = cast(list[MbArtistResult], response_payload.get("artists", []))
        logger.info("mb_api_search", name=name, results=len(artists))
        return artists

    def search_recording(self, artist_mbid: str, title: str, limit: int = 10) -> list[MbRecording]:
        """Search MusicBrainz for recordings by artist MBID and title.

        Results are cached in the local MusicBrainz cache as a transparent
        read-through side-effect. This is intentional (cache-aside pattern).
        """
        cache_key = recording_search_key(artist_mbid, title, limit)

        cached_entry = self._cache.get(cache_key)
        if cached_entry is not None:
            self.cache_hits += 1
            logger.debug("mb_cache_hit", cache_key=cache_key)
            return cast(list[MbRecording], cached_entry.response_data.get("recordings", []))

        self.live_fetches += 1
        response = self._fetch(
            f"{self._endpoint.base_url}/recording/",
            {
                "query": (
                    f'arid:{_lucene_escape(artist_mbid)} AND recording:"{_lucene_escape(title)}"'
                ),
                "fmt": "json",
                "limit": str(limit),
            },
        )
        response_payload: dict[str, object] = response.json()
        recordings = cast(list[MbRecording], response_payload.get("recordings", []))

        self._cache_write(
            cache_key=cache_key,
            entity_type="recording-search",
            entity_mbid="",
            response_data=dict(response_payload),
            ttl_days=self._search_ttl_days(recordings),
        )

        logger.info(
            "mb_api_search_recording",
            artist_mbid=artist_mbid,
            title=title,
            results=len(recordings),
        )
        return recordings

    def search_recordings_by_name_title(
        self, name_words: Sequence[str], title: str
    ) -> MbNameTitleResult:
        """Search recordings by a name's words and a title (phase 4.1, S2; C46).

        Every name word is required, so "QUEEN/DAVID BOWIE" never ranks David Bowie's own live
        takes first (the probe's lesson). With no name words (a name of only initials or stop
        words, E5) the title is searched alone and the entry says ``title_only``. The entry keeps
        the hit count and each hit's score and whole credit; an empty result is cached too (E2).
        Which words to send is the caller's call: every one given is required.
        """
        cache_key = name_title_key(name_words, title)
        cached_entry = self._cache.get(cache_key)
        if cached_entry is not None:
            self.cache_hits += 1
            logger.debug("mb_cache_hit", cache_key=cache_key)
            return cast(MbNameTitleResult, cached_entry.response_data)

        self.live_fetches += 1
        response = self._fetch(
            f"{self._endpoint.base_url}/recording/",
            {
                "query": _name_title_query(name_words, title),
                "fmt": "json",
                "limit": str(_NAME_TITLE_LIMIT),
            },
        )
        payload: dict[str, Any] = response.json()
        hits = cast(list[dict[str, Any]], payload.get("recordings", []))
        result: MbNameTitleResult = {
            "count": int(payload.get("count", len(hits))),
            "title_only": not name_words,
            "recordings": [_slim_name_title_hit(hit) for hit in hits],
        }
        self._cache_write(
            cache_key=cache_key,
            entity_type="recording-name-title",
            entity_mbid="",
            response_data=dict(result),
            ttl_days=self._search_ttl_days(hits),
        )
        logger.info(
            "mb_api_search_name_title",
            words=len(name_words),
            title=title,
            count=result["count"],
        )
        return result

    def search_recordings_by_mbids(self, mbids: Sequence[str]) -> dict[str, MbRecording]:
        """Fetch many recordings by MBID, up to 100 per search request.

        Each recording that comes back is cached under its own key, so a
        batch only requests MBIDs not seen before. MBIDs MusicBrainz no
        longer answers to (merged or deleted) and malformed ones are absent
        from the result; callers fall back to a direct lookup for those.
        Search results carry artist credits, length and releases, but no
        work relations.
        """
        return self._search_by_mbids(_RECORDINGS, mbids)

    def search_artists_by_mbids(
        self, mbids: Sequence[str], *, on_progress: Progress | None = None
    ) -> dict[str, MbArtist]:
        """Fetch many artists by MBID, up to 100 per search request.

        Found-only: an MBID the index does not know (merged, deleted) or a
        malformed one is absent from the result; callers fall back to
        ``lookup_artist``, which follows merges. ``on_progress(i, total, mbid)``
        fires once per distinct well-formed MBID: first for every cache hit
        (input order), then for each request's MBIDs as soon as that request has landed.
        """
        return self._search_by_mbids(_ARTISTS, mbids, on_progress=on_progress)

    def search_artist_aliases_by_mbids(self, mbids: Sequence[str]) -> dict[str, list[MbAlias]]:
        """Each artist's MusicBrainz aliases, up to 100 artists per search request (phase 4.1,
        D3), cached under ``artist-aliases:{mbid}``.

        Found-only: an MBID the index does not know (merged, deleted) is cached as unknown and
        left out; a malformed one is dropped. An artist with no aliases maps to ``[]``.
        """
        found = self._search_by_mbids(_ARTIST_ALIASES, mbids)
        return {mbid: entry["aliases"] for mbid, entry in found.items()}

    def lookup_recordings(
        self, mbids: Sequence[str], *, on_progress: Progress | None = None
    ) -> dict[str, MbRecording | None]:
        """Look up each distinct recording by MBID, one request each (via the cache).

        Unlike ``search_artists_by_mbids`` (found-only), a 404 is stored as ``None`` so
        the caller knows it was asked; only a transient failure omits the key, and the
        caller then retries it live. ``on_progress(i, total, mbid)`` fires once per
        MBID, after its lookup, whatever the outcome.
        """
        distinct = list(dict.fromkeys(mbids))
        result: dict[str, MbRecording | None] = {}
        for index, mbid in enumerate(distinct, start=1):
            try:
                result[mbid] = self.lookup_recording(mbid)
            except httpx.HTTPError as exc:
                logger.warning("mb_lookup_recordings_omitted", mbid=mbid, error=str(exc))
            if on_progress is not None:
                on_progress(index, len(distinct), mbid)
        return result

    def _search_by_mbids[T](
        self,
        entity: _SearchableEntity[T],
        mbids: Sequence[str],
        *,
        on_progress: Progress | None = None,
    ) -> dict[str, T]:
        """Search one entity type by MBID, ``_SEARCH_BATCH_SIZE`` per request, via the cache.

        ``on_progress(i, total, mbid)`` fires per distinct well-formed MBID: cache hits
        first, then each request's MBIDs right after that request's cache write.
        """
        wanted = _well_formed(entity.path, mbids)
        if not wanted:
            return {}
        total = len(wanted)
        done = 0

        def advance(mbid: str) -> None:
            nonlocal done
            done += 1
            if on_progress is not None:
                on_progress(done, total, mbid)

        found: dict[str, T] = {}
        misses: list[str] = []
        cached = self._cache.get_many([f"{entity.key_prefix}:{m.value}" for m in wanted])
        for mbid in wanted:
            entry = cached.get(f"{entity.key_prefix}:{mbid.value}")
            if entry is None:
                misses.append(mbid.value)
                continue
            self.cache_hits += 1
            # A negative entry means the search index has no such MBID
            # (merged or deleted); keep it out of the result without asking.
            if not entry.response_data.get(_NOT_IN_INDEX):
                found[mbid.value] = cast(T, entry.response_data)
            advance(mbid.value)

        for start in range(0, len(misses), _SEARCH_BATCH_SIZE):
            batch = misses[start : start + _SEARCH_BATCH_SIZE]
            self.live_fetches += 1
            response = self._fetch(
                f"{self._endpoint.base_url}/{entity.path}/",
                {
                    "query": f"{entity.id_field}:(" + " OR ".join(batch) + ")",
                    "fmt": "json",
                    "limit": str(_SEARCH_BATCH_SIZE),
                },
            )
            payload: dict[str, object] = response.json()
            hits = cast(list[dict[str, Any]], payload.get(f"{entity.path}s", []))
            asked = set(batch)
            for hit in hits:
                hit_id = hit.get("id")
                if hit_id and hit_id in asked:
                    found[hit_id] = entity.slim(cast(T, hit))
            # One write per batch: the hits, plus (where the entity asks for it)
            # a negative entry for every MBID the index did not know so it is
            # not asked again.
            entries = [
                self._cache_entry(
                    cache_key=f"{entity.key_prefix}:{mbid}",
                    entity_type=entity.entity_type,
                    entity_mbid=mbid,
                    response_data=(
                        dict(cast(dict[str, Any], found[mbid]))
                        if mbid in found
                        else {_NOT_IN_INDEX: True}
                    ),
                )
                for mbid in batch
                if mbid in found or entity.negative_cache
            ]
            if entries:
                self._cache.set_many(entries)
            logger.info(
                "mb_api_search_by_mbids",
                entity=entity.path,
                asked=len(batch),
                found=len(hits),
            )
            for mbid_value in batch:
                advance(mbid_value)
        return found

    def lookup_release(self, mbid: str) -> MbRelease | None:
        """Fetch a release by MBID with its recordings, artist-credits and release-groups.

        ``recording-level-rels+work-rels`` makes each track's recording carry its
        ``relations`` (the ``performance`` work link) — without both, a release
        lookup returns recordings with no relations at all.

        Results are cached in the local MusicBrainz cache as a transparent
        read-through side-effect. This is intentional (cache-aside pattern).
        """
        cache_key = f"release:{mbid}"

        cached_entry = self._cache.get(cache_key)
        if cached_entry is not None:
            self.cache_hits += 1
            logger.debug("mb_cache_hit", cache_key=cache_key)
            return cast(MbRelease, cached_entry.response_data)

        self.live_fetches += 1
        try:
            response = self._fetch(
                f"{self._endpoint.base_url}/release/{mbid}",
                {
                    "fmt": "json",
                    "inc": "recordings+artist-credits+release-groups"
                    "+recording-level-rels+work-rels",
                },
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                logger.info("mb_release_not_found", mbid=mbid)
                return None
            raise

        release = cast(MbRelease, response.json())

        self._cache_write(
            cache_key=cache_key,
            entity_type="release",
            entity_mbid=mbid,
            response_data=dict(release),
        )

        logger.info("mb_api_lookup_release", mbid=mbid)
        return release

    def lookup_release_for_links(self, mbid: str) -> MbRelease | None:
        """``lookup_release`` for the cache fill's work-link tail (phase 4.1, S2, E2): a release
        MusicBrainz answers 404 for is remembered under ``release-missing:{mbid}`` and not asked
        again. A cached release answers first. ``lookup_release`` itself still caches no 404:
        enrichment reads ``release:`` rows and must never meet a marker there.
        """
        cached_release = self._cache.get(f"release:{mbid}")
        if cached_release is not None:
            self.cache_hits += 1
            return cast(MbRelease, cached_release.response_data)
        missing_key = f"release-missing:{mbid}"
        if self._cache.get(missing_key) is not None:
            self.cache_hits += 1
            logger.debug("mb_cache_hit", cache_key=missing_key)
            return None

        release = self.lookup_release(mbid)
        if release is None:
            self._cache_write(
                cache_key=missing_key,
                entity_type="release-missing",
                entity_mbid=mbid,
                response_data={"status": 404},
            )
        return release

    def lookup_recording(self, mbid: str) -> MbRecording | None:
        """Fetch a recording by MBID, including artist-credits and work relations.

        Results are cached in the local MusicBrainz cache as a transparent
        read-through side-effect. This is intentional (cache-aside pattern).
        """
        cache_key = f"recording:{mbid}"

        cached_entry = self._cache.get(cache_key)
        if cached_entry is not None:
            self.cache_hits += 1
            logger.debug("mb_cache_hit", cache_key=cache_key)
            return cast(MbRecording, cached_entry.response_data)

        self.live_fetches += 1
        try:
            response = self._fetch(
                f"{self._endpoint.base_url}/recording/{mbid}",
                {"fmt": "json", "inc": "artist-credits+work-rels"},
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                logger.info("mb_recording_not_found", mbid=mbid)
                return None
            raise

        recording = cast(MbRecording, response.json())

        self._cache_write(
            cache_key=cache_key,
            entity_type="recording",
            entity_mbid=mbid,
            response_data=dict(recording),
        )

        logger.info("mb_api_lookup_recording", mbid=mbid)
        return recording

    def lookup_artist(self, mbid: str) -> MbArtist | None:
        """Fetch an artist by MBID, slimmed to the shape the batch search caches.

        Cache-aside read-through — identical pattern to lookup_recording.
        `url-rels` is intentionally omitted: MbArtist does not surface it and no
        downstream code reads it, so including it would bloat cache rows for no
        benefit.

        404 responses are NOT cached: repeated calls for an unknown MBID will
        hit the API each time. Callers in hot loops should dedupe seen-missing
        MBIDs themselves to avoid rate-limiter thrash.
        """
        cache_key = f"artist:{mbid}"

        cached_entry = self._cache.get(cache_key)
        if cached_entry is not None:
            self.cache_hits += 1
            logger.debug("mb_cache_hit", cache_key=cache_key)
            return cast(MbArtist, cached_entry.response_data)

        self.live_fetches += 1
        try:
            response = self._fetch(
                f"{self._endpoint.base_url}/artist/{mbid}",
                {"fmt": "json"},
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                logger.info("mb_artist_not_found", mbid=mbid)
                return None
            raise

        artist = _slim_artist(cast(MbArtist, response.json()))

        self._cache_write(
            cache_key=cache_key,
            entity_type="artist",
            entity_mbid=mbid,
            response_data=dict(artist),
        )

        logger.info("mb_api_lookup_artist", mbid=mbid)
        return artist
