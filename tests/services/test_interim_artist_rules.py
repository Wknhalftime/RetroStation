"""The interim artist matcher (artist model phase 1c, SPEC S4, E3, E7; C35, AUD-R038), retired
in phase 4.3 (PR 1, SPEC S8, D7).

Between phases 1 and 4 the old artist matcher linked a log name automatically only on a score
of 95 or more, or on an exact name that pointed at exactly one artist, and suggested the rest.
Phase 4.3 retired that matcher: the linker is the artist stage (D1), and its suggestions are
phase 4.2's cases (test_linker_writes_evidence.py, test_linker_held_and_waiting.py). The
hold-backs the interim rules added (C19's rejected pair, a name decided meanwhile) hold on the
linker too (test_linker_writes_evidence.py, test_linker_always_on.py), down to the case
test_refusals_do_not_cascade's second half proved: when the rejected pair is the best target,
the other suggestions are still written and the name waits with LINK_SUGGESTED.

What stays of 1c here is the floor: ``MIN_PRESENTATION_SCORE`` rose from 50 to 56, as songs,
and the linker's suggestions carry it.
"""

from __future__ import annotations

from backend.services import matching_constants as mc

# --- the floor ------------------------------------------------------------------------------------


def test_the_artist_floor_is_56_as_songs() -> None:
    assert mc.MIN_PRESENTATION_SCORE == 56 == mc.SONG_MIN_PRESENTATION_SCORE
