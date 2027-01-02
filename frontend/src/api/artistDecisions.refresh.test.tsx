// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, render, renderHook, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import type { ReactNode } from "react";

vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, apiFetch: vi.fn() };
});

import { ServerError, apiFetch } from "@/api/client";
import { ArtistDetail } from "@/pages/library/ArtistDetail";
import { LibraryStatus } from "@/pages/library/LibraryStatus";
import { ARTIST_DECISIONS_KEY } from "./artistDecisions";
import { useApplyMergeList } from "./mergeList";
import { useMergeWorks } from "./works";

// Artist model phase 5 PR 4 (S13, E11): a merge of works also loads the shared names again. A later
// read that fails hides the badge and the banner, though the last good answer is still held.

const mockedApiFetch = vi.mocked(apiFetch);
const LIST = "/api/v1/library/artist-decisions";

const artist = (id: string) => ({
  id,
  name: "Alice Cooper",
  disambiguation: null,
  mbid: null,
  files: 1,
  root_id: id,
  root_name: null,
});
const APPLIED = { results: [], merged: 0, waiting: 0, failed: 0, already_merged: 0, changed: 0 };
const ROW = {
  id: "row-1",
  name: "Alice Cooper",
  reason: "shared_name",
  plays: 1,
  artists: [artist("a-band"), artist("a-singer")],
};

let client: QueryClient;
let down: boolean;

function wrapper({ children }: { children: ReactNode }) {
  return (
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/library/artists/a-band"]}>{children}</MemoryRouter>
    </QueryClientProvider>
  );
}

beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  down = false;
  mockedApiFetch.mockReset();
  mockedApiFetch.mockImplementation(async (url: string) => {
    if (url.startsWith(LIST)) {
      if (down) throw new ServerError(500);
      return url === LIST ? { open: [ROW], kept: [] } : { total: 1 };
    }
    if (url === "/api/v1/library/status")
      return { total_files: 1, quarantine_count: 0, by_format: {}, by_enrichment: {} };
    if (url === "/api/v1/library/artists/a-band")
      return {
        id: "a-band",
        name: "Alice Cooper",
        sort_name: "Alice Cooper",
        disambiguation: null,
        mbid: null,
        origin: "local",
        works: [],
        merged_into: null,
        members: [],
      };
    return undefined;
  });
});

const isStale = (part: string) =>
  client.getQueryState([...ARTIST_DECISIONS_KEY, part])?.isInvalidated;

describe("the shared names", () => {
  beforeEach(() => {
    client.setQueryData([...ARTIST_DECISIONS_KEY, "list"], { open: [ROW], kept: [] });
    client.setQueryData([...ARTIST_DECISIONS_KEY, "count"], { total: 1 });
  });

  it("are loaded again after works are merged", async () => {
    const { result } = renderHook(() => useMergeWorks(), { wrapper });

    act(() => result.current.mutate({ targetId: "w-1", sourceWorkIds: ["w-2"] }));

    await waitFor(() => expect([isStale("list"), isStale("count")]).toEqual([true, true]));
  });

  it("are loaded again after the merge list is applied", async () => {
    mockedApiFetch.mockResolvedValue(APPLIED);
    const { result } = renderHook(() => useApplyMergeList(), { wrapper });

    act(() => result.current.mutate([]));

    await waitFor(() => expect([isStale("list"), isStale("count")]).toEqual([true, true]));
  });
});

describe("a later read that fails", () => {
  it.each([
    ["Library Status's link", <LibraryStatus key="status" />],
    [
      "the artist page's banner",
      <Routes key="artist">
        <Route path="/library/artists/:artist_id" element={<ArtistDetail />} />
      </Routes>,
    ],
  ])("hides %s", async (_case, page) => {
    const link = () =>
      screen
        .queryAllByRole("link")
        .find((a) => a.getAttribute("href") === "/library/artist-decisions");
    render(page, { wrapper });
    await waitFor(() => expect(link()).toBeDefined());

    down = true;
    await act(() => client.invalidateQueries({ queryKey: ARTIST_DECISIONS_KEY }));

    await waitFor(() => expect(link()).toBeUndefined());
  });
});
