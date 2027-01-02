// @vitest-environment jsdom
/**
 * The Resolution Center's "By artist" tab (artist model phase 5 PR 1, SPEC S1 to S4).
 *
 * "To review" is today's list and the default; MatcherBrowser.test.tsx covers it. "By artist" lists
 * every log name under each of its artists, and below them the names with no performer, each list
 * with its own pages. Picking a name fetches its detail for the panels.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/api/client", () => ({
  apiFetch: vi.fn(),
}));

import { apiFetch } from "@/api/client";
import { MatcherBrowser } from "./MatcherBrowser";

const mockedApiFetch = vi.mocked(apiFetch);

const EDGE = "aaaaaaaa-0000-4000-8000-000000000001";
const NELLY = "aaaaaaaa-0000-4000-8000-000000000002";
const STUB = "aaaaaaaa-0000-4000-8000-000000000003";
const STUB_MBID = "bbbbbbbb-0000-4000-8000-000000000003";
const BOTH = "cccccccc-0000-4000-8000-000000000001";
const PLAIN = "cccccccc-0000-4000-8000-000000000002";
const LOOSE = "cccccccc-0000-4000-8000-000000000003";

const edge = { artist_id: EDGE, name: "Jagged Edge", mbid: "mbid-edge" };
const nelly = { artist_id: NELLY, name: "Nelly", mbid: "mbid-nelly" };

function name(id: string, original_name: string, plays: number, other_artists: unknown[] = []) {
  return { id, original_name, match_status: "manual_matched", plays, other_artists };
}

/** One name under two artists, and a name of Nelly's own. */
const GROUPS = {
  groups: [
    {
      ...nelly,
      disambiguation: "US rapper",
      plays: 12015,
      names: [name(PLAIN, "NELLY", 11123), name(BOTH, "JAGGED EDGE/NELLY", 892, [edge])],
    },
    {
      ...edge,
      disambiguation: "American R&B singing group",
      plays: 892,
      names: [name(BOTH, "JAGGED EDGE/NELLY", 892, [nelly])],
    },
  ],
  group_total: 2,
  total: 2,
};
const UNLINKED = {
  names: [
    {
      id: LOOSE,
      original_name: "NELLY/P. DIDDY/MURPHY LEE",
      match_status: "needs_review",
      plays: 1909,
    },
  ],
  total: 1,
};
const NO_GROUPS = { groups: [], group_total: 0, total: 0 };
const NO_NAMES = { names: [], total: 0 };

function link(artist: { artist_id: string; name: string | null; mbid: string }) {
  return { ...artist, disambiguation: null, origin: "manual", merged_into: null };
}

function song(id: string, original_title: string) {
  return {
    id,
    original_title,
    normalized_title: original_title.toLowerCase(),
    match_status: "manual_matched",
    match_tier: null,
    triage_bucket: "blocked",
  };
}

function detail(
  id: string,
  original_name: string,
  links: unknown[],
  match_status = "manual_matched"
) {
  return {
    id,
    original_name,
    normalized_name: original_name.toLowerCase(),
    match_status,
    triage_bucket: "blocked",
    candidates: [],
    identities: [song("dddddddd-0000-4000-8000-000000000001", "Where the Party At")],
    links,
  };
}

type Answer = (url: string) => unknown;

/** What each route answers; a test overrides the ones it is about. */
function serve(
  overrides: { groups?: Answer; unlinked?: Answer; detail?: Answer; queue?: Answer } = {}
) {
  mockedApiFetch.mockImplementation(async (input) => {
    const url = String(input);
    if (url.startsWith("/api/v1/matching/queue"))
      return overrides.queue?.(url) ?? { items: [], total: 0 };
    if (url.startsWith("/api/v1/matching/artist-groups")) return overrides.groups?.(url) ?? GROUPS;
    if (url.startsWith("/api/v1/matching/unlinked-names"))
      return overrides.unlinked?.(url) ?? UNLINKED;
    if (/^\/api\/v1\/matching\/artists\/[^/?]+$/.test(url))
      return overrides.detail?.(url) ?? detail(BOTH, "JAGGED EDGE/NELLY", [link(edge)]);
    if (url.startsWith("/api/v1/library/artists"))
      return { items: [{ id: NELLY, name: "Nelly", mbid: "mbid-nelly" }], total: 1 };
    if (/\/resolve$/.test(url)) return { id: BOTH, match_status: "manual_matched" };
    return {};
  });
}

function calls(part: string): string[] {
  return mockedApiFetch.mock.calls.map(([url]) => String(url)).filter((url) => url.includes(part));
}

function params(url: string): URLSearchParams {
  return new URLSearchParams(url.split("?")[1]);
}

