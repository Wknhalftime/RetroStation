// @vitest-environment jsdom
// Phase 4.2 PR 2, SPEC E1, D14 (Lance, 2026-12-01: "As recommended"): a name the linker left
// waiting for a search the cache doesn't hold yet (WAITING_FOR_MUSICBRAINZ, written with no
// detail) reads "Waiting for MusicBrainz" in the Resolution Center's artist panel.
import { describe, it, expect, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import type { QueueArtist } from "@/lib/schemas/matcher";

vi.mock("@/api/client", () => ({ apiFetch: vi.fn() }));

import { ArtistPanel } from "./ArtistPanel";

function wrapper({ children }: { children: ReactNode }) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
}

function waiting(): QueueArtist {
  return {
    id: "00000000-0000-0000-0000-000000000002",
    original_name: "BLUE OYSTER CULT",
    normalized_name: "blue oyster cult",
    match_status: "needs_review",
    reason_code: "WAITING_FOR_MUSICBRAINZ",
    triage_bucket: "blocked",
    candidates: [],
    identities: [],
  };
}

describe("ArtistPanel WAITING_FOR_MUSICBRAINZ reason", () => {
  it("says the name is waiting for MusicBrainz", () => {
    render(<ArtistPanel artist={waiting()} />, { wrapper });
    expect(screen.getByText(/Waiting for MusicBrainz/)).toBeDefined();
    expect(screen.queryByText(/WAITING_FOR_MUSICBRAINZ/)).toBeNull();
  });
});
