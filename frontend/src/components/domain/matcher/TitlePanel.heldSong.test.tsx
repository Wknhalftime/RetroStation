// @vitest-environment jsdom
// Phase 4.3 R-1 (Lance 2026-12-24: "Hold for review", then "Do the recommended"): song matching
// holds a song it would auto-match for review while its log name is auto_rejected or
// manual_rejected (needs_review / NAME_REJECTED), and the hold outlasts a re-check that
// rewinds the name. TitlePanel shows that song's own review card under any name that is not
// matched, with the placeholder's line for the name's other songs; a matched name shows all its
// songs as before. Beside it go the name's songs matched by hand, in Resolved, so an Approve
// can be undone with Unmatch while the name is listed (Lance 2026-12-24: "Show approved ones
// too (Recommended)"); with no held song left there is no Needs Review section, whose empty
// text would say nothing is left while the artist waits. A held song whose missing file was
// deleted stays in review, with no score (Lance 2026-12-24: "Keep the hold (Recommended)").
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import type { QueueArtist, QueueIdentity } from "@/lib/schemas/matcher";

vi.mock("@/api/client", () => ({
  apiFetch: vi.fn(),
}));

import { apiFetch } from "@/api/client";
import { TitlePanel } from "./TitlePanel";

const mockedApiFetch = vi.mocked(apiFetch);

beforeEach(() => {
  mockedApiFetch.mockReset();
  // Resolved starts collapsed unless a case opened it before.
  window.localStorage.clear();
});

function wrapper() {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  );
}

const HELD_DETAIL = "Score 100% — artist name rejected, held for your review";
const HELD_ID = "00000000-0000-0000-0000-0000000000a1";
const FILE_ID = "00000000-0000-0000-0000-0000000000f1";

function held(overrides: Partial<QueueIdentity> = {}): QueueIdentity {
  return {
    id: HELD_ID,
    original_title: "First Light",
    normalized_title: "first light",
    match_status: "needs_review",
    match_tier: "local_file_fuzzy",
    confidence_score: 100,
    triage_bucket: "quick_review",
    reason_code: "NAME_REJECTED",
    reason_detail: HELD_DETAIL,
    proposed_match: {
      library_file_id: FILE_ID,
      file_path: "/music/gone-band/first-light.flac",
      track_title: "First Light",
      release_title: null,
      recording_mbid: null,
      candidate_match_tier: "local_file_fuzzy",
    },
    ...overrides,
  };
}

// A song of the same name in review for another reason: not held, so it waits for the name.
function inReview(): QueueIdentity {
  return held({
    id: "00000000-0000-0000-0000-0000000000a2",
    original_title: "Second Wind",
    normalized_title: "second wind",
    confidence_score: 60,
    triage_bucket: "needs_attention",
    reason_code: "LOW_CONFIDENCE",
    reason_detail: "Score 60% — below confidence threshold",
    proposed_match: {
      library_file_id: "00000000-0000-0000-0000-0000000000f2",
      file_path: "/music/gone-band/second-wind.flac",
      track_title: "Second Wind",
      release_title: null,
      recording_mbid: null,
      candidate_match_tier: "local_file_fuzzy",
    },
  });
}

// What Reject Artist leaves of a held song: auto_rejected, its reason kept. Not held.
function rejectedWithReason(): QueueIdentity {
  return held({
    id: "00000000-0000-0000-0000-0000000000a3",
    original_title: "Third Rail",
    normalized_title: "third rail",
    match_status: "auto_rejected",
  });
}

const APPROVED_ID = "00000000-0000-0000-0000-0000000000a4";

// A song of the name matched by hand: where an Approve on a held song's card lands.
function approved(): QueueIdentity {
  return held({
    id: APPROVED_ID,
    original_title: "Fourth Wall",
    normalized_title: "fourth wall",
    match_status: "manual_matched",
    match_tier: "manual",
    reason_code: null,
    reason_detail: null,
  });
}

// One of the name's own files auto-matched (a same-name match Reject Artist keeps on air):
// not matched by hand, so it waits for the artist.
function autoMatched(): QueueIdentity {
  return held({
    id: "00000000-0000-0000-0000-0000000000a5",
    original_title: "Fifth Gear",
    normalized_title: "fifth gear",
    match_status: "auto_matched",
    reason_code: null,
    reason_detail: null,
  });
}

// A held song whose missing file was deleted: no match, so no score and no proposal.
function heldWithoutItsFile(): QueueIdentity {
  return held({
    match_tier: null,
    confidence_score: null,
    triage_bucket: "blocked",
    reason_detail: "File removed — artist name rejected, held for your review",
    proposed_match: null,
  });
}

