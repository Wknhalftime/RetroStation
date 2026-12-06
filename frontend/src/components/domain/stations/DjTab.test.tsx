// @vitest-environment jsdom
// EXPERIMENTAL DJ (branch experiment/dj): the DJ tab on the station dashboard. It talks to the
// routes under /api/v1/stations/{station_id}/dj and /api/v1/dj/personalities.
//
// `fetch` is stubbed at the network edge, as the Liners tab's tests do: a small stateful server
// that records each request, so the tests see the real method, path and JSON body.
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import type { ReactNode } from "react";
import { DjTab } from "./DjTab";

const STATION = "11111111-1111-4111-8111-111111111111";
const TAB = `/api/v1/stations/${STATION}/dj`;
const PEOPLE = "/api/v1/dj/personalities";

type Person = {
  slug: string;
  name: string;
  worldview: string;
  values: string[];
  being_himself: string[];
  reading: string[];
  communicating: string[];
  words: string[];
  never_says: string[];
  loves: string[];
  cannot_stand: string;
  own_life: string;
  never: string[];
  details: string[];
  tics: string[];
  life: string;
};

type World = {
  enabled: boolean;
  has_profile: boolean;
  on: boolean;
  on_air: string | null;
  people: Person[];
};

type Recorded = { method: string; path: string; body: unknown };
type Reply = { status: number; json?: unknown };

function person(slug: string, name: string, extra: Partial<Person> = {}): Person {
  return {
    slug,
    name,
    worldview: "",
    values: [],
    being_himself: [],
    reading: [],
    communicating: [],
    words: [],
    never_says: [],
    loves: [],
    cannot_stand: "",
    own_life: "",
    never: [],
    details: [],
    tics: [],
    life: "",
    ...extra,
  };
}

const ADA = person("ada_vance", "Ada Vance", {
  worldview: "Most days are ordinary.",
  loves: ["Heavy music", "The Packers"],
  cannot_stand: "Polish",
  tics: ["man"],
  life: "Born: 1975-05-01\n- 2002-09-14 big: Met Kris.\n",
});
const BO = person("bo_rink", "Bo Rink");

function world(extra: Partial<World> = {}): World {
  return {
    enabled: true,
    has_profile: true,
    on: true,
    on_air: "ada_vance",
    people: [JSON.parse(JSON.stringify(ADA)) as Person, JSON.parse(JSON.stringify(BO)) as Person],
    ...extra,
  };
}

