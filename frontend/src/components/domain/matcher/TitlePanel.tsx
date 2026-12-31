import { useEffect, useState } from "react";
import {
  AlertTriangle,
  Ban,
  CheckCircle2,
  ChevronRight,
  Circle,
  CircleCheck,
  CircleSlash,
  Clock,
} from "lucide-react";
import { useResolveIdentity, useUnmatchIdentity } from "@/api/matcher";
import { cn } from "@/lib/utils";
import type { QueueArtist, QueueIdentity, TriageBucket } from "@/lib/schemas/matcher";

interface TitlePanelProps {
  artist: QueueArtist | null;
  onFileSearch: (identityId: string) => void;
}

// ---------------------------------------------------------------------------
// Pure helpers (colocated — small enough not to warrant their own files)
// ---------------------------------------------------------------------------

const REVIEW_STATUSES = new Set(["pending", "needs_review"]);
const MATCHED_STATUSES = new Set(["auto_matched", "manual_matched"]);

type ResolvedBuckets = { auto_matched: number; manual_matched: number };

// A needs_review item whose best guess is below the 56% song floor is a row from
// before the floor (the matcher now auto-rejects such songs, D6), or the song has
// no score at all (orphan, missing match record, deferred). Songs released by deleting
// a missing library file have no score either but must return to review (spec C2), as must
// a song held for review because its name is rejected once its file is deleted (phase 4.3
// R-1; Lance 2026-12-24: "Keep the hold"). Mirrors `likely` in the backend queue's
// _QUEUE_BUCKET_CTE.
const KEPT_WITHOUT_SCORE = new Set(["LIBRARY_FILE_REMOVED", "NAME_REJECTED"]);

// Held for review because its name is rejected (phase 4.3 R-1): shown under a name that is
// not matched. Mirrors the backend's sticky hold (_NOT_HELD).
function isHeldForNameReview(identity: QueueIdentity): boolean {
  return identity.match_status === "needs_review" && identity.reason_code === "NAME_REJECTED";
}

// Shown under a name that is not matched too: a song the curator matched by hand, so an
// Approve of a held song can be undone with Unmatch (Lance 2026-12-24: "Show approved ones
// too"). A rejected name with such a song stays listed, never likely, behind "Show N artists
// with no likely match" (the undo gap; Lance 2026-12-26: "Yes, in the fold"). Unmatch parks
// the song manual_rejected without that file, as it does under any name.
function isShownBeforeTheName(identity: QueueIdentity): boolean {
  return isHeldForNameReview(identity) || identity.match_status === "manual_matched";
}

// Out of review: the matcher found nothing worth showing (auto_rejected), the curator
// rejected the match and the song waits for the next run (manual_rejected, spec
// 2026-10-13 R2), or a needs_review song has no usable guess.
function isUnlikely(identity: QueueIdentity): boolean {
  if (!REVIEW_STATUSES.has(identity.match_status)) return true;
  return (
    identity.match_status === "needs_review" &&
    identity.triage_bucket === "blocked" &&
    !KEPT_WITHOUT_SCORE.has(identity.reason_code ?? "")
  );
}

// Each song lands in exactly one section; Resolved holds matched songs only (R5).
function partitionBySection(identities: QueueIdentity[]): {
  review: QueueIdentity[];
  unlikely: QueueIdentity[];
  resolved: QueueIdentity[];
} {
  const review: QueueIdentity[] = [];
  const unlikely: QueueIdentity[] = [];
  const resolved: QueueIdentity[] = [];
  for (const id of identities) {
    if (MATCHED_STATUSES.has(id.match_status)) resolved.push(id);
    else if (isUnlikely(id)) unlikely.push(id);
    else review.push(id);
  }
  return { review, unlikely, resolved };
}

const BUCKET_PRIORITY: Record<TriageBucket, number> = {
  quick_review: 0,
  needs_attention: 1,
  blocked: 2,
};

function sortReviewIdentities(items: QueueIdentity[]): QueueIdentity[] {
  // pending items have no score yet; they sort after needs_review within
  // their bucket so curators see actionable rows first.
  return [...items].sort((a, b) => {
    const ba = BUCKET_PRIORITY[a.triage_bucket];
    const bb = BUCKET_PRIORITY[b.triage_bucket];
    if (ba !== bb) return ba - bb;
    const isPendingA = a.match_status === "pending" ? 1 : 0;
    const isPendingB = b.match_status === "pending" ? 1 : 0;
    if (isPendingA !== isPendingB) return isPendingA - isPendingB;
    const sa = a.confidence_score ?? -Infinity;
    const sb = b.confidence_score ?? -Infinity;
    return sb - sa;
  });
}

