"use client";

/**
 * useSessionEvents(sessionId): the live transcript (plan 7.6, 7.10).
 *
 * Streams `/api/v1/sessions/{id}/events` with fetch (so `Last-Event-ID` can be sent on reconnect), replays from seq 0
 * on page load, applies events in requestAnimationFrame batches, and reconnects with backoff 1, 2, 4, 8 ... 30 s. After
 * MAX_FAILURES failures in a row it stops and reports "lost" until `retry()` is called. A stream the server ends
 * cleanly (long-poll mode, ADR 0019) is asked for again after CLEAN_END_RECONNECT_MS, from the last seq.
 *
 * `replayEnd` is the session's last seq when the page opened (null until known): events up to it are history, so
 * one-off reactions (the budget dialog) skip them however many chunks and frames the replay takes.
 */
import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";

import { keys, sessionQuery, type Session } from "@/lib/api/hooks";
import {
  addPending as addPendingItem,
  applyEvents,
  dropPending as dropPendingItems,
  emptyTranscript,
  type SessionEvent,
  type TranscriptState,
} from "@/lib/transcript/reducer";

import { backoffMs, MAX_FAILURES, SSEParser } from "./parse";

export type Connection = "connecting" | "open" | "reconnecting" | "lost";

const CLEAN_END_RECONNECT_MS = 250;
const WORKSPACE_EVENTS =new Set(["file.changed", "run.completed", "task.status", "tool.completed"]);