function renderPage() {
  const client = new QueryClient({
    defaultOptions: {
      queries: { retry: false, refetchOnWindowFocus: false, staleTime: Infinity },
      mutations: { retry: false },
    },
  });
  return render(
    <QueryClientProvider client={client}>
      <MatcherBrowser />
    </QueryClientProvider>
  );
}

function openByArtist() {
  renderPage();
  fireEvent.click(screen.getByRole("tab", { name: "By artist" }));
}

/** An artist's block: its heading and its names. */
function group(artist: string) {
  return screen.findByRole("group", { name: artist });
}

function row(block: HTMLElement, original_name: string | RegExp) {
  return within(block).findByRole("button", { name: original_name });
}

beforeEach(() => {
  mockedApiFetch.mockReset();
  serve();
});

describe("the Resolution Center's tabs", () => {
  it("opens on To review, with By artist beside it", async () => {
    renderPage();

    // The first two only: PR 3 adds "Check links" after them (S8), so a third tab passes here.
    const tabs = screen.getAllByRole("tab").slice(0, 2);
    expect(tabs.map((tab) => tab.textContent)).toEqual(["To review", "By artist"]);
    expect(tabs.map((tab) => tab.getAttribute("aria-selected"))).toEqual(["true", "false"]);
    expect(await screen.findByText("Queue is empty")).toBeDefined();
    expect(screen.queryByRole("group", { name: "Nelly" })).toBeNull();
  });

  it("switches to By artist, and back to the queue", async () => {
    openByArtist();

    expect(await group("Nelly")).toBeDefined();
    expect(screen.getByRole("tab", { name: "By artist" }).getAttribute("aria-selected")).toBe(
      "true"
    );
    expect(screen.queryByText("Queue is empty")).toBeNull();

    fireEvent.click(screen.getByRole("tab", { name: "To review" }));

    expect(await screen.findByText("Queue is empty")).toBeDefined();
    expect(screen.queryByRole("group", { name: "Nelly" })).toBeNull();
  });
});

