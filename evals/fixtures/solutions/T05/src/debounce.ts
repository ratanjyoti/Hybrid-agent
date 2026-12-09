export interface DebounceOptions {
  /** Call `fn` at the start of a burst. Default false. */
  leading?: boolean;
  /** Call `fn` with the latest arguments `waitMs` after the last call of a burst. Default true. */
  trailing?: boolean;
}

export interface Debounced<A extends unknown[]> {
  (...args: A): void;
  /** Drops a pending trailing call and starts over: the next call begins a new burst. */
  cancel(): void;
}

/**
 * Returns a debounced version of `fn`. Every call restarts the `waitMs` timer; a burst ends when the timer fires.
 * With both `leading` and `trailing`, a burst of a single call runs `fn` only once.
 */
export function debounce<A extends unknown[]>(
  fn: (...args: A) => unknown,
  waitMs: number,
  options: DebounceOptions = {},
): Debounced<A> {
  const leading = options.leading ?? false;
  const trailing = options.trailing ?? true;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let pendingArgs: A | undefined;

  const onTimeout = (): void => {
    timer = undefined;
    const args = pendingArgs;
    pendingArgs = undefined;
    if (trailing && args !== undefined) fn(...args);
  };

  const debounced = (...args: A): void => {
    const startOfBurst = timer === undefined;
    if (timer !== undefined) clearTimeout(timer);
    if (startOfBurst && leading) {
      fn(...args);
    } else {
      pendingArgs = args;
    }
    timer = setTimeout(onTimeout, waitMs);
  };

  const cancel = (): void => {
    if (timer !== undefined) clearTimeout(timer);
    timer = undefined;
    pendingArgs = undefined;
  };

  return Object.assign(debounced, { cancel });
}
