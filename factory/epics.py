"""An epic's documents on `main`, read from the dispatcher's mirror as data and handed to the snapshot's epics."""

import hashlib
from collections.abc import Iterable
from dataclasses import replace
from typing import Protocol

from factory import jobs, plan
from factory.config import Config
from factory.gitops import SHA, GitError, GitOutputTooLarge
from factory.snapshot import EpicDocuments, EpicState, Issue, Snapshot

EPICS_ROOT = "apps/{app}/docs/epics"
DESIGN_FILE = "DESIGN.md"
PLAN_FILE = "PLAN.md"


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


def epic_directory(names: Iterable[str], epic: int) -> str | None:
    """The one name that `plan.EPIC_DIRECTORY` matches in full with the number `epic`; None for none or several.

    A number with a leading zero is another epic's: the pattern does not match it.
    """
    found = []
    for name in names:
        match = plan.EPIC_DIRECTORY.fullmatch(name) if isinstance(name, str) else None
        if match is not None and int(match.group(1)) == epic:
            found.append(name)
    return found[0] if len(found) == 1 else None


def document_paths(app: str, directory_name: str) -> tuple[str, str, str]:
    """The epic's directory, its `DESIGN.md` and its `PLAN.md`, as paths under the repository's root."""
    directory = f"{EPICS_ROOT.format(app=app)}/{directory_name}"
    return directory, f"{directory}/{DESIGN_FILE}", f"{directory}/{PLAN_FILE}"


def _no_directory(commit: str) -> EpicDocuments:
    return EpicDocuments(commit, "", None, "")


def documents(mirror: Mirror, *, commit: str, app: str, epic: int) -> EpicDocuments:
    """The epic's documents at `commit`: the directory, and `PLAN.md` parsed with the digest of its bytes.

    No directory or several, an app name that cannot name one, and a commit that is no full id give an empty
    directory (without asking the mirror when the app or the commit is not usable). A directory without `PLAN.md`,
    or whose `PLAN.md` is a link or a tree, gives `plan` None. A file over `plan.MAX_PLAN_BYTES` gives the plan
    that holds the one problem `plan.parse_bytes` gives for it, and an empty digest, since its bytes were not read.
    A `GitError` from the mirror is the caller's to handle: `with_documents` does.
    """
    usable_app = isinstance(app, str) and jobs.APP.fullmatch(app) is not None and len(app) <= jobs.MAX_APP_CHARS
    if not usable_app or not _is_commit(commit) or not isinstance(epic, int) or isinstance(epic, bool):
        return _no_directory(commit)
    entries = mirror.list_directory(commit, EPICS_ROOT.format(app=app)) or ()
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


def with_documents(snapshot: Snapshot, mirror: Mirror, config: Config) -> Snapshot:
    """The snapshot with the documents, at the head of `main`, of each epic that needs them and can show them.

    An epic that is not in the steps phase, has no app, or whose plan is not visible keeps `documents` None, and
    so does one whose read raises `GitError`: that epic waits for the next poll while the others are still read.
    This function does no I/O of its own and logs nothing.
    """
    issues = []
    for issue in snapshot.issues:
        if needs_documents(issue):
            try:
                issue = replace(issue, epic=_read(mirror, issue, issue.epic, snapshot, config))
            except GitError:
                pass
        issues.append(issue)
    return replace(snapshot, issues=tuple(issues))