function name(matchStatus: string, identities: QueueIdentity[]): QueueArtist {
  return {
    id: "00000000-0000-0000-0000-000000000001",
    original_name: "GONE BAND",
    normalized_name: "gone band",
    match_status: matchStatus,
    reason_code: null,
    reason_detail: null,
    triage_bucket: "quick_review",
    candidates: [],
    identities,
  };
}

const NOT_MATCHED = ["auto_rejected", "manual_rejected", "needs_review", "pending"];

describe("a held song's card shows under a name that is not matched", () => {
  it.each(NOT_MATCHED)("under a %s name: its file, score, reason, Approve and Reject", (status) => {
    render(<TitlePanel artist={name(status, [held()])} onFileSearch={vi.fn()} />, {
      wrapper: wrapper(),
    });

    expect(screen.queryByText(/Resolve the artist first/i)).toBeNull();
    expect(screen.getAllByText("First Light").length).toBeGreaterThan(0);
    expect(screen.getByText(new RegExp(HELD_DETAIL))).toBeDefined();
    expect(screen.getByText(/Score: 100%/)).toBeDefined();
    expect(screen.getByTestId("proposed-match").textContent).toContain(
      "/music/gone-band/first-light.flac"
    );
    expect(screen.getByRole("button", { name: /Approve/i })).toBeDefined();
    expect(screen.getByRole("button", { name: /^Reject$/i })).toBeDefined();
  });

  it.each(NOT_MATCHED)(
    "under a %s name: only the held song; the others wait for the artist",
    (status) => {
      render(
        <TitlePanel
          artist={name(status, [held(), inReview(), rejectedWithReason()])}
          onFileSearch={vi.fn()}
        />,
        { wrapper: wrapper() }
      );

      expect(screen.getAllByText("First Light").length).toBeGreaterThan(0);
      expect(screen.queryByText("Second Wind")).toBeNull();
      expect(screen.queryByText("Third Rail")).toBeNull();
      expect(screen.getAllByRole("button", { name: /Approve/i })).toHaveLength(1);
      expect(
        screen.getByText(/Resolve the artist first before managing its other titles/i)
      ).toBeDefined();
    }
  );

  it("Approve matches the song by hand to the held file, and nothing else", async () => {
    mockedApiFetch.mockResolvedValue({ id: HELD_ID, match_status: "manual_matched" });
    render(<TitlePanel artist={name("manual_rejected", [held()])} onFileSearch={vi.fn()} />, {
      wrapper: wrapper(),
    });

    fireEvent.click(screen.getByRole("button", { name: /Approve/i }));

    await waitFor(() => expect(mockedApiFetch).toHaveBeenCalledTimes(1));
    const [url, init] = mockedApiFetch.mock.calls[0];
    expect(url).toBe(`/api/v1/matching/identities/${HELD_ID}/resolve`);
    expect(JSON.parse(String((init as RequestInit).body))).toEqual({
      match_status: "manual_matched",
      library_file_id: FILE_ID,
    });
  });

  it("Reject rejects that song by hand, and nothing else", async () => {
    mockedApiFetch.mockResolvedValue({ id: HELD_ID, match_status: "manual_rejected" });
    render(<TitlePanel artist={name("needs_review", [held()])} onFileSearch={vi.fn()} />, {
      wrapper: wrapper(),
    });

    fireEvent.click(screen.getByRole("button", { name: /^Reject$/i }));

    await waitFor(() => expect(mockedApiFetch).toHaveBeenCalledTimes(1));
    const [url, init] = mockedApiFetch.mock.calls[0];
    expect(url).toBe(`/api/v1/matching/identities/${HELD_ID}/resolve`);
    expect(JSON.parse(String((init as RequestInit).body))).toMatchObject({
      match_status: "manual_rejected",
    });
  });
});

