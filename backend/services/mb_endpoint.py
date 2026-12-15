"""Where a MusicBrainz client's requests go, and the rules of that place (AUD-R108).

``MusicBrainzApiClient`` takes one ``MbEndpoint``. The default, ``MUSICBRAINZ_ORG``, is the website,
so every caller that names none builds the client it always had. ``local_endpoint`` is Lance's
local search service, which answers the same JSON: no turn on the machine-wide clock and no
Retry-After hold (both protect musicbrainz.org alone), a longer timeout for a search that wakes
Solr, and empty answers kept one weekly index refresh.

An unpaced endpoint must be on this machine, so a typo in ``.env`` can never aim unpaced requests
at musicbrainz.org or anyone else's server.
"""

from __future__ import annotations

from dataclasses import dataclass

from backend.config import is_on_this_machine
from backend.domain.system import MUSICBRAINZ_ORG_SOURCE

LOCAL_TIMEOUT_S = 60.0
"""The first search after a Solr restart can take 20 s or more, and tenacity retries no timeout."""

LOCAL_EMPTY_TTL_DAYS = 7
"""The local index can be 1-2 weeks behind the database: an empty answer is asked again after one
weekly refresh."""


@dataclass(frozen=True)
class MbEndpoint:
    """A MusicBrainz web service: its base URL (``.../ws/2``, no trailing slash), the client's
    timeout, whether its requests are paced (a turn on ``mb_clock`` and its Retry-After holding
    that clock, which always go together), how many days an empty search answer is kept (None:
    the client's own TTL), and its name, which each cache row it answers records."""

    base_url: str
    timeout_s: float
    paced: bool
    empty_ttl_days: int | None
    name: str

    def __post_init__(self) -> None:
        if not self.paced and not is_on_this_machine(self.base_url):
            raise ValueError(
                f"an unpaced MusicBrainz endpoint must be on this machine (a loopback http or"
                f" https URL), not {self.base_url!r}"
            )


MUSICBRAINZ_ORG = MbEndpoint(
    base_url="https://musicbrainz.org/ws/2",
    timeout_s=30.0,
    paced=True,
    empty_ttl_days=None,
    name=MUSICBRAINZ_ORG_SOURCE,
)
"""The website: every request paced, every Retry-After obeyed (AUD-R102, AUD-R105)."""


def local_endpoint(base_url: str) -> MbEndpoint:
    """The local search service at *base_url*: unpaced, a 60 s timeout, empty answers kept 7 days.

    Raises:
        ValueError: *base_url* is not a loopback http(s) URL ("this machine").
    """
    return MbEndpoint(
        base_url=base_url.rstrip("/"),
        timeout_s=LOCAL_TIMEOUT_S,
        paced=False,
        empty_ttl_days=LOCAL_EMPTY_TTL_DAYS,
        name="local",
    )
