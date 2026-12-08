"use client";

/** Read-only xterm.js stream of every command (plan 7.4). Loaded with next/dynamic only when the tab opens. */
import "@xterm/xterm/css/xterm.css";

import { FitAddon } from "@xterm/addon-fit";
import { Terminal } from "@xterm/xterm";
import { useEffect, useRef } from "react";

import type { ToolItem } from "@/lib/transcript/reducer";
import { useDark } from "@/lib/use-dark";

const LIGHT = { background: "#fdfcfd", foreground: "#211f26", cursor: "#211f26", selectionBackground: "#d7cff9" };
const DARK = { background: "#18181a", foreground: "#ededef", cursor: "#ededef", selectionBackground: "#3b2f6e" };

interface Written {
  out: number;
  done: boolean;
}

const crlf = (s: string) => s.replace(/\r?\n/g, "\r\n");

export default function XtermView({ commands }: { commands: ToolItem[] }) {
  const host = useRef<HTMLDivElement>(null);
  const term = useRef<Terminal | null>(null);
  const written = useRef(new Map<string, Written>());
  const dark = useDark();

  useEffect(() => {
    if (!host.current) return;
    const t = new Terminal({
      convertEol: false,
      disableStdin: true,
      cursorBlink: false,
      fontFamily: "var(--font-geist-mono), ui-monospace, monospace",
      fontSize: 13,
      lineHeight: 1.35,
      scrollback: 5000,
      screenReaderMode: true,
    });
    const fit = new FitAddon();
    t.loadAddon(fit);
    t.open(host.current);
    term.current = t;
    written.current = new Map();
    const ro = new ResizeObserver(() => {
      try {
        fit.fit();
      } catch {
        /* hidden */
      }
    });
    ro.observe(host.current);
    return () => {
      ro.disconnect();
      t.dispose();
      term.current = null;
    };
  }, []);

  useEffect(() => {
    if (term.current) term.current.options.theme = dark ? DARK : LIGHT;
  }, [dark]);

  useEffect(() => {
    const t = term.current;
    if (!t) return;
    for (const c of commands) {
      let w = written.current.get(c.key);
      if (!w) {
        w = { out: 0, done: false };
        written.current.set(c.key, w);
        const who = c.source === "user" ? "\x1b[35myou$\x1b[0m" : "\x1b[36magent$\x1b[0m";
        t.write(`${who} ${c.argsSummary}\r\n`);
      }
      if (c.output.length > w.out) {
        t.write(crlf(c.output.slice(w.out)));
        w.out = c.output.length;
      }
      if (!w.done && c.status !== "running") {
        w.done = true;
        if (c.output && !c.output.endsWith("\n")) t.write("\r\n");
        const ok = c.status === "ok" && (c.exitCode == null || c.exitCode === 0);
        const tail = ok ? "\x1b[32m✓ exit 0\x1b[0m" : `\x1b[31m✗ ${c.exitCode != null ? `exit ${c.exitCode}` : c.status}\x1b[0m`;
        t.write(`${tail}\r\n\r\n`);
      }
    }
  }, [commands]);

  return <div ref={host} className="h-full w-full px-2 py-1" aria-label="Terminal output" data-testid="terminal" />;
}
