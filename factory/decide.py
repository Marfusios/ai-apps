"""The dispatcher's decision function: what GitHub shows and what jobs exist, in; the actions to take, out."""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from functools import partial

from factory import epics
from factory.config import Config, is_trusted
from factory.jobs import choose_app, choose_epic_app, is_retry, is_revise
from factory.result import PULL_REQUEST_STAGES
from factory.spool import JOB_ID, MAX_ROUND
from factory.snapshot import Bot, Comment, Issue, Marker, PullRequest, Review, Snapshot, checks_state, github_time

STATUS_PREFIX = "status:"
BUILDING = "status:building"
DESIGN_STATUS = "status:design"
PLAN_STATUS = "status:plan"
QUEUED = "status:queued"
NEEDS_HUMAN = "status:needs-human"
DONE = "status:done"
PAUSE_LABEL = "factory:pause"
CLOSE_REASON = "the issue is closed or no longer labelled"
RETRYABLE = ("failed", "timeout", "crashed", "refused", "rejected")
EXHAUSTED_NOTICE = "fix-rounds-exhausted"
NEEDS_APP_NOTICE = "needs-app"
JOB_TIME_CHARS = 16  # a job id starts with its creation time, YYYYMMDDTHHMMSSZ
JOB_TIMESTAMP = re.compile(r"[0-9]{8}T[0-9]{6}Z")
REVIEW_STATES_THAT_ASK = ("changes_requested", "commented")


@dataclass(frozen=True)
class JobView:
    job_id: str
    issue: int
    # "queued", "running" or "finished" are live; "closed" is a job the dispatcher closed a few minutes ago after
    # publishing it, passed in for a settle window while GitHub's comment list may still lag behind the write.
    state: str


@dataclass(frozen=True)
class SetStatus:
    issue: int
    add: str | None
    remove: tuple[str, ...]

    def describe(self) -> str:
        parts = ([f"add {self.add}"] if self.add else []) + ([f"remove {', '.join(self.remove)}"] if self.remove else [])
        return f"issue #{self.issue}: set the status ({'; '.join(parts)})"


@dataclass(frozen=True)
class StartJob:
    issue: int
    app: str
    stage: str = "fix_issue"
    round: int = 0  # the automated fix round, 1 and up, for a `fix` run; 0 for any other stage

    def describe(self) -> str:
        label = f"{self.stage} run (round {self.round})" if self.round > 0 else f"{self.stage} run"
        return f"issue #{self.issue}: start a {label} for app {self.app}"


@dataclass(frozen=True)
class HandOff:
    issue: int

    def describe(self) -> str:
        return f"issue #{self.issue}: hand the pull request over for review"


@dataclass(frozen=True)
class PublishRun:
    job_id: str
    issue: int

    def describe(self) -> str:
        return f"issue #{self.issue}: publish the finished run {self.job_id}"


@dataclass(frozen=True)
class PostNotice:
    issue: int
    key: str  # "untrusted-author", "needs-app", "pr-closed" or "fix-rounds-exhausted" (a notice of compose)

    def describe(self) -> str:
        return f"issue #{self.issue}: post the {self.key} notice"


@dataclass(frozen=True)
class CloseJob:
    job_id: str
    reason: str

    def describe(self) -> str:
        return f"job {self.job_id}: close it ({self.reason})"


Action = SetStatus | StartJob | HandOff | PublishRun | PostNotice | CloseJob


def _trusted(login: str | None, config: Config) -> bool:
    return is_trusted(login or "", config)


def _status(issue: Issue, wanted: str | None) -> list[Action]:
    """A SetStatus giving the issue exactly the `wanted` status label (none for None), or nothing when it has it."""
    current = [label for label in issue.labels if label.startswith(STATUS_PREFIX)]
    if current == ([wanted] if wanted else []):
        return []
    remove = tuple(label for label in current if label != wanted)
    return [SetStatus(issue.number, None if wanted in current else wanted, remove)]


def _trusted_comments_after(issue: Issue, marker: Marker | None, config: Config, bot: Bot) -> list[Comment]:
    """Comments by trusted people (never the bot) later than the marker's comment; all of them without a marker."""
    after = marker.comment_id if marker else 0
    return [c for c in issue.comments if c.id > after and c.author != bot.login and is_trusted(c.author, config)]


