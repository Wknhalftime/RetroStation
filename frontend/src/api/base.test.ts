// Phase 4.2 PR 2, the staging port (SPEC fix 3; readiness fix 4): the frontend's API address is
// VITE_API_BASE, read once in api/base.ts, default the dev API on 8010; staging runs its
// frontend on 5174 with VITE_API_BASE at 8020. client.ts re-exports API_BASE (the locked
// client.test.ts imports it from there), and the task poll and the socket use the same base,
// so no other source file names the dev API's address.
import { describe, it, expect } from "vitest";
import { readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import { API_BASE as BASE, apiBase, wsUrl } from "./base";
import { API_BASE } from "./client";

const SRC = path.resolve(__dirname, "..");

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((entry) => {
    const full = path.join(dir, entry);
    if (statSync(full).isDirectory()) return sources(full);
    return /\.(ts|tsx)$/.test(entry) && !/\.test\.(ts|tsx)$/.test(entry) ? [full] : [];
  });
}

describe("the API's base address", () => {
  it("defaults to the dev API on 8010", () => {
    expect(apiBase({})).toBe("http://127.0.0.1:8010");
  });

  it("takes VITE_API_BASE, so staging's frontend reaches its API on 8020", () => {
    expect(apiBase({ VITE_API_BASE: "http://127.0.0.1:8020" })).toBe("http://127.0.0.1:8020");
  });

  it("ignores an empty value and drops a trailing slash", () => {
    expect(apiBase({ VITE_API_BASE: "" })).toBe("http://127.0.0.1:8010");
    expect(apiBase({ VITE_API_BASE: "http://127.0.0.1:8020/" })).toBe("http://127.0.0.1:8020");
  });

  it("gives the socket's address on the same host and port", () => {
    expect(wsUrl("http://127.0.0.1:8020")).toBe("ws://127.0.0.1:8020/ws?token=dev-token");
    expect(wsUrl("https://radio.example")).toBe("wss://radio.example/ws?token=dev-token");
  });

  it("is the one base: client re-exports it", () => {
    expect(API_BASE).toBe(BASE);
  });

  it("is named nowhere else in the sources", () => {
    const naming = sources(SRC).filter(
      (file) =>
        path.basename(file) !== "base.ts" && readFileSync(file, "utf8").includes("127.0.0.1:8010")
    );
    expect(naming.map((file) => path.relative(SRC, file))).toEqual([]);
  });
});
