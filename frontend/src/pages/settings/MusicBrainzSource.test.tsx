// @vitest-environment jsdom
// AUD-R107, draft 6 ("The source choice"): the MusicBrainz source page.
// Lance, 2026-12-13 (session local_3d44b561): "call it local muscibrainz db, and musicbrainz API on the
// Settings page". The two choices are radios labelled "Local MusicBrainz DB" and "MusicBrainz
// API". The page reads GET /api/v1/musicbrainz/source and saves through the generic
// PUT /api/v1/settings/musicbrainz_source. The local choice is disabled on an install without a
// local copy, and the page says how to set one up (MB_MIRROR_* in .env). The status line says
// whether the copy answers, with its data date. Copy is checked loosely, never as an exact
// sentence.
import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import type { ReactNode } from "react";

vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, apiFetch: vi.fn(), apiUpload: vi.fn() };
});

import { ServerError, apiFetch } from "@/api/client";
import { MusicBrainzSource } from "./MusicBrainzSource";
import { Settings } from "./Settings";

const mockedApiFetch = vi.mocked(apiFetch);
const SOURCE_URL = "/api/v1/musicbrainz/source";
const SAVE_URL = "/api/v1/settings/musicbrainz_source";
const LOCAL = /local musicbrainz db/i;
const API = /musicbrainz api/i;

type State = "available" | "unavailable" | "not_configured";

interface SourceBody {
  source: "local_db" | "api";
  configured: boolean;
  status: State;
  replicated_at: string | null;
}

function wrapper({ children }: { children: ReactNode }) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return (
    <QueryClientProvider client={qc}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>
  );
}

function serve(body: SourceBody) {
  mockedApiFetch.mockImplementation((url: string) => {
    if (url === SOURCE_URL) return Promise.resolve(body);
    if (url === SAVE_URL) return Promise.resolve(undefined);
    return Promise.reject(new Error(`unexpected ${url}`));
  });
}

const AVAILABLE: SourceBody = {
  source: "local_db",
  configured: true,
  status: "available",
  replicated_at: "2026-12-13T03:00:00Z",
};

beforeEach(() => {
  mockedApiFetch.mockReset();
});

describe("MusicBrainzSource", () => {
  it("offers the two sources by Lance's names and checks the one in use", async () => {
    serve(AVAILABLE);
    render(<MusicBrainzSource />, { wrapper });

    const local = await screen.findByRole("radio", { name: LOCAL });
    const api = screen.getByRole("radio", { name: API });
    expect((local as HTMLInputElement).checked).toBe(true);
    expect((api as HTMLInputElement).checked).toBe(false);
  });

  it("saves the choice through the settings route", async () => {
    serve(AVAILABLE);
    render(<MusicBrainzSource />, { wrapper });

    fireEvent.click(await screen.findByRole("radio", { name: API }));

    await waitFor(() =>
      expect(mockedApiFetch).toHaveBeenCalledWith(
        SAVE_URL,
        expect.objectContaining({ method: "PUT", body: JSON.stringify({ value: "api" }) })
      )
    );
  });

  it("shows that the local copy answers, with its data date", async () => {
    serve(AVAILABLE);
    render(<MusicBrainzSource />, { wrapper });

    const status = await screen.findByRole("status");
    await waitFor(() => expect(status.textContent ?? "").toMatch(/available/i));
    expect(status.textContent ?? "").toMatch(/2026/);
  });

  it("says lookups use the API when the local copy is not reachable", async () => {
    serve({ ...AVAILABLE, status: "unavailable", replicated_at: null });
    render(<MusicBrainzSource />, { wrapper });

    const status = await screen.findByRole("status");
    await waitFor(() => expect(status.textContent ?? "").toMatch(/not reachable/i));
    expect(status.textContent ?? "").toMatch(API);
    // The choice stays as saved: the worker falls back by itself and returns when it can.
    expect((screen.getByRole("radio", { name: LOCAL }) as HTMLInputElement).checked).toBe(true);
  });

  it("disables the local choice where no local copy is set up, and says how", async () => {
    serve({ source: "api", configured: false, status: "not_configured", replicated_at: null });
    render(<MusicBrainzSource />, { wrapper });

    const local = await screen.findByRole("radio", { name: LOCAL });
    expect((local as HTMLInputElement).disabled).toBe(true);
    expect((screen.getByRole("radio", { name: API }) as HTMLInputElement).checked).toBe(true);
    expect(screen.getAllByText(/MB_MIRROR_/).length).toBeGreaterThan(0);
  });

  it("says so when the source cannot be loaded", async () => {
    mockedApiFetch.mockRejectedValue(new ServerError(503, "the database is not answering"));
    render(<MusicBrainzSource />, { wrapper });

    expect(await screen.findByRole("alert")).toBeTruthy();
  });

  it("is linked from the Settings page", async () => {
    mockedApiFetch.mockImplementation((url: string) =>
      url === "/api/v1/settings"
        ? Promise.resolve({})
        : Promise.reject(new Error(`unexpected ${url}`))
    );
    render(<Settings />, { wrapper });

    const link = await screen.findByRole("link", { name: /musicbrainz source/i });
    expect(link.getAttribute("href")).toBe("/settings/musicbrainz");
  });
});
