// @vitest-environment jsdom
/**
 * Unlink and Replace… on a log name's performers (artist model phase 5 PR 2, SPEC S5, S7a, E4).
 *
 * Both ask first, with the counts the server gives for that very change, and send nothing until
 * Confirm. Replace… picks its new artist with the searches the panel already has. The panel is
 * tested in its page, which holds the searches, the message and the name's detail: so these cases
 * say what the curator sees and what is sent, not how the two share the work.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/api/client", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/client")>()),
  apiFetch: vi.fn(),
}));

import { apiFetch, ConflictError, ServerError } from "@/api/client";
import { MatcherBrowser } from "@/pages/matcher/MatcherBrowser";

const mockedApiFetch = vi.mocked(apiFetch);

const NAME = "cccccccc-0000-4000-8000-000000000001";
const BRYAN = "aaaaaaaa-0000-4000-8000-000000000001";
const STUB = "aaaaaaaa-0000-4000-8000-000000000002";
const STUB_MBID = "bbbbbbbb-0000-4000-8000-000000000002";
const RYAN_MBID = "bbbbbbbb-0000-4000-8000-000000000003";

const bryan = { artist_id: BRYAN, name: "Bryan Adams", mbid: "mbid-bryan" };
const stub = { artist_id: STUB, name: null, mbid: STUB_MBID };

const LINKS_URL = `/api/v1/matching/artists/${NAME}/links`;
const COUNTS = {
  off_air: { lines: 3, plays: 15 },
  kept: { manual: 1, same_name: 2, credited: 4 },
};

function performer(artist: typeof bryan | typeof stub) {
  return { ...artist, disambiguation: null, origin: "manual", merged_into: null };
}

/** What the server holds and answers; a test changes it before it clicks. */
let server: {
  links: ReturnType<typeof performer>[];
  preview: () => unknown;
  change: () => unknown;
};

function answer(url: string, method: string): unknown {
  if (url.startsWith(LINKS_URL)) return method === "GET" ? server.preview() : server.change();
  if (url === `/api/v1/matching/artists/${NAME}`)
    return {
      id: NAME,
      original_name: "RYAN ADAMS",
      normalized_name: "ryan adams",
      match_status: "manual_matched",
      triage_bucket: "blocked",
      candidates: [],
      identities: [],
      links: server.links,
    };
  if (url.startsWith("/api/v1/matching/artist-groups"))
    return {
      groups: [
        {
          ...bryan,
          disambiguation: null,
          plays: 955,
          names: [
            {
              id: NAME,
              original_name: "RYAN ADAMS",
              match_status: "manual_matched",
              plays: 955,
              other_artists: [],
            },
          ],
        },
      ],
      group_total: 1,
      total: 1,
    };
  if (url.startsWith("/api/v1/matching/unlinked-names")) return { names: [], total: 0 };
  if (url.startsWith("/api/v1/matching/queue")) return { items: [], total: 0 };
  if (url.startsWith("/api/v1/matching/mb-artists"))
    return { items: [{ id: RYAN_MBID, name: "Ryan Adams", score: 100 }] };
  if (url.startsWith("/api/v1/library/artists"))
    return { items: [{ id: "artist-ryan", name: "Ryan Adams", mbid: RYAN_MBID }], total: 1 };
  if (url.endsWith("/resolve")) return { id: NAME, match_status: "manual_matched" };
  return {};
}

beforeEach(() => {
  server = {
    links: [performer(bryan), performer(stub)],
    preview: () => COUNTS,
    change: () => ({ id: NAME, match_status: "manual_matched", cascade: COUNTS }),
  };
  mockedApiFetch.mockReset();
  mockedApiFetch.mockImplementation(async (url, options) =>
    answer(String(url), options?.method ?? "GET")
  );
});

interface Sent {
  method: string;
  url: string;
  body: unknown;
}

/** Everything sent that could change something. */
function sent(): Sent[] {
  return mockedApiFetch.mock.calls
    .map(([url, options]) => ({
      method: options?.method ?? "GET",
      url: String(url),
      body: options?.body ? JSON.parse(String(options.body)) : undefined,
    }))
    .filter(({ method }) => method !== "GET");
}

function asked(url: string): number {
  return mockedApiFetch.mock.calls.filter(([called]) => String(called) === url).length;
}

const fetched = () => asked(`/api/v1/matching/artists/${NAME}`);

