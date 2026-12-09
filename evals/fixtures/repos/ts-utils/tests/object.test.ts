import { describe, expect, it } from "vitest";
import { omit, pick } from "../src/index";

const user = { id: 1, name: "Ada", email: "ada@example.com" };

describe("pick", () => {
  it("keeps only the given keys", () => {
    expect(pick(user, ["id", "name"])).toEqual({ id: 1, name: "Ada" });
  });
});

describe("omit", () => {
  it("drops the given keys without touching the input", () => {
    expect(omit(user, ["email"])).toEqual({ id: 1, name: "Ada" });
    expect(user.email).toBe("ada@example.com");
  });
});
