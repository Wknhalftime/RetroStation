// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";

vi.mock("@/api/client", () => ({ apiFetch: vi.fn() }));

import { apiFetch } from "@/api/client";
import type { QueueArtist } from "@/lib/schemas/matcher";
import { ArtistPanel } from "./ArtistPanel";

// Artist model phase 5 PR 4, SPEC S14: a log name's panel says how many shared names its artists are
// on, and links to them. The page counts them and passes `sharedNames`; the panel fetches nothing
// for it (S3). With none, or none passed, it shows nothing and needs no router: the locked panel
// tests have none.

const mockedApiFetch = vi.mocked(apiFetch);

const ARTIST: QueueArtist = {
  id: "00000000-0000-0000-0000-000000000001",
  original_name: "ALICE COOPER",
  normalized_name: "alice cooper",
  match_status: "manual_matched",
  triage_bucket: "blocked",
  candidates: [],
  identities: [],
};

function renderPanel(sharedNames: number | undefined, router: boolean) {
  const panel = <ArtistPanel artist={ARTIST} sharedNames={sharedNames} />;
  render(
    <QueryClientProvider client={new QueryClient()}>
      {router ? <MemoryRouter>{panel}</MemoryRouter> : panel}
    </QueryClientProvider>
  );
}

beforeEach(() => {
  mockedApiFetch.mockReset();
});

describe("ArtistPanel: shared names to decide", () => {
  it.each([
    [1, "1 shared name to decide"],
    [3, "3 shared names to decide"],
  ])("links_to_decisions: %i", (count, text) => {
    renderPanel(count, true);

    const link = screen.getByRole("link", { name: text });
    expect(link.getAttribute("href")).toBe("/library/artist-decisions");
    expect(mockedApiFetch).not.toHaveBeenCalled();
  });

  it.each([undefined, 0])("shows nothing, and needs no router, with %s", (count) => {
    renderPanel(count, false);

    expect(screen.getAllByText("ALICE COOPER").length).toBeGreaterThan(0);
    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.queryByText(/to decide/)).toBeNull();
  });
});
