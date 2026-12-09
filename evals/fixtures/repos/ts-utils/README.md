# ts-utils

Small, dependency-free TypeScript helpers.

| Export | What it does |
| --- | --- |
| `chunk(items, size)` | splits an array into chunks of `size` |
| `deepMerge(target, source)` | merges `source` into a copy of `target`, nested plain objects recursively |
| `isPlainObject(value)` | true for `{}` and `Object.create(null)` objects |
| `groupBy(items, keyFn)` | groups items by key |
| `pick(obj, keys)`, `omit(obj, keys)` | copies with only / without some keys |
| `slugify(text, separator?)` | URL-friendly slug |

Each helper lives in its own module under `src/` and is re-exported from `src/index.ts`.

## Development

```
npm install
npx vitest run       # tests in tests/
npx tsc --noEmit     # strict type check of src/ and tests/
```
