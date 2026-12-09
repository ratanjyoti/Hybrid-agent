import { describe, expect, it } from "vitest";
import { deepMerge } from "../../src/index";

describe("deepMerge arrays", () => {
  it("replaces arrays instead of concatenating them", () => {
    expect(deepMerge({ tags: ["a"] }, { tags: ["b"] })).toEqual({ tags: ["b"] });
  });

  it("replaces nested arrays and still merges nested objects", () => {
    const merged = deepMerge(
      { server: { hosts: ["a", "b"], port: 80 }, list: [1, 2, 3] },
      { server: { hosts: ["c"] }, list: [] as number[] },
    );
    expect(merged).toEqual({ server: { hosts: ["c"], port: 80 }, list: [] });
  });

  it("does not mutate either input", () => {
    const target = { items: [1, 2], nested: { values: ["x"] } };
    const source = { items: [3], nested: { values: ["y"] } };
    const merged = deepMerge(target, source);
    expect(target).toEqual({ items: [1, 2], nested: { values: ["x"] } });
    expect(source).toEqual({ items: [3], nested: { values: ["y"] } });
    merged.items.push(4);
    expect(target.items).toEqual([1, 2]);
  });

  it("overwrites an array with an object and an object with an array", () => {
    expect(deepMerge({ a: [1] } as object, { a: { b: 1 } })).toEqual({ a: { b: 1 } });
    expect(deepMerge({ a: { b: 1 } } as object, { a: [1] })).toEqual({ a: [1] });
  });

  it("keeps the result type of both inputs", () => {
    const merged = deepMerge({ name: "app", ports: [80] }, { ports: [8080], debug: true });
    const name: string = merged.name;
    const ports: number[] = merged.ports;
    const debug: boolean = merged.debug;
    expect([name, ports, debug]).toEqual(["app", [8080], true]);
  });
});
