// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";

vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, apiFetch: vi.fn() };
});

import { ConflictError, ServerError, apiFetch } from "@/api/client";
import { ArtistDecisions } from "./ArtistDecisions";

// Artist model phase 5 PR 4, SPEC S10 to S12, E10, E11 (AUD-R134, AUD-R135): the shared artist
// names, each merged or kept separate.
//
// - Two tabs, "To decide" with its number of rows, and "Kept separate". Each name is a group named
//   by it, with its plays and its artists: name, disambiguation, files, and the MusicBrainz page,
//   which tells two acts of one name apart. An artist with no name yet never shows its MBID.
// - Merge keeps the artist picked, the one with the most files at first. Once confirmed, it sends
//   today's merge route the main artist of each other merge group, never a merged artist (the route
//   refuses one), into the main artist of the picked one's group, one at a time.
// - A merge that fails says so; the others are still sent and stand, and the row stays with what is
//   left (E10).
// - Keep separate, and Undo on the second tab, ask nothing. A linker duplicate has only Merge, or,
//   with no other holder of its name, a link to its artist page, where the merge search is.

const mockedApiFetch = vi.mocked(apiFetch);
const DECISIONS = "/api/v1/library/artist-decisions";

type Artist = {
  id: string;
  name: string | null;
  disambiguation: string | null;
  mbid: string | null;
  files: number;
  root_id: string;
};
type Row = { id: string | null; name: string; reason: string; plays: number; artists: Artist[] };

function artist(id: string, name: string | null, files: number, more: Partial<Artist> = {}) {
  return { id, name, files, disambiguation: null, mbid: `mbid-${id}`, root_id: id, ...more };
}

// The band has the most files and isn't first.
const ALICE: Row = {
  id: "row-alice",
  name: "Alice Cooper",
  reason: "shared_name",
  plays: 1623,
  artists: [
    artist("a-singer", "Alice Cooper", 3),
    artist("a-band", "Alice Cooper", 31, { disambiguation: "the band, active 1964–1975" }),
    artist("a-local", "Alice Cooper", 1, { mbid: null }),
  ],
};
const SLASH: Row = {
  id: "row-slash",
  name: "Slash",
  reason: "shared_name",
  plays: 536,
  artists: [artist("a-slash", "Slash", 12), artist("a-other", "Slash", 2)],
};

let served: { open: Row[]; kept: Row[] };
type Write = (url: string, method: string) => Promise<unknown>;

function serve(write: Write = () => Promise.resolve(undefined)) {
  mockedApiFetch.mockImplementation((url: string, init?: RequestInit) => {
    if (init?.method !== undefined) return write(url, init.method);
    if (url === DECISIONS) return Promise.resolve(structuredClone(served));
    return Promise.resolve(undefined);
  });
}

function writes(): [string, string][] {
  return mockedApiFetch.mock.calls
    .filter(([, init]) => init?.method !== undefined)
    .map(([url, init]) => [String(init?.method), url]);
}

/** Each merge sent, as [artist, main artist], in order. */
function merges(): [string, string][] {
  return mockedApiFetch.mock.calls
    .filter(([url, init]) => init?.method === "POST" && url.endsWith("/merge"))
    .map(([url, init]) => [
      url.split("/").at(-2) ?? "",
      JSON.parse(String(init?.body)).primary_id as string,
    ]);
}

function listReads(): number {
  return mockedApiFetch.mock.calls.filter(
    ([url, init]) => url === DECISIONS && init?.method === undefined
  ).length;
}

function renderPage() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ArtistDecisions />
      </MemoryRouter>
    </QueryClientProvider>
  );
}

const rowOf = (name: string) => screen.findByRole("group", { name });
const tab = (name: RegExp) => screen.getByRole("tab", { name });
const button = (row: HTMLElement, name: string) => within(row).getByRole("button", { name });
const radio = (row: HTMLElement, name: RegExp) =>
  within(row).getByRole("radio", { name }) as HTMLInputElement;

async function openKept() {
  fireEvent.click(await screen.findByRole("tab", { name: /Kept separate/ }));
}

