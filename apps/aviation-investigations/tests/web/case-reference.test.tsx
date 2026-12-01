import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { delay, http, HttpResponse } from 'msw';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { CopyReference } from '../../web/src/features/case/CopyReference';
import { caseReference, caseReferences } from '../../web/src/features/case/reference';
import { mockCorpus } from '../../web/src/mocks/handlers';
import { stubClipboard } from './helpers';
import { renderApp, setupMockApi } from './render-app';

/**
 * "Copy reference" on the case page and "Copy references" on Compare (epic #14, docs/epics/14-copy-a-case-reference-for-lesson/DESIGN.md).
 * The clipboard is a `vi.fn` set by `stubClipboard`; MSW answers every request.
 */

const server = setupMockApi();

const COPIED = 'Reference copied.';
const FAILED = 'Copy did not work. Select the reference below and copy it.';

afterEach(() => {
  vi.useRealTimers();
  stubClipboard(null);
});

function fixtureCase(ntsbNo: string) {
  const detail = mockCorpus.cases[ntsbNo];
  if (!detail) throw new Error(`fixture case ${ntsbNo} is missing from the mock corpus`);
  return detail;
}

function expectedReference(ntsbNo: string): string {
  return caseReference(fixtureCase(ntsbNo), window.location.origin);
}

async function openCase(path = '/cases/DFW08TA066') {
  renderApp(path);
  return screen.findByRole('button', { name: 'Copy reference' }, { timeout: 5000 });
}

