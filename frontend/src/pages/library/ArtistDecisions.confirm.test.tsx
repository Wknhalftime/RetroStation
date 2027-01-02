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

// Artist model phase 5 PR 4 (AUD-R134, AUD-R135): a Merge on the shared artist names does what its
// confirm says, and no more.
//
// - A linker duplicate goes into the one holder of its name that is picked. The other holders are
//   never sent, and the duplicate is never the one that stays.
// - An artist can't stay while it, or the artist it is merged into, has no name yet: its whole group
//   would leave the artist list.
// - The confirm names the artist that stays and each one that moves, by its main artist when it is
//   merged already, on the row or not.
// - After the confirm the list is read again, before anything is sent. If the row's artists, one's
//   main artist or the row itself changed, nothing is sent, and the page says so. A play or a file
//   more changes nothing. Merge stays off from the click until all of it is done.

const mockedApiFetch = vi.mocked(apiFetch);
const LIST = "/api/v1/library/artist-decisions";

type Row = { id: string | null; name: string; reason: string; plays: number; artists: object[] };

const artist = (id: string, files: number, more: object = {}) => ({
  id,
  name: "Nirvana",
  disambiguation: null,
  mbid: `mbid-${id}`,
  files,
  root_id: id,
  root_name: null,
  ...more,
});
const unnamed = (id: string, files: number) => artist(id, files, { name: null });

const US = artist("a-us", 31, { disambiguation: "US grunge band" });
const UK = artist("a-uk", 2, { disambiguation: "UK band" });
const LOCAL = artist("a-local", 1, { mbid: null });

const shared = (...artists: object[]): Row => ({
  id: "row-1",
  name: "Nirvana",
  reason: "shared_name",
  plays: 7,
  artists,
});
// The duplicate comes first.
const duplicate = (...artists: object[]): Row => ({
  ...shared(...artists),
  id: null,
  reason: "duplicate",
});

let served: { open: Row[]; kept: Row[] };
let list: () => Promise<unknown>;
let merge: () => Promise<unknown>;

function renderPage(row: Row) {
  served = { open: [row], kept: [] };
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <ArtistDecisions />
      </MemoryRouter>
    </QueryClientProvider>
  );
}

/** Each merge sent, as [artist, the artist it goes into]. */
function merges(): string[][] {
  return mockedApiFetch.mock.calls
    .filter(([, init]) => init?.method !== undefined)
    .map(([url, init]) => [
      url.split("/").at(-2) ?? "",
      JSON.parse(String(init?.body)).primary_id as string,
    ]);
}

const rowShown = () => screen.findByRole("group", { name: "Nirvana" });
const mergeButton = async () =>
  within(await rowShown()).getByRole("button", { name: "Merge" }) as HTMLButtonElement;
const radios = async () => within(await rowShown()).queryAllByRole("radio") as HTMLInputElement[];
const radio = async (name: RegExp) =>
  within(await rowShown()).getByRole("radio", { name }) as HTMLInputElement;

/** Press Merge, and say what the confirm asked. */
async function pressMerge(answer: boolean): Promise<string> {
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(answer);
  fireEvent.click(await mergeButton());
  await waitFor(() => expect(confirm).toHaveBeenCalledTimes(1));
  return String(confirm.mock.calls[0][0]);
}

beforeEach(() => {
  list = () => Promise.resolve(structuredClone(served));
  merge = () => Promise.resolve(undefined);
  mockedApiFetch.mockReset();
  mockedApiFetch.mockImplementation((url: string, init?: RequestInit) => {
    if (init?.method !== undefined) return merge();
    return url === LIST ? list() : Promise.resolve(undefined);
  });
});
afterEach(() => vi.restoreAllMocks());

describe("a linker duplicate", () => {
  it("goes into the holder picked, and the other holders are never sent", async () => {
    renderPage(duplicate(LOCAL, US, UK));

    fireEvent.click(await radio(/UK band/));
    await pressMerge(true);

    await waitFor(() => expect(merges()).toContainEqual(["a-local", "a-uk"]));
    await waitFor(async () => expect((await mergeButton()).disabled).toBe(false));
    expect(merges()).toHaveLength(1);
  });

  it("can't be the one that stays, however many files it has", async () => {
    renderPage(duplicate({ ...LOCAL, files: 90 }, US, UK));

    expect(await radios()).toHaveLength(2);
    expect((await radio(/US grunge band/)).checked).toBe(true);
  });

  it("is the only one the confirm says moves", async () => {
    renderPage(duplicate(LOCAL, US, UK));

    const question = await pressMerge(false);

    expect(question).toContain("Nirvana (US grunge band · 31 files) stays");
    expect(question).toContain("Nirvana (no MusicBrainz ID · 1 file)");
    expect(question).not.toContain("UK band");
    expect(question).toContain("No other artist changes");
  });
});

describe("an artist with no name yet", () => {
  it("isn't preselected, and can't be picked as the one that stays", async () => {
    renderPage(shared(unnamed("a-stub", 90), US, UK));

    const stub = await radio(/Name not fetched yet/);
    expect(stub.disabled).toBe(true);
    expect(stub.checked).toBe(false);
    expect((await radio(/US grunge band/)).checked).toBe(true);
    expect((await rowShown()).textContent).toContain("Can't be the one that stays");
  });

  it("isn't made the one that stays through an artist merged into it", async () => {
    renderPage(shared(artist("a-member", 90, { root_id: "a-stub" }), US));

    expect((await radio(/90 files/)).disabled).toBe(true);
    expect((await radio(/US grunge band/)).checked).toBe(true);
  });

  it("still goes into a named one", async () => {
    renderPage(shared(unnamed("a-stub", 90), US));

    expect(await pressMerge(true)).toContain("Name not fetched yet");

    await waitFor(() => expect(merges()).toEqual([["a-stub", "a-us"]]));
  });

  it.each([
    ["every artist", shared(unnamed("a-one", 3), unnamed("a-two", 1))],
    ["every holder of a duplicate's name", duplicate(LOCAL, unnamed("a-one", 3))],
  ])("leaves no Merge when it is %s", async (_case, row) => {
    renderPage(row);

    expect((await mergeButton()).disabled).toBe(true);
    expect((await radios()).filter((r) => r.checked)).toEqual([]);
  });
});

