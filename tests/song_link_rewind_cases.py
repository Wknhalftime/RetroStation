"""The cases of SongLinkRewindRepository, shared by the fake and Pg tests (artist model phase 4.3
PR 2a, SPEC D13, D15; AUD-R121).

D13: when the linker links a log name (the name is now auto_matched or manual_matched), the
name's songs that song matching left undecided go back to pending, in every playlist, so the
next identity stage decides them through the link. ``rewind_on_link(name)``:

- rewinds the name's ``needs_review`` and ``auto_rejected`` songs to ``pending``, tier, reason
  and detail cleared (a write command: it returns nothing);
- never touches a ``manual_rejected`` song (D15(a), Lance 2026-12-27: "Ask me first": a new
  link doesn't re-open a song Lance rejected), nor a decided or pending one;
- releases a song held for review because its name was rejected (needs_review / NAME_REJECTED,
  phase 4.3 R-1): the name is matched now, so Tier 1 decides it (the coordinator's ruling on
  ask 5, 2026-12-27: "Held songs (NAME_REJECTED) are released by the same rewind, everywhere").
  Every held case carries a standing suggestion (``suggested=True``: on PostgreSQL the song has
  a match row with a presentable score), so the cases pin only the release of a held line that
  is in the queue by its score, not only by its reason;
- never rewinds a line of a name on the not-an-artist list (phase 1c, C7), as
  ``rewind_undecided`` doesn't;
- touches no other name's songs.

``playlists_with_pending_songs(names)`` answers which playlists the artist task queues song
matching for after a link (the coordinator's ruling on ask 5): every playlist that plays a
pending song of one of those names, a listed name's line excepted. No names: none.

A review line in the queue only through its reason (a held NAME_REJECTED line, or a
LIBRARY_FILE_REMOVED one, with NO match row, e.g. its file deleted) is rewound like any other
(the coordinator's ruling on ask 6 of the lock request, 2026-12-27, T6: ``rewind_undecided``
already does this on a re-check today, so it is ruled, not open). The fake holds no match
rows, so on the fakes ``suggested`` changes nothing: the fake cannot tell the two kinds of
line apart, and only the Pg run seeds the suggestion.

Each case is data: the names (by label), their songs (by label, with the playlists, also by
label, that play them) and what the rewind of LINKED leaves. The linked name is matched when
the rewind runs, as it is in the stage.
"""

from __future__ import annotations

from dataclasses import dataclass, field

LINKED = "linked"
OTHER = "other"


@dataclass(frozen=True)
class NameSpec:
    status: str = "auto_matched"
    listed: bool = False


@dataclass(frozen=True)
class SongSpec:
    name: str = LINKED
    status: str = "pending"
    reason: str | None = None
    playlists: tuple[str, ...] = ("A",)
    # A standing suggestion: the Pg world gives the song a match row scoring 85.7 (the fake
    # holds none).
    suggested: bool = False


@dataclass(frozen=True)
class RewindCase:
    songs: dict[str, SongSpec]
    # Each song's (status, reason) after rewind_on_link(LINKED); a song left out is unchanged.
    after: dict[str, tuple[str, str | None]]
    names: dict[str, NameSpec] = field(
        default_factory=lambda: {LINKED: NameSpec(), OTHER: NameSpec(status="pending")}
    )


PENDING = ("pending", None)