/** Open RYAN ADAMS in By artist; the page with its performers. */
async function openName() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <MatcherBrowser />
    </QueryClientProvider>
  );
  fireEvent.click(screen.getByRole("tab", { name: "By artist" }));
  const group = await screen.findByRole("group", { name: "Bryan Adams" });
  fireEvent.click(await within(group).findByRole("button", { name: /RYAN ADAMS/ }));
  await screen.findByRole("list", { name: "Performers" });
}

function click(name: RegExp) {
  fireEvent.click(screen.getByRole("button", { name }));
}

/** Replace… on Bryan Adams, as far as the pick of Ryan Adams in one of the two searches. */
async function pickRyan(source: "library" | "MusicBrainz") {
  click(/^Replace Bryan Adams/);
  click(new RegExp(`^From (the )?${source}`));
  await pickIn(source);
}

async function pickIn(source: "library" | "MusicBrainz") {
  const search = screen.getByRole("complementary", {
    name: source === "library" ? "Search artists" : "Search MusicBrainz artists",
  });
  fireEvent.change(search.querySelector('input[type="search"]') as HTMLInputElement, {
    target: { value: "ryan" },
  });
  fireEvent.click(await within(search).findByRole("button", { name: /Ryan Adams/ }));
}

const dialog = () => screen.findByRole("alertdialog");

describe("Unlink", () => {
  it("is offered on each performer, and asks first with the counts", async () => {
    await openName();
    const items = within(screen.getByRole("list", { name: "Performers" })).getAllByRole("listitem");
    for (const item of items) {
      expect(within(item).getByRole("button", { name: /^Unlink/ })).toBeDefined();
      expect(within(item).getByRole("button", { name: /^Replace/ })).toBeDefined();
    }

    click(/^Unlink Bryan Adams/);

    const asks = await dialog();
    await waitFor(() => expect(asks.textContent).toMatch(/3 songs \(15 plays\) go off air/));
    expect(asks.textContent).toMatch(/7 stay/);
    expect(asks.textContent).toMatch(/Unlink Bryan Adams/);
    expect(asked(`${LINKS_URL}/${BRYAN}/off-air-preview`)).toBe(1);
    expect(sent()).toEqual([]);
  });

  it("unlinks on Confirm, says what it did, and shows the performers left", async () => {
    await openName();
    click(/^Unlink Bryan Adams/);
    const confirm = await within(await dialog()).findByRole("button", { name: /^Confirm/ });

    server.links = [performer(stub)];
    fireEvent.click(confirm);

    const said = await screen.findByText(/Unlinked Bryan Adams/);
    expect(said.textContent).toMatch(/3 songs \(15 plays\) went off air; 7 stayed/);
    expect(sent()).toEqual([{ method: "DELETE", url: `${LINKS_URL}/${BRYAN}`, body: undefined }]);
    await waitFor(() =>
      expect(
        within(screen.getByRole("list", { name: "Performers" })).getAllByRole("listitem")
      ).toHaveLength(1)
    );
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });

  it("sends nothing on Cancel", async () => {
    await openName();
    click(/^Unlink Bryan Adams/);
    fireEvent.click(within(await dialog()).getByRole("button", { name: "Cancel" }));

    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(screen.getByRole("button", { name: /^Unlink Bryan Adams/ })).toBeDefined();
    expect(sent()).toEqual([]);
  });

  it("never shows the MBID of a performer whose name isn't fetched yet", async () => {
    await openName();
    click(/^Unlink Name not fetched yet/);

    const asks = await dialog();
    await waitFor(() => expect(asks.textContent).toMatch(/go off air/));
    expect(asks.textContent).toContain("Name not fetched yet");
    expect(document.body.textContent).not.toContain(STUB_MBID);
  });
});