describe("what the confirm says", () => {
  it("names the artist that stays and each one that leaves", async () => {
    renderPage(shared(US, UK, LOCAL));

    const question = await pressMerge(false);

    expect(question).toContain("Nirvana (US grunge band · 31 files) stays");
    const leaving = question.slice(question.indexOf("leave"));
    expect(leaving).toContain("Nirvana (UK band · 2 files)");
    expect(leaving).toContain("Nirvana (no MusicBrainz ID · 1 file)");
    expect(leaving).not.toContain("US grunge band");
  });

  it("names the main artist that moves, when only one merged into it is on the row", async () => {
    renderPage(shared(US, { ...UK, root_id: "a-main", root_name: "Nirvana 65" }));

    expect((await rowShown()).textContent).toContain("merged into Nirvana 65");
    const question = await pressMerge(true);

    expect(question.slice(question.indexOf("leave"))).toContain("Nirvana 65");
    expect(question).toContain("already merged into");
    await waitFor(() => expect(merges()).toEqual([["a-main", "a-us"]]));
  });

  it("names the main artist that stays, when the one picked is merged into it", async () => {
    renderPage(shared({ ...US, root_id: "a-main", root_name: "Nirvana 65" }, UK));

    const question = await pressMerge(true);

    expect(question).toMatch(/Nirvana 65[^.]* stays/);
    await waitFor(() => expect(merges()).toEqual([["a-uk", "a-main"]]));
  });

  it("says on the row that an artist is merged into one with no name yet", async () => {
    renderPage(shared(US, { ...UK, root_id: "a-main" }));

    expect((await rowShown()).textContent).toContain("merged into an artist with no name yet");
  });
});

describe("a list that changed since it was loaded", () => {
  it("sends nothing when the one that stays was merged elsewhere, and shows the new row", async () => {
    renderPage(shared(US, UK));
    await rowShown();
    served.open = [shared({ ...US, root_id: "a-main", root_name: "Nirvana 65" }, UK)];

    await pressMerge(true);

    expect((await screen.findByRole("alert")).textContent).toMatch(/changed.*Nothing was merged/);
    expect((await rowShown()).textContent).toContain("merged into Nirvana 65");
    expect(merges()).toEqual([]);
    expect((await mergeButton()).disabled).toBe(false);
  });

  it("sends nothing when another artist joined the row", async () => {
    renderPage(shared(US, UK));
    await rowShown();
    served.open = [shared(US, UK, LOCAL)];

    await pressMerge(true);

    expect((await screen.findByRole("alert")).textContent).toMatch(/changed.*Nothing was merged/);
    expect(merges()).toEqual([]);
  });

  it("sends nothing when one that moves was merged elsewhere", async () => {
    renderPage(shared(US, UK, LOCAL));
    await rowShown();
    served.open = [shared(US, UK, { ...LOCAL, root_id: "a-uk", root_name: "Nirvana" })];

    await pressMerge(true);

    expect((await screen.findByRole("alert")).textContent).toMatch(/changed.*Nothing was merged/);
    expect(merges()).toEqual([]);
  });

  it("says it is already decided when the name has left the list", async () => {
    renderPage(shared(US, UK));
    await rowShown();
    served = { open: [], kept: [shared(US, UK)] };

    await pressMerge(true);

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/Nirvana has already been decided.*Nothing was merged/);
    expect(merges()).toEqual([]);
  });

  it("sends nothing when the list can't be read again", async () => {
    renderPage(shared(US, UK));
    await rowShown();
    list = () => Promise.reject(new ServerError(500));

    await pressMerge(true);

    await waitFor(() => expect(document.body.textContent).toContain("Nothing was merged"));
    expect(merges()).toEqual([]);
    expect((await mergeButton()).disabled).toBe(false);
  });

  it("merges when only plays, files and their order changed", async () => {
    renderPage(shared(US, UK));
    await rowShown();
    served.open = [{ ...shared({ ...UK, files: 40 }, US), plays: 8 }];

    await pressMerge(true);

    await waitFor(() => expect(merges()).toEqual([["a-uk", "a-us"]]));
  });

  it("keeps Merge off while it is read, so a second click sends nothing", async () => {
    renderPage(shared(US, UK));
    const button = await mergeButton();
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
    let answer = () => {};
    list = () =>
      new Promise((resolve) => {
        answer = () => resolve(structuredClone(served));
      });

    fireEvent.click(button);
    fireEvent.click(button);

    expect(button.disabled).toBe(true);
    expect(merges()).toEqual([]);
    answer();
    await waitFor(() => expect(merges()).toEqual([["a-uk", "a-us"]]));
    expect(confirm).toHaveBeenCalledTimes(1);
  });

  it("is loaded again when a merge is refused", async () => {
    renderPage(shared(US, UK));
    merge = () => {
      served.open = [shared(US, { ...UK, root_id: "a-main", root_name: "Nirvana 65" })];
      return Promise.reject(new ConflictError("It is merged into another artist"));
    };

    await pressMerge(true);

    expect((await screen.findByRole("alert")).textContent).toContain("merged into another artist");
    await waitFor(async () =>
      expect((await rowShown()).textContent).toContain("merged into Nirvana 65")
    );
  });
});
