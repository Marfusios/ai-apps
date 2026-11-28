import { useCallback, useEffect, useRef, useState } from 'react';

/** How long a successful copy is announced before the outcome returns to idle, as Compare's "Copy link" does. */
export const COPIED_FOR_MS = 2500;

/** The outcome of the latest copy: a failed one keeps the text, so the reader can copy it by hand. */
export type CopyOutcome = { state: 'idle' } | { state: 'copied' } | { state: 'failed'; text: string };

const IDLE: CopyOutcome = { state: 'idle' };

/**
 * Writes a string to the clipboard and holds the outcome of the latest call. `copied` returns to
 * `idle` after `COPIED_FOR_MS`; `failed` (a refused write, or no `navigator.clipboard`) stays until
 * the next copy. A newer call replaces an earlier one: its reset timer is cancelled and its late
 * result is ignored.
 */
export function useCopyText(): { outcome: CopyOutcome; copy: (text: string) => Promise<void> } {
  const [outcome, setOutcome] = useState<CopyOutcome>(IDLE);
  const latest = useRef(0);
  const reset = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  useEffect(() => () => clearTimeout(reset.current), []);

  const copy = useCallback(async (text: string): Promise<void> => {
    const call = ++latest.current;
    clearTimeout(reset.current);
    let written: boolean;
    try {
      if (!navigator.clipboard) throw new Error('This browser offers no clipboard.');
      await navigator.clipboard.writeText(text);
      written = true;
    } catch {
      written = false;
    }
    if (call !== latest.current) return;
    if (!written) {
      setOutcome({ state: 'failed', text });
      return;
    }
    setOutcome({ state: 'copied' });
    reset.current = setTimeout(() => setOutcome(IDLE), COPIED_FOR_MS);
  }, []);

  return { outcome, copy };
}
