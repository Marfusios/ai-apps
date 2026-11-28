"""The split and the summary on GitHub: each write of an epic's steps after a fresh read that shows it is still needed."""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from factory import compose, epics, plan, snapshot
from factory.config import Config
from factory.decide import FinishEpic, SyncSteps
from factory.epics import WRITE_KINDS, Write
from factory.github_api import GitHub, GitHubError
from factory.snapshot import STEP_LABEL, Bot, Comment, EpicDocuments, Issue

MAX_SYNC_WRITES = 10
# A create is up to three requests: the issue, the label when GitHub dropped it, the attach. It starts only when all
# three fit, so a sync is never stopped between a create and its attach: an issue left unattached and unlabelled
# is one that no later guard could find.
CREATE_REQUESTS = 3
UNPROCESSABLE = 422
PAGE = {"per_page": "100"}
OPEN_STEPS = {"state": "open", "labels": STEP_LABEL, "per_page": "100"}
BRANCH_PULLS = {"state": "all", "per_page": "10"}
NOT_PLANNED = {"state": "closed", "state_reason": "not_planned"}
COMPLETED = {"state": "closed", "state_reason": "completed"}
_DIGEST = re.compile(r"[0-9a-f]{64}")


class _Full(Exception):
    """The next writing request would exceed `MAX_SYNC_WRITES`: the sync ends here."""


def _is_number(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _line_feeds(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _author_id(entry: Mapping) -> int:
    user = entry.get("user")
    found = user.get("id") if isinstance(user, dict) else 0
    return found if _is_number(found) else 0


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

    def _issue(self, number: int) -> dict:
        answer = self.github.get(f"{self.repo}/issues/{number}")
        if not isinstance(answer, dict):
            raise GitHubError(0, "GET /issues did not answer with an issue")
        return answer

    # The fresh reads ------------------------------------------------------------------------------------------------

    def _open_step_issue(self, write: Write) -> dict | None:
        """The issue now, when it is still open, labelled, and the bot's issue for the write's step of this epic."""
        entry = self._issue(write.issue)
        mine = _is_step_of(entry, self.epic, write.step_id, self.bot)
        return entry if mine and entry.get("state") == "open" and _has_label(entry, STEP_LABEL) else None

    def _pulls_from_branch(self, number: int) -> list[dict]:
        branch = snapshot.branch_for(number, "step")
        owner = self.repo.removeprefix("/repos/").split("/")[0]
        listed = self.github.get(f"{self.repo}/pulls", {"head": f"{owner}:{branch}", **BRANCH_PULLS})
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

    # The writes -----------------------------------------------------------------------------------------------------

    def _create(self, write: Write) -> None:
        """Create the step's issue unless one of the bot's already names the step, attached or not; attach it unless it is."""
        listed = self.github.get_all(f"{self.repo}/issues/{self.epic}/sub_issues", PAGE, max_pages=1)
        open_steps = self.github.get_all(f"{self.repo}/issues", OPEN_STEPS)
        named = {entry["number"]: entry for entry in (*listed, *open_steps)
                 if _is_step_of(entry, self.epic, write.step_id, self.bot)}
        if not named:
            self._room_for(CREATE_REQUESTS)
            self._attach(self._created(write))
            return
        found = named[min(named)]
        if any(isinstance(entry, dict) and entry.get("number") == found["number"] for entry in listed):
            return
        self._room_for(1)
        self._attach(found.get("id"))

    def _created(self, write: Write) -> int:
        """Create the issue, give it the label when GitHub left it out, and return its `id`, which the attach takes."""
        answer = self._send("POST", f"{self.repo}/issues",
                            {"title": write.title, "body": write.body, "labels": [STEP_LABEL]})
        if not isinstance(answer, dict) or not _is_number(answer.get("number")) or not _is_number(answer.get("id")):
            raise GitHubError(0, "POST /issues did not answer with an issue")
        if not _has_label(answer, STEP_LABEL):
            self._send("POST", f"{self.repo}/issues/{answer['number']}/labels", {"labels": [STEP_LABEL]})
        return answer["id"]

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
        entry = self._not_started(write)
        if entry is not None and (entry.get("title"), entry.get("body")) != (write.title, write.body):
            self._room_for(1)
            self._send("PATCH", f"{self.repo}/issues/{write.issue}", {"title": write.title, "body": write.body})

    def _checklist(self, write: Write) -> None:
        """Put the section into the epic's body as GitHub gives it now; every byte outside the section is kept."""
        body = self._issue(self.epic).get("body")
        text = body if isinstance(body, str) else ""
        changed = compose.with_checklist(text, write.body)  # refuses a section that compose did not write
        current = compose.checklist_of(text)
        if current is None or _line_feeds(current) != write.body:
            self._room_for(1)
            self._send("PATCH", f"{self.repo}/issues/{self.epic}", {"body": changed})


@dataclass(frozen=True)
class Splitter:
    """Makes the writes the decision planned for an epic's steps, and posts its summary, as the bot.

    `documents` reads the epic's documents at `main`'s head now, after fetching the mirror when it lacks that head.
    Every method raises `GitHubError` for a failed request and never swallows one, but the 422 of an attach whose
    issue a fresh listing then shows attached; the next poll plans what is left.
    """

    github: GitHub
    config: Config
    bot: Bot
    documents: Callable[[Issue], EpicDocuments | None]

    def sync(self, epic: Issue, action: SyncSteps) -> int:
        """Make the action's writes in order and return the number of writing requests made.

        Nothing is written when the digest is not a SHA-256 in lower-case hex, or when the documents read now are
        missing, hold no usable plan or have another digest than the one the decision saw. Each write is made after
        a fresh read that shows it is still needed. The sync stops before the request that would exceed
        `MAX_SYNC_WRITES`, and a create is never left between its issue and its attach (see `CREATE_REQUESTS`).
        """
        if action.issue != epic.number:
            raise ValueError("the action is for another issue")
        if any(write.kind not in WRITE_KINDS for write in action.writes):
            raise ValueError("the action holds a write of an unknown kind")
        if _DIGEST.fullmatch(action.digest) is None:
            return 0
        fresh = self.documents(epic)
        parsed = epics.usable_plan(fresh)
        if parsed is None or fresh is None or fresh.digest != action.digest:
            return 0
        run = _Sync(self, epic.number, parsed)
        try:
            for write in action.writes:
                run.apply(write)
        except _Full:
            pass
        return run.made

    def finish(self, epic: Issue, action: FinishEpic) -> bool:
        """Post the epic's summary unless its fresh comments hold the bot's summary of the same steps; True when posted."""
        if action.issue != epic.number:
            raise ValueError("the action is for another issue")
        body = compose.epic_summary(action.entries)
        path = f"{self.github.repo}/issues/{epic.number}/comments"
        steps = [[entry.step_id, entry.issue] for entry in action.entries]
        markers = _bare_issue(epic.number, self.github.get_all(path, PAGE)).markers(self.bot)
        if any(marker.data.get("kind") == "summary" and marker.data.get("steps") == steps for marker in markers):
            return False
        self.github.post(path, {"body": body})
        return True
