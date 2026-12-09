import { describe, expect, it } from "vitest";
import { chunk } from "../src/index";

describe("chunk", () => {
  it("splits into equal chunks with a shorter tail", () => {
    expect(chunk([1, 2, 3, 4, 5], 2)).toEqual([[1, 2], [3, 4], [5]]);
  });

  it("returns an empty array for empty input", () => {
    expect(chunk([], 3)).toEqual([]);
  });

  it.each([0, -1, 1.5])("rejects size %s", (size) => {
    expect(() => chunk([1], size)).toThrow(RangeError);
  });
});