def _retry_time(marker: Marker) -> datetime | None:
    """The marker's `retry_at`, or None when it is missing or not exactly `YYYY-MM-DDTHH:MM:SSZ`."""
    return github_time(marker.data.get("retry_at"))


def _retry_is_ahead(marker: Marker, now: datetime) -> bool:
    retry_at = _retry_time(marker)
    return retry_at is not None and now < retry_at


def _last_marker(issue: Issue, bot: Bot) -> Marker | None:
    found = issue.markers(bot)
    return found[-1] if found else None


# Rule 1 -----------------------------------------------------------------------------------------------------------
# An open issue that could not be read this poll counts as live: a read that failed must not close its jobs.


def _live_issue_numbers(snapshot: Snapshot, config: Config) -> set[int]:
    return {i.number for i in snapshot.issues if i.open and (i.unreadable or _trusted(i.trigger_actor, config))}


def _close_dead_jobs(jobs: Sequence[JobView], live: set[int]) -> list[Action]:
    """Every job that is not live and is `queued` or `finished` is closed; a `running` or `closed` one is left alone."""
    return [
        CloseJob(job.job_id, CLOSE_REASON)
        for job in jobs
        if job.issue not in live and job.state in ("queued", "finished")
    ]


# Rule 2 -----------------------------------------------------------------------------------------------------------


def _closed_issue(issue: Issue) -> list[Action]:
    """A closed small change shows `status:done` when its pull request is merged, else no status.

    A closed epic keeps `status:done` when it has it and otherwise loses its status label: its pull requests'
    merges moved its phases and do not say it is done. A step issue (Task 9 gives it its own rule) and a kind this
    code does not know get nothing.
    """
    if issue.kind == "epic":
        return _status(issue, DONE if DONE in issue.labels else None)
    if issue.kind != "fix":
        return []
    merged = issue.pull_request is not None and issue.pull_request.merged
    return _status(issue, DONE if merged else None)


# Rule 3 -----------------------------------------------------------------------------------------------------------
# An open issue whose label no trusted person applied gets nothing. Neither does an open issue that could not be read
# this poll: it gets no actions, does not want to start and blocks nothing; rule 1 keeps its jobs.


def _is_handled(issue: Issue, config: Config) -> bool:
    return issue.open and not issue.unreadable and _trusted(issue.trigger_actor, config)


# Units of work -----------------------------------------------------------------------------------------------------
# Every row below serves a unit of work: a small change, an epic's design phase or its plan phase. A unit is what
# differs between them: the stage it starts first (and restarts after a person's reply) and the status it shows
# while it works. The rows read the unit; there is one copy of each row.


@dataclass(frozen=True)
class _Start:
    """An issue that wants a run of `stage`; the rules for starts (an app, pause, halt, one job at a time) apply.

    `working` is the status the issue shows from the start on, its unit's.
    """

    stage: str
    working: str
    round: int = 0


@dataclass(frozen=True)
class _Unit:
    first_stage: str
    working: str
    # The first stages of the units of the earlier phases: a run marker of one of them is looked through.
    earlier_stages: tuple[str, ...] = ()

    def start(self, stage: str | None = None, round: int = 0) -> _Start:
        """A run of `stage` (the unit's first stage by default) with this unit's working status."""
        return _Start(stage or self.first_stage, self.working, round)


SMALL_CHANGE = _Unit("fix_issue", BUILDING)
DESIGN = _Unit("design", DESIGN_STATUS)
PLAN = _Unit("plan", PLAN_STATUS, (DESIGN.first_stage,))
STEPS = _Unit("step", BUILDING, (DESIGN.first_stage, PLAN.first_stage))
UNIT_OF_PHASE = {"design": DESIGN, "plan": PLAN, "steps": STEPS}
# How each unit chooses the app of a start. An epic's design may name an app that does not exist yet.
APP_OF_UNIT: dict[str, Callable[[Issue, Sequence[str], Config], str | None]] = {
    SMALL_CHANGE.first_stage: choose_app,
    DESIGN.first_stage: partial(choose_epic_app, new_app=True),
    PLAN.first_stage: partial(choose_epic_app, new_app=False),
}