describe("the By artist lists", () => {
  it("shows each artist with its names, and the names not linked yet below them", async () => {
    openByArtist();

    const nellys = await group("Nelly");
    expect(within(nellys).getByText("US rapper")).toBeDefined();
    expect((await row(nellys, /^NELLY\b/)).textContent).toContain("11,123 plays");
    // The other performer is named on the row: "+ Jagged Edge" under Nelly, and the reverse.
    expect((await row(nellys, /JAGGED EDGE\/NELLY/)).textContent).toContain("+ Jagged Edge");
    const edges = await group("Jagged Edge");
    expect((await row(edges, /JAGGED EDGE\/NELLY/)).textContent).toContain("+ Nelly");

    const unlinked = await group("Not linked yet");
    expect((await row(unlinked, /NELLY\/P\. DIDDY\/MURPHY LEE/)).textContent).toContain(
      "1,909 plays"
    );
    expect(edges.compareDocumentPosition(unlinked) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("keeps two artists with the same name apart", async () => {
    const nirvana = { name: "Nirvana", plays: 1 };
    serve({
      groups: () => ({
        groups: [
          {
            ...nirvana,
            artist_id: EDGE,
            mbid: "mbid-us",
            disambiguation: "US grunge band",
            names: [name(BOTH, "NIRVANA", 1)],
          },
          {
            ...nirvana,
            artist_id: NELLY,
            mbid: "mbid-uk",
            disambiguation: "60s band from the UK",
            names: [name(PLAIN, "NIRVANA UK", 1)],
          },
        ],
        group_total: 2,
        total: 2,
      }),
    });
    openByArtist();

    const blocks = await screen.findAllByRole("group", { name: "Nirvana" });
    expect(blocks).toHaveLength(2);
    expect(within(blocks[0]).getByText("US grunge band")).toBeDefined();
    expect(within(blocks[1]).getByText("60s band from the UK")).toBeDefined();
    expect(within(blocks[0]).getAllByRole("button")).toHaveLength(1);
    expect(within(blocks[1]).getAllByRole("button")).toHaveLength(1);
  });

  it("says an artist's name isn't fetched yet and links MusicBrainz, never showing the MBID", async () => {
    const stub = { artist_id: STUB, name: null, mbid: STUB_MBID };
    serve({
      groups: () => ({
        groups: [
          { ...stub, disambiguation: null, plays: 5, names: [name(BOTH, "5TH DIMENSION", 5)] },
          { ...nelly, disambiguation: null, plays: 2, names: [name(PLAIN, "NELLY", 2, [stub])] },
        ],
        group_total: 2,
        total: 2,
      }),
    });
    openByArtist();

    const block = await group("Name not fetched yet");
    expect(within(block).getByRole("link").getAttribute("href")).toBe(
      `https://musicbrainz.org/artist/${STUB_MBID}`
    );
    expect((await row(await group("Nelly"), /^NELLY\b/)).textContent).toContain(
      "+ Name not fetched yet"
    );
    expect(document.body.textContent).not.toContain(STUB_MBID);
  });

  it("selects a name under one artist only, though it is listed under two", async () => {
    openByArtist();
    const underEdge = await row(await group("Jagged Edge"), /JAGGED EDGE\/NELLY/);
    const underNelly = await row(await group("Nelly"), /JAGGED EDGE\/NELLY/);

    fireEvent.click(underEdge);
    await waitFor(() => expect(underEdge.getAttribute("aria-current")).toBe("true"));
    expect(underNelly.getAttribute("aria-current")).not.toBe("true");

    fireEvent.click(underNelly);
    await waitFor(() => expect(underNelly.getAttribute("aria-current")).toBe("true"));
    expect(underEdge.getAttribute("aria-current")).not.toBe("true");
  });

  it("pages each list on its own: 25 artists, 50 names", async () => {
    serve({
      groups: () => ({ ...GROUPS, group_total: 60, total: 70 }),
      unlinked: () => ({ ...UNLINKED, total: 120 }),
    });
    openByArtist();
    const artistPages = await screen.findByRole("navigation", { name: "Artist pages" });
    const namePages = await screen.findByRole("navigation", { name: "Not linked yet pages" });
    expect(artistPages.textContent).toContain("Page 1 of 3");
    expect(namePages.textContent).toContain("Page 1 of 3");

    fireEvent.click(within(namePages).getByRole("button", { name: /Next/ }));
    await waitFor(() =>
      expect(calls("/unlinked-names").map((url) => params(url).get("offset"))).toEqual(["0", "50"])
    );
    expect(params(calls("/unlinked-names")[1]).get("limit")).toBe("50");
    expect(calls("/artist-groups").map((url) => params(url).get("offset"))).toEqual(["0"]);

    fireEvent.click(
      within(screen.getByRole("navigation", { name: "Artist pages" })).getByRole("button", {
        name: /Next/,
      })
    );
    await waitFor(() =>
      expect(calls("/artist-groups").map((url) => params(url).get("offset"))).toEqual(["0", "25"])
    );
    expect(params(calls("/artist-groups")[1]).get("limit")).toBe("25");
    expect(calls("/unlinked-names")).toHaveLength(2);
  });

  it("searches both lists, each from its first page", async () => {
    serve({
      groups: () => ({ ...GROUPS, group_total: 60, total: 70 }),
      unlinked: () => ({ ...UNLINKED, total: 120 }),
    });
    openByArtist();
    for (const pages of ["Artist pages", "Not linked yet pages"]) {
      const nav = await screen.findByRole("navigation", { name: pages });
      fireEvent.click(within(nav).getByRole("button", { name: /Next/ }));
      await waitFor(() =>
        expect(screen.getByRole("navigation", { name: pages }).textContent).toContain("Page 2 of 3")
      );
    }

    fireEvent.change(screen.getByRole("searchbox", { name: "Search names and artists" }), {
      target: { value: "r&b %" },
    });

    for (const list of ["/artist-groups", "/unlinked-names"]) {
      await waitFor(() => {
        const last = params(calls(list).at(-1) ?? "");
        expect([last.get("q"), last.get("offset")]).toEqual(["r&b %", "0"]);
      });
    }
  });
});

describe("the By artist lists with nothing to show", () => {
  it("says so for each list, and for a search that finds nothing", async () => {
    serve({ groups: () => NO_GROUPS, unlinked: () => NO_NAMES });
    openByArtist();

    expect(await screen.findByText("No names are linked to an artist yet.")).toBeDefined();
    expect(await screen.findByText("Every name is linked.")).toBeDefined();

    fireEvent.change(screen.getByRole("searchbox", { name: "Search names and artists" }), {
      target: { value: "zzz" },
    });

    expect(await screen.findByText("No linked names match this search.")).toBeDefined();
    expect(await screen.findByText("No unlinked names match this search.")).toBeDefined();
  });

  it("doesn't call a list empty while it loads", async () => {
    let arrive: (value: unknown) => void = () => {};
    serve({
      groups: () => new Promise((resolve) => (arrive = resolve)),
      unlinked: () => NO_NAMES,
    });
    openByArtist();

    expect(await screen.findByText("Every name is linked.")).toBeDefined();
    expect(screen.queryByText("No names are linked to an artist yet.")).toBeNull();
    arrive(NO_GROUPS);
    expect(await screen.findByText("No names are linked to an artist yet.")).toBeDefined();
  });

  it("shows one list's error beside the other list", async () => {
    const fail = () => Promise.reject(new Error("boom"));
    serve({ groups: fail });
    openByArtist();
    expect(await screen.findByText("Failed to load the artists.")).toBeDefined();
    expect(await row(await group("Not linked yet"), /NELLY\/P\. DIDDY/)).toBeDefined();
    expect(screen.queryByText("No names are linked to an artist yet.")).toBeNull();
  });

  it("shows an error in place of the names not linked yet", async () => {
    serve({ unlinked: () => Promise.reject(new Error("boom")) });
    openByArtist();
    expect(await screen.findByText("Failed to load the names not linked yet.")).toBeDefined();
    expect(await group("Nelly")).toBeDefined();
    expect(screen.queryByText("Every name is linked.")).toBeNull();
  });

  it("says when a name's detail can't be loaded", async () => {
    serve({ detail: () => Promise.reject(new Error("boom")) });
    openByArtist();
    fireEvent.click(await row(await group("Jagged Edge"), /JAGGED EDGE\/NELLY/));
    expect(await screen.findByText("Failed to load this name.")).toBeDefined();
  });
});

describe("a name's panel", () => {
  it("adds a performer from the library, and every list is fetched again", async () => {
    let added = false;
    serve({
      detail: () =>
        detail(BOTH, "JAGGED EDGE/NELLY", added ? [link(edge), link(nelly)] : [link(edge)]),
    });
    openByArtist();
    fireEvent.click(await row(await group("Jagged Edge"), /JAGGED EDGE\/NELLY/));

    const performers = await screen.findByRole("list", { name: "Performers" });
    expect(within(performers).getAllByRole("listitem")).toHaveLength(1);
    expect(performers.textContent).toContain("Jagged Edge");
    expect(calls(`/matching/artists/${BOTH}`)).toEqual([`/api/v1/matching/artists/${BOTH}`]);
    const before = { groups: calls("/artist-groups").length, queue: calls("/queue").length };

    fireEvent.click(screen.getByRole("button", { name: /^\+ Add performer from library/ }));
    const search = screen.getByRole("complementary", { name: "Search artists" });
    added = true;
    fireEvent.change(search.querySelector('input[type="search"]') as HTMLInputElement, {
      target: { value: "nelly" },
    });
    fireEvent.click(await within(search).findByRole("button", { name: /Nelly/ }));

    await waitFor(() =>
      expect(
        within(screen.getByRole("list", { name: "Performers" })).getAllByRole("listitem")
      ).toHaveLength(2)
    );
    const resolve = mockedApiFetch.mock.calls.filter(([url]) => String(url).endsWith("/resolve"));
    expect(resolve).toHaveLength(1);
    expect(resolve[0][0]).toBe(`/api/v1/matching/artists/${BOTH}/resolve`);
    expect(JSON.parse(String(resolve[0][1]?.body))).toEqual({
      match_status: "manual_matched",
      target_artist_id: "mbid-nelly",
    });
    await waitFor(() => expect(calls("/artist-groups").length).toBeGreaterThan(before.groups));
    fireEvent.click(screen.getByRole("tab", { name: "To review" }));
    await waitFor(() => expect(calls("/queue").length).toBeGreaterThan(before.queue));
  });

  it("shows a matched name's finished songs", async () => {
    openByArtist();
    fireEvent.click(await row(await group("Jagged Edge"), /JAGGED EDGE\/NELLY/));

    expect(await screen.findByText(/Resolved \(1\)/)).toBeDefined();
    expect(screen.queryByText("No identities for this artist.")).toBeNull();
  });

  it("opens a name not linked yet with today's search buttons", async () => {
    serve({ detail: () => detail(LOOSE, "NELLY/P. DIDDY/MURPHY LEE", [], "needs_review") });
    openByArtist();
    fireEvent.click(await row(await group("Not linked yet"), /NELLY\/P\. DIDDY/));

    expect(await screen.findByRole("button", { name: /^Search Library/ })).toBeDefined();
    expect(screen.queryByRole("list", { name: "Performers" })).toBeNull();
    expect(screen.queryByRole("button", { name: /Add performer/ })).toBeNull();
  });

  it("lists the performers in To review too", async () => {
    const { links: _links, ...item } = detail(BOTH, "JAGGED EDGE/NELLY", []);
    serve({ queue: () => ({ items: [item], total: 1 }) });
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: /JAGGED EDGE\/NELLY/ }));

    const performers = await screen.findByRole("list", { name: "Performers" });
    expect(performers.textContent).toContain("Jagged Edge");
    expect(screen.getByRole("button", { name: /^\+ Add performer from library/ })).toBeDefined();
  });
});
