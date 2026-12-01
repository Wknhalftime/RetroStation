// @vitest-environment jsdom
// Phase 4.2 PR 2, SPEC S7 (design C23; D3): Settings -> Link check, Lance's one page over the
// labelled sample. It reads GET /api/v1/link-check and shows its state: loading, an error,
// empty (no sample yet), labelling in progress (Claude's labels, "n of m"), a round open, or
// finished. An open round lists each row with its log name, its target, Claude's verdict (right
// or wrong, sure or unsure) and its evidence; Lance ticks "Wrong" on the wrong ones only and
// presses Done, which posts the round and the ticked rows' ids alone, and shows the page the
// answer gives (10 more rows, the rest of the sample, or finished). While Done is on its way the
// button is disabled. D17 (Lance, 2026-12-01: "As recommended"): every row shows Claude's
// verdict, and a row Claude labelled wrong starts ticked Wrong, so leaving it alone keeps it
// wrong. D14: the Settings card "Link check" opens /settings/link-check.
import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import type { ReactNode } from "react";

vi.mock("@/api/client", () => ({ apiFetch: vi.fn() }));

import { apiFetch } from "@/api/client";
import { LinkCheck } from "./LinkCheck";
import { Settings } from "./Settings";

const fetchMock = vi.mocked(apiFetch);

function wrapper({ children }: { children: ReactNode }) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return (
    <QueryClientProvider client={qc}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>
  );
}

function row(id: string, name: string, target: string, sure = true, label = "right") {
  return {
    id,
    name,
    target_name: target,
    target_mbid: `mbid-${id}`,
    source: "random",
    label,
    sure,
    basis: ["artist_entry"],
    evidence: { version: 1, tier: "evidence", decision: "link", signals: ["anchor"] },
  };
}

const OPEN = {
  state: "open",
  round: 1,
  sample: 205,
  labelled: 205,
  rows: [row("r1", "PRINCE", "Prince"), row("r2", "KAI", "Kai", false)],
};

// PRINCE, which Claude labelled right, and HEALTH, which Claude labelled wrong (unsure).
const WITH_WRONG = {
  ...OPEN,
  rows: [row("r1", "PRINCE", "Prince"), row("r3", "HEALTH", "Health", false, "wrong")],
};

function wrongBox(name: RegExp): HTMLInputElement {
  return within(screen.getByRole("row", { name })).getByRole("checkbox", {
    name: /wrong/i,
  }) as HTMLInputElement;
}

async function postedWrong(): Promise<unknown> {
  await waitFor(() =>
    expect(fetchMock.mock.calls.some(([, options]) => options?.method === "POST")).toBe(true)
  );
  const posted = fetchMock.mock.calls.find(([, options]) => options?.method === "POST");
  return JSON.parse(String(posted?.[1]?.body)).wrong;
}

