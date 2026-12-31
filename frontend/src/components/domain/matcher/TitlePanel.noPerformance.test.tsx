// @vitest-environment jsdom
// Phase 4.3 PR 2b (SPEC S3, D6, D18; AUD-R122): song matching sends a linked name's line to
// review as needs_review / NO_PERFORMANCE_BY_PERFORMER when the matched work holds no recording
// by the line's act that plays by itself (M21: never another act's cover). The card shows the
// matcher's detail; a row without one says the code in words, never the raw code.
import { describe, it, expect, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import type { QueueArtist, QueueIdentity } from "@/lib/schemas/matcher";

vi.mock("@/api/client", () => ({
  apiFetch: vi.fn(),
}));

import { TitlePanel } from "./TitlePanel";

function wrapper() {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  );
}

const DETAIL = "Score 100% — no recording by this artist, check the performer";

function line(overrides: Partial<QueueIdentity> = {}): QueueIdentity {
  return {
    id: "00000000-0000-0000-0000-0000000000a1",
    original_title: "Lady Marmalade",
    normalized_title: "lady marmalade",
    match_status: "needs_review",
    match_tier: "musicbrainz_id_search",
    confidence_score: 100,
    triage_bucket: "quick_review",
    reason_code: "NO_PERFORMANCE_BY_PERFORMER",
    reason_detail: DETAIL,
    proposed_match: {
      library_file_id: "00000000-0000-0000-0000-0000000000f1",
      file_path: "/music/labelle/lady-marmalade.flac",
      track_title: "Lady Marmalade",
      release_title: null,
      recording_mbid: null,
      candidate_match_tier: "musicbrainz_id_search",
    },
    ...overrides,
  };
}

function name(identities: QueueIdentity[]): QueueArtist {
  return {
    id: "00000000-0000-0000-0000-000000000001",
    original_name: "CHRISTINA AGUILERA",
    normalized_name: "christina aguilera",
    match_status: "auto_matched",
    reason_code: null,
    reason_detail: null,
    triage_bucket: "quick_review",
    candidates: [],
    identities,
  };
}

describe("a line with no performance by its act", () => {
  it("shows the matcher's detail", () => {
    render(<TitlePanel artist={name([line()])} onFileSearch={vi.fn()} />, { wrapper: wrapper() });
    expect(screen.getByText(`⚠ ${DETAIL}`)).toBeTruthy();
  });

  it("says the code in words when the row has no detail", () => {
    render(<TitlePanel artist={name([line({ reason_detail: null })])} onFileSearch={vi.fn()} />, {
      wrapper: wrapper(),
    });
    expect(screen.getByText("⚠ No recording by this artist: check the performer")).toBeTruthy();
    expect(screen.queryByText(/NO_PERFORMANCE_BY_PERFORMER/)).toBeNull();
  });
});
