# ADR 0006: Frontend core data flow (M6)

- Status: accepted
- Date: 2026-12-08

## Context
Plan 7.10 gives the frontend three kinds of state (TanStack Query, an SSE reducer, zustand) and says a page load
starts from `GET /sessions/{id}/transcript`. Building M6 raised four points the plan does not settle.

## Decision
1. **Page load replays the event stream instead of reading `/transcript`.** The session page opens
   `/sessions/{id}/events?after=0` and reduces every event in the browser (`src/lib/transcript/reducer.ts`). The server
   replays stored events in batches, then follows Redis, so one code path serves history and live updates, and the
   reducer has one shape (camelCase, typed). `/transcript` stays for exports and other clients.
   The stream is read with `fetch` and a small SSE parser (`src/lib/sse/parse.ts`), not `EventSource`, so a reconnect
   can send `Last-Event-ID` and the hook controls backoff (1, 2, 4, 8 ... 30 s; "Connection lost" after 5 failures).
   Events are applied in `requestAnimationFrame` batches.
2. **`GET /sessions/{id}/files`** (worker op `files`: `git ls-files --cached --others --exclude-standard`, at most
   5,000 paths) feeds the composer's `@` picker and the Files tab filter. The tree endpoint stays one level per call.
3. **`/auth/me` adds `llm_mode` and `has_provider_key`** (a boolean: is any provider key env var set). The Home banner
   and Settings need them; key values never leave the server. A full model status table comes with M8 (`/models`).
4. **Monaco is served by the app** from `/monaco/vs` (copied from `node_modules/monaco-editor/min/vs` by
   `scripts/copy-monaco.mjs` before `dev` and `build`), because `@monaco-editor/react` loads from a CDN by default.
   Monaco and xterm load with `next/dynamic` (`ssr: false`) only when their tab opens.
5. **The demo script `quick_edit`** (`app/llm/fake_scripts/quick_edit.yaml`) answers the M6 e2e request on a project
   made from the FastAPI template. The test scenario with the same name became `scenario_quick_edit`.
6. **A follow-up typed while the agent runs is queued in the browser** and sent when the session leaves
   running/waiting (plan 7.7 "Will be sent when the agent finishes"); the API keeps answering 409 `session_busy`.

## Alternatives
- Load `/transcript` then stream from `last_seq`: two item shapes (server snake_case and client) to keep in step.
- `EventSource`: cannot set headers, and its built-in retry hides failures from the reconnect banner.
- Return the full recursive tree for the picker: large and slow on big repositories.

## Consequences
- Opening a very long session replays all its events; fine for the MVP sizes. If it becomes slow, start from
  `/transcript` and keep the client reducer for live events.
- `public/monaco/` and `src/lib/api/openapi.json` are generated and git-ignored.
