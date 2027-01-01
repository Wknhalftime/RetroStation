from __future__ import annotations

from enum import StrEnum


class MatchStatus(StrEnum):
    PENDING = "pending"
    AUTO_MATCHED = "auto_matched"
    NEEDS_REVIEW = "needs_review"
    MANUAL_MATCHED = "manual_matched"
    AUTO_REJECTED = "auto_rejected"
    MANUAL_REJECTED = "manual_rejected"


class MatchTier(StrEnum):
    MUSICBRAINZ_ID_EXACT = "musicbrainz_id_exact"
    MUSICBRAINZ_ID_SEARCH = "musicbrainz_id_search"
    LOCAL_FILE_FUZZY = "local_file_fuzzy"
    NORMALIZATION = "normalization"
    VECTOR = "vector"
    MUSICBRAINZ_API = "musicbrainz_api"
    MANUAL = "manual"
    UNCLASSIFIED = "unclassified"
    EVIDENCE = "evidence"  # evidence linking's link or suggestion (phase 4.2 S4)


class TargetType(StrEnum):
    ARTIST = "artist"
    WORK = "work"
    RECORDING = "recording"
    LIBRARY_FILE = "library_file"


class VersionType(StrEnum):
    ORIGINAL = "original"
    LIVE = "live"
    REMASTER = "remaster"
    REMIX = "remix"
    RADIO_EDIT = "radio_edit"
    DEMO = "demo"
    ACOUSTIC = "acoustic"
    EXTENDED = "extended"
    INSTRUMENTAL = "instrumental"
    EXPLICIT = "explicit"
    CLEAN = "clean"
    COVER = "cover"
    EDITION = "edition"
    ALTERNATE = "alternate"
    A_CAPPELLA = "a_cappella"
    FORMAT = "format"
    UNKNOWN = "unknown"
    OTHER = "other"


class EnrichmentStatus(StrEnum):
    PENDING = "pending"
    CATEGORIZED = "categorized"
    ENRICHED = "enriched"
    FAILED = "failed"
    SKIPPED = "skipped"


class FileStatus(StrEnum):
    PRESENT = "present"
    MISSING = "missing"
    DELETED = "deleted"


class ReleaseType(StrEnum):
    ALBUM = "album"
    SINGLE = "single"
    EP = "ep"
    COMPILATION = "compilation"
    LIVE = "live"
    BROADCAST = "broadcast"
    OTHER = "other"


class ReleaseStatus(StrEnum):
    OFFICIAL = "official"
    PROMOTION = "promotion"
    BOOTLEG = "bootleg"
    PSEUDO_RELEASE = "pseudo-release"


class SelectionMethod(StrEnum):
    AUTO = "auto"
    MANUAL = "manual"


class CatalogSource(StrEnum):
    LOCAL = "local"
    MUSICBRAINZ = "musicbrainz"


class ArtistLinkOutcome(StrEnum):
    """What the local-artist linker decided for one catalog artist (AUD-R026, spec D15)."""

    LINKED = "linked"  # the artist took the MBID its own files' tags carry
    AMBIGUOUS = "ambiguous"  # two or more tagged MBIDs carry the artist's name
    TAG_MISMATCH = "tag_mismatch"  # the tags name other artists (a collaboration, an alias)
    SPECIAL_PURPOSE = "special_purpose"  # the tags name only MusicBrainz placeholders
    DUPLICATE = "duplicate"  # another catalog artist already holds the MBID
    NO_EVIDENCE = "no_evidence"  # no well-formed artist-MBID tag on a present file


class LogNameLinkState(StrEnum):
    """Where a log name's link to an artist stands (C30, AUD-R035)."""

    ACTIVE = "active"  # the name is linked to the artist
    SUGGESTED = "suggested"  # a candidate the curator has not decided
    REJECTED = "rejected"  # unlinked or replaced, and remembered so it is never re-added (C19)


