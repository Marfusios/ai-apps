# Plan format

This file is the authority for the format of an epic's `PLAN.md`: the `factory-plan` skill writes
plans in it, and the plan linter and the dispatcher that splits a plan into step issues follow it.
`factory/plan.py` is the one implementation of the format, and `scripts/check_repo.py` runs it on
every `PLAN.md`, so a plan that passes the checker is a plan the split can use.

A plan lives at `apps/<app>/docs/epics/<directory>/PLAN.md`, beside the epic's `DESIGN.md`. The
directory's name is `<issue number>-<slug>`, at most 100 characters in all. The number is the
epic's issue number without leading zeros. The slug is lower-case ASCII letters and digits in
words joined by single hyphens, with no hyphen at either end.

A plan starts with a title, the epic's issue number and a short overview:

```markdown
# Plan: <epic title>

Epic: #<issue number>

## Overview

<a few sentences: what the steps build, in what order, and why that order>
```

Then comes one section per step, each with exactly this shape:

```markdown
## S<n>: <title>

- **Depends on:** none
- **Risk:** low
- **Scope:** <the modules or directories this step may touch>

### Acceptance criteria

- <an observable behaviour, checkable by a test or a command>

### Verification

- `<a command that proves the step, run from the app directory>`
```

## Example

A complete plan of two steps; a test of the parser reads this block and requires that it has no
problem.

```markdown
# Plan: Save searches

Epic: #12

## Overview

Two steps build saved searches from the inside out: S1 stores them, S2 shows them.

## S1: Store searches

- **Depends on:** none
- **Risk:** low
- **Scope:** apps/demo/src/store

### Acceptance criteria

- A saved search can be read back by its name.
- Saving a search under a name that exists replaces it.

### Verification

- `make check`

## S2: Show searches

- **Depends on:** S1
- **Risk:** medium
- **Scope:** apps/demo/src/ui

### Acceptance criteria

- The saved searches are listed by name.
- An empty list says that nothing is saved.

### Verification

- `make check`
- `make test`
```

## Rules

- Identifiers are `S` followed by a positive integer without leading zeros, at most four digits:
  `S1`, `S2`, ... in strictly increasing order, with no gaps in a new plan.
- The number after `Epic: #` is the epic's issue number, the same as in the directory name.
- An identifier never changes once its step has an issue. A removed step's identifier is not
  reused, so its number stays a gap, and a step added later takes the next unused number.
- A plan has 1 to 30 steps. A step's title has 1 to 120 printable characters, and the plan's title
  1 to 300 characters. A step section, from its heading to the line before the next level-2
  heading, has at most 20,000 characters, and the file at most 200,000 bytes.
- `Depends on` is `none` or a comma-separated list of identifiers of steps earlier in this plan,
  such as `S1, S3`, without repeats. A step never names itself or a step after it.
- `Risk` is `low`, `medium` or `high`.
- A step holds exactly the two level-3 sections shown, once each and in that order, and no other
  heading of level 3 or deeper.
- The three fields appear in the order shown, on three consecutive lines, each on one line, and
  none is empty.
- Every step has at least one acceptance criterion and at least one verification command, each a
  list item; a verification item is one command in one pair of backticks, with no backtick inside
  it. Each list item is a single line.
- A step section holds nothing else: its heading, its three fields, its two sub-headings, their list
  items and blank lines. No paragraph, no wrapped or nested list item and no other line is allowed,
  so free text cannot hide in a step.
- `none` is written in lower case.
- Each step is one pull request that leaves `main` working: the app's checks pass after it merges.
- The Overview holds at least one line that is not blank and no heading of level 1 or 2, so it has
  no subsection such as `## Order` or `# Notes`. A heading of level 3 or deeper in the Overview is
  plain text to the parser. The first level-2 heading after `## Overview` ends the Overview, and
  from there on every level-2 heading must be a step heading. A level-1 heading appears only as
  the title on the first line.
- No line is a code fence: three or more backticks or tildes, after up to three spaces, either at
  the start of the line or after any run of quote and list markers (each marker with up to three
  spaces before it). A quote marker is `>`, which may be followed by one more space or tab before
  those spaces are counted; a list marker is `-`, `*` or `+`, or one to nine digits and `.` or `)`,
  followed by a space or a tab. After a marker a tab counts as a space, so `>` and a tab, or `>` and
  four spaces, before the fence is refused. A fence in the middle of a line is plain text.
