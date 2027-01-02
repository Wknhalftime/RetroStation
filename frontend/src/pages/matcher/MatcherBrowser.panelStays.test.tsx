// @vitest-environment jsdom
/**
 * The Resolution Center's panels and messages around a decision (artist model phase 5 PR 1,
 * review fixes): what stays on screen, what is said, and what is fetched again.
 *
 * jsdom has no layout, so "stays in view while the page scrolls" is checked as the class that does
 * it; the built page was checked in a browser.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import {
  act,
  fireEvent,
  render,
  renderHook,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";

vi.mock("@/api/client", () => ({
  apiFetch: vi.fn(),
}));

import { useMergeArtist, useUnmergeArtist } from "@/api/artists";
import { apiFetch } from "@/api/client";
import { MatcherBrowser } from "./MatcherBrowser";

const mockedApiFetch = vi.mocked(apiFetch);

const EDGE = "aaaaaaaa-0000-4000-8000-000000000001";
const NELLY = "aaaaaaaa-0000-4000-8000-000000000002";
const STUB_MBID = "bbbbbbbb-0000-4000-8000-000000000003";
const BOTH = "cccccccc-0000-4000-8000-000000000001";
const LOOSE = "cccccccc-0000-4000-8000-000000000003";
const LOOSE_NAME = "NELLY/P. DIDDY";

const edge = { artist_id: EDGE, name: "Jagged Edge", mbid: "mbid-edge" };
const nelly = { artist_id: NELLY, name: "Nelly", mbid: "mbid-nelly" };

function listed(id: string, original_name: string, other_artists: unknown[] = []) {
  return { id, original_name, match_status: "manual_matched", plays: 5, other_artists };
}

function groupOf(artist: typeof edge, names: unknown[]) {
  return { ...artist, disambiguation: null, plays: 5, names };
}

function queueItem(id: string, original_name: string, candidates: unknown[] = []) {
  return {
    id,
    original_name,
    normalized_name: original_name.toLowerCase(),
    match_status: "needs_review",
    triage_bucket: "blocked",
    candidates,
    identities: [],
  };
}

/** What the server holds; a test changes it, then makes the page fetch again. */
let server: {
  groups: unknown[];
  groupTotal: number;
  names: unknown[];
  nameTotal: number;
  queue: unknown[];
  detailFails: boolean;
  resolveFails: boolean;
};

beforeEach(() => {
  server = {
    groups: [groupOf(edge, [listed(BOTH, "JAGGED EDGE/NELLY")])],
    groupTotal: 1,
    names: [listed(LOOSE, LOOSE_NAME)],
    nameTotal: 1,
    queue: [],
    detailFails: false,
    resolveFails: false,
  };
  mockedApiFetch.mockReset();
  mockedApiFetch.mockImplementation(async (input) => {
    const url = String(input);
    if (url.startsWith("/api/v1/matching/queue"))
      return { items: server.queue, total: server.queue.length };
    if (url.startsWith("/api/v1/matching/artist-groups"))
      return { groups: server.groups, group_total: server.groupTotal, total: server.groupTotal };
    if (url.startsWith("/api/v1/matching/unlinked-names"))
      return { names: server.names, total: server.nameTotal };
    if (/^\/api\/v1\/matching\/artists\/[^/?]+$/.test(url)) {
      if (server.detailFails) throw new Error("boom");
      const id = url.split("/").at(-1) as string;
      return { ...queueItem(id, id === LOOSE ? LOOSE_NAME : "JAGGED EDGE/NELLY"), links: [] };
    }
    if (url.startsWith("/api/v1/library/artists?"))
      return { items: [{ id: NELLY, name: "Nelly", mbid: "mbid-nelly" }], total: 1 };
    if (url.endsWith("/resolve") && server.resolveFails) throw new Error("boom");
    return {};
  });
});

function newClient() {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: false, refetchOnWindowFocus: false, staleTime: Infinity },
      mutations: { retry: false },
    },
  });
}

function renderPage() {
  const client = newClient();
  render(
    <QueryClientProvider client={client}>
      <MatcherBrowser />
    </QueryClientProvider>
  );
  /** As any decision does when it is done. */
  const fetchAgain = () => act(() => client.invalidateQueries({ queryKey: ["matching"] }));
  return { fetchAgain };
}

function openByArtist() {
  const page = renderPage();
  fireEvent.click(screen.getByRole("tab", { name: "By artist" }));
  return page;
}

async function rowIn(block: string, name: RegExp) {
  return within(await screen.findByRole("group", { name: block })).findByRole("button", { name });
}

/** Pick the name under "Not linked yet" and wait for its panel. */
async function pickLoose() {
  fireEvent.click(await rowIn("Not linked yet", /NELLY\/P\. DIDDY/));
  await screen.findByRole("button", { name: "Reject Artist" });
}

function panelIsOpen() {
  return screen.queryByRole("button", { name: "Reject Artist" }) !== null;
}

async function turnPage(pages: string) {
  const nav = await screen.findByRole("navigation", { name: pages });
  fireEvent.click(within(nav).getByRole("button", { name: /Next/ }));
  await waitFor(() =>
    expect(screen.getByRole("navigation", { name: pages }).textContent).toContain("Page 2 of 2")
  );
}