function serve(...pages: unknown[]) {
  const answers = [...pages];
  fetchMock.mockImplementation(() =>
    Promise.resolve(answers.length > 1 ? answers.shift() : answers[0])
  );
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe("Link check", () => {
  it("reads its page from the API", async () => {
    serve(OPEN);
    render(<LinkCheck />, { wrapper });
    await screen.findByText("PRINCE");
    expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/link-check");
  });

  it("shows that it is loading", () => {
    fetchMock.mockImplementation(() => new Promise(() => {}));
    render(<LinkCheck />, { wrapper });
    expect(screen.getByRole("status")).toBeTruthy();
  });

  it("says when the page can't be read", async () => {
    fetchMock.mockImplementation(() => Promise.reject(new Error("boom")));
    render(<LinkCheck />, { wrapper });
    expect(await screen.findByRole("alert")).toBeTruthy();
  });

  it("says when there is no sample yet", async () => {
    serve({ state: "empty", round: null, sample: 0, labelled: 0, rows: [] });
    render(<LinkCheck />, { wrapper });
    expect(await screen.findByText(/no sample/i)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /done/i })).toBeNull();
  });

  it("shows Claude's labelling in progress", async () => {
    serve({ state: "labelling", round: null, sample: 265, labelled: 12, rows: [] });
    render(<LinkCheck />, { wrapper });
    expect(await screen.findByText(/12 of 265/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /done/i })).toBeNull();
  });

  it("lists each row with its name, target, label and evidence", async () => {
    serve(OPEN);
    render(<LinkCheck />, { wrapper });
    const prince = await screen.findByRole("row", { name: /PRINCE/ });
    expect(within(prince).getByText("Prince")).toBeTruthy();
    expect(within(prince).getByText(/anchor/)).toBeTruthy();
    const kai = screen.getByRole("row", { name: /KAI/ });
    expect(within(kai).getByText(/unsure/i)).toBeTruthy();
    expect(within(prince).queryByText(/unsure/i)).toBeNull();
  });

  it("posts the round and only the rows ticked wrong", async () => {
    serve(OPEN, { ...OPEN, state: "finished", rows: [] });
    render(<LinkCheck />, { wrapper });
    const kai = await screen.findByRole("row", { name: /KAI/ });
    fireEvent.click(within(kai).getByRole("checkbox", { name: /wrong/i }));
    fireEvent.click(screen.getByRole("button", { name: /done/i }));

    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([, options]) => options?.method === "POST")).toBe(true)
    );
    const posted = fetchMock.mock.calls.find(([, options]) => options?.method === "POST");
    expect(posted?.[0]).toBe("/api/v1/link-check/done");
    expect(JSON.parse(String(posted?.[1]?.body))).toEqual({ round: 1, wrong: ["r2"] });
  });

  it("shows the next round the answer gives", async () => {
    const next = { ...OPEN, round: 2, rows: [row("r9", "HEALTH", "HEALTH")] };
    serve(OPEN, next);
    render(<LinkCheck />, { wrapper });
    await screen.findByText("PRINCE");
    fireEvent.click(screen.getByRole("button", { name: /done/i }));
    expect(await screen.findByText("HEALTH")).toBeTruthy();
    expect(screen.queryByText("PRINCE")).toBeNull();
  });

  it("disables Done while it is on its way", async () => {
    fetchMock.mockImplementation((_path, options) =>
      options?.method === "POST" ? new Promise(() => {}) : Promise.resolve(OPEN)
    );
    render(<LinkCheck />, { wrapper });
    await screen.findByText("PRINCE");
    fireEvent.click(screen.getByRole("button", { name: /done/i }));
    await waitFor(() =>
      expect((screen.getByRole("button", { name: /done/i }) as HTMLButtonElement).disabled).toBe(
        true
      )
    );
  });

  it("shows Claude's verdict on every row (D17)", async () => {
    serve(WITH_WRONG);
    render(<LinkCheck />, { wrapper });
    const prince = await screen.findByRole("row", { name: /PRINCE/ });
    expect(within(prince).getByText(/claude.*right/i)).toBeTruthy();
    const health = screen.getByRole("row", { name: /HEALTH/ });
    expect(within(health).getByText(/claude.*wrong/i)).toBeTruthy();
  });

  it("starts a row Claude labelled wrong ticked Wrong, so leaving it posts it wrong (D17)", async () => {
    serve(WITH_WRONG, { ...WITH_WRONG, state: "finished", rows: [] });
    render(<LinkCheck />, { wrapper });
    await screen.findByText("HEALTH");
    expect(wrongBox(/HEALTH/).checked).toBe(true);
    expect(wrongBox(/PRINCE/).checked).toBe(false);

    fireEvent.click(screen.getByRole("button", { name: /done/i }));

    expect(await postedWrong()).toEqual(["r3"]);
  });

  it("unticking a row Claude labelled wrong posts it right (D17)", async () => {
    serve(WITH_WRONG, { ...WITH_WRONG, state: "finished", rows: [] });
    render(<LinkCheck />, { wrapper });
    await screen.findByText("HEALTH");
    fireEvent.click(wrongBox(/HEALTH/));
    fireEvent.click(screen.getByRole("button", { name: /done/i }));

    expect(await postedWrong()).toEqual([]);
  });

  it("says when the check is finished", async () => {
    serve({ ...OPEN, state: "finished", rows: [] });
    render(<LinkCheck />, { wrapper });
    expect(await screen.findByText(/finished/i)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /done/i })).toBeNull();
  });
});

describe("Settings", () => {
  it("links to Link check", async () => {
    fetchMock.mockImplementation(() => Promise.resolve({}));
    render(<Settings />, { wrapper });
    const link = await screen.findByRole("link", { name: /link check/i });
    expect(link.getAttribute("href")).toBe("/settings/link-check");
  });
});
