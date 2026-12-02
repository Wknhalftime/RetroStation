// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import type { ReactNode } from "react";

vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, apiFetch: vi.fn() };
});

import { apiFetch } from "@/api/client";
import { MergeList } from "./MergeList";

// Artist model phase 3b PR 5b, SPEC D50, AUD-R088 (the drift audit's D10, 2026-12-01): a work
// whose performances credit no one reads "No credited artist" wherever the Library names it. On
// the merge list that is a group's work line ("Runaway — No credited artist · 0 plays") as well
// as a "Kept apart" pair, never the lowercase "no credit".

const mockedApiFetch = vi.mocked(apiFetch);
const PAGE = "/api/v1/library/merge-list";
const NO_CREDIT = "No credited artist";

function work(id: string, title: string, artists: string[], plays: number) {
  return {
    work_id: id,
    title,
    artists,
    plays,
    musicbrainz: false,
    master: { file_id: `file-${id}`, file_path: `D:/music/${id}.flac`, method: "auto" },
  };
}

const RUNAWAY = {
  target_id: "w-runaway",
  source_ids: ["w-runaway-2"],
  joins: ["shared_name"],
  plays: 30,
  works: [work("w-runaway", "Runaway", ["Bon Jovi"], 30), work("w-runaway-2", "Runaway", [], 0)],
  flags: [],
  changes: [],
  failed: null,
  held: [],
};

const KEPT = {
  first: { work_id: "w-bed", title: "Bed Of Roses", artists: [] },
  second: { work_id: "w-bed-live", title: "Bed Of Roses (Live)", artists: ["Bon Jovi"] },
  kept_at: "2026-11-21T09:00:00Z",
  note: "Split off bed-of-roses-live.mp3",
  musicbrainz_links: false,
};

let qc: QueryClient;

function wrapper({ children }: { children: ReactNode }) {
  return (
    <QueryClientProvider client={qc}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>
  );
}

beforeEach(() => {
  qc = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  mockedApiFetch.mockReset();
  mockedApiFetch.mockImplementation((url: string) => {
    if (url.startsWith(`${PAGE}?`))
      return Promise.resolve({
        groups: [RUNAWAY],
        duplicates: [],
        kept_works: [],
        kept_apart: [KEPT],
        total: 1,
        offset: 0,
        limit: 50,
      });
    return Promise.resolve(undefined);
  });
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("MergeList: a work with no credited artist (D50, AUD-R088)", () => {
  it("names a group's uncredited work 'No credited artist'", async () => {
    render(<MergeList />, { wrapper });
    const group = await screen.findByRole("region", { name: "Merge into Runaway" });
    const [, uncredited] = within(group).getAllByRole("listitem");

    expect(uncredited.textContent).toContain(`Runaway — ${NO_CREDIT} · 0 plays`);
    expect(group.textContent).not.toContain("no credit");
  });

  it("names a kept-apart work with no credit the same way", async () => {
    render(<MergeList />, { wrapper });
    const kept = await screen.findByRole("region", { name: "Kept apart" });

    expect(kept.textContent).toContain(`Bed Of Roses (${NO_CREDIT})`);
  });
});
