# Plan: Copy a case reference for lesson material

Epic: #14

## Overview

Three steps build the design from the inside out, each leaving `main` working with nothing half-built reachable by a reader.

S1 builds the case reference as pure text: `placeName` in `web/src/features/case/display.ts`, `caseReference` and `caseReferences` in `web/src/features/case/reference.ts`, the `.oxlintrc.json` override that keeps React and browser globals out of that module, and the unit tests the epic names. Nothing calls it yet, so no reader sees a change.

S2 adds the copying parts, `useCopyText` and `CopyReference`, and puts "Copy reference" on the case page, the first place a reader can use them. The hook and the component come with their first user, so no step leaves unused code on `main`.

S3 adds "Copy references" to Compare, with the tray's order and the not-ready messages, reusing S2's parts unchanged with its own label, copied message and failure message.

Every decision of the design is built by one of these steps. By the design's own decisions, no step exposes `APP_URL` to the browser, adds the report link's capture date, puts the action in the case drawer over Explore, or changes the case-number "Copy" button, and no step edits the generated fixtures in `web/mock/`.

## S1: Build the case reference text

- **Depends on:** none
- **Risk:** medium
- **Scope:** apps/aviation-investigations/web/src/features/case/display.ts, apps/aviation-investigations/web/src/features/case/reference.ts (new), apps/aviation-investigations/.oxlintrc.json, apps/aviation-investigations/tests/unit/case-reference.test.ts (new), apps/aviation-investigations/AGENTS.md

### Acceptance criteria

- `placeName(city, state, country)` in `web/src/features/case/display.ts` returns the place as `placeShort` showed it (such as `Valentine, TX`) and `null` when no place is recorded, and `placeShort` becomes `placeName(...) ?? 'Place not recorded'`, so every existing page shows the same text as before and the existing `unit` and `web` tests pass unchanged.
- `caseReference(detail, origin)` for fixture case `DFW08TA066` at origin `https://aircase.example` returns exactly the seven lines of the design's example (NTSB number, Date, Location, Aircraft, NTSB report with the search fallback's contract note and label plus "(a search page, not the report)", AirCase, NTSB data snapshot), joined by a line feed with no trailing newline.
- A case whose `report.kind` is `report` has the fifth line `NTSB report: <report.url>`.
- The multi-aircraft event `SEA08LA057` has the line `Aircraft: A Piper PA 28-180; B Barnard/Stancil Glastar`, with letters from `aircraftLetter` and names from `aircraftName`, and a case with one aircraft has no letter.
- A case without a place has `Location: Not recorded`, a case without a date has `Date: Not recorded`, and a case without aircraft rows has `Aircraft: None recorded`; each reference still has seven lines.
- A value holding a newline or a run of spaces (a city, a model) is collapsed to single spaces, so no field breaks onto a second line.
- The Date and NTSB data snapshot lines use `formatDate` (`8 Feb 2008`), and the snapshot date is the case's own `provenance.snapshotDate`.
- The AirCase line is `PRODUCT_NAME`, a colon and `new URL('/cases/' + ntsbNo, origin).href`, with no query string or hash, and an origin that is not a valid URL throws.
- `caseReferences(details, origin)` returns each case's reference in the given order separated by one blank line, a list of one case gives one reference with no blank line, and an empty list throws.
- The test cases are `CaseDetail` objects built from fixture cases of `web/mock/cases.json` with fields replaced, and each is parsed with `CaseDetailSchema` in the test; the fixtures are not edited.
- `.oxlintrc.json` has an override for `web/src/features/case/reference.ts` with `no-restricted-imports` (`react`, `react-dom`, `react-router`, `@tanstack/react-query`) and `no-restricted-globals` (`window`, `document`, `navigator`), each with a message naming the design; before committing, a deliberate import of `react` and a deliberate use of `window` in that file were each seen to make `pnpm lint` fail, and neither is left in the file.
- `reference.ts` imports only `shared/` and `web/src/features/case/display.ts`.
- The module map in the app's `AGENTS.md` lists `reference.ts` as built and keeps `use-copy-text.ts` and `CopyReference.tsx` as planned.

### Verification

- `pnpm vitest run --project unit tests/unit/case-reference.test.ts`
- `pnpm typecheck && pnpm lint && pnpm test`

## S2: Copy reference on the case page

- **Depends on:** S1
- **Risk:** low
- **Scope:** apps/aviation-investigations/web/src/lib/use-copy-text.ts (new), apps/aviation-investigations/web/src/features/case/CopyReference.tsx (new), apps/aviation-investigations/web/src/pages/CasePage.tsx, apps/aviation-investigations/tests/web/case-reference.test.tsx (new), apps/aviation-investigations/README.md, apps/aviation-investigations/AGENTS.md