describe("Replace…", () => {
  it.each([
    ["library" as const, { target_artist_id: RYAN_MBID }],
    // The name is sent only for a MusicBrainz pick, which the library may not hold (S7a).
    ["MusicBrainz" as const, { target_artist_id: RYAN_MBID, target_name: "Ryan Adams" }],
  ])("asks with the counts for the artist picked from %s, then sends it", async (source, body) => {
    await openName();
    await pickRyan(source);

    const asks = await dialog();
    await waitFor(() => expect(asks.textContent).toMatch(/3 songs \(15 plays\) go off air/));
    expect(asks.textContent).toMatch(/7 stay/);
    expect(asks.textContent).toMatch(/Replace Bryan Adams with Ryan Adams/);
    expect(asked(`${LINKS_URL}/${BRYAN}/off-air-preview?target=${RYAN_MBID}`)).toBe(1);
    expect(sent()).toEqual([]);

    fireEvent.click(within(asks).getByRole("button", { name: /^Confirm/ }));

    const said = await screen.findByText(/Replaced Bryan Adams with Ryan Adams/);
    expect(said.textContent).toMatch(/3 songs \(15 plays\) went off air; 7 stayed/);
    expect(sent()).toEqual([{ method: "POST", url: `${LINKS_URL}/${BRYAN}/replace`, body }]);
  });

  it("sends nothing on Cancel", async () => {
    await openName();
    await pickRyan("library");
    fireEvent.click(within(await dialog()).getByRole("button", { name: "Cancel" }));

    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(sent()).toEqual([]);
  });

  it("adds, not replaces, after a Replace… given up", async () => {
    await openName();
    await pickRyan("library");
    fireEvent.click(within(await dialog()).getByRole("button", { name: "Cancel" }));

    click(/^\+ Add performer from library/);
    await pickIn("library");

    await waitFor(() => expect(sent().map(({ url }) => url)).toHaveLength(1));
    expect(sent()[0].url).toBe(`/api/v1/matching/artists/${NAME}/resolve`);
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });
});

describe("a performer added from MusicBrainz", () => {
  it("is sent with the name picked", async () => {
    await openName();
    click(/^\+ Add performer from MusicBrainz/);
    await pickIn("MusicBrainz");

    await waitFor(() => expect(sent()).toHaveLength(1));
    expect(sent()[0].body).toEqual({
      match_status: "manual_matched",
      target_artist_id: RYAN_MBID,
      target_name: "Ryan Adams",
    });
  });
});

describe("when it can't be done", () => {
  const changes: [string, () => Promise<void>][] = [
    ["Unlink", async () => click(/^Unlink Bryan Adams/)],
    ["Replace", () => pickRyan("library")],
  ];

  it.each(changes)(
    "%s: a link that had already changed is said, and the name fetched again",
    async (_which, ask) => {
      await openName();
      await ask();
      const confirm = await within(await dialog()).findByRole("button", { name: /^Confirm/ });
      const before = fetched();

      server.change = () => {
        throw new ConflictError("the link is not active");
      };
      server.links = [performer(stub)];
      fireEvent.click(confirm);

      expect(await screen.findByText(/already changed/i)).toBeDefined();
      await waitFor(() => expect(fetched()).toBeGreaterThan(before));
      await waitFor(() =>
        expect(screen.queryByRole("button", { name: /^Unlink Bryan Adams/ })).toBeNull()
      );
      expect(screen.queryByRole("alertdialog")).toBeNull();
      expect(screen.getByText(/already changed/i)).toBeDefined();
    }
  );

  it.each(changes)(
    "%s: a link that had changed before the counts is said the same way",
    async (_which, ask) => {
      await openName();
      const before = fetched();
      server.preview = () => {
        throw new ConflictError("the link is not active");
      };
      await ask();

      expect(await screen.findByText(/already changed/i)).toBeDefined();
      await waitFor(() => expect(fetched()).toBeGreaterThan(before));
      expect(sent()).toEqual([]);
    }
  );

  it.each(changes)("%s: any other failure is shown and can be tried again", async (_which, ask) => {
    await openName();
    await ask();
    const asks = await dialog();
    const confirm = await within(asks).findByRole("button", { name: /^Confirm/ });
    server.change = () => {
      throw new ServerError(503, "unavailable");
    };
    fireEvent.click(confirm);

    expect(await within(asks).findByText(/unavailable/)).toBeDefined();
    expect(screen.queryByText(/already changed/i)).toBeNull();
    expect(within(asks).getByRole("button", { name: /^Confirm/ })).toBeDefined();
  });

  it.each(changes)("%s: no Confirm while the counts are missing", async (_which, ask) => {
    await openName();
    server.preview = () => {
      throw new ServerError(503, "no counts today");
    };
    await ask();

    const asks = await dialog();
    expect(await within(asks).findByText(/no counts today/)).toBeDefined();
    expect(within(asks).queryByRole("button", { name: /^Confirm/ })).toBeNull();
  });
});
