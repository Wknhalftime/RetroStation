import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "@/api/client";
import {
  ArtistDecisionsCountSchema,
  ArtistDecisionsSchema,
  type ArtistDecisions,
  type ArtistDecisionsCount,
} from "@/lib/schemas/artistDecisions";

// Artist model phase 5 PR 4 (S10 to S13): the shared artist names, their count on Library Status,
// Keep separate and its Undo. Merge is `useMergeArtist`, which loads these again too.

const BASE = "/api/v1/library/artist-decisions";

export const ARTIST_DECISIONS_KEY = ["library", "artist-decisions"] as const;

// Neither read is asked again when it fails: other pages show a link or a banner from them, and
// those stay hidden.

export function useArtistDecisions() {
  return useQuery<ArtistDecisions>({
    queryKey: [...ARTIST_DECISIONS_KEY, "list"],
    queryFn: async () => ArtistDecisionsSchema.parse(await apiFetch<unknown>(BASE)),
    retry: false,
  });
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