describe("a song matched by hand shows under a name that is not matched", () => {
  it.each(NOT_MATCHED)(
    "under a %s name: in Resolved with Unmatch, beside the held song; the others wait",
    (status) => {
      render(
        <TitlePanel
          artist={name(status, [held(), approved(), inReview(), autoMatched()])}
          onFileSearch={vi.fn()}
        />,
        { wrapper: wrapper() }
      );

      expect(screen.getByText("Needs Review (1)")).toBeDefined();
      fireEvent.click(screen.getByRole("button", { name: /Resolved \(1\)/i }));
      expect(screen.getByRole("button", { name: "Unmatch Fourth Wall" })).toBeDefined();
      expect(screen.queryByText("Second Wind")).toBeNull();
      expect(screen.queryByText("Fifth Gear")).toBeNull();
      expect(
        screen.getByText(/Resolve the artist first before managing its other titles/i)
      ).toBeDefined();
    }
  );

  it.each(NOT_MATCHED)("under a %s name with no held song, it shows on its own", (status) => {
    render(<TitlePanel artist={name(status, [approved()])} onFileSearch={vi.fn()} />, {
      wrapper: wrapper(),
    });

    expect(screen.queryByText(/Resolve the artist first/i)).toBeNull();
    expect(screen.queryByText(/Nothing left to review/i)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Resolved \(1\)/i }));
    expect(screen.getByRole("button", { name: "Unmatch Fourth Wall" })).toBeDefined();
  });

  it.each(NOT_MATCHED)(
    "under a %s name with no held song left, no Needs Review section says nothing is left",
    (status) => {
      render(
        <TitlePanel artist={name(status, [approved(), inReview()])} onFileSearch={vi.fn()} />,
        { wrapper: wrapper() }
      );

      expect(screen.queryByText(/Needs Review \(/)).toBeNull();
      expect(screen.queryByText(/Nothing left to review/i)).toBeNull();
      expect(screen.getByRole("button", { name: /Resolved \(1\)/i })).toBeDefined();
      expect(
        screen.getByText(/Resolve the artist first before managing its other titles/i)
      ).toBeDefined();
    }
  );

  it("Unmatch undoes the Approve: it unmatches that song, and nothing else", async () => {
    mockedApiFetch.mockResolvedValue({ id: APPROVED_ID, match_status: "manual_rejected" });
    render(
      <TitlePanel artist={name("manual_rejected", [held(), approved()])} onFileSearch={vi.fn()} />,
      { wrapper: wrapper() }
    );

    fireEvent.click(screen.getByRole("button", { name: /Resolved \(1\)/i }));
    fireEvent.click(screen.getByRole("button", { name: "Unmatch Fourth Wall" }));

    await waitFor(() => expect(mockedApiFetch).toHaveBeenCalledTimes(1));
    const [url, init] = mockedApiFetch.mock.calls[0];
    expect(url).toBe(`/api/v1/matching/identities/${APPROVED_ID}/unmatch`);
    expect((init as RequestInit).method).toBe("POST");
  });
});

describe("a held song whose missing file was deleted is still in review", () => {
  it.each(NOT_MATCHED)("under a %s name: its card, not the No likely match list", (status) => {
    render(<TitlePanel artist={name(status, [heldWithoutItsFile()])} onFileSearch={vi.fn()} />, {
      wrapper: wrapper(),
    });

    expect(screen.getByText("Needs Review (1)")).toBeDefined();
    expect(screen.queryByText(/No likely match/i)).toBeNull();
    expect(
      screen.getByText(/File removed — artist name rejected, held for your review/)
    ).toBeDefined();
  });
});

describe("a name with no held song is as before", () => {
  it.each(NOT_MATCHED)("a %s name keeps its songs behind the placeholder", (status) => {
    render(
      <TitlePanel
        artist={name(status, [inReview(), rejectedWithReason()])}
        onFileSearch={vi.fn()}
      />,
      { wrapper: wrapper() }
    );

    expect(screen.getByText(/Resolve the artist first/i)).toBeDefined();
    expect(screen.queryByRole("button", { name: /Approve/i })).toBeNull();
  });

  it.each(["auto_matched", "manual_matched"])(
    "a %s name shows all its songs, the held one with them",
    (status) => {
      render(<TitlePanel artist={name(status, [held(), inReview()])} onFileSearch={vi.fn()} />, {
        wrapper: wrapper(),
      });

      expect(screen.queryByText(/Resolve the artist first/i)).toBeNull();
      expect(screen.getAllByText("First Light").length).toBeGreaterThan(0);
      expect(screen.getAllByText("Second Wind").length).toBeGreaterThan(0);
    }
  );

  it.each(["auto_matched", "manual_matched"])(
    "a %s name with every song matched says nothing is left to review",
    (status) => {
      render(<TitlePanel artist={name(status, [approved()])} onFileSearch={vi.fn()} />, {
        wrapper: wrapper(),
      });

      expect(screen.getByText("Needs Review (0)")).toBeDefined();
      expect(screen.getByText(/Nothing left to review for this artist/)).toBeDefined();
    }
  );
});