# Rule 4: the situation table. A row that lets the issue start returns None ----------------------------------------


def _job_rows(issue: Issue, jobs: Sequence[JobView], unit: _Unit) -> list[Action] | None:
    """Rows 1 and 2: a finished job is published; a queued or running one shows the unit's working status."""
    own = [job for job in jobs if job.issue == issue.number and job.state != "closed"]
    finished = [job for job in own if job.state == "finished"]
    if finished:
        return [PublishRun(finished[0].job_id, issue.number)]
    if own:
        return _status(issue, unit.working)
    return None


def _is_settling(issue: Issue, jobs: Sequence[JobView], bot: Bot) -> bool:
    """True while a job the dispatcher closed has no marker of its own on the issue yet: the poll may lag."""
    jobs_seen = (marker.data.get("job") for marker in issue.markers(bot))
    seen = {job for job in jobs_seen if isinstance(job, str)}  # any other value is unhashable or no job id
    return any(job.issue == issue.number and job.state == "closed" and job.job_id not in seen for job in jobs)


def _without_marker_rows(issue: Issue, trusted_comments: list[Comment], config: Config) -> list[Action] | None:
    """Rows 4 to 6: an issue the factory has not written to yet, or whose comments from the factory are gone.

    Only an open pull request holds the issue back: after one was closed without merging, an issue without a marker
    is like any other. The `untrusted-author` row serves a small change and an epic; a step issue (Task 9) has none.
    """
    if issue.pull_request is not None and issue.pull_request.open:  # no marker, an open pull request exists
        return []
    if not is_trusted(issue.author, config) and not trusted_comments:  # no marker, author not trusted
        return [PostNotice(issue.number, "untrusted-author"), *_status(issue, NEEDS_HUMAN)]
    return None  # no marker otherwise


def _needs_input_rows(issue: Issue, trusted_after: list[Comment]) -> list[Action] | None:
    """Rows 7 and 8: wait for a trusted reply after the marker."""
    return None if trusted_after else _status(issue, NEEDS_HUMAN)


def _failure_rows(issue: Issue, trusted_after: list[Comment]) -> list[Action] | None:
    """Rows 9 and 10: failed, timeout, crashed, refused or rejected wait for a trusted `/factory retry`."""
    return None if any(is_retry(c) for c in trusted_after) else _status(issue, NEEDS_HUMAN)


def _usage_limit_rows(issue: Issue, marker: Marker, now: datetime) -> list[Action] | None:
    """Rows 11 and 12: wait until `retry_at`, which counts as past when unreadable."""
    return _status(issue, QUEUED) if _retry_is_ahead(marker, now) else None


def _done_rows(issue: Issue, unit: _Unit) -> list[Action]:
    """Rows 13 to 15: a finished run follows its pull request; none, or one this table does not know, does nothing."""
    pull = issue.pull_request
    if pull is None:
        return []
    if pull.open:
        return _status(issue, unit.working)
    return [PostNotice(issue.number, "pr-closed"), *_status(issue, NEEDS_HUMAN)]


# The pull request's life: the table "How a pull request moves" of docs/factory/plans/03-checks-and-review.md --------
# Each row returns the actions it calls for, a _Start when the issue wants a run, or None when it does not apply.


@dataclass(frozen=True)
class _Situation:
    """An open pull request with no job, and the marker the table reads (see `_table_marker`)."""

    issue: Issue
    pull: PullRequest
    marker: Marker
    unit: _Unit
    now: datetime
    config: Config
    bot: Bot


PullRequestRow = Callable[[_Situation], "list[Action] | _Start | None"]


def _job_time(job: object) -> datetime | None:
    """The creation time a job id starts with, None when the id is not a job id."""
    if not isinstance(job, str) or not JOB_ID.fullmatch(job):
        return None
    stamp = job[:JOB_TIME_CHARS]
    if not JOB_TIMESTAMP.fullmatch(stamp):
        return None
    try:
        return datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _stage(marker: Marker) -> str | None:
    stage = marker.data.get("stage")
    return stage if isinstance(stage, str) else None


