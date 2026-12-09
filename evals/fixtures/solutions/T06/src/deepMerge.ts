export type PlainObject = Record<string, unknown>;

/** True for `{}` literals and `Object.create(null)` objects; false for arrays, dates, class instances. */
export function isPlainObject(value: unknown): value is PlainObject {
  if (value === null || typeof value !== "object") return false;
  const proto: unknown = Object.getPrototypeOf(value);
  return proto === Object.prototype || proto === null;
}

/**
 * Merges `source` into a copy of `target`. Nested plain objects are merged recursively; other values from
 * `source` (including arrays, which replace rather than concatenate) overwrite the ones in `target`.
 * Neither input is mutated.
 */
export function deepMerge<T extends object, S extends object>(target: T, source: S): T & S {
  const result: PlainObject = { ...(target as PlainObject) };
  for (const [key, value] of Object.entries(source)) {
    if (key === "__proto__" || key === "constructor" || key === "prototype") continue;
    const existing = result[key];
    if (Array.isArray(value)) {
      // Arrays are values, not containers to merge: the source array replaces the target one (copied).
      result[key] = [...(value as unknown[])];
    } else if (isPlainObject(existing) && isPlainObject(value)) {
      result[key] = deepMerge(existing, value);
    } else {
      result[key] = value;
    }
  }
  return result as T & S;
}
