"""The cases of SongCandidateRepository, shared by the fake and Pg tests (artist model phase 4.3
PR 2a, SPEC S1, E2; C16, C31, M33; AUD-R040, AUD-R121).

``candidates_for(name)`` is the one song-candidate rule's read (C31): every file a line of the
log name may match, each once, with ``link_groups``, the merge root (M33) of every active link
of the name that reaches the file. An empty ``link_groups`` means the file is a candidate by
name only.

- The same-name part (C16, as today): the PRESENT files whose ``normalized_artist_name`` is the
  name's, at most ``SONG_NAME_LOOKUP_LIMIT``, whatever their tags.
- The link part (C31), uncapped, any file status (as Step A today): for each ACTIVE link of the
  name (a suggested or rejected link reaches nothing; another name's links are not this
  name's), its artist's merge group (root and every member). A file is reached by tag (its
  ``artist_mbid`` or ``album_artist_mbid`` is a member's MBID) or by credit (a performance of
  its work credits a member, by artist id, or by MBID on a credit with no artist id).

``linked_groups(name)`` is the port's second read: one entry per ACTIVE link, in Tier 1's link
order (manual first, then the strongest, then the oldest; unless a case says otherwise its links
are automatic, strongest first), each with the link's artist, its merge root and the current
MBIDs of every member of the group (the root's first, then the members' by artist id; a member
with no MBID adds none). Step B searches those MBIDs, its reach check asks about them, and a
tie's shown file is the first link's whose group reaches a tied file (contract.md:178-182).

Each case is data: catalog artists (by label, with an MBID or none), the name's links, merges,
files and credits, what ``candidates_for`` returns as {file label: frozenset of the link
groups' root labels}, and what ``linked_groups`` returns as GroupSpecs (labels). The log name
is NAME; a file "under the name" carries its spelling. A case's ``other_links`` are held by a
second log name, OTHER_NAME (seeded only when the case has some): what they reach is that
name's, never NAME's.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

NAME = "the cure"
OTHER_NAME = "the cure tribute"
# When a link given no ``created_at`` is made on the fakes; PostgreSQL stamps it at seed time.
T0 = datetime(2026, 12, 1, tzinfo=UTC)
HOUR = timedelta(hours=1)


@dataclass(frozen=True)
class ArtistSpec:
    mbid: str | None


@dataclass(frozen=True)
class LinkSpec:
    """A link of the name. By default automatic, with strength ``100 - n`` for the case's n-th
    link (strongest first); ``origin`` is a ``LogNameLinkOrigin`` value."""

    artist: str
    state: str = "active"
    origin: str = "automatic"
    strength: int | None = None
    created_at: datetime | None = None

    def strength_at(self, n: int) -> int:
        """The link's strength as the case's n-th link."""
        return 100 - n if self.strength is None else self.strength


@dataclass(frozen=True)
class MergeSpec:
    artist: str
    primary: str


@dataclass(frozen=True)
class FileSpec:
    artist_name: str = NAME
    artist_mbid: str | None = None
    album_artist_mbid: str | None = None
    work: str | None = None
    missing: bool = False


@dataclass(frozen=True)
class CreditSpec:
    """A performance of *work* crediting *artist* (by its id, with its MBID unless *mbid* is
    given), or only *mbid* (a credit with no artist id)."""

    work: str
    artist: str | None = None
    mbid: str | None = None


@dataclass(frozen=True)
class GroupSpec:
    """One entry of ``linked_groups``: the link's artist, its root, the group's MBIDs."""

    artist: str
    root: str
    mbids: tuple[str, ...]


@dataclass(frozen=True)
class CandidateCase:
    files: dict[str, FileSpec]
    expected: dict[str, frozenset[str]]
    artists: dict[str, ArtistSpec] = field(default_factory=dict)
    links: tuple[LinkSpec, ...] = ()
    merges: tuple[MergeSpec, ...] = ()
    credits: tuple[CreditSpec, ...] = ()
    groups: tuple[GroupSpec, ...] = ()
    other_links: tuple[LinkSpec, ...] = ()


NONE: frozenset[str] = frozenset()
CURE = {"cure": ArtistSpec(mbid="mb-cure")}
ANOTHER_NAMES_LINK = "another_names_link_reaches_nothing_for_this_name"

CANDIDATE_CASES: dict[str, CandidateCase] = {
    "no_link_same_name_files_only": CandidateCase(
        files={
            "mine": FileSpec(),
            "tagged": FileSpec(artist_mbid="mb-anyone"),
            "theirs": FileSpec(artist_name=OTHER_NAME),
            "gone": FileSpec(missing=True),
        },
        expected={"mine": NONE, "tagged": NONE},
    ),
    "a_link_reaches_a_file_tagged_with_its_mbid_under_another_name": CandidateCase(
        artists=CURE,
        links=(LinkSpec("cure"),),
        files={"other_spelling": FileSpec(artist_name="cure, the", artist_mbid="mb-cure")},
        expected={"other_spelling": frozenset({"cure"})},
        groups=(GroupSpec("cure", "cure", ("mb-cure",)),),
    ),
    "a_link_reaches_a_file_by_its_album_artist_mbid": CandidateCase(
        artists=CURE,
        links=(LinkSpec("cure"),),
        files={"compilation": FileSpec(artist_name="various", album_artist_mbid="mb-cure")},
        expected={"compilation": frozenset({"cure"})},
        groups=(GroupSpec("cure", "cure", ("mb-cure",)),),
    ),
    "a_same_name_file_the_link_reaches_is_listed_once_with_its_group": CandidateCase(
        artists=CURE,
        links=(LinkSpec("cure"),),
        files={"both": FileSpec(artist_mbid="mb-cure"), "name_only": FileSpec()},
        expected={"both": frozenset({"cure"}), "name_only": NONE},
        groups=(GroupSpec("cure", "cure", ("mb-cure",)),),
    ),
    "a_suggested_or_rejected_link_reaches_nothing": CandidateCase(
        artists={"maybe": ArtistSpec("mb-maybe"), "no": ArtistSpec("mb-no")},
        links=(LinkSpec("maybe", state="suggested"), LinkSpec("no", state="rejected")),
        files={
            "a": FileSpec(artist_name="x", artist_mbid="mb-maybe"),
            "b": FileSpec(artist_name="y", artist_mbid="mb-no"),
        },
        expected={},
    ),
    "an_untagged_file_under_another_name_is_not_reached": CandidateCase(
        artists=CURE,
        links=(LinkSpec("cure"),),
        files={"stranger": FileSpec(artist_name="cure, the")},
        expected={},
        groups=(GroupSpec("cure", "cure", ("mb-cure",)),),
    ),
    "a_link_reaches_a_file_whose_work_credits_its_artist": CandidateCase(
        artists=CURE,
        links=(LinkSpec("cure"),),
        files={"credited": FileSpec(artist_name="robert smith", work="w-lovesong")},
        credits=(CreditSpec(work="w-lovesong", artist="cure"),),
        expected={"credited": frozenset({"cure"})},
        groups=(GroupSpec("cure", "cure", ("mb-cure",)),),
    ),
    "a_credit_by_mbid_alone_reaches_too": CandidateCase(
        artists=CURE,
        links=(LinkSpec("cure"),),
        files={"credited": FileSpec(artist_name="robert smith", work="w-lovesong")},
        credits=(CreditSpec(work="w-lovesong", mbid="mb-cure"),),
        expected={"credited": frozenset({"cure"})},
        groups=(GroupSpec("cure", "cure", ("mb-cure",)),),
    ),
    "a_name_only_artist_reaches_by_credit_not_by_tag": CandidateCase(
        artists={"local": ArtistSpec(mbid=None)},
        links=(LinkSpec("local"),),
        files={
            "credited": FileSpec(artist_name="someone", work="w-1"),
            "untagged": FileSpec(artist_name="someone else"),
        },
        credits=(CreditSpec(work="w-1", artist="local"),),
        expected={"credited": frozenset({"local"})},
        groups=(GroupSpec("local", "local", ()),),
    ),
    "a_merged_artist_reaches_through_every_member_and_names_the_root": CandidateCase(
        artists={"root": ArtistSpec("mb-root"), "member": ArtistSpec("mb-member")},
        links=(LinkSpec("member"),),
        merges=(MergeSpec(artist="member", primary="root"),),
        files={
            "by_root": FileSpec(artist_name="a", artist_mbid="mb-root"),
            "by_member": FileSpec(artist_name="b", artist_mbid="mb-member"),
        },
        expected={"by_root": frozenset({"root"}), "by_member": frozenset({"root"})},
        groups=(GroupSpec("member", "root", ("mb-root", "mb-member")),),
    ),
    "two_links_two_groups": CandidateCase(
        artists={"jt": ArtistSpec("mb-jt"), "onj": ArtistSpec("mb-onj")},
        links=(LinkSpec("jt"), LinkSpec("onj")),
        files={
            "his": FileSpec(artist_name="john travolta", artist_mbid="mb-jt"),
            "hers": FileSpec(artist_name="olivia newton-john", artist_mbid="mb-onj"),
            "duet": FileSpec(
                artist_name="john travolta & olivia newton-john",
                artist_mbid="mb-jt",
                album_artist_mbid="mb-onj",
            ),
        },
        expected={
            "his": frozenset({"jt"}),
            "hers": frozenset({"onj"}),
            "duet": frozenset({"jt", "onj"}),
        },
        groups=(GroupSpec("jt", "jt", ("mb-jt",)), GroupSpec("onj", "onj", ("mb-onj",))),
    ),
    "two_links_into_one_merge_group_are_one_group": CandidateCase(
        artists={"root": ArtistSpec("mb-root"), "member": ArtistSpec("mb-member")},
        links=(LinkSpec("root"), LinkSpec("member")),
        merges=(MergeSpec(artist="member", primary="root"),),
        files={"tagged": FileSpec(artist_name="a", artist_mbid="mb-member")},
        expected={"tagged": frozenset({"root"})},
        groups=(
            GroupSpec("root", "root", ("mb-root", "mb-member")),
            GroupSpec("member", "root", ("mb-root", "mb-member")),
        ),
    ),
    # The link part takes any file status: a missing file the link reaches, by tag or by
    # credit, is a candidate with the link's group. A missing same-name file the link also
    # reaches is left out of the same-name part (present only) but reached by the link part.
    "a_link_reaches_missing_files_too": CandidateCase(
        artists=CURE,
        links=(LinkSpec("cure"),),
        files={
            "gone_tagged": FileSpec(artist_name="cure, the", artist_mbid="mb-cure", missing=True),
            "gone_credited": FileSpec(artist_name="robert smith", work="w-lovesong", missing=True),
            "gone_same_name_tagged": FileSpec(artist_mbid="mb-cure", missing=True),
        },
        credits=(CreditSpec(work="w-lovesong", artist="cure"),),
        expected={
            "gone_tagged": frozenset({"cure"}),
            "gone_credited": frozenset({"cure"}),
            "gone_same_name_tagged": frozenset({"cure"}),
        },
        groups=(GroupSpec("cure", "cure", ("mb-cure",)),),
    ),
    # A second log name holds its own ACTIVE link to another artist: the files that link
    # reaches, by tag or by credit, are not NAME's candidates, and it adds no group to NAME's.
    ANOTHER_NAMES_LINK: CandidateCase(
        artists={"cure": ArtistSpec("mb-cure"), "smiths": ArtistSpec("mb-smiths")},
        links=(LinkSpec("cure"),),
        other_links=(LinkSpec("smiths"),),
        files={
            "ours": FileSpec(artist_name="cure, the", artist_mbid="mb-cure"),
            "theirs": FileSpec(artist_name="the smiths", artist_mbid="mb-smiths"),
            "their_credit": FileSpec(artist_name="morrissey", work="w-ask"),
        },
        credits=(CreditSpec(work="w-ask", artist="smiths"),),
        expected={"ours": frozenset({"cure"})},
        groups=(GroupSpec("cure", "cure", ("mb-cure",)),),
    ),
    # Link order (contract.md:178-182, :305-306): from origin, strength and created_at, never
    # from the order the links were added or their artists' ids. In each case the link that
    # must come first is added second and its artist's id sorts last.
    "a_manual_link_comes_first_though_weaker_and_newer": CandidateCase(
        artists={"jt": ArtistSpec("mb-jt"), "onj": ArtistSpec("mb-onj")},
        links=(
            LinkSpec("jt", strength=100, created_at=T0 - HOUR),
            LinkSpec("onj", origin="manual", strength=40, created_at=T0),
        ),
        files={},
        expected={},
        groups=(GroupSpec("onj", "onj", ("mb-onj",)), GroupSpec("jt", "jt", ("mb-jt",))),
    ),
    "the_stronger_automatic_link_comes_first_though_newer": CandidateCase(
        artists={"jt": ArtistSpec("mb-jt"), "onj": ArtistSpec("mb-onj")},
        links=(
            LinkSpec("jt", strength=60, created_at=T0 - HOUR),
            LinkSpec("onj", strength=90, created_at=T0),
        ),
        files={},
        expected={},
        groups=(GroupSpec("onj", "onj", ("mb-onj",)), GroupSpec("jt", "jt", ("mb-jt",))),
    ),
    "of_two_equal_automatic_links_the_older_comes_first": CandidateCase(
        artists={"jt": ArtistSpec("mb-jt"), "onj": ArtistSpec("mb-onj")},
        links=(
            LinkSpec("jt", strength=80, created_at=T0),
            LinkSpec("onj", strength=80, created_at=T0 - HOUR),
        ),
        files={},
        expected={},
        groups=(GroupSpec("onj", "onj", ("mb-onj",)), GroupSpec("jt", "jt", ("mb-jt",))),
    ),
    # A credit naming a merge member by artist id reaches the file, with the root's group
    # (contract.md:188-194), though the link is to the root and the file is under no name.
    # The credit carries an MBID outside the group ("mb-elsewhere"), so only the member's
    # artist id can reach it: a build that matches credit artist ids only against the link's
    # own artist fails here, even if it also matches a credit's MBID whatever its artist id.
    "a_credit_naming_a_merge_member_reaches_with_the_root": CandidateCase(
        artists={"root": ArtistSpec("mb-root"), "member": ArtistSpec("mb-member")},
        links=(LinkSpec("root"),),
        merges=(MergeSpec(artist="member", primary="root"),),
        files={"credited": FileSpec(artist_name="x", work="w-1")},
        credits=(CreditSpec(work="w-1", artist="member", mbid="mb-elsewhere"),),
        expected={"credited": frozenset({"root"})},
        groups=(GroupSpec("root", "root", ("mb-root", "mb-member")),),
    ),
    # MBID reach applies only on a credit with no artist id (contract.md:193-194): a credit
    # naming another artist by id reaches nothing, though it carries the linked MBID.
    # Guard on the stub base: the Pg stub's [] and the base mask (no link part) already give
    # "not reached"; it catches a build whose credit MBID match ignores artist_id. On the stub
    # only the Pg test_linked_groups run fails for this case, for the missing cure group.
    "a_credit_naming_another_artist_does_not_reach_by_its_mbid": CandidateCase(
        artists={"cure": ArtistSpec("mb-cure"), "other": ArtistSpec("mb-other")},
        links=(LinkSpec("cure"),),
        files={"credited": FileSpec(artist_name="x", work="w-1")},
        credits=(CreditSpec(work="w-1", artist="other", mbid="mb-cure"),),
        expected={},
        groups=(GroupSpec("cure", "cure", ("mb-cure",)),),
    ),
    # The group's MBIDs: the root's, then the members' by artist id (contract.md:176), not by
    # MBID and not in the order the members were added or merged ("m-b" is added first; its
    # MBID sorts first).
    "a_groups_member_mbids_come_by_artist_id": CandidateCase(
        artists={
            "root": ArtistSpec("mb-root"),
            "m-b": ArtistSpec("mb-a"),
            "m-a": ArtistSpec("mb-z"),
        },
        links=(LinkSpec("root"),),
        merges=(MergeSpec(artist="m-b", primary="root"), MergeSpec(artist="m-a", primary="root")),
        files={},
        expected={},
        groups=(GroupSpec("root", "root", ("mb-root", "mb-z", "mb-a")),),
    ),
}

# What OTHER_NAME's own read returns in ANOTHER_NAMES_LINK: its link's files, with its group
# (OTHER_NAME has no same-name file there). It shows the second name's link is seeded.
OTHER_NAME_EXPECTED: dict[str, frozenset[str]] = {
    "theirs": frozenset({"smiths"}),
    "their_credit": frozenset({"smiths"}),
}
