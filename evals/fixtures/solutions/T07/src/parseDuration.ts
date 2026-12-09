const UNIT_MS = {
  d: 86_400_000,
  h: 3_600_000,
  m: 60_000,
  s: 1_000,
  ms: 1,
} as const;

// Each unit at most once, in descending order. "ms" is tried after "m" fails to be followed by digits.
const PATTERN = /^(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?(?:(\d+)ms)?$/;

/**
 * Parses a duration such as "1h30m" or "1500ms" into milliseconds.
 * Units: d, h, m, s, ms (lowercase, no spaces, each at most once, largest first).
 * @throws RangeError for anything else.
 */
export function parseDuration(input: string): number {
  const match = PATTERN.exec(input);
  if (input === "" || match === null) {
    throw new RangeError(`invalid duration: "${input}"`);
  }
  const [, d, h, m, s, ms] = match;
  const parts: [string | undefined, number][] = [
    [d, UNIT_MS.d],
    [h, UNIT_MS.h],
    [m, UNIT_MS.m],
    [s, UNIT_MS.s],
    [ms, UNIT_MS.ms],
  ];
  let total = 0;
  for (const [digits, factor] of parts) {
    if (digits !== undefined) total += Number(digits) * factor;
  }
  if (!Number.isSafeInteger(total)) {
    throw new RangeError(`duration out of range: "${input}"`);
  }
  return total;
}
