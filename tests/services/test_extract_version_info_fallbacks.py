"""The order in which ``extract_version_info`` tries its version descriptors (issue #315).

Its contract: parenthetical or bracketed tags first, then a dash-separated suffix, then an
embedded remix pattern, then the library's ``_ALTLEN-<n>`` suffix, and last the raw title as
ORIGINAL. Each title below carries the evidence for one rule, plus a competing descriptor
wherever two rules could claim it, so that a changed order changes the answer.

A descriptor nobody recognises never reaches ``extract_version_info``: the helpers behind the
first two stages only hand over a descriptor that ``classify_version_descriptor`` knows, and
every embedded pattern names a known one (``test_every_embedded_keyword_is_classified``). So
its three "still UNKNOWN" fall-throughs are defensive; what a user sees for an unknown
descriptor is asserted here instead: the title is left whole and the next rule is tried.
"""

from __future__ import annotations

import pytest

from backend.domain.enums import VersionType
from backend.services.normalization import extract_version_info


@pytest.mark.parametrize(
    ("raw_title", "base_title", "version_type"),
    [
        # Stage 1: a parenthetical or bracketed tag.
        pytest.param("Kiss (Live)", "Kiss", VersionType.LIVE, id="parenthetical"),
        pytest.param("Kiss [Demo]", "Kiss", VersionType.DEMO, id="bracketed"),
        pytest.param("Kiss (Live) [Remix]", "Kiss", VersionType.LIVE, id="leftmost-tag-classifies"),
        pytest.param(
            "Kiss - Acoustic (Live)", "Kiss - Acoustic", VersionType.LIVE, id="tag-beats-dash"
        ),
        pytest.param(
            "Kiss (Live) Remix", "Kiss Remix", VersionType.LIVE, id="tag-beats-embedded-remix"
        ),
        # Stage 2: a dash-separated suffix.
        pytest.param("Kiss - Radio Edit", "Kiss", VersionType.RADIO_EDIT, id="dash"),
        pytest.param(
            "Kiss (Purple Rain) - Radio Edit",
            "Kiss (Purple Rain)",
            VersionType.RADIO_EDIT,
            id="unknown-parenthetical-then-dash",
        ),
        pytest.param("Kiss - Live Remix", "Kiss", VersionType.LIVE, id="dash-beats-embedded-remix"),
        # Stage 3: an embedded remix.
        pytest.param("Kiss Club Mix", "Kiss", VersionType.REMIX, id="embedded-remix"),
        pytest.param(
            "Kiss (Purple Rain) Club Mix",
            "Kiss (Purple Rain)",
            VersionType.REMIX,
            id="unknown-parenthetical-then-embedded-remix",
        ),
        # Stage 4: the library's _ALTLEN suffix, when nothing else claims the title.
        pytest.param("Kiss_ALTLEN-2", "Kiss", VersionType.REMIX, id="altlen-alone"),
        pytest.param(
            "Kiss (Purple Rain) - Prince_ALTLEN-2",
            "Kiss (Purple Rain) - Prince",
            VersionType.REMIX,
            id="unknown-descriptors-then-altlen",
        ),
        pytest.param("Kiss (Live)_ALTLEN-2", "Kiss", VersionType.LIVE, id="tag-beats-altlen"),
        pytest.param("Kiss - Demo_ALTLEN-2", "Kiss", VersionType.DEMO, id="dash-beats-altlen"),
        pytest.param(
            "Kiss Instrumental_ALTLEN-2",
            "Kiss",
            VersionType.INSTRUMENTAL,
            id="embedded-descriptor-beats-altlen",
        ),
        # Stage 5: nothing to extract.
        pytest.param("Kiss", "Kiss", VersionType.ORIGINAL, id="no-descriptor"),
        pytest.param(
            "Kiss  (Purple Rain) - Prince",
            "Kiss  (Purple Rain) - Prince",
            VersionType.ORIGINAL,
            id="unknown-descriptors-leave-the-raw-title-untouched",
        ),
    ],
)
def test_each_rule_claims_the_title_in_order(
    raw_title: str, base_title: str, version_type: VersionType
) -> None:
    assert extract_version_info(raw_title) == (base_title, version_type)


@pytest.mark.parametrize(
    ("keyword", "version_type"),
    [
        ("Extended Mix", VersionType.REMIX),
        ("Club Mix", VersionType.REMIX),
        ("Acoustic Mix", VersionType.ACOUSTIC),
        ("Dub Mix", VersionType.REMIX),
        ("Instrumental", VersionType.INSTRUMENTAL),
        ("Remix", VersionType.REMIX),
        ("Dub", VersionType.REMIX),
    ],
)
def test_every_embedded_keyword_is_classified(keyword: str, version_type: VersionType) -> None:
    # The embedded patterns and the classifier are separate tables. A keyword added to the
    # first and not the second would silently leave the descriptor in the title.
    assert extract_version_info(f"Kiss {keyword}") == ("Kiss", version_type)
