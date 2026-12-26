// @vitest-environment jsdom
// Phase 4.3 R-1 (VIS-3): Reject Artist sets every line it changes to auto_rejected, and it
// changes every needs_review line, songs held for review included; its preview counts only the
// lines on air. So its confirmation also says how many of the name's songs in review it takes
// out of review. auto_rejected decides nothing: a later re-check may bring them back, so the
// copy does not call them rejected (Lance 2026-12-24: "Keep it, fix the copy (Recommended)").
// The count is the queue's copy of the name's songs, held or not.
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import type { QueueArtist, QueueIdentity } from "@/lib/schemas/matcher";

vi.mock("@/api/client", () => ({
  apiFetch: vi.fn(),
}));

import { apiFetch } from "@/api/client";
import { ArtistPanel } from "./ArtistPanel";

const mockedApiFetch = vi.mocked(apiFetch);

beforeEach(() => {
  mockedApiFetch.mockReset();
});

function wrapper() {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  );
}

function song(id: string, overrides: Partial<QueueIdentity> = {}): QueueIdentity {
  return {
    id,
    original_title: "First Light",
    normalized_title: "first light",
    match_status: "needs_review",
    match_tier: "local_file_fuzzy",
    confidence_score: 100,
    triage_bucket: "quick_review",
    reason_code: "NAME_REJECTED",
    reason_detail: "Score 100% — artist name rejected, held for your review",
    proposed_match: null,
    ...overrides,
  };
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

const PREVIEW = { off_air: { lines: 0, plays: 0 }, kept: { manual: 0, same_name: 0 } };

function openConfirmation(artist: QueueArtist, button: RegExp) {
  mockedApiFetch.mockImplementation(((url: string) =>
    url.includes("/cascade-preview")
      ? Promise.resolve(PREVIEW)
      : Promise.reject(new Error(`unexpected call ${url}`))) as typeof apiFetch);
  render(<ArtistPanel artist={artist} />, { wrapper: wrapper() });
  fireEvent.click(screen.getByRole("button", { name: button }));
}

describe("Reject Artist's confirmation counts the name's songs in review", () => {
  it.each([
    [
      "auto_rejected",
      2,
      "Rejecting also takes 2 songs out of review; a later re-check may bring them back.",
    ],
    [
      "auto_rejected",
      1,
      "Rejecting also takes 1 song out of review; a later re-check may bring it back.",
    ],
    [
      "needs_review",
      2,
      "Rejecting also takes 2 songs out of review; a later re-check may bring them back.",
    ],
  ])("under a %s name, %i in review", async (status, count, words) => {
    const songs = [
      ...Array.from({ length: count }, (_, i) => song(`00000000-0000-0000-0000-0000000000b${i}`)),
      // Not in review, so not counted.
      song("00000000-0000-0000-0000-0000000000c1", { match_status: "pending" }),
      song("00000000-0000-0000-0000-0000000000c2", { match_status: "auto_rejected" }),
      song("00000000-0000-0000-0000-0000000000c3", { match_status: "auto_matched" }),
      song("00000000-0000-0000-0000-0000000000c4", { match_status: "manual_matched" }),
      song("00000000-0000-0000-0000-0000000000c5", { match_status: "manual_rejected" }),
    ];
    openConfirmation(name(status, songs), /Reject Artist/i);

    const dialog = await screen.findByRole("alertdialog");
    await waitFor(() => expect(dialog.textContent).toContain(words));
    expect(dialog.textContent).toContain("0 songs (0 plays) go off air; 0 stay");
    // A later re-check may put them back in review, so they are not called rejected.
    expect(dialog.textContent).not.toContain("rejected too");
  });

  it("counts a song in review for any reason, not only a held one", async () => {
    const songs = [
      song("00000000-0000-0000-0000-0000000000b1"),
      song("00000000-0000-0000-0000-0000000000b2", { reason_code: "LOW_CONFIDENCE" }),
    ];
    openConfirmation(name("auto_rejected", songs), /Reject Artist/i);

    const dialog = await screen.findByRole("alertdialog");
    await waitFor(() =>
      expect(dialog.textContent).toContain("Rejecting also takes 2 songs out of review;")
    );
  });

  it("says nothing more when no song is in review", async () => {
    openConfirmation(
      name("auto_rejected", [
        song("00000000-0000-0000-0000-0000000000b1", { match_status: "pending" }),
      ]),
      /Reject Artist/i
    );

    const dialog = await screen.findByRole("alertdialog");
    // The preview's own line, which only the loaded confirmation shows (the loading text also
    // says "go off air").
    await waitFor(() => expect(dialog.textContent).toContain("go off air; 0 stay"));
    expect(dialog.textContent).not.toContain("out of review");
  });

  it("Unmatch's confirmation does not count them", async () => {
    openConfirmation(
      name("auto_rejected", [song("00000000-0000-0000-0000-0000000000b1")]),
      /Unmatch artist/i
    );

    const dialog = await screen.findByRole("alertdialog");
    await waitFor(() => expect(dialog.textContent).toContain("go off air; 0 stay"));
    expect(dialog.textContent).not.toContain("out of review");
  });
});
