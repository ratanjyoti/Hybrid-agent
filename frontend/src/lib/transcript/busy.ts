import type { Item } from "./reducer";

/** While the agent works, a new message waits until it finishes (plan 7.7). */
const BUSY = new Set(["running", "waiting_approval"]);

/** The agent asked before any work and the turn has ended (ADR 0053): your next message is the answer. */
export function waitsForAnswer(items: Item[]): boolean {
  return items.some((i) => i.kind === "approval" && i.data.kind === "clarify" && (i.data.status ?? "pending") === "pending");
}

/** Whether the composer holds new messages back. A question asked before the work leaves it free. */
export function isBusy(status: string, items: Item[]): boolean {
  if (!BUSY.has(status)) return false;
  return !(status === "waiting_approval" && waitsForAnswer(items));
}