describe("the messages stay in view while the page scrolls", () => {
  function pressNotAnArtist() {
    fireEvent.click(screen.getByRole("button", { name: "Not an artist" }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm Not an artist" }));
  }

  it("keeps the Undo in view in By artist", async () => {
    openByArtist();
    await pickLoose();
    pressNotAnArtist();
    expect(screen.getByRole("button", { name: "Undo" }).closest(".sticky")).not.toBeNull();
  });

  it("keeps the Undo in view in To review", async () => {
    server.queue = [queueItem(LOOSE, LOOSE_NAME)];
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: /NELLY\/P\. DIDDY/ }));
    pressNotAnArtist();
    expect(screen.getByRole("button", { name: "Undo" }).closest(".sticky")).not.toBeNull();
  });

  it("keeps a failed add in view", async () => {
    server.resolveFails = true;
    openByArtist();
    await pickLoose();
    fireEvent.click(screen.getByRole("button", { name: /^Search Library/ }));
    const search = screen.getByRole("complementary", { name: "Search artists" });
    fireEvent.change(search.querySelector('input[type="search"]') as HTMLInputElement, {
      target: { value: "nelly" },
    });
    fireEvent.click(await within(search).findByRole("button", { name: /Nelly/ }));
    const message = await screen.findByText(/^Failed to link artist/);
    expect(message.closest(".sticky")).not.toBeNull();
  });
});

describe("a candidate with no name of its own", () => {
  it("is never shown by its MBID, in the panel or on its Accept button", async () => {
    const suggestion = { disambiguation: null, score: 90, reason: "Same name" };
    server.queue = [
      queueItem(LOOSE, LOOSE_NAME, [
        { ...suggestion, artist_id: EDGE, mbid: STUB_MBID, name: STUB_MBID },
        { ...suggestion, ...nelly },
      ]),
    ];
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: /NELLY\/P\. DIDDY/ }));

    expect(
      await screen.findByRole("button", { name: "Accept Name not fetched yet" })
    ).toBeDefined();
    expect(screen.getByText(/Name not fetched yet/)).toBeDefined();
    expect(screen.getByRole("link", { name: "MusicBrainz" }).getAttribute("href")).toBe(
      `https://musicbrainz.org/artist/${STUB_MBID}`
    );
    expect(document.body.textContent).not.toContain(STUB_MBID);
    // A candidate that has a name keeps it.
    expect(screen.getByRole("button", { name: "Accept Nelly" })).toBeDefined();
  });
});

describe("a picked name in By artist", () => {
  it("says so when its detail can't be fetched again, and keeps what it shows", async () => {
    const { fetchAgain } = openByArtist();
    await pickLoose();
    server.detailFails = true;
    await fetchAgain();

    expect(await screen.findByText("Failed to load this name's performers.")).toBeDefined();
    expect(panelIsOpen()).toBe(true);
  });

  it("stays open when a page is turned in either list", async () => {
    server.groupTotal = 50;
    server.nameTotal = 100;
    openByArtist();
    await pickLoose();

    await turnPage("Artist pages");
    expect(panelIsOpen()).toBe(true);
    await turnPage("Not linked yet pages");
    expect(panelIsOpen()).toBe(true);
  });

  it("stays open when a decision empties the last page", async () => {
    server.nameTotal = 51;
    const { fetchAgain } = openByArtist();
    await turnPage("Not linked yet pages");
    await pickLoose();

    server.nameTotal = 50;
    await fetchAgain();

    await waitFor(() =>
      expect(
        screen.getByRole("navigation", { name: "Not linked yet pages" }).textContent
      ).toContain("Page 1 of 1")
    );
    expect(panelIsOpen()).toBe(true);
  });

  it("closes on a new search", async () => {
    openByArtist();
    await pickLoose();
    fireEvent.change(screen.getByRole("searchbox", { name: "Search names and artists" }), {
      target: { value: "creed" },
    });
    expect(panelIsOpen()).toBe(false);
  });

  it("is highlighted where it now is once it has a performer, on one row only", async () => {
    const { fetchAgain } = openByArtist();
    await pickLoose();

    server.names = [];
    server.nameTotal = 0;
    server.groups = [
      groupOf(nelly, [listed(LOOSE, LOOSE_NAME, [edge])]),
      groupOf(edge, [listed(LOOSE, LOOSE_NAME, [nelly])]),
    ];
    await fetchAgain();

    const moved = await rowIn("Nelly", /NELLY\/P\. DIDDY/);
    await waitFor(() => expect(moved.getAttribute("aria-current")).toBe("true"));
    const other = await rowIn("Jagged Edge", /NELLY\/P\. DIDDY/);
    expect(other.getAttribute("aria-current")).toBeNull();
  });
});

describe("Merge and Unmerge on the artist page", () => {
  function hookClient() {
    const client = newClient();
    const spy = vi.spyOn(client, "invalidateQueries");
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );
    return { wrapper, invalidated: () => spy.mock.calls.map(([filters]) => filters?.queryKey) };
  }

  it("Merge fetches the matching lists again", async () => {
    const { wrapper, invalidated } = hookClient();
    const { result } = renderHook(() => useMergeArtist(), { wrapper });
    await act(() => result.current.mutateAsync({ artistId: EDGE, primaryId: NELLY }));
    expect(invalidated()).toEqual(expect.arrayContaining([["artists"], ["matching"]]));
  });

  it("Unmerge fetches the matching lists again", async () => {
    const { wrapper, invalidated } = hookClient();
    const { result } = renderHook(() => useUnmergeArtist(), { wrapper });
    await act(() => result.current.mutateAsync({ artistId: EDGE, leaving: [EDGE] }));
    expect(invalidated()).toEqual(expect.arrayContaining([["artists"], ["matching"]]));
  });
});
