import { describe, it, expect } from "vitest";
import { resolveApiBase } from "./client";

// A copy of the app can be run beside another stack (the experiment branch's API is on 8020)
// by setting VITE_API_BASE; with nothing set it talks to the usual dev API as it always has.
describe("resolveApiBase", () => {
  it("is the usual dev API when nothing is set", () => {
    expect(resolveApiBase(undefined)).toBe("http://127.0.0.1:8010");
    expect(resolveApiBase("")).toBe("http://127.0.0.1:8010");
    expect(resolveApiBase("   ")).toBe("http://127.0.0.1:8010");
  });

  it("is the address set, without a trailing slash", () => {
    expect(resolveApiBase("http://127.0.0.1:8020")).toBe("http://127.0.0.1:8020");
    expect(resolveApiBase(" http://127.0.0.1:8020/ ")).toBe("http://127.0.0.1:8020");
  });
});
