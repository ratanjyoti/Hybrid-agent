# ADR 0046: A smaller composer

- Status: accepted
- Date: 2026-12-15
- Changes: plan section 7.5 (composer: "auto-growing textarea, 1 to 12 lines"; send button size) and the control
  heights in plan section 7 ("40 composer actions and touch"). No API change.

## Context
The owner asked for the prompt box to be made small. Measured in the running app (Playwright, home and session pages,
light and dark), before this change:

| Viewport | Empty textarea | Empty box | Long prompt: textarea | Long prompt: box |
|---|---|---|---|---|
| 1440x900 | 40 px | 102 px | 304 px | 366 px |
| 390x844 | 64 px | 126 px | 304 px | 366 px |

On a phone, a long prompt covered about 45% of the screen and hid the transcript. On phones the empty box was two lines
tall (`min-h-16`), with blank space under the placeholder.

## Decision
1. **It grows to 6 lines, not 12, then scrolls.** The textarea is capped at 156 px (6 x 24 px lines + 12 px padding).
2. **One line when empty, on every screen.** The phone-only two-line minimum is gone (`min-h-9`, 36 px).
3. **Tighter padding.** The box padding goes from 8 to 6 px and the textarea's vertical padding from 8 to 6 px.
4. **Send and Stop are 36 px on desktop** (the "36 px circle" plan 7.5 first named) and stay 40 px on phones for
   touch. Mode and policy selects keep their 32 px height. The text keeps its reading size (15/24 px).

After, measured the same way:

| Viewport | Empty textarea | Empty box | Long prompt: textarea | Long prompt: box |
|---|---|---|---|---|
| 1440x900 | 36 px | 90 px | 156 px | 210 px |
| 390x844 | 36 px | 94 px | 156 px | 214 px |

Screenshots: `docs/screenshots/composer-*.png` (home and session, empty and with a 20-line prompt, both sizes and
themes).

## Consequences
- The transcript keeps more of the screen; a long prompt on a phone takes about a quarter of the screen, not half.
- A prompt longer than 6 lines scrolls inside the box, so the user sees less of it at once.
