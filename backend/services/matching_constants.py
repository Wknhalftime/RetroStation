"""Single source of truth for matcher scoring thresholds.

All strategies and the router's triage computation import from here. Never
redeclare any of these values elsewhere; never copy-paste their literals into
inline checks. One is defined lower down and only re-exported here:
SONG_NAME_LOOKUP_LIMIT lives in backend.domain.matching, so the repositories (a lower
layer than the services) can read it too.
"""

from backend.domain.matching import SONG_NAME_LOOKUP_LIMIT as SONG_NAME_LOOKUP_LIMIT

MB_AUTO_LINK_SCORE: int = 95
MB_SCORE_GAP: int = 10
# The artist floor: the linker's suggestions are scored here (`linker_service.SUGGESTION_SCORE`).
# The songs' 56 from artist model phase 1c (C35, AUD-R038), so nothing under 56 is shown.
MIN_PRESENTATION_SCORE: int = 56
# At most this many suggested links per log name, best first (C35; `LogNameLinkService`).
MAX_ARTIST_SUGGESTIONS: int = 3
# Song matching only (AUD-R022 D6). A song whose best candidate scores under this (and does not
# auto-match) is auto_rejected; the router's song triage starts "needs_attention" here. Songs
# have no mid-band (D12), and MIN_PRESENTATION_SCORE is the artist linker's.
SONG_MIN_PRESENTATION_SCORE: int = 56
# V11.1's strong-match score in trial mode (AUD-R100), in place of strong_match_threshold: with
# an MB_SCORE_GAP lead over a real competitor, V11.1 auto-matches a song from here.
V11_STRONG_MATCH_SCORE: int = 85
# Song matching's MusicBrainz cut-off (AUD-R028, D16): after this many consecutive transient
# recording-search failures, one run stops calling MusicBrainz and defers the songs that need it.
SONG_MB_FAILURE_CUTOFF: int = 5
# Triage boundary: identities with confidence ≥ this render as "quick_review".
# Below this (but ≥ SONG_MIN_PRESENTATION_SCORE) they render as "needs_attention".
QUICK_REVIEW_MIN_SCORE: int = 65
