# Design: Copy a case reference for lesson material

Epic: #14

## Goal

Flight instructors building case-based lessons should be able to copy a whole case reference in
one action instead of retyping it. The case page gets a "Copy reference" action that puts one
plain-text reference on the clipboard: NTSB number, event date, location, every aircraft's make and
model, the NTSB report link (or the labelled search fallback), the case's AirCase link and the data
snapshot date. The Compare page gets "Copy references", one reference per compared case in the
tray's order. A failed copy is announced accessibly, and neither action prints.

The work is web-client only: no server, database, contract or generated-text change, and no new
dependency.

## Gaps and contradictions in the epic

Gaps (the epic leaves these to the design):

1. **The text's layout.** Decided: one labelled field per line, in the epic's order, so a pasted
   reference reads the same in a word processor, a slide or a plain-text e-mail (Interfaces, "The
   reference text"). No citation style (out of scope).
2. **The date format.** Decided: the site's own `formatDate` (`8 Feb 2008`), as recorded, with no
   time zone, for the event date and the snapshot date alike.
3. **What "location" means.** In `CaseDetail`, `location` is the coordinates; the place a reader
   knows is `city`, `state` and `country`, which the site shows through `placeShort`
   (`Valentine, TX`). Decided: the reference's Location line is that place, never the coordinates.
   In code the concept is **place** (Domain model).
4. **A case without a place or a date.** Decided: the line stays, with the value `Not recorded`,
   so every reference has the same seven lines and a gap is visible, not silently dropped.
5. **Several aircraft.** Decided: one Aircraft line listing each aircraft with the letter the case
   page already gives it (`A Piper PA 28-180; B Barnard/Stancil Glastar`). One aircraft has no
   letter. A case with no aircraft rows says `None recorded`.
6. **The AirCase link's origin.** The browser knows no configured site URL (`APP_URL` reaches the
   server only) and the server is out of scope. Decided: the link is built from the page's own
   origin (`window.location.origin`) and the canonical path `/cases/<ntsbNo>`. In production that
   is the `APP_URL` origin; see Risks and Open questions, decision 1.
7. **The report fallback's wording.** Decided: the contract's fixed note and label, plus the
   page's own "(a search page, not the report)", so the fallback is never mistaken for the report.
   The report link's capture date is not part of the reference (the epic does not ask for it;
   Open questions, decision 2).
8. **The Compare page when a case has not loaded.** Decided: nothing is copied unless every
   compared case has loaded; the status names the reason and the count (Interfaces, "The
   action"). A partial list would be a silently incomplete handout.
9. **Order on Compare when the strips are sorted.** "The tray's order" is the order of `cases` in
   the URL (`readCompare`), which is the strips' "as added" order. Decided: references always
   follow it, whatever the Sort control shows.
10. **Where the actions sit.** Decided: on the case page, after "Print for class" in the actions
    row; on Compare, after "Copy link" in the tools. The case drawer over Explore does not get it
    (the epic names the case page; Open questions, decision 3).

Contradiction:

- The epic says a failed copy is announced "as the existing copy buttons do", but they do not all
  do so: Compare's "Copy link" and the admin page's "Copy details" announce a failure through a
  status region, while the case page's case-number "Copy" (`CopyCaseNumber` in
  `web/src/features/case/CaseStory.tsx`) silently resets. Decided: the new actions follow
  "Copy details": a polite status announces success and failure, and on failure the reference is
  shown as selectable text so the reader can copy it by hand. `CopyCaseNumber`'s silent failure
  is left as a follow-up, since the epic does not ask to change it (Open questions, decision 4).
  Issue #30 later fixed it: `CopyCaseNumber` now copies through `useCopyText` and announces
  each outcome in its own status line.

## Stack

Unchanged: TypeScript in strict mode, React with React Router and TanStack Query, Vitest with
jsdom and MSW for the `web` project (`apps/aviation-investigations/AGENTS.md`, Stack).

- Clipboard: the browser's `navigator.clipboard.writeText`, as the existing copy buttons use.
  Rejected: a clipboard library (the epic forbids a new dependency, and the API is enough);
  `document.execCommand('copy')` as a fallback (deprecated, and the visible selectable text on
  failure already covers browsers that refuse the clipboard).
- Text: plain `string` built by a pure function. Rejected: `text/html` rich clipboard items
  (`ClipboardItem`): the epic asks for plain text, and rich items fail in more browsers.

## Architecture

Three new parts, all in `web/src`:

1. **`caseReference` and `caseReferences`** (`web/src/features/case/reference.ts`): pure functions
   from a `CaseDetail` (or a list of them) and the site's origin to the reference text. No React,
   no browser API, so the `unit` project tests them directly.
2. **`useCopyText`** (`web/src/lib/use-copy-text.ts`): a small hook that writes a string to the
   clipboard and holds the outcome (`idle`, `copied`, `failed`) with the text that failed.
3. **`CopyReference`** (`web/src/features/case/CopyReference.tsx`): the button, its status line
   and the failure fallback, used by both pages with a label and a function that yields the text
   or a reason it cannot.

Flow on the case page: `CasePage` already holds the loaded `CaseDetail`. It renders
`CopyReference` in the `actions` row (which carries `data-print="hide"`). A click calls
`caseReference(detail, window.location.origin)`, then `useCopyText().copy(text)`; the hook awaits
`writeText` and sets `copied` or `failed`; the status region announces it.

Flow on Compare: `Compare` holds `list` (tray order) and `queries` (one per case, same order). A
click checks that every query has data; if not, the status names the reason and the count
(Interfaces, "The action") and nothing is written. Otherwise `caseReferences(details, origin)` joins one reference per case, in
`list` order, and the hook copies it as above.

## Domain model and vocabulary

- **Case reference**: the plain text that identifies one case for lesson material: its seven
  fields (below), in that order. It is built only from the case's NTSB data and the site's
  origin, never from AI content.
- **Reference fields**: NTSB number, date, location (the place), aircraft, NTSB report, AirCase
  link, NTSB data snapshot.
- **Place**: the event's city with its state (or a non-US country), as `placeShort` shows it. Not
  the coordinates (`CaseDetail.location`).
- **AirCase link**: the canonical case page URL, `<origin>/cases/<ntsbNo>`, without query string
  or hash, so a reference copied from a page opened from a brief carries no brief identifier.
- **Report line**: the NTSB report link when one is resolved (`report.kind === 'report'`), else
  the labelled search fallback (`report.kind === 'search'`).
- **Copy outcome**: `idle`, `copied` or `failed`, for one action on one page.

Rules: every field is a single line (whitespace inside a value, newlines included, is collapsed to
one space); a missing value reads `Not recorded`; references on Compare are separated by one
blank line.

## Module boundaries and dependency direction

- `web/src/features/case/reference.ts` imports only `shared/` (contracts, `formatDate`,
  `PRODUCT_NAME`, `aircraftLetter`, `aircraftName`) and `web/src/features/case/display.ts`. It
  must not touch `window`, `navigator` or React: the origin is a parameter.
- `web/src/features/case/display.ts` gains `placeName`, the nullable core of `placeShort`
  (`placeShort` becomes `placeName(...) ?? 'Place not recorded'`), so the reference can say
  `Not recorded` without matching a display string.
- `web/src/lib/use-copy-text.ts` imports React only; it knows nothing about cases.
- `web/src/features/case/CopyReference.tsx` imports the hook and the shared `Button`; it takes the
  text through a callback and knows no page.
- `web/src/pages/CasePage.tsx` and `web/src/pages/Compare.tsx` read `window.location.origin` and
  wire the parts together.

The direction stays as `AGENTS.md` describes it: `web/src` imports `shared/` only, and no new edge
to `server/` or `worker/` appears.

## Interfaces

### The reference text

```ts
// web/src/features/case/reference.ts
export function caseReference(detail: CaseDetail, origin: string): string;
export function caseReferences(details: readonly CaseDetail[], origin: string): string;
```

`caseReference` returns seven lines joined by `\n`, with no trailing newline. For the fixture case
`DFW08TA066` (search fallback, one aircraft) at origin `https://aircase.example`:

```text
NTSB number: DFW08TA066
Date: 8 Feb 2008
Location: Valentine, TX
Aircraft: Hughes OH-6
NTSB report: Direct report link unavailable. Search NTSB aviation investigations (a search page, not the report): https://my.ntsb.gov/aviation
AirCase: https://aircase.example/cases/DFW08TA066
NTSB data snapshot: 16 Oct 2026
```

With a resolved report the fifth line is `NTSB report: <report.url>`. A multi-aircraft event
(`SEA08LA057`) has `Aircraft: A Piper PA 28-180; B Barnard/Stancil Glastar`, the letters from
`aircraftLetter` and the names from `aircraftName`. A case with no place has
`Location: Not recorded`; with no date, `Date: Not recorded`; with no aircraft rows,
`Aircraft: None recorded`. The snapshot date is the case's own `provenance.snapshotDate`.

