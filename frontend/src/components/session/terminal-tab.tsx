"use client";

import { Play, Square } from "lucide-react";
import dynamic from "next/dynamic";
import { useMemo, useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { ApiError, errorMessage } from "@/lib/api/client";
import { useRunCommand, useStopCommand } from "@/lib/api/hooks";
import { terminalCommands, type Item } from "@/lib/transcript/reducer";

const XtermView = dynamic(() => import("./xterm-view"), {
  ssr: false,
  loading: () => <div className="p-4 text-small text-text-muted">Loading the terminal...</div>,
});

/** Terminal tab (plan 7.4): every command, agent and user; a box to run one in the sandbox; Stop. */
export function TerminalTab({ sessionId, items }: { sessionId: string; items: Item[] }) {
  const commands = useMemo(() => terminalCommands(items), [items]);
  const run = useRunCommand(sessionId);
  const stop = useStopCommand(sessionId);
  const [command, setCommand] = useState("");
  const [error, setError] = useState<string | null>(null);
  const userRunning = commands.some((c) => c.source === "user" && c.status === "running");
  const busy = userRunning || run.isPending;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const cmd = command.trim();
    if (!cmd || busy) return;
    setError(null);
    try {
      await run.mutateAsync(cmd);
      setCommand("");
    } catch (err) {
      setError(
        err instanceof ApiError && err.code === "terminal_busy" ? "A command is still running. Stop it or wait." : errorMessage(err),
      );
    }
  };

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="min-h-0 flex-1 bg-surface">
        {commands.length ? (
          <XtermView commands={commands} />
        ) : (
          <p className="p-4 text-small text-text-muted">Commands the agent runs, and yours, appear here.</p>
        )}
      </div>
      <form onSubmit={submit} className="flex shrink-0 items-center gap-2 border-t p-2">
        <label htmlFor="terminal-input" className="sr-only">
          Run a command in the sandbox
        </label>
        <span className="font-mono text-code text-text-muted" aria-hidden>
          $
        </span>
        <input
          id="terminal-input"
          value={command}
          onChange={(e) => setCommand(e.target.value)}
          disabled={busy}
          placeholder={busy ? "A command is running..." : "Run a command in the sandbox"}
          autoComplete="off"
          spellCheck={false}
          className="h-9 min-w-0 flex-1 rounded-lg border bg-surface px-2.5 font-mono text-code placeholder:font-sans placeholder:text-text-muted disabled:opacity-60"
        />
        {userRunning ? (
          <Button type="button" variant="outline" onClick={() => stop.mutate()} disabled={stop.isPending}>
            <Square className="fill-current" aria-hidden /> Stop
          </Button>
        ) : (
          <Button type="submit" disabled={!command.trim() || busy}>
            <Play aria-hidden /> Run
          </Button>
        )}
      </form>
      {error && (
        <p role="alert" className="border-t bg-danger-soft px-3 py-1.5 text-small text-danger-text">
          {error}
        </p>
      )}
    </div>
  );
}
