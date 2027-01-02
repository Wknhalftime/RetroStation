// @vitest-environment jsdom
/**
 * A log name's performers on its panel, and adding one (artist model phase 5 PR 1, SPEC S3, S4).
 * ArtistPanel.test.tsx covers the rest of the panel; later PRs add to that file.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import type { QueueArtist } from "@/lib/schemas/matcher";

vi.mock("@/api/client", () => ({
  apiFetch: vi.fn(),
}));

import { apiFetch } from "@/api/client";
import { ArtistPanel } from "./ArtistPanel";

function makeClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });
}

function wrapperFor(qc: QueryClient) {
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  );
}

const mockedApiFetch = vi.mocked(apiFetch);

beforeEach(() => {
  mockedApiFetch.mockReset();
});

function makeArtist(overrides: Partial<QueueArtist> = {}): QueueArtist {
  return {
    id: "00000000-0000-0000-0000-000000000001",
    original_name: "Prince",
    normalized_name: "prince",
    match_status: "needs_review",
    triage_bucket: "blocked",
    candidates: [],
    identities: [],
    ...overrides,
  };
}

describe("ArtistPanel performers", () => {
  const MBID = "5f2e7c1a-0000-4000-8000-000000000009";
  const CHAD = {
    artist_id: "artist-chad",
    name: "Chad Kroeger",
    disambiguation: "Nickelback singer",
    mbid: "mbid-chad",
    origin: "manual",
    merged_into: null,
  };

  function renderPanel(links?: (typeof CHAD | Record<string, unknown>)[]) {
    const onSearchLibrary = vi.fn();
    const onSearchMusicBrainz = vi.fn();
    render(
      <ArtistPanel
        artist={makeArtist({ match_status: "manual_matched" })}
        links={links as (typeof CHAD)[] | undefined}
        onSearchLibrary={onSearchLibrary}
        onSearchMusicBrainz={onSearchMusicBrainz}
      />,
      { wrapper: wrapperFor(makeClient()) }
    );
    return { onSearchLibrary, onSearchMusicBrainz };
  }

  it("lists each performer, and says which artist one was merged into", () => {
    renderPanel([
      CHAD,
      {
        ...CHAD,
        artist_id: "artist-symbol",
        name: "The Artist",
        disambiguation: null,
        merged_into: { artist_id: "artist-prince", name: "Prince", mbid: "mbid-prince" },
      },
    ]);

    const items = within(screen.getByRole("list", { name: "Performers" })).getAllByRole("listitem");
    expect(items).toHaveLength(2);
    expect(within(items[0]).getByText("Chad Kroeger")).toBeDefined();
    expect(within(items[0]).getByText("Nickelback singer")).toBeDefined();
    expect(items[0].textContent).not.toMatch(/merged/i);
    expect(within(items[1]).getByText("The Artist")).toBeDefined();
    expect(items[1].textContent).toMatch(/merged into Prince/i);
  });

  it("links MusicBrainz for a performer whose name isn't fetched yet, never showing the MBID", () => {
    renderPanel([{ ...CHAD, name: null, disambiguation: null, mbid: MBID }]);

    const performers = screen.getByRole("list", { name: "Performers" });
    expect(performers.textContent).toContain("Name not fetched yet");
    expect(within(performers).getByRole("link").getAttribute("href")).toBe(
      `https://musicbrainz.org/artist/${MBID}`
    );
    expect(performers.textContent).not.toContain(MBID);
  });

  it('says "+ Add performer" on both searches once the name has one', () => {
    const { onSearchLibrary, onSearchMusicBrainz } = renderPanel([CHAD]);

    expect(screen.queryAllByRole("button", { name: /^Search/ })).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: /^\+ Add performer from library/ }));
    expect(onSearchLibrary).toHaveBeenCalledTimes(1);
    expect(onSearchMusicBrainz).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: /^\+ Add performer from MusicBrainz/ }));
    expect(onSearchMusicBrainz).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["no links given", undefined],
    ["an empty list", []],
  ])("keeps today's wording with %s, and lists no performers", (_case, links) => {
    renderPanel(links);

    expect(screen.getByRole("button", { name: /^Search Library/ })).toBeDefined();
    expect(screen.getByRole("button", { name: /^Search MusicBrainz/ })).toBeDefined();
    expect(screen.queryByRole("button", { name: /Add performer/ })).toBeNull();
    expect(screen.queryByText("Performers")).toBeNull();
  });
});
