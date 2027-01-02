import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "@/api/client";
import {
  ArtistDecisionsCountSchema,
  ArtistDecisionsSchema,
  type ArtistDecisions,
  type ArtistDecisionsCount,
  type DecisionRow,
} from "@/lib/schemas/artistDecisions";

// Artist model phase 5 PR 4 (S10 to S13): the shared artist names, their count on Library Status,
// Keep separate and its Undo. Merge is `useMergeArtist`, which loads these again too.

const BASE = "/api/v1/library/artist-decisions";

export const ARTIST_DECISIONS_KEY = ["library", "artist-decisions"] as const;

// Neither read is asked again when it fails: other pages show a link or a banner from them, and
// those stay hidden.

const LIST_QUERY = {
  queryKey: [...ARTIST_DECISIONS_KEY, "list"],
  queryFn: async () => ArtistDecisionsSchema.parse(await apiFetch<unknown>(BASE)),
  retry: false,
};

export function useArtistDecisions() {
  return useQuery<ArtistDecisions>(LIST_QUERY);
}

/** Reads the list again and answers it, for the page too; rejects when it can't be read. */
export function useReadArtistDecisions(): () => Promise<ArtistDecisions> {
  const queryClient = useQueryClient();
  return () => queryClient.fetchQuery({ ...LIST_QUERY, staleTime: 0 });
}

/** The names to decide that these artists are on, each itself or through one merged into it. */
export function namesToDecide(open: DecisionRow[], artistIds: string[]): DecisionRow[] {
  const ids = new Set(artistIds);
  return open.filter((row) => row.artists.some((a) => ids.has(a.id) || ids.has(a.root_id)));
}

export function useArtistDecisionsCount() {
  return useQuery<ArtistDecisionsCount>({
    queryKey: [...ARTIST_DECISIONS_KEY, "count"],
    queryFn: async () => ArtistDecisionsCountSchema.parse(await apiFetch<unknown>(`${BASE}/count`)),
    retry: false,
  });
}

export function useRefreshArtistDecisions(): () => Promise<void> {
  const queryClient = useQueryClient();
  return () => queryClient.invalidateQueries({ queryKey: ARTIST_DECISIONS_KEY });
}

export interface KeepSeparateVariables {
  id: string;
  /** False puts a kept name back. */
  keep: boolean;
}

export function useKeepSeparate() {
  const refresh = useRefreshArtistDecisions();
  return useMutation<void, Error, KeepSeparateVariables>({
    mutationFn: ({ id, keep }) =>
      apiFetch<void>(`${BASE}/${encodeURIComponent(id)}/keep-separate`, {
        method: keep ? "PUT" : "DELETE",
      }),
    onSuccess: refresh,
  });
}
