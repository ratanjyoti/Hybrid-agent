import { describe, expect, it } from "vitest";
import { deepMerge, isPlainObject } from "../src/index";

describe("deepMerge", () => {
  it("merges nested objects", () => {
    const merged = deepMerge(
      { server: { host: "localhost", port: 80 }, debug: false },
      { server: { port: 8080 }, debug: true },
    );
    expect(merged).toEqual({ server: { host: "localhost", port: 8080 }, debug: true });
  });

  it("adds keys that only exist in the source", () => {
    expect(deepMerge({ a: 1 }, { b: { c: 2 } })).toEqual({ a: 1, b: { c: 2 } });
  });

  it("overwrites values of a different kind", () => {
    expect(deepMerge({ a: { b: 1 } } as object, { a: 5 })).toEqual({ a: 5 });
  });

  it("does not mutate its inputs", () => {
    const target = { nested: { x: 1 } };
    const source = { nested: { y: 2 } };
    deepMerge(target, source);
    expect(target).toEqual({ nested: { x: 1 } });
    expect(source).toEqual({ nested: { y: 2 } });
  });

  it("ignores prototype-polluting keys", () => {
    const merged = deepMerge({}, JSON.parse('{"__proto__": {"polluted": true}}') as object);
    expect(({} as Record<string, unknown>)["polluted"]).toBeUndefined();
    expect(Object.keys(merged)).toEqual([]);
  });
});

describe("isPlainObject", () => {
  it.each([
    [{}, true],
    [Object.create(null), true],
    [[], false],
    [new Date(), false],
    [null, false],
    ["text", false],
  ])("%o -> %s", (value, expected) => {
    expect(isPlainObject(value)).toBe(expected);
  });
});
