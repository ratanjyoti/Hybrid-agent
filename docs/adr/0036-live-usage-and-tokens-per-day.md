# ADR 0036: The Usage page refreshes itself and can chart tokens and calls

- Status: accepted
- Date: 2026-12-14
- Changes: plan section 7.4 (Usage: "spend per day by tier"), `GET /usage` (`by_day`).

## Context
The owner asked why the Usage page did not show live usage. Two reasons:
- **It loaded once.** `useUsage` had no refresh interval, and window-focus refetch is off app-wide
  (`providers.tsx`). While a session ran, the page kept the numbers from when it was opened.
- **The chart counted dollars only.** On 2026-12-14 the app made 148 model calls and used 1.6M tokens, all on the
  free open models (open_only sessions), at $0.00. The "Spend per day by tier" chart had no bar for the day, and
  nothing else on the page showed today on its own.

## Decision
1. **Refresh.** While the chosen period includes today, the Usage page fetches `/usage` every 10 s
   (`LIVE_USAGE_MS`) and when the window regains focus. A hidden tab does not poll (React Query's default). The
   session cost popover is unchanged.
2. **Live line.** Under the filters: a "Live" dot (it pulses while fetching), today's model calls, tokens and spend
   (UTC day, from `by_day`), and the time of the last update. It shows only when the period includes today.
3. **Tokens and calls per day.** `by_day` rows also carry `{frontier,open,small}_tokens`, `tokens`,
   `{frontier,open,small}_calls` and `calls`. Tokens are counted as for the KPI tile: prompt (uncached, cache read,
   cache write), output and reasoning. The chart gets a Spend | Tokens | Calls switch, in the same segmented style as
   the period filter, and its legend, tooltip, axis and table twin follow it. Spend stays the default.

## Consequences
- One `/usage` query every 10 s per open Usage tab. The query is a handful of SQL aggregates over 30 days of
  `llm_calls` (about 1,000 rows today).
- Free open-model work is now visible as tokens and calls, both for today (live line) and per day (chart).

## Tests
- Integration `tests/integration/test_m8_api.py`: today's tokens and calls per tier, and the per-day sums match the
  KPIs.
- Browser `tests/e2e/cost-models.spec.ts`: the live line and the Tokens view (demo stack; not run here, because the
  owner's stack runs live).
- Checked by hand on the local app (read-only Playwright): the line reads "Today: 148 model calls · 1.6M tokens ·
  $0.00", `/usage` refetched within 12 s, and the Tokens and Calls tables match the database. Screenshots
  `docs/screenshots/usage-*` at 1440x900 and 390x844, light and dark.