def _is_run_marker(marker: Marker) -> bool:
    """A run's marker, which the factory writes with `"kind": "run"`; no kind, or one not known here, is not a run."""
    return marker.data.get("kind") == "run"


def _is_notice(marker: Marker, key: str) -> bool:
    return marker.data.get("kind") == "notice" and marker.data.get("key") == key


def _stage_to_restart(marker: Marker) -> str | None:
    """The stage a person's reply or retry starts again; the exhausted notice stands for the fix run it ended."""
    if _is_notice(marker, EXHAUSTED_NOTICE):
        return "fix"
    stage = _stage(marker) if _is_run_marker(marker) else None
    return stage if stage in PULL_REQUEST_STAGES else None


def _table_marker(issue: Issue, newest: Marker, config: Config, bot: Bot) -> Marker | list[Action] | None:
    """The marker the table reads: the newest one, except that `needs-app` notices are looked through.

    A `needs-app` notice means a start was held back for the app: until a trusted person replies the issue waits
    (the list of actions), and after the reply the table reads the marker before the notice, so that start is
    decided again with its own stage. None when no such marker is left.
    """
    if not _is_notice(newest, NEEDS_APP_NOTICE):
        return newest
    if not _trusted_comments_after(issue, newest, config, bot):
        return _status(issue, NEEDS_HUMAN)
    earlier = [marker for marker in issue.markers(bot) if not _is_notice(marker, NEEDS_APP_NOTICE)]
    return earlier[-1] if earlier else None


def _table_applies(marker: Marker) -> bool:
    """False for what today's rows keep: a run of another stage that did not finish, and any notice but the exhausted one.

    The hand-off marker and a marker of a kind this code does not know are read by the table, where only a person's
    asks apply to them. When no row of the table applies, today's rows follow, by the marker's outcome.
    """
    if _is_run_marker(marker):
        return marker.outcome == "done" or _stage(marker) in PULL_REQUEST_STAGES
    return marker.data.get("kind") != "notice" or _is_notice(marker, EXHAUSTED_NOTICE)


def _revise_jobs(issue: Issue, bot: Bot) -> list[tuple[str, datetime]]:
    """The outcome and creation time of each revise run in the stream, oldest first, skipping an unreadable job id."""
    found = []
    for marker in issue.markers(bot):
        created = _job_time(marker.data.get("job"))
        if _is_run_marker(marker) and _stage(marker) == "revise" and created is not None:
            found.append((marker.outcome, created))
    return found


def _newest_revise_job(issue: Issue, bot: Bot) -> datetime | None:
    """When the newest revise job, of any outcome, was created."""
    jobs = _revise_jobs(issue, bot)
    return jobs[-1][1] if jobs else None


def _newest_answering_revise_job(issue: Issue, bot: Bot) -> datetime | None:
    """When the newest revise job whose run ended `done` was created: what came before it has been answered."""
    done = [created for outcome, created in _revise_jobs(issue, bot) if outcome == "done"]
    return done[-1] if done else None


def _asking_reviews(pull: PullRequest, config: Config, since: datetime | None) -> tuple[Review, ...]:
    """Trusted reviews that request changes or comment, submitted strictly after `since`, oldest first."""
    found = []
    for review in pull.reviews:
        submitted = github_time(review.submitted_at)
        if (
            submitted is not None and review.state in REVIEW_STATES_THAT_ASK and is_trusted(review.author, config)
            and (since is None or submitted > since)
        ):
            found.append((submitted, review.id, review))
    return tuple(review for _, _, review in sorted(found, key=lambda entry: entry[:2]))


def _revise_requests(issue: Issue, config: Config, bot: Bot, since: datetime | None) -> list[Comment]:
    """Trusted `/factory revise` comments created strictly after `since`, oldest first."""
    found = []
    for comment in _trusted_comments_after(issue, None, config, bot):
        created = github_time(comment.created_at)
        if is_revise(comment) is not None and created is not None and (since is None or created > since):
            found.append(comment)
    return found