The labels `NTSB number`, `Date`, `Location`, `Aircraft`, `NTSB report`, `NTSB data snapshot` are
fixed; `AirCase` is `PRODUCT_NAME`. The fallback's words come from the contract
(`report.note`, `report.label`), the URL from `report.url`.

`origin` is a URL origin such as `https://aircase.example`; the link is
`new URL('/cases/' + ntsbNo, origin).href`. An origin that is not a valid URL throws: it is a
programming error, never user input.

`caseReferences` returns each case's reference in the given order, joined by `\n\n`. An empty list
is a programming error and throws, since the page never offers the action without cases.

### Copying

```ts
// web/src/lib/use-copy-text.ts
export type CopyOutcome = { state: 'idle' } | { state: 'copied' } | { state: 'failed'; text: string };
export function useCopyText(): { outcome: CopyOutcome; copy: (text: string) => Promise<void> };
```

`copy` awaits `navigator.clipboard.writeText(text)`. A resolved write sets `copied`, which returns
to `idle` after 2.5 s, as Compare's "Copy link" does. A rejected write, or a browser without
`navigator.clipboard`, sets `failed` with the text, which stays until the next copy. A later call
replaces the outcome of an earlier one.

### The action

```tsx
// web/src/features/case/CopyReference.tsx
<CopyReference label="Copy reference" copiedMessage="Reference copied." reference={() => Result} />
```

`reference` returns `{ text }` or `{ notReady: string }`. The component renders, inside a
`data-print="hide"` wrapper:

- a `Button` (`variant="search" size="sm"`) with the label;
- a status line with `role="status"`, holding `copiedMessage`, the not-ready message, or on
  failure `Copy did not work. Select the reference below and copy it.` (on Compare,
  "references");
- on failure only, the text in a read-only `<textarea>` labelled "Reference text" (a `<label>`),
  sized to its lines and selected when it receives focus, so it can be copied by hand. A
  `<textarea>` has the `textbox` role, which takes a name; a `<pre>` does not.

Labels: on the case page "Copy reference" and "Reference copied."; on Compare "Copy references"
and "References copied.". Compare's not-ready messages, built with `plural` from
`web/src/lib/format.ts`, name the reason, the first that applies:

- a compared case was not found: `Not copied: <n> case(s) cannot be found. Remove them from
  compare, then copy again.`;
- a case failed to load: `Not copied: <n> case(s) did not load. Try again on the strip, then copy
  again.`;
- a case is still loading: `Not copied: <n> case(s) have not loaded yet.`

## Data model

Nothing is stored. The reference is built in the browser from the `CaseDetail` the page has
already loaded through `/api/cases/:ntsbNo`; no contract, table, index or fixture changes.

## Edge cases

- **Missing values**: no date, no city and no state or country, no aircraft rows, an aircraft
  with neither make nor model (`aircraftName` gives `Unidentified aircraft`): each yields its
  fixed wording, and the line stays.
- **Odd text in NTSB values**: a city or model with leading, trailing or internal newlines or runs
  of spaces is collapsed to single spaces, so no value breaks the one-line-per-field rule. Upper-
  case NTSB makes and cities are already title-cased by `aircraftName` and `placeShort`.
- **Many aircraft**: the contract allows 64; the Aircraft line just grows. Letters come from
  `aircraftLetter`, so they match the case page. Beyond 26 aircraft without NTSB suffix letters
  that rule repeats letters (`index % 26`); the reference accepts this, because a different label
  would no longer match the page it points to.
  Changing the labelling would be its own change to the page and the reference together.
- **Very long values**: the contract caps city at 120 characters and the report URL by its
  pattern; the text stays well within what a clipboard takes.
- **Case page opened from a brief** (`?brief=…&step=n`) or with a hash: the AirCase link is the
  bare `/cases/<ntsbNo>` path, so no brief identifier leaks into a handout. AI context is never
  part of the reference.
- **Compare with a case still loading, failed or not found**: nothing is copied, and the status
  names the reason (Interfaces, "The action"), so nobody waits for a case that cannot be found.
  The strip of a failed case already offers "Try again"; a not-found case can be removed from the
  tray. Once every case has loaded, the action copies.
- **Compare sorted by date or hours**: references keep the tray's order.
- **Compare with one case**: one reference, no blank line.
- **Clipboard refused**: a non-secure origin (plain `http` other than `localhost`), a denied
  permission, an unfocused document or a missing `navigator.clipboard` all reject or throw; the
  failure state shows and announces the selectable text.
- **Repeated clicks**: each click copies again; the last result is shown. The 2.5 s reset of a
  success is cancelled by a newer copy, so an old timer cannot clear a newer failure.