function summariseResolved(items: QueueIdentity[]): ResolvedBuckets {
  const out: ResolvedBuckets = { auto_matched: 0, manual_matched: 0 };
  for (const id of items) {
    if (id.match_status === "auto_matched") out.auto_matched += 1;
    else if (id.match_status === "manual_matched") out.manual_matched += 1;
  }
  return out;
}

// Trim a posix/win path down to its filename so the muted file_path line
// doesn't dominate the card. Also serves as the title fallback when the
// library_files row has no track_title.
function basename(p: string): string {
  const slash = Math.max(p.lastIndexOf("/"), p.lastIndexOf("\\"));
  return slash >= 0 ? p.slice(slash + 1) : p;
}

// Persist disclosure state across reloads. Global key (not per-artist) so
// switching artists doesn't reset the curator's chosen mode.
const RESOLVED_COLLAPSED_KEY = "matcher.resolved.collapsed";

function readCollapsedPref(): boolean {
  if (typeof window === "undefined") return true;
  try {
    const raw = window.localStorage.getItem(RESOLVED_COLLAPSED_KEY);
    if (raw === null) return true; // default collapsed
    return raw === "true";
  } catch {
    return true;
  }
}

function useLocalStorageCollapsed(): [boolean, (next: boolean) => void] {
  const [collapsed, setCollapsed] = useState<boolean>(readCollapsedPref);
  useEffect(() => {
    try {
      window.localStorage.setItem(RESOLVED_COLLAPSED_KEY, collapsed ? "true" : "false");
    } catch {
      // ignore quota / privacy-mode errors; UI still works in-memory
    }
  }, [collapsed]);
  return [collapsed, setCollapsed];
}

// ---------------------------------------------------------------------------
// Bucket / status presentation
// ---------------------------------------------------------------------------

interface ReviewChip {
  border: string;
  chipBg: string;
  chipText: string;
  Icon: typeof CircleCheck;
  label: string;
}

function reviewChipFor(identity: QueueIdentity): ReviewChip {
  const score = identity.confidence_score;
  const scoreSuffix = score != null ? ` · ${score.toFixed(0)}%` : "";

  if (identity.match_status === "pending") {
    return {
      border: "border-l-blue-400",
      chipBg: "bg-blue-50",
      chipText: "text-blue-700",
      Icon: Clock,
      label: "Queued for matching",
    };
  }
  if (identity.match_status === "manual_rejected") {
    return {
      border: "border-l-gray-400",
      chipBg: "bg-gray-100",
      chipText: "text-gray-600",
      Icon: CircleSlash,
      label: "Rejected by you · waiting for re-match",
    };
  }
  switch (identity.triage_bucket) {
    case "quick_review":
      return {
        border: "border-l-emerald-500",
        chipBg: "bg-emerald-50",
        chipText: "text-emerald-700",
        Icon: CircleCheck,
        label: `Quick review${scoreSuffix}`,
      };
    case "needs_attention":
      return {
        border: "border-l-amber-500",
        chipBg: "bg-amber-50",
        chipText: "text-amber-700",
        Icon: AlertTriangle,
        label: `Needs attention${scoreSuffix}`,
      };
    case "blocked":
      return {
        border: "border-l-rose-500",
        chipBg: "bg-rose-50",
        chipText: "text-rose-700",
        Icon: Ban,
        label: blockedLabel(identity.reason_code, scoreSuffix),
      };
  }
}

function blockedLabel(reasonCode: string | null | undefined, scoreSuffix: string): string {
  switch (reasonCode) {
    case "LOW_CONFIDENCE":
      return `Likely not in library${scoreSuffix}`;
    case "NO_CANDIDATES":
    case "NO_LOCAL_FILES":
      return "Not in library";
    case null:
    case undefined:
    case "":
      return "Blocked";
    default:
      return `Blocked · ${reasonCode}`;
  }
}

// ---------------------------------------------------------------------------
// TitlePanel
// ---------------------------------------------------------------------------