beforeEach(() => {
  mockedApiFetch.mockReset();
  served = { open: [ALICE, SLASH], kept: [] };
  serve();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("ArtistDecisions: the names to decide", () => {
  it("lists each name with its plays and its artists, and says how many there are", async () => {
    renderPage();

    const alice = await rowOf("Alice Cooper");
    expect(alice.textContent).toContain("1,623 plays");
    expect(alice.textContent).toContain("the band, active 1964–1975");
    for (const files of [/\b31 files/, /\b3 files/, /\b1 file\b/]) {
      expect(radio(alice, files)).toBeTruthy();
    }
    expect((await rowOf("Slash")).textContent).toContain("536 plays");
    expect(tab(/To decide/).getAttribute("aria-selected")).toBe("true");
    expect(tab(/To decide/).textContent).toMatch(/\b2\b/);
    expect(screen.getByRole("heading", { name: "Shared artist names" })).toBeTruthy();
  });

  it("links each artist's MusicBrainz page, and none for a name-only artist", async () => {
    renderPage();

    const alice = await rowOf("Alice Cooper");
    const links = within(alice)
      .getAllByRole("link")
      .map((link) => link.getAttribute("href"));
    const musicbrainz = links.filter((href) => href?.startsWith("https://musicbrainz.org/"));
    expect(musicbrainz.sort()).toEqual([
      "https://musicbrainz.org/artist/mbid-a-band",
      "https://musicbrainz.org/artist/mbid-a-singer",
    ]);
  });

  it("never shows an MBID for an artist whose name isn't fetched yet", async () => {
    served.open = [{ ...SLASH, artists: [SLASH.artists[0], artist("a-stub", null, 1)] }];
    renderPage();

    const slash = await rowOf("Slash");
    expect(radio(slash, /Name not fetched yet/)).toBeTruthy();
    expect(slash.textContent).not.toContain("mbid-a-stub");
  });

  it("says so when there is nothing to decide, and nothing kept separate", async () => {
    served = { open: [], kept: [] };
    renderPage();

    expect(await screen.findByText(/No shared names to decide/)).toBeTruthy();
    await openKept();
    expect(await screen.findByText(/No names kept separate/)).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("shows an error and no number when the list doesn't load", async () => {
    mockedApiFetch.mockRejectedValue(new ServerError(500));
    renderPage();

    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(tab(/To decide/).textContent).not.toMatch(/\d/);
    expect(screen.queryByText(/No shared names to decide/)).toBeNull();
  });
});

describe("ArtistDecisions: Merge", () => {
  it("has the artist with the most files picked, and sends nothing before the confirm", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    renderPage();
    const alice = await rowOf("Alice Cooper");

    expect(radio(alice, /\b31 files/).checked).toBe(true);
    expect(radio(alice, /\b3 files/).checked).toBe(false);
    fireEvent.click(button(alice, "Merge"));

    expect(confirm).toHaveBeenCalledTimes(1);
    expect(confirm.mock.calls[0][0]).toContain("Alice Cooper");
    expect(confirm.mock.calls[0][0]).toContain("Unmerge undoes it");
    expect(writes()).toEqual([]);
  });

  it("merges the others into the artist picked, one at a time, and loads the list again", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const waiting: (() => void)[] = [];
    serve(
      () =>
        new Promise((resolve) => {
          waiting.push(() => resolve(undefined));
        })
    );
    renderPage();
    const alice = await rowOf("Alice Cooper");

    fireEvent.click(radio(alice, /\b3 files/));
    fireEvent.click(button(alice, "Merge"));

    await waitFor(() => expect(waiting).toHaveLength(1));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(merges()).toHaveLength(1); // the second waits for the first
    served.open = [SLASH];
    waiting[0]();
    await waitFor(() => expect(waiting).toHaveLength(2));
    waiting[1]();

    await waitFor(() => expect(screen.queryByRole("group", { name: "Alice Cooper" })).toBeNull());
    expect(merges().sort()).toEqual([
      ["a-band", "a-singer"],
      ["a-local", "a-singer"],
    ]);
    expect(writes()).toHaveLength(2);
    expect(tab(/To decide/).textContent).toMatch(/\b1\b/);
  });

  it("sends each merge group's main artist, once, and never a merged artist", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    served.open = [
      {
        ...ALICE,
        artists: [
          artist("a-band", "Alice Cooper", 31),
          artist("a-one", "Alice Cooper", 3, { root_id: "a-main" }),
          artist("a-two", "Alice Cooper", 2, { root_id: "a-main" }),
        ],
      },
    ];
    renderPage();

    fireEvent.click(button(await rowOf("Alice Cooper"), "Merge"));

    await waitFor(() => expect(listReads()).toBe(2));
    expect(merges()).toEqual([["a-main", "a-band"]]);
  });

  it("merges into the picked artist's own main artist when it is merged already", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    served.open = [
      {
        ...ALICE,
        artists: [
          artist("a-member", "Alice Cooper", 31, { root_id: "a-main" }),
          artist("a-main", "Alice Cooper", 3),
          artist("a-other", "Alice Cooper", 2),
        ],
      },
    ];
    renderPage();

    fireEvent.click(button(await rowOf("Alice Cooper"), "Merge"));

    await waitFor(() => expect(listReads()).toBe(2));
    expect(merges()).toEqual([["a-other", "a-main"]]);
  });

  it("partial_merge: one that fails says why, and the others stand", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    let sent = 0;
    serve(() => {
      sent += 1;
      if (sent === 1) return Promise.reject(new ConflictError("It is merged into another artist"));
      served.open = [{ ...ALICE, artists: ALICE.artists.slice(0, 2) }, SLASH];
      return Promise.resolve(undefined);
    });
    renderPage();

    fireEvent.click(button(await rowOf("Alice Cooper"), "Merge"));

    await waitFor(async () =>
      expect(within(await rowOf("Alice Cooper")).getAllByRole("radio")).toHaveLength(2)
    );
    expect(
      merges()
        .map(([id]) => id)
        .sort()
    ).toEqual(["a-local", "a-singer"]);
    expect((await screen.findByRole("alert")).textContent).toContain(
      "It is merged into another artist"
    );
    expect(button(await rowOf("Alice Cooper"), "Merge")).toHaveProperty("disabled", false);
  });
});

