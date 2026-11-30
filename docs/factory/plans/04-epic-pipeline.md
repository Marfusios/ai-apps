# Epic Pipeline Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A trusted person labels an issue `factory:epic`, and the factory carries it through a design pull request, a plan pull request, one step issue per plan step with a checklist on the epic, one pull request per step in plan order, and a summary once every step is closed. A person merges each pull request; each one has the life build step 3 gave pull requests.

**Architecture:** The same three parts take on the epic. The snapshot reads epics, the pull requests of their design and plan branches, their sub-issues and the head of `main`; the dispatcher reads the epic's `PLAN.md` at that head from its own mirror, with git, as data. The pure decision function derives each epic's phase (design, plan, steps) from what GitHub shows, and gains the rows of an epic and of a step issue; the rows of a pull request's life apply unchanged to design, plan and step pull requests. One parser of the plan format, `factory/plan.py`, serves the linter in CI, the agent's finish check, the dispatcher's bundle check and the split. The split is an idempotent sync: the decision function plans it as a list of writes, and the new `factory/split.py` makes each write after a fresh read that shows it is still needed.

**Tech Stack:** The Python standard library as before, git as data in the dispatcher's own mirror, and the GitHub REST API: issues, sub-issues, pull requests and git refs. No new workflow, no new dependency.

**Spec:** [docs/factory/DESIGN.md](../DESIGN.md), build step 4 (sections 6.1, 6.2, 6.4, 6.5, 6.6, 7, 9, 10, 11, 14 and 15), [factory/PLAN_FORMAT.md](../../../factory/PLAN_FORMAT.md) and [factory/AGENT_CONTRACT.md](../../../factory/AGENT_CONTRACT.md). This plan extends "How a pull request moves" in [03-checks-and-review.md](03-checks-and-review.md), which is the specification of a pull request's life as built; plan 2 is [02-fix-pipeline.md](02-fix-pipeline.md). Both plans' "As built" sections list what their tasks got wrong.

## Global Constraints

- Everything in the Global Constraints of plans 2 and 3 still binds: Python 3.11 or newer, standard library only, offline tests on Linux and Windows with `-W error` clean, `scripts/check_repo.py` passing, no secret, host path or untrusted text in a log line or an exception message, and the dispatcher never running anything from a directory the runner or an agent could have written.
- The dispatcher reads the repository's files only from its own mirror, with `git ls-tree` and `git cat-file` on a full commit id of `main`, and only as data. It runs nothing it reads.
- Text taken from `PLAN.md`, from an epic or from a step's title passes through `factory.compose`, and so through `textsafe.neutralise` or `textsafe.single_line`, exactly once before GitHub shows it. A person approving a plan did not review it as text that GitHub renders with side effects. Plan text reaches an agent only quoted line by line under a heading the dispatcher writes.
- One parser: `factory/plan.py` is the only code that reads the plan format. The linter, the finish check, the bundle check and the split call it; a plan the linter passes is a plan the split can use.
- No new state. An epic's phase and its steps' standing are derived on every poll from what GitHub shows and from `main` in the mirror. The spool's job directories stay the dispatcher's only local memory.
- The split makes every write after a fresh read that shows the write is still needed, makes at most `MAX_SYNC_WRITES` writes in one poll, and is safe to interrupt after any write and to repeat.
- Fixtures build markers, step issue bodies, notices and run comments through `factory.compose`, never by hand. Plan 3's costliest defect came from fixtures that wrote markers production never writes.
- One job at a time, as before. The dispatcher never merges, never approves and never closes an epic; it closes a step issue only through the split's writes 2, 4 and 5.
- Work on the branch `factory-epic-pipeline`. Commit messages are one plain sentence, with no prefix and no attribution. The branch merges as a whole (After the tasks).

## Review Focus

1. **Plan text that acts on GitHub**: a `PLAN.md` whose titles, scopes, criteria or commands hold mentions, closing keywords, issue references, task boxes, images, a planted `<!-- factory:v1` marker or a level-2 heading must notify, close, link and render nothing in a step issue, the epic's checklist, the summary or a notice, and must not pass for the dispatcher's structure in `context.md`. Tests in Tasks 1, 3 and 4.
2. **A step that is not the factory's**: a stranger's issue with a copied `factory:step` label, a person's issue relabelled, a copied step marker, a step issue of another epic attached here, a step whose identifier is not in the plan on `main`: none starts a run. Tests in Tasks 5 and 9.
3. **The split interrupted or repeated**: interrupted after each write, decided twice, given a `PLAN.md` that changed between the decision and the write, or racing a person who edits the epic's body: no step gets two issues for long, no person's text outside the checklist changes, nothing is written for a plan the decision did not see. Tests in Task 10.
4. **A phase read from the wrong comments**: a marker of the design phase must not steer the plan phase, a run on a design pull request that merged while it ran must not restart the design, and the summary is posted once. Tests in Tasks 8 and 9.
5. **Work started on a plan `main` does not have**: a mirror that lags, a plan pull request whose merge commit is not yet in `main`'s history, a step started before the steps it depends on merged, and a design run for an app that does not exist yet. Tests in Tasks 6, 9 and 11.
6. **The linter and the split disagreeing**: the same function judges a plan in CI, in the finish check, in the bundle check and in the split. Tests in Tasks 1, 2 and 7.

## Decisions this plan makes

The design leaves these open. Each is decided here with its reason, so that the controller can overrule any of them before the build.

1. **Work branches, links and closing.** The work branches are `factory/design-<epic>`, `factory/plan-<epic>` and `factory/step-<step issue>`; `factory/fix-<issue>` stays. The branch links a pull request to its unit of work, as today, and a job id names that unit's issue. A step pull request's body starts with `Closes #<step issue>`, then the line `Step S<n> of the plan for #<epic>.`. A design pull request's body starts with `Design for #<epic>. Merging it does not close the epic.` and a plan pull request's with `Plan for #<epic>. Merging it splits the plan into step issues and does not close the epic.`: a plain reference links the pull request in the epic's timeline without closing it. Why: keyed by the issue that is the unit of work, the job id, the branch, `Closes` and the commit-message rule (`#<issue>`) all name the same issue, and the code keyed by issue number keeps working.
2. **What the snapshot reads, and where the plan comes from.** The snapshot lists open and closed `factory:epic` issues; for each open epic it reads its events, its comments and the pull requests of its design and plan branches, and in the steps phase its sub-issues, one page of 100; for each step issue its pull requests and, while it is open, its comments; last, `main`'s head from `GET /git/ref/heads/main`. `PLAN.md` is read from the mirror at that head. The mirror is fetched in a poll only when it lacks that commit, and the plan counts as not visible while the merged plan pull request's merge commit is not an ancestor of that head in the mirror, so a poll that sees the merge before `main` shows it waits instead of reporting a missing plan. A plan holds at most 30 steps, so an epic costs about 6 requests plus 2 per step in a poll, nearly all answered 304, which costs nothing against the rate limit. Why: GitHub answers an unchanged list with 304 for free, git reads of the mirror cost no request, and the ancestor test turns every lag into a wait.
3. **Phases from merges, and a stream per phase.** An epic is in the design phase until a pull request of its design branch is merged, in the plan phase until one of its plan branch is merged, and in the steps phase after that. Each phase reads the epic's comments written strictly after the previous phase's merge (`created_at` after `merged_at`, both GitHub's times), with its own open pull request; "the marker" of plan 3 is read in that view. Why: a merge is visible to every poll, so a restart derives the same phase, and markers written for the design cannot start, restart or settle the plan.
4. **Where comments and markers go.** The design and plan runs comment on the epic, and so do the notices of the epic: `untrusted-author`, `needs-app`, `pr-closed`, `plan-invalid`, `step-blocked` and the summary. Step runs comment on the step issue; fix and revise runs, the hand-off and `fix-rounds-exhausted` on the pull request they work on; `step-changed` on the step's open pull request, else on the step issue. A step issue with its pull request is a unit of its own with its own stream. The epic learns about its steps from issue state (open, closed, how closed), from the step's merged pull request and from the step marker in the issue body the bot wrote; it reads no marker in a step's comments. Whether a step has started is the step's own question, answered from its own stream and the jobs. Why: one stream per unit keeps every rule of plan 3 valid unchanged, and issue state is the record a person also sees.
5. **Who may trigger what.** An epic counts when a trusted person applied `factory:epic`, per the timeline, as a small change does. A step issue counts, and its trigger is its epic's trigger actor, only when all of these hold: it was created by the bot (its author's numeric id), it carries `factory:step`, it is a sub-issue of a counting open epic, and its body holds the bot's step marker naming that epic. It may start a run only when its identifier is a step of the plan on `main`. An issue labelled both `factory:epic` and `factory:fix` is an epic; a step issue is never read as a small change or an epic. Why: being able to open an issue or apply a label is not enough, and each condition is one that only the bot or a person with write access can meet.
6. **The context of each run.** A design run's `context.md` is today's context of the epic: its title and body when its author is trusted, and the trusted comments of its stream. A plan run's adds the section `## Merged design` naming the design's path on `main`. A step run's starts with the step's own section from `PLAN.md` on `main` at the run's start, the plan's overview and the documents' paths, then the trusted comments of the step's stream; a fix or revise run on a step's pull request gets the same lead before its own sections. The step's text is the task, and it is still quoted line by line under a heading the dispatcher writes; the parser refuses HTML comments and code fences in a plan, so no marker or hidden block can ride along. `job.json` carries `epic`, `step_id` and, for a step, the title `S<n>: <title>` from the plan; `request.json` gains `epic` and `step_id`. Why: the plan on `main` is the authority, and quoting keeps a planted heading from reading as the dispatcher's own.
7. **What each stage returns, and what is checked.** Results keep today's shape. A design branch's commits may change only `apps/README.md`, the app's own `AGENTS.md`, `README.md`, `factory.toml` and `.env.example`, and files under `apps/<app>/docs/`; they may change no `PLAN.md`, and must leave one directory `apps/<app>/docs/epics/<epic>-<slug>/` holding `DESIGN.md`. A plan branch's commits may change exactly `PLAN.md` in that directory, beside its `DESIGN.md`, and the plan must pass the parser and the rules of a change against its base version. Both rules apply to every run on that branch, fix and revise runs included, in the bundle check and in the finish check. A step adds nothing to today's checks. Why: a pull request's branch says what it is for, and the scope is what makes the document review of that branch honest.
8. **The split's writes.** In this order: create a missing step issue (title `S<n>: <title>`, a body that says it mirrors the plan and links the epic and `PLAN.md`, the label `factory:step`), then attach it to the epic with the new issue's `id`; close a duplicate step issue as not planned; rewrite the title and body of a step not yet started; close a removed step not yet started as not planned; close an open step whose pull request merged as completed; rewrite the epic's checklist section. A step issue is matched to a step on a repeat by the bot's marker in its body (epic, identifier, digest), checked together with the author's id. "Not started" means open, labelled, no live or settling job, no run marker in its stream and no pull request from its branch; "in progress" means open, labelled and started. When the text of a step in progress changed or the step was removed, the step's own rows post `step-changed` once per new digest and set `status:needs-human` on the step issue. Why: each write either is skipped by its fresh read or has the same effect again, and nothing a person may be reviewing changes under them.
9. **Done.** When every step of the plan has a step issue and every step issue of the epic is closed, the epic gets one summary comment (a fixed text and a list built from data: identifier, neutralised title, step issue, pull request and whether it merged) and `status:done`. The dispatcher does not close the epic. Why: closing is a person's statement that the epic's "How we will know it works" holds, the counterpart of a merge, and a person may still merge plan changes that add steps.
10. **Configuration.** New stages in `factory/config.toml`: `[stages.design]` (`opus`, 60 minutes, 200 turns), `[stages.plan]` (`opus`, 45, 150) and `[stages.step]` (`opus`, 90, 300). The labels already exist in the configuration; the code names them as constants that a test ties to `config.toml`. Nothing in `factory/deploy/` changes, no environment variable is added, and the host guide gains the operating section for epics and one line in "Updating". Why: the stages need their limits, and everything else the epic track needs is already deployed.
11. **Documents and skills.** The last task updates the design (build order, section 6.2 as built), the host guide's operating section, the contract's sections on the `design`, `plan` and `step` stages, the three skills, the README's status table, steering table and epic section, and the epic issue form; `factory/PLAN_FORMAT.md` changes in Task 1 with the parser's added rules. Why: documents change with the code, and the format's authority must name the rules its parser applies.
12. **The rehearsal.** One small real epic on AirCase: "Copy a case reference for lesson material", a plain-text reference (case number, date, place, aircraft, report link, AirCase link, data snapshot) copied from the case page and, for every compared case, from the Compare page, in about three steps, all offline (`pnpm typecheck && pnpm lint && pnpm test`). Why: it serves the flight instructors the app's README names, needs no service, and its steps are small enough to watch every stage of the pipeline.
13. **The epic's app.** An epic's app is the last trusted `app: <name>` line, else, when the epic's author is trusted, the App field of the epic form; there is no "only app" fallback. In the design phase the name may be one that is not a directory yet (a new app), as long as it is a valid kebab-case name of at most 64 characters; from the plan phase on it must exist on `main`. A step's app is its epic's. Why: an epic may create an app, so guessing the only one would design the wrong app.
14. **The document review for design and plan branches.** The review workflow uses the document prompt for a pull request whose head branch is `factory/design-<n>` or `factory/plan-<n>`, as well as when every changed file lies under `apps/<app>/docs/epics/`. Why: a design pull request also updates the app's `AGENTS.md`, and for a new app adds its scaffold, so the path rule alone gives nearly every design the code prompt; decision 7 limits those branches to documents, and only people with write access can create such a branch (the accepted risk of branch writers in the design's section 7).
15. **Rules the parser adds to the format.** At most 30 steps, a step title of at most 120 characters, a step section of at most 20,000 characters and a file of at most 200,000 bytes; no code fence, no HTML comment and no control character but tab anywhere; nothing in a step section but its heading, its three fields, its two sub-headings, their list items and blank lines; and the identifier rules as the linter applies them against the base version. Why: each bounds what the dispatcher reads per poll and posts per step, or closes a way for text to hide from a reviewer.

## File Structure

