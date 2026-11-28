"""The dispatcher program: poll GitHub, decide, apply, and publish finished runs; `python -m factory.dispatcher`."""

import argparse
import json
import logging
import os
import re
import signal
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import BinaryIO, Protocol

try:
    import fcntl
except ImportError:  # not on Windows: there the lock is skipped
    fcntl = None

from factory import compose, epics, gitops, jobs, plan, snapshot, threads, units
from factory.config import Config, ConfigError, is_trusted
from factory.config import load as load_config
from factory.decide import (
    Action, CloseJob, FinishEpic, HandOff, JobView, PostNotice, PublishRun, SetStatus, StartJob, SyncSteps, decide,
    reviews_to_answer, revise_instruction,
)
from factory.github_api import GitHub, GitHubError, RateLimited, post_as_app
from factory.github_auth import AuthError, InstallationToken
from factory.gitops import GitError
from factory.publish import Publisher
from factory.result import PULL_REQUEST_STAGES
from factory.snapshot import Bot, Check, EpicDocuments, Issue, PullRequest, Snapshot, work_branches
from factory.split import Splitter
from factory.spool import COMMIT_SHA, JOB_ID, TIME_FORMAT, Spool, SpoolError, new_job_id
from factory.units import NotReady, PlanChanged, Unit

log = logging.getLogger("factory.dispatcher")

REPOSITORY = re.compile(r"(?!\.+/)[A-Za-z0-9._-]+/(?!\.+$)[A-Za-z0-9._-]+")
LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*(?:\[bot\])?")  # git and the request refuse a leading "-"
DIGITS = re.compile(r"[0-9]+")  # explicit [0-9]: \d would accept other scripts' digits
MAIN_BRANCH = "refs/heads/main"
MAX_LOG_BYTES = 200_000  # the end of a check's log read for a fix run
UNREADABLE_LOG = "the log could not be read"
SETTLE_WINDOW = timedelta(minutes=10)  # how long a published job still holds its issue while GitHub's listing lags
UNREADABLE_REQUEST = "unreadable request"
FIRST_RETRY_SECONDS = 60
LONGEST_RETRY_SECONDS = 30 * 60
MAX_PUBLISH_ATTEMPTS = 8  # failed publications of a job before it is shown as an internal error instead
ATTEMPTS_FILE = "attempts.json"
SHORTEST_RATE_LIMIT_SLEEP_SECONDS = 60  # a reset time that is not ahead must not make the loop spin
LONGEST_SLEEP_SECONDS = 3600
SLEEP_SLICE_SECONDS = 1.0
PRUNE_EVERY = timedelta(hours=1)
GC_EVERY = timedelta(days=1)
STATE_DIRECTORY_MODE = 0o700


class NoPullRequest(Exception):
    """A fix or revise run was decided for an issue that has no open pull request with a head commit to work on."""


# What can go wrong in one poll that the next poll may not meet again. A step's `PlanChanged` and a `NotReady` base
# are decided again by the next poll; a `ValueError` (a text or a record the factory's own checks refuse) is a failed
# action too, but of an action only: the loop of `tick` catches it beside these, `run` does not.
RECOVERABLE = (GitHubError, GitError, SpoolError, AuthError, NoPullRequest, PlanChanged, NotReady, OSError)
FIXED_MESSAGE_ERRORS = (NotReady, PlanChanged)  # their messages are constants of `units`, by their contracts

NO_MAIN_LINE = "the head of main is unknown, so the epics that need their documents wait"
LACKS_MAIN_LINE = "the mirror lacks the head of main, so the epics that need their documents wait"
FETCH_LINE = "the mirror could not be fetched, so the epics that need their documents wait"
UNREAD_DOCUMENTS_LINE = "issue #%d: its documents could not be read from the mirror this poll, so it waits"
PHASE_LINE = "issue #%d: the time its previous phase merged could not be read, so it is left to its jobs"
# Why a sync wrote nothing, or stopped: the level and the words the dispatcher logs for each of `split.SYNC_REASONS`
# but `done`.
SYNC_LINES = {
    "plan-changed": (logging.INFO, "issue #%d: the plan changed since the poll; the split waits for the next one"),
    "limit": (logging.INFO, "issue #%d: the split made as many writes as one poll may; the rest waits for the next poll"),
    "no-documents": (logging.WARNING,
                     "issue #%d: the epic's documents could not be read for the split; it waits for the next poll"),
    "not-an-epic": (logging.WARNING, "issue #%d: the issue is no open epic any more; nothing was split"),
    "bad-action": (logging.WARNING,
                   "issue #%d: the split was given a plan digest it could not use; nothing was written"),
    "nothing-needed": (logging.WARNING,
                       "issue #%d: the split planned writes that were already made; if this repeats, the snapshot "
                       "and GitHub disagree about the epic's step issues"),
}

