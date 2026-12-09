import { describe, expect, it } from "vitest";
import { groupBy } from "../src/index";

describe("groupBy", () => {
  it("groups by key and keeps order", () => {
    const words = ["apple", "avocado", "banana", "blueberry", "cherry"];
    expect(groupBy(words, (w) => w[0] ?? "")).toEqual({
      a: ["apple", "avocado"],
      b: ["banana", "blueberry"],
      c: ["cherry"],
    });
  });

  it("works with numeric keys and any iterable", () => {
    expect(groupBy(new Set([1, 2, 3, 4]), (n) => n % 2)).toEqual({ 0: [2, 4], 1: [1, 3] });
  });
});
