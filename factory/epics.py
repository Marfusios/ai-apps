"""An epic: its documents on `main` (read from the mirror as data), its phase, and its steps' standing and writes."""

import hashlib
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Protocol

from factory import compose, jobs, plan
from factory.config import Config
from factory.gitops import SHA, GitError, GitOutputTooLarge
from factory.snapshot import STEP_LABEL, EpicDocuments, EpicState, Issue, Snapshot, github_time

EPICS_ROOT = "apps/{app}/docs/epics"
DESIGN_FILE = "DESIGN.md"
DESIGN_FILES = ("AGENTS.md", "README.md", "factory.toml", ".env.example")  # the files a design may change in an app
PLAN_FILE = "PLAN.md"
DOCUMENT_SUFFIXES = (".md", ".txt", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")  # a design's files under docs/
SCOPED_KINDS = ("design", "plan")  # the branch kinds whose commits may change only documents


class Mirror(Protocol):
    """What this module asks of the dispatcher's mirror; `factory.gitops.MirrorReader` is one.

    Every method takes a full commit id and a strict path, and raises `GitError` when git itself fails.
    """

    def has_commit(self, sha: str) -> bool: ...

    def is_ancestor(self, ancestor: str, descendant: str) -> bool: ...

    def list_directory(self, commit: str, path: str) -> tuple[tuple[str, str], ...] | None: ...

    def read_file(self, commit: str, path: str, limit: int) -> bytes | None: ...


def _is_commit(sha: object) -> bool:
    return isinstance(sha, str) and SHA.fullmatch(sha) is not None


def epic_directories(names: Iterable[str], epic: int) -> list[str]:
    """Every name that `plan.EPIC_DIRECTORY` matches in full with the number `epic`, in the order given.

    A number with a leading zero is another epic's: the pattern does not match it. A name of more than
    `plan.MAX_EPIC_DIRECTORY_CHARS` characters is no epic's directory.
    """
    found = []
    for name in names:
        short = isinstance(name, str) and len(name) <= plan.MAX_EPIC_DIRECTORY_CHARS
        match = plan.EPIC_DIRECTORY.fullmatch(name) if short else None
        if match is not None and int(match.group(1)) == epic:
            found.append(name)
    return found


def epic_directory(names: Iterable[str], epic: int) -> str | None:
    """The one name that `epic_directories` finds; None for none or several."""
    found = epic_directories(names, epic)
    return found[0] if len(found) == 1 else None


def document_paths(app: str, directory_name: str) -> tuple[str, str, str]:
    """The epic's directory, its `DESIGN.md` and its `PLAN.md`, as paths under the repository's root."""
    directory = f"{EPICS_ROOT.format(app=app)}/{directory_name}"
    return directory, f"{directory}/{DESIGN_FILE}", f"{directory}/{PLAN_FILE}"


def _is_odd_character(char: str) -> bool:
    """A backslash, the mark of bytes that were not UTF-8, or a control, format, private, unassigned or surrogate
    character."""
    return char in ("\\", "\N{REPLACEMENT CHARACTER}") or unicodedata.category(char).startswith("C")


def _is_plain_path(path: object) -> bool:
    """A string of non-empty components, none of them `.` or `..` and none holding an odd character."""
    return (isinstance(path, str) and not any(map(_is_odd_character, path))
            and all(name not in ("", ".", "..") for name in path.split("/")))


def is_epic_directory(name: object, epic: object) -> bool:
    """Whether `name` is a directory name of the epic `epic`: what `epic_directories` finds."""
    return isinstance(epic, int) and isinstance(name, str) and epic_directories([name], epic) == [name]


def _is_design_scope(path: str, app: str, epic: int) -> bool:
    if path == "apps/README.md":
        return True
    parts = path.split("/")
    if len(parts) < 3 or parts[:2] != ["apps", app]:
        return False
    if len(parts) == 3:
        return parts[2] in DESIGN_FILES
    below = parts[3:]
    if parts[2] != "docs" or any(name.startswith(".") for name in below) or not below[-1].endswith(DOCUMENT_SUFFIXES):
        return False
    if below[0] != "epics":
        return True
    # under epics/ only the design's own directory, and never a plan
    return len(below) >= 3 and is_epic_directory(below[1], epic) and below[-1] != PLAN_FILE


def names_a_path(app: object, epic: object) -> bool:
    """Whether an app and an epic number can be part of a path: a usable app name and a positive number."""
    return (isinstance(app, str) and jobs.APP.fullmatch(app) is not None and len(app) <= jobs.MAX_APP_CHARS
            and isinstance(epic, int) and not isinstance(epic, bool) and epic > 0)


def outside_scope(kind: str, app: str, epic: int, changed: Sequence[str],
                  plan_directory: str | None = None) -> list[str]:
    """The changed paths that a branch of this kind may not change, in the order given.

    A design may change the apps catalog, the files of `DESIGN_FILES` of its app, and under the app's `docs/` files
    whose name ends in one of `DOCUMENT_SUFFIXES` (lower case) and no file or directory whose name starts with a
    dot; under `docs/epics/` only its own epic's directory (`<epic>-<slug>`), and never a `PLAN.md`. A plan may
    change one file, the `PLAN.md` of `plan_directory`, the name of the directory that holds the epic's `DESIGN.md`
    at the base commit, which the caller reads; without a usable one every path is outside. Any other kind has no
    limit here. Paths are compared exactly, case and all. A path that is no string or that no file system reads as
    one fixed path (an empty or dot component, a backslash, a control or format character) is always outside, and
    so is every path when `app` or `epic` cannot form a path. Never raises, whatever it is given.
    """
    if kind not in SCOPED_KINDS:
        return []
    if not names_a_path(app, epic):
        return list(changed)
    plain = [path if _is_plain_path(path) else None for path in changed]
    if kind == "design":
        return [path for path, ok in zip(changed, plain) if ok is None or not _is_design_scope(ok, app, epic)]
    usable = is_epic_directory(plan_directory, epic)
    allowed = f"{EPICS_ROOT.format(app=app)}/{plan_directory}/{PLAN_FILE}" if usable else None
    return [path for path, ok in zip(changed, plain) if ok is None or ok != allowed]


def _no_directory(commit: str) -> EpicDocuments:
    return EpicDocuments(commit, "", None, "")


def documents(mirror: Mirror, *, commit: str, app: str, epic: int) -> EpicDocuments:
    """The epic's documents at `commit`: the directory, and `PLAN.md` parsed with the digest of its bytes.

    No directory or several, an app name that cannot name one, and a commit that is no full id give an empty
    directory (without asking the mirror when the app or the commit is not usable). So does a listing of the epics
    directory over the readers' cap: content the mirror cannot serve as documents reads as "no directory". A
    directory without `PLAN.md`, or whose `PLAN.md` is a link or a tree, gives `plan` None. A file over
    `plan.MAX_PLAN_BYTES` gives the plan that holds the one problem `plan.parse_bytes` gives for it, and an empty
    digest, since its bytes were not read.
    A `GitError` from the mirror is the caller's to handle: `with_documents` does.
    """
    usable_app = isinstance(app, str) and jobs.APP.fullmatch(app) is not None and len(app) <= jobs.MAX_APP_CHARS
    if not usable_app or not _is_commit(commit) or not isinstance(epic, int) or isinstance(epic, bool):
        return _no_directory(commit)
    try:
        entries = mirror.list_directory(commit, EPICS_ROOT.format(app=app)) or ()
    except GitOutputTooLarge:
        return _no_directory(commit)
    name = epic_directory((entry_name for kind, entry_name in entries if kind == "tree"), epic)
    if name is None:
        return _no_directory(commit)
    directory, _, plan_path = document_paths(app, name)
    try:
        data = mirror.read_file(commit, plan_path, plan.MAX_PLAN_BYTES)
    except GitOutputTooLarge:
        return EpicDocuments(commit, directory, plan.parse_bytes(bytes(plan.MAX_PLAN_BYTES + 1), epic=epic), "")
    if data is None:
        return EpicDocuments(commit, directory, None, "")
    return EpicDocuments(commit, directory, plan.parse_bytes(data, epic=epic), hashlib.sha256(data).hexdigest())


def needs_documents(issue: Issue) -> bool:
    """Whether the epic is open, was read in this poll, and is in the steps phase: both pull requests are merged."""
    state = issue.epic
    return (issue.kind == "epic" and issue.open and not issue.unreadable and state is not None
            and state.design is not None and state.design.merged
            and state.plan is not None and state.plan.merged)


def visible(mirror: Mirror, issue: Issue, main_sha: str) -> bool:
    """Whether the plan pull request's merge is in the history of `main_sha`, which the mirror must hold.

    Both ids must be full commit ids, checked before the mirror is asked: an empty `main_sha` (the read of `main`
    failed) and a pull request without a merge commit both mean the documents are not visible yet, so the epic waits.
    """
    state = issue.epic
    merge = state.plan.merge_commit_sha if state is not None and state.plan is not None else ""
    if not _is_commit(main_sha) or not _is_commit(merge):
        return False
    return mirror.has_commit(main_sha) and mirror.is_ancestor(merge, main_sha)


def _read(mirror: Mirror, issue: Issue, state: EpicState, snapshot: Snapshot, config: Config) -> EpicState:
    app = jobs.choose_epic_app(issue, snapshot.apps, config, new_app=False)
    if app is None or not visible(mirror, issue, snapshot.main_sha):
        return state
    return replace(state, documents=documents(mirror, commit=snapshot.main_sha, app=app, epic=issue.number))


def with_documents(snapshot: Snapshot, mirror: Mirror, config: Config) -> tuple[Snapshot, tuple[int, ...]]:
    """The snapshot with the documents, at the head of `main`, of each epic that needs them and can show them, and
    the numbers, ascending, of the epics whose read failed in git.

    An epic that is not in the steps phase, has no app, or whose plan is not visible (a `main` the mirror lacks, an
    empty merge commit) keeps `documents` None and is not in the list: it waits. So does one whose read raises
    `GitError`, but that one is in the list, since nobody else would learn of it. Content the mirror cannot serve
    is not a failure: `documents` reads it as no directory. This function does no I/O of its own and logs nothing.
    """
    issues = []
    failed = []
    for issue in snapshot.issues:
        if needs_documents(issue):
            try:
                issue = replace(issue, epic=_read(mirror, issue, issue.epic, snapshot, config))
            except GitError:
                failed.append(issue.number)
        issues.append(issue)
    return replace(snapshot, issues=tuple(issues)), tuple(sorted(failed))


# The phase of an epic and the stream it reads ----------------------------------------------------------------------

PHASES = ("design", "plan", "steps")


def phase(state: EpicState) -> str:
    """Design until the design pull request is merged, plan until the plan pull request is merged, then steps."""
    if state.design is None or not state.design.merged:
        return "design"
    if state.plan is None or not state.plan.merged:
        return "plan"
    return "steps"


def phase_view(issue: Issue) -> Issue | None:
    """The issue with only the comments of its phase's view: those created strictly after the previous phase's merge.

    The design phase sees the whole stream; the plan phase, what came after the design's `merged_at`; the steps
    phase, what came after the plan's. Both times are parsed strictly (`github_time`), the same second is not
    after, and a comment whose time does not parse is not in a later phase's view. None when the epic was not read
    (no state) or when the cut time does not parse: the epic then gets only its job rows in that poll.
    """
    state = issue.epic
    if state is None:
        return None
    current = phase(state)
    if current == "design":
        return issue
    previous = state.design if current == "plan" else state.plan
    cut = github_time(previous.merged_at) if previous is not None else None  # merged: `phase` saw it
    if cut is None:
        return None
    after = tuple(c for c in issue.comments if (created := github_time(c.created_at)) is not None and created > cut)
    return replace(issue, comments=after)


# The steps of an epic: their issues, their standing, the order they run in and the split's writes -------------------

STANDINGS = ("not_started", "in_progress", "taken_over", "finished", "dropped")
WRITE_KINDS = ("create", "close-duplicate", "rewrite", "close-removed", "close-finished", "checklist")
_CLOSED = ("finished", "dropped")


@dataclass(frozen=True)
class Write:
    """One write of the split. `step_id` and `issue` name the step and the issue it concerns (0 for a create, whose
    issue does not exist yet, and for the checklist); `title` and `body` are what a create or a rewrite writes, and
    the checklist section the `checklist` write puts into the epic's body."""

    kind: str
    step_id: str = ""
    issue: int = 0
    title: str = ""
    body: str = ""


def usable_plan(documents: EpicDocuments | None) -> plan.Plan | None:
    """The plan of documents that were read and are usable: a directory, a `PLAN.md` and no problem; else None.

    A plan that is not `ok` has no steps, so no caller reads its steps.
    """
    if documents is None or documents.directory == "" or documents.plan is None or not documents.plan.ok:
        return None
    return documents.plan


def step_issues(epic: Issue, issues: Mapping[int, Issue]) -> tuple[dict[str, Issue], tuple[Issue, ...]]:
    """The step issue of each identifier, and the duplicates (the issues of a step but its lowest numbered one).

    A step issue of the epic is one the epic lists whose body the bot wrote for this epic (`Issue.step`), whatever its
    state or label. A number the snapshot does not hold is skipped, and so is an epic that was not read.
    """
    state = epic.epic
    found: dict[str, list[Issue]] = {}
    for number in dict.fromkeys(state.steps if state is not None else ()):
        candidate = issues.get(number)
        link = candidate.step if candidate is not None and candidate.kind == "step" else None
        if candidate is not None and link is not None and link.epic == epic.number:
            found.setdefault(link.step_id, []).append(candidate)
    by_id = {}
    duplicates = []
    for step_id, candidates in found.items():
        ordered = sorted(candidates, key=lambda candidate: candidate.number)
        by_id[step_id] = ordered[0]
        duplicates += ordered[1:]
    return by_id, tuple(sorted(duplicates, key=lambda candidate: candidate.number))


def standing(step: Issue, started: bool) -> str:
    """Where a step issue stands: closed ones are finished (a merged pull request) or dropped, an open one without the
    step label is taken over by a person, and the rest have started or not. `started` is the decision's own judgement,
    which sees the jobs. A step issue that could not be read has no standing: callers leave it out."""
    if not step.open:
        merged = step.pull_request is not None and step.pull_request.merged
        return "finished" if merged else "dropped"
    if STEP_LABEL not in step.labels:
        return "taken_over"
    return "in_progress" if started else "not_started"


def next_step(parsed: plan.Plan, by_id: Mapping[str, Issue]) -> plan.Step | None:
    """The first step in plan order whose step issue is open; a step without an issue is passed over."""
    for step in parsed.steps:
        found = by_id.get(step.id)
        if found is not None and found.open:
            return step
    return None


def may_start(step: plan.Step, parsed: plan.Plan, by_id: Mapping[str, Issue], standings: Mapping[int, str]) -> bool:
    """The conditions of the order: every step before it is closed, every step it depends on is finished.

    A step without an issue, or whose issue has no standing, is not closed. Pause, halt and the rest are `decide`'s.
    """
    for earlier in parsed.steps:
        if earlier.id == step.id:
            break
        found = by_id.get(earlier.id)
        if found is None or standings.get(found.number) not in _CLOSED:
            return False
    return all(
        (found := by_id.get(dependency)) is not None and standings.get(found.number) == "finished"
        for dependency in step.depends_on
    )


def blocked(step: plan.Step, by_id: Mapping[str, Issue], standings: Mapping[int, str]) -> bool:
    """Whether a step it depends on is dropped: closed without a merged pull request."""
    return any(
        (found := by_id.get(dependency)) is not None and standings.get(found.number) == "dropped"
        for dependency in step.depends_on
    )


def _number_of(step_id: str) -> int:
    return int(step_id[1:])


def _listed(parsed: plan.Plan, by_id: Mapping[str, Issue]) -> list[tuple[str, str, Issue]]:
    """Identifier, title and issue of every step that has an issue: the plan's in plan order, titles as the plan has
    them, then those no longer in the plan by number. The plan gives such a step no title, so its identifier stands."""
    in_plan = [(step.id, step.title, by_id[step.id]) for step in parsed.steps if step.id in by_id]
    gone = sorted((step_id for step_id in by_id if parsed.step(step_id) is None), key=_number_of)
    return [*in_plan, *((step_id, step_id, by_id[step_id]) for step_id in gone)]


def summary_entries(parsed: plan.Plan, by_id: Mapping[str, Issue]) -> tuple[compose.SummaryEntry, ...]:
    """The summary's entry for each step issue, titles raw: `compose` neutralises them once."""
    entries = []
    for step_id, title, found in _listed(parsed, by_id):
        pull = found.pull_request
        merged = pull is not None and pull.merged
        number = pull.number if merged and pull is not None else 0
        entries.append(compose.SummaryEntry(step_id, title, found.number, number, merged))
    return tuple(entries)


def _texts(step: plan.Step, epic: int, repository: str, plan_path: str) -> tuple[str, str] | None:
    """The title and body the split writes for a step, None when `compose` refuses them (an unusable repository)."""
    try:
        body = compose.step_body(step, epic=epic, repository=repository, plan_path=plan_path)
        return compose.step_title(step), body
    except ValueError:
        return None


def line_feeds(text: str) -> str:
    """The text with CRLF and lone CR read as LF: the one way the split compares text GitHub may store otherwise."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def step_text_differs(issue: Issue, title: str, body: str) -> bool:
    """Whether a step issue's text is not what the split writes: its title is not `title`, or its body is not `body`
    once CRLF and lone CR in both are read as LF (GitHub's web editor can store a body with CRLF).

    The decision plans a rewrite with it and the splitter's fresh read skips one with it: one comparison, so a
    rewrite that is planned is a rewrite that is made.
    """
    return issue.title != title or line_feeds(issue.body) != line_feeds(body)


def _step_id_of(found: Issue) -> str:
    return found.step.step_id if found.step is not None else ""


def _creates(
    parsed: plan.Plan, by_id: Mapping[str, Issue], wanted: Mapping[str, tuple[str, str] | None]
) -> list[Write]:
    return [
        Write("create", step.id, 0, *text) for step in parsed.steps
        if step.id not in by_id and (text := wanted[step.id]) is not None
    ]


def _rewrites(
    parsed: plan.Plan, by_id: Mapping[str, Issue], standings: Mapping[int, str],
    wanted: Mapping[str, tuple[str, str] | None],
) -> list[Write]:
    writes = []
    for step in parsed.steps:
        found, text = by_id.get(step.id), wanted[step.id]
        if found is None or text is None or standings.get(found.number) != "not_started":
            continue
        if step_text_differs(found, *text):
            writes.append(Write("rewrite", step.id, found.number, *text))
    return writes


def _closes_of_not_started(kind: str, issues: Iterable[Issue], standings: Mapping[int, str]) -> list[Write]:
    return [
        Write(kind, _step_id_of(found), found.number) for found in issues
        if standings.get(found.number) == "not_started"
    ]


def _closes_of_finished(issues: Iterable[Issue], standings: Mapping[int, str]) -> list[Write]:
    return [
        Write("close-finished", _step_id_of(found), found.number) for found in issues
        if standings.get(found.number) == "in_progress"
        and found.pull_request is not None and found.pull_request.merged
    ]


def _checklist_write(epic: Issue, parsed: plan.Plan, by_id: Mapping[str, Issue]) -> list[Write]:
    entries = [
        compose.ChecklistEntry(step_id, title, found.number, not found.open)
        for step_id, title, found in _listed(parsed, by_id)
    ]
    section = compose.checklist(entries)
    current = compose.checklist_of(epic.body)
    return [] if current is not None and line_feeds(current) == section else [Write("checklist", body=section)]


def planned_writes(
    epic: Issue, documents: EpicDocuments, by_id: Mapping[str, Issue], duplicates: Sequence[Issue],
    standings: Mapping[int, str], repository: str,
) -> tuple[Write, ...]:
    """The split's writes in the order of "The split's writes": creates, closes of duplicates, rewrites, closes of
    removed steps, closes of finished steps, the checklist. Pure and total: documents that are not usable plan none.

    Only a step issue with a standing is written to, and only a not started one is rewritten or closed as a duplicate
    or as removed; an unreadable issue has no standing and so no write. A create or a rewrite whose text `compose`
    refuses (an unusable repository) is not planned. The checklist is planned last and only when every step of the
    plan has an issue, since a missing one has no number to list yet; it is compared with line ends read as line feeds.
    """
    parsed = usable_plan(documents)
    if parsed is None:
        return ()
    plan_path = f"{documents.directory}/{PLAN_FILE}"
    wanted = {step.id: _texts(step, epic.number, repository, plan_path) for step in parsed.steps}
    removed = sorted((found for step_id, found in by_id.items() if parsed.step(step_id) is None),
                     key=lambda found: found.number)
    every = sorted((*by_id.values(), *duplicates), key=lambda found: found.number)
    writes = [
        *_creates(parsed, by_id, wanted),
        *_closes_of_not_started("close-duplicate", duplicates, standings),
        *_rewrites(parsed, by_id, standings, wanted),
        *_closes_of_not_started("close-removed", removed, standings),
        *_closes_of_finished(every, standings),
    ]
    if all(step.id in by_id for step in parsed.steps):
        writes += _checklist_write(epic, parsed, by_id)
    return tuple(writes)
