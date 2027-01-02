import { useEffect } from "react";
import { useQuery, useMutation, useQueryClient, keepPreviousData } from "@tanstack/react-query";
import { apiFetch } from "@/api/client";
import { useProgressStore } from "@/store/progressStore";
import {
  ArtistGroupPageSchema,
  CascadeCountsSchema,
  MatchingQueueSchema,
  MbArtistSearchResponseSchema,
  NameDetailSchema,
  UnlinkedNamePageSchema,
} from "@/lib/schemas/matcher";
import type {
  ArtistGroupPage,
  CascadeCounts,
  MatchingQueue,
  NameDetail,
  UnlinkedNamePage,
  ArtistResolution,
  IdentityResolution,
  ResolveResult,
  MbArtistResult,
} from "@/lib/schemas/matcher";

// ---------------------------------------------------------------------------
// Query keys
// ---------------------------------------------------------------------------

export type QueueSort = "created_at" | "name";

const matchingQueueKey = (
  limit: number,
  offset: number,
  search: string,
  sort: QueueSort,
  includeUnlikely: boolean,
  placeholders: boolean,
) =>
  ["matching", "queue", { limit, offset, search, sort, includeUnlikely, placeholders }] as const;

// ---------------------------------------------------------------------------
// Queries
// ---------------------------------------------------------------------------

// ``placeholders`` asks for the placeholder view instead of the queue (phase 1c S9): every
// name on the not-an-artist list, whatever its status, so one can be taken off the list.
export function useMatchingQueue(
  limit = 50,
  offset = 0,
  search: string = "",
  sort: QueueSort = "created_at",
  includeUnlikely = false,
  placeholders = false,
) {
  // Trim once and feed both the cache key and the URL through the same value
  // so "  prince" and "prince" share a cache entry and a single request.
  const trimmedSearch = search.trim();
  const params = new URLSearchParams({
    limit: String(limit),
    offset: String(offset),
    sort,
    include_unlikely: String(includeUnlikely),
  });
  if (trimmedSearch.length > 0) {
    params.set("search", trimmedSearch);
  }
  if (placeholders) {
    params.set("placeholders", "true");
  }
  return useQuery<MatchingQueue>({
    queryKey: matchingQueueKey(limit, offset, trimmedSearch, sort, includeUnlikely, placeholders),
    // Parsed, so a response the schema does not describe is an error, not silently passed on
    // (phase 1c S8: the candidates are typed on both sides).
    queryFn: async () =>
      MatchingQueueSchema.parse(
        await apiFetch<unknown>(`/api/v1/matching/queue?${params.toString()}`)
      ),
    placeholderData: keepPreviousData,
  });
}

// The "By artist" view (phase 5 PR 1, AUD-R127). Under the ["matching"] keys, so a decision
// that fetches the queue again fetches these too. Pages count from 1.
export const GROUPS_PER_PAGE = 25;
export const NAMES_PER_PAGE = 50;

function namesUrl(list: string, search: string, perPage: number, page: number): string {
  const params = new URLSearchParams({
    limit: String(perPage),
    offset: String((page - 1) * perPage),
  });
  if (search) params.set("q", search);
  return `/api/v1/matching/${list}?${params.toString()}`;
}

/** The linked names under their artists, most played first. */
export function useArtistGroups(search: string, page: number) {
  return useQuery<ArtistGroupPage>({
    queryKey: ["matching", "artist-groups", { search, page }],
    queryFn: async () =>
      ArtistGroupPageSchema.parse(
        await apiFetch<unknown>(namesUrl("artist-groups", search, GROUPS_PER_PAGE, page))
      ),
    placeholderData: keepPreviousData,
  });
}

/** The names with no performer that aren't on the not-an-artist list, most played first. */
export function useUnlinkedNames(search: string, page: number) {
  return useQuery<UnlinkedNamePage>({
    queryKey: ["matching", "unlinked-names", { search, page }],
    queryFn: async () =>
      UnlinkedNamePageSchema.parse(
        await apiFetch<unknown>(namesUrl("unlinked-names", search, NAMES_PER_PAGE, page))
      ),
    placeholderData: keepPreviousData,
  });
}

/** One log name with all its songs and its performers; null fetches nothing. */
export function useNameDetail(id: string | null) {
  return useQuery<NameDetail>({
    queryKey: ["matching", "name", id],
    queryFn: async () =>
      NameDetailSchema.parse(await apiFetch<unknown>(`/api/v1/matching/artists/${id}`)),
    enabled: id !== null,
  });
}

// A whole-name action that cascades to the name's songs (phase 1b, M24).
export type CascadeAction = "reject" | "unmatch";

// What the action would take off air and keep on air (S5), fetched when the confirmation
// opens; never cached, so each confirmation counts the songs as they are then. null: closed.
// Outside the ["matching"] keys, so a mutation's invalidation does not fetch it again.
export function useCascadePreview(artistId: string, action: CascadeAction | null) {
  return useQuery<CascadeCounts>({
    queryKey: ["cascade-preview", artistId, action],
    queryFn: async () =>
      CascadeCountsSchema.parse(
        await apiFetch<unknown>(
          `/api/v1/matching/artists/${artistId}/cascade-preview?action=${action}`
        )
      ),
    enabled: action !== null,
    retry: false,
    staleTime: 0,
    gcTime: 0,
  });
}

// ---------------------------------------------------------------------------
// Mutations
// ---------------------------------------------------------------------------

interface ResolveArtistVariables {
  id: string;
  resolution: ArtistResolution;
}