class SettingsError(ValueError):
    """The environment lacks a setting or holds a malformed one; the message names variables, never their values."""


class AlreadyRunning(Exception):
    """Another dispatcher holds the lock on the state directory."""


@dataclass(frozen=True)
class Settings:
    repository: str
    app_id: str
    installation_id: str
    key_file: Path
    bot: Bot
    spool_dir: Path
    mirror_dir: Path
    state_dir: Path

    @property
    def mirror(self) -> Path:
        return self.mirror_dir / "repo.git"

    @property
    def workrepo(self) -> Path:
        return self.state_dir / "work.git"

    @property
    def scratch(self) -> Path:
        return self.state_dir / "scratch"


def settings_from_env(env: Mapping[str, str]) -> Settings:
    """Read every setting, or raise a SettingsError naming each variable that is missing or malformed."""
    problems: list[str] = []

    def text(name: str, pattern: re.Pattern[str] | None = None, *, absolute: bool = False) -> str:
        value = env.get(name, "")
        if not value:
            problems.append(f"{name} is missing")
        elif pattern is not None and pattern.fullmatch(value) is None:
            problems.append(f"{name} is malformed")
        elif absolute and not Path(value).is_absolute():
            problems.append(f"{name} must be an absolute path")
        else:
            return value
        return ""

    repository = text("FACTORY_REPOSITORY", REPOSITORY)
    app_id = text("FACTORY_APP_ID", re.compile(r"\S+"))
    installation_id = text("FACTORY_INSTALLATION_ID", DIGITS)
    key_file = text("FACTORY_APP_KEY_FILE")
    login = text("FACTORY_BOT_LOGIN", LOGIN)
    user_id = text("FACTORY_BOT_USER_ID", DIGITS)
    if user_id and int(user_id) <= 0:
        problems.append("FACTORY_BOT_USER_ID must be positive")
    spool_dir = text("FACTORY_SPOOL_DIR", absolute=True)
    mirror_dir = text("FACTORY_MIRROR_DIR", absolute=True)
    state_dir = text("FACTORY_STATE_DIR", absolute=True)
    if problems:
        raise SettingsError("; ".join(problems))
    return Settings(repository, app_id, installation_id, Path(key_file), Bot(login, int(user_id)), Path(spool_dir),
                    Path(mirror_dir), Path(state_dir))


def _issue_of(job_id: str, request: object) -> int | None:
    """The issue a job is for, named by its id; None unless the request's branch is a work branch of that issue."""
    if JOB_ID.fullmatch(job_id) is None:
        return None
    number = int(job_id.split("-")[2])
    branch = request.get("branch") if isinstance(request, dict) else None
    return number if number >= 1 and branch in work_branches(number) else None


def _closed_recently(spool: Spool, job_id: str, now: datetime) -> bool:
    """True when the dispatcher closed the job within the settle window after publishing it."""
    try:
        record = spool.read_job_json(job_id, "closed.json")
    except SpoolError:
        return False
    reason = record.get("reason") if record else None
    stamp = record.get("closed_at") if record else None
    if not (isinstance(reason, str) and reason in compose.OUTCOME_WORDS and isinstance(stamp, str)):
        return False
    try:
        closed_at = datetime.strptime(stamp, TIME_FORMAT).replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    return now - closed_at < SETTLE_WINDOW


def _epic_of(spool: Spool, job_id: str) -> int:
    """The epic the job's own `job.json` names, 0 for none: no job file, an odd one, or no usable number in it."""
    try:
        record = spool.read_job_json(job_id, "job.json")
    except SpoolError:
        return 0
    epic = record.get("epic") if record else None
    return epic if isinstance(epic, int) and not isinstance(epic, bool) and epic > 0 else 0


def job_views(spool: Spool, now: datetime, *, close_unreadable: bool = True) -> list[JobView]:
    """A view of every job that is not closed, and of each job published within the last ten minutes.

    A job whose request cannot be read is closed with the reason `unreadable request` (not when
    `close_unreadable` is false) and has no view. A job closed for another reason, such as a discard, has none.
    """
    views = []
    for job_id in spool.job_ids():
        state = spool.state(job_id)
        try:
            issue = _issue_of(job_id, spool.request(job_id))
        except SpoolError:
            issue = None
        if state == "closed":
            if issue is not None and _closed_recently(spool, job_id, now):
                views.append(JobView(job_id, issue, state, _epic_of(spool, job_id)))
        elif issue is None:
            if close_unreadable:
                spool.close(job_id, UNREADABLE_REQUEST, now)
        else:
            views.append(JobView(job_id, issue, state, _epic_of(spool, job_id)))
    return views


def _retry_delay(failures: int) -> timedelta:
    return timedelta(seconds=min(FIRST_RETRY_SECONDS * 2 ** (failures - 1), LONGEST_RETRY_SECONDS))


