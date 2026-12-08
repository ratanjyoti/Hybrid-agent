/** Incremental parser for `text/event-stream` (WHATWG SSE): feed chunks, get complete events. Pure, unit-tested. */

export interface RawEvent {
  id: string | null;
  event: string;
  data: string;
  retry: number | null;
}

export class SSEParser {
  private buffer = "";
  private id: string | null = null;
  private event = "";
  private data: string[] = [];
  private retry: number | null = null;

  feed(chunk: string): RawEvent[] {
    this.buffer += chunk;
    const out: RawEvent[] = [];
    let nl: number;
    while ((nl = this.buffer.search(/\r\n|\r|\n/)) >= 0) {
      const line = this.buffer.slice(0, nl);
      const sepLen = this.buffer.startsWith("\r\n", nl) ? 2 : 1;
      this.buffer = this.buffer.slice(nl + sepLen);
      const ev = this.line(line);
      if (ev) out.push(ev);
    }
    return out;
  }

  private line(line: string): RawEvent | null {
    if (line === "") {
      if (!this.data.length && !this.event) {
        this.retry = null;
        return null;
      }
      const ev: RawEvent = {
        id: this.id,
        event: this.event || "message",
        data: this.data.join("\n"),
        retry: this.retry,
      };
      this.event = "";
      this.data = [];
      this.retry = null;
      return ev;
    }
    if (line.startsWith(":")) return null; // comment (": ping")
    const colon = line.indexOf(":");
    const field = colon < 0 ? line : line.slice(0, colon);
    let value = colon < 0 ? "" : line.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    if (field === "data") this.data.push(value);
    else if (field === "event") this.event = value;
    else if (field === "id" && !value.includes("\0")) this.id = value;
    else if (field === "retry" && /^\d+$/.test(value)) this.retry = Number(value);
    return null;
  }
}

/** Reconnect delays (plan 7.6): 1, 2, 4, 8 s, then 30 s at most. */
export function backoffMs(attempt: number): number {
  return Math.min(30_000, 1000 * 2 ** Math.max(0, attempt));
}

/** After this many failures in a row the banner says "Connection lost" and waits for Retry. */
export const MAX_FAILURES = 5;
