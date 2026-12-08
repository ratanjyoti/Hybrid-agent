/** Small fuzzy matcher for the @ file picker: subsequence match, scored by contiguity and basename hits. Pure. */
export function fuzzyScore(query: string, target: string): number {
  if (!query) return 1;
  const q = query.toLowerCase();
  const t = target.toLowerCase();
  let score = 0;
  let ti = 0;
  let streak = 0;
  for (const ch of q) {
    const at = t.indexOf(ch, ti);
    if (at < 0) return 0;
    streak = at === ti ? streak + 1 : 1;
    score += streak * 2 + (at === 0 || "/._-".includes(t[at - 1]) ? 3 : 0);
    ti = at + 1;
  }
  const base = t.slice(t.lastIndexOf("/") + 1);
  if (base.includes(q)) score += 20;
  if (t.includes(q)) score += 10;
  return score - target.length * 0.05;
}

export function fuzzyFilter(query: string, items: string[], limit = 50): string[] {
  return items
    .map((item) => ({ item, s: fuzzyScore(query, item) }))
    .filter((x) => x.s > 0)
    .sort((a, b) => b.s - a.s)
    .slice(0, limit)
    .map((x) => x.item);
}

/** `@path` mentions in a message that name known files. */
export function extractMentions(text: string, files: Set<string>): string[] {
  const out: string[] = [];
  for (const m of text.matchAll(/(?:^|\s)@([^\s@]+)/g)) {
    const path = m[1].replace(/[.,;:!?)]+$/, "");
    if (files.has(path) && !out.includes(path)) out.push(path);
  }
  return out;
}
