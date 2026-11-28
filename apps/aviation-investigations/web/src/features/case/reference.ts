/**
 * The case reference: the plain text that identifies one case for lesson material
 * (docs/epics/14-copy-a-case-reference-for-lesson/DESIGN.md). Pure text from NTSB data and the
 * site's origin: no React and no browser API, which `.oxlintrc.json` enforces for this file.
 */
import { PRODUCT_NAME } from '../../../../shared/brand.js';
import { aircraftLetter, aircraftName } from '../../../../shared/case-view.js';
import type { CaseDetail } from '../../../../shared/contracts/cases.js';
import { formatDate } from '../../../../shared/format.js';
import { placeName } from './display.js';

const NOT_RECORDED = 'Not recorded';

/** Every field is one line: whitespace inside a value, newlines included, becomes one space. */
function oneLine(value: string): string {
  return value.replace(/\s+/g, ' ').trim();
}

function aircraftValue(detail: CaseDetail): string {
  const [only, ...others] = detail.aircraft;
  if (!only) return 'None recorded';
  if (others.length === 0) return aircraftName(only);
  return detail.aircraft.map((a, i) => `${aircraftLetter(detail.ntsbNo, a.aircraftNtsbNo, i)} ${aircraftName(a)}`).join('; ');
}

function reportValue(report: CaseDetail['report']): string {
  if (report.kind === 'report') return report.url;
  return `${report.note}. ${report.label} (a search page, not the report): ${report.url}`;
}

/** The AirCase link: the canonical case page at `origin`, with no query or hash. Throws on an invalid origin. */
function airCaseLink(ntsbNo: string, origin: string): string {
  return new URL(`/cases/${ntsbNo}`, origin).href;
}

/** The seven lines of one case's reference, joined by a line feed with no trailing newline. */
export function caseReference(detail: CaseDetail, origin: string): string {
  const fields: [label: string, value: string][] = [
    ['NTSB number', detail.ntsbNo],
    ['Date', detail.date === null ? NOT_RECORDED : formatDate(detail.date)],
    ['Location', placeName(detail.city, detail.state, detail.country) ?? NOT_RECORDED],
    ['Aircraft', aircraftValue(detail)],
    ['NTSB report', reportValue(detail.report)],
    [PRODUCT_NAME, airCaseLink(detail.ntsbNo, origin)],
    ['NTSB data snapshot', formatDate(detail.provenance.snapshotDate)],
  ];
  return fields.map(([label, value]) => `${label}: ${oneLine(value)}`).join('\n');
}

/** Each case's reference in the given order, separated by one blank line. Throws on an empty list. */
export function caseReferences(details: readonly CaseDetail[], origin: string): string {
  if (details.length === 0) throw new Error('caseReferences needs at least one case');
  return details.map((detail) => caseReference(detail, origin)).join('\n\n');
}
