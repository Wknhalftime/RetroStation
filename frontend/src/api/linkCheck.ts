import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "@/api/client";

// Phase 4.2 PR 2, SPEC S7: Link check's page and its Done.

export interface LinkCheckRow {
  id: string;
  name: string;
  target_name: string;
  target_mbid: string | null;
  source: string;
  label: string | null;
  sure: boolean | null;
  basis: string[];
  evidence: Record<string, unknown>;
}

export interface LinkCheckPage {
  state: "empty" | "labelling" | "open" | "finished";
  round: number | null;
  sample: number;
  labelled: number;
  rows: LinkCheckRow[];
}

const linkCheckKey = ["link-check"] as const;

export function useLinkCheck() {
  return useQuery<LinkCheckPage>({
    queryKey: linkCheckKey,
    queryFn: () => apiFetch<LinkCheckPage>("/api/v1/link-check"),
  });
}

interface DoneVariables {
  round: number;
  wrong: string[];
}

export function useLinkCheckDone() {
  const queryClient = useQueryClient();
  return useMutation<LinkCheckPage, Error, DoneVariables>({
    mutationFn: (body) =>
      apiFetch<LinkCheckPage>("/api/v1/link-check/done", {
        method: "POST",
        body: JSON.stringify(body),
      }),
    onSuccess: (page) => {
      queryClient.setQueryData(linkCheckKey, page);
    },
  });
}
