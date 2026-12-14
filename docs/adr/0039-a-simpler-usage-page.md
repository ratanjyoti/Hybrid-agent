# ADR 0039: A simpler Usage page that shows today's work first

- Status: accepted
- Date: 2026-12-14
- Changes: plan section 7.4 (Usage: KPI tiles, chart, tables), ADR 0036 (live line, chart default). No API change.

## Context
The owner asked why the Usage page "is not updating", and asked for its layout and information to be simple and easy
to understand, with the data left as it is.

- **The page was updating.** In a browser on the local app and on Vercel, `/usage` was fetched every 10 s and today's
  calls went up while we watched (258 -> 259). The figures matched the database.
- **It looked stuck.** The first tile was Spend, $0.15 for 30 days. Today's work ran on free NVIDIA NIM endpoints
  (price 0 in `models.yaml`, so $0 is the real cost), so Spend did not move. The chart opened on spend per day, so
  today had no bar. Today's calls and tokens were only in a small line of text.
- **It was crowded.** Eight tiles came before the chart, most of them router-tuning figures (escalation rate,
  cache-hit rate, waste on replaced attempts, answers from cache).

## Decision
1. **Four main tiles, in plain words:** Model calls, Tokens, Spend, Tasks passed. While the period includes today,
   each of the first three shows today's part ("255 today", "2.0M today", "$0.00 today"). When today's calls all ran
   on free models, Spend says "(free models)", so a $0 day reads as free, not as broken.
2. **"More figures"**, collapsed by default, holds the other seven tiles: cost per resolved task, estimated saving,
   escalation rate, cache-hit rate, tokens per resolved task, waste on replaced attempts, answers from cache. Nothing
   is removed, and each tile keeps its (i).
3. **The live line becomes a badge:** "Live · updated 12:06:14 AM" at the end of the filter row. Today's numbers moved
   to the tiles. It is not `aria-live`: the time changes every 10 s, and that is not a status change (plan 7.9).
4. **The chart opens on Tokens** (Tokens | Calls | Spend), titled "Tokens per day", so work shows whatever it cost.
   The y-axis steps by round numbers (1, 2 or 5 x 10^n), and every tick has the same decimals: "$0.00 $0.05 $0.10
   $0.15", "0 1M 2M 3M 4M". Before, ticks were "$0.14 $0.10 $0.070 $0.035", 0.105 read "$0.10", and 2.55M read
   "2.5M" (QA pages-config-13).
5. **By model** has one Tokens column (input + cached + output, the same count as the Tokens tile) in place of Input,
   Cached and Output, and is sorted by tokens. The API still returns the split.
6. **Phones:** the grid holding the two tables is `grid-cols-1` (`minmax(0, 1fr)`). Without it the column grew to the
   session table's 520 px minimum, and the page scrolled sideways by about 220 px at 390 px (QA pages-config-02,
   ux-a11y-03). The model table now fits a phone, and the session table scrolls in its own box.

## Consequences
- The first screen answers "how much work today, and what did it cost" without reading a footnote.
- Router-tuning figures are one click away. A user who wants them opens "More figures" again after a reload.
- Not changed: deleting a session or project still deletes its `llm_calls` (plan 4.4 cascade), so totals can go
  down. ADR 0042 changes that.

## Tests
- Unit `tests/unit/usage-axis.test.ts`: spend, token and call ticks, and an empty period.
- Browser `tests/e2e/cost-models.spec.ts` "usage page": 4 tiles with "today", the Live badge, 11 tiles after "More
  figures", the Tokens chart by default, and the Spend table (demo stack; not run here, because the owner's stack runs
  live).
- Checked by hand on the local app (read-only Playwright): the page refetched every 10 s and today's calls went up
  between reads; no page or console errors; no sideways scroll at 390 px. Screenshots `docs/screenshots/usage-*` at
  1440x900 and 390x844, light and dark, plus "More figures" open and the Spend chart.