def _without_looked_through(view: Issue, unit: _Unit, bot: Bot) -> Issue:
    """The view without the comments of the run markers that belong to an earlier phase of `unit`.

    A run of an earlier phase can finish after its phase ended (its pull request was merged while it ran), and its
    marker then lands in a later view, where it would steer the wrong phase. The runs of the unit's own phase
    (`fix`, `revise`), notices and the hand-off are not looked through.
    """
    skipped = {
        marker.comment_id for marker in view.markers(bot)
        if _is_run_marker(marker) and _stage(marker) in unit.earlier_stages
    }
    if not skipped:
        return view
    return replace(view, comments=tuple(c for c in view.comments if c.id not in skipped))


def _stream_read(issue: Issue, bot: Bot) -> Issue | None:
    """The issue as a unit of work reads it: an epic in its phase's view with the earlier phases' runs looked
    through, any other issue whole. None when an epic's view cannot be cut."""
    if issue.kind != "epic":
        return issue
    view = epics.phase_view(issue)
    if view is None or issue.epic is None:
        return None
    return _without_looked_through(view, UNIT_OF_PHASE[epics.phase(issue.epic)], bot)


def reviews_to_answer(issue: Issue, config: Config, bot: Bot) -> tuple[Review, ...]:
    """The reviews a revise run has to answer, oldest first: those no `done` revise run has seen yet.

    A revise run that failed leaves its reviews in this list, so its retry is given them again. An epic is read
    through its phase's view, and one whose view cannot be cut has none.
    """
    stream = _stream_read(issue, bot)
    if stream is None:
        return ()
    issue = stream
    pull = issue.pull_request
    if pull is None or not pull.open:
        return ()
    return _asking_reviews(pull, config, _newest_answering_revise_job(issue, bot))


def revise_instruction(issue: Issue, config: Config, bot: Bot) -> str:
    """The instruction of the newest `/factory revise` comment no `done` revise run has seen yet, else "".

    An epic is read through its phase's view, and one whose view cannot be cut has none.
    """
    stream = _stream_read(issue, bot)
    if stream is None:
        return ""
    issue = stream
    requests = _revise_requests(issue, config, bot, _newest_answering_revise_job(issue, bot))
    return (is_revise(requests[-1]) or "") if requests else ""


def _fix_round(marker: Marker, config: Config) -> int:
    """The round a fix run's marker carries; a missing or odd one counts as the last round.

    After a finished run that leaves no further fix run, only the notice; a run resumed after a usage limit
    repeats this round, which for such a marker is the last one.
    """
    value = marker.data.get("round")
    if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= MAX_ROUND:
        return value
    return config.dispatcher.max_fix_rounds


def _fix_rounds_done(marker: Marker, config: Config) -> int:
    """After a finished run, the fix rounds in a row behind it: its own round for a fix run, none for any other."""
    return _fix_round(marker, config) if _stage(marker) == "fix" else 0


def _start_again(stage: str, unit: _Unit) -> _Start:
    """A person's restart: a fix run begins again at round 1, which is what restarts the count."""
    return unit.start(stage, 1 if stage == "fix" else 0)


def _trusted_comments(situation: _Situation) -> list[Comment]:
    return _trusted_comments_after(situation.issue, situation.marker, situation.config, situation.bot)


def _answer_to_a_question(situation: _Situation) -> _Start | None:
    stage = _stage_to_restart(situation.marker)
    if stage is not None and situation.marker.outcome == "needs_input" and _trusted_comments(situation):
        return _start_again(stage, situation.unit)
    return None


def _retry_after_a_failure(situation: _Situation) -> _Start | None:
    stage = _stage_to_restart(situation.marker)
    if stage is not None and situation.marker.outcome in RETRYABLE and any(map(is_retry, _trusted_comments(situation))):
        return _start_again(stage, situation.unit)
    return None


def _review_asks_for_changes(situation: _Situation) -> _Start | None:
    """A trusted person's review that no revise run has been started for."""
    since = _newest_revise_job(situation.issue, situation.bot)
    return situation.unit.start("revise") if _asking_reviews(situation.pull, situation.config, since) else None