function reply({ status, json }: Reply): Response {
  if (json === undefined) return new Response(null, { status });
  return new Response(JSON.stringify(json), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function summary(p: Person, w: World) {
  return {
    slug: p.slug,
    name: p.name,
    worldview: p.worldview,
    loves: p.loves,
    cannot_stand: p.cannot_stand,
    has_life: p.life !== "",
    life_entries: p.life.split("\n").filter((line) => /^- \d{4}-/.test(line)).length,
    on_air: p.slug === w.on_air,
  };
}

/** What the next request with this method and path answers instead of the normal answer. */
type Refusals = Map<string, Reply>;

function serve(state: World) {
  const calls: Recorded[] = [];
  const refusals: Refusals = new Map();
  const handler = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = new URL(String(input));
    const method = (init?.method ?? "GET").toUpperCase();
    const path = url.pathname;
    const body = typeof init?.body === "string" ? (JSON.parse(init.body) as unknown) : null;
    calls.push({ method, path, body });
    const refused = refusals.get(`${method} ${path}`);
    if (refused) {
      refusals.delete(`${method} ${path}`);
      return reply(refused);
    }

    if (path === TAB && method === "GET") {
      return reply({
        status: 200,
        json: {
          enabled: state.enabled,
          has_profile: state.has_profile,
          on: state.on,
          on_air: state.on_air,
          personalities: state.people.map((p) => summary(p, state)),
        },
      });
    }
    if (path === `${TAB}/switch` && method === "PUT") {
      state.on = (body as { on: boolean }).on;
      return reply({ status: 204 });
    }
    if (path === `${TAB}/on-air` && method === "PUT") {
      state.on_air = (body as { personality: string }).personality;
      return reply({ status: 204 });
    }
    if (path === PEOPLE && method === "POST") {
      const sent = body as { name: string; copy_from?: string };
      const slug = sent.name.toLowerCase().replace(/[^a-z0-9]+/g, "_");
      const from = state.people.find((p) => p.slug === sent.copy_from);
      state.people.push({ ...(from ?? person(slug, sent.name)), slug, name: sent.name });
      return reply({ status: 201, json: { slug } });
    }
    const slug = path.startsWith(`${PEOPLE}/`) ? path.slice(PEOPLE.length + 1) : null;
    const life = slug?.endsWith("/life") ?? false;
    const target = state.people.find((p) => p.slug === slug?.replace(/\/life$/, ""));
    if (slug !== null && target) {
      if (life && method === "PUT") {
        target.life = (body as { text: string }).text;
        return reply({ status: 204 });
      }
      if (!life && method === "GET") {
        return reply({ status: 200, json: { ...target, on_air: target.slug === state.on_air } });
      }
      if (!life && method === "PUT") {
        Object.assign(target, body);
        return reply({ status: 204 });
      }
      if (!life && method === "DELETE") {
        state.people = state.people.filter((p) => p !== target);
        return reply({ status: 204 });
      }
    }
    return reply({ status: 404, json: { detail: `not found: ${path}` } });
  };
  vi.stubGlobal("fetch", vi.fn(handler));
  return {
    calls,
    refusals,
    where: (method: string, path: string) =>
      calls.filter((call) => call.method === method && call.path === path),
  };
}

function renderTab(ui: ReactNode = <DjTab stationId={STATION} />) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>{ui}</MemoryRouter>
    </QueryClientProvider>
  );
}

const card = (name: string) => screen.getByRole("article", { name });

