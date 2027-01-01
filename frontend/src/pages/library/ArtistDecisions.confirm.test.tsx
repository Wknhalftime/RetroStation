// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";

vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, apiFetch: vi.fn() };
});

import { ConflictError, apiFetch } from "@/api/client";
import { ArtistDecisions } from "./ArtistDecisions";

// Artist model phase 5 PR 4: the confirm says which artist stays, in words that tell it from
// another of its name. And a merge that is refused loads the list again, since what it refused may
// have been merged on another page.

const mockedApiFetch = vi.mocked(apiFetch);
const LIST = "/api/v1/library/artist-decisions";

const artist = (id: string, files: number, more: object = {}) => ({
  id,
  name: "Prince",
  disambiguation: null,
  mbid: `mbid-${id}`,
  files,
  root_id: id,
  ...more,
});

function renderRow(artists: object[], merge: () => Promise<unknown> = async () => undefined) {
  const row = { id: null, name: "Prince", reason: "duplicate", plays: 7, artists };
  mockedApiFetch.mockImplementation((url: string, init?: RequestInit) => {
    if (init?.method !== undefined) return merge();
    return Promise.resolve(url === LIST ? { open: [row], kept: [] } : undefined);
  });
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <ArtistDecisions />
      </MemoryRouter>
    </QueryClientProvider>
  );
}

async function pressMerge() {
  const row = await screen.findByRole("group", { name: "Prince" });
  fireEvent.click(within(row).getByRole("button", { name: "Merge" }));
}

beforeEach(() => mockedApiFetch.mockReset());
afterEach(() => vi.restoreAllMocks());

describe("ArtistDecisions: what the confirm says stays", () => {
  it.each([
    [
      "the name-only duplicate, when it has the most files",
      [artist("a-local", 9, { mbid: null }), artist("a-prince", 4)],
      "Prince (no MusicBrainz ID · 9 files) stays",
    ],
    [
      "the picked artist by its disambiguation",
      [artist("a-local", 1, { mbid: null }), artist("a-prince", 4, { disambiguation: "singer" })],
      "Prince (singer · 4 files) stays",
    ],
    [
      "the main artist of a picked artist that is merged already",
      [artist("a-member", 9, { root_id: "a-main" }), artist("a-main", 2), artist("a-other", 1)],
      "Prince (2 files) stays",
    ],
    [
      "that main artist without its name, when it isn't on the row",
      [artist("a-member", 9, { root_id: "a-elsewhere" }), artist("a-other", 1)],
      "The artist that Prince (9 files) is merged into stays",
    ],
  ])("names %s", async (_case, artists, words) => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    renderRow(artists);

    await pressMerge();

    expect(confirm.mock.calls[0][0]).toContain(words);
  });
});

it("loads the list again when every merge is refused", async () => {
  vi.spyOn(window, "confirm").mockReturnValue(true);
  renderRow([artist("a-local", 1, { mbid: null }), artist("a-prince", 4)], () =>
    Promise.reject(new ConflictError("It is merged into another artist"))
  );

  await pressMerge();

  expect((await screen.findByRole("alert")).textContent).toContain("merged into another artist");
  await waitFor(() =>
    expect(mockedApiFetch.mock.calls.filter(([url]) => url === LIST)).toHaveLength(2)
  );
});