/** The status line of "Copy reference", apart from the case number's in the footer. */
function referenceStatus(): HTMLElement {
  const button = screen.getByRole('button', { name: 'Copy reference' });
  return within(button.parentElement as HTMLElement).getByRole('status');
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
    const status = referenceStatus();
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
    const status = referenceStatus();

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
    const status = referenceStatus();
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
    await waitFor(() => expect(referenceStatus().textContent).toBe(FAILED));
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
    const status = referenceStatus();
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

const COMPARE_COPIED = 'References copied.';
const COMPARE_FAILED = 'Copy did not work. Select the references below and copy them.';
/** A valid NTSB number that the mock corpus does not hold, so the mock API answers 404. */
const UNKNOWN_CASE = 'XXX99XX999';

function expectedReferences(...ntsbNos: string[]): string {
  return caseReferences(ntsbNos.map(fixtureCase), window.location.origin);
}

/** The case API never answers for these cases, so their strips stay loading. */
function neverLoad(...ntsbNos: string[]) {
  server.use(...ntsbNos.map((n) => http.get(`*/api/cases/${n}`, () => delay('infinite'))));
}

/** The case API answers 500 for these cases, so their strips show "This case didn’t load.". */
function failToLoad(...ntsbNos: string[]) {
  server.use(...ntsbNos.map((n) => http.get(`*/api/cases/${n}`, () => HttpResponse.json({ error: 'internal', message: 'Broken.' }, { status: 500 }))));
}

/** Waits until the strip of each case shows its loaded record (a pending strip is not kept in print). */
async function stripsLoaded(...ntsbNos: string[]) {
  for (const n of ntsbNos) {
    await waitFor(() => expect(screen.getByRole('article', { name: new RegExp(`^${n},`) }).getAttribute('data-print')).toBe('keep'));
  }
}

/** Waits for the strips of failed cases; a server error is retried once, about a second later. */
async function stripsFailed(count: number) {
  await waitFor(() => expect(screen.getAllByText(/This case didn’t load\./)).toHaveLength(count), { timeout: 3000 });
}

async function openCompare(path: string) {
  renderApp(path);
  const button = await screen.findByRole('button', { name: 'Copy references' }, { timeout: 5000 });
  const status = within(button.parentElement as HTMLElement).getByRole('status');
  return { button, status };
}

describe('Copy references on Compare', () => {
  it('sits after "Copy link" in the tools, inside an element that does not print', async () => {
    const { button, status } = await openCompare('/compare?cases=SEA08LA057,DFW08TA066');
    const tools = screen.getByRole('button', { name: 'Copy link' }).closest('[data-print="hide"]') as HTMLElement;
    const buttons = within(tools).getAllByRole('button').map((b) => b.textContent);
    expect(buttons.indexOf('Copy references')).toBe(buttons.indexOf('Copy link') + 1);
    expect(button.closest('[data-print="hide"]')).not.toBeNull();
    expect(status.closest('[data-print="hide"]')).not.toBeNull();
  });

  it('copies the references of the compared cases in the tray order at the page origin and announces it', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    stubClipboard(writeText);
    const { button, status } = await openCompare('/compare?cases=SEA08LA057,DFW08TA066');
    await stripsLoaded('SEA08LA057', 'DFW08TA066');
    fireEvent.click(button);
    await waitFor(() => expect(status.textContent).toBe(COMPARE_COPIED));
    expect(writeText).toHaveBeenCalledTimes(1);
    const text = writeText.mock.calls[0]?.[0] as string;
    expect(text).toBe(`${expectedReference('SEA08LA057')}\n\n${expectedReference('DFW08TA066')}`);
    expect(text).toContain(`${window.location.origin}/cases/SEA08LA057\n`);
  });

  it('keeps the tray order from the URL after the strips are sorted by date', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    stubClipboard(writeText);
    const { button, status } = await openCompare('/compare?cases=DFW08TA066,SEA08LA057');
    await stripsLoaded('DFW08TA066', 'SEA08LA057');
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'date' } });
    const strips = screen.getAllByRole('article').map((a) => a.getAttribute('aria-label')?.split(',')[0]);
    expect(strips.indexOf('SEA08LA057')).toBeLessThan(strips.indexOf('DFW08TA066'));
    fireEvent.click(button);
    await waitFor(() => expect(status.textContent).toBe(COMPARE_COPIED));
    expect(writeText).toHaveBeenCalledWith(expectedReferences('DFW08TA066', 'SEA08LA057'));
  });

  it('on a refused write announces the failure and shows all the references to copy by hand', async () => {
    stubClipboard(vi.fn().mockRejectedValue(new Error('denied')));
    const { button, status } = await openCompare('/compare?cases=SEA08LA057,DFW08TA066');
    await stripsLoaded('SEA08LA057', 'DFW08TA066');
    fireEvent.click(button);
    await waitFor(() => expect(status.textContent).toBe(COMPARE_FAILED));
    const box = screen.getByRole('textbox', { name: 'Reference text' }) as HTMLTextAreaElement;
    expect(box.value).toBe(expectedReferences('SEA08LA057', 'DFW08TA066'));
  });

  it('writes nothing while a compared case has not loaded, then copies all once it has', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    stubClipboard(writeText);
    let answer: () => void = () => {};
    const answered = new Promise<void>((resolve) => (answer = resolve));
    server.use(
      http.get('*/api/cases/DFW08TA066', async () => {
        await answered;
        return HttpResponse.json(fixtureCase('DFW08TA066'));
      }),
    );
    const { button, status } = await openCompare('/compare?cases=SEA08LA057,DFW08TA066');
    await stripsLoaded('SEA08LA057');
    await act(async () => fireEvent.click(button));
    expect(status.textContent).toBe('Not copied: 1 case has not loaded yet.');
    expect(writeText).not.toHaveBeenCalled();

    answer();
    await stripsLoaded('DFW08TA066');
    fireEvent.click(button);
    await waitFor(() => expect(status.textContent).toBe(COMPARE_COPIED));
    expect(writeText).toHaveBeenCalledWith(expectedReferences('SEA08LA057', 'DFW08TA066'));
  });

  it('counts every case still loading, with the noun from plural', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    stubClipboard(writeText);
    neverLoad('SEA08LA057', 'DFW08TA066');
    const { button, status } = await openCompare('/compare?cases=SEA08LA057,DFW08TA066');
    await act(async () => fireEvent.click(button));
    expect(status.textContent).toBe('Not copied: 2 cases have not loaded yet.');
    expect(writeText).not.toHaveBeenCalled();
  });

  it('names the cases that cannot be found first, counting only those', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    stubClipboard(writeText);
    neverLoad('SEA08LA057', 'DFW08TA066');
    const { button, status } = await openCompare(`/compare?cases=${UNKNOWN_CASE},SEA08LA057,DFW08TA066`);
    await screen.findByText('No investigation has that number.');
    await act(async () => fireEvent.click(button));
    expect(status.textContent).toBe('Not copied: 1 case cannot be found. Remove them from compare, then copy again.');
    expect(writeText).not.toHaveBeenCalled();
  });

  it('names cases that cannot be found before cases that did not load', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    stubClipboard(writeText);
    failToLoad('SEA08LA057', 'DFW08TA066');
    const { button, status } = await openCompare(`/compare?cases=SEA08LA057,${UNKNOWN_CASE},DFW08TA066`);
    await screen.findByText('No investigation has that number.');
    await stripsFailed(2);
    await act(async () => fireEvent.click(button));
    expect(status.textContent).toBe('Not copied: 1 case cannot be found. Remove them from compare, then copy again.');
    expect(writeText).not.toHaveBeenCalled();
  });

  it('names cases that did not load before cases still loading, counting only those', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    stubClipboard(writeText);
    failToLoad('SEA08LA057', 'DFW08TA066');
    neverLoad('MIA08LA156');
    const { button, status } = await openCompare('/compare?cases=SEA08LA057,MIA08LA156,DFW08TA066');
    await stripsFailed(2);
    await act(async () => fireEvent.click(button));
    expect(status.textContent).toBe('Not copied: 2 cases did not load. Try again on the strip, then copy again.');
    expect(writeText).not.toHaveBeenCalled();
  });
});
