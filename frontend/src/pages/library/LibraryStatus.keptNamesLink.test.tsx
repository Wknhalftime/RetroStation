// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";

vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, apiFetch: vi.fn() };
});

import { apiFetch } from "@/api/client";
import { ArtistDecisions } from "./ArtistDecisions";
import { LibraryStatus } from "./LibraryStatus";

// Artist model phase 5 PR 4, S13 as Lance changed it ("keep the link", 2027-01-01): Library Status
// links to the shared artist names while any name is to decide or kept separate, so a kept one can
// still be put back. Its number is the names to decide, 0 included, as the merge list's is.

const mockedApiFetch = vi.mocked(apiFetch);
const DECISIONS = "/api/v1/library/artist-decisions";
const ROW = {
  id: "row-1",
  name: "Alice Cooper",
  reason: "shared_name",
  plays: 1,
  artists: ["a-band", "a-singer"].map((id) => ({
    id,
    name: "Alice Cooper",
    disambiguation: null,
    mbid: null,
    files: 1,
    root_id: id,
    root_name: null,
  })),
};

let count: () => object;
let kept: boolean;

beforeEach(() => {
  kept = false;
  count = () => (kept ? { total: 0, kept: 1 } : { total: 1, kept: 0 });
  mockedApiFetch.mockReset();
  mockedApiFetch.mockImplementation(async (url: string, init?: RequestInit) => {
    if (init?.method !== undefined) {
      kept = init.method === "PUT";
      return undefined;
    }
    if (url === "/api/v1/library/status")
      return { total_files: 1, quarantine_count: 0, by_format: {}, by_enrichment: {} };
    if (url === `${DECISIONS}/count`) return count();
    if (url === DECISIONS) return kept ? { open: [], kept: [ROW] } : { open: [ROW], kept: [] };
    return undefined;
  });
});

const link = () => screen.queryByRole("link", { name: /Shared artist names/ });

function renderPages(...pages: React.ReactNode[]) {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>{pages}</MemoryRouter>
    </QueryClientProvider>
  );
}

describe("LibraryStatus: the shared artist names link with names kept separate", () => {
  it("links to the page with 0 when none is to decide and one is kept", async () => {
    count = () => ({ total: 0, kept: 1 });
    renderPages(<LibraryStatus key="status" />);

    await waitFor(() => expect(link()).not.toBeNull());
    expect(link()?.getAttribute("href")).toBe("/library/artist-decisions");
    expect(link()?.textContent).toMatch(/\D0$/);
  });

  it("shows no link when none is to decide and none is kept", async () => {
    count = () => ({ total: 0, kept: 0 });
    renderPages(<LibraryStatus key="status" />);

    await screen.findByText("Total Files");
    await act(() => new Promise((resolve) => setTimeout(resolve, 50)));
    expect(link()).toBeNull();
  });

  it("follows Keep separate and its Undo", async () => {
    renderPages(<LibraryStatus key="status" />, <ArtistDecisions key="names" />);
    await waitFor(() => expect(link()?.textContent).toMatch(/\D1$/));

    fireEvent.click(await screen.findByRole("button", { name: "Keep separate" }));
    await waitFor(() => expect(link()?.textContent).toMatch(/\D0$/));

    fireEvent.click(screen.getByRole("tab", { name: "Kept separate" }));
    fireEvent.click(await screen.findByRole("button", { name: "Undo" }));
    await waitFor(() => expect(link()?.textContent).toMatch(/\D1$/));
  });
});
