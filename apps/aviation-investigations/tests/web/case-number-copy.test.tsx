import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { caseQuery } from '../../web/src/api';
import { stubClipboard } from './helpers';
import { renderApp, setupMockApi } from './render-app';

/**
 * The "Copy" button beside the case number in the footer of a case whose report link is a search
 * page (issue #30). Every mock case links to a search page. It copies through `useCopyText`, as
 * "Copy reference" does, and announces each outcome in its own status line.
 */

setupMockApi();

const NTSB_NO = 'DFW08TA066';
const OTHER_NTSB_NO = 'ANC15LA005';
const COPIED = 'Case number copied.';
const FAILED = 'Copy did not work. Select the case number and copy it.';

afterEach(() => {
  vi.useRealTimers();
  stubClipboard(null);
});

/** Opens the case page and returns the case number's copy button and its status line, with the app's router and query cache. */
async function openCaseNumber() {
  const { router, client } = renderApp(`/cases/${NTSB_NO}`);
  await screen.findByRole('button', { name: 'Copy reference' }, { timeout: 5000 });
  const footer = screen.getByText(NTSB_NO, { selector: 'footer span' }).closest('footer') as HTMLElement;
  const button = within(footer).getByRole('button', { name: 'Copy case number' });
  const status = within(footer).getByRole('status');
  return { button, status, footer, router, client };
}

describe('Copy case number in the case footer', () => {
  it('copies the case number and announces it in a status line that does not print', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    stubClipboard(writeText);
    const { button, status } = await openCaseNumber();
    expect(status.textContent).toBe('');
    fireEvent.click(button);
    await waitFor(() => expect(status.textContent).toBe(COPIED));
    expect(writeText).toHaveBeenCalledExactlyOnceWith(NTSB_NO);
    expect(status.closest('[data-print="hide"]')).not.toBeNull();
  });

  it('announces a refused write and keeps the number selectable as a whole', async () => {
    stubClipboard(vi.fn().mockRejectedValue(new Error('refused')));
    const { button, status, footer } = await openCaseNumber();
    fireEvent.click(button);
    await waitFor(() => expect(status.textContent).toBe(FAILED));
    const number = within(footer).getByText(NTSB_NO);
    expect(number.className).toContain('select-all');
  });

  it('announces the failure in a browser without navigator.clipboard', async () => {
    stubClipboard(null);
    expect('clipboard' in navigator).toBe(false);
    const { button, status } = await openCaseNumber();
    fireEvent.click(button);
    await waitFor(() => expect(status.textContent).toBe(FAILED));
  });

  it('keeps a newer copy announced when an earlier copy would have reset it', async () => {
    stubClipboard(vi.fn().mockResolvedValue(undefined));
    const { button, status } = await openCaseNumber();
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });

    await act(async () => fireEvent.click(button));
    expect(status.textContent).toBe(COPIED);
    await act(async () => vi.advanceTimersByTime(2000));
    await act(async () => fireEvent.click(button));
    await act(async () => vi.advanceTimersByTime(2000));
    expect(status.textContent).toBe(COPIED);
    await act(async () => vi.advanceTimersByTime(500));
    expect(status.textContent).toBe('');
  });

  it('starts a cached next case with an empty status line, even when the earlier write settles after the switch', async () => {
    let settle: () => void = () => {};
    stubClipboard(vi.fn().mockRejectedValueOnce(new Error('refused')).mockReturnValueOnce(new Promise<void>((resolve) => (settle = resolve))));
    const { button, status, router, client } = await openCaseNumber();
    fireEvent.click(button);
    await waitFor(() => expect(status.textContent).toBe(FAILED));
    // A cached case replaces the shown one without unmounting the page, as going back to a visited case does.
    await client.prefetchQuery(caseQuery(OTHER_NTSB_NO));
    fireEvent.click(button);
    await act(() => router.navigate(`/cases/${OTHER_NTSB_NO}`));
    const footer = (await screen.findByText(OTHER_NTSB_NO, { selector: 'footer span' })).closest('footer') as HTMLElement;
    const next = within(footer).getByRole('status');
    expect(next.textContent).toBe('');
    await act(async () => settle());
    expect(next.textContent).toBe('');
  });
});
