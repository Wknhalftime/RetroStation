import { useQuery, useMutation } from "@tanstack/react-query";
import { apiFetch } from "@/api/client";
import { API_BASE } from "@/api/base";
import type { TaskList } from "@/lib/schemas/tasks";

const TOKEN = "dev-token";

export function useActiveTasks() {
  return useQuery<TaskList>({
    queryKey: ["tasks", "active"],
    queryFn: async () => {
      const res = await fetch(`${API_BASE}/api/v1/tasks/active`, {
        headers: { "X-Airwave-Token": TOKEN },
      });
      if (!res.ok) throw new Error(`Tasks fetch failed: ${res.status}`);
      return res.json() as Promise<TaskList>;
    },
    refetchInterval: 5000,
  });
}

interface RetryEnrichmentResult {
  reset: number;
  message: string;
}

export function useRetryEnrichment() {
  return useMutation<RetryEnrichmentResult, Error, void>({
    mutationFn: () =>
      apiFetch<RetryEnrichmentResult>("/api/v1/tasks/retry-enrichment", {
        method: "POST",
      }),
  });
}
