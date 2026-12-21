"use client";

import { CloudOff } from "lucide-react";

import { useServiceStatus } from "@/lib/api/hooks";

/**
 * The website can be up while the machine that runs the agent is off (ADR 0047). Then messages wait in the queue, so
 * the page says so instead of looking stuck. Nothing shows while the state is unknown.
 */
export function WorkerBanner() {
  const status = useServiceStatus();
  if (status.data?.worker_online !== false) return null;
  return (
    <p role="status" className="flex items-center justify-center gap-2 border-b bg-warning-soft px-4 py-2 text-small text-warning-text">
      <CloudOff className="size-4 shrink-0" aria-hidden />
      The agent is offline right now. You can look around, and messages you send wait until it is back.
    </p>
  );
}
