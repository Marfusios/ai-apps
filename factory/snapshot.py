"""One poll of GitHub turned into the frozen records the dispatcher's decision function reads."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timezone

from factory import markers, plan
from factory.config import Config
from factory.github_api import GitHub, GitHubError, RateLimited

FIX_LABEL = "factory:fix"
EPIC_LABEL = "factory:epic"
STEP_LABEL = "factory:step"
WORK_KINDS = ("fix", "design", "plan", "step")
STAGE_KINDS = {"fix_issue": "fix", "design": "design", "plan": "plan", "step": "step"}  # stages that open a pull request
_WORK_BRANCH = re.compile(r"factory/(fix|design|plan|step)-([1-9][0-9]*)")  # explicit [0-9]: \d accepts other scripts
HALT_LABEL = "factory:halt"
DONE_STATUS = "status:done"
CLOSED_ISSUES_SEEN = 30
BRANCH_PULLS_PER_PAGE = 100  # an epic's design and plan branches: one page, and a full one is not trusted
REVIEW_TEXT_LIMIT = 20_000
VERDICTS = frozenset({"pass", "fail", "unavailable"})
_SHA = re.compile(r"[0-9a-f]{40}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")  # the one form GitHub writes
_FAILED_CONCLUSIONS = frozenset({"failure", "timed_out"})  # action_required waits for a person: no agent can fix it


def github_time(text: object) -> datetime | None:
    """A time as GitHub writes it, exactly `YYYY-MM-DDTHH:MM:SSZ` and a real moment, as UTC; None for anything else."""
    if not isinstance(text, str) or not _TIMESTAMP.fullmatch(text):
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


@dataclass(frozen=True)
class Bot:
    login: str
    user_id: int

    @property
    def email(self) -> str:
        return f"{self.user_id}+{self.login}@users.noreply.github.com"


@dataclass(frozen=True)
class Comment:
    id: int
    author: str
    author_id: int
    created_at: str
    body: str


@dataclass(frozen=True)
class Marker:
    comment_id: int
    created_at: str
    data: Mapping[str, object]

    @property
    def outcome(self) -> str:
        outcome = self.data.get("outcome")
        return outcome if isinstance(outcome, str) else ""


@dataclass(frozen=True)
class Check:
    name: str
    state: str  # "pending", "passed", "failed", or "other" for cancelled, skipped and neutral
    job_id: int


@dataclass(frozen=True)
class Review:
    id: int
    author: str
    state: str  # lower case: approved, changes_requested, commented or dismissed
    submitted_at: str
    body: str


@dataclass(frozen=True)
class PullRequest:
    number: int
    open: bool
    merged: bool
    url: str
    draft: bool = False
    head_sha: str = ""
    node_id: str = ""
    # Read for any open pull request: its reviews (here) and comments (merged into the issue's). The checks, the
    # verdict and the review text are read only when the head is a full commit id, else they stay empty.
    checks: tuple[Check, ...] = ()
    checks_complete: bool = True  # False when GitHub counted more check runs than it listed
    verdict: str = ""  # the second-model review's verdict for this head, or empty
    review_text: str = ""
    reviews: tuple[Review, ...] = ()
    branch: str = ""  # the head's ref
    merged_at: str = ""  # GitHub's time as `YYYY-MM-DDTHH:MM:SSZ`, or empty when the pull request is not merged or it is odd
    merge_commit_sha: str = ""  # a full commit id, or empty when GitHub gave none


@dataclass(frozen=True)
class StepLink:
    """What a step issue's body says it is: step `step_id` of the plan for `epic`, with that step's digest."""

    epic: int
    step_id: str
    digest: str


@dataclass(frozen=True)
class EpicDocuments:
    """An epic's documents on `main` at `commit`. `directory` is `apps/<app>/docs/epics/<epic>-<slug>`, or empty
    when there is no such directory or several; `plan` is None without a `PLAN.md`, and `digest` is the SHA-256 of
    its bytes (empty without one)."""

    commit: str
    directory: str
    plan: plan.Plan | None
    digest: str


@dataclass(frozen=True)
class EpicState:
    """An epic's design and plan pull requests (the first merged one of the branch when there is one, else the
    newest) and the numbers of its step issues in the order GitHub lists its sub-issues. `documents` None means not
    read or not visible."""

    design: PullRequest | None
    plan: PullRequest | None
    steps: tuple[int, ...] = ()
    documents: EpicDocuments | None = None


@dataclass(frozen=True)
class Issue:
    number: int
    title: str
    body: str
    author: str
    open: bool
    labels: tuple[str, ...]
    trigger_actor: str | None
    comments: tuple[Comment, ...]
    pull_request: PullRequest | None  # for an epic, its current pull request: the design's, then the plan's
    # GitHub would not give this open issue's events, comments or pull request in this poll, so it has none of them
    unreadable: bool = False
    kind: str = "fix"  # "fix", "epic" or "step"
    author_id: int = 0
    database_id: int = 0  # the issue's `id`, which the sub-issue API takes
    state_reason: str = ""
    step: StepLink | None = None  # set for any issue whose body is a step body of the bot, labelled or not
    epic: EpicState | None = None  # None for an epic that could not be read in this poll

    def markers(self, bot: Bot) -> tuple[Marker, ...]:
        """Markers in the bot's own comments, oldest first.

        The login alone is not enough: the numeric id is what GitHub guarantees to be unique, so a
        comment by another account that shows the bot's name does not count.
        """
        found = []
        for comment in self.comments:
            if comment.author != bot.login or comment.author_id != bot.user_id:
                continue
            if not bot.login or bot.user_id <= 0:
                continue  # a missing user reads as ("", 0) and must never match a bot
            data = markers.parse(comment.body)
            if data is not None:
                found.append(Marker(comment.id, comment.created_at, data))
        return tuple(found)


@dataclass(frozen=True)
class Snapshot:
    issues: tuple[Issue, ...]
    halted: bool
    apps: tuple[str, ...]
    main_sha: str = ""  # the head of `main` read after every pull request list; empty when unknown
    repository: str = ""  # `owner/name`


def branch_for(issue_number: int, kind: str = "fix") -> str:
    """The work branch of one kind of unit of an issue's work; a kind or a number that cannot name one is refused."""
    is_number = isinstance(issue_number, int) and not isinstance(issue_number, bool)
    if kind not in WORK_KINDS or not is_number or issue_number < 1:
        raise ValueError("a work branch needs a known kind and an issue number of at least 1")
    return f"factory/{kind}-{issue_number}"


