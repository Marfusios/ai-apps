import { describe, expect, it } from 'vitest';
import { CaseDetailSchema, type CaseDetail } from '../../shared/contracts/cases.js';
import { placeName, placeShort } from '../../web/src/features/case/display.js';
import { caseReference, caseReferences } from '../../web/src/features/case/reference.js';
import cases from '../../web/mock/cases.json' with { type: 'json' };

/**
 * Case references (epic #14, docs/epics/14-copy-a-case-reference-for-lesson/DESIGN.md). Inputs are
 * fixture cases of web/mock/cases.json with fields replaced, parsed with CaseDetailSchema so they
 * stay valid cases; the generated fixtures are not edited.
 */

const ORIGIN = 'https://aircase.example';
const FIXTURES = cases as unknown as Record<string, unknown>;

function fixtureCase(ntsbNo: string, replace: (raw: Record<string, unknown>) => Record<string, unknown> = (raw) => raw): CaseDetail {
  const raw = structuredClone(FIXTURES[ntsbNo]) as Record<string, unknown> | undefined;
  if (!raw) throw new Error(`fixture case ${ntsbNo} is missing from web/mock/cases.json`);
  return CaseDetailSchema.parse(replace(raw));
}

const REPORT_URL = 'https://data.ntsb.gov/carol-repgen/api/Aviation/ReportMain/GenerateNewestReport/67432/pdf';
const withReport = (raw: Record<string, unknown>) => ({
  ...raw,
  report: { kind: 'report', url: REPORT_URL, label: 'NTSB final report', capturedOn: '2026-10-03' },
});

const lines = (text: string) => text.split('\n');
const lineOf = (text: string, label: string) => lines(text).find((l) => l.startsWith(`${label}: `));

describe('placeName', () => {
  it('names the place as placeShort shows it', () => {
    expect(placeName('Valentine', { code: 'TX', label: 'Texas' }, 'USA')).toBe('Valentine, TX');
    expect(placeName('NEWNAN', { code: 'GA', label: 'Georgia' }, 'USA')).toBe('Newnan, GA');
    expect(placeName(null, { code: null, label: 'Not reported' }, 'PE')).toBe('PE');
    expect(placeName('Pucallpa', { code: null, label: 'Not reported' }, 'PE')).toBe('Pucallpa, PE');
  });

  it('is null when no place is recorded, where placeShort says so', () => {
    const none = { code: null, label: 'Not reported' };
    expect(placeName(null, none, null)).toBeNull();
    expect(placeName('  ', none, 'USA')).toBeNull();
    expect(placeShort(null, none, null)).toBe('Place not recorded');
  });
});

describe('caseReference', () => {
  it('gives the design’s seven lines for DFW08TA066 with the search fallback', () => {
    expect(caseReference(fixtureCase('DFW08TA066'), ORIGIN)).toBe(
      [
        'NTSB number: DFW08TA066',
        'Date: 8 Feb 2008',
        'Location: Valentine, TX',
        'Aircraft: Hughes OH-6',
        'NTSB report: Direct report link unavailable. Search NTSB aviation investigations (a search page, not the report): https://my.ntsb.gov/aviation',
        'AirCase: https://aircase.example/cases/DFW08TA066',
        'NTSB data snapshot: 16 Oct 2026',
      ].join('\n'),
    );
  });

  it('links the report itself when one is resolved', () => {
    const text = caseReference(fixtureCase('DFW08TA066', withReport), ORIGIN);
    expect(lines(text)[4]).toBe(`NTSB report: ${REPORT_URL}`);
  });

  it('lists every aircraft of a multi-aircraft event with its letter', () => {
    const text = caseReference(fixtureCase('SEA08LA057'), ORIGIN);
    expect(lineOf(text, 'Aircraft')).toBe('Aircraft: A Piper PA 28-180; B Barnard/Stancil Glastar');
  });

  it('gives a single aircraft no letter', () => {
    expect(lineOf(caseReference(fixtureCase('DFW08TA066'), ORIGIN), 'Aircraft')).toBe('Aircraft: Hughes OH-6');
  });

  it('keeps the line with fixed wording when a place, a date or the aircraft are missing', () => {
    const noPlace = caseReference(fixtureCase('DFW08TA066', (raw) => ({ ...raw, city: null, state: { code: null, label: 'Not reported' }, country: null })), ORIGIN);
    const noDate = caseReference(fixtureCase('DFW08TA066', (raw) => ({ ...raw, date: null })), ORIGIN);
    const noAircraft = caseReference(fixtureCase('SEA08LA057', (raw) => ({ ...raw, aircraft: [] })), ORIGIN);
    expect(lineOf(noPlace, 'Location')).toBe('Location: Not recorded');
    expect(lineOf(noDate, 'Date')).toBe('Date: Not recorded');
    expect(lineOf(noAircraft, 'Aircraft')).toBe('Aircraft: None recorded');
    for (const text of [noPlace, noDate, noAircraft]) expect(lines(text)).toHaveLength(7);
  });

  it('collapses newlines and runs of spaces inside a value to single spaces', () => {
    const detail = fixtureCase('DFW08TA066', (raw) => {
      const [aircraft] = raw.aircraft as Record<string, unknown>[];
      return { ...raw, city: '  Valentine\n  Springs ', aircraft: [{ ...aircraft, model: 'OH-6\n  A' }] };
    });
    const text = caseReference(detail, ORIGIN);
    expect(lines(text)).toHaveLength(7);
    expect(lineOf(text, 'Location')).toBe('Location: Valentine Springs, TX');
    expect(lineOf(text, 'Aircraft')).toBe('Aircraft: Hughes OH-6 A');
  });

  it('dates the snapshot with the case’s own provenance', () => {
    const detail = fixtureCase('DFW08TA066', (raw) => ({ ...raw, provenance: { ...(raw.provenance as object), snapshotDate: '2025-03-01' } }));
    expect(lineOf(caseReference(detail, ORIGIN), 'NTSB data snapshot')).toBe('NTSB data snapshot: 1 Mar 2025');
  });

  it('links the bare case page at the origin, without query or hash', () => {
    const detail = fixtureCase('DFW08TA066');
    expect(lineOf(caseReference(detail, 'http://localhost:5173'), 'AirCase')).toBe('AirCase: http://localhost:5173/cases/DFW08TA066');
    expect(lineOf(caseReference(detail, 'https://aircase.example/cases/X?brief=b1#step-2'), 'AirCase')).toBe(
      'AirCase: https://aircase.example/cases/DFW08TA066',
    );
  });

  it('throws on an origin that is not a URL', () => {
    expect(() => caseReference(fixtureCase('DFW08TA066'), 'aircase.example')).toThrow();
  });
});

describe('caseReferences', () => {
  it('joins the references in the given order with one blank line', () => {
    const sea = fixtureCase('SEA08LA057');
    const dfw = fixtureCase('DFW08TA066');
    expect(caseReferences([sea, dfw], ORIGIN)).toBe(`${caseReference(sea, ORIGIN)}\n\n${caseReference(dfw, ORIGIN)}`);
    expect(caseReferences([dfw, sea], ORIGIN)).toBe(`${caseReference(dfw, ORIGIN)}\n\n${caseReference(sea, ORIGIN)}`);
  });

  it('gives one case’s reference with no blank line', () => {
    const dfw = fixtureCase('DFW08TA066');
    const text = caseReferences([dfw], ORIGIN);
    expect(text).toBe(caseReference(dfw, ORIGIN));
    expect(text).not.toContain('\n\n');
  });

  it('throws on an empty list', () => {
    expect(() => caseReferences([], ORIGIN)).toThrow();
  });
});