- **Print**: the wrapper of each action, its status line and the failure text carry
  `data-print="hide"` (the case page's actions row already does).

## Quality toolchain

`factory.toml` is unchanged; `.oxlintrc.json` gains one override for `reference.ts` (below):

- format: none yet (a follow-up the app already records);
- lint: `oxlint` with `.oxlintrc.json`, including `rules-of-hooks` for the new hook;
- types: `tsc` (`pnpm typecheck`);
- tests: Vitest projects `unit` and `web`.

Commands: `setup = "corepack enable && pnpm install --frozen-lockfile"`,
`check = "pnpm typecheck && pnpm lint && pnpm test"`, `quick = "pnpm typecheck && pnpm lint"`.
The module rule that `reference.ts` touches no browser API and no React is enforced by lint, not
left to the tests (Node 24 defines a global `navigator`, so a Node test alone would not catch it).
The step that adds `reference.ts` adds an `overrides` entry to `.oxlintrc.json` for
`web/src/features/case/reference.ts` with `no-restricted-imports` (`react`, `react-dom`,
`react-router`, `@tanstack/react-query`) and `no-restricted-globals` (`window`, `document`,
`navigator`), each with a message naming this design. That step checks that oxlint 1.95 reports a
deliberate violation of each before it commits the rule.

## Test strategy

All offline, in the projects the epic names.

- **Unit** (`tests/unit/case-reference.test.ts`, Node environment): `caseReference` for a case
  with a report link, a case with the search fallback, a multi-aircraft event, a case without a
  place, plus no date, no aircraft rows and a value with a newline; `caseReferences` for order and
  the blank-line separator. Inputs are `CaseDetail` objects built in the test from a fixture case
  of `web/mock/cases.json` with fields replaced, so they stay valid against `CaseDetailSchema`
  (the test parses them). The fixtures hold no case with a report link or without a place, so
  those are made this way; the fixtures themselves are not edited (they are generated).
- **Web** (`tests/web/case-reference.test.tsx`, jsdom with the MSW mock API through `renderApp`):
  `navigator.clipboard` is replaced by a `vi.fn` with `Object.defineProperty`, as
  `tests/web/admin-imports.test.tsx` does.
  - The case page's "Copy reference" writes the exact reference of `DFW08TA066` and announces
    "Reference copied."; with a rejecting `writeText` it announces the failure and shows the
    selectable text.
  - Compare at `/compare?cases=SEA08LA057,DFW08TA066` copies the two references in that order,
    also after sorting by date, and announces failure the same way.
  - Each action sits inside a `data-print="hide"` element.
  - The expected AirCase link uses jsdom's `window.location.origin`, read in the test rather
    than hard-coded.
- The clock: the 2.5 s reset is checked with Vitest's fake timers in one web test; the other
  tests assert right after the click and need no clock.
- No network: MSW answers every request and `onUnhandledFrame: 'error'` refuses anything else.

## Risks

- **The AirCase link carries a non-canonical origin** when the site is reached at another host
  (a preview, `localhost`, a tunnel). Handled: in production the page is served at the `APP_URL`
  origin, so the link is canonical there; elsewhere the link still opens the same case on the
  host the instructor used. Exposing `APP_URL` through `/api/config` would remove the risk but
  changes the server, which the epic puts out of scope (Open questions, decision 1).
- **Clipboard access is refused** in some browsers and embedded views. Handled by the visible,
  selectable fallback text and the announced failure.
- **The reference's wording drifts from the page's** (place, aircraft names, fallback words).
  Handled by reusing `placeShort`'s core, `aircraftName`, `aircraftLetter`, `formatDate` and the
  contract's fixed fallback strings rather than new wording.
- **A Compare reference list missing a case** would mislead a handout. Handled by refusing to copy
  until every compared case has loaded.

## Open questions

None remain. The four questions of the first draft were decided at review by taking the default
each one proposed, so the plan starts with nothing open:

1. **The AirCase link's origin.** Decided: the page's origin (`window.location.origin`), not the
   configured `APP_URL`. Using `APP_URL` would need the server to expose it (for example in
   `/api/config`), a server change this epic excludes.
2. **The report link's capture date.** Decided: the reference does not include it ("link captured
   3 Oct 2026"), as the epic does not list it, even though the newest-report link can change.
3. **The case drawer over Explore.** Decided: it does not offer "Copy reference"; only the case
   page does, as the epic says.
4. **The case-number "Copy" button's silent failure.** Decided: not changed in this epic; it stays
   a follow-up (Gaps and contradictions, Contradiction).