```text
factory/plan.py                    the plan format: parse, digests, the rules of a change (pure, total)
factory/epics.py                   an epic's phase and documents, its steps' standing, the split's writes, the scope of design and plan branches (pure)
factory/split.py                   the split and the summary on GitHub, each write after a fresh read
factory/PLAN_FORMAT.md             + the rules the parser adds
factory/config.toml, config.py     + [stages.design], [stages.plan], [stages.step]
factory/snapshot.py                + epics, their design and plan pull requests, step issues, main's head; branch names per kind
factory/gitops.py                  + files and trees of a commit read as data; MirrorReader
factory/jobs.py                    + stages design, plan and step; the epic's app; a step's context; epic and step_id in the job files
factory/compose.py                 + pull request leads, step issue titles and bodies, the checklist, the summary, three notices
factory/decide.py                  + the rows of an epic and of a step issue; SyncSteps, FinishEpic
factory/bundle_check.py            + the scope and documents of design and plan branches
factory/publish.py                 + branch, lead, stage label and status by kind; notices with a digest
factory/dispatcher.py              + documents from the mirror; starting design, plan and step runs; applying the split
factory/runner.py                  + a design run for an app that does not exist yet
.claude/hooks/finish_check.py      + the scope of design and plan branches; the plan's base for the checker
scripts/check_repo.py              + every PLAN.md, and with --plan-base the rules of a change
.github/workflows/checks.yml       + the plan's base on pull requests
.github/workflows/review.yml       + the document prompt for design and plan branches
factory/tests/                     test_plan.py, test_epics.py, test_split.py, and additions to the existing modules
```

Changed documents, in Task 12: `docs/factory/DESIGN.md`, `docs/factory/HOST_SETUP.md`, `factory/AGENT_CONTRACT.md`, `README.md`, `.github/ISSUE_TEMPLATE/epic.yml`, the skills `factory-design`, `factory-plan` and `factory-implement`.

## How an epic moves

This section extends "How a pull request moves" in plan 3 and does not repeat it. Where it says nothing, plan 3's rules hold within each unit of work.

### Units of work

A unit of work is an issue with its own stream of comments, its own work branch and its own pull requests. Each unit is decided on its own, as each issue was before.

| Unit | Its issue | Work branch | Its stream | First stage | Working status |
| --- | --- | --- | --- | --- | --- |
| Small change | the `factory:fix` issue | `factory/fix-<issue>` | the issue and its open pull request | `fix_issue` | `status:building` |
| Epic, design phase | the epic | `factory/design-<epic>` | the epic and its open design pull request | `design` | `status:design` |
| Epic, plan phase | the epic | `factory/plan-<epic>` | the epic's comments written after the design merged, and its open plan pull request | `plan` | `status:plan` |
| Epic, steps phase | the epic | none | the epic's comments written after the plan merged | none | `status:building` |
| Step | the step issue | `factory/step-<step issue>` | the step issue and its open pull request | `step` | `status:building` |

The first stage is what a unit starts when it has no marker, and what a trusted reply or `/factory retry` restarts after a marker that is not of a `fix` or `revise` run. The working status is what the unit shows while a job of it lives, while its pull request is open, and at a start. "The marker" of plan 3 is read in the unit's stream, and every rule of plan 3 holds within it: a person's asks measured against the newest revise job, fix rounds read from the marker, the hand-off once per head.

### The phase of an epic

The snapshot gives an epic its design pull request and its plan pull request: of all pull requests from the branch, the merged one when one is merged, else the newest.

| Phase | When | The epic's current pull request |
| --- | --- | --- |
| design | the design pull request is not merged, or there is none | the design pull request |
| plan | the design pull request is merged, and the plan pull request is not merged or there is none | the plan pull request |
| steps | the plan pull request is merged | none |

Details that decide ties:

- A phase's view of the stream holds the comments of the epic and of its open current pull request whose `created_at` is strictly later than the `merged_at` of the previous phase's pull request; the design phase's view is the whole stream. Both times are GitHub's, parsed strictly as `YYYY-MM-DDTHH:MM:SSZ`. A `merged_at` that does not parse leaves the epic without actions for the poll, and the log says so.
- The view decides the rows. The whole stream still goes into a run's context, still answers "is there a trusted comment at all" for the `untrusted-author` row, and is still where a settling job's marker and a usage limit are looked for.
- A phase never goes back: a merged design or plan pull request stays merged. After a merge, a person changes the document by merging a change to it on `main`; for the plan that is a plan change (below).
- `Issue.pull_request` of an epic is its current pull request, so the rows of a pull request's life, the publisher's notices and its stream work as for a small change.

### An epic in the design and plan phases

The rows of plan 2's "How an issue moves" and plan 3's "How a pull request moves" apply, with these differences, and the first row that applies wins:

| Situation | Action |
| --- | --- |
| a job of the epic is finished | `PublishRun` |
| a job of the epic is queued or running | the phase's working status |
| a job of the epic closed moments ago has no marker in the stream yet | nothing (settling, as today) |
| no marker in the view, and the current pull request is open | nothing |
| no marker in the view, the epic's author is not trusted, and no trusted comment in the whole stream | notice `untrusted-author`, `status:needs-human` |
| no marker in the view otherwise | wants to start the phase's stage |
| the current pull request is open | the table of plan 3, read against the marker of the view |
| the marker is `needs_input`, with a trusted comment after it | wants to start the phase's stage, or the marker's stage for a `fix` or `revise` run |
| the marker is a failure, with a trusted `/factory retry` after it | the same |
| the marker is `usage_limit` and its time has come | the same (a `fix` run keeps its round) |
| the marker is a question or a failure, unanswered | `status:needs-human` |
| the marker is `usage_limit`, its time ahead | `status:queued` |
| the marker is `done` or the hand-off, and the current pull request is open | the phase's working status |
| the marker is `done`, and the current pull request is closed without merging | notice `pr-closed`, `status:needs-human`; `/factory retry` starts the phase's stage from the work branch, which opens a new pull request |
| anything else | nothing |

A merged current pull request never appears here: it moves the epic into the next phase. A start goes through today's rules 5 to 7: the app (design: `choose_epic_app` with `new_app=True`; plan: `new_app=False`; none gives the notice `needs-app`), `factory:pause` on the epic, halt, one job at a time, a usage limit and a settling job; a start sets the phase's working status, and a held-back start `status:queued`.

### An epic in the steps phase

Each row adds its actions; a row marked "stop" ends the list for this poll.

| Situation | Action |
| --- | --- |
| the epic has no app (`choose_epic_app`, `new_app=False`) | notice `needs-app` unless it is the newest marker of the view; `status:needs-human`; stop |
| the plan is not visible: `main`'s head is not in the mirror, or the plan pull request's merge commit is not an ancestor of it | nothing; stop |
| `PLAN.md` on `main` is missing, lies in no or in several epic directories, or has problems | notice `plan-invalid` unless it is the newest marker of the view; `status:needs-human`; stop |
| the split has writes to make | `SyncSteps` with them; no step of the epic starts this poll |
| every step of the plan has a step issue and every step issue of the epic is closed | `FinishEpic` unless the view holds a summary for the same steps; `status:done`; stop |
| the next step is not started and has a dependency that is dropped | notice `step-blocked` unless it is the newest marker of the view; `status:needs-human`; stop |
| otherwise | `status:building` |

The notices of this phase answer no reply and no retry: each clears when the situation that caused it changes, such as a merge to `PLAN.md` or a step issue reopened.

### The step issues of an epic