class LogNameLinkOrigin(StrEnum):
    """Who wrote a log name's link (C30, AUD-R035)."""

    AUTOMATIC = "automatic"  # the artist matcher
    MANUAL = "manual"  # the curator, in the Resolution Center
    ONE_TIME_PASS = "one_time_pass"  # 4.4's add-only pass, dropped: never written (AUD-R124)
    LEGACY = "legacy"  # copied from an artist row of matches by migration 0044


class PlaceholderSource(StrEnum):
    """Who put a log name on the not-an-artist list, ``log_name_placeholders`` (C7, phase 1c)."""

    MIGRATION = "migration"  # migration 0045's seed: the five station names
    CURATOR = "curator"  # the Resolution Center's Not an artist


class CreditRole(StrEnum):
    """A credited artist's role (C44): a main performer, or one the credit features."""

    MAIN = "main"
    FEATURED = "featured"


class TaskType(StrEnum):
    SCAN = "scan"
    LIBRARY_ENRICHMENT = "library_enrichment"
    MB_ENRICHMENT = "mb_enrichment"
    ARTIST_LINKING = "artist_linking"  # AUD-R026 D15: local artists gain MusicBrainz IDs
    INGESTION = "ingestion"
    RULES_APPLY = "rules_apply"
    MATCHING = "matching"
    MATCHING_RECHECK = "matching_recheck"  # AUD-R022 D1: the targeted re-check
    M3U_EXPORT = "m3u_export"
    HASH_BACKFILL = "hash_backfill"
    CUE_ANALYSIS = "cue_analysis"  # D89: the cue run's "cues ready X of Y"
    STREAM_RESOURCES = "stream_resources"  # D90: the streaming cost meter's one row
    ARTIST_CREDITS_BACKFILL = "artist_credits_backfill"  # phase 2a S3: run once
    PERFORMANCES_BUILD = "performances_build"  # phase 3a S2: run once
    WORK_ARTIST_CREDITS = "work_artist_credits"  # phase 3b D1: run once
    CREDIT_PICK_PROPOSALS = "credit_pick_proposals"  # phase 3a S8: re-runnable
    MB_CACHE_FILL = "mb_cache_fill"  # phase 4.1 S3: one row per batch of a fill run
    NAMES_RECHECK = "names_recheck"  # phase 4.1 S7: a re-check of the names a fill tier filled


class FillTier(StrEnum):
    """The cache fill's tiers, in the order a run works through them (phase 4.1 S3)."""

    PAYOFF = "payoff"
    C68 = "c68"
    C18 = "c18"
    CONFIRMATIONS = "confirmations"
    WORK_LINKS = "work_links"  # PR 3's release lookups (S5), before the tail (D13)
    TAIL = "tail"
    ALIASES = "aliases"


class FillEnd(StrEnum):
    """How a cache fill run ended, on its last row (phase 4.1 PR 2b, D10's 4b)."""

    DONE = "done"  # no capped work left
    CUT_OFF = "cut_off"  # five transient failures in a row (E1, D8)
    TIME = "time"  # its 2 hours were up with work left, or would be after a pause (D11, D12, D19)
    HELD = "held"  # MusicBrainz asked us to wait past the limit (AUD-R105): held_until says when


class LinkKind(StrEnum):
    """What evidence linking decides for one performer of a log name (phase 4.2 S1, C1)."""

    LINK = "link"  # two independent signals agree, or the owned-song anchor (C67)
    SUGGEST = "suggest"  # one signal
    REVIEW = "review"  # candidates in conflict (M14, D1)
    WAIT = "wait"  # nothing links and a needed search isn't cached (E1); no performer