describe("ArtistDecisions: Keep separate", () => {
  it("keeps a name separate without asking, and it moves to the other tab", async () => {
    const confirm = vi.spyOn(window, "confirm");
    serve(() => {
      served = { open: [SLASH], kept: [ALICE] };
      return Promise.resolve(undefined);
    });
    renderPage();

    fireEvent.click(button(await rowOf("Alice Cooper"), "Keep separate"));

    await waitFor(() => expect(screen.queryByRole("group", { name: "Alice Cooper" })).toBeNull());
    expect(writes()).toEqual([["PUT", `${DECISIONS}/row-alice/keep-separate`]]);
    expect(confirm).not.toHaveBeenCalled();
    await openKept();
    expect(await rowOf("Alice Cooper")).toBeTruthy();
    expect(screen.queryByRole("group", { name: "Slash" })).toBeNull();
  });

  it("Undo puts a kept name back; it is the only thing offered there", async () => {
    served = { open: [SLASH], kept: [ALICE] };
    serve(() => {
      served = { open: [ALICE, SLASH], kept: [] };
      return Promise.resolve(undefined);
    });
    renderPage();
    await openKept();
    const alice = await rowOf("Alice Cooper");
    expect(alice.textContent).toContain("the band, active 1964–1975");
    expect(within(alice).getAllByRole("button")).toHaveLength(1);

    fireEvent.click(button(alice, "Undo"));

    expect(await screen.findByText(/No names kept separate/)).toBeTruthy();
    expect(writes()).toEqual([["DELETE", `${DECISIONS}/row-alice/keep-separate`]]);
    fireEvent.click(tab(/To decide/));
    expect(await rowOf("Alice Cooper")).toBeTruthy();
  });

  it("says so when it fails, and the name stays", async () => {
    serve(() => Promise.reject(new ServerError(500)));
    renderPage();

    fireEvent.click(button(await rowOf("Alice Cooper"), "Keep separate"));

    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(await rowOf("Alice Cooper")).toBeTruthy();
  });
});

describe("ArtistDecisions: a linker duplicate (S12)", () => {
  const LOCAL = artist("a-local", "Prince", 4, { mbid: null });

  it("offers Merge only, with the artists that hold its name", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const artists = [LOCAL, artist("a-prince", "Prince", 9)];
    served.open = [{ id: null, name: "Prince", reason: "duplicate", plays: 7, artists }];
    renderPage();

    const prince = await rowOf("Prince");
    expect(within(prince).queryByRole("button", { name: "Keep separate" })).toBeNull();
    fireEvent.click(button(prince, "Merge"));

    await waitFor(() => expect(merges()).toEqual([["a-local", "a-prince"]]));
  });

  it("links its artist page when no other artist holds its name", async () => {
    served.open = [{ id: null, name: "Prince", reason: "duplicate", plays: 7, artists: [LOCAL] }];
    renderPage();

    const prince = await rowOf("Prince");
    const links = within(prince).getAllByRole("link");
    expect(links.map((link) => link.getAttribute("href"))).toContain("/library/artists/a-local");
    expect(within(prince).queryByRole("button")).toBeNull();
  });
});
