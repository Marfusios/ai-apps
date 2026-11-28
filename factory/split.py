"""The split and the summary on GitHub: each write of an epic's steps after a fresh read that shows it is still needed."""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from factory import compose, epics, plan, snapshot
from factory.config import Config
from factory.decide import FinishEpic, SyncSteps
from factory.epics import WRITE_KINDS, Write
from factory.github_api import GitHub, GitHubError
from factory.snapshot import EPIC_LABEL, STEP_LABEL, Bot, Comment, EpicDocuments, Issue, Marker

MAX_SYNC_WRITES = 10
# GitHub refuses the write of an issue body longer than this many characters, on every try.
MAX_CHECKLIST_BODY = 65_536
# Why a sync made the writes it did, or none: the fixed words the dispatcher logs.
SYNC_REASONS = ("done", "limit", "plan-changed", "no-documents", "not-an-epic", "bad-action", "nothing-needed")
# A create is up to three requests: the issue, the label when GitHub dropped it, the attach. It starts only when all
# three fit, so a sync is never stopped between a create and its attach and leaves no orphan of its own making.
CREATE_REQUESTS = 3
UNPROCESSABLE = 422
PAGE = {"per_page": "100"}
OPEN_STEPS = {"state": "open", "labels": STEP_LABEL, "per_page": "100"}
STEP_BRANCH_PULLS = {"state": "all", "per_page": "10"}  # the pull requests of one step's branch
NOT_PLANNED = {"state": "closed", "state_reason": "not_planned"}
COMPLETED = {"state": "closed", "state_reason": "completed"}
_DIGEST = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class SyncResult:
    """What a sync did: the number of writing requests it made and why it ended as it did (one of `SYNC_REASONS`).

    `done`: at least one write was made, or the action held none. `nothing-needed`: the action held writes, the
    sync ran to its end, and none was made because each was found already made (or, for the checklist, too long for
    GitHub): when this repeats, the snapshot and GitHub disagree about the epic's step issues. `limit`: it stopped
    before the request that would exceed `MAX_SYNC_WRITES`. `plan-changed`: `PLAN.md` on `main` is not the one the
    decision saw.
    `no-documents`: the epic's documents are missing or not usable. `not-an-epic`: the epic is closed or lost its
    label. `bad-action`: the action's digest is not a SHA-256 in lower-case hex.
    Nothing is written for the last four.
    """

    written: int
    reason: str


class _Full(Exception):
    """The next writing request would exceed `MAX_SYNC_WRITES`: the sync ends here."""


def _is_number(value: object) -> bool:
    # the snapshot's reader of numbers is private, and it accepts the zero and the negative this must refuse
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _author_id(entry: Mapping) -> int:
    """The numeric id of an issue entry's author, read as the snapshot reads the author of a comment."""
    found = snapshot.comment_from({"user": entry.get("user")})
    return found.author_id if found is not None else 0


def _issue_text(entry: Mapping) -> Issue:
    """An issue holding what `epics.step_text_differs` compares: title and body, a missing or odd one read as empty
    text, as the snapshot reads an issue entry."""
    title, body = entry.get("title"), entry.get("body")
    return Issue(entry["number"], title if isinstance(title, str) else "", body if isinstance(body, str) else "",
                 "", True, (), None, (), None)


def _bare_issue(number: int, listed: Sequence[object]) -> Issue:
    """An issue that holds only the comments listed, to read the bot's markers in them the way every reader does."""
    comments = (snapshot.comment_from(entry) for entry in listed)
    shown = tuple(comment for comment in comments if isinstance(comment, Comment))
    return Issue(number, "", "", "", True, (), None, shown, None)


def _is_step_of(entry: object, epic: int, step_id: str, bot: Bot) -> bool:
    """Whether the entry is an issue the bot wrote for this step of this epic: the one reading of a step body."""
    if not isinstance(entry, dict) or not _is_number(entry.get("number")) or "pull_request" in entry:
        return False
    body = entry.get("body")
    link = snapshot.step_link(body if isinstance(body, str) else "", _author_id(entry), bot)
    return link is not None and link.epic == epic and link.step_id == step_id


