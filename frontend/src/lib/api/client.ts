/** Typed API client (openapi-fetch over the generated schema). The browser calls /api/... on the same origin. */
import createClient, { type Middleware } from "openapi-fetch";

import type { components, paths } from "./schema";

export type Schemas = components["schemas"];

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public details: Record<string, unknown> = {},
  ) {
    super(message);
    this.name = "ApiError";
  }
}

type ErrorBody = { error?: { code?: string; message?: string; details?: Record<string, unknown> }; detail?: unknown };

export function toApiError(status: number, body: unknown): ApiError {
  const b = (body ?? {}) as ErrorBody;
  if (b.error) {
    return new ApiError(status, b.error.code ?? "error", b.error.message ?? "Something went wrong", b.error.details);
  }
  if (Array.isArray(b.detail)) {
    return new ApiError(status, "validation_error", "Some fields are not valid", { detail: b.detail });
  }
  return new ApiError(status, "http_" + status, status >= 500 ? "The server had a problem. Try again." : "Request failed");
}

const redirectOn401: Middleware = {
  async onResponse({ response, request }) {
    if (response.status === 401 && typeof window !== "undefined" && !request.url.includes("/auth/")) {
      const next = window.location.pathname + window.location.search;
      if (!window.location.pathname.startsWith("/sign-in")) {
        // eslint-disable-next-line @next/next/no-location-assign-relative-destination -- full reload drops cached user data
        window.location.assign(`/sign-in?next=${encodeURIComponent(next)}`);
      }
    }
    return response;
  },
};

/**
 * The sign-in page's `?next=` as a path on this site, else "/". Browsers read "/\evil.example" as "//evil.example",
 * so the check resolves the URL instead of looking at its first characters.
 */
export function safeNextPath(next: string | null, origin: string): string {
  if (!next || !next.startsWith("/")) return "/";
  try {
    const url = new URL(next, origin);
    return url.origin === origin ? `${url.pathname}${url.search}${url.hash}` : "/";
  } catch {
    return "/";
  }
}

export const api = createClient<paths>({ baseUrl: "", credentials: "same-origin" });
api.use(redirectOn401);

/** Unwrap an openapi-fetch result: return data or throw ApiError. */
export async function unwrap<T>(
  promise: Promise<{ data?: T; error?: unknown; response: Response }>,
): Promise<T> {
  let result: { data?: T; error?: unknown; response: Response };
  try {
    result = await promise;
  } catch {
    throw new ApiError(0, "network", "Cannot reach the server. Check your connection.");
  }
  if (result.error !== undefined || !result.response.ok) {
    throw toApiError(result.response.status, result.error);
  }
  return result.data as T;
}

export function errorMessage(err: unknown): string {
  if (err instanceof ApiError) return err.message;
  if (err instanceof Error) return err.message;
  return "Something went wrong";
}

/** A fresh idempotency key for one user action (plan 4.5). */
export function idempotencyKey(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
}
