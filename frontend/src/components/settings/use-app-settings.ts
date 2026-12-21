"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { ApiError, toApiError } from "@/lib/api/client";

/**
 * The Settings page's own API (ADR 0044): GET /api/v1/settings and PUT /api/v1/settings/session-defaults. Typed here
 * by hand; move to the generated schema once schema.d.ts includes these routes.
 */
export interface AppSettings {
  session_defaults: { auto_approve_plans: boolean };
  sandbox: { image: string; cpus: number; memory: string; network: "bridge" | "none"; idle_minutes: number };
  budgets: { task_usd: string; session_usd: string; month_usd: string; month_spent_usd: string; month_start: string };
  about: { version: string; python: string; schema_revision: string | null; llm_mode: "live" | "fake" };
}

export const appSettingsKey = ["app-settings"] as const;
const BASE = "/api/v1/settings";

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, { credentials: "same-origin", ...init });
  } catch {
    throw new ApiError(0, "network", "Cannot reach the server. Check your connection.");
  }
  const body: unknown = await res.json().catch(() => ({}));
  if (!res.ok) throw toApiError(res.status, body);
  return body as T;
}

export function useAppSettings() {
  return useQuery({ queryKey: appSettingsKey, queryFn: () => call<AppSettings>(BASE) });
}

/** Save the default for new sessions. Sessions that exist keep their own value. */
export function useSaveSessionDefaults() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: AppSettings["session_defaults"]) =>
      call<AppSettings>(`${BASE}/session-defaults`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      }),
    onSuccess: (data) => qc.setQueryData(appSettingsKey, data),
  });
}
