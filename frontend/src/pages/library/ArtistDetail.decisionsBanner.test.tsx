// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";

vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, apiFetch: vi.fn() };
});

import { NotFoundError, ServerError, apiFetch } from "@/api/client";
import { ArtistDetail } from "./ArtistDetail";

// Artist model phase 5 PR 4, SPEC S13, E11: the page of an artist on a shared name that is still to
// decide links to the shared artist names. So does the page of the main artist of one on it: a
// merged artist's page is its main artist's. A list that fails or answers something else shows
// nothing (the locked ArtistDetail tests refuse unknown URLs), and isn't asked for again and again.
// Merge and Unmerge on this page change what is to decide, so the banner follows them.

const mockedApiFetch = vi.mocked(apiFetch);
const DECISIONS = "/api/v1/library/artist-decisions";
const BAND = "a-band";

const PAGE = {
  id: BAND,
  name: "Alice Cooper",
  sort_name: "Alice Cooper",
  disambiguation: "the band",
  mbid: null,
  origin: "local",
  works: [],
  merged_into: null,
  members: [] as unknown[],
};

function artist(id: string, root_id = id) {
  return { id, name: "Alice Cooper", disambiguation: null, mbid: null, files: 1, root_id };
}

function row(...artists: unknown[]) {
  return { id: "row-1", name: "Alice Cooper", reason: "shared_name", plays: 9, artists };
}

let page: typeof PAGE;
let list: () => Promise<unknown>;

const open =
  (...rows: unknown[]) =>
  () =>
    Promise.resolve({ open: rows, kept: [] as unknown[] });

function renderPage() {
  // The app's client retries a failed read; here it would do so at once.
  const client = new QueryClient({ defaultOptions: { queries: { retry: 2, retryDelay: 0 } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[`/library/artists/${BAND}`]}>
        <Routes>
          <Route path="/library/artists/:artist_id" element={<ArtistDetail />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>
  );
}

const banner = () =>
  screen.queryAllByRole("link").find((a) => a.getAttribute("href") === DECISIONS_PAGE) ?? null;
const DECISIONS_PAGE = "/library/artist-decisions";
const asked = () =>
  mockedApiFetch.mock.calls.filter(([url]) => url.startsWith(DECISIONS)).map(([url]) => url);

beforeEach(() => {
  page = PAGE;
  list = open();
  mockedApiFetch.mockReset();
  mockedApiFetch.mockImplementation((url: string, init?: RequestInit) => {
    if (init?.method !== undefined) return Promise.resolve(undefined);
    if (url === `/api/v1/library/artists/${BAND}`) return Promise.resolve(page);
    if (url === DECISIONS) return list();
    return Promise.reject(new NotFoundError("Not Found"));
  });
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("ArtistDetail: the shared name banner", () => {
  it("links to the shared artist names from the page of an artist on one", async () => {
    list = open(row(artist("a-singer"), artist(BAND)));
    renderPage();

    await waitFor(() => expect(banner()).not.toBeNull());
  });

  it("links from the main artist's page when only a merged artist is on the row", async () => {
    list = open(row(artist("a-singer"), artist("a-member", BAND)));
    renderPage();

    await waitFor(() => expect(banner()).not.toBeNull());
  });

  it.each([
    ["no name is to decide", open()],
    ["the artist is on none of them", open(row(artist("a-singer"), artist("a-other")))],
    [
      "its name is kept separate",
      () => Promise.resolve({ open: [], kept: [row(artist("a-singer"), artist(BAND))] }),
    ],
    ["the list fails", () => Promise.reject(new ServerError(500))],
    ["the list answers nothing", () => Promise.resolve(undefined)],
    ["the list answers something else", () => Promise.resolve({ open: [{ artists: null }] })],
  ])("shows nothing when %s, and asks once", async (_, answer) => {
    list = answer as () => Promise<unknown>;
    renderPage();

    await screen.findByRole("heading", { name: "Alice Cooper" });
    await waitFor(() => expect(asked().length).toBeGreaterThan(0));
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(banner()).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(new Set(asked()).size).toBe(asked().length);
  });

  it("comes back when an Unmerge here splits the name again", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    page = {
      ...PAGE,
      members: [{ id: "a-singer", name: "Singer", mbid: null, primary_id: BAND }],
    };
    renderPage();
    const unmerge = await screen.findByRole("button", { name: "Unmerge Singer" });
    await waitFor(() => expect(asked().length).toBeGreaterThan(0));
    expect(banner()).toBeNull();

    page = PAGE;
    list = open(row(artist("a-singer"), artist(BAND)));
    fireEvent.click(unmerge);

    await waitFor(() => expect(banner()).not.toBeNull());
  });
});
