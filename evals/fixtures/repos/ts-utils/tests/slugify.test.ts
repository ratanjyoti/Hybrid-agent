import { describe, expect, it } from "vitest";
import { slugify } from "../src/index";

describe("slugify", () => {
  it.each([
    ["Hello, World!", "hello-world"],
    ["  Crème brûlée  ", "creme-brulee"],
    ["already-a-slug", "already-a-slug"],
    ["---", ""],
  ])("%j -> %j", (input, expected) => {
    expect(slugify(input)).toBe(expected);
  });

  it("supports a custom separator", () => {
    expect(slugify("Snake case please", "_")).toBe("snake_case_please");
  });
});