export function useSessionEvents(sessionId: string) {
  const qc = useQueryClient();
  const [state, setState] = useState<TranscriptState>(emptyTranscript);
  const [connection, setConnection] = useState<Connection>("connecting");
  const [loaded, setLoaded] = useState(false);
  const [generation, setGeneration] = useState(0);
  const [replayEnd, setReplayEnd] = useState<number | null>(null);
  const lastSeq = useRef(0);
  const streamFor = useRef<string | null>(null);
  const queue = useRef<SessionEvent[]>([]);
  /** Cancels the scheduled flush (an animation frame or a timer). */
  const frame = useRef<(() => void) | null>(null);

  // Reset when the session changes.
  const [prevId, setPrevId] = useState(sessionId);
  if (prevId !== sessionId) {
    setPrevId(sessionId);
    setState(emptyTranscript());
    setLoaded(false);
    setReplayEnd(null);
    setConnection("connecting");
  }

  const flush = useCallback(() => {
    frame.current = null;
    const batch = queue.current;
    if (!batch.length) return;
    queue.current = [];
    setState((s) => applyEvents(s, batch));
    const types = new Set(batch.map((e) => e.type));
    const status = [...batch].reverse().find((e) => e.type === "session.status");
    const cost = [...batch].reverse().find((e) => e.type === "cost.updated");
    if (status || cost) {
      qc.setQueryData(keys.session(sessionId), (old: Session | undefined) =>
        old
          ? {
              ...old,
              ...(status ? { status: String(status.payload.status), status_reason: (status.payload.reason as string) ?? null } : {}),
              ...(cost
                ? {
                    cost_usd: String(cost.payload.session_cost_usd ?? old.cost_usd),
                    est_frontier_cost_usd: String(cost.payload.est_frontier_cost_usd ?? old.est_frontier_cost_usd),
                  }
                : {}),
            }
          : old,
      );
    }
    if (status) qc.invalidateQueries({ queryKey: ["sessions"] });
    if ([...types].some((t) => WORKSPACE_EVENTS.has(t))) {
      qc.invalidateQueries({ queryKey: keys.changes(sessionId) });
      qc.invalidateQueries({ queryKey: ["tree", sessionId] });
      qc.invalidateQueries({ queryKey: ["file", sessionId] }); // the Files viewer
      qc.invalidateQueries({ queryKey: ["files", sessionId] }); // the composer's @ picker
      qc.invalidateQueries({ queryKey: keys.tasks(sessionId) });
    }
    if (types.has("plan.proposed") || types.has("plan.decided")) qc.invalidateQueries({ queryKey: keys.plan(sessionId) });
    if (types.has("verification.completed") || types.has("escalation")) {
      qc.invalidateQueries({ queryKey: keys.tasks(sessionId) });
    }
    if (types.has("session.summary") || types.has("message.created") || types.has("session.status")) {
      qc.invalidateQueries({ queryKey: keys.session(sessionId) });
    }
    if (types.has("session.project")) {
      // ADR 0038: the session moved into a new project: its header, the sidebar groups and the project lists change.
      qc.invalidateQueries({ queryKey: keys.session(sessionId) });
      qc.invalidateQueries({ queryKey: keys.projects });
      qc.invalidateQueries({ queryKey: ["sessions"] });
    }
  }, [qc, sessionId]);

  useEffect(() => {
    if (!sessionId) return;
    let stopped = false;
    let failures = 0;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let ctrl: AbortController | null = null;
    if (streamFor.current !== sessionId) {
      streamFor.current = sessionId; // a manual retry keeps its place; a new session starts from 0
      lastSeq.current = 0;
      void qc
        .fetchQuery({ ...sessionQuery(sessionId), staleTime: 0 })
        .then((s) => s.last_seq)
        .catch(() => lastSeq.current) // best effort: what has arrived so far
        .then((seq) => {
          if (streamFor.current === sessionId) setReplayEnd(seq);
        });
    }

    const enqueue = (ev: SessionEvent) => {
      if (ev.seq <= lastSeq.current) return;
      lastSeq.current = ev.seq;
      queue.current.push(ev);
      if (frame.current === null) {
        if (typeof requestAnimationFrame === "function" && document.visibilityState === "visible") {
          const raf = requestAnimationFrame(flush);
          frame.current = () => cancelAnimationFrame(raf);
        } else {
          const t = setTimeout(flush, 16);
          frame.current = () => clearTimeout(t);
        }
      }
    };

    const connect = async () => {
      ctrl = new AbortController();
      const headers: Record<string, string> = { Accept: "text/event-stream" };
      if (lastSeq.current) headers["Last-Event-ID"] = String(lastSeq.current);
      try {
        const res = await fetch(`/api/v1/sessions/${sessionId}/events?after=${lastSeq.current}`, {
          headers,
          credentials: "same-origin",
          signal: ctrl.signal,
          cache: "no-store",
        });
        if (res.status === 401) {
          // eslint-disable-next-line @next/next/no-location-assign-relative-destination -- full reload drops cached user data
          window.location.assign("/sign-in");
          return;
        }
        if (res.status === 404) {
          setConnection("lost");
          setLoaded(true);
          return;
        }
        if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`);
        failures = 0;
        setConnection("open");
        const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
        const parser = new SSEParser();
        let sawData = false;
        // The replay is done when the stream goes quiet; until then the transcript shows a skeleton.
        const quiet = setTimeout(() => setLoaded(true), 400);
        while (!stopped) {
          const { value, done } = await reader.read();
          if (done) break;
          for (const raw of parser.feed(value)) {
            if (raw.event === "message" && !raw.data) continue;
            const seq = Number(raw.id);
            if (!Number.isFinite(seq)) continue;
            let payload: Record<string, unknown> = {};
            try {
              payload = JSON.parse(raw.data) as Record<string, unknown>;
            } catch {
              continue;
            }
            sawData = true;
            enqueue({ seq, type: raw.event, payload });
          }
          if (sawData) setLoaded(true);
        }
        clearTimeout(quiet);
        if (stopped) return;
        // A clean end is not a failure: the server ends each response in long-poll mode (ADR 0019) and a proxy may
        // close a long stream. Ask again from the last seq; the connection stays "open".
        timer = setTimeout(connect, CLEAN_END_RECONNECT_MS);
      } catch (err) {
        if (stopped || (err instanceof DOMException && err.name === "AbortError")) return;
        failures += 1;
        setLoaded(true);
        if (failures >= MAX_FAILURES) {
          setConnection("lost");
          return;
        }
        setConnection("reconnecting");
        timer = setTimeout(connect, backoffMs(failures - 1));
      }
    };

    void connect();
    return () => {
      stopped = true;
      ctrl?.abort();
      if (timer) clearTimeout(timer);
      frame.current?.();
      frame.current = null;
      queue.current = [];
    };
  }, [sessionId, generation, flush, qc]);

  const retry = useCallback(() => {
    setConnection("connecting");
    setGeneration((g) => g + 1);
  }, []);

  const addPending = useCallback((text: string, mode: string) => setState((s) => addPendingItem(s, text, mode)), []);
  const dropPending = useCallback(() => setState((s) => dropPendingItems(s)), []);

  return { state, connection, loaded, replayEnd, retry, addPending, dropPending };
}