def work_branches(issue_number: int) -> tuple[str, ...]:
    """Every branch the units of an issue's work can use."""
    return tuple(branch_for(issue_number, kind) for kind in WORK_KINDS)


def branch_kind(branch: str) -> tuple[str, int] | None:
    """The kind and the issue number of a work branch, None for any other name."""
    match = _WORK_BRANCH.fullmatch(branch)
    return (match.group(1), int(match.group(2))) if match else None


def _objects(items: object) -> list[dict]:
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _integer(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _login(user: object) -> str:
    return _text(user.get("login")) if isinstance(user, dict) else ""


def _author_id(entry: dict) -> int:
    user = entry.get("user")
    return _integer(user.get("id")) if isinstance(user, dict) else 0


def _labels(raw: dict) -> tuple[str, ...]:
    return tuple(_text(label.get("name")) for label in _objects(raw.get("labels")))


def step_link(body: str, author_id: int, bot: Bot) -> StepLink | None:
    """The step a body says it mirrors: its last marker, when the bot wrote the body and the marker is well formed.

    This is the one reading of a step marker. Anyone can copy a marker, so the author's numeric id decides first,
    and only the last marker counts: a marker quoted earlier in the body cannot stand in for the bot's own.
    """
    if bot.user_id <= 0 or author_id != bot.user_id:
        return None
    data = markers.parse(body)
    if data is None or data.get("kind") != "step":
        return None
    epic, step, digest = _integer(data.get("epic")), data.get("step"), data.get("digest")
    if epic <= 0 or not isinstance(step, str) or not plan.STEP_ID.fullmatch(step):
        return None
    if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
        return None
    return StepLink(epic, step, digest)


def comment_from(entry: object) -> Comment | None:
    """A comment as GitHub lists it, or None for an entry that is not an object.

    A missing or odd field reads as empty or 0, and a comment without a user then matches no bot.
    """
    if not isinstance(entry, dict):
        return None
    user = entry.get("user")
    author_id = _integer(user.get("id")) if isinstance(user, dict) else 0
    return Comment(_integer(entry.get("id")), _login(user), author_id, _text(entry.get("created_at")),
                   _text(entry.get("body")))


def _trigger_actor(events: list, label_name: str) -> str | None:
    """Who applied the label last: removing and re-applying it makes the later person the trigger."""
    actor = None
    for event in _objects(events):
        label = event.get("label")
        if event.get("event") == "labeled" and isinstance(label, dict) and label.get("name") == label_name:
            actor = _login(event.get("actor")) or None
    return actor


def _on_branch(pull: dict, branch: str, repository: str) -> bool:
    """True when the pull request's head is this branch of this repository, not a fork's or another branch."""
    head = pull.get("head")
    if not isinstance(head, dict) or head.get("ref") != branch:
        return False
    source = head.get("repo")
    name = _text(source.get("full_name")) if isinstance(source, dict) else ""
    return not name or name.casefold() == repository.casefold()


def _exact(pattern: re.Pattern[str], value: object) -> str:
    return value if isinstance(value, str) and pattern.fullmatch(value) else ""


def _first_merge_order(pull: dict) -> tuple[int, str, int]:
    """Sorts the merged pull requests of a branch by when the work began: the earliest exact time, then the number."""
    merged_at = _exact(_TIMESTAMP, pull.get("merged_at"))
    return (0 if merged_at else 1, merged_at, pull["number"])


def _pull_request(
    candidates: object, branch: str, repository: str, *, merged_wins: bool = False
) -> PullRequest | None:
    """The newest pull request from the branch; with `merged_wins`, when any is merged, the first one merged.

    The first merge is where a phase began, so a later one cannot move the phase's start. Merge times that tie or
    are not in the exact form give way to the lowest number.
    """
    pulls = [
        pull for pull in _objects(candidates)
        if _integer(pull.get("number")) > 0 and _on_branch(pull, branch, repository)
    ]
    if not pulls:
        return None
    merged = [pull for pull in pulls if pull.get("merged_at") is not None] if merged_wins else []
    latest = min(merged, key=_first_merge_order) if merged else max(pulls, key=lambda pull: pull["number"])
    head = latest.get("head")
    is_merged = latest.get("merged_at") is not None
    return PullRequest(
        latest["number"], latest.get("state") == "open", is_merged,
        _text(latest.get("html_url")), latest.get("draft") is True,
        _text(head.get("sha")) if isinstance(head, dict) else "", _text(latest.get("node_id")),
        branch=_text(head.get("ref")) if isinstance(head, dict) else "",
        merged_at=_exact(_TIMESTAMP, latest.get("merged_at")) if is_merged else "",
        merge_commit_sha=_exact(_SHA, latest.get("merge_commit_sha")) if is_merged else "",
    )


def checks_state(pull: PullRequest, required: Sequence[str]) -> str:
    """Only required names decide: failed when one failed, else pending until all have passed, else passed.

    A failed check that is not required (a helper job broken for infrastructure reasons) is ignored: the
    required aggregate names cover real failures.
    """
    if not _SHA.fullmatch(pull.head_sha):
        return "pending"
    states = {check.name: check.state for check in pull.checks}
    if any(states.get(name) == "failed" for name in required):
        return "failed"
    unfinished = not pull.checks_complete or any(states.get(name) != "passed" for name in required)
    return "pending" if unfinished else "passed"


def _check_state(run: dict) -> str:
    if run.get("status") != "completed":
        return "pending"
    conclusion = run.get("conclusion")
    if conclusion == "success":
        return "passed"
    return "failed" if isinstance(conclusion, str) and conclusion in _FAILED_CONCLUSIONS else "other"


def _created_by(run: dict, app: str) -> bool:
    source = run.get("app")
    return isinstance(source, dict) and source.get("slug") == app


def _checks(answer: object, app: str) -> tuple[tuple[Check, ...], bool]:
    """The newest run of each name made by `app`, and whether GitHub listed all the runs it counted.

    A re-run has a higher id and replaces the earlier one. Runs of other apps are ignored: any app can create
    a check run with any name, so only the trusted one may pass or fail a pull request.
    """
    listed = answer.get("check_runs") if isinstance(answer, dict) else None
    total = answer.get("total_count") if isinstance(answer, dict) else None
    counted = isinstance(total, int) and not isinstance(total, bool) and isinstance(listed, list)
    complete = not (counted and total > len(listed))
    newest: dict[str, dict] = {}
    for run in _objects(listed):
        name = _text(run.get("name"))
        if name and _created_by(run, app) and _integer(run.get("id")) >= _integer(newest.get(name, {}).get("id")):
            newest[name] = run
    checks = tuple(Check(name, _check_state(run), _integer(run.get("id"))) for name, run in newest.items())
    return checks, complete


def _reviews(raw: list) -> tuple[Review, ...]:
    """The submitted reviews; a pending one has no submission time and is not yet anyone's word."""
    return tuple(
        Review(_integer(entry.get("id")), _login(entry.get("user")), _text(entry.get("state")).lower(),
               _text(entry.get("submitted_at")), _text(entry.get("body")))
        for entry in _objects(raw)
        if _text(entry.get("submitted_at"))
    )


def _verdict(comments: Sequence[Comment], head: str, config: Config) -> tuple[str, str]:
    """The verdict and text of the review bot's newest comment about this head.

    Empty when it has none, or when that newest comment's verdict is not a known one: an older comment
    for the same head is superseded, not a fallback. The text stops at the last marker, the one that is read.
    """
    bot = config.review
    for comment in sorted(comments, key=lambda comment: comment.id, reverse=True):
        if comment.author != bot.bot_login or comment.author_id != bot.bot_user_id:
            continue
        data = markers.parse_review(comment.body)
        if data is not None and data.get("head") == head:
            verdict = data.get("verdict")
            if not isinstance(verdict, str) or verdict not in VERDICTS:
                return "", ""
            text = comment.body[: comment.body.rindex(markers.REVIEW_PREFIX)]
            return verdict, text.strip()[:REVIEW_TEXT_LIMIT]
    return "", ""


def _sorted_comments(raw: list) -> tuple[Comment, ...]:
    listed = (comment_from(entry) for entry in raw)
    return tuple(sorted((comment for comment in listed if comment is not None), key=lambda comment: comment.id))


def _merged(first: tuple[Comment, ...], second: tuple[Comment, ...]) -> tuple[Comment, ...]:
    """Both lists in id order; GitHub's ids are unique across them, so a repeated id is one comment."""
    unique = {comment.id: comment for comment in (*first, *second)}
    return tuple(sorted(unique.values(), key=lambda comment: comment.id))


def _issue_entries(items: object) -> list[dict]:
    """Issue entries with a plain positive number; the issues list also holds pull requests."""
    return [
        entry for entry in _objects(items)
        if "pull_request" not in entry and _integer(entry.get("number")) > 0
    ]


def _first_of_each(entries: list[dict], seen: set[int]) -> list[dict]:
    """Entries whose number is not in `seen` yet, the first occurrence of each; `seen` grows."""
    fresh = []
    for entry in entries:
        if entry["number"] not in seen:
            seen.add(entry["number"])
            fresh.append(entry)
    return fresh


def _unfinished(entry: dict) -> bool:
    return any(name.startswith("status:") and name != DONE_STATUS for name in _labels(entry))


def _issue(
    entry: dict, is_open: bool, trigger_actor: str | None, comments: tuple[Comment, ...],
    pull_request: PullRequest | None, *, unreadable: bool = False, kind: str = "fix",
    step: StepLink | None = None, epic: EpicState | None = None,
) -> Issue:
    return Issue(
        number=entry["number"],
        title=_text(entry.get("title")),
        body=_text(entry.get("body")),
        author=_login(entry.get("user")),
        open=is_open,
        labels=_labels(entry),
        trigger_actor=trigger_actor,
        comments=comments,
        pull_request=pull_request,
        unreadable=unreadable,
        kind=kind,
        author_id=_author_id(entry),
        database_id=_integer(entry.get("id")),
        state_reason=_text(entry.get("state_reason")),
        step=step,
        epic=epic,
    )


def _pull_request_of(
    github: GitHub, number: int, kind: str = "fix", *, merged_wins: bool = False
) -> PullRequest | None:
    """The pull request of one kind of unit of work of an issue.

    A small change's is the newest of its branch among ten listed. A step's is chosen like an epic's: the merged one
    wins (the earliest merge), else the newest, from the same ten: a step run published after its pull request merged
    may have opened a newer one, and the merged step must not read as dropped. With `merged_wins` (an epic's design
    or plan branch) a page of 100 is listed, and a phase never goes back, so a full page without a merged pull
    request raises GitHubError: a merged one may lie beyond the page, and the epic is unreadable for this poll.
    """
    owner = github.repo.removeprefix("/repos/").split("/")[0]
    branch = branch_for(number, kind)
    per_page = BRANCH_PULLS_PER_PAGE if merged_wins else 10
    pulls = github.get(f"{github.repo}/pulls", {"head": f"{owner}:{branch}", "state": "all", "per_page": str(per_page)})
    found = _pull_request(pulls, branch, github.repo.removeprefix("/repos/"), merged_wins=merged_wins or kind == "step")
    full = isinstance(pulls, list) and len(pulls) >= per_page
    if merged_wins and full and (found is None or not found.merged):
        raise GitHubError(0, f"GET {github.repo}/pulls listed a full page and none of it merged")
    return found


def _open_pull_details(
    github: GitHub, pull: PullRequest, config: Config
) -> tuple[PullRequest, tuple[Comment, ...]]:
    """The open pull request with its checks, review verdict and reviews, and its comments."""
    # The check runs come first. The review check ends after its comment is posted (or after every try to post it
    # failed), so comments read after the checks hold the verdict of a review check seen as passed. Read the other
    # way round, a review that finishes between the two reads shows as a passed check with no verdict, which hands
    # the pull request over as if no second model had read the commit. Read in this order, it shows as pending.
    checks: tuple[Check, ...] = ()
    complete = True
    has_head = _SHA.fullmatch(pull.head_sha)  # the head goes into a request path, so only a full commit id may
    if has_head:
        answer = github.get(f"{github.repo}/commits/{pull.head_sha}/check-runs", {"per_page": "100"})
        checks, complete = _checks(answer, config.dispatcher.checks_app)
    comments = _sorted_comments(github.get_all(f"{github.repo}/issues/{pull.number}/comments", {"per_page": "100"}))
    reviews = _reviews(github.get_all(f"{github.repo}/pulls/{pull.number}/reviews", {"per_page": "100"}))
    verdict, text = _verdict(comments, pull.head_sha, config) if has_head else ("", "")
    pull = replace(pull, checks=checks, checks_complete=complete, verdict=verdict, review_text=text, reviews=reviews)
    return pull, comments


def _open_issue(github: GitHub, entry: dict, config: Config) -> Issue:
    """An open issue with its history, or unreadable when GitHub refuses part of it.

    Anyone can fill an issue until a read of it fails (a page too large, too many pages), and that must not stop
    the poll for every other issue. A rate limit is GitHub's and not the issue's, so it still ends the poll.
    """
    number = entry["number"]
    try:
        events = github.get_all(f"{github.repo}/issues/{number}/events", {"per_page": "100"})
        raw_comments = github.get_all(f"{github.repo}/issues/{number}/comments", {"per_page": "100"})
        pull_request = _pull_request_of(github, number)
        pull_comments: tuple[Comment, ...] = ()
        if pull_request is not None and pull_request.open:
            pull_request, pull_comments = _open_pull_details(github, pull_request, config)
    except RateLimited:
        raise
    except GitHubError:
        return _issue(entry, True, None, (), None, unreadable=True)
    comments = _merged(_sorted_comments(raw_comments), pull_comments)
    return _issue(entry, True, _trigger_actor(events, FIX_LABEL), comments, pull_request)


@dataclass(frozen=True)
class _SubIssue:
    """An entry of an epic's sub-issue listing that reads as a step issue (it carries the label or a bot's link)."""

    entry: dict
    link: StepLink | None
    trusted: bool  # the bot wrote it for this very epic: its number may start work, and it is the epic's step
    pull_request: PullRequest | None = None


def _step_reading(entry: dict, bot: Bot) -> tuple[bool, StepLink | None]:
    """Whether an issue is a step issue whatever else it carries (never an epic or a small change), and its link.

    This is the one rule for it: the step label, or a body the bot wrote as a step body.
    """
    link = step_link(_text(entry.get("body")), _author_id(entry), bot)
    return STEP_LABEL in _labels(entry) or link is not None, link


def _sub_issues(github: GitHub, epic: int, bot: Bot) -> list[_SubIssue]:
    """The step issues among the epic's sub-issues, one page of 100, each number once.

    A listing longer than one page raises GitHubError, which makes the epic unreadable: an epic holds at most 30
    steps, so a longer listing was not made by the factory. Which entry is the epic's own is decided here, and only
    by the bot's link naming this epic; `fetch` then gives an issue listed under two epics to the one that counts.
    """
    listing = github.get_all(f"{github.repo}/issues/{epic}/sub_issues", {"per_page": "100"}, max_pages=1)
    found = []
    for entry in _first_of_each(_issue_entries(listing), set()):
        is_step, link = _step_reading(entry, bot)
        if is_step:
            found.append(_SubIssue(entry, link, link is not None and link.epic == epic))
    return found


def _with_merge_commit(github: GitHub, pull: PullRequest) -> PullRequest:
    """The merged pull request with the merge commit GitHub's list did not give, read by number."""
    answer = github.get(f"{github.repo}/pulls/{pull.number}")
    sha = _exact(_SHA, answer.get("merge_commit_sha")) if isinstance(answer, dict) else ""
    return replace(pull, merge_commit_sha=sha)


def _current_pull_request(design: PullRequest | None, plan_pull: PullRequest | None) -> PullRequest | None:
    """The design pull request until it is merged, then the plan pull request until that is merged: then none.

    After the plan merged the epic is in its steps phase, where no pull request is the epic's own: the plan's
    merge stays in `EpicState.plan`, and the steps have their pull requests.
    """
    if design is None or not design.merged:
        return design
    return None if plan_pull is not None and plan_pull.merged else plan_pull


def _step_issue(github: GitHub, epic_actor: str | None, sub: _SubIssue, config: Config) -> Issue:
    """A step issue, read in full only when it is the epic's own; any other costs no request and gets no trigger."""
    entry, link = sub.entry, sub.link
    is_open = entry.get("state") == "open"
    if not sub.trusted or not is_open:
        return _issue(entry, is_open, None, (), sub.pull_request, kind="step", step=link)
    pull_request = sub.pull_request
    try:
        raw_comments = github.get_all(f"{github.repo}/issues/{entry['number']}/comments", {"per_page": "100"})
        pull_comments: tuple[Comment, ...] = ()
        if pull_request is not None and pull_request.open:
            pull_request, pull_comments = _open_pull_details(github, pull_request, config)
    except RateLimited:
        raise
    except GitHubError:
        return _issue(entry, True, None, (), None, unreadable=True, kind="step", step=link)
    # a step issue whose label a person removed is theirs now: it stays an open step, with no trigger
    actor = epic_actor if STEP_LABEL in _labels(entry) else None
    comments = _merged(_sorted_comments(raw_comments), pull_comments)
    return _issue(entry, True, actor, comments, pull_request, kind="step", step=link)


@dataclass(frozen=True)
class _EpicRead:
    """An open epic as read from GitHub, and the step issues its sub-issue listing named, not yet turned into issues."""

    epic: Issue
    actor: str | None
    subs: list[_SubIssue]


def _open_epic(github: GitHub, entry: dict, config: Config, bot: Bot) -> _EpicRead:
    """An open epic with its step issues' entries, or the epic alone and unreadable when GitHub refuses any request.

    Everything read for the epic itself (its history, its two branches' pull requests, the merge commit, the
    sub-issues and each step's pull requests) makes the epic unreadable when it fails, with no step listed: a half
    read listing would let the split act on steps it cannot see. A step issue's own comments and pull request
    details fail on their own, in `_step_issue`. The sub-issues are read only in the steps phase, when the design
    and the plan are both merged: the phases are sequential.
    """
    number = entry["number"]
    try:
        events = github.get_all(f"{github.repo}/issues/{number}/events", {"per_page": "100"})
        raw_comments = github.get_all(f"{github.repo}/issues/{number}/comments", {"per_page": "100"})
        design = _pull_request_of(github, number, "design", merged_wins=True)
        plan_pull = _pull_request_of(github, number, "plan", merged_wins=True)
        if plan_pull is not None and plan_pull.merged and not plan_pull.merge_commit_sha:
            plan_pull = _with_merge_commit(github, plan_pull)
        current = _current_pull_request(design, plan_pull)
        pull_comments: tuple[Comment, ...] = ()
        if current is not None and current.open:
            detailed, pull_comments = _open_pull_details(github, current, config)
            design, plan_pull = (detailed, plan_pull) if current is design else (design, detailed)
            current = detailed
        subs: list[_SubIssue] = []
        if design is not None and design.merged and plan_pull is not None and plan_pull.merged:
            subs = _sub_issues(github, number, bot)
            subs = [replace(sub, pull_request=_pull_request_of(github, sub.entry["number"], "step"))
                    if sub.trusted else sub for sub in subs]
    except RateLimited:
        raise
    except GitHubError:
        return _EpicRead(_issue(entry, True, None, (), None, unreadable=True, kind="epic"), None, [])
    actor = _trigger_actor(events, EPIC_LABEL)
    state = EpicState(design, plan_pull, tuple(sub.entry["number"] for sub in subs if sub.trusted))
    comments = _merged(_sorted_comments(raw_comments), pull_comments)
    return _EpicRead(_issue(entry, True, actor, comments, current, kind="epic", epic=state), actor, subs)


def _epic_issues(github: GitHub, read: _EpicRead, shown: set[int], config: Config) -> list[Issue]:
    """The epic followed by its step issues, each number once across all epics.

    A step issue is the epic's own only through the bot's link naming that epic, so a number listed under two epics
    is the named one's whichever epic was read first, and `shown` holds the numbers already in the snapshot.
    """
    issues = [read.epic]
    for sub in read.subs:
        number = sub.entry["number"]
        if sub.trusted or number not in shown:
            shown.add(number)
            issues.append(_step_issue(github, read.actor, sub, config))
    return issues


def _main_sha(github: GitHub) -> str:
    """The head of `main`; empty when GitHub does not give one, which only holds back what needs `main`."""
    try:
        answer = github.get(f"{github.repo}/git/ref/heads/main")
    except RateLimited:
        raise
    except GitHubError:
        return ""
    target = answer.get("object") if isinstance(answer, dict) else None
    return _exact(_SHA, target.get("sha")) if isinstance(target, dict) else ""


def _halted(github: GitHub) -> bool:
    """True when a halt issue is open; an answer that is not an empty list halts: stopping is the safe reading."""
    answer = github.get(f"{github.repo}/issues", {"state": "open", "labels": HALT_LABEL, "per_page": "1"})
    return not (isinstance(answer, list) and not answer)


def _apps(github: GitHub) -> tuple[str, ...]:
    entries = github.get(f"{github.repo}/contents/apps")
    return tuple(sorted(_text(e.get("name")) for e in _objects(entries) if e.get("type") == "dir" and _text(e.get("name"))))


def _open_list(github: GitHub, label: str, bot: Bot) -> list[dict]:
    """The open issues with the label, a step issue never among them."""
    entries = github.get_all(f"{github.repo}/issues", {"state": "open", "labels": label, "per_page": "100"})
    return [entry for entry in _issue_entries(entries) if not _step_reading(entry, bot)[0]]


def _closed_list(github: GitHub, label: str, bot: Bot) -> list[dict]:
    """The most recently updated closed issues with the label, a step issue never among them."""
    entries = github.get(
        f"{github.repo}/issues",
        {
            "state": "closed", "labels": label, "sort": "updated", "direction": "desc",
            "per_page": str(CLOSED_ISSUES_SEEN),
        },
    )
    return [entry for entry in _issue_entries(entries) if not _step_reading(entry, bot)[0]]


def fetch(github: GitHub, config: Config, bot: Bot) -> Snapshot:
    """Read the epics, the small changes, the halt switch, the apps and the head of `main`.

    An open epic is read with its history, the pull requests of its design and plan branches and, once its plan is
    merged, its step issues. For an open issue whose pull request is open it also reads that pull request's
    comments (merged into the issue's) and reviews, and, when its head is a full commit id, its check runs and the
    review bot's verdict. A closed epic or small change is kept while it carries a status other than `status:done`.

    A step issue counts (gets a trigger actor) only through its epic's sub-issue listing, written by `bot` for
    that epic, labelled, and open (a closed one keeps its pull request but gets no comments and no trigger); see
    `_step_issue`. A step issue is never read as an epic or a small change.

    A GitHubError from a list, or a rate limit anywhere, ends the poll without a snapshot; any other GitHubError
    while reading one open issue's history makes that issue unreadable instead, and one while reading an open
    epic's makes the epic unreadable with none of its steps listed. A failed read of `main` only leaves
    `main_sha` empty.
    """
    # The epics come first, so that an issue with both labels is read once, as an epic. Pagination can repeat an
    # issue and one can reopen between a kind's two lists: the open list wins.
    seen: set[int] = set()
    open_epics = _first_of_each(_open_list(github, EPIC_LABEL, bot), seen)
    closed_epics = _first_of_each(_closed_list(github, EPIC_LABEL, bot), seen)
    open_entries = _first_of_each(_open_list(github, FIX_LABEL, bot), seen)
    closed_entries = _first_of_each(_closed_list(github, FIX_LABEL, bot), seen)
    reads = [_open_epic(github, entry, config, bot) for entry in open_epics]
    shown = {sub.entry["number"] for read in reads for sub in read.subs if sub.trusted}
    issues: list[Issue] = []
    for read in reads:
        issues += _epic_issues(github, read, shown, config)
    issues += [
        _issue(entry, False, None, (), None, kind="epic", epic=EpicState(None, None))
        for entry in closed_epics
        if _unfinished(entry)
    ]
    issues += [_open_issue(github, entry, config) for entry in open_entries]
    issues += [
        _issue(entry, False, None, (), _pull_request_of(github, entry["number"]))
        for entry in closed_entries
        if _unfinished(entry)
    ]
    halted, apps = _halted(github), _apps(github)
    # Last of all, after every list of pull requests: `main` can only have moved on since the merges this poll saw,
    # so its head holds each of them. Read earlier, a merge could show here that `main`'s head does not hold yet.
    return Snapshot(tuple(issues), halted, apps, _main_sha(github), github.repo.removeprefix("/repos/"))