class Git(Protocol):
    """The network and work-repository part of `factory.gitops` the dispatcher uses, so that a test can stand in for it.

    It has no reader of commits or trees. Those are read through `gitops.MirrorReader`, straight from the mirror's own
    objects with plumbing that never touches the network, so a test reads a real repository there and stands in for
    nothing.
    """

    def ensure_mirror(self, mirror: Path, url: str, token: str) -> None: ...

    def ensure_workrepo(self, workrepo: Path, mirror: Path) -> None: ...

    def resolve(self, repo: Path, ref: str) -> str | None: ...

    def run_git(self, repo: Path | None, *args: str) -> bytes: ...


@dataclass(frozen=True)
class _Poll:
    """What an applied action needs of the poll it was decided in."""

    issues: Mapping[int, Issue]
    main_sha: str
    apps: tuple[str, ...]


@dataclass(frozen=True)
class _Run:
    """A run being started: its issue and action, the unit it works on, the commit it starts from and its pull request."""

    issue: Issue
    action: StartJob
    unit: Unit
    base: str
    pull: PullRequest | None
    poll: _Poll


@dataclass(frozen=True)
class _Job:
    """The text and files a run is given besides `request.json`, and the title `job.json` shows (None: the issue's)."""

    context: str
    files: Mapping[str, bytes]
    title: str | None = None