def _revise_command(situation: _Situation) -> _Start | None:
    """A trusted `/factory revise` comment that no revise run has been started for."""
    since = _newest_revise_job(situation.issue, situation.bot)
    requests = _revise_requests(situation.issue, situation.config, situation.bot, since)
    return situation.unit.start("revise") if requests else None


def _resume_after_a_usage_limit(situation: _Situation) -> list[Action] | _Start | None:
    stage = _stage_to_restart(situation.marker)
    if stage is None or situation.marker.outcome != "usage_limit":
        return None
    if _retry_is_ahead(situation.marker, situation.now):
        return _status(situation.issue, QUEUED)
    return situation.unit.start(stage, _fix_round(situation.marker, situation.config) if stage == "fix" else 0)


def _waiting_for_a_person(situation: _Situation) -> list[Action] | None:
    """A question or a failure of a fix or revise run holds every row about the checks back until a person answers."""
    waits = situation.marker.outcome == "needs_input" or situation.marker.outcome in RETRYABLE
    if waits and _stage_to_restart(situation.marker) is not None:
        return _status(situation.issue, NEEDS_HUMAN)
    return None


def _checks(situation: _Situation) -> str:
    return checks_state(situation.pull, situation.config.dispatcher.required_checks)


def _fix_failed_checks(situation: _Situation) -> _Start | None:
    done = _fix_rounds_done(situation.marker, situation.config)
    if _checks(situation) == "failed" and done < situation.config.dispatcher.max_fix_rounds:
        return situation.unit.start("fix", done + 1)
    return None


def _give_up_on_failed_checks(situation: _Situation) -> list[Action] | None:
    done = _fix_rounds_done(situation.marker, situation.config)
    if _checks(situation) == "failed" and done >= situation.config.dispatcher.max_fix_rounds:
        return [PostNotice(situation.issue.number, EXHAUSTED_NOTICE), *_status(situation.issue, NEEDS_HUMAN)]
    return None


def _handed_over(situation: _Situation) -> bool:
    """True when the stream holds the hand-off of this very head: the publisher writes that marker last."""
    head = situation.pull.head_sha
    markers = situation.issue.markers(situation.bot)
    return any(marker.data.get("kind") == "handoff" and marker.data.get("head") == head for marker in markers)


def _hand_off(situation: _Situation) -> list[Action] | None:
    """A finished run whose head passes its checks is handed over once, draft or not.

    After a revise round the person is asked to look again, and a hand-off interrupted before its comment is done
    again. A run that ended without moving a head already handed over changes nothing for the person. A failing
    verdict beside passing checks is a contradiction, and waits.
    """
    if _checks(situation) == "passed" and situation.pull.verdict != "fail" and not _handed_over(situation):
        return [HandOff(situation.issue.number)]
    return None


# The order of the table. A person's asks come before a usage limit's resumption and before the checks.
ASKED_ROWS: tuple[PullRequestRow, ...] = (
    _answer_to_a_question, _retry_after_a_failure, _review_asks_for_changes, _revise_command,
    _resume_after_a_usage_limit, _waiting_for_a_person,
)
# The rows about the checks apply only when the marker is a run that ended `done`: after any other marker (a question,
# a failure, the hand-off) the checks start no run and hand nothing over.
CHECK_ROWS: tuple[PullRequestRow, ...] = (_fix_failed_checks, _give_up_on_failed_checks, _hand_off)


def _table_rows(situation: _Situation) -> list[Action] | _Start | None:
    """The first row of the table that applies, or None when none does or the table does not read this marker."""
    marker = situation.marker
    if not _table_applies(marker):
        return None
    finished_run = _is_run_marker(marker) and marker.outcome == "done"
    for row in (*ASKED_ROWS, *(CHECK_ROWS if finished_run else ())):
        found = row(situation)
        if found is not None:
            return found
    return None


def _after_marker_rows(
    issue: Issue, newest: Marker, unit: _Unit, now: datetime, config: Config, bot: Bot
) -> list[Action] | _Start | None:
    """An open pull request is read by its table first, then by today's rows, both against the same marker."""
    pull = issue.pull_request
    if pull is None or not pull.open:
        return _todays_rows(issue, newest, unit, now, config, bot)
    marker = _table_marker(issue, newest, config, bot)
    if isinstance(marker, list):  # a `needs-app` notice nobody has answered yet
        return marker
    if marker is None:  # nothing but `needs-app` notices: the first run is still to start
        return _todays_rows(issue, newest, unit, now, config, bot)
    found = _table_rows(_Situation(issue, pull, marker, unit, now, config, bot))
    return found if found is not None else _todays_rows(issue, marker, unit, now, config, bot)