class LinkSignal(StrEnum):
    """The evidence a link decision rests on (phase 4.2 S1); the harness counts links by it."""

    ANCHOR = "anchor"  # the name covers every word and the library holds a played title (C67)
    NAME = "name"  # the name explains a word (C2)
    LIBRARY_TITLE = "library_title"  # a played title a present file of the credit holds
    MUSICBRAINZ_TITLE = "musicbrainz_title"  # a cached name + title search votes for it (D1)
    RARE_TITLE = "rare_title"  # a title one act holds locally (C8)


class LinkCheckSource(StrEnum):
    """Why a link is in Link check's sample (phase 4.2 S7; D3, D8)."""

    RANDOM = "random"  # a name drawn at random, toward the 200
    SWEEP_MADE = "sweep_made"  # a link to an artist 2a's sweep made, beside the 200


class LinkLabel(StrEnum):
    """A label's verdict on a sampled link (phase 4.2 S7)."""

    RIGHT = "right"
    WRONG = "wrong"


class LabelledBy(StrEnum):
    """Who labelled a sampled link (phase 4.2 S7; D6, C23)."""

    CLAUDE = "claude"
    LANCE = "lance"


class ArtistNameSource(StrEnum):
    """Where an artist's name came from (C43). A log spelling has none: it is refused."""

    MUSICBRAINZ_NAME = "musicbrainz_name"
    MUSICBRAINZ_ALIAS = "musicbrainz_alias"
    TAG = "tag"


class SuggestionReason(StrEnum):
    """Why the Library asks the curator to look at a name (phase 2a, C21; design 6.10)."""

    SHARED_NAME = "shared_name"  # the name holds several MBIDs (S14)
    DIFFERENT_ACTS = "different_acts"  # a stub took a name a name-only artist holds (S13, D2)


class SuggestionState(StrEnum):
    """What the curator made of a suggestion. A repeat of the suggestion never changes it (S14)."""

    OPEN = "open"
    ACCEPTED = "accepted"
    DISMISSED = "dismissed"


class RecheckScope(StrEnum):
    """What one matching re-check covers (AUD-R022 D1; spec 2026-10-05 §4.2)."""

    # Artists of files indexed or gone missing since the last re-check, and the names those files
    # reach through artists (AUD-R123).
    CHANGED = "changed"
    ALL = "all"  # every undecided artist and song (the Re-run Matching button)