beforeEach(() => {
  vi.spyOn(window, "confirm").mockReturnValue(true);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("the DJ switch", () => {
  it("shows who is on air and that the DJ is on", async () => {
    serve(world());
    renderTab();
    const toggle = await screen.findByRole("switch", { name: "DJ" });
    expect(toggle.getAttribute("aria-checked")).toBe("true");
    expect(screen.getByText(/On air: Ada Vance/)).toBeTruthy();
  });

  it("turns the DJ off and on again", async () => {
    const server = serve(world());
    renderTab();
    const toggle = await screen.findByRole("switch", { name: "DJ" });

    fireEvent.click(toggle);
    await waitFor(() => expect(toggle.getAttribute("aria-checked")).toBe("false"));
    expect(server.where("PUT", `${TAB}/switch`)[0].body).toEqual({ on: false });
    expect(screen.getByText(/no new breaks are prepared/i)).toBeTruthy();

    fireEvent.click(toggle);
    await waitFor(() => expect(toggle.getAttribute("aria-checked")).toBe("true"));
    expect(server.where("PUT", `${TAB}/switch`)[1].body).toEqual({ on: true });
  });

  it("cannot be flipped when the server runs no DJ, and says why", async () => {
    serve(world({ enabled: false }));
    renderTab();
    const toggle = await screen.findByRole("switch", { name: "DJ" });
    expect((toggle as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/DJ_VOICE_TRACKS and DJ_PREP/)).toBeTruthy();
  });

  it("says when no DJ is set up for the station, and cannot be flipped", async () => {
    serve(world({ has_profile: false, on: false, on_air: null }));
    renderTab();
    const toggle = await screen.findByRole("switch", { name: "DJ" });
    expect((toggle as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/No DJ is set up for this station/)).toBeTruthy();
  });
});

describe("the personalities", () => {
  it("lists each with what a listener of the page needs to tell them apart", async () => {
    serve(world());
    renderTab();
    const ada = await screen.findByRole("article", { name: "Ada Vance" });
    expect(within(ada).getByText("On air")).toBeTruthy();
    expect(within(ada).getByText("Most days are ordinary.")).toBeTruthy();
    expect(within(ada).getByText("Heavy music")).toBeTruthy();
    expect(within(ada).getByText(/Polish/)).toBeTruthy();
    expect(within(ada).getByText(/Life: 1 entry/)).toBeTruthy();
    const bo = card("Bo Rink");
    expect(within(bo).queryByText("On air")).toBeNull();
    expect(within(bo).getByText(/No life yet/)).toBeTruthy();
  });

  it("puts another personality on air", async () => {
    const server = serve(world());
    renderTab();
    await screen.findByRole("article", { name: "Ada Vance" });

    fireEvent.click(within(card("Bo Rink")).getByRole("button", { name: "Put on air" }));

    await waitFor(() => expect(within(card("Bo Rink")).getByText("On air")).toBeTruthy());
    expect(server.where("PUT", `${TAB}/on-air`)[0].body).toEqual({ personality: "bo_rink" });
    expect(within(card("Ada Vance")).queryByText("On air")).toBeNull();
  });

  it("makes a new personality from a name and opens it to fill in", async () => {
    const server = serve(world());
    renderTab();
    await screen.findByRole("article", { name: "Ada Vance" });

    fireEvent.click(screen.getByRole("button", { name: "New personality" }));
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Cy Dunn" } });
    fireEvent.click(screen.getByRole("button", { name: "Create" }));

    expect(await screen.findByRole("heading", { name: "Edit Cy Dunn" })).toBeTruthy();
    expect(server.where("POST", PEOPLE)[0].body).toEqual({ name: "Cy Dunn", copy_from: null });
  });

  it("copies a personality under a new name", async () => {
    const server = serve(world());
    renderTab();
    await screen.findByRole("article", { name: "Ada Vance" });

    fireEvent.click(within(card("Ada Vance")).getByRole("button", { name: "Duplicate" }));
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Ada Two" } });
    fireEvent.click(screen.getByRole("button", { name: "Create" }));

    await screen.findByRole("heading", { name: "Edit Ada Two" });
    expect(server.where("POST", PEOPLE)[0].body).toEqual({
      name: "Ada Two",
      copy_from: "ada_vance",
    });
  });

  it("says so when the name is taken", async () => {
    const server = serve(world());
    server.refusals.set(`POST ${PEOPLE}`, {
      status: 409,
      json: { detail: "there is already a personality called ada_vance" },
    });
    renderTab();
    await screen.findByRole("article", { name: "Ada Vance" });

    fireEvent.click(screen.getByRole("button", { name: "New personality" }));
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Ada Vance" } });
    fireEvent.click(screen.getByRole("button", { name: "Create" }));

    expect((await screen.findByRole("alert")).textContent).toMatch(/already a personality/);
  });

  it("moves one to the trash after asking, and will not for the one on air", async () => {
    const server = serve(world());
    renderTab();
    await screen.findByRole("article", { name: "Ada Vance" });
    const onAirDelete = within(card("Ada Vance")).getByRole("button", { name: "Delete" });
    expect((onAirDelete as HTMLButtonElement).disabled).toBe(true);

    fireEvent.click(within(card("Bo Rink")).getByRole("button", { name: "Delete" }));

    await waitFor(() => expect(screen.queryByRole("article", { name: "Bo Rink" })).toBeNull());
    expect(window.confirm).toHaveBeenCalledWith(expect.stringContaining("Bo Rink"));
    expect(server.where("DELETE", `${PEOPLE}/bo_rink`)).toHaveLength(1);
  });

  it("does not delete when the question is answered no", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(false);
    const server = serve(world());
    renderTab();
    await screen.findByRole("article", { name: "Ada Vance" });

    fireEvent.click(within(card("Bo Rink")).getByRole("button", { name: "Delete" }));

    expect(server.where("DELETE", `${PEOPLE}/bo_rink`)).toHaveLength(0);
  });
});

describe("the editor", () => {
  async function openAda() {
    const server = serve(world());
    renderTab();
    await screen.findByRole("article", { name: "Ada Vance" });
    fireEvent.click(within(card("Ada Vance")).getByRole("button", { name: "Edit" }));
    await screen.findByRole("heading", { name: "Edit Ada Vance" });
    return server;
  }

  it("shows the fields, lists one item to a line", async () => {
    await openAda();
    expect((screen.getByLabelText("Worldview") as HTMLTextAreaElement).value).toBe(
      "Most days are ordinary."
    );
    expect((screen.getByLabelText("Loves") as HTMLTextAreaElement).value).toBe(
      "Heavy music\nThe Packers"
    );
    expect((screen.getByLabelText("Can't stand") as HTMLInputElement).value).toBe("Polish");
  });

  it("saves only what was changed", async () => {
    const server = await openAda();
    expect((screen.getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(true);

    fireEvent.change(screen.getByLabelText("Never says"), {
      target: { value: "epic\n\nawesome\n" },
    });
    fireEvent.change(screen.getByLabelText("Worldview"), { target: { value: "Plain." } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(server.where("PUT", `${PEOPLE}/ada_vance`)).toHaveLength(1));
    expect(server.where("PUT", `${PEOPLE}/ada_vance`)[0].body).toEqual({
      worldview: "Plain.",
      never_says: ["epic", "awesome"],
    });
    expect(await screen.findByText("Saved")).toBeTruthy();
  });

  it("puts the server's reason beside the field it refused", async () => {
    const server = await openAda();
    server.refusals.set(`PUT ${PEOPLE}/ada_vance`, {
      status: 422,
      json: {
        detail: [
          {
            loc: ["body", "worldview"],
            msg: "worldview is longer than 2000 characters",
            type: "x",
          },
        ],
      },
    });

    fireEvent.change(screen.getByLabelText("Worldview"), { target: { value: "Too long." } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    const message = await screen.findByText("worldview is longer than 2000 characters");
    expect(message.getAttribute("id")).toBe("worldview-error");
    expect(screen.getByLabelText("Worldview").getAttribute("aria-describedby")).toBe(
      "worldview-error"
    );
  });

  it("edits the life and says why when it will not read", async () => {
    const server = await openAda();
    fireEvent.click(screen.getByRole("button", { name: "Life" }));
    const box = screen.getByLabelText("Life") as HTMLTextAreaElement;
    expect(box.value).toContain("Born: 1975-05-01");

    fireEvent.change(box, { target: { value: "- 2001-01-01: no birthday\n" } });
    server.refusals.set(`PUT ${PEOPLE}/ada_vance/life`, {
      status: 422,
      json: { detail: [{ loc: ["body", "life"], msg: "no 'Born: YYYY-MM-DD' line", type: "x" }] },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save life" }));
    expect((await screen.findByRole("alert")).textContent).toMatch(/no 'Born: YYYY-MM-DD' line/);

    fireEvent.change(box, { target: { value: "Born: 1980-01-02\n" } });
    fireEvent.click(screen.getByRole("button", { name: "Save life" }));
    await waitFor(() => expect(server.where("PUT", `${PEOPLE}/ada_vance/life`)).toHaveLength(2));
    expect(server.where("PUT", `${PEOPLE}/ada_vance/life`)[1].body).toEqual({
      text: "Born: 1980-01-02\n",
    });
  });

  it("goes back to the list", async () => {
    await openAda();
    fireEvent.click(screen.getByRole("button", { name: "Back to the list" }));
    expect(await screen.findByRole("article", { name: "Bo Rink" })).toBeTruthy();
  });
});
