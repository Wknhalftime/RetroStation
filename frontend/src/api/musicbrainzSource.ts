import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "@/api/client";

// AUD-R107: where lookups by MBID go first. "local_db" is Lance's "Local MusicBrainz DB" (his
// MusicBrainz copy, read first, the API after); "api" is "MusicBrainz API" alone.

export type MusicBrainzSourceChoice = "local_db" | "api";
export type MusicBrainzSourceState = "available" | "unavailable" | "not_configured";

export interface MusicBrainzSourceStatus {
  source: MusicBrainzSourceChoice;
  configured: boolean;
  status: MusicBrainzSourceState;
  replicated_at: string | null;
}

const sourceKey = ["musicbrainz-source"] as const;
const SETTING = "musicbrainz_source";

export function useMusicBrainzSource() {
  return useQuery<MusicBrainzSourceStatus>({
    queryKey: sourceKey,
    queryFn: () => apiFetch<MusicBrainzSourceStatus>("/api/v1/musicbrainz/source"),
  });
}

export function useSetMusicBrainzSource() {
  const queryClient = useQueryClient();
  return useMutation<void, Error, MusicBrainzSourceChoice>({
    mutationFn: (value) =>
      apiFetch<void>(`/api/v1/settings/${SETTING}`, {
        method: "PUT",
        body: JSON.stringify({ value }),
      }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: sourceKey });
      void queryClient.invalidateQueries({ queryKey: ["settings"] });
    },
  });
}
