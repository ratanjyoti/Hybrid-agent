import { describe, expect, it } from "vitest";
import { parseDuration } from "../../src/index";

const S = 1000;
const M = 60 * S;
const H = 60 * M;
const D = 24 * H;

describe("parseDuration valid input", () => {
  it.each<[string, number]>([
    ["0s", 0],
    ["45s", 45 * S],
    ["1h30m", H + 30 * M],
    ["2d", 2 * D],
    ["1500ms", 1500],
    ["5ms", 5],
    ["5m", 5 * M],
    ["90m", 90 * M],
    ["1m30s", M + 30 * S],
    ["1h500ms", H + 500],
    ["1d2h3m4s5ms", D + 2 * H + 3 * M + 4 * S + 5],
  ])("%s -> %d", (input, expected) => {
    expect(parseDuration(input)).toBe(expected);
  });
});

describe("parseDuration invalid input", () => {
  it.each([
    [""],
    ["h"],
    ["10"],
    ["1x"],
    ["1H"],
    ["-5m"],
    ["+5m"],
    ["1.5h"],
    ["1h 30m"],
    [" 1h"],
    ["1h "],
    ["30m1h"],
    ["1h1h"],
    ["1s1m"],
    ["ms"],
    ["1hour"],
  ])("%j throws RangeError", (input) => {
    expect(() => parseDuration(input)).toThrow(RangeError);
    try {
      parseDuration(input);
    } catch (error) {
      expect((error as Error).message).toContain(input);
    }
  });
});