REWIND_CASES: dict[str, RewindCase] = {
    "review_and_rejected_songs_reopen": RewindCase(
        songs={
            "low": SongSpec(status="needs_review", reason="LOW_CONFIDENCE"),
            "gap": SongSpec(status="needs_review", reason="AMBIGUOUS_GAP"),
            "none": SongSpec(status="auto_rejected", reason="NO_CANDIDATES"),
        },
        after={"low": PENDING, "gap": PENDING, "none": PENDING},
    ),
    "a_song_lance_rejected_stays_rejected": RewindCase(
        songs={"by_hand": SongSpec(status="manual_rejected", reason="USER_UNMATCHED")},
        after={},
    ),
    "a_legacy_rejection_with_no_reason_stays_rejected": RewindCase(
        songs={"legacy": SongSpec(status="manual_rejected", reason=None)},
        after={},
    ),
    "decided_and_pending_songs_stay": RewindCase(
        songs={
            "auto": SongSpec(status="auto_matched"),
            "manual": SongSpec(status="manual_matched"),
            "waiting": SongSpec(status="pending"),
        },
        after={},
    ),
    "a_held_song_is_released": RewindCase(
        songs={"held": SongSpec(status="needs_review", reason="NAME_REJECTED", suggested=True)},
        after={"held": PENDING},
    ),
    "a_held_song_is_released_under_a_manual_match_too": RewindCase(
        names={LINKED: NameSpec(status="manual_matched"), OTHER: NameSpec(status="pending")},
        songs={"held": SongSpec(status="needs_review", reason="NAME_REJECTED", suggested=True)},
        after={"held": PENDING},
    ),
    "reason_only_review_lines_are_rewound": RewindCase(
        songs={
            "held": SongSpec(status="needs_review", reason="NAME_REJECTED"),
            "file_gone": SongSpec(status="needs_review", reason="LIBRARY_FILE_REMOVED"),
        },
        after={"held": PENDING, "file_gone": PENDING},
    ),
    "the_rewind_is_name_wide": RewindCase(
        songs={
            "here": SongSpec(status="needs_review", reason="LOW_CONFIDENCE", playlists=("A",)),
            "there": SongSpec(status="auto_rejected", reason="NO_CANDIDATES", playlists=("B",)),
            "both": SongSpec(status="needs_review", reason="LOW_CONFIDENCE", playlists=("A", "B")),
            "unplayed": SongSpec(status="auto_rejected", reason="NO_CANDIDATES", playlists=()),
        },
        after={"here": PENDING, "there": PENDING, "both": PENDING, "unplayed": PENDING},
    ),
    "another_names_songs_are_untouched": RewindCase(
        songs={
            "mine": SongSpec(status="auto_rejected", reason="NO_CANDIDATES"),
            "theirs": SongSpec(name=OTHER, status="auto_rejected", reason="NO_CANDIDATES"),
            "theirs_held": SongSpec(
                name=OTHER, status="needs_review", reason="NAME_REJECTED", suggested=True
            ),
        },
        after={"mine": PENDING},
    ),
    "a_listed_names_lines_are_never_rewound": RewindCase(
        names={LINKED: NameSpec(listed=True), OTHER: NameSpec(status="pending")},
        songs={
            "low": SongSpec(status="needs_review", reason="LOW_CONFIDENCE"),
            "none": SongSpec(status="auto_rejected", reason="NO_CANDIDATES"),
        },
        after={},
    ),
}


@dataclass(frozen=True)
class PlaylistsCase:
    songs: dict[str, SongSpec]
    asked: tuple[str, ...]
    expected: frozenset[str]
    names: dict[str, NameSpec] = field(
        default_factory=lambda: {LINKED: NameSpec(), OTHER: NameSpec(status="pending")}
    )


PLAYLIST_CASES: dict[str, PlaylistsCase] = {
    "every_playlist_playing_a_pending_song": PlaylistsCase(
        songs={
            "one": SongSpec(playlists=("A", "B")),
            "two": SongSpec(playlists=("C",)),
        },
        asked=(LINKED,),
        expected=frozenset({"A", "B", "C"}),
    ),
    "only_pending_songs_count": PlaylistsCase(
        songs={
            "waiting": SongSpec(playlists=("A",)),
            "matched": SongSpec(status="auto_matched", playlists=("B",)),
            "review": SongSpec(status="needs_review", reason="LOW_CONFIDENCE", playlists=("C",)),
            "rejected": SongSpec(status="manual_rejected", playlists=("D",)),
        },
        asked=(LINKED,),
        expected=frozenset({"A"}),
    ),
    "only_the_names_asked": PlaylistsCase(
        songs={
            "mine": SongSpec(playlists=("A",)),
            "theirs": SongSpec(name=OTHER, playlists=("B",)),
        },
        asked=(LINKED,),
        expected=frozenset({"A"}),
    ),
    "several_names": PlaylistsCase(
        songs={
            "mine": SongSpec(playlists=("A",)),
            "theirs": SongSpec(name=OTHER, playlists=("A", "B")),
        },
        asked=(LINKED, OTHER),
        expected=frozenset({"A", "B"}),
    ),
    "no_names_no_playlists": PlaylistsCase(
        songs={"mine": SongSpec(playlists=("A",))},
        asked=(),
        expected=frozenset(),
    ),
    "a_listed_names_pending_line_is_no_work": PlaylistsCase(
        names={LINKED: NameSpec(listed=True), OTHER: NameSpec(status="pending")},
        songs={"mine": SongSpec(playlists=("A",))},
        asked=(LINKED,),
        expected=frozenset(),
    ),
}
