// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import type { ReactNode } from "react";

vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, apiFetch: vi.fn() };
});

import { ServerError, apiFetch } from "@/api/client";
import { LibraryStatus } from "./LibraryStatus";

// Artist model phase 5 PR 4, SPEC S13, E11: Library Status links to the shared artist names with
// how many are to decide, like the merge list. With none, or a count that fails or answers
// something else (the locked LibraryStatus tests answer unknown URLs with undefined), there is no
// link and no error, and the count isn't asked for again and again.

const mockedApiFetch = vi.mocked(apiFetch);
const STATUS = { total_files: 10, quarantine_count: 0, by_format: {}, by_enrichment: {} };
const COUNT = "/api/v1/library/artist-decisions/count";

// The app's client retries a failed read; here it would do so at once.
function wrapper({ children }: { children: ReactNode }) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: 2, retryDelay: 0 } } });
  return (
    <QueryClientProvider client={qc}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>
  );
}

function serve(count: () => Promise<unknown>) {
  mockedApiFetch.mockImplementation((url: string) => {
    if (url === "/api/v1/library/status") return Promise.resolve(STATUS);
    if (url.startsWith("/api/v1/library/missing-files?"))
      return Promise.resolve({ items: [], total: 0, total_match_count: 0 });
    if (url.startsWith("/api/v1/library/versions?"))
      return Promise.resolve({ items: [], total: 0, new_total: 0 });
    if (url === COUNT) return count();
    return Promise.resolve(undefined);
  });
}

const counted = () => mockedApiFetch.mock.calls.filter(([url]) => url === COUNT).length;
const link = () => screen.queryByRole("link", { name: /Shared artist names/ });

beforeEach(() => {
  mockedApiFetch.mockReset();
});

describe("LibraryStatus: the shared artist names link", () => {
  it("links to the page with the number to decide", async () => {
    serve(() => Promise.resolve({ total: 19 }));
    render(<LibraryStatus />, { wrapper });

    await waitFor(() => expect(link()).not.toBeNull());
    expect(link()?.getAttribute("href")).toBe("/library/artist-decisions");
    expect(link()?.textContent).toContain("19");
  });

  it.each([
    ["is zero", () => Promise.resolve({ total: 0 })],
    ["fails", () => Promise.reject(new ServerError(500))],
    ["answers nothing", () => Promise.resolve(undefined)],
    ["answers something else", () => Promise.resolve({ total: "19" })],
  ])("shows no link and no error when the count %s, and asks once", async (_, count) => {
    serve(count);
    render(<LibraryStatus />, { wrapper });

    await screen.findByText("Total Files");
    await waitFor(() => expect(counted()).toBe(1));
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(link()).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByText(/Failed/)).toBeNull();
    expect(counted()).toBe(1);
  });
});