export function useResolveArtist() {
  const queryClient = useQueryClient();
  return useMutation<ResolveResult, Error, ResolveArtistVariables>({
    mutationFn: ({ id, resolution }) =>
      apiFetch<ResolveResult>(`/api/v1/matching/artists/${id}/resolve`, {
        method: "POST",
        body: JSON.stringify(resolution),
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["matching"] });
    },
  });
}

interface ResolveIdentityVariables {
  id: string;
  resolution: IdentityResolution;
}

export function useResolveIdentity() {
  const queryClient = useQueryClient();
  return useMutation<ResolveResult, Error, ResolveIdentityVariables>({
    mutationFn: ({ id, resolution }) =>
      apiFetch<ResolveResult>(`/api/v1/matching/identities/${id}/resolve`, {
        method: "POST",
        body: JSON.stringify(resolution),
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["matching"] });
    },
  });
}

// Unmatch takes a matched song's match away: the song is parked as manual_rejected
// (reason USER_UNMATCHED) with its file recorded as rejected, and the next matching
// run re-checks it. Unmatching an artist puts its songs back in review except the manual
// ones and those matched to a same-name file (phase 1b, M24), and answers with the counts
// of what it did — see backend/routers/matching.py::unmatch_artist.

interface UnmatchVariables {
  id: string;
}

export function useUnmatchArtist() {
  const queryClient = useQueryClient();
  return useMutation<ResolveResult, Error, UnmatchVariables>({
    mutationFn: ({ id }) =>
      apiFetch<ResolveResult>(`/api/v1/matching/artists/${id}/unmatch`, {
        method: "POST",
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["matching"] });
    },
  });
}

// Not an artist (phase 1c S6, S9): the log name goes on the not-an-artist list, which hides
// it, and loses its active and suggested links; DELETE takes it off again. The page sends the
// listing itself once its five-second Undo is over, so it is a plain call, not a hook;
// ``keepalive`` lets a listing sent as the page is left still reach the server.
export interface PlaceholderListing {
  id: string;
  listed: boolean;
}

function notAnArtistUrl(id: string): string {
  return `/api/v1/matching/artists/${id}/not-an-artist`;
}

export function listNotAnArtist(id: string): Promise<PlaceholderListing> {
  return apiFetch<PlaceholderListing>(notAnArtistUrl(id), { method: "POST", keepalive: true });
}

interface NotAnArtistVariables {
  id: string;
}

export function useUnlistNotAnArtist() {
  const queryClient = useQueryClient();
  return useMutation<PlaceholderListing, Error, NotAnArtistVariables>({
    mutationFn: ({ id }) => apiFetch<PlaceholderListing>(notAnArtistUrl(id), { method: "DELETE" }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["matching"] });
    },
  });
}

export function useUnmatchIdentity() {
  const queryClient = useQueryClient();
  return useMutation<ResolveResult, Error, UnmatchVariables>({
    mutationFn: ({ id }) =>
      apiFetch<ResolveResult>(`/api/v1/matching/identities/${id}/unmatch`, {
        method: "POST",
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["matching"] });
    },
  });
}

// ---------------------------------------------------------------------------
// MusicBrainz artist search
// ---------------------------------------------------------------------------

export function useMbArtistSearch(query: string) {
  // Normalize on trim so that "prince", "prince ", and "  prince" resolve
  // to the same cache entry and issue a single request per unique term.
  const trimmed = query.trim();
  return useQuery<MbArtistResult[]>({
    queryKey: ["mb-artist-search", trimmed],
    queryFn: async () => {
      const raw = await apiFetch<unknown>(
        `/api/v1/matching/mb-artists?query=${encodeURIComponent(trimmed)}`
      );
      // Parse through the Zod schema so:
      // - `items` defaults to [] if the envelope is missing the field,
      //   honouring the useQuery<MbArtistResult[]> contract.
      // - `disambiguation` defaults to '' per MbArtistResultSchema.
      // - malformed rows surface as a clear ZodError instead of silent
      //   downstream runtime failures.
      return MbArtistSearchResponseSchema.parse(raw).items;
    },
    enabled: trimmed.length > 0,
    staleTime: 30_000,
  });
}

// Mirrors the backend /matching/run response. The button only queues a full re-check
// (spec 2026-10-05 §4.2, D1); results arrive as the matching workers finish.
export interface RunMatchingResponse {
  queued: true;
}

export function useRerunMatching() {
  const queryClient = useQueryClient();
  return useMutation<RunMatchingResponse, Error, void>({
    mutationFn: () =>
      apiFetch<RunMatchingResponse>("/api/v1/matching/run", {
        method: "POST",
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["matching"] });
    },
  });
}

// A re-check ("matching_recheck"), the cache fill's names re-check ("names_recheck", phase 4.1
// D7), a matching fan-out ("matching") or the artist linking that precedes the MB pass's
// re-check ("artist_linking", D15) is in flight. The Re-run button is disabled while true: a
// second press would rewind everything the first run already decided and repeat the whole job.
const MATCHING_TASK_TYPES = new Set([
  "matching_recheck",
  "names_recheck",
  "matching",
  "artist_linking",
]);

export function useMatchingRunning(): boolean {
  const queryClient = useQueryClient();
  const isRunning = useProgressStore((s) =>
    s.runningTasks.some((t) => MATCHING_TASK_TYPES.has(t.task_type)),
  );

  useEffect(() => {
    if (!isRunning) return;
    // The run has rewound and re-matched items since the 202: refresh the queue once it ends.
    return () => {
      void queryClient.invalidateQueries({ queryKey: ["matching"] });
    };
  }, [isRunning, queryClient]);

  return isRunning;
}
