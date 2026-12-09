/** Groups items by the key that `keyFn` returns, keeping the input order inside each group. */
export function groupBy<T, K extends PropertyKey>(
  items: Iterable<T>,
  keyFn: (item: T) => K,
): Record<K, T[]> {
  const groups = {} as Record<K, T[]>;
  for (const item of items) {
    const key = keyFn(item);
    (groups[key] ??= []).push(item);
  }
  return groups;
}
