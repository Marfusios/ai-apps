import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { CopyReference } from '../../web/src/features/case/CopyReference';
import { caseReference } from '../../web/src/features/case/reference';
import { mockCorpus } from '../../web/src/mocks/handlers';
import { renderApp, setupMockApi } from './render-app';

/**
 * "Copy reference" on the case page (epic #14, docs/epics/14-copy-a-case-reference-for-lesson/DESIGN.md).
 * The clipboard is a `vi.fn` set with `Object.defineProperty`, as tests/web/admin-imports.test.tsx
 * does; MSW answers every request.
 */

setupMockApi();

const COPIED = 'Reference copied.';
const FAILED = 'Copy did not work. Select the reference below and copy it.';

function stubClipboard(writeText: ReturnType<typeof vi.fn> | null) {
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: writeText ? { writeText } : undefined,
  });
}

afterEach(() => {
  vi.useRealTimers();
  stubClipboard(null);
});

function expectedReference(ntsbNo: string): string {
  const detail = mockCorpus.cases[ntsbNo];
  if (!detail) throw new Error(`fixture case ${ntsbNo} is missing from the mock corpus`);
  return caseReference(detail, window.location.origin);
}

async function openCase(path = '/cases/DFW08TA066') {
  renderApp(path);
  return screen.findByRole('button', { name: 'Copy reference' }, { timeout: 5000 });
}

describe('Copy reference on the case page', () => {
  it('sits after "Print for class" in the actions row, inside an element that does not print', async () => {
    const button = await openCase();
    const row = screen.getByRole('button', { name: 'Print for class' }).parentElement as HTMLElement;
    const buttons = within(row).getAllByRole('button').map((b) => b.textContent);
    expect(buttons.indexOf('Copy reference')).toBe(buttons.indexOf('Print for class') + 1);
    expect(button.className).toContain('border-blue');
    expect(button.className).toContain('text-meta');
    expect(button.closest('[data-print="hide"]')).not.toBeNull();
  });

  it('copies the exact reference of the case at the page origin and announces it', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    stubClipboard(writeText);
    fireEvent.click(await openCase());
    const status = await screen.findByRole('status');
    await waitFor(() => expect(status.textContent).toBe(COPIED));
    expect(writeText).toHaveBeenCalledTimes(1);
    expect(writeText).toHaveBeenCalledWith(expectedReference('DFW08TA066'));
    expect(expectedReference('DFW08TA066')).toContain(`${window.location.origin}/cases/DFW08TA066\n`);
    expect(status.closest('[data-print="hide"]')).not.toBeNull();
  });

  it('copies the bare case link from a page opened from a brief or with a hash', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    stubClipboard(writeText);
    for (const path of ['/cases/DFW08TA066?brief=00000000-0000-4000-8000-000000000000&step=2', '/cases/DFW08TA066#probable-cause']) {
      const view = renderApp(path);
      fireEvent.click(await screen.findByRole('button', { name: 'Copy reference' }, { timeout: 5000 }));
      await waitFor(() => expect(writeText).toHaveBeenCalled());
      const text = writeText.mock.calls[0]?.[0] as string;
      expect(text).toBe(expectedReference('DFW08TA066'));
      expect(text).not.toMatch(/brief=|#probable-cause/);
      view.unmount();
      writeText.mockClear();
    }
  });

  it('returns the success message to idle after 2.5 seconds, and a newer copy cancels the earlier reset', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    stubClipboard(writeText);
    const button = await openCase();
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    const status = screen.getByRole('status');

    await act(async () => fireEvent.click(button));
    expect(status.textContent).toBe(COPIED);
    await act(async () => vi.advanceTimersByTime(2499));
    expect(status.textContent).toBe(COPIED);
    await act(async () => vi.advanceTimersByTime(1));
    expect(status.textContent).toBe('');

    await act(async () => fireEvent.click(button));
    expect(status.textContent).toBe(COPIED);
    await act(async () => vi.advanceTimersByTime(2000));
    writeText.mockRejectedValueOnce(new Error('denied'));
    await act(async () => fireEvent.click(button));
    expect(status.textContent).toBe(FAILED);
    await act(async () => vi.advanceTimersByTime(5000));
    expect(status.textContent).toBe(FAILED);
  });

  it('on a refused write shows the whole reference in a selectable, read-only text box until the next copy', async () => {
    const writeText = vi.fn().mockRejectedValue(new Error('denied'));
    stubClipboard(writeText);
    const button = await openCase();
    fireEvent.click(button);
    const status = screen.getByRole('status');
    await waitFor(() => expect(status.textContent).toBe(FAILED));
    const box = screen.getByRole('textbox', { name: 'Reference text' }) as HTMLTextAreaElement;
    const reference = expectedReference('DFW08TA066');
    expect(box.value).toBe(reference);
    expect(box.readOnly).toBe(true);
    expect(box.rows).toBe(reference.split('\n').length);
    expect(box.closest('[data-print="hide"]')).not.toBeNull();
    act(() => box.focus());
    expect([box.selectionStart, box.selectionEnd]).toEqual([0, reference.length]);

    writeText.mockResolvedValueOnce(undefined);
    fireEvent.click(button);
    await waitFor(() => expect(status.textContent).toBe(COPIED));
    expect(screen.queryByRole('textbox', { name: 'Reference text' })).toBeNull();
    expect(writeText).toHaveBeenCalledTimes(2);
  });

  it('fails the same way in a browser without navigator.clipboard', async () => {
    stubClipboard(null);
    fireEvent.click(await openCase());
    await waitFor(() => expect(screen.getByRole('status').textContent).toBe(FAILED));
    expect((screen.getByRole('textbox', { name: 'Reference text' }) as HTMLTextAreaElement).value).toBe(expectedReference('DFW08TA066'));
  });

  it('shows the outcome of the last click when the writes settle out of order', async () => {
    let refuseFirst: (reason: Error) => void = () => {};
    const writeText = vi
      .fn()
      .mockImplementationOnce(() => new Promise<void>((_, reject) => (refuseFirst = reject)))
      .mockResolvedValueOnce(undefined);
    stubClipboard(writeText);
    const button = await openCase();
    fireEvent.click(button);
    fireEvent.click(button);
    const status = screen.getByRole('status');
    await waitFor(() => expect(status.textContent).toBe(COPIED));
    await act(async () => refuseFirst(new Error('late')));
    expect(status.textContent).toBe(COPIED);
    expect(writeText).toHaveBeenCalledTimes(2);
  });
});

describe('CopyReference', () => {
  it('writes nothing and shows the reason when the reference is not ready', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    stubClipboard(writeText);
    render(
      <CopyReference
        label="Copy references"
        copiedMessage="References copied."
        failedMessage="Copy did not work."
        reference={() => ({ notReady: 'Not copied: 1 case has not loaded yet.' })}
      />,
    );
    await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Copy references' })));
    expect(screen.getByRole('status').textContent).toBe('Not copied: 1 case has not loaded yet.');
    expect(writeText).not.toHaveBeenCalled();
  });
});
