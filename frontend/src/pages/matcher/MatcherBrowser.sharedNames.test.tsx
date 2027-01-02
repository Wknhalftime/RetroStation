// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";

vi.mock("@/api/client", () => ({ apiFetch: vi.fn() }));

import { ARTIST_DECISIONS_KEY } from "@/api/artistDecisions";
import { apiFetch } from "@/api/client";
import { MatcherBrowser } from "./MatcherBrowser";

// Artist model phase 5 PR 4, SPEC S14: picking a log name says how many shared names to decide its
// performers are on, by the performer's own artist or the one it is merged into. ArtistPanel's own
// test covers the words and the link. It follows the list of shared names, and a list that fails
// shows nothing (E11).

const mockedApiFetch = vi.mocked(apiFetch);
const NAME = "cccccccc-0000-4000-8000-000000000001";

const performer = (artist_id: string, merged_into: string | null = null) => ({
  artist_id,
  name: artist_id,
  mbid: null,
  disambiguation: null,
  origin: "manual",
  merged_into: merged_into && { artist_id: merged_into, name: merged_into, mbid: null },
});

const row = (name: string, ...artists: [id: string, root_id: string][]) => ({
  id: `row-${name}`,
  name,
  reason: "shared_name",
  plays: 1,
  artists: artists.map(([id, root_id]) => ({
    id,
    name,
    disambiguation: null,
    mbid: null,
    files: 1,
    root_id,
    root_name: null,
  })),
});

const ALICE = row("Alice Cooper", ["a-band", "a-band"], ["a-singer", "a-singer"]);
const SLASH = row("Slash", ["a-slash", "a-slash"], ["a-other", "a-other"]);

let links: object[];
let decisions: () => Promise<unknown>;
let client: QueryClient;

const open =
  (...rows: object[]) =>
  () =>
    Promise.resolve({ open: rows, kept: [] as object[] });

beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  links = [performer("a-band")];
  decisions = open(ALICE, SLASH);
  mockedApiFetch.mockReset();
  mockedApiFetch.mockImplementation(async (url: string) => {
    if (url.startsWith("/api/v1/matching/queue")) return { items: [], total: 0 };
    if (url.startsWith("/api/v1/matching/artist-groups"))
      return { groups: [], group_total: 0, total: 0 };
    if (url.startsWith("/api/v1/matching/unlinked-names"))
      return {
        names: [{ id: NAME, original_name: "ALICE", match_status: "manual_matched", plays: 1 }],
        total: 1,
      };
    if (url === `/api/v1/matching/artists/${NAME}`)
      return {
        id: NAME,
        original_name: "ALICE",
        normalized_name: "alice",
        match_status: "manual_matched",
        triage_bucket: "blocked",
        candidates: [],
        identities: [],
        links,
      };
    if (url === "/api/v1/library/artist-decisions") return decisions();
    return {};
  });
});

const line = () => screen.queryByRole("link", { name: /shared names? to decide/ });

async function pickName() {
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <MatcherBrowser />
      </MemoryRouter>
    </QueryClientProvider>
  );
  fireEvent.click(screen.getByRole("tab", { name: "By artist" }));
  fireEvent.click(await screen.findByText("ALICE"));
  await screen.findAllByRole("button", { name: /Add performer/ }); // the name's panel is up
}

describe("MatcherBrowser: a picked name's shared names", () => {
  it.each([
    ["a performer on one", [performer("a-band")], "1 shared name to decide"],
    [
      "performers on two, each name once",
      [performer("a-band"), performer("a-singer"), performer("a-slash")],
      "2 shared names to decide",
    ],
    ["a performer merged into one on it", [performer("a-member", "a-band")], "1 shared name"],
  ])("counts %s", async (_case, performers, words) => {
    links = performers;
    await pickName();

    await waitFor(() => expect(line()?.textContent).toContain(words));
  });

  it("counts the main artist of one on the row, as its page's banner does", async () => {
    decisions = open(row("Alice Cooper", ["a-member", "a-band"], ["a-singer", "a-singer"]));
    await pickName();

    await waitFor(() => expect(line()).not.toBeNull());
  });

  it("follows the list: gone once the name is decided, and when a reload fails", async () => {
    await pickName();
    await waitFor(() => expect(line()).not.toBeNull());

    decisions = open(SLASH);
    await act(() => client.invalidateQueries({ queryKey: ARTIST_DECISIONS_KEY }));
    await waitFor(() => expect(line()).toBeNull());

    decisions = open(ALICE);
    await act(() => client.invalidateQueries({ queryKey: ARTIST_DECISIONS_KEY }));
    await waitFor(() => expect(line()).not.toBeNull());

    decisions = () => Promise.reject(new Error("down"));
    await act(() => client.invalidateQueries({ queryKey: ARTIST_DECISIONS_KEY }));
    await waitFor(() => expect(line()).toBeNull());
  });
});
