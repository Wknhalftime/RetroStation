import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, ValidationError, apiFetch } from "@/api/client";
import {
  NewPersonalitySchema,
  PersonalitySchema,
  StationDjSchema,
  type Personality,
  type PersonalityChanges,
  type StationDj,
} from "@/lib/schemas/dj";

// EXPERIMENTAL DJ (branch experiment/dj): the DJ tab's queries and mutations.

// ---------------------------------------------------------------------------
// Query keys and paths
// ---------------------------------------------------------------------------

export const stationDjKey = (stationId: string) => ["station-dj", stationId] as const;
export const personalityKey = (slug: string) => ["dj-personality", slug] as const;

const tabPath = (stationId: string) => `/api/v1/stations/${stationId}/dj`;
const personalityPath = (slug: string) => `/api/v1/dj/personalities/${slug}`;

// ---------------------------------------------------------------------------
// What a refusal says
// ---------------------------------------------------------------------------

/** The server's own reason: a 422's first message, a string detail, or `fallback`. */
export function refusalReason(err: unknown, fallback: string): string {
  if (err instanceof ValidationError && err.detail.length > 0) return err.detail[0].msg;
  if (err instanceof ApiError) return err.message;
  return fallback;
}

/** The field a 422 is about (`loc` is ["body", field]), when it names one. */
export function refusedField(err: unknown): string | null {
  if (!(err instanceof ValidationError) || err.detail.length === 0) return null;
  const field = err.detail[0].loc[1];
  return typeof field === "string" ? field : null;
}

// ---------------------------------------------------------------------------
// Queries
// ---------------------------------------------------------------------------

export function useStationDj(stationId: string) {
  return useQuery<StationDj>({
    queryKey: stationDjKey(stationId),
    queryFn: async () => StationDjSchema.parse(await apiFetch(tabPath(stationId))),
  });
}

export function usePersonality(slug: string) {
  return useQuery<Personality>({
    queryKey: personalityKey(slug),
    queryFn: async () => PersonalitySchema.parse(await apiFetch(personalityPath(slug))),
  });
}

// ---------------------------------------------------------------------------
// Mutations — each refreshes the station's tab, and a personality the tab shows
// ---------------------------------------------------------------------------

function useRefreshTab(stationId: string) {
  const queryClient = useQueryClient();
  return (slug?: string) => {
    void queryClient.invalidateQueries({ queryKey: stationDjKey(stationId) });
    if (slug) void queryClient.invalidateQueries({ queryKey: personalityKey(slug) });
  };
}

export function useSetDjSwitch(stationId: string) {
  const refresh = useRefreshTab(stationId);
  return useMutation<void, Error, boolean>({
    mutationFn: (on) =>
      apiFetch<void>(`${tabPath(stationId)}/switch`, {
        method: "PUT",
        body: JSON.stringify({ on }),
      }),
    onSuccess: () => refresh(),
  });
}

export function usePutOnAir(stationId: string) {
  const queryClient = useQueryClient();
  const refresh = useRefreshTab(stationId);
  return useMutation<void, Error, string>({
    mutationFn: (personality) =>
      apiFetch<void>(`${tabPath(stationId)}/on-air`, {
        method: "PUT",
        body: JSON.stringify({ personality }),
      }),
    onSuccess: () => {
      // Every personality carries whether it is on air.
      void queryClient.invalidateQueries({ queryKey: ["dj-personality"] });
      refresh();
    },
  });
}

/** Makes a personality, a copy of `copyFrom` when given; resolves to its slug. */
export function useCreatePersonality(stationId: string) {
  const refresh = useRefreshTab(stationId);
  return useMutation<string, Error, { name: string; copyFrom: string | null }>({
    mutationFn: async ({ name, copyFrom }) =>
      NewPersonalitySchema.parse(
        await apiFetch("/api/v1/dj/personalities", {
          method: "POST",
          body: JSON.stringify({ name, copy_from: copyFrom }),
        })
      ).slug,
    onSuccess: () => refresh(),
  });
}

export function useSavePersonality(stationId: string, slug: string) {
  const refresh = useRefreshTab(stationId);
  return useMutation<void, Error, PersonalityChanges>({
    mutationFn: (changes) =>
      apiFetch<void>(personalityPath(slug), { method: "PUT", body: JSON.stringify(changes) }),
    onSuccess: () => refresh(slug),
  });
}

export function useSaveLife(stationId: string, slug: string) {
  const refresh = useRefreshTab(stationId);
  return useMutation<void, Error, string>({
    mutationFn: (text) =>
      apiFetch<void>(`${personalityPath(slug)}/life`, {
        method: "PUT",
        body: JSON.stringify({ text }),
      }),
    onSuccess: () => refresh(slug),
  });
}

export function useDeletePersonality(stationId: string) {
  const refresh = useRefreshTab(stationId);
  return useMutation<void, Error, string>({
    mutationFn: (slug) => apiFetch<void>(personalityPath(slug), { method: "DELETE" }),
    onSuccess: () => refresh(),
  });
}