def _has_label(entry: Mapping, name: str) -> bool:
    labels = entry.get("labels")
    return isinstance(labels, list) and any(isinstance(label, dict) and label.get("name") == name for label in labels)


def _fresh_issue(github: GitHub, number: int) -> dict:
    answer = github.get(f"{github.repo}/issues/{number}")
    if not isinstance(answer, dict):
        raise GitHubError(0, "GET /issues did not answer with an issue")
    return answer


def _is_epic(entry: Mapping) -> bool:
    return entry.get("state") == "open" and _has_label(entry, EPIC_LABEL)


def _summary_pairs(marker: Marker) -> frozenset[tuple[str, int]] | None:
    """The (identifier, issue) pairs a summary marker names; None for another marker or one of an odd shape.

    The same reading as the decision's, which keeps it private.
    """
    steps = marker.data.get("steps")
    if marker.data.get("kind") != "summary" or not isinstance(steps, list):
        return None
    pairs = set()
    for pair in steps:
        if not isinstance(pair, list) or len(pair) != 2 or not isinstance(pair[0], str) or not isinstance(pair[1], int):
            return None
        pairs.add((pair[0], pair[1]))
    return frozenset(pairs)


class _Sync:
    """One sync's writes, each after its fresh read, counted against `MAX_SYNC_WRITES`."""

    def __init__(self, splitter: "Splitter", epic: int, parsed: plan.Plan) -> None:
        self.github, self.bot, self.epic, self.parsed = splitter.github, splitter.bot, epic, parsed
        self.repo = splitter.github.repo
        self.made = 0

    def apply(self, write: Write) -> None:
        {
            "create": self._create, "close-duplicate": self._close_duplicate, "rewrite": self._rewrite,
            "close-removed": self._close_removed, "close-finished": self._close_finished,
            "checklist": self._checklist,
        }[write.kind](write)

    # The requests ---------------------------------------------------------------------------------------------------

    def _room_for(self, requests: int) -> None:
        if self.made + requests > MAX_SYNC_WRITES:
            raise _Full

    def _send(self, method: str, path: str, body: Mapping) -> object:
        """One writing request, counted whether or not it succeeds: the request was made."""
        self.made += 1
        return self.github.post(path, body) if method == "POST" else self.github.patch(path, body)

    # The fresh reads ------------------------------------------------------------------------------------------------

    def _open_step_issue(self, write: Write) -> dict | None:
        """The issue now, when it is still open, labelled, and the bot's issue for the write's step of this epic."""
        entry = _fresh_issue(self.github, write.issue)
        mine = _is_step_of(entry, self.epic, write.step_id, self.bot)
        return entry if mine and entry.get("state") == "open" and _has_label(entry, STEP_LABEL) else None

    def _pulls_from_branch(self, number: int) -> list[dict]:
        branch = snapshot.branch_for(number, "step")
        owner = self.repo.removeprefix("/repos/").split("/")[0]
        listed = self.github.get(f"{self.repo}/pulls", {"head": f"{owner}:{branch}", **STEP_BRANCH_PULLS})
        if not isinstance(listed, list):
            raise GitHubError(0, "GET /pulls did not answer with a list")
        return [pull for pull in listed if isinstance(pull, dict) and isinstance(pull.get("head"), dict)
                and pull["head"].get("ref") == branch]

    def _not_started(self, write: Write) -> dict | None:
        """The issue when it is open, has no run marker of the bot in its comments and no pull request from its branch.

        A job that lives is not visible here: the decision, which sees the jobs, planned the write only for a step
        that had none.
        """
        entry = self._open_step_issue(write)
        if entry is None:
            return None
        comments = _bare_issue(write.issue, self.github.get_all(f"{self.repo}/issues/{write.issue}/comments", PAGE))
        if any(marker.data.get("kind") == "run" for marker in comments.markers(self.bot)):
            return None
        return None if self._pulls_from_branch(write.issue) else entry

    def _own_open_issues(self) -> list:
        """The bot's open issues, labelled or not, one page: what finds an issue GitHub dropped the label of.

        One page and no more: the newest come first, which is where an interrupted create's orphan stands, and a bot
        with over a hundred open issues must not make every create fail.
        """
        listed = self.github.get(f"{self.repo}/issues", {"state": "open", "creator": self.bot.login, "per_page": "100"})
        if not isinstance(listed, list):
            raise GitHubError(0, "GET /issues did not answer with a list")
        return listed

    # The writes -----------------------------------------------------------------------------------------------------

    def _create(self, write: Write) -> None:
        """Create the step's issue unless one of the bot's already names the step, attached or not; then give that
        one the label it lacks and attach it, unless it is attached.

        An issue counts when the bot wrote it for this epic and step, found among the epic's sub-issues, among the
        open `factory:step` issues (where an issue attached elsewhere shows) or among the bot's own open issues (the
        only place an orphan whose label GitHub dropped shows).
        """
        listed = self.github.get_all(f"{self.repo}/issues/{self.epic}/sub_issues", PAGE, max_pages=1)
        open_steps = self.github.get_all(f"{self.repo}/issues", OPEN_STEPS)
        named = {}
        for entry in (*listed, *open_steps, *self._own_open_issues()):
            if _is_step_of(entry, self.epic, write.step_id, self.bot):
                named.setdefault(entry["number"], entry)
        if not named:
            self._room_for(CREATE_REQUESTS)
            self._attach(self._created(write))
            return
        found = named[min(named)]
        if any(isinstance(entry, dict) and entry.get("number") == found["number"] for entry in listed):
            return
        labelled = _has_label(found, STEP_LABEL) or any(
            isinstance(entry, dict) and entry.get("number") == found["number"] for entry in open_steps)
        self._room_for(1 if labelled else 2)
        if not labelled:
            self._label(found["number"])
        self._attach(found.get("id"))

    def _created(self, write: Write) -> int:
        """Create the issue, give it the label when GitHub left it out, and return its `id`, which the attach takes."""
        answer = self._send("POST", f"{self.repo}/issues",
                            {"title": write.title, "body": write.body, "labels": [STEP_LABEL]})
        if not isinstance(answer, dict) or not _is_number(answer.get("number")) or not _is_number(answer.get("id")):
            raise GitHubError(0, "POST /issues did not answer with an issue")
        if not _has_label(answer, STEP_LABEL):
            self._label(answer["number"])
        return answer["id"]

    def _label(self, number: int) -> None:
        self._send("POST", f"{self.repo}/issues/{number}/labels", {"labels": [STEP_LABEL]})

    def _attach(self, issue_id: object) -> None:
        """Attach the issue with `id` to the epic; a 422 is fine when a fresh listing then shows it attached."""
        if not _is_number(issue_id):
            raise GitHubError(0, "an issue to attach has no id")
        try:
            self._send("POST", f"{self.repo}/issues/{self.epic}/sub_issues", {"sub_issue_id": issue_id})
        except GitHubError as error:
            listed = self.github.get_all(f"{self.repo}/issues/{self.epic}/sub_issues", PAGE, max_pages=1)
            attached = any(isinstance(entry, dict) and entry.get("id") == issue_id for entry in listed)
            if error.status != UNPROCESSABLE or not attached:
                raise

    def _close_duplicate(self, write: Write) -> None:
        self._close(self._not_started(write), NOT_PLANNED)

    def _close_removed(self, write: Write) -> None:
        if self.parsed.step(write.step_id) is None:
            self._close(self._not_started(write), NOT_PLANNED)

    def _close_finished(self, write: Write) -> None:
        entry = self._open_step_issue(write)
        if entry is not None and any(pull.get("merged_at") is not None for pull in self._pulls_from_branch(write.issue)):
            self._close(entry, COMPLETED)

    def _close(self, entry: dict | None, fields: Mapping[str, str]) -> None:
        if entry is not None:
            self._room_for(1)
            self._send("PATCH", f"{self.repo}/issues/{entry['number']}", fields)

    def _rewrite(self, write: Write) -> None:
        """Rewrite the text of a not started step issue that still differs, by the decision's own comparison."""
        entry = self._not_started(write)
        if entry is not None and epics.step_text_differs(_issue_text(entry), write.title, write.body):
            self._room_for(1)
            self._send("PATCH", f"{self.repo}/issues/{write.issue}", {"title": write.title, "body": write.body})

    def _checklist(self, write: Write) -> None:
        """Put the section into the epic's body as GitHub gives it now; every byte outside the section is kept.

        The epic is read again just before the write: a person may have edited its body, or closed it, since the
        sync began, and GitHub's update takes no precondition. A body that the section would take past
        `MAX_CHECKLIST_BODY` is left as it is: GitHub would refuse the write on every poll, and the other writes
        must not wait for it.
        """
        epic = _fresh_issue(self.github, self.epic)
        if not _is_epic(epic):
            return
        body = epic.get("body")
        body = body if isinstance(body, str) else ""
        changed = compose.with_checklist(body, write.body)  # refuses a section that compose did not write
        current = compose.checklist_of(body)
        if current is not None and epics.line_feeds(current) == write.body:
            return
        if len(changed) > MAX_CHECKLIST_BODY:
            return
        self._room_for(1)
        self._send("PATCH", f"{self.repo}/issues/{self.epic}", {"body": changed})


