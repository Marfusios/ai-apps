# AirCase: notes for agents

Read this file before any change to the app, and keep it current with the code. AirCase is a
search site over NTSB aviation investigation reports (the directory and package keep the
older name `aviation-casebook`). For anything beyond this file read `README.md` and `docs/DESIGN.md`.

## Stack

- Node 24, TypeScript in strict mode, pnpm through corepack, one package with a committed lockfile.
- Web: React, Vite, React Router, TanStack Query, Tailwind. Server: Fastify with Zod contracts.
- Data: PostgreSQL with Drizzle migrations; Elasticsearch for search.
- Language models behind an app-owned provider interface (Anthropic, switchable to OpenAI); OpenAI embeddings.
- Tests: Vitest (projects `unit`, `web`, `integration`) and Playwright. Langfuse for tracing and evaluations.

## Module map and dependency direction

- `shared/`: types, contracts, vocabularies and pure rules. Imports nothing from the other directories.
- `server/`: Fastify app, routes, auth, evidence (AI search) and briefs pipelines, database, search. Imports `shared/`.
- `web/`: the React client (`web/src`) and the mock API (`web/mock`). `web/src` imports `shared/` only.
  - `web/src/features/case/reference.ts` builds the case reference as pure text (epic #14,
    `docs/epics/14-copy-a-case-reference-for-lesson/DESIGN.md`). It imports only `shared/` and
    `web/src/features/case/display.ts`, takes the origin as a parameter, and uses no React and no
    browser API, which an override in `.oxlintrc.json` enforces.
  - `web/src/lib/use-copy-text.ts` (`useCopyText`) copies a string to the clipboard and holds
    the copy outcome (`idle`, `copied`, `failed` with the text). It imports React only and knows
    nothing about cases. `CopyReference` and the case number's "Copy" in the case footer
    (`CopyCaseNumber` in `web/src/features/case/CaseStory.tsx`, issue #30) use it, each with its
    own status line.
  - `web/src/features/case/CopyReference.tsx` is the copy action (button, status line, and the
    text to copy by hand after a failure). The page gives its label, its messages and a
    `reference` callback returning `{ text }` or `{ notReady }`; the case page ("Copy reference")
    and Compare ("Copy references", in the tray's order, refusing while a case is not loaded)
    use it.
- `worker/`: command-line jobs (`worker/cli.ts`): ingestion, index building, the importer. Imports `shared/` and `server/`.
- `scripts/`: operator and build scripts (fixtures, compose, release, provisioning). Imports the four above.
- `evals/`: retrieval and ranking evaluations. Imports `shared/`, `server/`, `worker/`, and in places `scripts/`.
- `tests/`: `unit/`, `web/`, `integration/`, `e2e/`, `e2e-real/`, `support/`. May import everything.
- `fixtures/`: public sample data, not code.

Not a clean layering, so do not add to it:

- `server/` and `worker/` import each other: the server uses worker modules (`worker/index/`,
  `worker/ingest/normalize.ts`, `worker/importer/status.ts`) and the worker uses many server files.
  Check for import cycles before adding a third edge.
- `server/http/security-headers.ts` imports `web/src/csp-hashes.ts`.
- `web/mock/` (not `web/src`) imports `server/briefs/*` and `worker/importer/status.ts`.

## Domain vocabulary

- NTSB: the US National Transportation Safety Board, the source of all case data.
- Case: one investigated event with its aircraft and report sections (`ntsb_no` identifies it).
- Event: the occurrence a case describes; a multi-aircraft event has several aircraft rows.
- Section: a narrative part of a case, such as the probable cause. `section_id` is `<ntsb_no>:<section_key>`.
- Probable cause: the NTSB's finding of why the event happened, kept as its own section.
- Finding: a coded item of the NTSB's analysis, shown apart from generated text.
- Evidence: the excerpts from case sections that answer a question, with citations.
- Passage: a chunk of section text indexed for retrieval.
- Generation: one imported corpus snapshot; an index and its manifest are pinned to a generation.
- Revision (`revision_id`): hash of a section's text; briefs and citations pin generation and revision.
- Snapshot: the NTSB's `avall` data download that a generation is built from.
- Quarantine report: value-level import problems that are listed instead of coerced.
- Answer eligibility: a US event with a completed status and probable-cause text (`COMPLETION_MAPPING_V1`).
- Applied filters: search filters actually used for a result; other suggestions stay unapplied.
- Brief: a stored AI-assisted case summary request (generated summaries are disabled).
- Spend gate: reserves and settles model cost on a ledger before a provider call.
- Q0 and top-50: the baseline ranking and the model re-ranking of the leading 50 results.
- Case reference: the plain text that identifies one case for lesson material: NTSB number, date,
  location, aircraft, NTSB report (link or labelled search fallback), AirCase link, data snapshot.
- Place: a case's city with its state or non-US country (`placeName`, null when none is recorded;
  `placeShort` for display); not `CaseDetail.location`, which holds the coordinates.
- AirCase link: the canonical case page URL, `<origin>/cases/<ntsbNo>`, with no query or hash.
- Copy outcome: `idle`, `copied` or `failed` (with the text that failed), for one copy action on one page.

## Commands

Run from `apps/aviation-investigations` (setup: `corepack enable && pnpm install --frozen-lockfile`).

- `pnpm typecheck`: `tsc` on the server and web projects.
- `pnpm lint`: oxlint over the whole app, with `.oxlintrc.json`: the tool's correctness rules for
  TypeScript, React and React hooks, and `rules-of-hooks` under `web/` and `tests/web/`. It fails
  on a warning and on a disable comment that silences nothing. The config says why each switched
  off rule and each excluded path is left out. A disable comment names the rule and gives its
  reason after ` -- `, as in `// oxlint-disable-next-line react-hooks/exhaustive-deps -- …`,
  on the line before the one the diagnostic points at (for hook dependencies, the dependency array).
  ESLint with typescript-eslint was tried first and set aside: typescript-eslint parses with the
  compiler's JavaScript API, which TypeScript 7 does not have.
- `pnpm test`: offline `unit` and `web` Vitest projects.
- `check` in `factory.toml` runs `typecheck`, `lint`, then `test`; `quick` runs `typecheck` and `lint`.
- `pnpm test:integration`: the `integration` project. Needs the local services from
  `compose.local-services.yaml`: `pnpm services:up`, `pnpm services:setup`, then `pnpm db:migrate`, which is for these local services only and takes the
  connection variables from the local setup; `pnpm services:down` stops them.
- There is no formatter yet.

## Pitfalls

- Never run the release, provisioning, backup, restore, importer, shared-service migration or
  ingest commands: `app:release`, `app:up`, `app:down`, `app:migrate`, `app:backup`, `app:restore`,
  `provision:shared`, `importer`, `ingest`, `db:restore-drill`, `extract:image`. They act on deployed or shared services.
- Tests and development use only the local services; never point `DATABASE_URL` or the search
  variables at a shared server.
- Provider-backed runs cost money and are opt-in. Some `eval:*` commands call paid providers or act on
  a running service, so read a command's script and flags before you run it; a factory run never runs
  them. Offline tests use the fake language-model provider.
- Fixtures under `fixtures/` are generated: rebuild them with `pnpm fixtures:build` and `pnpm fixtures:build-ui`, never by hand.
- Secrets live in ignored dotenv files; list new variable names with empty values in `.env.example`.
- The product name changed but directory, package, database and storage-key names did not; keep them.
