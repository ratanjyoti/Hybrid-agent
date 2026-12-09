import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { debounce } from "../../src/index";

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("debounce (default: trailing only)", () => {
  it("calls once after the wait with the latest arguments", () => {
    const fn = vi.fn();
    const debounced = debounce(fn, 100);
    debounced("a");
    debounced("b");
    debounced("c");
    expect(fn).not.toHaveBeenCalled();
    vi.advanceTimersByTime(99);
    expect(fn).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(fn).toHaveBeenCalledTimes(1);
    expect(fn).toHaveBeenLastCalledWith("c");
  });

  it("restarts the timer on every call", () => {
    const fn = vi.fn();
    const debounced = debounce(fn, 100);
    debounced(1);
    vi.advanceTimersByTime(80);
    debounced(2);
    vi.advanceTimersByTime(80);
    expect(fn).not.toHaveBeenCalled();
    vi.advanceTimersByTime(30);
    expect(fn).toHaveBeenCalledTimes(1);
    expect(fn).toHaveBeenLastCalledWith(2);
  });

  it("starts a new burst after the wait", () => {
    const fn = vi.fn();
    const debounced = debounce(fn, 50);
    debounced("x");
    vi.advanceTimersByTime(60);
    debounced("y");
    vi.advanceTimersByTime(60);
    expect(fn.mock.calls).toEqual([["x"], ["y"]]);
  });
});

describe("debounce with leading", () => {
  it("leading only: calls at the start of a burst and never at the end", () => {
    const fn = vi.fn();
    const debounced = debounce(fn, 100, { leading: true, trailing: false });
    debounced("first");
    expect(fn).toHaveBeenCalledTimes(1);
    expect(fn).toHaveBeenLastCalledWith("first");
    vi.advanceTimersByTime(50);
    debounced("second");
    vi.advanceTimersByTime(80);
    debounced("third");
    vi.advanceTimersByTime(500);
    expect(fn).toHaveBeenCalledTimes(1);
    debounced("next burst");
    expect(fn).toHaveBeenCalledTimes(2);
    expect(fn).toHaveBeenLastCalledWith("next burst");
  });

  it("leading and trailing: one call for a single invocation", () => {
    const fn = vi.fn();
    const debounced = debounce(fn, 100, { leading: true, trailing: true });
    debounced("only");
    vi.advanceTimersByTime(500);
    expect(fn.mock.calls).toEqual([["only"]]);
  });

  it("leading and trailing: first and last arguments for a burst", () => {
    const fn = vi.fn();
    const debounced = debounce(fn, 100, { leading: true, trailing: true });
    debounced(1);
    debounced(2);
    debounced(3);
    expect(fn.mock.calls).toEqual([[1]]);
    vi.advanceTimersByTime(100);
    expect(fn.mock.calls).toEqual([[1], [3]]);
  });

  it("leading defaults trailing to true", () => {
    const fn = vi.fn();
    const debounced = debounce(fn, 100, { leading: true });
    debounced("a");
    debounced("b");
    vi.advanceTimersByTime(100);
    expect(fn.mock.calls).toEqual([["a"], ["b"]]);
  });

  it("never calls when both are false", () => {
    const fn = vi.fn();
    const debounced = debounce(fn, 100, { leading: false, trailing: false });
    debounced();
    vi.advanceTimersByTime(500);
    expect(fn).not.toHaveBeenCalled();
  });
});

describe("cancel", () => {
  it("drops the pending trailing call", () => {
    const fn = vi.fn();
    const debounced = debounce(fn, 100);
    debounced("a");
    debounced.cancel();
    vi.advanceTimersByTime(500);
    expect(fn).not.toHaveBeenCalled();
  });

  it("resets the burst so the next call is leading again", () => {
    const fn = vi.fn();
    const debounced = debounce(fn, 100, { leading: true, trailing: false });
    debounced("a");
    debounced.cancel();
    debounced("b");
    expect(fn.mock.calls).toEqual([["a"], ["b"]]);
  });
});

describe("types", () => {
  it("keeps the argument types of fn", () => {
    const seen: string[] = [];
    const debounced = debounce((name: string, times: number) => {
      seen.push(name.repeat(times));
    }, 10);
    // @ts-expect-error wrong argument type must not compile
    const wrong = () => debounced(1, 2);
    expect(typeof wrong).toBe("function");
    debounced("ab", 2);
    vi.advanceTimersByTime(10);
    expect(seen).toEqual(["abab"]);
  });
});