def _todays_rows(
    issue: Issue, marker: Marker, unit: _Unit, now: datetime, config: Config, bot: Bot
) -> list[Action] | _Start | None:
    """The rows of an issue by its marker's outcome, as before a pull request had a life of its own."""
    trusted_after = _trusted_comments_after(issue, marker, config, bot)
    outcome = marker.outcome
    if outcome == "needs_input":
        return _needs_input_rows(issue, trusted_after)
    if outcome in RETRYABLE:
        return _failure_rows(issue, trusted_after)
    if outcome == "usage_limit":
        return _usage_limit_rows(issue, marker, now)
    if outcome == "done" or marker.data.get("kind") == "handoff":  # the hand-off follows its pull request like a run
        return _done_rows(issue, unit)
    return []  # anything else: an unknown outcome


@dataclass(frozen=True)
class _Wants:
    """An issue that wants a run: the run, and the unit whose rules (its app, its status) the start follows."""

    start: _Start
    unit: _Unit


Rows = list[Action] | _Wants


def _job_and_settling_rows(issue: Issue, jobs: Sequence[JobView], unit: _Unit, bot: Bot) -> list[Action] | None:
    """Rows 1 to 3 of any unit: its job, finished or live, and a job closed so lately that its marker is not listed."""
    from_jobs = _job_rows(issue, jobs, unit)
    if from_jobs is not None:
        return from_jobs
    if _is_settling(issue, jobs, bot):  # a closed job whose marker is not visible yet: do nothing this poll
        return []
    return None


def _marker_rows(
    issue: Issue, view: Issue, unit: _Unit, now: datetime, config: Config, bot: Bot
) -> list[Action] | _Wants:
    """The rows by the newest marker of `view`; `issue` is the whole stream, which still answers who has spoken.

    A unit without a marker, or whose marker lets it start, wants a run of its first stage.
    """
    marker = _last_marker(view, bot)
    if marker is None:
        rows = _without_marker_rows(view, _trusted_comments_after(issue, None, config, bot), config)
    else:
        rows = _after_marker_rows(view, marker, unit, now, config, bot)
    if rows is None:
        return _Wants(unit.start(), unit)
    return _Wants(rows, unit) if isinstance(rows, _Start) else rows


def _small_change_rows(issue: Issue, jobs: Sequence[JobView], now: datetime, config: Config, bot: Bot) -> Rows:
    """What a trusted open small change needs: its stream is the issue and its open pull request."""
    early = _job_and_settling_rows(issue, jobs, SMALL_CHANGE, bot)
    if early is not None:
        return early
    if issue.pull_request is not None and issue.pull_request.merged:  # its pull request is merged
        return _status(issue, DONE)
    return _marker_rows(issue, issue, SMALL_CHANGE, now, config, bot)


def _steps_phase_rows(issue: Issue) -> Rows:
    """The rows of an epic in its steps phase that read a marker: Task 9 of the epic pipeline plan fills them.

    Until then this is the empty place for them, and it returns an empty list: the epic gets no further action.
    """
    return []


def _epic_rows(issue: Issue, jobs: Sequence[JobView], now: datetime, config: Config, bot: Bot) -> Rows:
    """What a trusted open epic needs, by its phase (see `epics.phase`).

    The job rows come first, in every phase and before the view is cut: a finished job must be published and a live
    one must show its status whatever the phase is. In its design or plan phase the epic is then a unit of work like
    a small change, read in its phase's view of the stream: the marker and the replies are those of the phase, and
    the runs of an earlier phase are looked through. An epic whose view cannot be cut gets only the job rows.
    """
    state = issue.epic
    if state is None:
        return []
    phase = epics.phase(state)
    unit = UNIT_OF_PHASE[phase]
    early = _job_and_settling_rows(issue, jobs, unit, bot)
    if early is not None:
        return early
    if phase == "steps":
        return _steps_phase_rows(issue)
    view = epics.phase_view(issue)
    if view is None:  # the previous phase's merge time does not parse
        return []
    return _marker_rows(issue, _without_looked_through(view, unit, bot), unit, now, config, bot)