class TaskStatus(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    TIMEOUT = "timeout"


# uppercase intentional: matches Python logging, structlog, and external sink conventions
class LogLevel(StrEnum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"


class LogCategory(StrEnum):
    SCAN = "scan"
    ENRICHMENT = "enrichment"
    INGESTION = "ingestion"
    MATCHING = "matching"
    RULES_APPLY = "rules_apply"
    M3U_EXPORT = "m3u_export"
    SYSTEM = "system"


class AudioHashKind(StrEnum):
    """How an audio fingerprint was taken; the prefix of its stored text."""

    FLAC_MD5 = "flac-md5"
    AUDIO_SHA256 = "audio-sha256"


# uppercase intentional: stable persisted keys for why a match is in NEEDS_REVIEW.
# Values are written to broadcast_artists.reason_code / track_identities.reason_code;
# do not rename — they are queried by telemetry and asserted in characterization tests.
class ReasonCode(StrEnum):
    LOW_CONFIDENCE = "LOW_CONFIDENCE"
    AMBIGUOUS_GAP = "AMBIGUOUS_GAP"
    DEFERRED_RETRY = "DEFERRED_RETRY"
    NO_CANDIDATES = "NO_CANDIDATES"
    NO_LOCAL_FILES = "NO_LOCAL_FILES"
    MB_SEARCH_INCONCLUSIVE = "MB_SEARCH_INCONCLUSIVE"
    MISSING_MATCH_RECORD = "MISSING_MATCH_RECORD"
    ORPHANED_IDENTITY = "ORPHANED_IDENTITY"
    # The curator rejected or unmatched the song (manual_rejected, parked until the next run),
    # or unmatched its artist (children back to needs_review).
    USER_UNMATCHED = "USER_UNMATCHED"
    # The matched library file was deleted from the Missing Files page (or by
    # the after-scan purge); the identity is back in review.
    LIBRARY_FILE_REMOVED = "LIBRARY_FILE_REMOVED"
    # Song matching's Step B could not reach MusicBrainz (AUD-R028, D16): the song is
    # deferred, and every re-check rewinds it. DEFERRED_RETRY is only on rows an older run's
    # artist cascade wrote (retired in phase 4.3, AUD-R116); the artist task's reset clears them.
    MB_UNAVAILABLE = "MB_UNAVAILABLE"
    # Trial mode (AUD-R100): today's title scorer and V11.1 differ in status or file. The song
    # is in review, or hidden (auto_rejected) when V11.1 alone hides it (AUD-R101); a song
    # both hide keeps today's reason.
    TITLE_SCORES_DISAGREE = "TITLE_SCORES_DISAGREE"
    # The artist matcher matched the log name to an artist whose link the curator rejected
    # (phase 1b S4, C19): the match is not written, the name waits in review, no cascade.
    LINK_REJECTED = "LINK_REJECTED"
    # The name has no active link and one or more suggested ones (phase 1c S3, S4; C35, C36):
    # the matcher's answer under 95, or a fuzzy link migration 0045 demoted (M22). No cascade.
    LINK_SUGGESTED = "LINK_SUGGESTED"
    # A matched name lost its last link and has no suggestion (phase 1c S1, S3).
    LINK_REMOVED = "LINK_REMOVED"
    # Evidence linking needs a name + title search the cache doesn't hold yet (phase 4.2 E1):
    # nothing is written but the status, no cascade; 4.1's next tier fills it, and a re-check
    # runs the name again.
    WAITING_FOR_MUSICBRAINZ = "WAITING_FOR_MUSICBRAINZ"
    # Song matching would auto-match the song by name and title, but its log name is
    # auto_rejected or manual_rejected: it is held for review instead (phase 4.3 R-1, Lance
    # 2026-12-24: "Hold for review", "Do the recommended"; AUD-R120). Written on a needs_review
    # song, which a re-check leaves in review while its name is not matched (sticky); a rewind
    # to pending (a manual match, the artist stage's rewind when it links the name (phase 4.3
    # PR 2a, D13; AUD-R121), or a re-check once the name is matched, one that reaches it through
    # an artist and the one a Merge or Unmerge queues included (AUD-R123)) clears it.
    NAME_REJECTED = "NAME_REJECTED"
    # A line with a rejected file on record would auto-match a file reached only through a
    # link: it goes to review with that file suggested instead (phase 4.3 PR 2a, D15(b);
    # Lance 2026-12-27: "Ask me first").
    REJECTED_FILE_ON_RECORD = "REJECTED_FILE_ON_RECORD"
    # A linked name's line would auto-match a file whose work holds no performance by the line's
    # act, or its credit cannot settle one by itself (a tie, or a title naming a version), and
    # the work's default is another act's: it goes to review instead (phase 4.3 PR 2b, SPEC S3,
    # E3, D6, D18; AUD-R122). M21: never another act's cover.
    NO_PERFORMANCE_BY_PERFORMER = "NO_PERFORMANCE_BY_PERFORMER"


class CascadeAction(StrEnum):
    """A whole-name decision that cascades to the name's lines (phase 1b, M24)."""

    REJECT = "reject"
    UNMATCH = "unmatch"


class PurgeMissingPolicy(StrEnum):
    """Setting library.purge_missing: whether a full scan deletes missing rows nothing replaces."""

    NEVER = "never"
    AFTER_SCAN = "after_scan"

    @classmethod
    def from_setting(cls, value: str | None) -> PurgeMissingPolicy:
        """The policy a stored value names; NEVER when unset or unknown (the safe default)."""
        return cls.AFTER_SCAN if value == cls.AFTER_SCAN.value else cls.NEVER
