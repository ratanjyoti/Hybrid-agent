import { describe, expect, it } from "vitest";

import { contextTokens, duration, plural, relativeTime, sessionStatus, usd } from "@/lib/format";
import { backoffMs, SSEParser } from "@/lib/sse/parse";

describe("SSEParser", () => {
  it("parses events split across chunks and skips comments", () => {
    const p = new SSEParser();
    expect(p.feed("retry: 2000\n\n: ping\n\nid: 7\nevent: message.delta\nda")).toEqual([]);
    const out = p.feed('ta: {"text":"hi"}\n\n');
    expect(out).toEqual([{ id: "7", event: "message.delta", data: '{"text":"hi"}', retry: null }]);
  });

  it("joins multi-line data and handles CRLF", () => {
    const p = new SSEParser();
    expect(p.feed("id: 1\r\ndata: a\r\ndata: b\r\n\r\n")).toEqual([{ id: "1", event: "message", data: "a\nb", retry: null }]);
  });

  it("keeps the last id for later events", () => {
    const p = new SSEParser();
    p.feed("id: 3\ndata: x\n\n");
    expect(p.feed("data: y\n\n")[0].id).toBe("3");
  });
});

describe("backoffMs", () => {
  it("doubles up to 30 s", () => {
    expect([0, 1, 2, 3, 4, 5, 9].map(backoffMs)).toEqual([1000, 2000, 4000, 8000, 16000, 30000, 30000]);
  });
});

describe("format", () => {
  it("formats money", () => {
    expect(usd("0.42")).toBe("$0.42");
    expect(usd(0)).toBe("$0.00");
    expect(usd("0.0012")).toBe("<$0.01");
    expect(usd("0.0012", 4)).toBe("$0.0012");
    expect(usd("bad")).toBe("$0.00");
  });

  it("formats relative times", () => {
    const now = Date.parse("2026-12-08T12:00:00Z");
    expect(relativeTime("2026-12-08T11:59:50Z", now)).toBe("just now");
    expect(relativeTime("2026-12-08T11:55:00Z", now)).toBe("5 min. ago");
    expect(relativeTime("2026-12-07T12:00:00Z", now)).toBe("yesterday");
    expect(relativeTime(null, now)).toBe("");
  });

  it("formats durations", () => {
    expect(duration(null)).toBe("");
    expect(duration(250)).toBe("250 ms");
    expect(duration(1500)).toBe("1.5 s");
    expect(duration(9_940)).toBe("9.9 s");
    expect(duration(9_960)).toBe("10 s");
    expect(duration(42_400)).toBe("42 s");
    expect(duration(59_600)).toBe("1 min 0 s");
    expect(duration(75_000)).toBe("1 min 15 s");
    expect(duration(119_600)).toBe("2 min 0 s");
    expect(duration(3_599_700)).toBe("60 min 0 s");
  });

  it("formats context windows", () => {
    expect(contextTokens(8_192)).toBe("8k");
    expect(contextTokens(131_072)).toBe("131k");
    expect(contextTokens(200_000)).toBe("200k");
    expect(contextTokens(1_000_000)).toBe("1M");
    expect(contextTokens(1_048_576)).toBe("1.05M");
    expect(contextTokens(2_000_000)).toBe("2M");
  });

  it("maps session statuses to labels", () => {
    expect(sessionStatus("running")).toEqual({ kind: "running", label: "Working..." });
    expect(sessionStatus("waiting_approval").label).toBe("Waiting for you");
    expect(sessionStatus("idle", false).label).toBe("Idle");
    expect(sessionStatus("idle").label).toBe("Done");
  });

  it("pluralises", () => {
    expect(plural(1, "file")).toBe("1 file");
    expect(plural(2, "search", "searches")).toBe("2 searches");
  });
});