### Acceptance criteria

- The case page shows a "Copy reference" button (`Button` with `variant="search"` and `size="sm"`) after "Print for class" in its actions row.
- Clicking "Copy reference" on `/cases/DFW08TA066` calls `navigator.clipboard.writeText` once with exactly `caseReference` of that case at jsdom's `window.location.origin`, read in the test rather than hard-coded, and a `role="status"` line announces "Reference copied.".
- On a case page opened with `?brief=…&step=n` or a hash, the copied AirCase link is the bare `/cases/<ntsbNo>` URL.
- The success message returns to idle after 2.5 seconds, checked with Vitest's fake timers, and a newer copy cancels the earlier reset, so an old timer never clears a newer failure.
- When `writeText` rejects, or `navigator.clipboard` is missing, the status announces "Copy did not work. Select the reference below and copy it." and a read-only textarea labelled "Reference text" holds the whole reference, sized to its lines and selected when it receives focus; it stays until the next copy.
- A second click copies again and the status shows the last click's outcome.
- The button, its status line and the failure textarea sit inside an element with `data-print="hide"`.
- `useCopyText` in `web/src/lib/use-copy-text.ts` imports React only and knows nothing about cases, and returns the outcome `idle`, `copied` or `failed` with the failed text, as the design's interface gives it.
- `CopyReference` in `web/src/features/case/CopyReference.tsx` takes its label, its copied message, its failure message and a `reference` callback returning `{ text }` or `{ notReady }`, and knows no page and no wording of its own; the case page passes "Copy reference", "Reference copied." and "Copy did not work. Select the reference below and copy it.", and a `notReady` result writes nothing to the clipboard and shows that message in the status line.
- The tests replace `navigator.clipboard` with a `vi.fn` through `Object.defineProperty`, as `tests/web/admin-imports.test.tsx` does, and make no network request outside the MSW mock API.
- The README's description of the case page names "Copy reference", and the app's `AGENTS.md` module map lists the hook and the component as built.

### Verification

- `pnpm vitest run --project web tests/web/case-reference.test.tsx`
- `pnpm typecheck && pnpm lint && pnpm test`

## S3: Copy references on Compare

- **Depends on:** S1, S2
- **Risk:** low
- **Scope:** apps/aviation-investigations/web/src/pages/Compare.tsx, apps/aviation-investigations/tests/web/case-reference.test.tsx, apps/aviation-investigations/README.md, apps/aviation-investigations/AGENTS.md

### Acceptance criteria

- Compare shows a "Copy references" button after "Copy link" in its tools, inside an element with `data-print="hide"`.
- On `/compare?cases=SEA08LA057,DFW08TA066`, clicking "Copy references" writes exactly `caseReferences` of those two cases in that order, separated by one blank line, at jsdom's `window.location.origin`, and the status announces "References copied.".
- After the strips are sorted by date, the copied references still follow the tray's order from the URL's `cases`.
- When `writeText` rejects, the status announces "Copy did not work. Select the references below and copy them.", the failure message Compare passes to `CopyReference`, and the failure textarea holds the whole text.
- While a compared case has not loaded, nothing is written to the clipboard and the status reads `Not copied: <n> case(s) have not loaded yet.`, with the count and noun from `plural` in `web/src/lib/format.ts`.
- When a compared case cannot be found, nothing is written and the status reads `Not copied: <n> case(s) cannot be found. Remove them from compare, then copy again.`, taking precedence over the other reasons.
- When a compared case failed to load, nothing is written and the status reads `Not copied: <n> case(s) did not load. Try again on the strip, then copy again.`, taking precedence over a case still loading.
- In each not-ready message `<n>` counts the cases of the reason the message names, not every case that is not ready: with one case not found and two still loading, the status names one case that cannot be found.
- Once every compared case has loaded, after a not-ready message, a new click copies all references.
- `useCopyText` and `CopyReference` are reused unchanged, Compare passing its own label, copied message and failure message; Compare's existing "Copy link" keeps its behaviour and its existing tests pass.
- The README's description of Compare names "Copy references", and the app's `AGENTS.md` no longer calls any part of epic #14 planned.

### Verification

- `pnpm vitest run --project web tests/web/case-reference.test.tsx tests/web/case-compare.test.tsx`
- `pnpm typecheck && pnpm lint && pnpm test`
