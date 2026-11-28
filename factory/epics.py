"""An epic's documents on `main`, read from the dispatcher's mirror as data and handed to the snapshot's epics."""

import hashlib
import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import replace
from datetime import datetime, timezone
from typing import Protocol

from factory import jobs, plan
from factory.config import Config
from factory.gitops import SHA, GitError, GitOutputTooLarge
from factory.snapshot import EpicDocuments, EpicState, Issue, Snapshot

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
_GITHUB_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")


def github_time(text: object) -> datetime | None:
    """A time as GitHub writes it, exactly `YYYY-MM-DDTHH:MM:SSZ` and a real moment; None for anything else."""
    if not isinstance(text, str) or not _GITHUB_TIME.fullmatch(text):
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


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
    (no state) or when the cut time does not parse: the epic then gets no action in that poll.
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