- No `<!--` appears anywhere, because an HTML comment hides text from the rendered page that every
  reader of the file still sees. For the same reason a line of the Overview does not start an HTML
  block (after up to three spaces, `<` and a letter, `/`, `!` or `?`) and is not a link reference
  definition: a line that, after up to three spaces, starts with `[` and holds `]:` anywhere after
  it is refused, unless the first `]` is directly followed by `(` (an inline link followed by a
  colon and more text stays accepted; so does a line like `[1] first`). Inline HTML inside a list
  item, and `a < b` or `[a link](https://example.com)` in a sentence, are allowed.
- No line holds a lone surrogate, a line or paragraph separator (U+2028, U+2029), a bidirectional
  override or isolate (U+202A to U+202E, U+2066 to U+2069), or a control character other than tab.
- The file is at most 200,000 bytes and valid UTF-8. A leading byte order mark is dropped, once.
  The linter reads the new file and the base file the same way, so a file that the split cannot
  read is a file the linter refuses.

### How the parser reads what the rules leave open

- A line ends at LF, CRLF or a lone CR. A line is blank when it holds only spaces and tabs, and a
  line's trailing spaces and tabs do not count. Any number of blank lines may stand between two
  sections or lines, and before the title.
- The title, the `Epic:` line and the `## Overview` heading are the first three lines that are not
  blank, in that order. Text between them is a problem.
- Headings, fields and list items start in the first column. A heading with one to three leading
  spaces still counts as a heading, so it must be a step heading. An indented list item, a tab in
  place of a space, or an item with two spaces after its dash is not a list item.
- The title line is `# Plan: <title>` with exactly one space after the colon and none before the
  title, as the `Epic:` line is `Epic: #<n>` with one space. A step heading is
  `## S<n>: <title>` with one space after the colon. In a field, one space follows
  the closing `**` and the value does not start with a space.
- A title, the plan's and a step's, has no closing run of `#` after a space (`## S2: Title ##`),
  which Markdown would hide from the rendered heading. A `#` inside a word, such as `C#`, is text.
- The three fields are consecutive lines: a blank line between two of them is a problem. Blank lines
  may stand between the heading and the first field, and between sub-headings and list items.
- A verification command has no space at either end of its backticks.
- In the Overview a line of only `=` or only `-` characters is a problem, since it would turn the
  line above it into a heading.
- A step's text, whose SHA-256 is its digest, is its section as the parser reads lines (LF line
  ends, no trailing spaces or tabs) up to the last line that is not blank. Any other change to a
  step, a blank line between its lines included, changes the digest.
- A problem is one fixed sentence with a line number. It never quotes the plan. At most 100 problems
  are reported, in line order, followed by one problem of line 0 that says more were left out.
- A plan with any problem has no steps for a program to use: the parser gives the problems alone, so
  a step is acted on only from a plan that passed every rule.

## Changing a plan

The linter also judges a change to a plan against the plan on the base branch:

- A new plan, whose file the base does not have, numbers its steps `S1`, `S2`, ... without gaps.
- An identifier that the base does not have is greater than every identifier the base has. A step
  added later takes the next unused number, and a removed identifier is not reused. A rename reads
  as a removal and an addition, and the addition takes a new number. A step may be removed.

Every step of the base is taken to have an issue, since a plan on `main` is split on the next poll;
that is how "an identifier never changes once its step has an issue" is checked without GitHub.
The base counts by its valid step headings, even when it has other problems: a plan that the
`plan-invalid` notice asks a person to repair is still the plan the identifiers are judged against.
A base that is not a readable file (too large or not UTF-8), or that has no valid step heading,
gives no identifiers, and then only the problems of the new file are reported.

The check cannot see these cases, and a person reviewing a plan change has to:

- The removal of the highest identifier has merged: the base no longer knows it, so a later change
  can reuse it unseen. The split then finds the identifier's old issue, which it closed as not
  planned, and leaves it alone; the step shows as closed, and a step that depends on it waits with
  `step-blocked`.
- The base has no readable step heading, or is not a readable file, so every identifier looks new.
- A step is renamed or has its text changed while keeping its number, which is allowed: the split
  tells a person when a step already in progress changed.

A plan on `main` may have gaps, which is why the gap rule applies only to a new plan.