class Dispatcher:
    """One tick: read GitHub, decide, apply; and the loop and upkeep around it."""

    def __init__(
        self,
        settings: Settings,
        config: Config,
        github: GitHub,
        spool: Spool,
        publisher: Publisher,
        *,
        token: Callable[[], str],
        git: Git = gitops,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self._settings = settings
        self._config = config
        self._github = github
        self._spool = spool
        self._publisher = publisher
        self._token = token
        self._git = git
        self._clock = clock
        self._publish_failures: dict[str, tuple[int, datetime]] = {}  # job id -> failed attempts, next attempt
        self._last_prune = clock()
        self._last_gc: datetime | None = None  # none yet: the first idle housekeeping collects

    def prepare(self) -> None:
        self._spool.prepare("dispatcher")

    def tick(self, dry_run: bool = False) -> list[Action]:
        """Fetch, decide and apply; return the actions decided. With `dry_run` nothing is written anywhere."""
        now = self._clock()
        current = snapshot.fetch(self._github, self._config, self._settings.bot)
        current = self._with_documents(current, dry_run)
        self._log_unread(current)
        views = job_views(self._spool, now, close_unreadable=not dry_run)
        actions = decide(current, views, now, self._config, self._settings.bot)
        if dry_run:
            return actions
        poll = _Poll({issue.number: issue for issue in current.issues}, current.main_sha, current.apps)
        waiting = {view.job_id for view in views if view.state != "closed"}
        self._publish_failures = {job: failure for job, failure in self._publish_failures.items() if job in waiting}
        failed_issues: set[int] = set()  # what follows a failed action for an issue may depend on it
        for action in actions:
            if isinstance(action, PublishRun):
                self._publish(action, poll.issues[action.issue], now)  # a failure delays this job only
                continue
            if getattr(action, "issue", None) in failed_issues:
                continue
            log.info("%s", action.describe())  # an action's description holds no text from the issue
            try:
                self._apply(action, poll, now)
            except RateLimited:
                raise
            except (*RECOVERABLE, ValueError) as error:  # ValueError: a text or record the factory's checks refuse
                log.error("%s failed: %s", action.describe(), _failure_words(error))
                if hasattr(action, "issue"):
                    failed_issues.add(action.issue)
        return actions

    def _reader(self) -> gitops.MirrorReader:
        return gitops.MirrorReader(self._settings.mirror)

    def _fetch_mirror(self) -> None:
        settings = self._settings
        self._git.ensure_mirror(settings.mirror, f"https://github.com/{settings.repository}.git", self._token())

    def _log_unread(self, current: Snapshot) -> None:
        """One fixed line for each issue this poll could not read in full, and for each trusted open epic whose phase
        cannot be cut (the time its previous phase merged does not parse)."""
        for issue in current.issues:
            if issue.unreadable:
                log.warning("issue #%d could not be read in full this poll, so it is left as it is", issue.number)
            elif (issue.kind == "epic" and issue.open and is_trusted(issue.trigger_actor or "", self._config)
                  and epics.phase_view(issue) is None):
                log.warning(PHASE_LINE, issue.number)

    def _with_documents(self, current: Snapshot, dry_run: bool) -> Snapshot:
        """The snapshot with the documents of each epic that needs them, read from the mirror at the head of `main`.

        Without an epic that needs them, nothing is read. Without a head of `main` nothing is read either, and one line
        says so; a mirror that lacks the head is fetched first, but not with `dry_run`, which reads what the mirror has.
        Either way the epics keep no documents, which makes them wait.
        """
        if not any(epics.needs_documents(issue) for issue in current.issues):
            return current
        main = current.main_sha
        if gitops.SHA.fullmatch(main) is None:
            log.warning(NO_MAIN_LINE)
            return current
        if not self._mirror_holds(self._reader(), main, fetch=not dry_run):
            return current
        found, failed = epics.with_documents(current, self._reader(), self._config)
        for number in failed:
            log.error(UNREAD_DOCUMENTS_LINE, number)
        return found

    def _mirror_holds(self, reader: gitops.MirrorReader, commit: str, *, fetch: bool = True) -> bool:
        """Whether the mirror holds the commit, fetching it once when it does not (never with `fetch` false: a dry run).

        A fetch that fails the way the next poll may not (git, a token, the disk, GitHub but for its rate limit, which
        ends the poll) logs one fixed line and answers no; so does a mirror that lacks the commit after the fetch.
        """
        if _holds(reader, commit):
            return True
        if fetch:
            try:
                self._fetch_mirror()
            except RateLimited:
                raise
            except (GitError, AuthError, GitHubError, OSError):
                log.error(FETCH_LINE)
                return False
            if _holds(reader, commit):
                return True
        log.warning(LACKS_MAIN_LINE)
        return False

    def run(self, stop: threading.Event) -> None:
        """Tick until `stop` is set; the current tick always finishes."""
        poll = float(self._config.dispatcher.poll_seconds)
        while not stop.is_set():
            delay = poll
            try:
                self.tick()
            except RateLimited as error:
                wait = error.retry_at - self._clock().timestamp()
                delay = float(min(max(wait, SHORTEST_RATE_LIMIT_SLEEP_SECONDS), LONGEST_SLEEP_SECONDS))
                log.error("GitHub's rate limit is reached; waiting %d seconds", delay)
            except RECOVERABLE as error:
                log.error("the poll failed: %s", _poll_failure(error))
            self.housekeeping()
            _sleep(stop, delay)

    def housekeeping(self) -> None:
        """Prune the spool about hourly and collect garbage in the git repositories about daily; never raises."""
        now = self._clock()
        if now - self._last_prune >= PRUNE_EVERY:
            self._last_prune = now
            try:
                self._spool.prune("dispatcher", now)
            except RECOVERABLE as error:
                log.error("pruning the spool failed: %s", type(error).__name__)
        if self._last_gc is None or now - self._last_gc >= GC_EVERY:
            try:
                idle = self._is_idle()
            except RECOVERABLE as error:
                log.error("the idle check failed: %s", type(error).__name__)
            else:
                if idle:
                    self._last_gc = now
                    self._collect_garbage()  # logs its own failures

    def _collect_garbage(self) -> None:
        """Run `git gc` in each git repository that exists; before the first job starts neither does."""
        for repository in (self._settings.mirror, self._settings.workrepo):
            if not repository.is_dir():
                continue
            try:
                self._git.run_git(repository, "gc", "--quiet")
            except (GitError, OSError) as error:
                log.error("git maintenance failed: %s", type(error).__name__)

    def _is_idle(self) -> bool:
        """True when no job is waiting, running or waiting to be published."""
        return all(self._spool.state(job_id) == "closed" for job_id in self._spool.job_ids())

    def _publish(self, action: PublishRun, issue: Issue, now: datetime) -> None:
        """Publish a finished run unless its retry time has not come, or give up on it after too many failures.

        A failure delays the next attempt and is counted in the job's own directory, so that the count survives a
        restart. Once MAX_PUBLISH_ATTEMPTS have failed the publisher shows the run as an internal error instead, and
        when even that fails it is tried again after the longest delay. A failure affects this job only.
        """
        failures, next_attempt = self._publish_failures.get(action.job_id, (0, now))
        if now < next_attempt:
            return
        stored, first_failed_at = self._failed_attempts(action.job_id)
        failed = max(failures, stored)  # the memory counts on when the count could not be stored
        giving_up = failed >= MAX_PUBLISH_ATTEMPTS
        log.info("%s", action.describe())
        try:
            if giving_up:
                since = (first_failed_at or now).strftime(TIME_FORMAT)
                log.warning("job %s: publishing it failed %d times since %s; it is shown as an internal error instead",
                            action.job_id, failed, since)
                outcome = self._publisher.give_up(action.job_id, issue, now)
            else:
                outcome = self._publisher.publish(action.job_id, issue, now)
        except RateLimited:
            raise
        except (*RECOVERABLE, ValueError) as error:  # ValueError: a value compose or a record refused
            log.error("%s failed: %s", action.describe(), type(error).__name__)
            delay = timedelta(seconds=LONGEST_RETRY_SECONDS) if giving_up else _retry_delay(failed + 1)
            self._publish_failures[action.job_id] = (failed + 1, now + delay)
            self._count_failure(action.job_id, failed + 1, first_failed_at or now)
            return
        self._publish_failures.pop(action.job_id, None)
        log.info("job %s: published as %s", action.job_id, compose.OUTCOME_WORDS.get(outcome, outcome))

    def _failed_attempts(self, job_id: str) -> tuple[int, datetime | None]:
        """The count of failed publications stored for the job and the time of the first; (0, None) for none."""
        try:
            record = self._spool.read_job_json(job_id, ATTEMPTS_FILE) or {}
        except SpoolError:
            return 0, None
        count, first = record.get("failed"), record.get("first_failed_at")
        if not (isinstance(count, int) and not isinstance(count, bool) and count > 0 and isinstance(first, str)):
            return 0, None
        try:
            return count, datetime.strptime(first, TIME_FORMAT).replace(tzinfo=timezone.utc)
        except ValueError:
            return 0, None

    def _count_failure(self, job_id: str, count: int, first_failed_at: datetime) -> None:
        """Store the count of failed publications; one that cannot be stored still counts in memory."""
        record = {"failed": count, "first_failed_at": first_failed_at.astimezone(timezone.utc).strftime(TIME_FORMAT)}
        try:
            self._spool.write_job_json(job_id, ATTEMPTS_FILE, record)
        except SpoolError as error:  # its message names the file by its job-relative name only
            log.error("job %s: the count of failed publications cannot be stored: %s", job_id, error)

    def _apply(self, action: Action, poll: _Poll, now: datetime) -> None:
        if isinstance(action, SetStatus):
            self._publisher.set_status(action.issue, action.add, action.remove)
        elif isinstance(action, StartJob):
            self._start_job(poll.issues[action.issue], action, now, poll)
        elif isinstance(action, HandOff):
            self._publisher.hand_off(poll.issues[action.issue])
        elif isinstance(action, PostNotice):
            self._publisher.post_notice(poll.issues[action.issue], action.key, action.digest)
        elif isinstance(action, CloseJob):
            self._spool.close(action.job_id, action.reason, now)
        elif isinstance(action, SyncSteps):
            self._sync(poll.issues[action.issue], action, poll)
        elif isinstance(action, FinishEpic):
            self._splitter(poll).finish(poll.issues[action.issue], action)
        else:
            raise TypeError(f"unknown action {type(action).__name__}")

    # The split ----------------------------------------------------------------------------------------------------

    def _splitter(self, poll: _Poll) -> Splitter:
        """The splitter for this poll: its documents are read with the apps this poll saw."""
        return Splitter(self._github, self._config, self._settings.bot, self._documents_now(poll.apps))

    def _sync(self, epic: Issue, action: SyncSteps, poll: _Poll) -> None:
        result = self._splitter(poll).sync(epic, action)
        found = SYNC_LINES.get(result.reason)
        if found is not None:
            log.log(found[0], found[1], epic.number)

    def _documents_now(self, apps: tuple[str, ...]) -> Callable[[Issue], EpicDocuments | None]:
        """The epic's documents at the head of `main` as GitHub shows it now, not as the poll did.

        The mirror is fetched when it lacks that head. None when the read is not possible: no app, an empty or odd
        head, a commit the mirror still lacks after the fetch (or a fetch that failed), or git failing; the splitter
        then writes nothing. A failed request for the head is not None: it raises, and the action fails.
        """
        def read(epic: Issue) -> EpicDocuments | None:
            app = jobs.choose_epic_app(epic, apps, self._config, new_app=False)
            head = self._head_of_main()
            if app is None or head is None:
                return None
            reader = self._reader()
            try:
                if not self._mirror_holds(reader, head):
                    return None
                return epics.documents(reader, commit=head, app=app, epic=epic.number)
            except GitError:
                return None

        return read

    def _head_of_main(self) -> str | None:
        answer = self._github.get(f"{self._github.repo}/git/ref/heads/main")
        target = answer.get("object") if isinstance(answer, dict) else None
        sha = target.get("sha") if isinstance(target, dict) else None
        return sha if isinstance(sha, str) and gitops.SHA.fullmatch(sha) else None

    # Starting a run -----------------------------------------------------------------------------------------------

    def _start_job(self, issue: Issue, action: StartJob, now: datetime, poll: _Poll) -> None:
        pull = _pull_request_to_work_on(issue) if action.stage in PULL_REQUEST_STAGES else None  # before any fetch
        unit = units.unit_of(issue, action.stage, pull)
        if unit.kind == "step":  # a start that cannot succeed fails before a fetch
            units.require_merges_known(unit, poll.issues.get(unit.epic), poll.issues)
        settings = self._settings
        self._fetch_mirror()
        self._git.ensure_workrepo(settings.workrepo, settings.mirror)
        run = _Run(issue, action, unit, self._base_of(unit, pull, poll), pull, poll)
        # What each stage's job is made of: its context, the files beside it and the title its job file shows.
        build = {
            "fix_issue": self._plain_job, "design": self._plain_job, "plan": self._plan_job, "step": self._step_job,
            "fix": self._pull_request_job, "revise": self._pull_request_job,
        }[action.stage]
        built = build(run)
        job_id = new_job_id(action.stage, issue.number, now)
        request = jobs.request_file(job_id=job_id, stage=action.stage, app=action.app, branch=unit.branch,
                                    base_sha=run.base, repository=settings.repository, config=self._config,
                                    bot=settings.bot, round=action.round, pull_request=pull.number if pull else 0,
                                    epic=unit.epic, step_id=unit.step_id)
        problems = jobs.validate_request(request)
        if problems:  # the runner and the publisher would refuse it, so the job would never end
            raise SpoolError(f"request.json would be refused: {'; '.join(problems)}")
        job = jobs.job_file(stage=action.stage, app=action.app, issue=issue, branch=unit.branch, base_sha=run.base,
                            config=self._config, round=action.round, epic=unit.epic, step_id=unit.step_id,
                            title=built.title)
        job = units.with_plan_base(job, unit, self._reader(), poll.main_sha)
        self._spool.submit(job_id, {
            "request.json": _json(request),
            "job.json": _json(job),
            "context.md": built.context.encode("utf-8", errors="replace"),  # GitHub's JSON may hold a lone surrogate
            **built.files,
        })

    def _base_of(self, unit: Unit, pull: PullRequest | None, poll: _Poll) -> str:
        """The commit a run starts from.

        A run on a pull request starts from the work branch, which must still be the head the poll saw: a branch that
        moved since, or a mirror that lags, fails this poll and the next one decides again. A first run goes on from
        the checked commits a run that asked a question left on its branch. Else a small change starts from the
        mirror's `main`, and a design, plan or step from `main`'s head as the poll saw it, which the mirror (fetched
        just now) must hold: a commit the poll could have seen newer work than, or none, starts nothing.
        """
        mirror = self._settings.mirror
        head = self._git.resolve(mirror, f"refs/heads/{unit.branch}")
        if pull is not None:
            if head != pull.head_sha:
                raise GitError("resolve", "the work branch is not at the head of the pull request")
            return head
        if head:
            return head
        if unit.kind == "fix":
            head = self._git.resolve(mirror, MAIN_BRANCH)
            if head is None:
                raise GitError("resolve", "no commit to start from")
            return head
        units.require_main(self._reader(), poll.main_sha)
        return poll.main_sha

    def _plain_job(self, run: _Run) -> _Job:
        """A small change's first run and an epic's design run: the issue's own context."""
        return _Job(jobs.context(run.issue, self._config, self._settings.bot), {})

    def _plan_job(self, run: _Run) -> _Job:
        """The epic's context and where its merged design is on `main` at the head the poll saw.

        The run's base must hold the design's merge. A restart's base is its branch's head, not a commit of `main`, so
        the design is looked up, and named, at the poll's head of `main`, which the mirror must hold.
        """
        reader = self._reader()
        state = run.issue.epic
        main = run.poll.main_sha
        units.require_design_in(reader, state.design if state is not None else None, run.base)
        units.require_main(reader, main)
        path = units.design_path(reader, main, run.action.app, run.unit.epic)
        context = jobs.context(run.issue, self._config, self._settings.bot, sections=[jobs.design_section(path, main)])
        return _Job(context, {})

    def _step_job(self, run: _Run) -> _Job:
        """A step's context: its own text on `main` (as the poll saw `main`), then its stream's comments.

        The step must be in a usable plan there, and still be there, in the same text, in the freshest `main` the
        mirror holds. A step that never ran must also have the text its issue was made from; a restart builds the text
        as `main` has it now. Every step it depends on must have merged into `main` as the poll saw it.
        """
        bot = self._settings.bot
        documents = self._documents_at_main(run)
        parsed = epics.usable_plan(documents)
        step = units.step_to_build(parsed, run.unit.step_id)
        self._require_step_unmoved(run, step)
        if units.is_first_run(run.issue, bot):
            units.require_first_text(step, run.issue)
        units.require_dependencies(self._reader(), step, run.poll.issues[run.unit.epic], run.poll.issues,
                                   run.poll.main_sha)
        lead = units.step_lead(step, parsed, documents.directory, run.unit.epic, run.poll.main_sha)
        return _Job(jobs.context(run.issue, self._config, bot, lead=lead), {}, units.job_title(step))

    def _require_step_unmoved(self, run: _Run, step: plan.Step) -> None:
        """Raise `PlanChanged` when the freshest `main` of the mirror holds the step in other text, or not at all.

        The poll's head of `main` stays the run's base and the place its text is read, but the fetch before it may have
        brought newer commits, and a run must not build text that `main` no longer holds: the next poll would post
        `step-changed` while a paid run builds the old text. A mirror whose `main` is the poll's reads nothing twice.
        """
        newest = self._git.resolve(self._settings.mirror, MAIN_BRANCH)
        if newest is None or newest == run.poll.main_sha:
            return
        documents = epics.documents(self._reader(), commit=newest, app=run.action.app, epic=run.unit.epic)
        units.require_step_unmoved(epics.usable_plan(documents), step)

    def _pull_request_job(self, run: _Run) -> _Job:
        """A fix or revise run's sections and files, after the step's lead on a step's pull request.

        The plan is read first, since it costs no request: a step the plan no longer holds gets one fixed line in the
        lead's place.
        """
        bot = self._settings.bot
        lead, title = None, None
        if run.unit.kind == "step":
            documents = self._documents_at_main(run)
            parsed = epics.usable_plan(documents)
            found = parsed.step(run.unit.step_id) if parsed is not None else None
            if found is None:
                lead = [units.NO_STEP_LINE]
            else:
                lead = units.step_lead(found, parsed, documents.directory, run.unit.epic, run.poll.main_sha)
                title = units.job_title(found)
        sections, files = self._pull_request_context(run.issue, run.action.stage, run.pull)
        return _Job(jobs.context(run.issue, self._config, bot, sections=sections, lead=lead), files, title)

    def _documents_at_main(self, run: _Run) -> EpicDocuments:
        """The unit's epic's documents at the head of `main` the poll saw, once the plan's merge is in its history."""
        reader = self._reader()
        epic = run.poll.issues.get(run.unit.epic)
        if epic is None or not epics.visible(reader, epic, run.poll.main_sha):
            raise NotReady(units.PLAN_NOT_VISIBLE)
        return epics.documents(reader, commit=run.poll.main_sha, app=run.action.app, epic=run.unit.epic)

    def _pull_request_context(
        self, issue: Issue, stage: str, pull: PullRequest
    ) -> tuple[list[tuple[str, str]], dict[str, bytes]]:
        """The sections a fix or revise run adds to `context.md`, and the files it adds to its job."""
        builders = {"fix": lambda: self._fix_context(pull), "revise": lambda: self._revise_context(issue, pull)}
        return builders[stage]()

    def _fix_context(self, pull: PullRequest) -> tuple[list[tuple[str, str]], dict[str, bytes]]:
        """The log tail of each failed check and, for a failing review, its text.

        A check that is not a required name is a job whose log shows the failure, while a required name only sums
        them up, so those come last. Only the logs the context will show are read; the others are named.
        """
        required = self._config.dispatcher.required_checks
        failed = sorted((check for check in pull.checks if check.state == "failed"),
                        key=lambda check: (check.name in required, check.name))
        shown, left_out = failed[:jobs.MAX_FAILED_CHECKS], failed[jobs.MAX_FAILED_CHECKS:]
        logs = [(check.name, self._log_of(check)) for check in shown] + [(check.name, "") for check in left_out]
        return jobs.fix_sections(logs, pull.review_text if pull.verdict == "fail" else ""), {}

    def _log_of(self, check: Check) -> str:
        """The end of the check's log, or a line saying it could not be read (a rate limit is not that)."""
        if check.job_id <= 0:
            return UNREADABLE_LOG
        try:
            return self._github.download_text(f"{self._github.repo}/actions/jobs/{check.job_id}/logs", MAX_LOG_BYTES)
        except RateLimited:
            raise
        except GitHubError:
            return UNREADABLE_LOG

    def _revise_context(self, issue: Issue, pull: PullRequest) -> tuple[list[tuple[str, str]], dict[str, bytes]]:
        bot = self._settings.bot
        reviews = reviews_to_answer(issue, self._config, bot)
        found = []
        if reviews:
            owner, name = self._settings.repository.split("/")
            read = threads.fetch(self._github, owner, name, pull.number, {review.id for review in reviews})
            found = list(read.threads)
            if read.more_threads:
                log.warning("issue #%d: the pull request has more review threads than one page, so the run is "
                            "given the first page only", issue.number)
        sections = jobs.revise_sections([(review.submitted_at, review.body) for review in reviews], found,
                                        revise_instruction(issue, self._config, bot), self._config)
        return sections, {"threads.json": _json(jobs.thread_index(found, self._config))}


def _pull_request_to_work_on(issue: Issue) -> PullRequest:
    """The issue's open pull request, which a fix or revise run needs, with its head as a full commit id."""
    pull = issue.pull_request
    if pull is None or not pull.open or COMMIT_SHA.fullmatch(pull.head_sha) is None:
        raise NoPullRequest("no open pull request with a head commit to work on")
    return pull


def _holds(reader: gitops.MirrorReader, commit: str) -> bool:
    """Whether the mirror holds the commit; a mirror that does not exist yet, or cannot be read, holds nothing."""
    try:
        return reader.has_commit(commit)
    except GitError:
        return False


def _json(record: Mapping) -> bytes:
    return (json.dumps(record, indent=2) + "\n").encode("utf-8")


def _sleep(stop: threading.Event, seconds: float) -> None:
    """Wait in short slices so that a stop signal ends the wait within a second or two, whatever the platform."""
    deadline = time.monotonic() + seconds
    while not stop.is_set():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        stop.wait(min(SLEEP_SLICE_SECONDS, remaining))


def _failure_words(error: Exception) -> str:
    """What a failed action's log line says of the error: its type, and for the two types whose message is a fixed
    constant of `units` (`NotReady`, `PlanChanged`) the message too, so that a start held back for good says why.
    Any other message may hold text of GitHub's, a plan's or a path, and is not logged."""
    name = type(error).__name__
    return f"{name}: {error}" if isinstance(error, FIXED_MESSAGE_ERRORS) else name


def _poll_failure(error: Exception) -> str:
    """What a failed poll's log line says: GitHub's own message, which holds no token, query or body; else the class."""
    return str(error) if isinstance(error, GitHubError) else type(error).__name__


def acquire_lock(state_dir: Path) -> BinaryIO | None:
    """Take the exclusive lock that keeps a second dispatcher from starting jobs too; None where there is no flock.

    The lock lasts as long as the returned file stays open. Only contention means another dispatcher holds it: any
    other OSError, from creating or locking the file, is raised as it is.
    """
    if fcntl is None:
        return None
    handle = open(state_dir / "dispatcher.lock", "ab")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise AlreadyRunning from None
    except BaseException:
        handle.close()
        raise
    return handle


def build_dispatcher(settings: Settings, config: Config) -> Dispatcher:
    tokens = InstallationToken(settings.app_id, settings.installation_id, settings.key_file,
                               repository=settings.repository, post=post_as_app)
    github = GitHub(settings.repository, tokens.get, refresh=tokens.refresh)
    spool = Spool(settings.spool_dir)
    publisher = Publisher(
        spool=spool, github=github, config=config, bot=settings.bot, workrepo=settings.workrepo,
        scratch=settings.scratch, push_url=f"https://github.com/{settings.repository}.git", token=tokens.get,
    )
    return Dispatcher(settings, config, github, spool, publisher, token=tokens.get)


def _make_state_directories(settings: Settings) -> None:
    for directory in (settings.state_dir, settings.scratch, settings.mirror_dir):
        directory.mkdir(mode=STATE_DIRECTORY_MODE, parents=True, exist_ok=True)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="factory.dispatcher", description="Poll GitHub and run the factory's jobs.")
    parser.add_argument("--once", action="store_true", help="run one tick and exit")
    parser.add_argument("--dry-run", action="store_true", help="print what one tick would do; write nothing")
    args = parser.parse_args(argv)
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    root = logging.getLogger()
    if root.getEffectiveLevel() > logging.INFO:  # basicConfig sets no level when logging was set up before
        root.setLevel(logging.INFO)
    try:
        settings = settings_from_env(os.environ)
    except SettingsError as error:
        log.error("settings: %s", error)
        return 2
    try:
        config = load_config()
    except ConfigError as error:  # its message names the file and the key, never a value of the environment
        log.error("configuration: %s", error)
        return 2
    dispatcher = build_dispatcher(settings, config)
    if args.dry_run:
        return _one_tick(dispatcher, dry_run=True)
    _make_state_directories(settings)
    try:
        lock = acquire_lock(settings.state_dir)  # held until the process ends
    except AlreadyRunning:
        log.error("another dispatcher holds the lock on the state directory")
        return 1
    except OSError as error:
        log.error("start-up failed: %s", type(error).__name__)
        return 1
    try:
        return _serve(dispatcher, once=args.once)
    finally:
        if lock is not None:
            lock.close()


def _serve(dispatcher: Dispatcher, *, once: bool) -> int:
    dispatcher.prepare()
    if once:
        return _one_tick(dispatcher, dry_run=False)
    stop = threading.Event()
    for name in ("SIGINT", "SIGTERM"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: stop.set())
    dispatcher.run(stop)
    return 0


def _one_tick(dispatcher: Dispatcher, *, dry_run: bool) -> int:
    try:
        actions = dispatcher.tick(dry_run=dry_run)
    except RECOVERABLE as error:
        log.error("the poll failed: %s", _poll_failure(error))
        return 1
    if dry_run:
        for action in actions:
            print(action.describe())
    return 0


if __name__ == "__main__":
    sys.exit(main())