def _open_issue_rows(issue: Issue, jobs: Sequence[JobView], now: datetime, config: Config, bot: Bot) -> Rows:
    """What a trusted open issue needs, by its kind. A step issue (Task 9) and an unknown kind get no rows."""
    if issue.kind == "fix":
        return _small_change_rows(issue, jobs, now, config, bot)
    if issue.kind == "epic":
        return _epic_rows(issue, jobs, now, config, bot)
    return []


# Rules 5 to 7 -----------------------------------------------------------------------------------------------------


def _usage_limit_ahead(snapshot: Snapshot, now: datetime, config: Config, bot: Bot) -> bool:
    """True when an open trusted issue's last marker is a usage limit whose `retry_at` is still ahead."""
    for issue in snapshot.issues:
        marker = _last_marker(issue, bot)
        if (
            issue.open and _trusted(issue.trigger_actor, config) and marker is not None
            and marker.outcome == "usage_limit" and _retry_is_ahead(marker, now)
        ):
            return True
    return False


def _starts_blocked(
    snapshot: Snapshot, jobs: Sequence[JobView], now: datetime, config: Config, bot: Bot
) -> bool:
    """One job at a time, and none while halted, while a usage limit still holds or while an issue settles.

    A closed job counts only while its issue settles: until its marker is listed, the outcome it published, a usage
    limit for one, is not known yet.
    """
    settling = any(_is_handled(issue, config) and _is_settling(issue, jobs, bot) for issue in snapshot.issues)
    return (snapshot.halted or any(job.state != "closed" for job in jobs) or settling
            or _usage_limit_ahead(snapshot, now, config, bot))


def _wants_to_start(
    issue: Issue, snapshot: Snapshot, config: Config, unit: _Unit
) -> tuple[list[Action], str | None]:
    """The actions of an issue that wants to start, and its app when it still does after rules 5 and 6."""
    app = APP_OF_UNIT[unit.first_stage](issue, snapshot.apps, config)
    if app is None:  # rule 5
        return [PostNotice(issue.number, "needs-app"), *_status(issue, NEEDS_HUMAN)], None
    if PAUSE_LABEL in issue.labels:  # rule 6
        return _status(issue, QUEUED), None
    return [], app


def decide(snapshot: Snapshot, jobs: Sequence[JobView], now: datetime, config: Config, bot: Bot) -> list[Action]:
    """The actions this poll calls for. Pure: same input, same list, no clock and no I/O. `now` must be aware."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be a timezone-aware datetime")
    actions = _close_dead_jobs(jobs, _live_issue_numbers(snapshot, config))
    ordered = sorted(snapshot.issues, key=lambda issue: issue.number)
    for issue in ordered:
        if not issue.open:
            actions += _closed_issue(issue)

    pending: list[tuple[Issue, list[Action]]] = []  # trusted open issues, with their actions so far
    app_of: dict[int, tuple[str, _Start]] = {}  # issues that want to start, in ascending number
    for issue in ordered:
        if not _is_handled(issue, config):  # rule 3
            continue
        rows = _open_issue_rows(issue, jobs, now, config, bot)
        if isinstance(rows, _Wants):
            wanted = rows.start
            rows, app = _wants_to_start(issue, snapshot, config, rows.unit)
            if app is not None:
                app_of[issue.number] = (app, wanted)
        pending.append((issue, rows))

    blocked = _starts_blocked(snapshot, jobs, now, config, bot)
    first = next(iter(app_of)) if app_of and not blocked else None
    for issue, rows in pending:
        actions += rows
        if issue.number == first:
            app, wanted = app_of[issue.number]
            actions += [*_status(issue, wanted.working), StartJob(issue.number, app, wanted.stage, wanted.round)]
        elif issue.number in app_of:
            actions += _status(issue, QUEUED)
    return actions