export function TitlePanel({ artist, onFileSearch }: TitlePanelProps) {
  const resolveIdentity = useResolveIdentity();
  const unmatchIdentity = useUnmatchIdentity();
  const [resolvedCollapsed, setResolvedCollapsed] = useLocalStorageCollapsed();

  // Which of the name's songs are shown:
  // - All of them once the name is auto_matched / manual_matched, as ArtistPanel's
  //   isResolved: the queue's broadened CTE surfaces matched parents with review-needing
  //   children, which must not strand the curator on the "Resolve the artist first"
  //   placeholder.
  // - Under any other name, only its held songs and the songs matched by hand (phase 4.3 R-1,
  //   Lance 2026-12-24: "Hold for review", then "Do the recommended", then "Show approved ones
  //   too"). Song matching holds a song it would auto-match for review while the name is
  //   rejected (needs_review / NAME_REJECTED), and the song stays held after a re-check
  //   rewinds the name, until the curator decides it here or a re-check finds the name
  //   matched. Its card is the usual review card. An Approve lands it in Resolved, where
  //   Unmatch takes the match away (a rejected name stays listed, never likely, while one of
  //   its songs is matched by hand: the undo gap, Lance 2026-12-26: "Yes, in the fold"); a
  //   Reject takes it out of the panel. The
  //   name's other songs are not shown until the artist is resolved: the placeholder's line
  //   says so under the songs shown (or alone, with none). With no held song left, there is
  //   no Needs Review section: its empty text would say nothing is left to review while the
  //   artist is not resolved.
  const nameMatched =
    artist !== null &&
    (artist.match_status === "auto_matched" || artist.match_status === "manual_matched");
  const shownIdentities = (artist?.identities ?? []).filter(isShownBeforeTheName);
  const songsShown = nameMatched || shownIdentities.length > 0;
  const othersWaiting = !nameMatched && (artist?.identities ?? []).length > shownIdentities.length;

  if (!artist) {
    return (
      <div className="rounded-lg border border-gray-200 bg-white p-5">
        <p className="text-sm text-gray-400">Select an artist to view titles.</p>
      </div>
    );
  }

  if (!songsShown) {
    return (
      <div className="rounded-lg border border-gray-200 bg-white p-5">
        <p className="text-sm text-gray-500">Resolve the artist first before managing titles.</p>
      </div>
    );
  }

  const identities: QueueIdentity[] = nameMatched ? (artist.identities ?? []) : shownIdentities;
  const isPending = resolveIdentity.isPending || unmatchIdentity.isPending;
  const {
    review: reviewIdentities,
    unlikely: unlikelyIdentities,
    resolved: resolvedIdentities,
  } = partitionBySection(identities);
  const sortedReview = sortReviewIdentities(reviewIdentities);
  const sortedUnlikely = sortReviewIdentities(unlikelyIdentities);
  const resolvedSummary = summariseResolved(resolvedIdentities);
  const reviewShown = nameMatched || sortedReview.length > 0 || sortedUnlikely.length > 0;

  function handleApprove(identity: QueueIdentity) {
    if (!identity.proposed_match) return;
    resolveIdentity.mutate({
      id: identity.id,
      resolution: {
        match_status: "manual_matched",
        library_file_id: identity.proposed_match.library_file_id,
      },
    });
  }

  function handleReject(identity: QueueIdentity) {
    resolveIdentity.mutate({
      id: identity.id,
      // A review card rejects the suggestion it shows (spec D3); a matched row sends no file and
      // the server records the song's matched file(s).
      resolution: {
        match_status: "manual_rejected",
        library_file_id: identity.proposed_match?.library_file_id ?? null,
      },
    });
  }

  function handleUnmatch(identity: QueueIdentity) {
    unmatchIdentity.mutate({ id: identity.id });
  }

  if (identities.length === 0) {
    return (
      <div className="rounded-lg border border-gray-200 bg-white p-5">
        <p className="mb-3 text-xs font-medium uppercase tracking-wide text-gray-400">Titles (0)</p>
        <p className="text-sm text-gray-400">No identities for this artist.</p>
      </div>
    );
  }

  return (
    <div className="flex max-h-[70vh] min-h-0 flex-col rounded-lg border border-gray-200 bg-white">
      <div className="flex-1 overflow-y-auto px-5 py-4">
        {reviewShown && (
          <ReviewSection
            items={sortedReview}
            isPending={isPending}
            onApprove={handleApprove}
            onReject={handleReject}
            onFileSearch={onFileSearch}
            hasResolved={resolvedIdentities.length > 0}
            hasUnlikely={sortedUnlikely.length > 0}
          />
        )}

        {sortedUnlikely.length > 0 && (
          <UnlikelySection
            // Keyed by artist so each artist starts from its own default.
            key={artist.id}
            items={sortedUnlikely}
            defaultOpen={sortedReview.length === 0}
            isPending={isPending}
            onApprove={handleApprove}
            onReject={handleReject}
            onFileSearch={onFileSearch}
          />
        )}

        {resolvedIdentities.length > 0 && (
          <ResolvedSection
            items={resolvedIdentities}
            summary={resolvedSummary}
            collapsed={resolvedCollapsed}
            onToggle={() => setResolvedCollapsed(!resolvedCollapsed)}
            isPending={isPending}
            onReject={handleReject}
            onUnmatch={handleUnmatch}
          />
        )}

        {othersWaiting && (
          <p className="mt-4 text-sm text-gray-500">
            Resolve the artist first before managing its other titles.
          </p>
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Needs Review section
// ---------------------------------------------------------------------------

interface ReviewSectionProps {
  items: QueueIdentity[];
  isPending: boolean;
  onApprove: (id: QueueIdentity) => void;
  onReject: (id: QueueIdentity) => void;
  onFileSearch: (identityId: string) => void;
  hasResolved: boolean;
  hasUnlikely: boolean;
}

function emptyReviewMessage(hasResolved: boolean, hasUnlikely: boolean): string {
  if (hasUnlikely) return "No likely matches for this artist.";
  if (hasResolved) return "Nothing left to review for this artist. ✓";
  return "No identities for this artist.";
}

function ReviewSection({
  items,
  isPending,
  onApprove,
  onReject,
  onFileSearch,
  hasResolved,
  hasUnlikely,
}: ReviewSectionProps) {
  return (
    <section aria-labelledby="needs-review-heading">
      <header
        className={cn(
          "sticky top-0 z-10 -mx-5 -mt-4 mb-2 flex items-baseline justify-between border-b",
          "border-gray-100 bg-white/95 px-5 pb-2 pt-4 backdrop-blur"
        )}
      >
        <h3
          id="needs-review-heading"
          className="text-xs font-semibold uppercase tracking-wide text-gray-700"
        >
          Needs Review ({items.length})
        </h3>
        {items.length > 0 && (
          <span className="text-[11px] text-gray-400">Sorted by triage · confidence</span>
        )}
      </header>

      {items.length === 0 ? (
        <p className="py-4 text-sm text-gray-500">{emptyReviewMessage(hasResolved, hasUnlikely)}</p>
      ) : (
        <div className="space-y-2">
          {items.map((identity) => (
            <ReviewCard
              key={identity.id}
              identity={identity}
              isPending={isPending}
              onApprove={onApprove}
              onReject={onReject}
              onFileSearch={onFileSearch}
            />
          ))}
        </div>
      )}
    </section>
  );
}

interface ReviewCardProps {
  identity: QueueIdentity;
  isPending: boolean;
  onApprove: (id: QueueIdentity) => void;
  onReject: (id: QueueIdentity) => void;
  onFileSearch: (identityId: string) => void;
}

// The chip says these in words; printing the raw code would only repeat it.
const CODES_SAID_BY_CHIP = new Set(["USER_UNMATCHED"]);

// Reason codes said in words when the row has no detail of its own.
const SONG_REASON_LABELS: Record<string, string> = {
  // Phase 4.3 PR 2b (SPEC S3, D6, D18): the line's act has no recording of the work that plays
  // by itself (M21: never another act's cover).
  NO_PERFORMANCE_BY_PERFORMER: "No recording by this artist: check the performer",
};

function ReviewCard({ identity, isPending, onApprove, onReject, onFileSearch }: ReviewCardProps) {
  const chip = reviewChipFor(identity);
  const Icon = chip.Icon;
  // The bucket chip is the dominant signal; avoid double-encoding the same
  // info with the legacy MatchStatusBadge in the corner.
  const showApprove =
    identity.match_status === "needs_review" &&
    identity.triage_bucket !== "blocked" &&
    identity.proposed_match != null;

  // Build segments so "· Score" never appears as the first visible token
  // when match_tier is missing (regression guard from prior fix).
  const tierScoreSegments: string[] = [];
  if (identity.match_tier) tierScoreSegments.push(`Tier: ${identity.match_tier}`);
  if (identity.confidence_score != null) {
    tierScoreSegments.push(`Score: ${identity.confidence_score.toFixed(0)}%`);
  }
  const reasonText =
    identity.reason_detail ||
    SONG_REASON_LABELS[identity.reason_code ?? ""] ||
    (CODES_SAID_BY_CHIP.has(identity.reason_code ?? "") ? null : identity.reason_code);
  // Reject applies to a song in review; an out-of-review song's old suggestion is not
  // rejectable (the API answers 409).
  const canReject = identity.proposed_match != null && REVIEW_STATUSES.has(identity.match_status);

  return (
    <div
      className={cn(
        "rounded-md border-l-4 border border-gray-200 bg-white px-3 py-2 shadow-sm",
        chip.border
      )}
    >
      <div className="mb-2 flex items-start justify-between gap-2">
        <div className="min-w-0">
          <p className="truncate text-sm font-medium text-gray-800">{identity.original_title}</p>
          {tierScoreSegments.length > 0 && (
            <p className="text-xs text-gray-400">{tierScoreSegments.join(" · ")}</p>
          )}
          {reasonText && <p className="mt-1 text-xs text-amber-600">⚠ {reasonText}</p>}
        </div>
        <span
          className={cn(
            "inline-flex shrink-0 items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium",
            chip.chipBg,
            chip.chipText
          )}
        >
          <Icon className="h-3 w-3" aria-hidden="true" />
          {chip.label}
        </span>
      </div>

      {identity.proposed_match && (
        <div
          data-testid="proposed-match"
          className="mb-2 rounded border border-gray-200 bg-gray-50 px-2.5 py-1.5"
        >
          <p className="text-xs font-medium uppercase tracking-wide text-gray-400">
            Proposed match
          </p>
          <p className="truncate text-sm text-gray-800">
            {identity.proposed_match.track_title || basename(identity.proposed_match.file_path)}
          </p>
          {identity.proposed_match.release_title && (
            <p className="truncate text-xs text-gray-500">
              {identity.proposed_match.release_title}
            </p>
          )}
          <p className="truncate text-xs text-gray-400">
            via {identity.proposed_match.candidate_match_tier} · {identity.proposed_match.file_path}
          </p>
        </div>
      )}

      <div className="flex gap-2">
        {showApprove && (
          <button
            onClick={() => onApprove(identity)}
            disabled={isPending}
            className="rounded bg-green-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-green-700 disabled:opacity-50"
          >
            Approve
          </button>
        )}
        <button
          onClick={() => onFileSearch(identity.id)}
          disabled={isPending}
          className="rounded bg-blue-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-blue-700 disabled:opacity-50"
        >
          Find File
        </button>
        {canReject && (
          <button
            onClick={() => onReject(identity)}
            disabled={isPending}
            className="rounded border border-red-200 px-2.5 py-1 text-xs font-medium text-red-600 hover:bg-red-50 disabled:opacity-50"
          >
            Reject
          </button>
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// No likely match section (collapsible)
// ---------------------------------------------------------------------------

interface UnlikelySectionProps {
  items: QueueIdentity[];
  defaultOpen: boolean;
  isPending: boolean;
  onApprove: (id: QueueIdentity) => void;
  onReject: (id: QueueIdentity) => void;
  onFileSearch: (identityId: string) => void;
}

function UnlikelySection({
  items,
  defaultOpen,
  isPending,
  onApprove,
  onReject,
  onFileSearch,
}: UnlikelySectionProps) {
  const [open, setOpen] = useState(defaultOpen);
  const panelId = "unlikely-section-panel";

  return (
    <section className="mt-4" aria-labelledby="unlikely-heading">
      <header
        className={cn(
          "sticky top-0 z-10 -mx-5 border-y border-gray-100",
          "bg-white/95 backdrop-blur"
        )}
      >
        <button
          type="button"
          onClick={() => setOpen(!open)}
          aria-expanded={open}
          aria-controls={panelId}
          className="flex w-full items-baseline justify-between px-5 py-2 text-left hover:bg-gray-50"
        >
          <span className="flex items-baseline gap-2">
            <ChevronRight
              className={cn(
                "h-3.5 w-3.5 self-center text-gray-500 transition-transform motion-reduce:transition-none",
                open && "rotate-90"
              )}
              aria-hidden="true"
            />
            <h3
              id="unlikely-heading"
              className="text-xs font-semibold uppercase tracking-wide text-gray-700"
            >
              No likely match ({items.length})
            </h3>
          </span>
          <span className="text-[11px] text-gray-400">Probably not in your library</span>
        </button>
      </header>

      {open && (
        <div id={panelId} className="space-y-2 pt-2">
          {items.map((identity) => (
            <ReviewCard
              key={identity.id}
              identity={identity}
              isPending={isPending}
              onApprove={onApprove}
              onReject={onReject}
              onFileSearch={onFileSearch}
            />
          ))}
        </div>
      )}
    </section>
  );
}

// ---------------------------------------------------------------------------
// Resolved section (collapsible)
// ---------------------------------------------------------------------------

interface ResolvedSectionProps {
  items: QueueIdentity[];
  summary: ResolvedBuckets;
  collapsed: boolean;
  onToggle: () => void;
  isPending: boolean;
  onReject: (id: QueueIdentity) => void;
  onUnmatch: (id: QueueIdentity) => void;
}

function ResolvedSection({
  items,
  summary,
  collapsed,
  onToggle,
  isPending,
  onReject,
  onUnmatch,
}: ResolvedSectionProps) {
  // Build a muted breakdown shown in the header even when collapsed.
  const breakdownParts: string[] = [];
  if (summary.auto_matched) breakdownParts.push(`${summary.auto_matched} auto`);
  if (summary.manual_matched) breakdownParts.push(`${summary.manual_matched} manual`);
  const breakdown = breakdownParts.join(" · ");

  const panelId = "resolved-section-panel";

  return (
    <section className="mt-4" aria-labelledby="resolved-heading">
      <header
        className={cn(
          "sticky top-0 z-10 -mx-5 border-y border-gray-100",
          "bg-white/95 backdrop-blur"
        )}
      >
        <button
          type="button"
          onClick={onToggle}
          aria-expanded={!collapsed}
          aria-controls={panelId}
          className="flex w-full items-baseline justify-between px-5 py-2 text-left hover:bg-gray-50"
        >
          <span className="flex items-baseline gap-2">
            <ChevronRight
              className={cn(
                "h-3.5 w-3.5 self-center text-gray-500 transition-transform motion-reduce:transition-none",
                !collapsed && "rotate-90"
              )}
              aria-hidden="true"
            />
            <h3
              id="resolved-heading"
              className="text-xs font-semibold uppercase tracking-wide text-gray-700"
            >
              Resolved ({items.length})
            </h3>
          </span>
          {breakdown && <span className="text-[11px] text-gray-400">{breakdown}</span>}
        </button>
      </header>

      {!collapsed && (
        <div id={panelId} className="divide-y divide-gray-100">
          {items.map((identity) => (
            <ResolvedRow
              key={identity.id}
              identity={identity}
              isPending={isPending}
              onReject={onReject}
              onUnmatch={onUnmatch}
            />
          ))}
        </div>
      )}
    </section>
  );
}

interface ResolvedRowProps {
  identity: QueueIdentity;
  isPending: boolean;
  onReject: (id: QueueIdentity) => void;
  onUnmatch: (id: QueueIdentity) => void;
}

function ResolvedRow({ identity, isPending, onReject, onUnmatch }: ResolvedRowProps) {
  const isManual = identity.match_status === "manual_matched";
  const LeadingIcon = isManual ? CheckCircle2 : Circle;
  const leadingClass = isManual ? "text-emerald-600" : "text-emerald-500 fill-emerald-500";

  return (
    <div className="group flex items-center gap-2 px-3 py-1.5 text-sm hover:bg-gray-50 focus-within:bg-gray-50">
      <LeadingIcon className={cn("h-3.5 w-3.5 shrink-0", leadingClass)} aria-hidden="true" />
      <span className="w-16 shrink-0 text-[11px] uppercase tracking-wide text-gray-400">
        {isManual ? "manual" : "auto"}
      </span>
      <span className="min-w-0 flex-1 truncate text-gray-700">{identity.original_title}</span>
      <span className="ml-auto flex shrink-0 gap-1 opacity-0 transition-opacity group-hover:opacity-100 group-focus-within:opacity-100">
        <button
          onClick={() => onReject(identity)}
          disabled={isPending}
          className="rounded border border-red-200 px-2 py-0.5 text-[11px] font-medium text-red-600 hover:bg-red-50 disabled:opacity-50"
          aria-label={`Reject ${identity.original_title}`}
        >
          Reject
        </button>
        <button
          onClick={() => onUnmatch(identity)}
          disabled={isPending}
          className="rounded border border-gray-300 px-2 py-0.5 text-[11px] font-medium text-gray-700 hover:bg-gray-100 disabled:opacity-50"
          aria-label={`Unmatch ${identity.original_title}`}
        >
          Unmatch
        </button>
      </span>
    </div>
  );
}