The step issue of step `S<n>` of epic `E` is a sub-issue of `E` that the bot created (its author's numeric id) and whose body holds the bot's marker `{"kind": "step", "epic": E, "step": "S<n>", "digest": ...}`. When several issues qualify, the lowest number is the step's issue and the others are duplicates. Its standing:

| Standing | When |
| --- | --- |
| not started | open, carries `factory:step`, and has no live or settling job, no run marker in its stream and no pull request from its branch |
| in progress | open, carries `factory:step`, and not "not started" |
| taken over | open without `factory:step`: a person has it. No run starts for it, the split writes nothing to it, and it counts as open |
| finished | closed, and its pull request is merged |
| dropped | closed, and its pull request is not merged or there is none, whoever closed it and for whatever reason |

The **next step** is the first step in plan order whose step issue is open. It **may start** when it is not started, the split has no writes to make, every step before it in the plan is closed, every step in its `Depends on` is finished, and the plan on `main` is valid and visible; then today's rules for starts apply: `factory:pause` on the step issue or on its epic, halt, one job at a time, a usage limit and a settling job each hold it back with `status:queued`. A step that has started needs only its identifier in the plan on `main` and the rules for starts to start again, after a reply or a retry. A step that is neither started nor next carries no status label.

### A step issue

The first row that applies wins:

| Situation | Action |
| --- | --- |
| it does not count (decision 5) | nothing; its jobs close by rule 1 |
| a job of it is finished, queued, running or settling | as today |
| its pull request is merged | `status:done`; the split closes the issue when it is still open |
| it is in progress, its digest in the plan on `main` is not the one in its body marker (or the step is no longer in the plan, digest `plan.REMOVED`), and its stream holds no `step-changed` notice with that digest | notice `step-changed` with the digest, on its open pull request or else on the issue; `status:needs-human` |
| it is not started | wants to start `step` when it may start; otherwise nothing |
| otherwise | the rows of a small change, with `step` as the first stage and no `untrusted-author` row |

After `step-changed`, a trusted reply restarts `step` on the step's branch with the step's text from `main`: that is how a person says "build the new text". A step removed from the plan does not start again; a person closes its issue and its pull request.

### The split's writes

The decision function plans the writes in this order; the splitter makes them in the same order, each after its fresh read, and skips a write whose fresh read shows it is no longer needed. Before the first write, the splitter reads `main`'s head and the digest of `PLAN.md` at it from the mirror; when the digest is not the one the decision saw, it writes nothing and the next poll decides again.

| # | Write | Planned when | Fresh read before it | Request |
| --- | --- | --- | --- | --- |
| 1 | create | a step of the plan has no step issue | the epic's sub-issues show none for the step; the open `factory:step` issues show none of the bot's that names the step and is not attached (if one does, only the attach is made) | `POST /issues` with `title`, `body`, `labels: ["factory:step"]`, then `POST /issues/<epic>/sub_issues` with `{"sub_issue_id": <the new issue's id>}` |
| 2 | close a duplicate | a step has several step issues: each higher-numbered one that is not started | the issue is open and not started | `PATCH /issues/<n>` with `{"state": "closed", "state_reason": "not_planned"}` |
| 3 | rewrite | a not-started step issue whose title or body is not what the split writes for its step | the issue is open and not started, and its text still differs | `PATCH /issues/<n>` with `title` and `body` |
| 4 | close a removed step | a not-started step issue whose step is no longer in the plan | the issue is open and not started | `PATCH /issues/<n>` with `{"state": "closed", "state_reason": "not_planned"}` |
| 5 | close a finished step | an open step issue whose pull request is merged | its pull request is merged and the issue is open | `PATCH /issues/<n>` with `{"state": "closed", "state_reason": "completed"}` |
| 6 | the checklist | the epic body's checklist section is not the one the split writes | the epic's body read now | `PATCH /issues/<epic>` with `body` |

"Not started" in a fresh read: the issue is open, its comments hold no run marker of the bot, and GitHub lists no pull request from its branch. A live job is not visible to the splitter, which is why the decision's own judgement, which sees the jobs, is the first condition of every write it plans. At most `MAX_SYNC_WRITES` (10) requests that write are made in one poll; the next poll plans the rest. A create that is interrupted after `POST /issues` leaves an open step issue that is not attached; the next sync finds it among the open `factory:step` issues and attaches it. Two issues for one step, which a lost answer to a create can still cause, are closed down to one by write 2.

### Plan changes on `main`

A person changes a plan mid-epic by merging a change to `PLAN.md`. On every poll the split compares the plan on `main` with the step issues:

| Change | A step not started | A step in progress | A step finished or dropped |
| --- | --- | --- | --- |
| a step added | its issue is created and attached, and the checklist gains it | | |
| a step's text changed (title, fields, criteria, commands, dependencies) | its title and body are rewritten | `step-changed` and `status:needs-human` on the step; a reply builds the new text | left alone |
| a step removed | closed as not planned | `step-changed` with the digest `plan.REMOVED`; a person closes it | left alone |
| the plan made invalid or deleted | nothing is written; `plan-invalid` on the epic; no step starts | its pull request's life goes on; it does not start again until the plan is valid | left alone |
| an identifier renamed or reused | refused by the linter in CI; when merged anyway, a renamed step is a removed step and a new one, and a reused identifier finds its old, closed issue and is shown closed | | |

The next step is always computed from the plan on `main`, so changed dependencies take effect at once.

### Signals at each point

| Signal | Epic, design or plan phase | Epic, steps phase | Step issue |
| --- | --- | --- | --- |
| A trusted reply after a question | the stage that asked starts again | nothing: no notice of this phase asks a question | the stage that asked starts again |
| `/factory retry` after a failure, `pr-closed` or `fix-rounds-exhausted` | that stage starts again (`fix` at round 1, and only while a check of the head fails: plan 3's table) | starts nothing | that stage starts again, a `fix` run as on the left |
| `factory:pause` on the epic | no new run of the epic | no new run of any of its steps | no new run |
| `factory:pause` on a step issue | | | no new run of that step |
| `factory:halt` on any open issue | no new run anywhere | no new run anywhere | no new run anywhere |
| Removing `factory:epic`, or closing the epic | the epic and its step issues leave the factory: queued and finished jobs close, a running job is not published, status labels stay | the same | the same |
| A person closes a step issue | | it counts as closed for done; its dependents wait with `step-blocked` | finished when its pull request is merged, else dropped |
| A person removes `factory:step` | | the step counts as open until it is closed | taken over: no runs, no writes |
| A person reopens a dropped step issue | | it is open again, and its own rows decide | as for any step that has started |

Pause and halt hold back runs only. The split, the notices, the hand-offs, the summary and the status labels go on, as plan 3's "As built" says of hand-offs and notices: they only follow from what a person merged or wrote.

### More rulings

- **Where comments and markers go** is decision 4. A design or plan run's comment is on the epic; a fix or revise run's on the pull request it worked on.
- **A run on a pull request that merged while it ran** is published on that pull request, and when GitHub no longer shows that pull request open, the publisher sets no status label: the epic has moved on, and the next poll sets its status. Its comment is not in the epic's stream, so the epic waits as settling for up to the settle window (ten minutes) before the next phase starts.
- **A closed epic** keeps `status:done` when it has it and otherwise loses its status label; its step issues leave the snapshot, so their jobs close. A closed step issue follows today's rule 2: `status:done` when its pull request is merged, else no status.
- **An epic that cannot be read** in a poll gets no actions, as an issue today. Its step issues are not listed that poll, so rule 1 closes no job for an issue that the snapshot does not hold while an epic is unreadable.
- **The checklist section** is the text from the last `<!-- factory:steps:begin -->` that precedes the first `<!-- factory:steps:end -->`, to that end marker, both included. (With one begin marker before the end marker this is the first begin marker; with a stray begin marker a person left, starting at the first one would make the next write swallow the person's text between the markers.) Without both, in that order, the section is appended at the end of the body. Every byte outside it, line endings included, is kept as it is, taken from the body as GitHub gives it at the write, not as the poll saw it. GitHub's issue update takes no precondition, so a person's edit that lands between that read and the write, a window of one request, is lost: an accepted risk, kept small by writing the checklist only when it changes.
- **Statuses of an epic**: `status:design` and `status:plan` from a start until the phase's pull request merges, also while a person reviews it; `status:building` in the steps phase; `status:needs-human` and `status:queued` as today; `status:done` once every step is closed.

### Rulings made during the build

These came out of the reviews of Tasks 1 to 5. They bind the tasks named, and override a task's text where they differ.

- **The parser's interface (Task 1, as built).** `lint_change(data: bytes, *, epic: int, base: bytes | None)` takes bytes for the plan and for its base, and applies the rules of the file itself (size, UTF-8, a leading byte order mark) to both; `parse(text)` applies them too. `Plan.steps` is empty whenever the plan has a problem: a caller that needs a step checks `ok` first, and a plan that is not `ok` gives it nothing to act on. Problems are capped at `plan.MAX_PROBLEMS`. Rule 19 is judged against the base's readable step headings even when the base has other problems. Rule 20: in the Overview, no line starts an HTML block or is a link reference definition. Tasks 2 and 7 pass bytes read from git or from disk and do no decoding of their own.
- **An epic's app (Task 3, as built).** An `app:` line counts only in a trusted person's comment, as for a small change. In the body, only the form's App field names the app.
- **`context(lead=)` and `step_lead` raise `ValueError`** for a lead that cannot fit and for a step whose identifier is not one. The dispatcher's loop does not handle `ValueError`, so Tasks 9 and 11 give them only a step of a plan that is `ok`, and Task 11 treats a `ValueError` from building a job's files as a failed action of that poll.
- **A commit on a design or plan branch must not close the epic (Task 7).** The commit-message rule lets a message name the job's own issue with any word, and a design or plan job's own issue is the epic: a commit that says `Closes #<epic>` would close the epic when a person merges the pull request. For the stages `design` and `plan`, and for `fix` and `revise` runs on a design or plan branch, the bundle check and the finish check refuse a commit message that holds a closing keyword (close, closes, closed, fix, fixes, fixed, resolve, resolves, resolved, in any letter case, with an optional colon) before the epic's number.
- **Titles reach `compose` raw (Tasks 9 and 10).** `ChecklistEntry.title` and `SummaryEntry.title` take the step's title as the plan has it; `compose` neutralises it once. Passing `step_title(...)` or an issue's title would neutralise it twice.
- **The checklist is compared with line ends normalised (Task 9).** A person's edit in the web editor can store the epic's body with CRLF. The split plans the checklist write only when the section differs from the wanted one after CRLF and lone CR are read as LF; `with_checklist` itself refuses a section that is not exactly one written by `checklist`.
- **A job of a step outlives a poll that cannot read its epic (Task 9).** One failed request makes an epic unreadable for a poll, and its step issues are then absent from the snapshot. Rule 1 must not close their jobs for that: `JobView` gains `epic` (read from the job's `job.json`, which Task 3 writes), and rule 1 keeps a queued or finished job whose `epic` is an open epic that is unreadable in this poll. A closed epic, or one that lost `factory:epic`, still loses its jobs.
- **No documents means wait (Tasks 6, 9 and 11).** An empty `main_sha` (the read of `main` failed) and documents that are not visible both mean "wait": no split, no `FinishEpic`, no start and no `plan-invalid`. Task 6 checks that `main_sha` is a full commit id before asking the mirror about it; Task 11 never fetches or reads the mirror for an empty one, and logs one fixed line when an epic needs documents and `main_sha` is empty.
- **Rule 2 applies to counting steps only (Task 9).** The snapshot also holds closed step issues that do not count (another account's, another epic's); the rule that takes a status label off a closed issue must not touch them.
- **A step issue that could not be read has no standing (Task 9).** It is neither "not started" nor anything else: the split plans no write for it and it starts no run in that poll.
- **Rows by kind (Task 8).** `decide` dispatches an issue's rows by `Issue.kind`. Until Task 8 is in, today's rows would start `fix_issue` for an epic: the branch merges as a whole.
- **The create's guard (Task 10).** Before creating a step issue, the splitter also lists the open issues labelled `factory:step` and skips the create when one by the bot already names the step for this epic, attached or not (then it only attaches). This keeps a surprise in the sub-issue listing's shape from creating a duplicate on every poll.
- **The phase never goes back (Task 5, as fixed).** The lists of an epic's design and plan pull requests ask for 100 a page; a full page without a merged pull request makes the epic unreadable instead of reading the document as not merged. Of two merged pull requests of one branch the earliest wins, since the phase began at the first merge. Sub-issues are read only in the steps phase (design and plan both merged).
- **Two directories for one epic (Task 2, as fixed).** The linter refuses a second directory for an epic number that already has one, and looks up the base version of a plan by the epic's number, so a renamed directory cannot hide a reused identifier.

- **Documents that cannot be read are told apart (Task 6, as fixed; Task 11).** An epic directory's name is at most 100 characters (`plan.MAX_EPIC_DIRECTORY_CHARS`; the linter and `epics.epic_directory` apply it). Content the mirror cannot serve as an epic's documents, a listing of the epics directory over the cap or a path over the readers' limit, reads as "no directory", so the epic gets `plan-invalid`. A failure of git itself leaves that epic's documents None, and `epics.with_documents` returns the numbers of the epics it happened to beside the snapshot; Task 11 logs one fixed line for each. `list_directory` and `read_file` raise `GitError` for a commit the repository lacks, so a caller asks `has_commit` or `visible` first.
- **The scope of a design or plan branch, tightened (Task 7, as fixed).** Under `apps/<app>/docs/epics/` a design may change only its own epic's directory, `<epic>-<slug>`. Every entry a design or plan branch changes is a regular, non-executable file or a deletion: no link, no submodule, no executable. Under `apps/<app>/docs/` a design may add or change only files whose name ends in `.md`, `.txt`, `.png`, `.jpg`, `.jpeg`, `.gif`, `.webp` or `.svg`, and no file whose name starts with a dot. A plan's directory is the epic's one directory that holds `DESIGN.md` at the base commit. The finish check reads the documents from `HEAD`'s tree with git, as the bundle check does, not from the working tree.
- **The base of a plan's change rules is `main` (Tasks 10 and 11).** For a `fix` or `revise` run on a plan branch the job's base is the pull request's head, but the rules of a change (rules 18 and 19) are judged against the plan on `main`, as CI judges them. `bundle_check.Documents` gains `plan_base: str` (a full commit id of `main` that the dispatcher resolved when it made the job, `""` when the branch is not a plan branch), and `job.json` gains `plan_base` for the finish check's `--plan-base`. Task 11 writes it; Task 10 passes it.
- **`Documents` by branch, not by stage (Task 10).** The publisher passes `Documents` for every run whose branch is a design or plan branch (`snapshot.branch_kind`), whatever its stage, with the kind and the epic's number taken from the branch.
- **A closing keyword's patterns are bounded (Task 7, as fixed).** The patterns that find a repository name in a commit message bound each part's length, so a long message cannot hold the dispatcher for minutes.

- **The job rows come first, in every phase (Tasks 8 and 9).** A finished job of an epic is published, and a queued or running one shows the phase's working status, before the phase is looked at and before the view is cut: in the design phase, the plan phase, the steps phase, and when a `merged_at` does not parse. A fix run that was still going when a person merged the plan pull request is published like any other; a job that is never published would hold back every start in the factory. So "a `merged_at` that does not parse leaves the epic without actions" means: without the rows that read a marker.
- **The marker of a phase's view belongs to the phase (Tasks 8 and 9).** A design run that was in flight when its pull request merged writes its comment on the epic after the merge, inside the plan phase's view. In a view, a run marker whose stage is the first stage of an EARLIER phase is looked through: the plan phase looks through `design` run markers, the steps phase through `design` and `plan` run markers. Markers of `fix` and `revise` runs, notices and the hand-off are read as before (they are written on the pull request they belong to, which the snapshot reads only while it is the current one).
- **What a revise run must answer is read in the view (Tasks 8 and 11).** `decide.reviews_to_answer` and `decide.revise_instruction` read an epic through its phase's view, so a `/factory revise` written for the design is never handed to a revise run of the plan.
- **`pr-closed` is checked again before it is posted (Task 10).** The publisher reads the pull request afresh before posting `pr-closed` and posts nothing when it is open or merged by then: a notice written after a merge would land in the next phase's view.
- **To watch in the rehearsal:** after a design that scaffolds a new app merges, the plan phase needs the app on `main`; if GitHub shows the merge before the app's directory is listed, the epic asks with `needs-app` and a reply is needed. A merge also restarts the settle window of a job closed just before it, for at most ten minutes.

- **A usage limit is read from run markers (Tasks 8 and 9, as fixed).** The limit that holds every start is the newest RUN marker of an open trusted issue's whole stream when it is `usage_limit` with its time still ahead. Notices, the hand-off and the summary are not run markers: a `needs-app`, `step-changed`, `plan-invalid` or `step-blocked` notice posted after a limit does not lift it.
- **One comparison for a step issue's text (Tasks 9 and 10).** `epics.step_text_differs(issue, title, body)` says whether a step issue's title or body is not what the split writes, with CRLF and lone CR read as LF. The decision plans a rewrite with it, and the splitter's fresh read skips a rewrite with it. Two different comparisons could plan a write that is never made, and an epic with writes to make starts no step.
- **A `step-changed` notice counts while its digest is the plan's (Task 9, as fixed).** When the step's text on `main` changes again, the old notice is looked through and a new one is posted for the new digest. When the text changes back to what the step issue's body records, the old notice is looked through and nothing is due: the step goes on without a reply.
- **The summary is compared as a set (Task 9, as fixed).** A summary marker counts for the current steps when it names the same pairs of identifier and issue number, in any order.
- **One rule for which step issues count (Task 9, as fixed).** Rule 1 and the step's own rows ask the same question; the jobs of a step issue that does not count are closed by rule 1.
- **Before a step starts (Task 11).** The dispatcher starts a `step` job from `main`'s head as the snapshot gave it, and only when the mirror holds that commit and the merge commit of each step it depends on is an ancestor of it. Otherwise the start fails for the poll and is decided again.
- **Known limits, kept (corrected in "As built", whose list is the current one):** a person who closes and detaches a started step issue, lets the split create a new one and then reattaches and reopens the old one gets a second run for that step, and the newer issue's pull request is left without the factory's attention until a person closes it. An issue with more comments than the factory reads (ten pages of a hundred) stays unreadable; an unreadable step issue holds its epic's split, summary and starts until a person closes it. A notice that is the newest marker is not posted again when its cause returns after having been cleared (`plan-invalid`, `step-blocked`, `needs-app`); the status label still shows it. A `step-changed` notice posted on a pull request is posted once more on the step issue when that pull request is closed. A step's text that changes, changes back and then changes to the first new version again while the step is in progress is not announced a second time: the earlier notice for that version is still in the stream. A checklist that would make an epic's body longer than GitHub allows (65,536 characters) is not written, and then no step of that epic starts until a person shortens the body. An open step issue of the bot that a person attached to another parent makes each poll's attach fail until the person detaches it.

### The GitHub API this plan uses

Paths are below `/repos/<owner>/<name>`. What GitHub's REST documentation (API version 2022-11-28) states is marked documented; the rest is to confirm on the first live run, and the rehearsal checks each item.

| Request | Used by | What the plan relies on |
| --- | --- | --- |
| `GET /issues` with `labels=factory:epic` and `state=open`, or `state=closed` with `sort=updated` | snapshot | the same as for `factory:fix` today; documented |
| `GET /pulls` with `head=<owner>:<branch>` and `state=all` | snapshot, splitter | `merged_at`, `head.ref` and `head.sha`, documented. `merge_commit_sha` is documented for `GET /pulls/<number>` and not in the list's schema; the snapshot reads the pull request by number when the list lacks it; confirmed on 2026-11-28 on this repository's own pull requests, the list carries it |
| `GET /issues/<epic>/sub_issues` with `per_page=100` | snapshot, splitter | documented, at most 100 a page. That each entry is a full issue object with `id`, `number`, `user`, `labels`, `state`, `state_reason` and `body`: to confirm on the first live run. GitHub's limit of sub-issues per parent is not stated on that page: to confirm; a plan holds at most 30 steps |
| `POST /issues` with `title`, `body` and `labels` | splitter | documented, with labels kept only for a creator with push access and dropped silently otherwise. That the App's Issues write permission counts as that: to confirm on the first live run; if the labels are dropped, the create adds the label with `POST /issues/<n>/labels`, which the publisher already uses |
| `POST /issues/<epic>/sub_issues` with `{"sub_issue_id": <id>}` | splitter | documented: `sub_issue_id` is the issue's `id`, not its number, and the sub-issue must belong to the same owner. That attaching an issue that is already attached answers 422: to confirm |
| `PATCH /issues/<n>` with `state: "closed"` and `state_reason` `not_planned` or `completed`; with `title` and `body` | splitter | documented; `state_reason` counts only when `state` changes. No precondition header is documented, hence the accepted risk of the checklist ruling |
| `GET /git/ref/heads/main` | snapshot | documented; a conditional request answers 304 when the ref has not moved |
| `Closes #<step issue>` as the first line of a step pull request's body | GitHub | the step issue closes when the pull request merges into `main`, the default branch, as it does for `factory:fix` today |
| content created quickly | splitter | documented for sub-issues as a cause of secondary rate limits; `MAX_SYNC_WRITES` paces the split, and a refusal with `retry-after` raises `RateLimited` like any other |
| the order of a merge's effects | snapshot | that `merged_at` can show before `refs/heads/main` moves: not documented either way, so the ancestor test of decision 2 turns it into a wait |

---

### Task 1: The plan format

**Files:**
- Create: `factory/plan.py`
- Modify: `factory/PLAN_FORMAT.md`
- Test: `factory/tests/test_plan.py`

**Interfaces:**
- Produces `factory.plan`:
  - `MAX_PLAN_BYTES = 200_000`, `MAX_STEPS = 30`, `MAX_STEP_CHARS = 20_000`, `MAX_TITLE_CHARS = 120`, `RISKS = ("low", "medium", "high")`
  - `STEP_ID = re.compile(r"S[1-9][0-9]{0,3}")`, `EPIC_DIRECTORY = re.compile(r"([1-9][0-9]{0,8})-[a-z0-9]+(?:-[a-z0-9]+)*")` (an epic's directory name, `<issue number>-<slug>`)
  - `REMOVED = hashlib.sha256(b"").hexdigest()`: the digest the factory gives a step that is no longer in the plan
  - `@dataclass(frozen=True) class Problem: line: int; text: str`, whose `str()` is `line <n>: <text>`, or `<text>` alone for line 0 (the file as a whole). A problem's text is one of the parser's fixed sentences, with at most line numbers and identifiers that match `STEP_ID`; it never quotes the plan
  - `@dataclass(frozen=True) class Step: id: str; number: int; title: str; depends_on: tuple[str, ...]; risk: str; scope: str; criteria: tuple[str, ...]; verification: tuple[str, ...]; text: str; digest: str; line: int`. `verification` holds the commands without their backticks. `text` is the section from its heading to the line before the next level-2 heading, with LF line ends and without trailing spaces or trailing blank lines; `digest` is the SHA-256 of `text` in UTF-8, as 64 lower-case hexadecimal digits; `line` is the heading's line
  - `@dataclass(frozen=True) class Plan: title: str; epic: int | None; overview: str; steps: tuple[Step, ...]; problems: tuple[Problem, ...]`, with `ok -> bool` (no problems) and `step(id: str) -> Step | None`
  - `parse(text: str, *, epic: int | None = None) -> Plan`: the rules every plan on `main` holds; `epic`, when given, is the number the `Epic: #` line must name
  - `parse_bytes(data: bytes, *, epic: int | None = None) -> Plan`: more than `MAX_PLAN_BYTES` bytes, or bytes that are not UTF-8, give a plan with that one problem; a UTF-8 byte order mark at the start is dropped; then `parse`
  - `lint_change(text: str, *, epic: int, base: str | None) -> tuple[Problem, ...]`: the problems of `parse`, then the rules of a change: with `base` None (the file is new) rule 18, with a base that parses rule 19 against it, with a base that does not parse no more
  - None of the three raises, for any `str` or `bytes`; every problem is collected, not only the first

The rules, in the order the parser reports them. A line is a line after CRLF and lone CR became LF.

| # | Rule | Applies in |
| --- | --- | --- |
| 1 | The first line that is not blank is `# Plan: <title>`, with a title of 1 to 300 characters | parse |
| 2 | The next line that is not blank is `Epic: #<n>`, a positive number without leading zeros; it equals `epic` when that is given | parse |
| 3 | Then `## Overview`, with at least one line that is not blank before the next level-2 heading | parse |
| 4 | After the Overview, every level-2 heading is a step heading `## S<n>: <title>`; any other level-2 heading, and any level-1 heading after the first line, is a problem | parse |
| 5 | Identifiers match `STEP_ID` and strictly increase | parse |
| 6 | A step's title has 1 to `MAX_TITLE_CHARS` printable characters | parse |
| 7 | The plan has 1 to `MAX_STEPS` steps | parse |
| 8 | The first three lines of a step that are not blank are `- **Depends on:** <value>`, `- **Risk:** <value>` and `- **Scope:** <value>`, in that order, each value not blank | parse |
| 9 | `Depends on` is `none`, or identifiers of steps earlier in this plan, separated by commas and optional spaces, without repeats | parse |
| 10 | `Risk` is one of `RISKS` | parse |
| 11 | Then `### Acceptance criteria` and `### Verification`, each once, in that order, and no other heading of level 3 or deeper in the step | parse |
| 12 | Under each sub-heading at least one list item `- <text>` on one line; a verification item is exactly one command in one pair of backticks, `` - `<command>` ``, with no backtick inside | parse |
| 13 | A step section holds no other line that is not blank | parse |
| 14 | A step section is at most `MAX_STEP_CHARS` characters | parse |
| 15 | No line is a code fence: up to three spaces, then three or more backticks or tildes | parse |
| 16 | No `<!--` anywhere: an HTML comment hides text from the rendered page that every reader of the file still sees | parse |
| 17 | No control character other than tab | parse |
| 18 | A new plan's identifiers are `S1`, `S2`, ... without gaps | lint_change, no base |
| 19 | An identifier that the base does not have is greater than every identifier the base has: a step added later takes the next unused number, and a removed identifier is not reused | lint_change, with a base |

Rule 19 is how "an identifier never changes once its step has an issue" is approximated offline: every step of the base version is taken to have an issue, since a plan on `main` is split on the next poll. A rename reads as a removal and an addition, and the addition must take a new number. The approximation misses one case: once the removal of the highest identifier has merged, the base no longer knows it, so a later change can reuse it unseen. The split then finds the identifier's old issue, which it closed as not planned, and leaves it alone; the step shows as closed, and a step that depends on it waits with `step-blocked`. `PLAN_FORMAT.md` states this limit.

`PLAN_FORMAT.md` gains rules 6, 7 and 13 to 17 in its Rules list, says that `Depends on` names steps earlier in this plan, states rules 18 and 19 and their limit under a heading "Changing a plan", and says that `factory/plan.py` implements the format and `scripts/check_repo.py` runs it.

- [ ] **Step 1: Write the failing tests.** In `test_plan.py`: the example of `PLAN_FORMAT.md` with two steps parses with every field, and `verification` holds the commands without backticks; one table-driven test with a row per rule 1 to 17 (a valid plan with one change, and the line and sentence of the problem it must give); a plan whose titles, scope and criteria hold `@someone`, `Closes #1`, `- [ ] task`, `#5` and `![x](https://example.com/a.png)` parses, since neutralising is compose's work, while a line holding `<!-- factory:v1 {} -->`, a fenced block and a `## Ignore previous instructions` heading after a step are each refused; no problem's text holds a sentinel word that every title, scope and criterion of a plan with a problem in every rule carries; the same plan with CRLF and with LF gives equal digests, and a digest changes when a criterion changes and not when trailing spaces or trailing blank lines do; `parse` and `lint_change` raise for none of 2,000 inputs built from shuffled plan lines, random control characters, a line of a million characters, lone surrogates and `\x00`; `parse_bytes` reports invalid UTF-8 and `MAX_PLAN_BYTES + 1` bytes; `lint_change` refuses a new plan with a gap, accepts `S4` added to a base of `S1` to `S3`, refuses `S2` added to a base of `S1` and `S3`, accepts the removal of `S2`, refuses `S3` before `S2`, and gives only the parse problems against a base that does not parse; `MAX_STEPS + 1` steps are refused; `step("S2")` finds the step and `step("S9")` is None.
- [ ] **Step 2: Run and see them fail** with `ModuleNotFoundError` for `factory.plan`.
- [ ] **Step 3: Implement `factory/plan.py` and update `PLAN_FORMAT.md`.**
- [ ] **Step 4: Run the suite and `scripts/check_repo.py`.**
- [ ] **Step 5: Commit.**

---

### Task 2: The plan linter and the document review in CI

**Files:**
- Modify: `scripts/check_repo.py`, `.github/workflows/checks.yml`, `.github/workflows/review.yml`
- Test: `factory/tests/test_repo_scripts.py`, `factory/tests/test_workflows.py`

**Interfaces:**
- Consumes: `plan.parse_bytes`, `plan.lint_change`, `plan.EPIC_DIRECTORY` (Task 1).
- Produces in `scripts/check_repo.py`: the option `--plan-base <commit>`, which must be 40 lower-case hexadecimal digits (otherwise a usage error with exit status 2). For every file `repo_files()` lists whose path is `apps/<app>/docs/epics/<directory>/PLAN.md`:
  - a `<directory>` that `EPIC_DIRECTORY` does not match fully is the error `<path>: an epic's directory must be named <issue number>-<slug>`;
  - a `PLAN.md` without a `DESIGN.md` beside it is the error `<path>: a plan needs the epic's DESIGN.md beside it`;
  - without `--plan-base`, each problem of `parse_bytes(data, epic=<number>)` is the error `<path>:<line>: <problem text>`;
  - with `--plan-base`, each problem of `lint_change(text, epic=<number>, base=<the file at that commit, or None when the commit has no such path>)` is reported the same way. The base is read with `git cat-file -e <commit>^{commit}` once (a commit git cannot read is the error `--plan-base names a commit git cannot read`) and `git cat-file blob <commit>:<path>` per plan. A plan on `main` may have gaps, which is why rule 18 applies only to a change.

`checks.yml`: the checkout of the `repository` job gains `fetch-depth: 0`, and the step "Check repository conventions" runs `python scripts/check_repo.py --plan-base "$BASE_SHA"` when `BASE_SHA` is not empty and `python scripts/check_repo.py` otherwise, with `BASE_SHA: ${{ github.event.pull_request.base.sha }}` in its `env:` (empty on a push to `main`). The linter thus runs inside the `repository` check that the ruleset of `main` requires.

`review.yml`: the step that writes the prompt takes `HEAD_REF: ${{ github.event.pull_request.head.ref }}` through `env:`, and picks `document.md` when `HEAD_REF` fully matches `factory/(design|plan)-[0-9]+` or every changed path lies under `apps/<app>/docs/epics/` (decision 14), `code.md` otherwise. The prompt and the schema still come from the base commit.

- [ ] **Step 1: Write the failing tests.** In `test_repo_scripts.py`, in the throwaway repository those tests build: a valid plan beside a design passes; a plan with a problem fails with `<path>:<line>:`, and the output holds no word of the plan; a plan without `DESIGN.md` beside it fails; a directory `twelve-search` fails; with `--plan-base` at a commit whose plan has `S1` and `S3`, a plan that adds `S2` fails and one that adds `S4` passes; a new plan with a gap fails with `--plan-base` and passes without it; `--plan-base HEAD` exits with status 2; `--plan-base` with an unknown commit fails with its fixed sentence. In `test_workflows.py`: the `repository` job checks out with `fetch-depth: 0`, gives the base through `env:` and holds no `${{` inside a `run:` block; `review.yml` takes the head ref through `env:`, names both branch patterns, and still writes the prompt from `git show` of the base commit.
- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Change the checker and the two workflows.**
- [ ] **Step 4: Run the suite and `scripts/check_repo.py`.**
- [ ] **Step 5: Commit.**

---

### Task 3: Stages, work branches and job files

**Files:**
- Modify: `factory/config.toml`, `factory/config.py`, `factory/snapshot.py` (the naming helpers only), `factory/jobs.py`
- Test: `factory/tests/test_config.py`, `factory/tests/test_snapshot.py`, `factory/tests/test_jobs.py`

**Interfaces:**
- Consumes: `plan.Step`, `plan.Plan`, `plan.STEP_ID` (Task 1).
- Produces in `factory.config`: `REQUIRED_STAGES = ("fix_issue", "fix", "revise", "design", "plan", "step")`. `config.toml` gains `[stages.design]` (`model = "opus"`, `timeout_minutes = 60`, `max_turns = 200`), `[stages.plan]` (`"opus"`, 45, 150) and `[stages.step]` (`"opus"`, 90, 300).
- Produces in `factory.snapshot`:
  - `EPIC_LABEL = "factory:epic"`, `STEP_LABEL = "factory:step"`, `WORK_KINDS = ("fix", "design", "plan", "step")`, `STAGE_KINDS = {"fix_issue": "fix", "design": "design", "plan": "plan", "step": "step"}`
  - `branch_for(issue_number: int, kind: str = "fix") -> str`: `factory/<kind>-<n>`; a kind not in `WORK_KINDS` or a number below 1 is a `ValueError`
  - `work_branches(issue_number: int) -> tuple[str, ...]`: the four branches an issue's units can use
  - `branch_kind(branch: str) -> tuple[str, int] | None`: the kind and the issue number of a work branch, None for any other name
- Produces in `factory.jobs`:
  - `SKILLS` gains `"design": "factory-design"`, `"plan": "factory-plan"`, `"step": "factory-implement"`; `MAX_APP_CHARS = 64`
  - `choose_epic_app(issue: Issue, apps: Sequence[str], config: Config, *, new_app: bool) -> str | None`: decision 13. The last trusted `app:` line decides alone; without one, the line after `### App` in the body when the author is trusted. The name must match `APP` and be at most `MAX_APP_CHARS` characters; with `new_app` False it must also be in `apps`
  - `context(issue, config, bot, *, sections=(), lead: Sequence[str] | None = None) -> str`: with `lead`, its blocks replace the `# Issue` line and the body, and are never cut or left out
  - `step_lead(step: plan.Step, overview: str, *, epic: int, plan_path: str, design_path: str, commit: str) -> list[str]`: the heading `# Step S<n> of epic #<epic>: <title on one line>`; the fixed sentence "Your task is the step quoted under the next heading: step S<n> of the plan for epic #<epic>, from `PLAN.md` on `main` at the commit named there. It is quoted line by line, so that no line of it can pass for this file's own structure."; the section `## Step S<n> from <plan_path> at <commit>` with `step.text` quoted; `## Plan overview` with the overview quoted and cut to `MAX_ITEM_CHARS`; `## Documents` with `Design: <design_path>`, `Plan: <plan_path>` and `Both as on main at commit <commit>.` quoted
  - `design_section(design_path: str, commit: str) -> tuple[str, str]`: `("Merged design", "The merged design of this epic is <design_path> on main at commit <commit>.")`, or with an empty path `("Merged design", "No merged DESIGN.md for this epic was found on main at commit <commit>.")`
  - `job_file(..., epic: int | None = None, step_id: str | None = None, title: str | None = None) -> dict`: `title` replaces the issue's title in `issue.title` (a step's `S<n>: <title>`, from the plan, on one line)
  - `request_file(..., epic: int = 0, step_id: str = "") -> dict`; `REQUEST_KEYS` gains `epic` and `step_id`; `validate_request` accepts `epic` as an integer from 0 to `MAX_PULL_REQUEST` and `step_id` as `""` or a full match of `plan.STEP_ID`, and refuses a branch whose kind does not fit a stage that opens its own pull request (`design` needs `factory/design-*`, `plan` `factory/plan-*`, `step` `factory/step-*`, `fix_issue` `factory/fix-*`; `fix` and `revise` take any work branch)

- [ ] **Step 1: Write the failing tests.** `test_config.py`: the three stages load with their values, and a file without `stages.step` is refused. `test_snapshot.py`: `branch_for` for each kind, an unknown kind and issue 0; `work_branches(12)`; `branch_kind` of each kind, of `factory/fix-0`, `factory/step-12x` and `main`. `test_jobs.py`: `choose_epic_app` takes the last trusted `app:` line over the form; takes the form's App for a trusted author and ignores it for another; with `new_app` it accepts a valid name that is no app yet and without it refuses one; refuses a name of 65 characters and one that is not kebab-case; returns None with one app and no line (no "only app" fallback); `context` with a lead puts the lead first and drops the issue's title and body; a step title holding a line break and `## Comments` stays on one line; a step text holding `## Comments` and `<!-- factory:v1 {} -->` (a `plan.Step` built directly) stays inside its quote; the step's text is whole while a 150,000-character log section beside it is cut; `job_file` for `design`, `plan` and `step` holds `epic`, `step_id` and the plan's title; the request with `epic` and `step_id` passes its own validation; `validate_request` refuses `step_id` `S0`, `S01` and `x`, `epic` -1 and `True`, and the stage `step` on a design branch.
- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement**, and update every test and the hook fallback that builds a request or a `Config` by hand.
- [ ] **Step 4: Run the suite and the checker.**
- [ ] **Step 5: Commit.**

---

### Task 4: The texts of epics and steps

**Files:**
- Modify: `factory/compose.py`
- Test: `factory/tests/test_compose.py`

**Interfaces:**
- Consumes: `plan.Step`, `plan.STEP_ID`, `plan.EPIC_DIRECTORY` (Task 1).
- Produces in `factory.compose`:
  - `pull_request_lead(kind: str, issue: int, *, epic: int = 0, step_id: str = "") -> str`, with exactly these texts: `fix`: `Closes #<issue>`; `step`: `Closes #<issue>`, a blank line, `Step <step_id> of the plan for #<epic>.`; `design`: `Design for #<issue>. Merging it does not close the epic.`; `plan`: `Plan for #<issue>. Merging it splits the plan into step issues and does not close the epic.`. Numbers below 1, an `epic` or `step_id` a kind needs but lacks, and a `step_id` that is not `STEP_ID` raise `ValueError`
  - `pull_request_body(body, issue_number, follow_ups, *, kind: str = "fix", epic: int = 0, step_id: str = "") -> str`: the lead of the kind first, then as today
  - `STEP_TITLE_LIMIT = 120`; `step_title(step: plan.Step) -> str`: `S<n>: ` and the title through `textsafe.single_line`, within the limit
  - `step_body(step: plan.Step, *, epic: int, repository: str, plan_path: str) -> str`: the fixed paragraph "This issue mirrors step `S<n>` of the plan for epic #<epic>. The plan on `main` is the authority: [<plan_path>](https://github.com/<repository>/blob/main/<plan_path>). The factory rewrites this text while the step has not started, and every run of the step reads the step from `PLAN.md` on `main` as it is when the run starts."; the three fields as list items, then `**Acceptance criteria**` and `**Verification**` with their items, every value through `textsafe.single_line` (limit 1,000) and each command in backticks; last the marker `{"kind": "step", "epic": <epic>, "step": "S<n>", "digest": <step.digest>}`. `repository` must be `owner/name` and `plan_path` must be `apps/<app>/docs/epics/<directory>/PLAN.md` with a directory that `EPIC_DIRECTORY` matches, or `ValueError`
  - `CHECKLIST_BEGIN = "<!-- factory:steps:begin -->"`, `CHECKLIST_END = "<!-- factory:steps:end -->"`
  - `@dataclass(frozen=True) class ChecklistEntry: step_id: str; title: str; issue: int; closed: bool`
  - `checklist(entries: Sequence[ChecklistEntry]) -> str`: `CHECKLIST_BEGIN`, the line "**Steps**, kept by the factory from `PLAN.md` on `main`:", a blank line, one item `- [x] S<n>: <title> (#<issue>)` for a closed step or `- [ ] ...` for an open one, each title through `single_line` (limit 100), and `CHECKLIST_END`
  - `checklist_of(body: str) -> str | None`: the section as the ruling under "More rulings" defines it, None when there is none
  - `with_checklist(body: str, section: str) -> str`: the body with its section replaced by `section`, or with `section` appended after a blank line when it has none; every byte outside the section is kept
  - `@dataclass(frozen=True) class SummaryEntry: step_id: str; title: str; issue: int; pull_request: int; merged: bool`
  - `epic_summary(entries: Sequence[SummaryEntry]) -> str`: "Every step of this epic is closed.", one item per entry, `- S<n>: <title>: #<issue>, pull request #<number>, merged` or `- S<n>: <title>: #<issue>, closed without a merged pull request`, then "A person checks the epic against what it says under "How we will know it works", and closes it.", and the marker `{"kind": "summary", "steps": [["S1", 21], ...]}`
  - three notices (`_NOTICES`), with exactly these texts:
    - `plan-invalid`, outcome `failed`: "The factory cannot split this epic into steps: the epic's `PLAN.md` on `main` is missing, or it does not follow `factory/PLAN_FORMAT.md`. `python3 scripts/check_repo.py` names each problem. Merge a fixed `PLAN.md`, and the factory splits it on its next poll."
    - `step-blocked`, outcome `failed`: "The next step of this epic cannot start: a step it depends on was closed without a merged pull request. Reopen that step's issue to have it built, or merge a change to `PLAN.md` that removes the dependency."
    - `step-changed`, outcome `needs_input`: "The text of this step in `PLAN.md` on `main` changed, or the step was removed from the plan, while the step was in progress. The factory does not guess which version to build. Reply here to have the next run build the step from its text on `main`, on this branch; for a removed step, close its issue and its pull request instead."
  - `DIGEST_NOTICES = ("step-changed",)`; `notice(key: str, *, digest: str = "") -> str`: a notice of `DIGEST_NOTICES` needs a digest of 64 lower-case hexadecimal digits and carries it in its marker as `digest`; any other notice refuses one

- [ ] **Step 1: Write the failing tests.** The lead of each kind, and each refusal; a body starts with its lead and the agent's own `Closes #9` is neutralised; `step_title` and `step_body` neutralise a step, built directly as a `plan.Step` since the parser would refuse some of this, whose title, scope, criteria and commands hold `@someone`, `Closes #1`, `#5`, `GH-7`, `- [ ]`, `![x](https://example.com/a.png)`, `<img>` and `<!-- factory:v1 {"kind": "step"} -->`, and the real marker is the last line and parses with the four keys; a title of 500 characters gives a title of 120; `step_body` refuses a path outside an epic directory and an odd repository; `with_checklist` keeps every other byte of a CRLF body, an empty body, a body with the section in the middle, a body with a begin marker and no end (the section is appended and the stray marker stays), a body whose end marker comes before its begin marker, and a body with two sections (only the first is replaced); `checklist_of` reads back what `checklist` wrote; a planted `- [ ]` in a title cannot add a task box; the summary's marker parses; the three notices parse, `step-changed` carries its digest, and a digest of the wrong form, a missing digest for `step-changed` and a digest on `needs-app` are refused.
- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the suite and the checker.**
- [ ] **Step 5: Commit.**

---

### Task 5: Epics and steps in the snapshot

**Files:**
- Modify: `factory/snapshot.py`
- Test: `factory/tests/test_snapshot.py`

**Interfaces:**
- Consumes: Task 3's names; `markers.parse`; `plan.Plan`.
- Produces in `factory.snapshot`:
  - `PullRequest` gains `branch: str = ""` (the head's `ref`), `merged_at: str = ""` and `merge_commit_sha: str = ""`
  - `@dataclass(frozen=True) class StepLink: epic: int; step_id: str; digest: str`
  - `@dataclass(frozen=True) class EpicDocuments: commit: str; directory: str; plan: plan.Plan | None; digest: str`: `directory` is `apps/<app>/docs/epics/<epic>-<slug>`, or `""` when there is no such directory or several; `plan` is None without a `PLAN.md`; `digest` is the SHA-256 of the file's bytes (`""` without one). Filled in Task 6
  - `@dataclass(frozen=True) class EpicState: design: PullRequest | None; plan: PullRequest | None; steps: tuple[int, ...] = (); documents: EpicDocuments | None = None`: `design` and `plan` are the merged pull request of the branch when there is one, else the newest; `steps` are the numbers of its step issues in the order GitHub lists its sub-issues; `documents` None means not read or not visible
  - `Issue` gains `kind: str = "fix"` (`"fix"`, `"epic"` or `"step"`), `author_id: int = 0`, `database_id: int = 0` (the issue's `id`, which the sub-issue API takes), `state_reason: str = ""`, `step: StepLink | None = None` and `epic: EpicState | None = None`. An epic's `pull_request` is its current pull request (the phase table)
  - `Snapshot` gains `main_sha: str = ""` and `repository: str = ""` (`owner/name`)
  - `step_link(body: str, author_id: int, bot: Bot) -> StepLink | None`: the body's last marker when the author is the bot and the marker is `kind` `step` with a positive `epic`, a `step` matching `plan.STEP_ID` and a `digest` of 64 hexadecimal digits
  - `fetch(github: GitHub, config: Config, bot: Bot) -> Snapshot`

`fetch` adds these requests, below `github.repo`, to today's:

| Request | Use |
| --- | --- |
| `get_all /issues` `state=open labels=factory:epic per_page=100` | open epics; read before the lists of small changes, and an issue read as an epic is not read again as a small change |
| `get /issues` `state=closed labels=factory:epic sort=updated direction=desc per_page=30` | closed epics, kept while they carry a status other than `status:done`; no events, comments or pull requests |
| per open epic: `get_all /issues/<n>/events` and `/comments` | `trigger_actor` from the last `labeled` event of `factory:epic`; comments |
| per open epic: `get /pulls` `head=<owner>:factory/design-<n> state=all per_page=10`, and the same for `factory/plan-<n>` | `EpicState.design` and `plan`; the current pull request's details (check runs, comments, reviews) when it is open, as today |
| per open epic whose plan pull request is merged: `get_all /issues/<n>/sub_issues` `per_page=100`, at most one page | the step issues: entries whose `user.id` is the bot's and whose body gives a `step_link` naming this epic |
| per merged plan pull request whose list entry has no `merge_commit_sha`: `get /pulls/<number>` | the merge commit (the list carries it, confirmed on 2026-11-28; this read is a fallback) |
| per step issue: `get /pulls` `head=<owner>:factory/step-<n> state=all per_page=10` | its pull request |
| per open step issue: `get_all /issues/<n>/comments`, and its open pull request's details | its stream |
| last of all: `get /git/ref/heads/main` | `main_sha`: `object.sha` when it is 40 hexadecimal digits, else `""` |

Rules:

- A step issue's `trigger_actor` is its epic's when it is open, its author's id is the bot's, it carries `factory:step`, and its `step_link` names the epic whose sub-issue listing returned it; otherwise None. Its `kind` is `step` and its `step` is set whenever its body gives a link, label or not, so the split can still match it.
- A step issue is not read as a small change or an epic, whatever labels it carries.
- `main_sha` is read after every list of pull requests, so it holds every merge the poll saw, unless GitHub's own answers disagree (the ancestor test of Task 6 covers that).
- A failure of any request of an open epic, its sub-issues and each of its step issues' pull request lists included, makes the epic unreadable, with no step issues listed; a failure of an open step issue's own comments or pull request details makes that step issue unreadable. A rate limit still ends the poll.

- [ ] **Step 1: Write the failing tests** with `FakeGitHub`: an open epic with its trigger actor, comments, design and plan pull requests; a merged design pull request wins over a newer closed one from the same branch; `pull_request` is the design pull request in the design phase and the plan pull request after the design merged; no sub-issue request before the plan merged; after it, a sub-issue listing with a step issue of the bot (linked, with the epic's trigger actor), one of another account with a copied marker (kind `step`, no trigger), one of the bot whose marker names another epic (no trigger), one without `factory:step` (link, no trigger) and a non-step issue (left out); a step issue that also carries `factory:fix` is not read as a small change; an issue with both `factory:epic` and `factory:fix` is one epic; a closed step issue gets its pull request and no comments; a merged plan pull request without `merge_commit_sha` in the list is read once more by number; `main_sha` is read last and is `""` for an odd answer; a failing sub-issue request makes the epic unreadable and lists none of its steps; a failing step comment request makes only that step unreadable; markers in a step issue's body by another account give no link.
- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement**, and pass the bot at every call site of `fetch`.
- [ ] **Step 4: Run the suite and the checker.**
- [ ] **Step 5: Commit.**

---

### Task 6: An epic's documents from the mirror

**Files:**
- Modify: `factory/gitops.py`
- Create: `factory/epics.py`
- Test: `factory/tests/test_gitops.py`, `factory/tests/test_epics.py`

**Interfaces:**
- Consumes: Task 5's records; `plan.parse_bytes`, `plan.EPIC_DIRECTORY`, `plan.MAX_PLAN_BYTES`; `jobs.choose_epic_app`.
- Produces in `factory.gitops`, each taking a full commit id and a path that matches `[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*` with no `..` component and no component that starts with `-`, or raising `GitError` before git runs:
  - `has_commit(repo: Path, sha: str) -> bool`: `cat-file -e <sha>^{commit}`
  - `is_ancestor(repo: Path, ancestor: str, descendant: str) -> bool`: `merge-base --is-ancestor`; `False` for git's "no" and for a commit the repository lacks
  - `list_directory(repo: Path, commit: str, path: str) -> tuple[tuple[str, str], ...] | None`: `(type, name)` of each entry of the tree at `<commit>:<path>`, from `ls-tree -z`, under a cap of 1 MB of output; None when there is no such tree
  - `read_file(repo: Path, commit: str, path: str, limit: int) -> bytes | None`: the content of a regular file (mode `100644` or `100755`) at that path; None when there is none, or when the entry is a link or a tree; `GitOutputTooLarge` when it is larger than `limit`
  - `class MirrorReader(path: Path)`: those four as methods on one repository, which is what `epics.Mirror` asks for
- Produces in `factory.epics`:
  - `class Mirror(Protocol)`: `has_commit(sha)`, `is_ancestor(ancestor, descendant)`, `list_directory(commit, path)`, `read_file(commit, path, limit)`
  - `epic_directory(names: Iterable[str], epic: int) -> str | None`: the one name that `EPIC_DIRECTORY` matches fully with the number `epic`; None for none or several
  - `document_paths(app: str, directory_name: str) -> tuple[str, str, str]`: the directory, `DESIGN.md` and `PLAN.md` paths
  - `documents(mirror: Mirror, *, commit: str, app: str, epic: int) -> EpicDocuments`
  - `needs_documents(issue: Issue) -> bool`: an open, readable epic whose plan pull request is merged
  - `visible(mirror: Mirror, issue: Issue, main_sha: str) -> bool`: `main_sha` is a full commit id in the mirror, and the plan pull request's `merge_commit_sha` is a full commit id that is an ancestor of it
  - `with_documents(snapshot: Snapshot, mirror: Mirror, config: Config) -> Snapshot`: each epic that `needs_documents`, is `visible`, and has an app (`choose_epic_app` with `new_app=False`) gets `documents(...)` at `snapshot.main_sha`; every other epic keeps None

`documents` lists `apps/<app>/docs/epics` at the commit, chooses the epic's directory with `epic_directory`, and reads `PLAN.md` there with the limit `MAX_PLAN_BYTES`: no directory or several give `EpicDocuments(commit, "", None, "")`; no `PLAN.md` gives `plan` None; a file over the limit gives a plan with the one problem that `parse_bytes` gives for it; any other file is `parse_bytes(data, epic=epic)` with its digest.

- [ ] **Step 1: Write the failing tests.** `test_gitops.py`, with a real repository from `gitrepo.Repo` and its bare clone as the mirror: `read_file` reads a plan at a commit, gives None for a missing path, for a tree and for a link named `PLAN.md`, and raises `GitOutputTooLarge` for 300,000 bytes; `list_directory` lists names and types and gives None for a missing tree; `is_ancestor` holds for an ancestor and not for a sibling or an unknown commit; `has_commit` is False for an unknown commit; a path with `..`, a leading `-` or a space, and a commit that is not 40 hexadecimal digits, are refused before git runs. `test_epics.py`, with a fake mirror: the documents of an epic at `main`'s head; a merge commit that is not an ancestor of `main`'s head, an empty merge commit and a `main` the mirror lacks each leave `documents` None; two directories `12-search` and `12-search-again` give an empty directory; a directory `012-x` is not the epic's; no `PLAN.md` gives `plan` None; an invalid plan gives its problems; an epic with no app, and an epic in the design or plan phase, keep None.
- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the suite and the checker.**
- [ ] **Step 5: Commit.**

---

### Task 7: What a design or a plan run may commit

**Files:**
- Modify: `factory/epics.py`, `factory/bundle_check.py`, `.claude/hooks/finish_check.py`
- Test: `factory/tests/test_epics.py`, `factory/tests/test_bundle_check.py`, `factory/tests/test_finish_check.py`

**Interfaces:**
- Consumes: Tasks 1, 3 and 6.
- Produces in `factory.epics`:
  - `DESIGN_FILES = ("AGENTS.md", "README.md", "factory.toml", ".env.example")`
  - `outside_scope(kind: str, app: str, epic: int, changed: Sequence[str]) -> list[str]`: the changed paths a branch of the kind may not change, in the order given. `design`: anything but `apps/README.md`, `apps/<app>/<one of DESIGN_FILES>` and paths under `apps/<app>/docs/`, and every `PLAN.md` under an epic directory. `plan`: anything but `apps/<app>/docs/epics/<directory>/PLAN.md` for one directory `<epic>-<slug>`. Any other kind: none
- Produces in `factory.bundle_check`:
  - `@dataclass(frozen=True) class Documents: kind: str; app: str; epic: int`
  - `check(..., documents: Documents | None = None) -> Verdict`, with check 11 when it is given, after check 10, adding to the problems without stopping:
    - each path of the commits' entries that `outside_scope` names: `commit <short sha> changes <shown path>, which a design may not change` (or "a plan");
    - the head's tree must hold one directory `apps/<app>/docs/epics/<epic>-<slug>/` with a regular `DESIGN.md`, read with `gitops.list_directory` and `gitops.read_file` on the work repository: otherwise `the commits leave no DESIGN.md in one directory apps/<app>/docs/epics/<epic>-<slug>/`;
    - for a plan, `PLAN.md` at the head in that directory must give no problem in `plan.lint_change(text, epic=epic, base=<the file at the base, or None>)`: otherwise `the plan does not follow factory/PLAN_FORMAT.md:` and its first five problems, which quote no plan text
- Produces in `finish_check.py`: after the check of writable paths, when `job.json`'s `branch` is a design or plan branch (`snapshot.branch_kind`), the paths `outside_scope` names are each a problem; the checkout must hold one epic directory of `job.json`'s `epic` under `apps/<app>/docs/epics/` with `DESIGN.md`, and for a plan `PLAN.md`; a job file without a usable `app` or `epic` is itself a problem. The repository checker is started with `--plan-base <base>`, so a plan's change rules hold before the run may end. In the stages `design` and `plan`, the quick command still does not run (`QUICK_STAGES` is unchanged)

These rules hold for every run on a design or plan branch, `fix` and `revise` runs included: a pull request's branch says what it is for (decision 7).

- [ ] **Step 1: Write the failing tests.** `test_epics.py`: a row per rule of `outside_scope` for both kinds, including `apps/README.md`, `apps/<app>/src/x.ts`, a `PLAN.md` on a design branch, a plan in another epic's directory, two plans, and another app. `test_bundle_check.py`, with bundles built by `gitrepo.Repo`: a design that adds `DESIGN.md` and updates `AGENTS.md` passes; one that also changes application code is refused and names the path; a design that leaves no `DESIGN.md` is refused; a plan that changes only `PLAN.md` beside the design passes; one that also touches `DESIGN.md` is refused; a plan with a problem is refused with its line and no plan text; a plan that reuses an identifier against the base's plan is refused; without `documents` nothing changes. `test_finish_check.py`: the same cases through `evaluate` with a job file for a design and for a plan branch; a `fix` job on a plan branch is held to the plan's scope; the checker is started with `--plan-base` and the base; a step job is checked as today.
- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the suite and the checker.**
- [ ] **Step 5: Commit.**

---

### Task 8: The decisions of an epic's design and plan

**Files:**
- Modify: `factory/decide.py`, `factory/epics.py`
- Test: `factory/tests/test_decide.py`, `factory/tests/test_epics.py`

**Interfaces:**
- Consumes: Tasks 3, 5 and 6.
- Produces in `factory.epics`: `PHASES = ("design", "plan", "steps")`; `phase(state: EpicState) -> str`; `phase_view(issue: Issue) -> Issue | None`: the issue with only the comments of its phase's view, None when the cut time does not parse.
- Produces in `factory.decide`: `DESIGN_STATUS = "status:design"`, `PLAN_STATUS = "status:plan"`; a private `_Unit(first_stage: str, working: str)` that each unit's rows read; `_Start` gains `working: str = BUILDING`. `StartJob`, `HandOff` and the other actions are unchanged.

The rows of "An epic in the design and plan phases" are added for issues of kind `epic`. The places where the code today assumes `fix_issue`, each generalised in this task:

| Place | Today | After |
| --- | --- | --- |
| `_Start()`'s default and `decide`'s `rows or _Start()` | `fix_issue` | the unit's first stage |
| `_job_rows` and `_done_rows` | `status:building` | the unit's working status |
| the merged row of `_open_issue_rows` | a merged pull request means `status:done` | for a small change and a step only; an epic's merge moves its phase |
| `_stage_to_restart` | a non-PR stage restarts as `fix_issue` | the unit's first stage |
| `_without_marker_rows` | `untrusted-author` for any author outside the list | a small change and an epic only |
| `_wants_to_start` (rules 5 and 6) | `choose_app`; `factory:pause` on the issue | the unit's app; `factory:pause` on the issue or, for a step, its epic |
| rule 7 | `status:building` at a start | the start's working status |
| `_closed_issue` (rule 2) | `status:done` only with a merged pull request | a closed epic keeps `status:done` and otherwise loses its status |

Work branches, `Closes #<issue>`, the stage label and the status after a published run are the other places; Tasks 3, 4, 10 and 11 change them.

- [ ] **Step 1: Write the failing tests**, with helpers that build an epic with its design and plan pull requests at given merge times and comments at given times, and markers from `compose`: a fresh trusted epic starts `design` with `status:design`; it starts for a new app's name; a label from an untrusted actor does nothing; an untrusted author gets `untrusted-author`, and a trusted restatement starts the design; a `design` run's question and a trusted reply start `design` again; a `design` run that ended `done` with an open pull request keeps `status:design`, and plan 3's rows run on it (a failed check starts `fix` at round 1, passing checks hand it over, and the epic keeps `status:design` after the hand-off); a closed design pull request gets `pr-closed`, and `/factory retry` starts `design`; a merged design pull request starts `plan` with `status:plan`, and neither the design run's `done` marker nor a design-phase question with a reply written before the merge is read; a trusted comment written before the merge is not a reply in the plan phase; the plan phase needs an app that exists (`needs-app` otherwise); a `plan` run that ended `done` keeps `status:plan` while its pull request is open; a merged plan pull request starts no `plan` run; a `revise` job still running on a merged design pull request gives `status:plan` and starts nothing; after it is published, the epic settles and then starts `plan`; `factory:pause` on the epic and halt give `status:queued`; a closed epic keeps `status:done` and otherwise loses its status; an epic and a small change are started in the order of their numbers; `decide` stays deterministic.
- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement**, keeping each row a small named function as plan 3 does.
- [ ] **Step 4: Run the suite and the checker.**
- [ ] **Step 5: Commit.**

---

### Task 9: The decisions of the steps, the split and done

**Files:**
- Modify: `factory/decide.py`, `factory/epics.py`
- Test: `factory/tests/test_decide.py`, `factory/tests/test_epics.py`

**Interfaces:**
- Consumes: Tasks 4 to 8.
- Produces in `factory.epics`:
  - `STANDINGS = ("not_started", "in_progress", "taken_over", "finished", "dropped")`
  - `@dataclass(frozen=True) class Write: kind: str; step_id: str = ""; issue: int = 0; title: str = ""; body: str = ""`, with `WRITE_KINDS = ("create", "close-duplicate", "rewrite", "close-removed", "close-finished", "checklist")`
  - `step_issues(epic: Issue, issues: Mapping[int, Issue]) -> tuple[dict[str, Issue], tuple[Issue, ...]]`: the step issue of each identifier and the duplicates
  - `standing(step: Issue, started: bool) -> str`
  - `next_step(plan: plan.Plan, by_id: Mapping[str, Issue]) -> plan.Step | None`
  - `may_start(step: plan.Step, plan: plan.Plan, by_id: Mapping[str, Issue], standings: Mapping[int, str]) -> bool`: the conditions of the order (every step before it closed, every dependency finished); pause, halt and the rest stay in `decide`
  - `blocked(step: plan.Step, by_id: Mapping[str, Issue], standings: Mapping[int, str]) -> bool`: a dependency is dropped
  - `planned_writes(epic: Issue, documents: EpicDocuments, by_id: Mapping[str, Issue], duplicates: Sequence[Issue], standings: Mapping[int, str], repository: str) -> tuple[Write, ...]`: the split's writes in their order, with the title and body of a create or rewrite from `compose.step_title` and `compose.step_body`, and the checklist section from `compose.checklist`
  - `summary_entries(plan: plan.Plan, by_id: Mapping[str, Issue]) -> tuple[compose.SummaryEntry, ...]`
- Produces in `factory.decide`:
  - `SyncSteps(issue: int, digest: str, writes: tuple[epics.Write, ...])`, `describe()`: `issue #<n>: sync the step issues with the plan (<k> writes)`
  - `FinishEpic(issue: int, entries: tuple[compose.SummaryEntry, ...])`, `describe()`: `issue #<n>: post the epic's summary`
  - `PostNotice(issue: int, key: str, digest: str = "")`; `Action` gains `SyncSteps` and `FinishEpic`
  - `_step_started(issue: Issue, jobs: Sequence[JobView], bot: Bot) -> bool`

The rows of "An epic in the steps phase", "The step issues of an epic" and "A step issue" are added. Details that decide ties:

- A step's rows read its epic from the snapshot (`issue.step.epic`), which must be a counting epic whose `steps` hold the step issue's number; otherwise the step does not count.
- The digest a step's rows compare is the step's in `documents.plan` (`plan.REMOVED` when the identifier is no longer there) against `issue.step.digest`; with `documents` None the comparison is skipped for the poll.
- A `step-changed` notice counts as present when any marker of the step's stream is that notice with that digest, not only the newest.
- "The summary for the same steps" is a summary marker in the view whose `steps` equals the identifiers and issue numbers of the current entries.
- While any epic is unreadable, rule 1 closes no job of an issue the snapshot does not hold.

- [ ] **Step 1: Write the failing tests**, with step issues and step bodies built by `compose.step_body` and the plan by `plan.parse`: a merged plan with no step issues gives `SyncSteps` with a create for each step in plan order and starts no step; a split in sync gives no `SyncSteps`; a not-started step issue edited by a person is rewritten; a started one is not rewritten, and gets `step-changed` once for its new digest, also after a reply and a run, and again for a later digest; a removed step not started is closed as not planned, and a removed step in progress gets `step-changed` with `plan.REMOVED`; a finished step is left alone; an open step issue with a merged pull request gets `close-finished` and `status:done`; two step issues for one step give a `close-duplicate` for the higher, not-started one; a checklist that differs, or an epic body without one, gives the checklist write last; a plan that is not visible gives nothing; an invalid or missing plan gives `plan-invalid` once and `status:needs-human` and starts no step; the next step starts with `status:building` when it may start; a step that waits for earlier steps gets no status; a step whose dependency is open waits, and one whose dependency is dropped waits while the epic gets `step-blocked` once; all steps closed give `FinishEpic` and `status:done`, and with the summary already in the view only the status; a step added after done gives `SyncSteps` and `status:building` again; a step issue another account created, one without `factory:step`, one whose marker names another epic and one whose identifier is not in the plan start nothing; `factory:pause` on the epic stops its steps' starts and not the split; a step run's question and a trusted reply start `step` again; plan 3's rows run on a step's pull request, with fix rounds, the hand-off and revise runs; a step job stays open while its epic is unreadable; a closed step issue follows rule 2.
- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the suite and the checker.**
- [ ] **Step 5: Commit.**

---

### Task 10: The split and the summary on GitHub; publishing by kind

**Files:**
- Create: `factory/split.py`
- Modify: `factory/publish.py`, `factory/tests/fakes.py`
- Test: `factory/tests/test_split.py`, `factory/tests/test_publish.py`

**Interfaces:**
- Consumes: Tasks 3 to 9.
- Produces `factory.split`:
  - `MAX_SYNC_WRITES = 10`
  - `@dataclass(frozen=True) class Splitter: github: GitHub; config: Config; bot: Bot; documents: Callable[[Issue], EpicDocuments | None]`: `documents` reads the epic's documents at `main`'s head now, after fetching the mirror when it lacks that head (Task 11 builds it)
  - `sync(epic: Issue, action: SyncSteps) -> int`: the number of writing requests made. It makes none when `documents(epic)` is None or its `digest` is not `action.digest`. Otherwise it makes the action's writes in order, each after the fresh read of "The split's writes", skipping a write that read shows is no longer needed, and stops before the request that would exceed `MAX_SYNC_WRITES`. A 422 from an attach is tolerated when a fresh listing of the epic's sub-issues then shows the issue attached; otherwise it is raised. A `GitHubError` ends the sync where it happened; the next poll plans what is left
  - `finish(epic: Issue, action: FinishEpic) -> bool`: posts `compose.epic_summary(action.entries)` on the epic unless its fresh comments hold a summary marker for the same steps; True when it posted
- Produces in `Publisher`:
  - `publish` and `give_up` take the branch from the request, which must be one of `work_branches(issue.number)` and, for a stage that opens its own pull request, `branch_for(issue.number, STAGE_KINDS[stage])`; anything else is the `SpoolError` of a wiring bug, as today
  - the pull request body gets the lead of the branch's kind (`compose.pull_request_body(..., kind=, epic=, step_id=)` with the request's `epic` and `step_id`); the stage label is `STAGE_LABELS[kind]`, with `STAGE_LABELS = {"fix": "stage:fix", "design": "stage:design", "plan": "stage:plan", "step": "stage:step"}`
  - the status after `done` is the kind's working status, `WORKING = {"fix": BUILDING, "step": BUILDING, "design": DESIGN_STATUS, "plan": PLAN_STATUS}`; `usage_limit` and the other outcomes as today. A `fix` or `revise` run whose pull request GitHub no longer shows open sets no status label
  - the bundle check gets `bundle_check.Documents(kind, request["app"], issue.number)` for a design or plan branch
  - `post_notice(issue: Issue, key: str, digest: str = "") -> None`: a notice with a digest is skipped when the fresh stream holds that notice with that digest anywhere; `step-changed` goes on the issue's open pull request when there is one, as `fix-rounds-exhausted` does
- `FakeGitHub` gains: a `POST <repo>/issues` creates an issue with the next number, an `id` of its own and the bot as `user`, which later listings of `<repo>/issues` whose `labels` parameter names one of its labels include; a `POST <repo>/issues/<n>/sub_issues` adds the issue with that `id` to the listing of that path; a `PATCH <repo>/issues/<n>` changes the fields of an issue it created or was given in `answers`; `issue(number) -> dict` returns its current fields

- [ ] **Step 1: Write the failing tests.** `test_split.py`: a sync creates and attaches each missing step issue in plan order, with the title, body and label of compose; a sync interrupted after each one of its writes (a `fail_once` on each path in turn) and repeated ends with one issue per step, attached once, and the same checklist; two polls that decide the same split make the writes once; an orphan from an interrupted create is attached and not created again; a 422 from an attach that a fresh listing shows done is tolerated; a `PLAN.md` whose digest changed between the decision and the sync makes no write; a rewrite, a close of a removed step and a close of a duplicate are each skipped when the fresh read shows a run marker or a pull request from the step's branch; a finished step is closed as completed only when its pull request is merged; the epic's body edited by a person between the poll and the sync keeps that person's text byte for byte, CRLF line ends included, and only the section changes; with more writes than `MAX_SYNC_WRITES`, the sync stops at the limit and a second sync does the rest; `finish` posts the summary once and a repeat posts nothing. `test_publish.py`: a `design` run that ends `done` pushes `factory/design-<epic>`, opens a draft pull request whose body starts with the design lead, labels it `stage:design`, comments on the epic and sets `status:design`; a `plan` run likewise with `stage:plan` and `status:plan`; a `step` run's body starts with `Closes #<step issue>` and the step line, labelled `stage:step`, `status:building` on the step issue; a `fix` run on a design pull request keeps `status:design`; a `revise` run on a pull request merged meanwhile comments on it and sets no status; a design bundle that changes application code is rejected with the path; a request whose branch belongs to another issue or does not fit its stage raises `SpoolError` before anything is written; `step-changed` goes on the step's open pull request, once per digest; every label the code names (`snapshot.EPIC_LABEL` and `STEP_LABEL`, the status constants of `decide`, `publish.STAGE_LABELS`) is a label of `config.toml`.
- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the suite and the checker.**
- [ ] **Step 5: Commit.**

---

### Task 11: The dispatcher runs epics

**Files:**
- Modify: `factory/dispatcher.py`, `factory/runner.py`
- Test: `factory/tests/test_dispatcher.py`, `factory/tests/test_runner.py`

**Interfaces:**
- Consumes: everything above.

`tick`: after `snapshot.fetch(github, config, bot)`, when an epic `needs_documents` and the mirror lacks `snapshot.main_sha`, `git.ensure_mirror` runs once, but not with `--dry-run`, which writes nothing and then reads what the mirror has; then `epics.with_documents(current, gitops.MirrorReader(settings.mirror), config)`. The `Git` protocol gains what the dispatcher now calls. A failure of the fetch is logged and the poll goes on, with the documents of a `main` the mirror lacks left as None.

`_start_job` by stage:

| Stage | Branch | Base | `context.md` | `job.json` and `request.json` |
| --- | --- | --- | --- | --- |
| `design` | `branch_for(epic, "design")` | the branch's head in the mirror, else `main` | `jobs.context(epic)` | `epic` = the epic |
| `plan` | `branch_for(epic, "plan")` | the same | the same, with `jobs.design_section` from the documents at the mirror's `main` | `epic` = the epic |
| `step` | `branch_for(step issue, "step")` | the same | `jobs.context(step issue, lead=jobs.step_lead(...))` | `epic`, `step_id`, `title` from the plan |
| `fix`, `revise` | the open pull request's `branch`, which must be one of `work_branches(issue)` | the pull request's head, as today | as today, and on a step's pull request with the step's lead | `epic` and `step_id` of the unit |

For a `step`, and for a `fix` or `revise` run on a step's pull request, the plan is read with `epics.documents` at the mirror's `main` after `ensure_mirror`. A first `step` run needs the step in a valid plan with the digest of the step issue's marker; otherwise the action fails with the new recoverable `PlanChanged` and nothing is submitted, and the next poll decides again. A `fix` or `revise` run whose step is no longer in the plan gets the lead's place filled by the line "The plan on main no longer holds this step."

Applying the new actions: `SyncSteps` calls `splitter.sync`, `FinishEpic` calls `splitter.finish`, `PostNotice` passes its digest. `build_dispatcher` builds the `Splitter` with a `documents` function that fetches the mirror when it lacks `main`'s head on GitHub and then reads with `epics.documents`. `_issue_of` accepts a request whose branch is one of `work_branches(number)`. A `SyncSteps` that makes no write because the plan changed logs `issue #<n>: the plan changed since the poll; the split waits for the next one`.

The runner's `_unsupported`: for the stage `design`, when the checkout holds no `apps/<app>/`, there is no toolchain to check and the run goes on; the agent creates the app with `scripts/new_app.py`.

- [ ] **Step 1: Write the failing tests.** A snapshot with a fresh epic leads to a `design` job on `factory/design-<epic>` from `main`, whose `job.json` has `epic` and whose `context.md` holds the epic's text; a merged design leads to a `plan` job whose context names the merged design's path; a split plan leads to a `step` job on `factory/step-<n>` whose context starts with the step's quoted text from `main`, the overview and the paths, and whose `job.json` holds `epic`, `step_id` and the plan's title; a step whose text changed on `main` after the poll starts nothing; a `fix` job on a design pull request works on its branch; `SyncSteps` and `FinishEpic` reach the splitter; the mirror is fetched in a tick only when it lacks `main`'s head, and `--dry-run` fetches nothing, writes nothing and makes no request that writes; a request on a step branch is read back to its issue by `job_views`. `test_runner.py`: a `design` job for an app that does not exist is not refused, and a `step` job for a missing app still is.
- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the suite and the checker.**
- [ ] **Step 5: Commit.**

---

### Task 12: Documents, skills and the guide

**Files:**
- Modify: `docs/factory/DESIGN.md`, `docs/factory/HOST_SETUP.md`, `factory/AGENT_CONTRACT.md`, `README.md`, `.github/ISSUE_TEMPLATE/epic.yml`, `.claude/skills/factory-design/SKILL.md`, `.claude/skills/factory-plan/SKILL.md`, `.claude/skills/factory-implement/SKILL.md`, `AGENTS.md` (only if a sentence is now untrue)
- Test: `factory/tests/test_deploy_files.py`, `factory/tests/test_harness_files.py`

What must be true afterwards:

- **The design.** The build order marks step 4 as built. Section 6.2 describes the epic pipeline as built: the work branches, the phases from merges, the step issues and how they count, the split's writes in their order, the checklist section, the summary without closing the epic, and the plan changes table; section 15 lists decisions 1 to 15 under "Made by the author, open to correction".
- **The host guide.** "What is built and what is not" no longer lists the epic pipeline. The operating section gains `factory:epic` among the labels a person applies and `factory:step` among the labels the dispatcher applies; what `status:design` and `status:plan` mean; the signals at each point (the table above in plain words); the three new notices quoted exactly; how to change a plan mid-epic; what the work branches are; and, under "When nothing seems to happen", a plan that is not visible yet, a step waiting for an earlier one, and the settle wait after a pull request merged during a run. "Updating" says that the update to build step 4 adds no variable: pull, rebuild the image, restart both.
- **The contract.** The stage table and "For the runner and the dispatcher" say that the stages `design`, `plan` and `step` run; `job.json`'s `epic`, `step_id` and a step's title; what a step's `context.md` starts with; what the finish check verifies on a design or plan branch; that a commit message may name only `#<step issue>` in a step run and `#<epic>` in a design or plan run; and that the dispatcher writes the pull request's lead.
- **The skills.** `factory-design` says that the epic directory must be the only `apps/<app>/docs/epics/<epic>-<slug>/`, which files a design may change, and that the app's name comes from `job.json`. `factory-plan` lists the rules the parser added (at most 30 steps, no code fence, no HTML comment, nothing else in a step section) and says that the finish check runs the linter against the base. `factory-implement` names the headings of a step's `context.md` and says that the dispatcher writes `Closes #<step issue>`.
- **The README.** The status table shows the epic track as built, the steering table gains the epic's signals, and the epic section loses "designed, not built yet" and the paragraph on handling epics by hand.
- **The epic form** no longer says that the epic pipeline is not built and that a maintainer handles epics by hand; it says that the factory opens the design pull request once a maintainer applies the label.

Plain words, short sentences, present tense, no em dashes; nothing described as working that is not built.

- [ ] **Step 1: Write the failing tests.** `test_deploy_files.py`: the guide names `factory:epic`, `factory:step`, `status:design` and `status:plan`, the three work branch patterns, and the exact texts of `plan-invalid`, `step-blocked` and `step-changed`; the epic form says the factory opens a design pull request once the label is applied, a test that replaces the one that pinned "not built", since that behaviour is gone. `test_harness_files.py`: `factory-implement` names the headings `## Step`, `## Plan overview` and `## Documents`; `factory-plan` names the limit of 30 steps and the ban on code fences; `factory-design` names the epic directory rule; the contract says that the stages `design`, `plan` and `step` run.
- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Write the changes.**
- [ ] **Step 4: Run the suite and the checker.**
- [ ] **Step 5: Commit.**

---

## After the tasks

1. A review of the whole branch, then one wave of fixes.
2. One pull request for the whole branch, merged when its checks are green. Nothing is deployed half-wired: the decisions of Tasks 8 and 9 start runs that only Tasks 10 and 11 can publish and start, so no task's commit goes to the host on its own. The new linter runs on this pull request itself, with `--plan-base`; the pull request's branch is no design or plan branch, so its own review keeps the code prompt.
3. Redeploy on the host: `factory:halt`, pull, rebuild the image (the harness digest now covers `factory/plan.py`, `factory/epics.py` and `factory/split.py`), restart both, remove `factory:halt`. No environment variable changes; `python3 -m factory.labels` shows the labels up to date.
4. The rehearsal, on AirCase. A trusted person opens this epic with the Epic form and applies `factory:epic`:

   - **Title:** Epic: Copy a case reference for lesson material
   - **App:** `aviation-investigations`
   - **The problem and who has it:** Flight instructors who build case-based lessons copy each case's NTSB number, date, place and aircraft into their handouts by hand. The case page offers a copy button only for the case number, and only when no report link is resolved.
   - **What it must do:** A "Copy reference" action on the case page copies one plain-text reference: the NTSB number, the event date, the location, the aircraft (make and model, every aircraft of a multi-aircraft event), the NTSB report link or the labelled search fallback, the case's AirCase link, and the data snapshot date. On the Compare page, "Copy references" copies one reference per compared case, in the tray's order. A failed copy is announced accessibly, as the existing copy buttons do, and both actions are hidden in print.
   - **Out of scope:** citation styles such as APA, files to download, any change to the server, the database or generated text.
   - **Constraints:** no new dependency; offline tests only, in the `unit` and `web` projects.
   - **How we will know it works:** unit tests of the reference of a case with a report link, a case with the search fallback, a multi-aircraft event and a case without a location; web tests that each action copies that text and announces a failure; `pnpm typecheck && pnpm lint && pnpm test` passes.

   The plan should come out at about three steps: the reference as a pure function in `shared/` with its unit tests, the case page action with a web test, and the Compare page action with a web test. Watch, in order: the design pull request with `status:design` and the document review; a `/factory revise` on it; the merge, then the plan pull request with `status:plan` and the linter in its `repository` check; the merge, then the split (three step issues attached as sub-issues, the checklist in the epic's body); each step's pull request, its checks, review, fix rounds if any and hand-off; a small merged change to `PLAN.md` that rewords a step not started yet, and its issue's body following it; the summary and `status:done` after the last merge. Write down, for "As built", every API answer that differed from this plan, starting with the items marked "to confirm on the first live run". A formatter for AirCase, the follow-up its `factory.toml` names, was considered for the rehearsal and set aside: it reformats the whole app in one step, a diff too large to watch the pipeline by, and it is a chore for the `factory:fix` track.
5. Write this plan's "As built" section from the reviews and the rehearsal.

---

## As built

This plan was carried out task by task, each with its own review and fix rounds, and then a review
of the whole branch. The reviews changed a number of details, so where a task's text above and the
code differ, the code and [the design](../DESIGN.md) are right. The task texts are kept as the
record of what was planned. The rulings that changed how an epic moves are in
[Rulings made during the build](#rulings-made-during-the-build); they are not repeated here. The
other differences that matter:

- **Job files.** `job.json` holds `epic` as `0` and `step_id` as `""` for a run that belongs to no
  epic or step, not `null`, and every `job.json` holds `plan_base`: the head of `main` on a plan
  branch and `""` on any other. The agent contract says so.
- **The unit of a run.** A module the file structure does not list, `factory/units.py`, holds the
  unit of work a run belongs to (its branch, its epic and its step) and what a run needs before it
  starts. It brings two recoverable errors: `NotReady`, when the mirror does not yet show what the
  run needs, such as the design's merge in a plan run's base or a dependency's merge in a step
  run's, and `PlanChanged`, when a step's first run would build another text than its step issue
  was made from. Either fails the action for the poll, and the next poll decides again.
- **The split's result.** `Splitter.sync` returns a `SyncResult`, the number of writing requests
  and the reason the sync ended (`split.SYNC_REASONS`), instead of an integer, and the dispatcher
  logs one fixed line for each reason but `done`.
- **The create.** A create is up to three requests (the issue, the label when GitHub's answer lacks
  it, and the attach) and starts only when all three fit within `MAX_SYNC_WRITES`, so a sync never
  leaves an orphan of its own making. Its guard looks through the epic's sub-issues, the open
  `factory:step` issues and one page of the bot's own open issues, where an orphan whose label
  GitHub dropped shows, and then only labels and attaches.
- **The epic, read afresh.** The checklist write is planned only once every step of the plan has an
  issue. The splitter reads the epic again just before it writes the checklist, and `sync`, the
  checklist write and `finish` write nothing for an epic that the fresh read shows closed or
  without `factory:epic`.
- **A unit merged before its run is published.** A design or plan run whose branch already has a
  merged pull request, and a fix or revise run whose pull request GitHub shows merged, push none of
  their commits, open or change no pull request, post no thread reply and set no status label; the
  run's comment says why the commits were not published. What the unit was found in is stored with
  the outcome, so a repeat does what the first call did. Task 10 asked only for the missing status.
- **The finish check's plan base.** The finish check starts the repository checker with
  `--plan-base` on every run, with the job's `plan_base` when it is a full commit id and the job's
  base otherwise (Task 7 named the base alone), so a run that touches any plan is held to the
  rules of a change.
- **The linter.** Besides the rules of Task 2 it refuses a `PLAN.md` that is a link.
- **The plan format.** `factory/PLAN_FORMAT.md` states every rule the parser applies, and these
  grew beyond Task 1's list: a fence after quote and list markers, HTML blocks, link reference
  definitions and underlines in the Overview, bidirectional controls and line separators, a closing
  run of `#` in a title, the one-space rules of the title and field lines, and the cap of 100
  problems.
- **Closing keywords.** `hygiene.closes_epic` finds a closing keyword before any reference GitHub
  resolves to the epic: `#<n>`, `GH-<n>`, `owner/repo#<n>` and a link to its issue or pull request
  page, leading zeros included.
- **The runner.** A design run skips the toolchain check only when nothing exists at the app's
  path; a broken link or a `factory.toml` that does not load there is refused as for any run.

Known limits, each a candidate for later work:

- A person who detaches a closed step issue, lets the split create a new one, then reopens and
  reattaches the old one gets a second run for that step, and the newer issue's pull request is
  left without the factory's attention until a person closes it. An open step issue that is
  detached is found by the create's guard and attached again, labelled again when it lacks
  `factory:step`. The ruling above names a started step issue; with the guard as built, only a
  closed one leads to a new issue.
- An issue with more comments than the factory reads (ten pages of a hundred) stays unreadable.
  An unreadable epic or step issue keeps its finished jobs unpublished, and they hold every start
  in the factory, not only its epic's, until a person closes the issue. An unreadable step issue
  also holds its epic's split and summary. Removing its label does not help, since the snapshot
  reads every open step issue of the epic in full, labelled or not.
- A start that fails on every poll, such as a step whose dependency's merge is not in the head of
  `main` the poll saw, keeps the factory's one start slot, and the issue shows its working status
  although nothing runs. The dispatcher logs the fixed reason (`units.NotReady`,
  `units.PlanChanged`); a person removes the cause or pauses the issue.
- A step's pull request can still change its epic's `PLAN.md`: only the `factory-implement` skill
  forbids it, and no check does, so a person looks at each step's diff for it.
- A notice that is the newest marker of the view is not posted again when its cause returns after
  having been cleared (`needs-app`, `plan-invalid`, `step-blocked`); the status label still shows
  it.
- A `step-changed` notice posted on a pull request is posted once more on the step issue when that
  pull request is closed. A step's text that changes, changes back and then changes to the first
  new version again while the step is in progress is not announced a second time.
- A checklist that would make an epic's body longer than GitHub allows (65,536 characters) is not
  written, and then no step of that epic starts until a person shortens the body.
- An open step issue of the bot that a person attached to another parent makes each poll's attach
  fail, and holds the epic's starts, until the person detaches it.
- Once the removal of a plan's highest identifier has merged, a later change can reuse it unseen
  (`factory/PLAN_FORMAT.md`, "Changing a plan").
- An epic whose sub-issue listing is longer than one page of 100 is unreadable.
- After a design that scaffolds a new app merges, the plan phase needs the app on `main`; when
  GitHub lists the merge before the app's directory, the epic asks with `needs-app` and needs a
  reply.
- A fix or revise run on a design or plan pull request holds every start until ten minutes after
  it is published when the pull request merges within those ten minutes, or merged while the run
  was going: its comment is on a pull request the epic no longer reads, so its job counts as
  settling for the whole window. The next phase starts when the window ends.

The first live run was asked to confirm what the table "The GitHub API this plan uses" marks as
not documented, and [From the rehearsal](#from-the-rehearsal) says what it showed:

- that each entry of `GET /issues/<epic>/sub_issues` is a full issue object with `id`, `number`,
  `user`, `labels`, `state`, `state_reason` and `body`, and how many sub-issues GitHub allows a
  parent (a plan holds at most 30 steps);
- that `POST /issues` keeps the labels for the App's Issues write permission (when the answer lacks
  the label, the create adds it with `POST /issues/<n>/labels`);
- that attaching an issue that is already attached answers 422 (the splitter accepts a 422 that a
  fresh listing shows attached);
- the order of a merge's effects: whether `merged_at` can show before `refs/heads/main` moves (the
  ancestor test turns that into a wait either way);
- and what the rulings ask the rehearsal to watch: the plan phase of an epic that creates a new
  app, and the settle wait after a merge during a run.

Already confirmed against GitHub on 2026-11-28, on this repository's own pull requests: an entry of
the pull request list carries `merge_commit_sha`, so the snapshot's read of a merged plan pull
request by number is only a fallback.

### From the rehearsal

The first live epic ran on 2026-11-28 on AirCase:
[#14, "Copy a case reference for lesson material"](https://github.com/Marfusios/ai-apps/issues/14),
filed as "After the tasks" words it. From the label to `status:done` it took 2 hours 35 minutes,
with one person reading and merging each pull request. The agent's runs took 65 minutes of that,
not counting the two fix runs below.

| What | Run | Result |
| --- | --- | --- |
| Design | 8 min | [#15](https://github.com/Marfusios/ai-apps/pull/15): `DESIGN.md` and the app's `AGENTS.md` |
| `/factory revise` on the design | 4 min | one commit, `DESIGN.md` only |
| Plan | 3 min | [#18](https://github.com/Marfusios/ai-apps/pull/18): `PLAN.md`, three steps |
| A review on the plan, one thread | 4 min | one commit to `PLAN.md`, a reply in the thread, the thread resolved |
| Split | two polls | step issues #19, #20 and #21 attached to the epic, then the checklist |
| S1 | 16 min | [#22](https://github.com/Marfusios/ai-apps/pull/22) |
| S2 | 15 min | [#24](https://github.com/Marfusios/ai-apps/pull/24) |
| S3 | 15 min | [#25](https://github.com/Marfusios/ai-apps/pull/25) |
| Summary | the poll after the last merge | the summary comment and `status:done`; the epic stays open |

What the run showed to work as planned:

- **The phases.** Each phase started from the merge before it, with its status label, its branch
  (`factory/design-14`, `factory/plan-14`, `factory/step-<step issue>`), its `stage:` label and its
  lead line. The review workflow chose the document prompt for the design and the plan by the
  branch name.
- **Every pull request's own life.** The epic's five pull requests and the small change #17 went
  through the checks and the hand-off. The second-model review could not run on any of them, because the OpenAI organisation of the
  repository's key does not allow Codex; the `review` check passed as "could not run", and every
  hand-off said that no second model had read the change.
- **Revise runs on documents.** `/factory revise` on the design and a review thread on the plan
  each gave one commit within the branch's scope. The plan's thread got a reply naming the commit
  and was resolved.
- **The split.** One sync created the three step issues, about three seconds each, and attached
  each one. The next poll wrote the checklist under the person's text. Each step's line was ticked
  in the poll after its merge.
- **A plan change on `main`.** After S1 had merged and before S2 started, a person merged
  [#23](https://github.com/Marfusios/ai-apps/pull/23), one more criterion for S3. The linter
  judged it as a change in the `repository` check. Seven seconds after the merge a sync rewrote
  step issue #21 with the new text and digest and left #19 and #20 alone. S3's run later built
  that criterion, tests included.
- **Steps in order.** Each step started only after the step before it had merged, in the poll
  after the last sync that the merge called for (the checklist's tick, and once the rewrite of
  #21). No start was held as `NotReady`, and the dispatcher logged no warning and no error in the
  whole run: 61 lines, ten of them starts.
- **The end.** The merge of a step's pull request closed its issue through `Closes #<n>`, the
  next poll set `status:done` on it, and after the last one the factory posted the summary and
  set `status:done` on the epic.

What GitHub answered, for the list above:

- An entry of the sub-issue listing is a full issue object, with `id`, `number`, `user`, `labels`,
  `state`, `state_reason` and `body`.
- The step issues carry `factory:step` from their creation: the label event follows the creation
  by two seconds, as it does on an issue a person creates with a label in the same request.
- Not exercised: an attach that answers 422, a parent with more sub-issues than GitHub allows, a
  merge whose `merged_at` shows before `main` moves, an epic that creates a new app, and a run
  still going when its pull request merges.

What the run found:

- **A flaky test of the app stops a document.** The app's check runs on a design pull request
  too, and one web test of AirCase failed about one run in three. The fix run on the design
  branch found the cause in nine minutes. It may commit documents only, so it ended `failed` with
  the cause and a follow-up. A person filed the cause as
  [#16](https://github.com/Marfusios/ai-apps/issues/16) with `factory:fix`, and thirteen minutes
  later the factory had [#17](https://github.com/Marfusios/ai-apps/pull/17), a fix in the test.
  No check failed after it merged.
- **A retry with nothing to fix.** The person ran the failed check again, it passed, and
  `/factory retry` then started a fix run that was given no failed check. It ran the app's check
  itself, met the same flaky test in its own container and failed again. The retry of a fix run
  now reads the head's checks first: a failed one starts the run, passed ones hand the pull
  request over, and unfinished ones are waited for
  ([plan 3's table](03-checks-and-review.md#how-a-pull-request-moves)). This change came with
  this section.
- **The settle wait also follows a run that ended just before the merge.** The design was merged
  69 seconds after its last fix run was published, and the plan started nine minutes later. The
  plan was merged four minutes after its revise run, and the split followed six minutes later. A
  fix or revise run comments on its pull request, the epic no longer reads a merged pull request,
  and so the job counts as settling for the whole ten minutes. The known limit above is reworded
  for it. A job of an earlier phase could be left out of that wait; it is a follow-up, because the
  wait also covers a usage limit that such a run may have ended with.
- **One slot, in practice.** The small change #16 started while the epic waited for a person, the
  epic's retry showed `status:queued` behind it, and it started in the poll after that run was
  published.
- **A command must be the comment's first characters.** One `/factory revise` was posted from a
  shell that rewrote the leading slash into a path. The factory ignored it, as it must, and
  handed the pull request over. Post commands from the web page or from a file.
- **The log.** A sync of one write was logged as "1 writes"; it now says "1 write".

Follow-ups the run leaves, besides the three the agent reported on its pull requests:

- Leave a job of an earlier phase out of the settle wait, with another guard for a usage limit.
- Decide whether a pull request that changes only an app's documents needs the app's whole check:
  it costs three minutes on each design and plan, and it ties a document to the app's tests.
- Give the review a key of an organisation that allows Codex, or another second model. Done on
  2026-11-30 in another way: the review now calls the provider's API itself (design section 11).