@dataclass(frozen=True)
class Splitter:
    """Makes the writes the decision planned for an epic's steps, and posts its summary, as the bot.

    `documents` reads the epic's documents at `main`'s head now, after fetching the mirror when it lacks that head.
    `config` is reserved: the splitter applies no rule of the configuration today (the labels and the limits it
    uses are constants of `snapshot`, `compose` and this module), and it stays so that every writer of the
    dispatcher is built from the same things. Every method raises `GitHubError` for a failed request and never
    swallows one, but the 422 of an attach whose issue a fresh listing then shows attached; the next poll plans
    what is left.
    """

    github: GitHub
    config: Config
    bot: Bot
    documents: Callable[[Issue], EpicDocuments | None]

    def sync(self, epic: Issue, action: SyncSteps) -> SyncResult:
        """Make the action's writes in order and return how many writing requests were made, and why it ended.

        Nothing is written when the digest is not a SHA-256 in lower-case hex, when the epic read afresh is not open
        and labelled as an epic, or when the documents read now are missing, hold no usable plan or have another
        digest than the one the decision saw. Each write is made after a fresh read that shows it is still needed.
        The sync stops before the request that would exceed `MAX_SYNC_WRITES`, and a create is never left between
        its issue and its attach (see `CREATE_REQUESTS`).
        """
        if action.issue != epic.number:
            raise ValueError("the action is for another issue")
        if any(write.kind not in WRITE_KINDS for write in action.writes):
            raise ValueError("the action holds a write of an unknown kind")
        if _DIGEST.fullmatch(action.digest) is None:
            return SyncResult(0, "bad-action")
        fresh_epic = _fresh_issue(self.github, epic.number)
        if not _is_epic(fresh_epic):
            return SyncResult(0, "not-an-epic")
        fresh = self.documents(epic)
        parsed = epics.usable_plan(fresh)
        if parsed is None or fresh is None:
            return SyncResult(0, "no-documents")
        if fresh.digest != action.digest:
            return SyncResult(0, "plan-changed")
        run = _Sync(self, epic.number, parsed)
        try:
            for write in action.writes:
                run.apply(write)
        except _Full:
            return SyncResult(run.made, "limit")
        return SyncResult(run.made, "nothing-needed" if action.writes and run.made == 0 else "done")

    def finish(self, epic: Issue, action: FinishEpic) -> bool:
        """Post the epic's summary unless the epic read afresh is not an open epic or its fresh comments hold the bot's
        summary of the same steps (the same pairs of identifier and issue, in any order); True when posted."""
        if action.issue != epic.number:
            raise ValueError("the action is for another issue")
        body = compose.epic_summary(action.entries)
        if not _is_epic(_fresh_issue(self.github, epic.number)):
            return False
        path = f"{self.github.repo}/issues/{epic.number}/comments"
        wanted = frozenset((entry.step_id, entry.issue) for entry in action.entries)
        markers = _bare_issue(epic.number, self.github.get_all(path, PAGE)).markers(self.bot)
        if any(_summary_pairs(marker) == wanted for marker in markers):
            return False
        self.github.post(path, {"body": body})
        return True
