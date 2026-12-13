import { describe, expect, it } from "vitest";

import { safeNextPath } from "@/lib/api/client";

const origin = "http://127.0.0.1:3400";

describe("safeNextPath (sign-in ?next=)", () => {
  it("keeps a path on this site", () => {
    expect(safeNextPath("/s/abc?tab=files#x", origin)).toBe("/s/abc?tab=files#x");
    expect(safeNextPath("/usage", origin)).toBe("/usage");
  });

  it("refuses anything that leaves the site", () => {
    for (const next of ["//evil.example", "/\\evil.example", "/\t/evil.example", "https://evil.example/", "evil.example", "javascript:alert(1)"]) {
      expect(safeNextPath(next, origin)).toBe("/");
    }
  });

  it("falls back to home without a next", () => {
    expect(safeNextPath(null, origin)).toBe("/");
    expect(safeNextPath("", origin)).toBe("/");
  });
});
