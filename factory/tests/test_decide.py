"""Tests for the decision function: one test per row of the situation table and per rule."""

import dataclasses
import unittest
from datetime import datetime, timezone
from unittest import mock

from factory import config as factory_config
from factory import compose, markers, plan, snapshot as snapshot_module
from factory.decide import (
    DESIGN_STATUS, PLAN_STATUS, CloseJob, FinishEpic, HandOff, JobView, PostNotice, PublishRun, SetStatus, StartJob,
    SyncSteps, decide, reviews_to_answer, revise_instruction,
)
from factory.epics import Write
from factory.snapshot import (
    Bot, Check, Comment, EpicDocuments, EpicState, Issue, PullRequest, Review, Snapshot, step_link,
)
from factory.tests.fakes import FakeGitHub

CONFIG = factory_config.load()
BOT = Bot("mk-factory[bot]", 4242)
NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
FUTURE = "2026-01-01T13:00:00Z"
PAST = "2026-01-01T11:00:00Z"
BUILDING, QUEUED, NEEDS_HUMAN, DONE = "status:building", "status:queued", "status:needs-human", "status:done"
CLOSE_REASON = "the issue is closed or no longer labelled"
HEAD = "0123456789abcdef0123456789abcdef01234567"
JOB_AT = "20260101T000000Z"  # the creation time a job id carries
JOB1 = f"{JOB_AT}-fix_issue-12-0a1b2c3d"
JOB0 = f"{JOB_AT}-fix_issue-12-0a1b2c3e"


def comment(id: int, body: str = "hello", author: str = "Marfusios") -> Comment:
    return Comment(id, author, 1, "2026-01-01T10:00:00Z", body)


def bot_comment(id: int, body: str) -> Comment:
    return Comment(id, BOT.login, BOT.user_id, "2026-01-01T10:00:00Z", body)


def marker_comment(
    id: int, outcome: str, *, stage: str = "fix_issue", round: int = 0, job_at: str = JOB_AT, job_id: str | None = None,
    retry_at: str = "",
) -> Comment:
    """A run's comment exactly as the factory writes it (`compose.run_comment`), so `decide` reads a real marker."""
    body = compose.run_comment(
        job_id=job_id or f"{job_at}-{stage}-12-{id:08x}", stage=stage, outcome=outcome, duration_seconds=60,
        model="opus", retry_at=retry_at, round=round,
    )
    return bot_comment(id, body)


def odd_marker_comment(id: int, data: dict) -> Comment:
    """A comment of the bot with a marker the factory does not write: whatever `data` says, nothing added."""
    return bot_comment(id, "Something happened.\n\n" + markers.encode(data))


def odd_run_comment(id: int, outcome: object, **odd) -> Comment:
    """A run marker as the factory writes it, except for the fields given in `odd`, which may hold any value."""
    return odd_marker_comment(id, {"kind": "run", "job": f"{JOB_AT}-fix_issue-12-0a1b2c3d", "stage": "fix_issue",
                                   "outcome": outcome, **odd})


def notice_comment(id: int, key: str) -> Comment:
    return bot_comment(id, compose.notice(key))


def handoff_comment(id: int, head: str = HEAD) -> Comment:
    return bot_comment(id, compose.handoff_comment(head, "pass"))


def issue(
    number: int, *, author: str = "Marfusios", open: bool = True, labels: tuple[str, ...] = ("factory:fix",),
    trigger: str | None = "Marfusios", comments: tuple[Comment, ...] = (), pull: PullRequest | None = None,
) -> Issue:
    return Issue(number, "A title", "A body", author, open, labels, trigger, comments, pull)


def snap(*issues: Issue, halted: bool = False, apps: tuple[str, ...] = ("demo",)) -> Snapshot:
    return Snapshot(tuple(issues), halted, apps)


def pull(*, open: bool = False, merged: bool = False) -> PullRequest:
    return PullRequest(5, open, merged, "https://github.com/owner/repo/pull/5")


def run(*issues: Issue, jobs=(), halted: bool = False, apps: tuple[str, ...] = ("demo",)):
    return decide(snap(*issues, halted=halted, apps=apps), list(jobs), NOW, CONFIG, BOT)


def with_marker(number: int, outcome: str, *later: Comment, pr: PullRequest | None = None, **data) -> Issue:
    return issue(number, comments=(marker_comment(3, outcome, **data), *later), pull=pr)


STARTS_12 = [SetStatus(12, BUILDING, ()), StartJob(12, "demo")]
HUMAN_12 = [SetStatus(12, NEEDS_HUMAN, ())]
QUEUED_12 = [SetStatus(12, QUEUED, ())]


class StartTest(unittest.TestCase):
    def test_a_fresh_trusted_issue_starts(self):
        self.assertEqual(run(issue(12)), STARTS_12)

    def test_a_label_from_an_untrusted_actor_does_nothing(self):
        self.assertEqual(run(issue(12, trigger="stranger")), [])
        self.assertEqual(run(issue(12, trigger=None)), [])

    def test_one_job_at_a_time_queues_the_rest(self):
        self.assertEqual(run(issue(13), issue(12)), [*STARTS_12, SetStatus(13, QUEUED, ())])

    def test_an_active_job_blocks_every_start(self):
        for state in ("queued", "running"):
            with self.subTest(state=state):
                actions = run(issue(12), issue(13), jobs=[JobView("j", 13, state)])
                self.assertEqual(actions, [SetStatus(12, QUEUED, ()), SetStatus(13, BUILDING, ())])

    def test_a_finished_job_of_another_issue_blocks_starts_too(self):
        actions = run(issue(12), issue(13), jobs=[JobView("j", 12, "finished")])
        self.assertEqual(actions, [PublishRun("j", 12), SetStatus(13, QUEUED, ())])

    def test_a_naive_now_is_refused(self):
        with self.assertRaises(ValueError):
            decide(snap(issue(12)), [], datetime(2026, 1, 1, 12, 0, 0), CONFIG, BOT)

    def test_a_running_job_of_a_closed_issue_still_blocks_and_is_left_alone(self):
        actions = run(issue(12), issue(13, open=False), jobs=[JobView("j", 13, "running")])
        self.assertEqual(actions, QUEUED_12)

    def test_halt_and_pause_queue_instead_of_starting(self):
        self.assertEqual(run(issue(12), halted=True), QUEUED_12)
        paused = issue(12, labels=("factory:fix", "factory:pause"))
        self.assertEqual(run(paused), QUEUED_12)

    def test_a_paused_issue_does_not_hold_back_the_next_one(self):
        paused = issue(12, labels=("factory:fix", "factory:pause"))
        self.assertEqual(run(paused, issue(13)), [*QUEUED_12, SetStatus(13, BUILDING, ()), StartJob(13, "demo")])

    def test_an_issue_that_waits_for_a_person_does_not_take_the_start_slot(self):
        actions = run(issue(14), issue(12, comments=(marker_comment(3, "failed"),)), issue(13))
        self.assertEqual(
            actions, [SetStatus(12, NEEDS_HUMAN, ()), SetStatus(13, BUILDING, ()), StartJob(13, "demo"),
                      SetStatus(14, QUEUED, ())],
        )


class JobTest(unittest.TestCase):
    def test_a_finished_job_is_published_even_when_halted_or_paused(self):
        job = JobView("j", 12, "finished")
        self.assertEqual(run(issue(12), jobs=[job], halted=True), [PublishRun("j", 12)])
        paused = issue(12, labels=("factory:fix", "factory:pause"))
        self.assertEqual(run(paused, jobs=[job]), [PublishRun("j", 12)])

    def test_a_finished_job_wins_over_a_second_job_of_the_same_issue(self):
        jobs = [JobView("a", 12, "running"), JobView("b", 12, "finished"), JobView("c", 12, "finished")]
        self.assertEqual(run(issue(12), jobs=jobs), [PublishRun("b", 12)])

    def test_a_queued_or_running_job_shows_building_once(self):
        job = JobView("j", 12, "running")
        self.assertEqual(run(issue(12), jobs=[job]), [SetStatus(12, BUILDING, ())])
        building = issue(12, labels=("factory:fix", BUILDING))
        self.assertEqual(run(building, jobs=[job]), [])

    def test_jobs_of_closed_or_unlabelled_issues_are_closed_unless_running(self):
        jobs = [
            JobView("closed", 1, "queued"), JobView("gone", 2, "finished"), JobView("busy", 3, "running"),
            JobView("untrusted", 4, "queued"), JobView("live", 5, "queued"),
        ]
        issues = (issue(1, open=False), issue(3, open=False), issue(4, trigger="stranger"), issue(5))
        actions = run(*issues, jobs=jobs)
        closes = [CloseJob("closed", CLOSE_REASON), CloseJob("gone", CLOSE_REASON), CloseJob("untrusted", CLOSE_REASON)]
        self.assertEqual(actions[:3], closes)
        self.assertEqual([a for a in actions if isinstance(a, CloseJob)], closes)
        self.assertIn(SetStatus(5, BUILDING, ()), actions)


class SettlingTest(unittest.TestCase):
    """A job the dispatcher closed after publishing it, while GitHub's comment list may still lag."""

    CLOSED = JobView(JOB1, 12, "closed")

    def test_a_closed_job_whose_marker_is_not_visible_yet_means_no_actions(self):
        lagging = issue(12, comments=(marker_comment(3, "needs_input"), comment(4)))
        self.assertEqual(run(lagging, jobs=[self.CLOSED]), [])

    def test_once_its_marker_is_visible_the_table_applies_again(self):
        seen = issue(
            12, comments=(marker_comment(3, "needs_input"), comment(4), marker_comment(5, "needs_input", job_id=JOB1))
        )
        self.assertEqual(run(seen, jobs=[self.CLOSED]), HUMAN_12)

    def test_a_marker_of_another_job_does_not_end_the_settling(self):
        other = issue(12, comments=(marker_comment(3, "needs_input", job_id=JOB0), comment(4)))
        self.assertEqual(run(other, jobs=[self.CLOSED]), [])

    def test_a_marker_whose_job_is_not_a_string_counts_as_no_job_and_raises_nothing(self):
        for job in (["j1"], {"a": 1}, 5, None):
            with self.subTest(job=job):
                history = issue(12, comments=(odd_run_comment(3, "needs_input", job=job),))
                self.assertEqual(run(history), HUMAN_12)
                self.assertEqual(run(history, jobs=[self.CLOSED]), [])

    def test_a_fresh_issue_with_a_closed_job_does_not_start(self):
        self.assertEqual(run(issue(12), jobs=[self.CLOSED]), [])

    def test_a_settling_issue_blocks_every_start_for_this_poll(self):
        lagging = issue(12, comments=(marker_comment(3, "needs_input"),))
        self.assertEqual(run(lagging, issue(13), jobs=[self.CLOSED]), [SetStatus(13, QUEUED, ())])

    def test_once_its_marker_is_visible_a_closed_job_blocks_nothing(self):
        seen = issue(12, comments=(marker_comment(3, "usage_limit", job_id=JOB1, retry_at=PAST),))
        self.assertEqual(run(seen, issue(13), jobs=[self.CLOSED]),
                         [SetStatus(12, BUILDING, ()), StartJob(12, "demo"), SetStatus(13, QUEUED, ())])

    def test_a_closed_job_of_an_issue_that_is_not_handled_blocks_nothing(self):
        for other in (issue(12, open=False), issue(12, trigger="stranger"),
                      dataclasses.replace(issue(12, trigger=None), unreadable=True)):
            with self.subTest(other=other):
                self.assertEqual(run(other, issue(13), jobs=[self.CLOSED])[-2:],
                                 [SetStatus(13, BUILDING, ()), StartJob(13, "demo")])

    def test_a_closed_job_of_a_closed_or_unlabelled_issue_is_not_closed_again(self):
        self.assertEqual(run(issue(12, open=False), jobs=[self.CLOSED]), [])
        self.assertEqual(run(issue(12, trigger="stranger"), jobs=[self.CLOSED]), [])
        self.assertEqual(run(jobs=[self.CLOSED]), [])

    def test_a_live_job_is_still_handled_before_settling(self):
        jobs = [self.CLOSED, JobView("j2", 12, "finished")]
        self.assertEqual(run(issue(12), jobs=jobs), [PublishRun("j2", 12)])


class MarkerRowsTest(unittest.TestCase):
    def test_needs_input_waits_for_a_trusted_reply(self):
        self.assertEqual(run(with_marker(12, "needs_input")), HUMAN_12)
        self.assertEqual(run(with_marker(12, "needs_input", comment(4, author="stranger"))), HUMAN_12)
        self.assertEqual(run(with_marker(12, "needs_input", comment(4))), STARTS_12)

    def test_a_reply_before_the_marker_does_not_count(self):
        reply_first = issue(12, comments=(comment(2), marker_comment(3, "needs_input")))
        self.assertEqual(run(reply_first), HUMAN_12)

    def test_the_bots_own_comment_is_not_a_trusted_reply(self):
        later = Comment(4, BOT.login, BOT.user_id, "2026-01-01T10:00:00Z", "plain bot text")
        self.assertEqual(run(with_marker(12, "needs_input", later)), HUMAN_12)

    def test_failed_waits_for_factory_retry(self):
        for outcome in ("failed", "timeout", "crashed", "refused", "rejected"):
            with self.subTest(outcome=outcome):
                self.assertEqual(run(with_marker(12, outcome)), HUMAN_12)
                self.assertEqual(run(with_marker(12, outcome, comment(4, "thanks"))), HUMAN_12)
                self.assertEqual(run(with_marker(12, outcome, comment(4, "/factory retry"))), STARTS_12)

    def test_a_retry_before_the_marker_or_from_a_stranger_does_not_count(self):
        before = issue(12, comments=(comment(2, "/factory retry"), marker_comment(3, "failed")))
        self.assertEqual(run(before), HUMAN_12)
        stranger = with_marker(12, "failed", comment(4, "/factory retry", author="stranger"))
        self.assertEqual(run(stranger), HUMAN_12)

    def test_usage_limit_waits_for_its_time_and_blocks_other_issues(self):
        waiting = with_marker(12, "usage_limit", retry_at=FUTURE)
        self.assertEqual(run(waiting), QUEUED_12)
        self.assertEqual(run(waiting, issue(13)), [*QUEUED_12, SetStatus(13, QUEUED, ())])
        self.assertEqual(run(with_marker(12, "usage_limit", retry_at=PAST)), STARTS_12)
        self.assertEqual(run(with_marker(12, "usage_limit", retry_at=NOW.strftime("%Y-%m-%dT%H:%M:%SZ"))), STARTS_12)

    def test_an_unreadable_retry_time_counts_as_past(self):
        for retry_at in ("tomorrow", "2026-01-01 13:00:00", "2026-01-01T13:00:00+00:00", 5, None):
            with self.subTest(retry_at=retry_at):
                odd = issue(12, comments=(odd_run_comment(3, "usage_limit", retry_at=retry_at),))
                self.assertEqual(run(odd), STARTS_12)
        self.assertEqual(run(with_marker(12, "usage_limit")), STARTS_12)

    def test_a_usage_limit_of_an_untrusted_issue_blocks_nothing(self):
        waiting = issue(11, trigger="stranger", comments=(marker_comment(3, "usage_limit", retry_at=FUTURE),))
        self.assertEqual(run(waiting, issue(12)), STARTS_12)

    def test_a_past_usage_limit_does_not_block_other_issues(self):
        past = with_marker(11, "usage_limit", retry_at=PAST)
        self.assertEqual(run(past, issue(12)), [SetStatus(11, BUILDING, ()), StartJob(11, "demo"), SetStatus(12, QUEUED, ())])

    def test_done_with_an_open_pull_request_is_building_and_quiet(self):
        open_pull = pull(open=True)
        self.assertEqual(run(with_marker(12, "done", pr=open_pull)), [SetStatus(12, BUILDING, ())])
        building = issue(12, labels=("factory:fix", BUILDING), comments=(marker_comment(3, "done"),), pull=open_pull)
        self.assertEqual(run(building), [])

    def test_done_with_a_closed_pull_request_posts_the_notice_once(self):
        closed = with_marker(12, "done", pr=pull())
        self.assertEqual(run(closed), [PostNotice(12, "pr-closed"), SetStatus(12, NEEDS_HUMAN, ())])
        after_notice = issue(12, comments=(marker_comment(3, "done"), marker_comment(4, "failed")), pull=pull())
        self.assertEqual(run(after_notice), HUMAN_12)
        retried = issue(
            12, comments=(marker_comment(3, "done"), marker_comment(4, "failed"), comment(5, "/factory retry")),
            pull=pull(),
        )
        self.assertEqual(run(retried), STARTS_12)

    def test_done_without_a_pull_request_does_nothing(self):
        self.assertEqual(run(with_marker(12, "done")), [])

    def test_an_unknown_outcome_does_nothing(self):
        for outcome in ("mystery", "published", ["failed"]):
            with self.subTest(outcome=outcome):
                self.assertEqual(run(issue(12, comments=(odd_run_comment(3, outcome),))), [])
        self.assertEqual(run(issue(12, comments=(odd_marker_comment(3, {"job": "x"}),))), [])

    def test_a_marker_in_a_strangers_comment_changes_nothing(self):
        faked = dataclasses.replace(marker_comment(3, "failed"), author="stranger", author_id=9)
        self.assertEqual(run(issue(12, comments=(faked,))), STARTS_12)
        lookalike = dataclasses.replace(marker_comment(3, "failed"), author_id=1)
        self.assertEqual(run(issue(12, comments=(lookalike,))), STARTS_12)

    def test_only_the_last_marker_counts(self):
        two = issue(12, comments=(marker_comment(3, "failed"), marker_comment(4, "needs_input")))
        self.assertEqual(run(two), HUMAN_12)


class NoMarkerTest(unittest.TestCase):
    def test_a_merged_pull_request_means_done(self):
        self.assertEqual(run(issue(12, pull=pull(merged=True))), [SetStatus(12, DONE, ())])
        self.assertEqual(run(with_marker(12, "failed", pr=pull(merged=True))), [SetStatus(12, DONE, ())])

    def test_no_marker_with_an_open_pull_request_does_nothing(self):
        self.assertEqual(run(issue(12, pull=pull(open=True))), [])

    def test_no_marker_with_a_closed_unmerged_pull_request_is_like_no_marker_at_all(self):
        self.assertEqual(run(issue(12, pull=pull())), STARTS_12)
        stranger = issue(12, author="stranger", pull=pull())
        self.assertEqual(run(stranger), [PostNotice(12, "untrusted-author"), SetStatus(12, NEEDS_HUMAN, ())])

    def test_untrusted_author_without_trusted_comment_gets_the_notice(self):
        stranger = issue(12, author="stranger")
        self.assertEqual(run(stranger), [PostNotice(12, "untrusted-author"), SetStatus(12, NEEDS_HUMAN, ())])
        after = issue(12, author="stranger", comments=(marker_comment(3, "needs_input"),))
        self.assertEqual(run(after), HUMAN_12)

    def test_untrusted_author_with_a_trusted_comment_starts(self):
        self.assertEqual(run(issue(12, author="stranger", comments=(comment(2),))), STARTS_12)
        outsider = issue(12, author="stranger", comments=(comment(2, author="other"),))
        self.assertEqual(run(outsider), [PostNotice(12, "untrusted-author"), SetStatus(12, NEEDS_HUMAN, ())])

    def test_missing_app_gets_the_notice_and_a_reply_naming_it_starts(self):
        apps = ("alpha", "beta")
        self.assertEqual(run(issue(12), apps=apps), [PostNotice(12, "needs-app"), SetStatus(12, NEEDS_HUMAN, ())])
        asked = issue(12, comments=(marker_comment(3, "needs_input"),))
        self.assertEqual(run(asked, apps=apps), HUMAN_12)
        named = issue(12, comments=(marker_comment(3, "needs_input"), comment(4, "app: beta")))
        self.assertEqual(run(named, apps=apps), [SetStatus(12, BUILDING, ()), StartJob(12, "beta")])

    def test_a_missing_app_does_not_take_the_start_slot(self):
        actions = run(issue(12), issue(13), apps=("alpha", "beta"))
        self.assertEqual(
            actions,
            [PostNotice(12, "needs-app"), SetStatus(12, NEEDS_HUMAN, ()), PostNotice(13, "needs-app"),
             SetStatus(13, NEEDS_HUMAN, ())],
        )


class UnreadableTest(unittest.TestCase):
    """An open issue whose events, comments or pull request could not be read this poll."""

    @staticmethod
    def unreadable(number: int, **options) -> Issue:
        return dataclasses.replace(issue(number, trigger=None, **options), unreadable=True)

    def test_an_unreadable_issue_keeps_its_jobs_and_gets_no_actions(self):
        for state in ("queued", "running", "finished"):
            with self.subTest(state=state):
                actions = run(self.unreadable(12), jobs=[JobView("j", 12, state)])
                self.assertEqual(actions, [])

    def test_an_unreadable_issue_neither_starts_nor_holds_back_another(self):
        self.assertEqual(run(self.unreadable(12)), [])
        self.assertEqual(run(self.unreadable(12, labels=("factory:fix", NEEDS_HUMAN)), issue(13)),
                         [SetStatus(13, BUILDING, ()), StartJob(13, "demo")])


class ClosedIssueTest(unittest.TestCase):
    def test_closed_issues_get_done_or_lose_their_status(self):
        merged = issue(3, open=False, labels=("factory:fix", BUILDING), pull=pull(merged=True))
        unmerged = issue(2, open=False, labels=("factory:fix", BUILDING, QUEUED), pull=pull())
        self.assertEqual(
            run(merged, unmerged), [SetStatus(2, None, (BUILDING, QUEUED)), SetStatus(3, DONE, (BUILDING,))]
        )

    def test_closed_issues_come_before_open_ones(self):
        closed = issue(9, open=False, labels=("factory:fix", BUILDING))
        expected = [SetStatus(9, None, (BUILDING,)), SetStatus(1, BUILDING, ()), StartJob(1, "demo")]
        self.assertEqual(run(issue(1), closed), expected)

    def test_a_closed_issue_without_status_labels_is_left_alone(self):
        self.assertEqual(run(issue(9, open=False)), [])
        done = issue(9, open=False, labels=("factory:fix", DONE), pull=pull(merged=True))
        self.assertEqual(run(done), [])


class StatusTest(unittest.TestCase):
    def test_status_is_not_repeated_when_already_right(self):
        building = issue(12, labels=("factory:fix", BUILDING))
        self.assertEqual(run(building), [StartJob(12, "demo")])
        needs_human = issue(12, labels=("factory:fix", NEEDS_HUMAN), comments=(marker_comment(3, "failed"),))
        self.assertEqual(run(needs_human), [])

    def test_other_status_labels_are_removed_in_issue_order(self):
        crowded = issue(12, labels=("factory:fix", QUEUED, "other", NEEDS_HUMAN), comments=(marker_comment(3, "failed"),))
        self.assertEqual(run(crowded), [SetStatus(12, None, (QUEUED,))])

    def test_a_wanted_label_already_present_among_others_only_removes_the_rest(self):
        crowded = issue(12, labels=("factory:fix", QUEUED, BUILDING))
        self.assertEqual(run(crowded, halted=True), [SetStatus(12, None, (BUILDING,))])

    def test_a_missing_wanted_label_is_added_and_the_others_removed(self):
        crowded = issue(12, labels=("factory:fix", QUEUED, DONE))
        self.assertEqual(run(crowded), [SetStatus(12, BUILDING, (QUEUED, DONE)), StartJob(12, "demo")])


AFTER = "2026-01-01T10:30:00Z"  # later than the comments of these tests, which carry 10:00:00
BEFORE = "2026-01-01T09:00:00Z"
EARLY_JOB = "20260101T093000Z"  # the creation times a job id carries
LATE_JOB = "20260101T103000Z"


def checks_pull(state: str, *, draft: bool = False, reviews: tuple[Review, ...] = ()) -> PullRequest:
    """An open pull request whose required checks all read `state` ("passed", "failed" or "pending")."""
    checks = tuple(Check(name, state, index) for index, name in enumerate(CONFIG.dispatcher.required_checks))
    return PullRequest(5, True, False, "https://github.com/owner/repo/pull/5", draft, HEAD, "node", checks, True,
                       "", "", reviews)


def review(state: str, *, author: str = "Marfusios", at: str = AFTER, id: int = 1) -> Review:
    return Review(id, author, state, at, "Please change this.")


def stage_comment(id: int, stage: str, outcome: str = "done", **options) -> Comment:
    """A run of `stage` as the factory writes its comment; `round`, `job_at` and `retry_at` as `marker_comment`."""
    return marker_comment(id, outcome, stage=stage, **options)


def in_flight(pr: PullRequest, *comments: Comment) -> Issue:
    return issue(12, comments=comments, pull=pr)


def building_issue(pr: PullRequest, *comments: Comment) -> Issue:
    """The issue as the table leaves it while its pull request is in flight: status building already."""
    return issue(12, labels=("factory:fix", BUILDING), comments=comments, pull=pr)


def start(stage: str, round: int = 0) -> list:
    return [SetStatus(12, BUILDING, ()), StartJob(12, "demo", stage, round)]


class FixRowsTest(unittest.TestCase):
    def test_failed_checks_after_a_finished_run_start_the_next_fix_round(self):
        failed = checks_pull("failed")
        self.assertEqual(run(in_flight(failed, marker_comment(2, "done"))), start("fix", 1))
        for done in (1, 2):
            with self.subTest(done=done):
                self.assertEqual(run(in_flight(failed, stage_comment(3, "fix", round=done))), start("fix", done + 1))

    def test_failed_checks_after_the_last_round_post_the_notice(self):
        actions = run(in_flight(checks_pull("failed"), stage_comment(3, "fix", round=3)))
        self.assertEqual(actions, [PostNotice(12, "fix-rounds-exhausted"), SetStatus(12, NEEDS_HUMAN, ())])

    def test_a_fix_run_without_a_usable_round_fails_closed_to_the_notice(self):
        exhausted = [PostNotice(12, "fix-rounds-exhausted"), SetStatus(12, NEEDS_HUMAN, ())]
        self.assertEqual(run(in_flight(checks_pull("failed"), stage_comment(3, "fix"))), exhausted)  # no round written
        for odd in (True, 0, -1, 1001, "2", 2.0, [2]):
            with self.subTest(round=odd):
                marker = odd_run_comment(3, "done", stage="fix", round=odd)
                self.assertEqual(run(in_flight(checks_pull("failed"), marker)), exhausted)

    def test_once_the_notice_is_in_the_stream_nothing_more_happens(self):
        history = (stage_comment(3, "fix", round=3), notice_comment(4, "fix-rounds-exhausted"))
        self.assertEqual(run(in_flight(checks_pull("failed"), *history)), HUMAN_12)
        waiting = issue(12, labels=("factory:fix", NEEDS_HUMAN), comments=history, pull=checks_pull("failed"))
        self.assertEqual(run(waiting), [])

    def test_a_retry_after_the_notice_starts_fix_at_round_one(self):
        history = (stage_comment(3, "fix", round=3), notice_comment(4, "fix-rounds-exhausted"), comment(5, "/factory retry"))
        self.assertEqual(run(in_flight(checks_pull("failed"), *history)), start("fix", 1))

    def test_a_retry_after_three_failed_fix_runs_starts_round_one_and_the_next_round_is_two(self):
        failures = (stage_comment(3, "fix", round=1), stage_comment(4, "fix", round=2),
                    stage_comment(5, "fix", "failed", round=3))
        retried = in_flight(checks_pull("failed"), *failures, comment(6, "/factory retry"))
        self.assertEqual(run(retried), start("fix", 1))
        done = in_flight(checks_pull("failed"), *failures, comment(6, "/factory retry"), stage_comment(7, "fix", round=1))
        self.assertEqual(run(done), start("fix", 2))

    def test_after_a_revise_or_a_fix_issue_run_the_fix_rounds_start_at_one(self):
        for stage in ("revise", "fix_issue"):
            with self.subTest(stage=stage):
                history = (stage_comment(3, "fix", round=1), stage_comment(4, "fix", round=2), stage_comment(5, stage))
                self.assertEqual(run(in_flight(checks_pull("failed"), *history)), start("fix", 1))
        counted = (stage_comment(3, "fix", round=1), stage_comment(4, "revise"), stage_comment(5, "fix", round=1))
        self.assertEqual(run(in_flight(checks_pull("failed"), *counted)), start("fix", 2))

    def test_a_usage_limit_resumes_fix_with_its_own_round(self):
        resumed = stage_comment(3, "fix", "usage_limit", round=2, retry_at=PAST)
        self.assertEqual(run(in_flight(checks_pull("failed"), resumed)), start("fix", 2))
        unnumbered = stage_comment(3, "fix", "usage_limit", retry_at=PAST)  # no round written
        self.assertEqual(run(in_flight(checks_pull("failed"), unnumbered)), start("fix", 3))

    def test_pending_checks_do_nothing(self):
        self.assertEqual(run(in_flight(checks_pull("pending"), marker_comment(3, "done"))), [SetStatus(12, BUILDING, ())])
        self.assertEqual(run(building_issue(checks_pull("pending"), stage_comment(3, "fix", round=1))), [])

    def test_checks_of_an_older_head_are_pending_so_nothing_happens(self):
        stale = dataclasses.replace(checks_pull("failed"), head_sha="abc", checks=())
        self.assertEqual(run(building_issue(stale, stage_comment(3, "fix", round=1))), [])


class HandOffTest(unittest.TestCase):
    def test_passed_checks_on_a_draft_hand_the_pull_request_over(self):
        draft = checks_pull("passed", draft=True)
        self.assertEqual(run(building_issue(draft, marker_comment(3, "done"))), [HandOff(12)])
        self.assertEqual(run(building_issue(draft, stage_comment(3, "revise"))), [HandOff(12)])

    def test_passed_checks_after_a_run_on_a_ready_pull_request_hand_over_again(self):
        """After a revise round on a pull request a person already has, the person is asked to look again."""
        ready = checks_pull("passed")
        self.assertEqual(run(building_issue(ready, stage_comment(3, "revise"))), [HandOff(12)])
        self.assertEqual(run(building_issue(ready, stage_comment(3, "fix", round=1))), [HandOff(12)])

    def test_passed_checks_with_a_failing_verdict_hand_nothing_over(self):
        """The review check decides, so this pair is a contradiction: wait instead of handing over a failed review."""
        contradictory = dataclasses.replace(checks_pull("passed", draft=True), verdict="fail")
        self.assertEqual(run(building_issue(contradictory, marker_comment(3, "done"))), [])
        for verdict in ("pass", "unavailable", ""):
            with self.subTest(verdict=verdict):
                fine = dataclasses.replace(checks_pull("passed", draft=True), verdict=verdict)
                self.assertEqual(run(building_issue(fine, marker_comment(3, "done"))), [HandOff(12)])

    def test_a_job_in_flight_holds_the_hand_off_back(self):
        draft = in_flight(checks_pull("passed", draft=True), marker_comment(3, "done"))
        self.assertEqual(run(draft, jobs=[JobView("j", 12, "running")]), [SetStatus(12, BUILDING, ())])

    def test_a_review_submitted_during_a_fix_run_comes_before_the_hand_off(self):
        pr = checks_pull("passed", draft=True, reviews=(review("changes_requested"),))
        self.assertEqual(run(in_flight(pr, stage_comment(3, "fix", round=1))), start("revise"))


class RetryOfAFixRunTest(unittest.TestCase):
    """A fix run needs a failed check, so `/factory retry` after one that failed reads the head's checks first.

    The case from the first live epic: a flaky test failed the check, the fix run could not change the test, a
    person ran the check again and it passed, and the retry then started a run with nothing to fix.
    """

    FAILED = (stage_comment(3, "fix", "failed", round=1),)
    EXHAUSTED = (stage_comment(3, "fix", round=3), notice_comment(4, "fix-rounds-exhausted"))
    RETRY = comment(9, "/factory retry")

    def waiting(self, pr: PullRequest, *comments: Comment) -> Issue:
        """The issue as the failure left it: waiting for a person."""
        return issue(12, labels=("factory:fix", NEEDS_HUMAN), comments=comments, pull=pr)

    def test_checks_that_passed_since_hand_the_pull_request_over_and_start_no_run(self):
        for name, history in (("a failed run", self.FAILED), ("the notice", self.EXHAUSTED)):
            with self.subTest(name):
                retried = self.waiting(checks_pull("passed"), *history, self.RETRY)
                self.assertEqual(run(retried), [SetStatus(12, BUILDING, (NEEDS_HUMAN,)), HandOff(12)])

    def test_checks_still_running_are_waited_for(self):
        for name, history in (("a failed run", self.FAILED), ("the notice", self.EXHAUSTED)):
            with self.subTest(name):
                retried = self.waiting(checks_pull("pending"), *history, self.RETRY)
                self.assertEqual(run(retried), [SetStatus(12, BUILDING, (NEEDS_HUMAN,))])
                self.assertEqual(run(building_issue(checks_pull("pending"), *history, self.RETRY)), [])

    def test_checks_that_still_fail_start_fix_at_round_one(self):
        retried = self.waiting(checks_pull("failed"), *self.FAILED, self.RETRY)
        self.assertEqual(run(retried), [SetStatus(12, BUILDING, (NEEDS_HUMAN,)), StartJob(12, "demo", "fix", 1)])

    def test_a_failing_verdict_beside_passing_checks_hands_nothing_over_and_starts_nothing(self):
        contradictory = dataclasses.replace(checks_pull("passed"), verdict="fail")
        self.assertEqual(run(building_issue(contradictory, *self.FAILED, self.RETRY)), [])

    def test_a_head_already_handed_over_is_not_handed_over_again(self):
        history = (handoff_comment(2), *self.FAILED, self.RETRY)
        self.assertEqual(run(building_issue(checks_pull("passed"), *history)), [])

    def test_without_the_retry_passing_checks_change_nothing(self):
        self.assertEqual(run(in_flight(checks_pull("passed"), *self.FAILED)), HUMAN_12)
        self.assertEqual(run(in_flight(checks_pull("passed"), *self.FAILED, comment(9, "thanks"))), HUMAN_12)

    def test_a_review_or_a_revise_command_beside_the_retry_starts_revise_at_once(self):
        """A person's ask that starts a run comes before a retry that finds nothing to fix."""
        for state in ("passed", "pending"):
            with self.subTest(state=state):
                reviewed = checks_pull(state, reviews=(review("changes_requested"),))
                self.assertEqual(run(in_flight(reviewed, *self.FAILED, self.RETRY)), start("revise"))
                command = comment(10, "/factory revise rename it")
                self.assertEqual(run(in_flight(checks_pull(state), *self.FAILED, self.RETRY, command)), start("revise"))

    def test_pause_and_halt_hold_back_the_fix_run_and_not_the_hand_off_or_the_wait(self):
        """Pause and halt hold back new runs only, and a retry that finds nothing to fix asks for none."""
        history = (*self.FAILED, self.RETRY)
        cases = (
            ("paused", ("factory:fix", "factory:pause", NEEDS_HUMAN), False),
            ("halted", ("factory:fix", NEEDS_HUMAN), True),
        )
        for name, labels, halted in cases:
            with self.subTest(name):
                passed = issue(12, labels=labels, comments=history, pull=checks_pull("passed"))
                self.assertEqual(run(passed, halted=halted), [SetStatus(12, BUILDING, (NEEDS_HUMAN,)), HandOff(12)])
                pending = issue(12, labels=labels, comments=history, pull=checks_pull("pending"))
                self.assertEqual(run(pending, halted=halted), [SetStatus(12, BUILDING, (NEEDS_HUMAN,))])
                failed = issue(12, labels=labels, comments=history, pull=checks_pull("failed"))
                self.assertEqual(run(failed, halted=halted), [SetStatus(12, QUEUED, (NEEDS_HUMAN,))])

    def test_a_retry_that_finds_nothing_to_fix_leaves_the_start_slot_to_another_issue(self):
        history = (*self.FAILED, self.RETRY)
        other = [SetStatus(13, BUILDING, ()), StartJob(13, "demo")]
        for state, own in (("passed", [HandOff(12)]), ("pending", [])):
            with self.subTest(state=state):
                actions = run(building_issue(checks_pull(state), *history), issue(13))
                self.assertEqual(actions, [*own, *other])
        taken = run(building_issue(checks_pull("failed"), *history), issue(13))
        self.assertEqual(taken, [StartJob(12, "demo", "fix", 1), SetStatus(13, QUEUED, ())])

    def test_the_retry_stays_in_force_while_it_waits_so_a_later_failed_check_starts_the_fix_run(self):
        """Nothing is written while the retry waits, so the same comment is read against the head's checks later."""
        waited = building_issue(checks_pull("pending"), *self.FAILED, self.RETRY)
        self.assertEqual(run(waited), [])
        later = building_issue(checks_pull("failed"), *self.FAILED, self.RETRY)
        self.assertEqual(run(later), [StartJob(12, "demo", "fix", 1)])
        moved = dataclasses.replace(checks_pull("failed"), head_sha="f" * 40)
        self.assertEqual(run(building_issue(moved, *self.FAILED, self.RETRY)), [StartJob(12, "demo", "fix", 1)])

    def test_a_cancelled_check_is_waited_for_like_a_running_one(self):
        cancelled = dataclasses.replace(
            checks_pull("passed"), checks=tuple(Check(name, "other", index) for index, name in
                                                enumerate(CONFIG.dispatcher.required_checks)))
        self.assertEqual(run(building_issue(cancelled, *self.FAILED, self.RETRY)), [])

    def test_a_retry_of_a_revise_run_starts_it_whatever_the_checks_say(self):
        """A revise run answers a person, not the checks."""
        for state in ("passed", "pending", "failed"):
            with self.subTest(state=state):
                retried = in_flight(checks_pull(state), stage_comment(3, "revise", "failed"), self.RETRY)
                self.assertEqual(run(retried), start("revise"))

    def test_a_reply_to_a_fix_runs_question_starts_fix_whatever_the_checks_say(self):
        """The reply is an answer the run asked for, so the run is given it."""
        for state in ("passed", "pending", "failed"):
            with self.subTest(state=state):
                asked = in_flight(checks_pull(state), stage_comment(3, "fix", "needs_input", round=1), comment(9, "yes"))
                self.assertEqual(run(asked), start("fix", 1))


class AfterTheHandOffTest(unittest.TestCase):
    """The hand-off marker is the last marker: a person has the pull request, and only a person's asks start runs."""

    def test_a_trusted_review_starts_revise(self):
        pr = checks_pull("passed", reviews=(review("changes_requested"),))
        self.assertEqual(run(in_flight(pr, handoff_comment(3))), start("revise"))

    def test_the_revise_command_starts_revise(self):
        pr = checks_pull("passed")
        self.assertEqual(run(in_flight(pr, handoff_comment(3), comment(4, "/factory revise rename it"))),
                         start("revise"))

    def test_failing_checks_start_nothing(self):
        self.assertEqual(run(building_issue(checks_pull("failed"), handoff_comment(3))), [])

    def test_passing_checks_on_a_draft_again_hand_over_nothing(self):
        self.assertEqual(run(building_issue(checks_pull("passed", draft=True), handoff_comment(3))), [])

    def test_a_marker_of_a_kind_the_code_does_not_know_is_read_like_the_hand_off(self):
        pr = checks_pull("failed", reviews=(review("commented"),))
        future = odd_marker_comment(3, {"kind": "future"})
        self.assertEqual(run(in_flight(pr, future)), start("revise"))
        self.assertEqual(run(in_flight(checks_pull("failed"), future)), [])


class NeedsAppTest(unittest.TestCase):
    """A start held back for the app is decided again with its own stage once the app is named."""

    def test_a_fix_that_cannot_choose_an_app_asks_once_and_then_starts_as_a_fix(self):
        failed = checks_pull("failed")
        done = stage_comment(3, "fix", round=1)
        asked = run(in_flight(failed, done), apps=("alpha", "beta"))
        self.assertEqual(asked, [PostNotice(12, "needs-app"), SetStatus(12, NEEDS_HUMAN, ())])
        notice = notice_comment(4, "needs-app")
        waiting = run(in_flight(failed, done, notice), apps=("alpha", "beta"))
        self.assertEqual(waiting, HUMAN_12)
        answered = in_flight(failed, done, notice, comment(5, "app: demo"))
        self.assertEqual(run(answered, apps=("alpha", "demo")), start("fix", 2))

    def test_a_notice_with_no_run_before_it_keeps_todays_rows(self):
        notice = notice_comment(3, "needs-app")
        self.assertEqual(run(in_flight(checks_pull("failed"), notice, comment(4, "app: demo"))), STARTS_12)


class ReviseRowsTest(unittest.TestCase):
    def test_a_trusted_review_that_changes_or_comments_starts_revise_even_when_checks_failed(self):
        for state in ("changes_requested", "commented"):
            with self.subTest(state=state):
                pr = checks_pull("failed", reviews=(review(state),))
                self.assertEqual(run(in_flight(pr, stage_comment(3, "fix", round=1))), start("revise"))

    def test_a_review_that_does_not_count_starts_nothing(self):
        cases = {
            "untrusted": review("changes_requested", author="stranger"),
            "approval": review("approved"),
            "dismissed": review("dismissed"),
            "an unparseable time": review("changes_requested", at="2026-01-01 10:45:00"),
            "an empty time": review("changes_requested", at=""),
            "the time of a run that answered it": review("changes_requested", at="2026-01-01T10:15:00Z"),
            "the same second as the revise job": review("changes_requested", at="2026-01-01T10:30:00Z"),
        }
        for name, one in cases.items():
            with self.subTest(name):
                pr = checks_pull("pending", reviews=(one,))
                answered = stage_comment(3, "revise", job_at=LATE_JOB)
                self.assertEqual(run(building_issue(pr, answered)), [])

    def test_a_review_submitted_during_a_revise_run_starts_another_revise(self):
        pr = checks_pull("pending", reviews=(review("changes_requested", at="2026-01-01T10:45:00Z"),))
        self.assertEqual(run(in_flight(pr, stage_comment(3, "revise", job_at=LATE_JOB))), start("revise"))

    def test_the_review_that_started_a_revise_run_does_not_count_again_whatever_the_outcome(self):
        pr = checks_pull("failed", reviews=(review("changes_requested", at="2026-01-01T10:15:00Z"),))
        for outcome in ("done", "failed", "needs_input", "timeout"):
            with self.subTest(outcome=outcome):
                actions = run(in_flight(pr, stage_comment(3, "revise", outcome, job_at=LATE_JOB)))
                self.assertNotIn(StartJob(12, "demo", "revise", 0), actions)
        failed = run(in_flight(pr, stage_comment(3, "revise", "failed", job_at=LATE_JOB)))
        self.assertEqual(failed, HUMAN_12)

    def test_a_revise_marker_whose_job_id_does_not_parse_is_skipped(self):
        pr = checks_pull("pending", reviews=(review("changes_requested", at=BEFORE),))
        for job in ("nonsense", 5, None, ["x"], "20261301T093000Z-revise-12-0a1b2c3d", "20260101T093000Z-revise-12"):
            with self.subTest(job=job):
                marker = odd_run_comment(3, "done", stage="revise", job=job)
                self.assertEqual(run(in_flight(pr, marker)), start("revise"))

    def test_an_older_revise_job_is_ignored_for_a_newer_one(self):
        pr = checks_pull("pending", reviews=(review("changes_requested", at="2026-01-01T10:00:00Z"),))
        history = (stage_comment(3, "revise", job_at=EARLY_JOB), stage_comment(4, "revise", job_at=LATE_JOB))
        self.assertEqual(run(building_issue(pr, *history)), [])

    def test_a_review_arrived_while_usage_limited_wins_over_resuming_the_fix(self):
        pr = checks_pull("failed", reviews=(review("changes_requested"),))
        limited = stage_comment(3, "fix", "usage_limit", round=1, retry_at=PAST)
        self.assertEqual(run(in_flight(pr, limited)), start("revise"))
        waiting = stage_comment(3, "fix", "usage_limit", round=1, retry_at=FUTURE)
        self.assertEqual(run(in_flight(pr, waiting)), QUEUED_12)

    def test_a_review_starts_revise_after_a_fix_run_that_needs_input_too(self):
        pr = checks_pull("failed", reviews=(review("commented"),))
        self.assertEqual(run(in_flight(pr, stage_comment(3, "fix", "needs_input"))), start("revise"))

    def test_the_revise_command_starts_revise(self):
        pr = checks_pull("pending")
        self.assertEqual(run(in_flight(pr, stage_comment(3, "fix", round=1), comment(4, "/factory revise tidy"))),
                         start("revise"))
        self.assertEqual(run(in_flight(pr, stage_comment(3, "fix", round=1), comment(4, "/Factory Revise"))),
                         start("revise"))

    def test_a_command_written_during_a_fix_run_is_not_lost(self):
        pr = checks_pull("pending")
        early = Comment(2, "Marfusios", 1, BEFORE, "/factory revise rename it")
        self.assertEqual(run(in_flight(pr, early, stage_comment(3, "fix", round=1))), start("revise"))

    def test_the_revise_command_must_be_trusted_new_and_exact(self):
        pr = checks_pull("pending")
        fix = stage_comment(3, "fix", round=1)
        later_comments = {
            "stranger": comment(4, "/factory revise now", author="stranger"),
            "not the first line": comment(4, "hello\n/factory revise"),
            "another command": comment(4, "/factory revised"),
            "the bot": Comment(4, BOT.login, BOT.user_id, "2026-01-01T10:00:00Z", "/factory revise"),
        }
        for name, later in later_comments.items():
            with self.subTest(name):
                self.assertEqual(run(building_issue(pr, fix, later)), [])
        answered = stage_comment(5, "revise", job_at=LATE_JOB)
        older = Comment(2, "Marfusios", 1, BEFORE, "/factory revise")
        same_second = Comment(4, "Marfusios", 1, "2026-01-01T10:30:00Z", "/factory revise")
        unparseable = Comment(4, "Marfusios", 1, "yesterday", "/factory revise")
        for name, one in {"older": older, "same second": same_second, "unparseable": unparseable}.items():
            with self.subTest(name):
                self.assertEqual(run(building_issue(pr, one, answered)), [])
        unparseable_alone = building_issue(pr, unparseable, fix)
        self.assertEqual(run(unparseable_alone), [])

    def test_needs_input_from_a_revise_run_restarts_revise_on_a_trusted_reply(self):
        pr = checks_pull("failed")
        asked = stage_comment(3, "revise", "needs_input")
        self.assertEqual(run(in_flight(pr, asked)), HUMAN_12)
        self.assertEqual(run(in_flight(pr, asked, comment(4, "hi", author="stranger"))), HUMAN_12)
        self.assertEqual(run(in_flight(pr, asked, comment(4, "use the first option"))), start("revise"))

    def test_needs_input_from_a_fix_run_restarts_fix_at_round_one(self):
        asked = stage_comment(3, "fix", "needs_input", round=2)
        self.assertEqual(run(in_flight(checks_pull("failed"), asked, comment(4, "go on"))), start("fix", 1))

    def test_a_failure_from_fix_or_revise_restarts_that_stage_on_retry(self):
        pr = checks_pull("failed")
        for stage, expected in (("fix", start("fix", 1)), ("revise", start("revise"))):
            for outcome in ("failed", "timeout", "crashed"):
                with self.subTest(stage=stage, outcome=outcome):
                    failure = stage_comment(3, stage, outcome, round=2)
                    self.assertEqual(run(in_flight(pr, failure)), HUMAN_12)
                    self.assertEqual(run(in_flight(pr, failure, comment(4, "thanks"))), HUMAN_12)
                    self.assertEqual(run(in_flight(pr, failure, comment(4, "/factory retry"))), expected)

    def test_a_usage_limit_from_revise_restarts_revise_when_its_time_has_come(self):
        pr = checks_pull("failed")
        self.assertEqual(run(in_flight(pr, stage_comment(3, "revise", "usage_limit", retry_at=FUTURE))), QUEUED_12)
        self.assertEqual(run(in_flight(pr, stage_comment(3, "revise", "usage_limit", retry_at=PAST))), start("revise"))


class FixIssueRunsTest(unittest.TestCase):
    """A run of another stage that did not finish keeps today's rows even when its issue has an open pull request."""

    def test_a_failed_fix_issue_run_waits_for_retry_and_a_review_starts_nothing(self):
        pr = checks_pull("failed", reviews=(review("changes_requested"),))
        failed = marker_comment(3, "failed")
        self.assertEqual(run(in_flight(pr, failed)), HUMAN_12)
        self.assertEqual(run(in_flight(pr, failed, comment(4, "/factory retry"))), STARTS_12)

    def test_a_fix_issue_run_that_needs_input_waits_for_a_reply_and_a_review_starts_nothing(self):
        pr = checks_pull("failed", reviews=(review("changes_requested"),))
        asked = marker_comment(3, "needs_input")
        self.assertEqual(run(in_flight(pr, asked)), HUMAN_12)
        self.assertEqual(run(in_flight(pr, asked, comment(4, "go on"))), STARTS_12)


class PullRequestStartRulesTest(unittest.TestCase):
    """A start from the pull request's rows goes through the rules of any other start."""

    def failing(self) -> Issue:
        return in_flight(checks_pull("failed"), stage_comment(3, "fix", round=1))

    def test_pause_queues_instead_of_starting(self):
        paused = issue(12, labels=("factory:fix", "factory:pause"), comments=(stage_comment(3, "fix", round=1),),
                       pull=checks_pull("failed"))
        self.assertEqual(run(paused), QUEUED_12)

    def test_halt_queues_instead_of_starting(self):
        self.assertEqual(run(self.failing(), halted=True), QUEUED_12)

    def test_a_live_job_of_another_issue_queues_it(self):
        actions = run(self.failing(), issue(13), jobs=[JobView("j", 13, "running")])
        self.assertEqual(actions, [*QUEUED_12, SetStatus(13, BUILDING, ())])

    def test_a_usage_limit_ahead_elsewhere_queues_it(self):
        waiting = with_marker(13, "usage_limit", retry_at=FUTURE)
        self.assertEqual(run(self.failing(), waiting)[:1], QUEUED_12)

    def test_an_app_must_be_chosen(self):
        actions = run(self.failing(), apps=("alpha", "beta"))
        self.assertEqual(actions, [PostNotice(12, "needs-app"), SetStatus(12, NEEDS_HUMAN, ())])

    def test_a_job_and_a_settling_job_come_first(self):
        self.assertEqual(run(self.failing(), jobs=[JobView("j", 12, "finished")]), [PublishRun("j", 12)])
        self.assertEqual(run(self.failing(), jobs=[JobView("j", 12, "closed")]), [])

    def test_a_pull_request_that_is_not_open_gets_none_of_the_rows(self):
        closed = dataclasses.replace(checks_pull("failed"), open=False)
        self.assertEqual(run(in_flight(closed, stage_comment(3, "fix", round=1))),
                         [PostNotice(12, "pr-closed"), SetStatus(12, NEEDS_HUMAN, ())])


class AnswersTest(unittest.TestCase):
    """What a revise run is given: the reviews and the instruction nobody has answered with a finished run."""

    def reviews(self, pull_request: PullRequest | None, *comments: Comment) -> tuple[Review, ...]:
        return reviews_to_answer(issue(12, comments=comments, pull=pull_request), CONFIG, BOT)

    def test_none_one_or_two_reviews_oldest_first(self):
        older = review("commented", at="2026-01-01T10:10:00Z", id=1)
        newer = review("changes_requested", at="2026-01-01T10:20:00Z", id=2)
        self.assertEqual(self.reviews(checks_pull("failed")), ())
        self.assertEqual(self.reviews(checks_pull("failed", reviews=(older,))), (older,))
        self.assertEqual(self.reviews(checks_pull("failed", reviews=(newer, older))), (older, newer))

    def test_a_done_revise_run_answers_the_older_reviews(self):
        older = review("commented", at="2026-01-01T10:10:00Z", id=1)
        newer = review("changes_requested", at="2026-01-01T10:40:00Z", id=2)
        pr = checks_pull("failed", reviews=(older, newer))
        self.assertEqual(self.reviews(pr, stage_comment(3, "revise", job_at=LATE_JOB)), (newer,))

    def test_a_failed_revise_run_leaves_its_reviews_for_the_retry(self):
        older = review("commented", at="2026-01-01T10:10:00Z", id=1)
        pr = checks_pull("failed", reviews=(older,))
        self.assertEqual(self.reviews(pr, stage_comment(3, "revise", "failed", job_at=LATE_JOB)), (older,))
        done_then_failed = (stage_comment(3, "revise", job_at=EARLY_JOB), stage_comment(4, "revise", "failed", job_at=LATE_JOB))
        self.assertEqual(self.reviews(pr, *done_then_failed), (older,))

    def test_reviews_that_do_not_ask_or_are_not_trusted_are_left_out(self):
        left_out = (review("approved"), review("changes_requested", author="stranger"), review("dismissed"),
                    review("commented", at="not a time"))
        self.assertEqual(self.reviews(checks_pull("failed", reviews=left_out)), ())

    def test_no_open_pull_request_means_no_reviews(self):
        closed = dataclasses.replace(checks_pull("failed", reviews=(review("commented"),)), open=False)
        self.assertEqual(self.reviews(closed), ())
        self.assertEqual(self.reviews(None), ())

    def instruction(self, *comments: Comment) -> str:
        return revise_instruction(issue(12, comments=comments, pull=checks_pull("failed")), CONFIG, BOT)

    def test_the_instruction_is_the_newest_trusted_command_after_the_last_done_revise_run(self):
        self.assertEqual(self.instruction(), "")
        self.assertEqual(self.instruction(comment(2, "/factory revise rename it")), "rename it")
        self.assertEqual(self.instruction(comment(2, "/factory revise first"), comment(3, "/factory revise second")),
                         "second")
        self.assertEqual(self.instruction(comment(2, "/factory revise first"), comment(3, "/factory revise")), "")

    def test_the_instruction_ignores_strangers_the_bot_and_answered_commands(self):
        self.assertEqual(self.instruction(comment(2, "/factory revise no", author="stranger")), "")
        bot_said = Comment(2, BOT.login, BOT.user_id, "2026-01-01T10:00:00Z", "/factory revise no")
        self.assertEqual(self.instruction(bot_said), "")
        self.assertEqual(self.instruction(comment(2, "/factory revise old"), stage_comment(3, "revise", job_at=LATE_JOB)), "")
        failed = stage_comment(3, "revise", "failed", job_at=LATE_JOB)
        self.assertEqual(self.instruction(comment(2, "/factory revise old"), failed), "old")


class MarkerShapeTest(unittest.TestCase):
    """A run marker is the one with `"kind": "run"`; any other shape is an unknown kind."""

    def test_the_same_stream_reads_differently_without_the_kind(self):
        failed = checks_pull("failed")
        real = stage_comment(3, "fix", round=1)
        kindless = odd_marker_comment(3, {"job": f"{JOB_AT}-fix-12-0a1b2c3d", "stage": "fix", "outcome": "done", "round": 1})
        self.assertEqual(run(building_issue(failed, real)), [StartJob(12, "demo", "fix", 2)])
        self.assertEqual(run(building_issue(failed, kindless)), [])

    def test_a_kindless_marker_is_not_a_failed_run_that_waits_for_a_retry(self):
        kindless = odd_marker_comment(3, {"stage": "fix", "outcome": "failed", "round": 1})
        retried = in_flight(checks_pull("failed"), kindless, comment(4, "/factory retry"))
        self.assertEqual(run(retried), STARTS_12)  # today's row for a failure, not the table's `fix` restart

    def test_a_failed_fix_issue_run_keeps_todays_rows_with_an_open_pull_request(self):
        self.assertEqual(run(in_flight(checks_pull("failed"), marker_comment(3, "failed"))), HUMAN_12)


class OrderOfTheRowsTest(unittest.TestCase):
    def test_the_answer_to_a_question_wins_over_a_review(self):
        pr = checks_pull("failed", reviews=(review("changes_requested"),))
        asked = stage_comment(3, "fix", "needs_input", round=2)
        self.assertEqual(run(in_flight(pr, asked, comment(4, "go on"))), start("fix", 1))

    def test_a_retry_and_a_new_review_start_one_revise(self):
        pr = checks_pull("failed", reviews=(review("changes_requested"),))
        failed = stage_comment(3, "revise", "failed", job_at=EARLY_JOB)
        self.assertEqual(run(in_flight(pr, failed, comment(4, "/factory retry"))), start("revise"))
        self.assertEqual(run(in_flight(pr, failed)), start("revise"))

    def test_a_notice_of_another_kind_keeps_todays_rows_even_with_a_review(self):
        pr = checks_pull("failed", reviews=(review("changes_requested"),))
        self.assertEqual(run(in_flight(pr, notice_comment(3, "pr-closed"))), HUMAN_12)
        self.assertEqual(run(in_flight(pr, notice_comment(3, "untrusted-author"))), HUMAN_12)


class NeedsAppBehindTwoNoticesTest(unittest.TestCase):
    def test_an_invalid_app_asks_again_and_a_valid_one_is_found_behind_both_notices(self):
        apps = ("alpha", "beta")
        failed = checks_pull("failed")
        done = stage_comment(3, "fix", round=1)
        first, wrong = notice_comment(4, "needs-app"), comment(5, "app: gamma")
        second = notice_comment(6, "needs-app")
        self.assertEqual(run(in_flight(failed, done, first, wrong), apps=apps),
                         [PostNotice(12, "needs-app"), SetStatus(12, NEEDS_HUMAN, ())])
        self.assertEqual(run(in_flight(failed, done, first, wrong, second), apps=apps), HUMAN_12)
        right = comment(7, "app: beta")
        self.assertEqual(run(in_flight(failed, done, first, wrong, second, right), apps=apps),
                         [SetStatus(12, BUILDING, ()), StartJob(12, "beta", "fix", 2)])


class NeedsAppThenNothingToDoTest(unittest.TestCase):
    """The marker behind a `needs-app` notice decides even when the table then has nothing to do."""

    def test_a_reply_after_the_checks_went_pending_starts_nothing(self):
        apps = ("alpha", "beta")
        done, notice, reply = stage_comment(3, "fix", round=1), notice_comment(4, "needs-app"), comment(5, "app: beta")
        waiting = issue(12, labels=("factory:fix", NEEDS_HUMAN), comments=(done, notice, reply),
                        pull=checks_pull("pending"))
        self.assertEqual(run(waiting, apps=apps), [SetStatus(12, BUILDING, (NEEDS_HUMAN,))])

    def test_a_reply_beside_a_failing_verdict_starts_nothing(self):
        contradictory = dataclasses.replace(checks_pull("passed"), verdict="fail")
        done, notice, reply = marker_comment(3, "done"), notice_comment(4, "needs-app"), comment(5, "app: beta")
        self.assertEqual(run(building_issue(contradictory, done, notice, reply), apps=("alpha", "beta")), [])

    def test_with_nothing_but_the_notice_a_reply_starts_the_first_run(self):
        only = in_flight(checks_pull("pending"), notice_comment(4, "needs-app"), comment(5, "app: beta"))
        self.assertEqual(run(only, apps=("alpha", "beta")), [SetStatus(12, BUILDING, ()), StartJob(12, "beta")])


class HandedOverHeadTest(unittest.TestCase):
    """A head is handed over once: a run that ends without moving it changes nothing for the person."""

    def test_a_run_that_did_not_move_a_handed_over_head_hands_nothing_over(self):
        replied_only = building_issue(checks_pull("passed"), marker_comment(3, "done"), handoff_comment(4),
                                      stage_comment(5, "revise", job_at=LATE_JOB))
        self.assertEqual(run(replied_only), [])

    def test_a_run_that_moved_the_head_is_handed_over_again(self):
        older = "f" * 40
        moved = building_issue(checks_pull("passed"), marker_comment(3, "done"), handoff_comment(4, older),
                               stage_comment(5, "revise", job_at=LATE_JOB))
        self.assertEqual(run(moved), [HandOff(12)])

    def test_a_hand_off_marker_from_someone_else_does_not_count(self):
        forged = Comment(4, "stranger", 7, "2026-01-01T10:00:00Z", compose.handoff_comment(HEAD, "pass"))
        self.assertEqual(run(building_issue(checks_pull("passed"), marker_comment(3, "done"), forged)), [HandOff(12)])


class ClosedAfterTheHandOffTest(unittest.TestCase):
    def test_a_pull_request_closed_after_the_hand_off_gets_the_notice_once(self):
        closed = dataclasses.replace(checks_pull("passed"), open=False)
        self.assertEqual(run(in_flight(closed, handoff_comment(3))),
                         [PostNotice(12, "pr-closed"), SetStatus(12, NEEDS_HUMAN, ())])
        after = in_flight(closed, handoff_comment(3), notice_comment(4, "pr-closed"))
        self.assertEqual(run(after), HUMAN_12)

    def test_with_the_pull_request_open_the_status_is_building(self):
        self.assertEqual(run(in_flight(checks_pull("passed"), handoff_comment(3))), [SetStatus(12, BUILDING, ())])


class PullRequestDescribeTest(unittest.TestCase):
    def test_start_job_names_the_stage_and_a_round_above_zero(self):
        self.assertEqual(StartJob(12, "demo", "fix", 2).describe(), "issue #12: start a fix run (round 2) for app demo")
        self.assertEqual(StartJob(12, "demo", "revise").describe(), "issue #12: start a revise run for app demo")

    def test_hand_off_describes_itself(self):
        self.assertEqual(HandOff(12).describe(), "issue #12: hand the pull request over for review")


class DescribeTest(unittest.TestCase):
    def test_decide_is_deterministic(self):
        issues = (issue(13), issue(12, comments=(marker_comment(3, "failed"),)), issue(14, open=False, labels=("factory:fix", BUILDING)))
        self.assertEqual(run(*issues), run(*issues))

    def test_describe_is_one_plain_line_without_issue_text(self):
        actions = [
            SetStatus(12, BUILDING, (QUEUED,)), SetStatus(12, None, (QUEUED,)), StartJob(12, "demo"),
            PublishRun("j", 12), PostNotice(12, "needs-app"), CloseJob("j", CLOSE_REASON),
        ]
        for action in actions:
            self.assertNotIn("\n", action.describe())
        self.assertEqual(StartJob(12, "demo").describe(), "issue #12: start a fix_issue run for app demo")
        self.assertIn("status:building", SetStatus(12, BUILDING, (QUEUED,)).describe())
        self.assertIn("#12", PostNotice(12, "needs-app").describe())
        self.assertIn("needs-app", PostNotice(12, "needs-app").describe())


# An epic in its design and plan phases ----------------------------------------------------------------------------

MERGED_AT = "2026-01-01T10:30:00Z"  # when the design pull request merged: the plan phase's view starts after it
LATER = "2026-01-01T11:00:00Z"  # a comment of a phase's own view
APP_FORM = "### App\n\ndemo\n"
NEW_APP_FORM = "### App\n\nbrand-new\n"


def merged(number: int = 5, merged_at: str = MERGED_AT) -> PullRequest:
    return PullRequest(number, False, True, f"https://github.com/owner/repo/pull/{number}", merged_at=merged_at)


def plan_checks_pull(state: str) -> PullRequest:
    return dataclasses.replace(checks_pull(state), number=6)


def current_pull(design: PullRequest | None, plan: PullRequest | None) -> PullRequest | None:
    """The epic's current pull request as the snapshot gives it."""
    if design is None or not design.merged:
        return design
    return None if plan is not None and plan.merged else plan


def epic_issue(
    number: int = 12, *, design: PullRequest | None = None, plan: PullRequest | None = None, body: str = APP_FORM,
    author: str = "Marfusios", trigger: str | None = "Marfusios", open: bool = True,
    labels: tuple[str, ...] = ("factory:epic",), comments: tuple[Comment, ...] = (),
) -> Issue:
    return dataclasses.replace(
        issue(number, author=author, open=open, labels=labels, trigger=trigger, comments=comments,
              pull=current_pull(design, plan)),
        body=body, kind="epic", epic=EpicState(design, plan),
    )


def in_view(*comments: Comment) -> tuple[Comment, ...]:
    """The comments as written in the plan phase's view: after the design's merge."""
    return tuple(dataclasses.replace(c, created_at=LATER) for c in comments)


class EpicRows:
    """The rows of "An epic in the design and plan phases", read in each phase's own view.

    A subclass sets the phase: its first stage, its working status and how its epic and its open pull request look.
    """

    stage: str
    status: str

    def epic(self, *comments: Comment, pull: PullRequest | None = None, **options) -> Issue:
        raise NotImplementedError

    def open_pull(self, state: str = "pending") -> PullRequest:
        raise NotImplementedError

    def starts(self, stage: str | None = None, round: int = 0) -> list:
        return [SetStatus(12, self.status, ()), StartJob(12, "demo", stage or self.stage, round)]

    def own(self, id: int, outcome: str = "done", **options) -> Comment:
        return stage_comment(id, self.stage, outcome, **options)

    def working(self, *comments: Comment, pull: PullRequest | None = None) -> Issue:
        """The epic as the rows leave it while its pull request is in flight: the working status already shown."""
        return self.epic(*comments, pull=pull, labels=("factory:epic", self.status))

    def test_a_fresh_trusted_epic_starts_the_phases_first_stage(self):
        self.assertEqual(run(self.epic()), self.starts())

    def test_a_label_from_an_untrusted_actor_does_nothing(self):
        self.assertEqual(run(self.epic(trigger="stranger")), [])
        self.assertEqual(run(self.epic(trigger=None)), [])

    def test_an_untrusted_author_gets_the_notice_and_a_trusted_restatement_starts(self):
        stranger = self.epic(author="stranger")
        self.assertEqual(run(stranger), [PostNotice(12, "untrusted-author"), SetStatus(12, NEEDS_HUMAN, ())])
        self.assertEqual(run(self.epic(comment(2, "app: demo"), author="stranger")), self.starts())
        outsider = self.epic(comment(2, "app: demo", author="other"), author="stranger")
        self.assertEqual(run(outsider), [PostNotice(12, "untrusted-author"), SetStatus(12, NEEDS_HUMAN, ())])

    def test_no_marker_and_an_open_pull_request_does_nothing(self):
        self.assertEqual(run(self.epic(pull=self.open_pull())), [])

    def test_a_finished_job_is_published_even_when_halted_or_paused(self):
        job = JobView("j", 12, "finished")
        self.assertEqual(run(self.epic(), jobs=[job], halted=True), [PublishRun("j", 12)])
        paused = self.epic(labels=("factory:epic", "factory:pause"))
        self.assertEqual(run(paused, jobs=[job]), [PublishRun("j", 12)])

    def test_a_queued_or_running_job_shows_the_phases_working_status_once(self):
        job = JobView("j", 12, "running")
        self.assertEqual(run(self.epic(), jobs=[job]), [SetStatus(12, self.status, ())])
        self.assertEqual(run(self.working(), jobs=[job]), [])

    def test_a_closed_job_whose_marker_is_not_visible_yet_means_no_actions(self):
        closed = JobView(JOB1, 12, "closed")
        self.assertEqual(run(self.epic(), jobs=[closed]), [])
        self.assertEqual(run(self.epic(), issue(13), jobs=[closed]), [SetStatus(13, QUEUED, ())])
        seen = self.epic(self.own(3, "needs_input", job_id=JOB1))
        self.assertEqual(run(seen, jobs=[closed]), HUMAN_12)

    def test_done_with_an_open_pull_request_keeps_the_working_status(self):
        pr = self.open_pull()
        self.assertEqual(run(self.epic(self.own(3), pull=pr)), [SetStatus(12, self.status, ())])
        self.assertEqual(run(self.working(self.own(3), pull=pr)), [])

    def test_a_failed_check_starts_fix_at_round_one_and_then_the_next_round(self):
        failed = self.open_pull("failed")
        self.assertEqual(run(self.epic(self.own(3), pull=failed)), self.starts("fix", 1))
        self.assertEqual(run(self.epic(stage_comment(3, "fix", round=2), pull=failed)), self.starts("fix", 3))

    def test_the_last_fix_round_ends_in_the_notice(self):
        actions = run(self.epic(stage_comment(3, "fix", round=3), pull=self.open_pull("failed")))
        self.assertEqual(actions, [PostNotice(12, "fix-rounds-exhausted"), SetStatus(12, NEEDS_HUMAN, ())])
        history = (stage_comment(3, "fix", round=3), notice_comment(4, "fix-rounds-exhausted"), comment(5, "/factory retry"))
        self.assertEqual(run(self.epic(*history, pull=self.open_pull("failed"))), self.starts("fix", 1))

    def test_a_retry_of_a_failed_fix_run_reads_the_checks_first(self):
        history = (stage_comment(3, "fix", "failed", round=1), comment(4, "/factory retry"))
        waiting = ("factory:epic", NEEDS_HUMAN)
        passed = self.epic(*history, pull=self.open_pull("passed"), labels=waiting)
        self.assertEqual(run(passed), [SetStatus(12, self.status, (NEEDS_HUMAN,)), HandOff(12)])
        pending = self.epic(*history, pull=self.open_pull("pending"), labels=waiting)
        self.assertEqual(run(pending), [SetStatus(12, self.status, (NEEDS_HUMAN,))])
        self.assertEqual(run(self.epic(*history, pull=self.open_pull("failed"))), self.starts("fix", 1))

    def test_passing_checks_hand_the_pull_request_over_and_the_epic_keeps_its_status(self):
        passed = self.open_pull("passed")
        self.assertEqual(run(self.working(self.own(3), pull=passed)), [HandOff(12)])
        handed = self.working(self.own(3), handoff_comment(4), pull=passed)
        self.assertEqual(run(handed), [])
        self.assertEqual(run(self.epic(self.own(3), handoff_comment(4), pull=passed)), [SetStatus(12, self.status, ())])

    def test_a_review_after_the_hand_off_starts_revise_and_the_command_too(self):
        asked = dataclasses.replace(self.open_pull("passed"), reviews=(review("changes_requested", at=LATER),))
        self.assertEqual(run(self.epic(self.own(3), handoff_comment(4), pull=asked)), self.starts("revise"))
        pr = self.open_pull("passed")
        command = (self.own(3), handoff_comment(4), comment(5, "/factory revise tidy"))
        self.assertEqual(run(self.epic(*command, pull=pr)), self.starts("revise"))

    def test_a_question_waits_for_a_trusted_reply_and_the_reply_starts_the_stage_again(self):
        self.assertEqual(run(self.epic(self.own(3, "needs_input"))), HUMAN_12)
        self.assertEqual(run(self.epic(self.own(3, "needs_input"), comment(4, "hi", author="stranger"))), HUMAN_12)
        self.assertEqual(run(self.epic(self.own(3, "needs_input"), comment(4))), self.starts())

    def test_a_question_of_the_phases_stage_with_an_open_pull_request_starts_the_stage_again(self):
        asked = self.epic(self.own(3, "needs_input"), comment(4), pull=self.open_pull("failed"))
        self.assertEqual(run(asked), self.starts())

    def test_a_question_of_a_fix_or_revise_run_restarts_that_stage(self):
        pr = self.open_pull("failed")
        self.assertEqual(run(self.epic(stage_comment(3, "fix", "needs_input", round=2), comment(4), pull=pr)),
                         self.starts("fix", 1))
        self.assertEqual(run(self.epic(stage_comment(3, "revise", "needs_input"), comment(4), pull=pr)),
                         self.starts("revise"))

    def test_a_failure_waits_for_a_retry_and_the_retry_starts_the_stage_again(self):
        for outcome in ("failed", "timeout", "crashed", "refused", "rejected"):
            with self.subTest(outcome=outcome):
                self.assertEqual(run(self.epic(self.own(3, outcome))), HUMAN_12)
                self.assertEqual(run(self.epic(self.own(3, outcome), comment(4, "thanks"))), HUMAN_12)
                self.assertEqual(run(self.epic(self.own(3, outcome), comment(4, "/factory retry"))), self.starts())

    def test_a_failure_of_a_fix_or_revise_run_is_retried_as_that_stage(self):
        pr = self.open_pull("failed")
        retry = comment(4, "/factory retry")
        self.assertEqual(run(self.epic(stage_comment(3, "fix", "failed", round=2), retry, pull=pr)), self.starts("fix", 1))
        self.assertEqual(run(self.epic(stage_comment(3, "revise", "timeout"), retry, pull=pr)), self.starts("revise"))

    def test_a_usage_limit_waits_for_its_time_and_a_fix_run_keeps_its_round(self):
        self.assertEqual(run(self.epic(self.own(3, "usage_limit", retry_at=FUTURE))), QUEUED_12)
        self.assertEqual(run(self.epic(self.own(3, "usage_limit", retry_at=PAST))), self.starts())
        resumed = self.epic(stage_comment(3, "fix", "usage_limit", round=2, retry_at=PAST), pull=self.open_pull("failed"))
        self.assertEqual(run(resumed), self.starts("fix", 2))

    def test_a_closed_pull_request_gets_the_notice_and_a_retry_starts_the_stage_again(self):
        closed = dataclasses.replace(self.open_pull(), open=False)
        notice = [PostNotice(12, "pr-closed"), SetStatus(12, NEEDS_HUMAN, ())]
        self.assertEqual(run(self.epic(self.own(3), pull=closed)), notice)
        after = (self.own(3), notice_comment(4, "pr-closed"))
        self.assertEqual(run(self.epic(*after, pull=closed)), HUMAN_12)
        self.assertEqual(run(self.epic(*after, comment(5, "/factory retry"), pull=closed)), self.starts())

    def test_a_run_that_ended_done_without_a_pull_request_and_an_unknown_marker_do_nothing(self):
        self.assertEqual(run(self.epic(self.own(3))), [])
        for outcome in ("mystery", "published"):
            with self.subTest(outcome=outcome):
                self.assertEqual(run(self.epic(odd_run_comment(3, outcome, stage=self.stage))), [])
        self.assertEqual(run(self.epic(odd_marker_comment(3, {"job": "x"}))), [])

    def test_a_missing_app_asks_once_and_a_reply_naming_it_starts_the_stage(self):
        no_app = {"body": "A body"}
        apps = ("alpha", "beta")
        self.assertEqual(run(self.epic(**no_app), apps=apps), [PostNotice(12, "needs-app"), SetStatus(12, NEEDS_HUMAN, ())])
        asked = (notice_comment(3, "needs-app"),)
        self.assertEqual(run(self.epic(*asked, **no_app), apps=apps), HUMAN_12)
        named = self.epic(*asked, comment(4, "app: beta"), **no_app)
        self.assertEqual(run(named, apps=apps), [SetStatus(12, self.status, ()), StartJob(12, "beta", self.stage)])

    def test_pause_halt_a_live_job_and_a_usage_limit_hold_a_start_back(self):
        paused = self.epic(labels=("factory:epic", "factory:pause"))
        self.assertEqual(run(paused), QUEUED_12)
        self.assertEqual(run(self.epic(), halted=True), QUEUED_12)
        self.assertEqual(run(self.epic(), issue(13), jobs=[JobView("j", 13, "running")]),
                         [*QUEUED_12, SetStatus(13, BUILDING, ())])
        waiting = with_marker(13, "usage_limit", retry_at=FUTURE)
        self.assertEqual(run(self.epic(), waiting)[:1], QUEUED_12)

    def test_a_settling_job_of_another_issue_holds_a_start_back(self):
        lagging = issue(13, comments=(marker_comment(3, "needs_input"),))
        self.assertEqual(run(self.epic(), lagging, jobs=[JobView("j", 13, "closed")]), QUEUED_12)

    def test_an_epic_and_a_small_change_start_in_the_order_of_their_numbers(self):
        self.assertEqual(run(self.epic(), issue(13)), [*self.starts(), SetStatus(13, QUEUED, ())])
        small_first = run(issue(11), self.epic())
        self.assertEqual(small_first, [SetStatus(11, BUILDING, ()), StartJob(11, "demo"), *QUEUED_12])

    def test_a_paused_epic_does_not_hold_back_the_next_issue(self):
        paused = self.epic(labels=("factory:epic", "factory:pause"))
        self.assertEqual(run(paused, issue(13)), [*QUEUED_12, SetStatus(13, BUILDING, ()), StartJob(13, "demo")])

    def test_an_epic_that_waits_for_a_person_does_not_take_the_start_slot(self):
        waiting = self.epic(self.own(3, "failed"))
        self.assertEqual(run(waiting, issue(13)), [*HUMAN_12, SetStatus(13, BUILDING, ()), StartJob(13, "demo")])

    def test_decide_is_deterministic(self):
        epic = self.epic(self.own(3, "needs_input"), comment(4))
        self.assertEqual(run(epic, issue(13)), run(epic, issue(13)))


class EpicDesignRowsTest(EpicRows, unittest.TestCase):
    stage, status = "design", "status:design"

    def epic(self, *comments, pull=None, **options):
        return epic_issue(design=pull, comments=in_view(*comments), **options)

    def open_pull(self, state="pending"):
        return checks_pull(state)

    def test_a_design_for_a_new_app_starts_under_its_name(self):
        actions = run(self.epic(body=NEW_APP_FORM), apps=("demo",))
        self.assertEqual(actions, [SetStatus(12, DESIGN_STATUS, ()), StartJob(12, "brand-new", "design")])

    def test_a_design_with_no_app_does_not_fall_back_to_the_only_app(self):
        self.assertEqual(run(self.epic(body="A body")), [PostNotice(12, "needs-app"), SetStatus(12, NEEDS_HUMAN, ())])

    def test_a_design_with_a_closed_design_pull_request_is_the_design_phase_still(self):
        closed = dataclasses.replace(checks_pull("failed"), open=False)
        self.assertEqual(run(self.epic(pull=closed)), [SetStatus(12, DESIGN_STATUS, ()), StartJob(12, "demo", "design")])

    def test_the_whole_stream_is_the_design_phases_view(self):
        early = dataclasses.replace(marker_comment(3, "needs_input", stage="design"), created_at=BEFORE)
        reply = dataclasses.replace(comment(4), created_at=BEFORE)
        self.assertEqual(run(epic_issue(comments=(early, reply))), self.starts())


class EpicPlanRowsTest(EpicRows, unittest.TestCase):
    stage, status = "plan", "status:plan"

    def epic(self, *comments, pull=None, **options):
        return epic_issue(design=merged(), plan=pull, comments=in_view(*comments), **options)

    def open_pull(self, state="pending"):
        return plan_checks_pull(state)

    def test_a_plan_needs_an_app_that_exists(self):
        actions = run(self.epic(body=NEW_APP_FORM), apps=("demo",))
        self.assertEqual(actions, [PostNotice(12, "needs-app"), SetStatus(12, NEEDS_HUMAN, ())])
        self.assertEqual(run(self.epic(body=NEW_APP_FORM), apps=("demo", "brand-new"))[-1],
                         StartJob(12, "brand-new", "plan"))


class DesignHandedToPlanTest(unittest.TestCase):
    """The plan phase reads only what was written after the design merged: a design marker never steers it."""

    PLAN = [SetStatus(12, PLAN_STATUS, ()), StartJob(12, "demo", "plan")]

    def test_a_merged_design_pull_request_starts_plan_not_design(self):
        self.assertEqual(run(epic_issue(design=merged())), self.PLAN)

    def test_the_design_runs_done_marker_is_not_read(self):
        done = dataclasses.replace(stage_comment(3, "design"), created_at=BEFORE)
        self.assertEqual(run(epic_issue(design=merged(), comments=(done,))), self.PLAN)

    def test_a_design_question_answered_before_the_merge_does_not_restart_or_settle_anything(self):
        asked = dataclasses.replace(stage_comment(3, "design", "needs_input"), created_at=BEFORE)
        reply = dataclasses.replace(comment(4), created_at="2026-01-01T10:10:00Z")
        self.assertEqual(run(epic_issue(design=merged(), comments=(asked, reply))), self.PLAN)

    def test_an_unanswered_design_question_does_not_hold_the_plan_back(self):
        asked = dataclasses.replace(stage_comment(3, "design", "needs_input"), created_at=BEFORE)
        self.assertEqual(run(epic_issue(design=merged(), comments=(asked,))), self.PLAN)

    def test_a_design_failure_merged_by_a_person_anyway_does_not_wait_for_a_retry(self):
        failed = dataclasses.replace(stage_comment(3, "design", "failed"), created_at=BEFORE)
        retry = dataclasses.replace(comment(4, "/factory retry"), created_at="2026-01-01T10:10:00Z")
        self.assertEqual(run(epic_issue(design=merged(), comments=(failed,))), self.PLAN)
        self.assertEqual(run(epic_issue(design=merged(), comments=(failed, retry))), self.PLAN)

    def test_a_design_usage_limit_does_not_hold_the_plan_back_once_its_time_passed(self):
        limited = dataclasses.replace(stage_comment(3, "design", "usage_limit", retry_at=PAST), created_at=BEFORE)
        self.assertEqual(run(epic_issue(design=merged(), comments=(limited,))), self.PLAN)

    def test_a_design_usage_limit_still_ahead_holds_every_start_back_as_the_whole_stream_is_searched_for_it(self):
        limited = dataclasses.replace(stage_comment(3, "design", "usage_limit", retry_at=FUTURE), created_at=BEFORE)
        self.assertEqual(run(epic_issue(design=merged(), comments=(limited,))), QUEUED_12)

    def test_a_trusted_comment_written_before_the_merge_is_not_a_reply_in_the_plan_phase(self):
        asked = dataclasses.replace(stage_comment(5, "plan", "needs_input"), created_at=LATER)
        before = dataclasses.replace(comment(6), created_at=BEFORE)  # contrived ids: a later id with an earlier time
        self.assertEqual(run(epic_issue(design=merged(), comments=(asked, before))), HUMAN_12)

    def test_a_comment_written_in_the_second_of_the_merge_is_not_in_the_view(self):
        asked = dataclasses.replace(stage_comment(3, "plan", "needs_input"), created_at=MERGED_AT)
        self.assertEqual(run(epic_issue(design=merged(), comments=(asked,))), self.PLAN)

    def test_a_trusted_comment_before_the_merge_still_counts_for_the_untrusted_author_row(self):
        said = dataclasses.replace(comment(2, "app: demo"), created_at=BEFORE)
        self.assertEqual(run(epic_issue(design=merged(), author="stranger", comments=(said,))), self.PLAN)
        self.assertEqual(run(epic_issue(design=merged(), author="stranger")),
                         [PostNotice(12, "untrusted-author"), SetStatus(12, NEEDS_HUMAN, ())])

    def test_an_app_named_before_the_merge_is_the_plans_app(self):
        said = dataclasses.replace(comment(2, "app: beta"), created_at=BEFORE)
        actions = run(epic_issue(design=merged(), body="A body", comments=(said,)), apps=("alpha", "beta"))
        self.assertEqual(actions, [SetStatus(12, PLAN_STATUS, ()), StartJob(12, "beta", "plan")])

    def test_a_cut_time_that_does_not_parse_leaves_the_epic_without_actions(self):
        for merged_at in ("", "2026-01-01 10:30:00"):
            with self.subTest(merged_at=merged_at):
                odd = epic_issue(design=merged(merged_at=merged_at))
                self.assertEqual(run(odd), [])
                self.assertEqual(run(odd, issue(13)), [SetStatus(13, BUILDING, ()), StartJob(13, "demo")])

    def test_a_revise_job_still_running_on_a_merged_design_pull_request_shows_plan_and_starts_nothing(self):
        running = JobView(f"{JOB_AT}-revise-12-0a1b2c3d", 12, "running")
        self.assertEqual(run(epic_issue(design=merged()), jobs=[running]), [SetStatus(12, PLAN_STATUS, ())])
        self.assertEqual(run(epic_issue(design=merged()), issue(13), jobs=[running]),
                         [SetStatus(12, PLAN_STATUS, ()), SetStatus(13, QUEUED, ())])

    def test_once_published_the_epic_settles_and_then_starts_plan(self):
        closed = JobView(f"{JOB_AT}-revise-12-0a1b2c3d", 12, "closed")  # its comment is on the merged pull request
        epic = epic_issue(design=merged(), labels=("factory:epic", PLAN_STATUS))
        self.assertEqual(run(epic, jobs=[closed]), [])
        self.assertEqual(run(epic, issue(13), jobs=[closed]), [SetStatus(13, QUEUED, ())])
        self.assertEqual(run(epic), [StartJob(12, "demo", "plan")])

    def test_a_fix_runs_marker_that_lands_after_the_merge_with_no_plan_pull_request_starts_nothing(self):
        """A fix run is the plan phase's own work and is read as always: with no pull request to read it by, nothing."""
        late = dataclasses.replace(stage_comment(3, "fix", round=1), created_at=LATER)
        self.assertEqual(run(epic_issue(design=merged(), comments=(late,))), [])

    def test_a_revise_runs_marker_in_the_plan_view_is_read_as_before(self):
        late = dataclasses.replace(stage_comment(3, "revise", "needs_input"), created_at=LATER)
        self.assertEqual(run(epic_issue(design=merged(), comments=(late,))), HUMAN_12)

    def test_a_plan_marker_in_the_plan_view_steers_the_plan_phase(self):
        asked = dataclasses.replace(stage_comment(3, "plan", "needs_input"), created_at=LATER)
        reply = dataclasses.replace(comment(4), created_at="2026-01-01T11:30:00Z")
        self.assertEqual(run(epic_issue(design=merged(), comments=(asked,))), HUMAN_12)
        self.assertEqual(run(epic_issue(design=merged(), comments=(asked, reply))), self.PLAN)

    def test_a_plan_run_that_ended_done_keeps_the_plan_status_while_its_pull_request_is_open(self):
        done = dataclasses.replace(stage_comment(3, "plan"), created_at=LATER)
        epic = epic_issue(design=merged(), plan=plan_checks_pull("pending"), comments=(done,))
        self.assertEqual(run(epic), [SetStatus(12, PLAN_STATUS, ())])

    def test_the_design_markers_do_not_read_against_the_plan_pull_request(self):
        done = dataclasses.replace(stage_comment(3, "design"), created_at=BEFORE)
        failing = epic_issue(design=merged(), plan=plan_checks_pull("failed"), comments=(done,))
        self.assertEqual(run(failing), [])  # no marker in the view and the plan pull request is open


class LateDesignMarkerTest(unittest.TestCase):
    """A design run that finished after the design pull request merged wrote its marker into the plan phase's view.

    The sequence: the design pull request was closed, a person wrote `/factory retry`, the design run started, and a
    person reopened and merged the old pull request while it ran. The plan phase looks through such a marker.
    """

    PLAN = [SetStatus(12, PLAN_STATUS, ()), StartJob(12, "demo", "plan")]

    def late(self, id: int, outcome: str, **options) -> Comment:
        return dataclasses.replace(stage_comment(id, "design", outcome, **options), created_at=LATER)

    def own(self, id: int, outcome: str = "done", **options) -> Comment:
        return dataclasses.replace(stage_comment(id, "plan", outcome, **options), created_at=LATER)

    def test_the_plan_phase_behaves_as_if_the_late_marker_were_not_there(self):
        for outcome, options in (("done", {}), ("needs_input", {}), ("failed", {}), ("usage_limit", {"retry_at": PAST})):
            with self.subTest(outcome=outcome):
                late = self.late(3, outcome, **options)
                self.assertEqual(run(epic_issue(design=merged(), comments=(late,))), self.PLAN)

    def test_a_reply_or_a_retry_after_the_late_marker_changes_nothing(self):
        asked = self.late(3, "needs_input")
        reply = dataclasses.replace(comment(4, "/factory retry"), created_at="2026-01-01T11:30:00Z")
        self.assertEqual(run(epic_issue(design=merged(), comments=(asked, reply))), self.PLAN)

    def test_the_late_marker_does_not_read_against_the_plan_pull_request(self):
        for outcome in ("done", "needs_input", "failed"):
            with self.subTest(outcome=outcome):
                failing = epic_issue(design=merged(), plan=plan_checks_pull("failed"),
                                     comments=(self.late(3, outcome),))
                self.assertEqual(run(failing), [])  # as with no marker in the view and an open plan pull request

    def test_a_plan_marker_after_the_late_marker_decides_as_usual(self):
        late = self.late(3, "done")
        self.assertEqual(run(epic_issue(design=merged(), comments=(late, self.own(4, "needs_input")))), HUMAN_12)
        pending = epic_issue(design=merged(), plan=plan_checks_pull("pending"), comments=(late, self.own(4)))
        self.assertEqual(run(pending), [SetStatus(12, PLAN_STATUS, ())])

    def test_a_plan_marker_before_the_late_marker_is_still_the_marker(self):
        asked = self.own(3, "needs_input")
        late = self.late(4, "done")
        self.assertEqual(run(epic_issue(design=merged(), comments=(asked, late))), HUMAN_12)

    def test_a_usage_limit_still_ahead_of_the_late_marker_holds_every_start_back(self):
        late = self.late(3, "usage_limit", retry_at=FUTURE)
        self.assertEqual(run(epic_issue(design=merged(), comments=(late,))), QUEUED_12)
        self.assertEqual(run(epic_issue(design=merged(), comments=(late,)), issue(13)),
                         [SetStatus(12, QUEUED, ()), SetStatus(13, QUEUED, ())])

    def test_the_design_phase_reads_its_own_markers(self):
        asked = dataclasses.replace(stage_comment(3, "design", "needs_input"), created_at=LATER)
        self.assertEqual(run(epic_issue(comments=(asked,))), HUMAN_12)

    def test_a_small_change_looks_through_nothing(self):
        self.assertEqual(run(with_marker(12, "needs_input", stage="design")), HUMAN_12)


class EpicAnswersTest(unittest.TestCase):
    """What a revise run of an epic is given: the reviews and the instruction of the epic's current phase only."""

    ASKED = "/factory revise make the design shorter"

    def test_an_instruction_written_in_the_design_phase_is_the_design_phases(self):
        epic = epic_issue(design=checks_pull("failed"), comments=(comment(2, self.ASKED),))
        self.assertEqual(revise_instruction(epic, CONFIG, BOT), "make the design shorter")

    def test_it_is_not_the_plan_phases(self):
        epic = epic_issue(design=merged(), plan=plan_checks_pull("failed"), comments=(comment(2, self.ASKED),))
        self.assertEqual(revise_instruction(epic, CONFIG, BOT), "")
        later = dataclasses.replace(comment(2, "/factory revise shorten the plan"), created_at=LATER)
        epic = epic_issue(design=merged(), plan=plan_checks_pull("failed"), comments=(comment(1, self.ASKED), later))
        self.assertEqual(revise_instruction(epic, CONFIG, BOT), "shorten the plan")

    def test_a_revise_run_of_the_design_phase_does_not_answer_the_plan_phase(self):
        answered = dataclasses.replace(stage_comment(3, "revise", job_at=LATE_JOB), created_at=LATER)
        later = dataclasses.replace(comment(4, "/factory revise shorten the plan"), created_at=LATER)
        epic = epic_issue(design=merged(), plan=plan_checks_pull("failed"), comments=(answered, later))
        self.assertEqual(revise_instruction(epic, CONFIG, BOT), "shorten the plan")

    def test_a_review_of_the_design_pull_request_is_not_returned_in_the_plan_phase(self):
        asked = review("changes_requested")
        self.assertEqual(reviews_to_answer(epic_issue(design=checks_pull("failed", reviews=(asked,))), CONFIG, BOT),
                         (asked,))
        self.assertEqual(reviews_to_answer(epic_issue(design=merged()), CONFIG, BOT), ())

    def test_an_epic_whose_view_cannot_be_cut_gives_nothing(self):
        odd = epic_issue(design=merged(merged_at=""), plan=checks_pull("failed", reviews=(review("commented"),)),
                         comments=(comment(2, self.ASKED),))
        self.assertEqual(reviews_to_answer(odd, CONFIG, BOT), ())
        self.assertEqual(revise_instruction(odd, CONFIG, BOT), "")

    def test_a_small_change_reads_its_whole_stream(self):
        stream = issue(12, comments=(comment(2, self.ASKED),), pull=checks_pull("failed"))
        self.assertEqual(revise_instruction(stream, CONFIG, BOT), "make the design shorter")


class EpicPhaseEndTest(unittest.TestCase):
    def merged_epic(self, *comments: Comment, **options) -> Issue:
        return epic_issue(design=merged(), plan=merged(6, "2026-01-01T10:45:00Z"), comments=comments, **options)

    def test_a_merged_plan_pull_request_starts_no_plan_run(self):
        for comments in ((), in_view(stage_comment(3, "plan")), in_view(stage_comment(3, "plan", "failed"))):
            with self.subTest(comments=comments):
                self.assertEqual(run(self.merged_epic(*comments)), [])

    def test_an_epic_in_the_steps_phase_has_no_rows_of_its_own_yet(self):
        self.assertEqual(run(self.merged_epic(), issue(13)), [SetStatus(13, BUILDING, ()), StartJob(13, "demo")])

    def test_the_job_rows_serve_an_epic_in_the_steps_phase(self):
        self.assertEqual(run(self.merged_epic(), jobs=[JobView("j", 12, "finished")]), [PublishRun("j", 12)])
        self.assertEqual(run(self.merged_epic(), jobs=[JobView("j", 12, "running")]), [SetStatus(12, BUILDING, ())])
        working = self.merged_epic(labels=("factory:epic", BUILDING))
        self.assertEqual(run(working, jobs=[JobView("j", 12, "queued")]), [])

    def test_a_job_that_settles_holds_an_epic_in_the_steps_phase_and_the_next_start_back(self):
        closed = JobView(f"{JOB_AT}-fix-12-0a1b2c3d", 12, "closed")
        self.assertEqual(run(self.merged_epic(), jobs=[closed]), [])
        self.assertEqual(run(self.merged_epic(), issue(13), jobs=[closed]), [SetStatus(13, QUEUED, ())])

    def test_a_finished_fix_job_is_published_after_the_plan_pull_request_merged_during_the_run(self):
        """The plan pull request's checks failed, a fix run started, a person merged the pull request meanwhile."""
        job = JobView(f"{JOB_AT}-fix-12-0a1b2c3d", 12, "finished")
        self.assertEqual(run(self.merged_epic(), issue(13), jobs=[job]),
                         [PublishRun(job.job_id, 12), SetStatus(13, QUEUED, ())])

    def test_the_job_rows_serve_an_epic_whose_cut_time_does_not_parse(self):
        for merged_at in ("", "2026-01-01 10:30:00"):
            odd = epic_issue(design=merged(merged_at=merged_at))
            with self.subTest(merged_at=merged_at):
                self.assertEqual(run(odd, jobs=[JobView("j", 12, "finished")]), [PublishRun("j", 12)])
                self.assertEqual(run(odd, jobs=[JobView("j", 12, "running")]), [SetStatus(12, PLAN_STATUS, ())])
                closed = JobView(f"{JOB_AT}-plan-12-0a1b2c3d", 12, "closed")
                self.assertEqual(run(odd, issue(13), jobs=[closed]), [SetStatus(13, QUEUED, ())])

    def test_a_closed_epic_keeps_status_done_and_otherwise_loses_its_status(self):
        done = epic_issue(9, open=False, labels=("factory:epic", DONE))
        self.assertEqual(run(done), [])
        stale = epic_issue(9, open=False, labels=("factory:epic", DESIGN_STATUS, PLAN_STATUS))
        self.assertEqual(run(stale), [SetStatus(9, None, (DESIGN_STATUS, PLAN_STATUS))])
        crowded = epic_issue(9, open=False, labels=("factory:epic", PLAN_STATUS, DONE))
        self.assertEqual(run(crowded), [SetStatus(9, None, (PLAN_STATUS,))])
        merged_plan = epic_issue(9, open=False, labels=("factory:epic", PLAN_STATUS), plan=merged(6))
        self.assertEqual(run(merged_plan), [SetStatus(9, None, (PLAN_STATUS,))])

    def test_a_closed_epics_jobs_close_by_rule_one(self):
        closed = epic_issue(9, open=False)
        self.assertEqual(run(closed, jobs=[JobView("j", 9, "queued")]), [CloseJob("j", CLOSE_REASON)])

    def test_an_epic_that_lost_its_label_gets_no_rows_and_loses_its_jobs(self):
        lost = epic_issue(trigger="stranger")
        self.assertEqual(run(lost, jobs=[JobView("j", 12, "queued")]), [CloseJob("j", CLOSE_REASON)])

    def test_an_unreadable_epic_gets_no_actions_and_blocks_nothing(self):
        unreadable = dataclasses.replace(epic_issue(trigger=None), unreadable=True, epic=None)
        for state in ("queued", "running", "finished"):
            with self.subTest(state=state):
                self.assertEqual(run(unreadable, jobs=[JobView("j", 12, state)]), [])
        self.assertEqual(run(unreadable, issue(13)), [SetStatus(13, BUILDING, ()), StartJob(13, "demo")])


class OtherKindsTest(unittest.TestCase):
    """A step issue is Task 9's, and a kind this code does not know has no rows: neither falls into a small change's."""

    def of_kind(self, kind: str, **options) -> Issue:
        return dataclasses.replace(issue(12, labels=("factory:step",), **options), kind=kind)

    def test_a_step_issue_gets_no_action_and_does_not_start(self):
        for options in ({}, {"comments": (marker_comment(3, "needs_input"),)},
                        {"comments": (marker_comment(3, "done"),), "pull": pull(open=True)}, {"pull": pull(merged=True)}):
            with self.subTest(options=options):
                self.assertEqual(run(self.of_kind("step", **options)), [])

    def test_a_step_issue_without_a_link_holds_nothing_back_and_rule_one_closes_its_jobs(self):
        """The snapshot gives no trigger to such an issue; built by hand, it still counts for no epic."""
        step = self.of_kind("step")
        self.assertEqual(run(step, issue(13)), [SetStatus(13, BUILDING, ()), StartJob(13, "demo")])
        self.assertEqual(run(step, jobs=[JobView("j", 12, "finished")]), [CloseJob("j", CLOSE_REASON)])

    def test_a_kind_this_code_does_not_know_gets_no_action(self):
        self.assertEqual(run(self.of_kind("mystery")), [])
        self.assertEqual(run(self.of_kind("mystery", open=False)), [])

    def test_a_closed_step_issue_gets_no_action_from_rule_two_yet(self):
        closed = dataclasses.replace(issue(12, open=False, labels=("factory:step", BUILDING), pull=pull(merged=True)),
                                     kind="step")
        self.assertEqual(run(closed), [])


class SmallChangeUnchangedTest(unittest.TestCase):
    """The places that assumed a small change, shown with a small change and with an epic side by side."""

    def test_the_first_stage_and_the_working_status_of_a_start(self):
        self.assertEqual(run(issue(12)), STARTS_12)
        self.assertEqual(run(epic_issue()), [SetStatus(12, DESIGN_STATUS, ()), StartJob(12, "demo", "design")])

    def test_a_live_job_and_a_finished_run_with_an_open_pull_request_show_the_working_status(self):
        job = JobView("j", 12, "running")
        self.assertEqual(run(issue(12), jobs=[job]), [SetStatus(12, BUILDING, ())])
        self.assertEqual(run(epic_issue(), jobs=[job]), [SetStatus(12, DESIGN_STATUS, ())])
        self.assertEqual(run(with_marker(12, "done", pr=pull(open=True))), [SetStatus(12, BUILDING, ())])

    def test_a_merged_pull_request_means_done_for_a_small_change_and_moves_the_phase_of_an_epic(self):
        self.assertEqual(run(issue(12, pull=pull(merged=True))), [SetStatus(12, DONE, ())])
        self.assertEqual(run(epic_issue(design=merged()))[-1], StartJob(12, "demo", "plan"))

    def test_the_app_comes_from_the_form_for_an_epic_only_and_from_the_only_app_for_a_small_change(self):
        self.assertEqual(run(issue(12), apps=("alpha",))[-1], StartJob(12, "alpha"))
        self.assertEqual(run(epic_issue(body="A body"), apps=("alpha",)),
                         [PostNotice(12, "needs-app"), SetStatus(12, NEEDS_HUMAN, ())])

    def test_a_closed_small_change_follows_its_pull_request_and_a_closed_epic_its_label(self):
        merged_fix = issue(3, open=False, labels=("factory:fix", BUILDING), pull=pull(merged=True))
        self.assertEqual(run(merged_fix), [SetStatus(3, DONE, (BUILDING,))])
        closed_epic = epic_issue(3, open=False, labels=("factory:epic", BUILDING), plan=merged())
        self.assertEqual(run(closed_epic), [SetStatus(3, None, (BUILDING,))])

    def test_the_untrusted_author_row_serves_both_kinds(self):
        both = [PostNotice(12, "untrusted-author"), SetStatus(12, NEEDS_HUMAN, ())]
        self.assertEqual(run(issue(12, author="stranger")), both)
        self.assertEqual(run(epic_issue(author="stranger")), both)


# An epic in its steps phase, its step issues, the split and done ---------------------------------------------------

REPOSITORY = "owner/repo"
MAIN = "a" * 40
DIGEST = "d" * 64  # the digest of the plan file the decision saw
PLAN_MERGED_AT = "2026-01-01T10:45:00Z"
STEPS_LATER = "2026-01-01T11:30:00Z"  # a comment of the steps phase's own view
STEP = "factory:step"
PAUSE = "factory:pause"
AUTO = object()  # "the epic's documents are the plan's"


def plan_of(*steps: tuple[str, str], criterion: str = "It works.", title: str = "Title") -> plan.Plan:
    """A plan parsed from real plan text: each step is (identifier, `Depends on` value)."""
    lines = ["# Plan: Search", "", "Epic: #12", "", "## Overview", "", "The overview.", ""]
    for step_id, depends in steps:
        lines += [
            f"## {step_id}: {title} {step_id}", "", f"- **Depends on:** {depends}", "- **Risk:** low",
            "- **Scope:** apps/demo", "", "### Acceptance criteria", "", f"- {criterion}", "", "### Verification", "",
            "- `make check`", "",
        ]
    parsed = plan.parse("\n".join(lines), epic=12)
    if not parsed.ok:
        raise AssertionError("the fixture plan must be valid")
    return parsed


PLAN3 = plan_of(("S1", "none"), ("S2", "none"), ("S3", "S1"))
PLAN1 = plan_of(("S1", "none"))


def plan_path(epic: int) -> str:
    return f"apps/demo/docs/epics/{epic}-search/PLAN.md"


def docs(parsed: plan.Plan | None, *, directory: str = "apps/demo/docs/epics/12-search") -> EpicDocuments:
    return EpicDocuments(MAIN, directory, parsed, DIGEST)


def write_text(parsed: plan.Plan, step_id: str, epic: int = 12) -> tuple[str, str]:
    step = parsed.step(step_id)
    return (compose.step_title(step), compose.step_body(step, epic=epic, repository=REPOSITORY, plan_path=plan_path(epic)))


def create_write(parsed: plan.Plan, step_id: str) -> Write:
    return Write("create", step_id, 0, *write_text(parsed, step_id))


def step_issue(
    number: int, step_id: str, parsed: plan.Plan = PLAN3, *, open: bool = True, labels: tuple[str, ...] = (STEP,),
    comments: tuple[Comment, ...] = (), pr: PullRequest | None = None, unreadable: bool = False,
    digest: str | None = None, epic: int = 12, linked: bool = True, author: str = BOT.login,
    trigger: str | None = "auto",
) -> Issue:
    """A step issue as the snapshot gives it; `digest` stands for the text the body was written from."""
    step = parsed.step(step_id)
    if digest:
        step = dataclasses.replace(step, digest=digest)
    body = compose.step_body(step, epic=epic, repository=REPOSITORY, plan_path=plan_path(epic))
    if trigger == "auto":
        trigger = "Marfusios" if open and STEP in labels and linked and not unreadable else None
    link = step_link(body, BOT.user_id if linked else 0, BOT)
    return Issue(number, compose.step_title(step), body, author, open, labels, trigger, comments, pr,
                 unreadable=unreadable, kind="step", author_id=BOT.user_id if linked else 0, step=link)


def finished(number: int, step_id: str, parsed: plan.Plan = PLAN3, **options) -> Issue:
    """A closed step issue whose pull request merged, with the status the rows leave it."""
    shown = {"labels": (STEP, DONE), "open": False, "pr": merged(100 + number, "2026-01-01T10:50:00Z")}
    return step_issue(number, step_id, parsed, **{**shown, **options})


def in_progress(number: int, step_id: str, parsed: plan.Plan = PLAN3, *comments: Comment, **options) -> Issue:
    """A step issue whose run ended `done` and whose pull request is open with pending checks."""
    shown = {"labels": (STEP, BUILDING), "pr": checks_pull("pending"), "comments": (stage_comment(3, "step"), *comments)}
    return step_issue(number, step_id, parsed, **{**shown, **options})


def synced_body(parsed: plan.Plan, issues: tuple[Issue, ...], form: str = APP_FORM) -> str:
    """The epic's body with the checklist the split would write for these step issues (the lowest number of each)."""
    chosen: dict[str, Issue] = {}
    for found in sorted(issues, key=lambda i: i.number):
        if found.step is not None and found.step.epic == 12:
            chosen.setdefault(found.step.step_id, found)
    if not chosen:
        return form
    ids = [s.id for s in parsed.steps if s.id in chosen]
    ids += sorted((k for k in chosen if parsed.step(k) is None), key=lambda k: int(k[1:]))
    entries = [
        compose.ChecklistEntry(k, parsed.step(k).title if parsed.step(k) else k, chosen[k].number, not chosen[k].open)
        for k in ids
    ]
    return compose.with_checklist(form, compose.checklist(entries))


def steps_epic(
    *issues: Issue, parsed: plan.Plan = PLAN3, documents: object = AUTO, body: str | None = None,
    comments: tuple[Comment, ...] = (), earlier: tuple[Comment, ...] = (), labels: tuple[str, ...] = ("factory:epic",),
    trigger: str | None = "Marfusios", form: str = APP_FORM, open: bool = True, number: int = 12,
) -> Issue:
    """An epic in its steps phase with the step issues named; its body holds the checklist unless `body` is given."""
    listed = tuple(i.number for i in issues if i.step is not None and i.step.epic == number)
    state = EpicState(merged(5), merged(6, PLAN_MERGED_AT), listed, docs(parsed) if documents is AUTO else documents)
    stream = (*earlier, *in_steps_view(*comments))
    return dataclasses.replace(
        issue(number, open=open, labels=labels, trigger=trigger, comments=stream),
        body=synced_body(parsed, issues, form) if body is None else body, kind="epic", epic=state,
    )


def in_steps_view(*comments: Comment) -> tuple[Comment, ...]:
    return tuple(dataclasses.replace(c, created_at=STEPS_LATER) for c in comments)


def run_steps(*issues: Issue, jobs=(), halted: bool = False, apps: tuple[str, ...] = ("demo",)):
    snapshot = Snapshot(tuple(issues), halted, apps, MAIN, REPOSITORY)
    return decide(snapshot, list(jobs), NOW, CONFIG, BOT)


def digest_notice(id: int, key: str, digest: str) -> Comment:
    return bot_comment(id, compose.notice(key, digest=digest))


def summary_comment(id: int, *entries: compose.SummaryEntry) -> Comment:
    return bot_comment(id, compose.epic_summary(entries))


EPIC_BUILDING = SetStatus(12, BUILDING, ())
EPIC_HUMAN = SetStatus(12, NEEDS_HUMAN, ())


def starts_step(number: int, stage: str = "step", round: int = 0) -> list:
    return [SetStatus(number, BUILDING, ()), StartJob(number, "demo", stage, round)]


def three_steps(**options) -> tuple[Issue, Issue, Issue]:
    return (step_issue(21, "S1", **options), step_issue(22, "S2", **options), step_issue(23, "S3", **options))


class StepsEpicRowsTest(unittest.TestCase):
    def test_an_epic_without_an_app_asks_once_and_its_steps_wait(self):
        steps = three_steps()
        epic = steps_epic(*steps, form="A body\n")
        self.assertEqual(run_steps(epic, *steps), [PostNotice(12, "needs-app"), EPIC_HUMAN])
        asked = steps_epic(*steps, form="A body\n", comments=(notice_comment(3, "needs-app"),))
        self.assertEqual(run_steps(asked, *steps), [EPIC_HUMAN])

    def test_a_trusted_reply_naming_the_app_clears_the_notice_and_the_steps_go_on(self):
        steps = three_steps()
        asked = (notice_comment(3, "needs-app"), comment(4, "app: demo"))
        epic = steps_epic(*steps, form="A body\n", comments=asked)
        self.assertEqual(run_steps(epic, *steps), [EPIC_BUILDING, *starts_step(21)])

    def test_no_documents_means_wait_in_every_row_that_would_otherwise_act(self):
        late = (step_issue(21, "S1", digest="e" * 64, labels=(STEP, BUILDING), pr=checks_pull("pending"),
                           comments=(stage_comment(3, "step"),)),)
        cases = {
            "no step issues": (),
            "a first step to start": three_steps(),
            "every step closed": (finished(21, "S1"), finished(22, "S2"), finished(23, "S3")),
            "a step whose text changed": late,
            "a step added after done": (finished(21, "S1"), finished(22, "S2")),
        }
        for name, steps in cases.items():
            with self.subTest(name=name):
                epic = steps_epic(*steps, documents=None, labels=("factory:epic", DONE))
                self.assertEqual(run_steps(epic, *steps), [])

    def test_no_documents_holds_back_the_restart_of_a_started_step_too(self):
        asked = step_issue(21, "S1", PLAN1, labels=(STEP, BUILDING),
                           comments=(stage_comment(3, "step", "needs_input"), comment(4)))
        self.assertEqual(run_steps(steps_epic(asked, parsed=PLAN1, documents=None), asked), [])
        self.assertEqual(run_steps(steps_epic(asked, parsed=PLAN1), asked), [EPIC_BUILDING, StartJob(21, "demo", "step")])

    def test_documents_that_are_not_usable_give_plan_invalid_once_and_no_step_starts(self):
        steps = three_steps()
        broken = {
            "no directory": EpicDocuments(MAIN, "", None, ""),
            "no plan": EpicDocuments(MAIN, "apps/demo/docs/epics/12-search", None, ""),
            "a plan with problems": docs(plan.parse("not a plan", epic=12)),
        }
        for name, documents in broken.items():
            with self.subTest(name=name):
                epic = steps_epic(*steps, documents=documents)
                self.assertEqual(run_steps(epic, *steps), [PostNotice(12, "plan-invalid"), EPIC_HUMAN])
                posted = steps_epic(*steps, documents=documents, comments=(notice_comment(3, "plan-invalid"),))
                self.assertEqual(run_steps(posted, *steps), [EPIC_HUMAN])
                done = steps_epic(*steps, documents=documents, labels=("factory:epic", NEEDS_HUMAN),
                                  comments=(notice_comment(3, "plan-invalid"),))
                self.assertEqual(run_steps(done, *steps), [])

    def test_plan_invalid_answers_no_reply_and_no_retry(self):
        steps = three_steps()
        said = (notice_comment(3, "plan-invalid"), comment(4, "thanks"), comment(5, "/factory retry"))
        epic = steps_epic(*steps, documents=EpicDocuments(MAIN, "", None, ""), comments=said)
        self.assertEqual(run_steps(epic, *steps), [EPIC_HUMAN])

    def test_plan_invalid_is_not_repeated_but_clears_when_the_plan_is_valid_again(self):
        steps = three_steps()
        posted = (notice_comment(3, "plan-invalid"),)
        epic = steps_epic(*steps, comments=posted, labels=("factory:epic", NEEDS_HUMAN))
        self.assertEqual(run_steps(epic, *steps), [SetStatus(12, BUILDING, (NEEDS_HUMAN,)), *starts_step(21)])

    def test_a_marker_of_an_earlier_phases_run_in_the_view_is_looked_through(self):
        bad = EpicDocuments(MAIN, "", None, "")
        for stage in ("plan", "design"):
            with self.subTest(stage=stage):
                late = stage_comment(4, stage, "needs_input")
                epic = steps_epic(documents=bad, comments=(notice_comment(3, "plan-invalid"), late))
                self.assertEqual(run_steps(epic), [EPIC_HUMAN])

    def test_a_marker_that_is_not_an_earlier_phases_run_is_newer_than_the_notice(self):
        bad = EpicDocuments(MAIN, "", None, "")
        newer = stage_comment(4, "fix", round=1)
        epic = steps_epic(documents=bad, comments=(notice_comment(3, "plan-invalid"), newer))
        self.assertEqual(run_steps(epic), [PostNotice(12, "plan-invalid"), EPIC_HUMAN])

    def test_a_late_plan_marker_does_not_change_the_split(self):
        late = stage_comment(3, "plan", "failed")
        epic = steps_epic(comments=(late,))
        writes = tuple(create_write(PLAN3, step_id) for step_id in ("S1", "S2", "S3"))
        self.assertEqual(run_steps(epic), [SyncSteps(12, DIGEST, writes), EPIC_BUILDING])

    def test_an_epic_whose_view_cannot_be_cut_gets_no_step_rows_and_its_steps_do_not_start(self):
        steps = three_steps()
        odd = steps_epic(*steps)
        odd = dataclasses.replace(odd, epic=dataclasses.replace(odd.epic, plan=merged(6, "")))
        self.assertEqual(run_steps(odd, *steps), [])


class StepsSplitTest(unittest.TestCase):
    def test_a_merged_plan_without_step_issues_gives_a_create_for_each_step_and_starts_nothing(self):
        writes = tuple(create_write(PLAN3, step_id) for step_id in ("S1", "S2", "S3"))
        self.assertEqual(run_steps(steps_epic()), [SyncSteps(12, DIGEST, writes), EPIC_BUILDING])

    def test_a_split_in_sync_gives_no_sync_steps_and_the_next_step_starts(self):
        steps = three_steps()
        self.assertEqual(run_steps(steps_epic(*steps), *steps), [EPIC_BUILDING, *starts_step(21)])

    def test_a_split_in_sync_plans_nothing_on_every_poll(self):
        steps = three_steps()
        epic = steps_epic(*steps)
        first = run_steps(epic, *steps)
        self.assertEqual(first, run_steps(epic, *steps))
        self.assertFalse(any(isinstance(action, SyncSteps) for action in first))

    def test_a_not_started_step_edited_by_a_person_is_rewritten_and_no_step_starts(self):
        steps = list(three_steps())
        steps[1] = dataclasses.replace(steps[1], title="My own title")
        epic = steps_epic(*steps)
        rewrite = Write("rewrite", "S2", 22, *write_text(PLAN3, "S2"))
        self.assertEqual(run_steps(epic, *steps), [SyncSteps(12, DIGEST, (rewrite,)), EPIC_BUILDING])

    def test_a_step_removed_from_the_plan_and_not_started_is_closed(self):
        old = plan_of(("S1", "none"), ("S2", "none"), ("S3", "S1"), ("S4", "none"))
        steps = (*three_steps(), step_issue(24, "S4", old))
        epic = steps_epic(*steps)
        self.assertEqual(run_steps(epic, *steps), [SyncSteps(12, DIGEST, (Write("close-removed", "S4", 24),)), EPIC_BUILDING])

    def test_a_finished_step_is_left_alone_and_the_next_one_starts(self):
        steps = (finished(21, "S1"), step_issue(22, "S2"), step_issue(23, "S3"))
        self.assertEqual(run_steps(steps_epic(*steps), *steps), [EPIC_BUILDING, *starts_step(22)])

    def test_an_open_step_with_a_merged_pull_request_is_closed_and_shows_done(self):
        merged_one = in_progress(21, "S1", pr=merged(40, "2026-01-01T10:50:00Z"))
        steps = (merged_one, step_issue(22, "S2"), step_issue(23, "S3"))
        epic = steps_epic(*steps)
        sync = SyncSteps(12, DIGEST, (Write("close-finished", "S1", 21),))
        self.assertEqual(run_steps(epic, *steps), [sync, EPIC_BUILDING, SetStatus(21, DONE, (BUILDING,))])

    def test_two_step_issues_for_one_step_close_the_higher_not_started_one_and_nothing_starts(self):
        steps = (*three_steps(), step_issue(24, "S1"))
        epic = steps_epic(*steps)
        sync = SyncSteps(12, DIGEST, (Write("close-duplicate", "S1", 24),))
        self.assertEqual(run_steps(epic, *steps), [sync, EPIC_BUILDING])

    def test_a_duplicate_never_starts_even_when_it_has_started_and_was_answered(self):
        asked = step_issue(24, "S1", comments=(stage_comment(3, "step", "needs_input"), comment(4)),
                           labels=(STEP, NEEDS_HUMAN))
        steps = (*three_steps(), asked)
        self.assertEqual(run_steps(steps_epic(*steps), *steps), [EPIC_BUILDING, *starts_step(21)])

    def test_a_checklist_that_differs_or_a_body_without_one_gives_the_checklist_write_last(self):
        steps = three_steps()
        wanted = Write("checklist", body=compose.checklist_of(synced_body(PLAN3, steps)))
        for name, body in (("no checklist", APP_FORM), ("another checklist", synced_body(PLAN3, steps[:1]))):
            with self.subTest(name=name):
                epic = steps_epic(*steps, body=body)
                self.assertEqual(run_steps(epic, *steps), [SyncSteps(12, DIGEST, (wanted,)), EPIC_BUILDING])

    def test_a_checklist_with_crlf_line_ends_is_in_sync(self):
        steps = three_steps()
        body = synced_body(PLAN3, steps).replace("\n", "\r\n")
        self.assertEqual(run_steps(steps_epic(*steps, body=body), *steps), [EPIC_BUILDING, *starts_step(21)])

    def test_the_checklist_comes_after_the_other_writes(self):
        merged_one = in_progress(21, "S1", pr=merged(40, "2026-01-01T10:50:00Z"))
        steps = (merged_one, step_issue(22, "S2"), step_issue(23, "S3"))
        epic = steps_epic(*steps, body=APP_FORM)
        actions = run_steps(epic, *steps)
        self.assertEqual([w.kind for w in actions[0].writes], ["close-finished", "checklist"])

    def test_a_pause_on_the_epic_holds_the_steps_back_and_not_the_split(self):
        paused = ("factory:epic", PAUSE)
        steps = three_steps()
        self.assertEqual(run_steps(steps_epic(*steps, labels=paused), *steps), [EPIC_BUILDING, SetStatus(21, QUEUED, ())])
        writes = tuple(create_write(PLAN3, step_id) for step_id in ("S1", "S2", "S3"))
        self.assertEqual(run_steps(steps_epic(labels=paused)), [SyncSteps(12, DIGEST, writes), EPIC_BUILDING])

    def test_the_split_goes_on_while_halted(self):
        writes = tuple(create_write(PLAN3, step_id) for step_id in ("S1", "S2", "S3"))
        self.assertEqual(run_steps(steps_epic(), halted=True), [SyncSteps(12, DIGEST, writes), EPIC_BUILDING])

    def test_an_unreadable_step_issue_stops_the_split_done_and_every_start_of_its_epic_for_the_poll(self):
        unreadable = step_issue(22, "S2", unreadable=True)
        missing = (step_issue(21, "S1"), unreadable)  # S3 has no issue: a create would be planned
        self.assertEqual(run_steps(steps_epic(*missing), *missing), [])
        closed = (finished(21, "S1"), unreadable, finished(23, "S3"))  # everything else is closed: done would be
        self.assertEqual(run_steps(steps_epic(*closed), *closed), [])
        waiting = (in_progress(21, "S1", comments=(comment(4),)), step_issue(22, "S2", unreadable=True), step_issue(23, "S3"))
        asked = dataclasses.replace(waiting[0], comments=(stage_comment(3, "step", "needs_input"), comment(4)))
        self.assertEqual(run_steps(steps_epic(asked, *waiting[1:]), asked, *waiting[1:]), [])

    def test_the_polls_after_the_unreadable_one_go_on_as_usual(self):
        steps = three_steps()
        self.assertEqual(run_steps(steps_epic(*steps), *steps), [EPIC_BUILDING, *starts_step(21)])


class StepsDoneTest(unittest.TestCase):
    def closed_steps(self) -> tuple[Issue, ...]:
        return (finished(21, "S1"), finished(22, "S2"), finished(23, "S3"))

    def entries(self) -> tuple[compose.SummaryEntry, ...]:
        return tuple(compose.SummaryEntry(f"S{n}", f"Title S{n}", 20 + n, 120 + n, True) for n in (1, 2, 3))

    def test_every_step_closed_gives_the_summary_and_status_done(self):
        steps = self.closed_steps()
        self.assertEqual(run_steps(steps_epic(*steps), *steps), [FinishEpic(12, self.entries()), SetStatus(12, DONE, ())])

    def test_with_the_summary_already_in_the_view_only_the_status_is_set(self):
        steps = self.closed_steps()
        epic = steps_epic(*steps, comments=(summary_comment(3, *self.entries()),))
        self.assertEqual(run_steps(epic, *steps), [SetStatus(12, DONE, ())])
        done = steps_epic(*steps, comments=(summary_comment(3, *self.entries()),), labels=("factory:epic", DONE))
        self.assertEqual(run_steps(done, *steps), [])

    def test_a_summary_naming_the_same_pairs_in_another_order_counts(self):
        """A clean-up of `PLAN.md` that drops a finished step reorders the list: no second summary."""
        steps = self.closed_steps()
        reordered = summary_comment(3, *reversed(self.entries()))
        self.assertEqual(run_steps(steps_epic(*steps, comments=(reordered,)), *steps), [SetStatus(12, DONE, ())])

    def test_a_summary_with_one_pair_more_or_fewer_does_not_count(self):
        steps = self.closed_steps()
        more = (*self.entries(), compose.SummaryEntry("S4", "Title S4", 24, 124, True))
        for name, entries in (("more", more), ("fewer", self.entries()[:2])):
            with self.subTest(name=name):
                epic = steps_epic(*steps, comments=(summary_comment(3, *reversed(entries)),))
                self.assertEqual(run_steps(epic, *steps)[0], FinishEpic(12, self.entries()))

    def test_a_summary_for_other_steps_does_not_count(self):
        steps = self.closed_steps()
        other = tuple(dataclasses.replace(e, issue=e.issue + 30) for e in self.entries())
        epic = steps_epic(*steps, comments=(summary_comment(3, *other),))
        self.assertEqual(run_steps(epic, *steps), [FinishEpic(12, self.entries()), SetStatus(12, DONE, ())])

    def test_a_summary_from_before_the_plan_merged_is_not_in_the_view(self):
        steps = self.closed_steps()
        epic = steps_epic(*steps, earlier=(summary_comment(3, *self.entries()),))
        self.assertEqual(run_steps(epic, *steps)[0], FinishEpic(12, self.entries()))

    def test_a_closed_step_without_a_merged_pull_request_counts_as_closed_and_is_told_so(self):
        dropped = step_issue(22, "S2", open=False)
        steps = (finished(21, "S1"), dropped, finished(23, "S3"))
        entries = (self.entries()[0], compose.SummaryEntry("S2", "Title S2", 22, 0, False), self.entries()[2])
        self.assertEqual(run_steps(steps_epic(*steps), *steps), [FinishEpic(12, entries), SetStatus(12, DONE, ())])

    def test_a_step_added_to_the_plan_after_done_gives_a_split_and_building_again(self):
        bigger = plan_of(("S1", "none"), ("S2", "none"), ("S3", "S1"), ("S4", "none"))
        steps = self.closed_steps()
        epic = steps_epic(*steps, parsed=bigger, body=synced_body(PLAN3, steps), labels=("factory:epic", DONE))
        sync = SyncSteps(12, DIGEST, (create_write(bigger, "S4"),))
        self.assertEqual(run_steps(epic, *steps), [sync, SetStatus(12, BUILDING, (DONE,))])

    def test_a_step_issue_reopened_after_done_makes_the_epic_building_again(self):
        reopened = step_issue(22, "S2")
        steps = (finished(21, "S1"), reopened, finished(23, "S3"))
        epic = steps_epic(*steps, labels=("factory:epic", DONE))
        self.assertEqual(run_steps(epic, *steps), [SetStatus(12, BUILDING, (DONE,)), *starts_step(22)])

    def test_an_open_step_issue_of_a_removed_step_keeps_the_epic_from_done(self):
        old = plan_of(("S1", "none"), ("S2", "none"))
        keep = plan_of(("S1", "none"))
        steps = (finished(21, "S1", old), in_progress(22, "S2", old))
        epic = steps_epic(*steps, parsed=keep)
        self.assertFalse(any(isinstance(a, FinishEpic) for a in run_steps(epic, *steps)))


class StepsBlockedTest(unittest.TestCase):
    TWO = plan_of(("S1", "none"), ("S2", "S1"))

    def test_a_next_step_whose_dependency_was_dropped_waits_while_the_epic_says_so_once(self):
        steps = (step_issue(21, "S1", self.TWO, open=False), step_issue(22, "S2", self.TWO))
        epic = steps_epic(*steps, parsed=self.TWO)
        self.assertEqual(run_steps(epic, *steps), [PostNotice(12, "step-blocked"), EPIC_HUMAN])
        posted = steps_epic(*steps, parsed=self.TWO, comments=(notice_comment(3, "step-blocked"),))
        self.assertEqual(run_steps(posted, *steps), [EPIC_HUMAN])

    def test_step_blocked_answers_no_reply_and_clears_when_the_issue_is_reopened(self):
        steps = (step_issue(21, "S1", self.TWO, open=False), step_issue(22, "S2", self.TWO))
        said = (notice_comment(3, "step-blocked"), comment(4, "/factory retry"))
        epic = steps_epic(*steps, parsed=self.TWO, comments=said)
        self.assertEqual(run_steps(epic, *steps), [EPIC_HUMAN])
        reopened = (step_issue(21, "S1", self.TWO), step_issue(22, "S2", self.TWO))
        later = steps_epic(*reopened, parsed=self.TWO, comments=said, labels=("factory:epic", NEEDS_HUMAN))
        self.assertEqual(run_steps(later, *reopened), [SetStatus(12, BUILDING, (NEEDS_HUMAN,)), *starts_step(21)])

    def test_a_step_whose_dependency_is_open_waits_without_a_notice_or_a_status(self):
        steps = (in_progress(21, "S1", self.TWO), step_issue(22, "S2", self.TWO, labels=(STEP, QUEUED)))
        epic = steps_epic(*steps, parsed=self.TWO)
        self.assertEqual(run_steps(epic, *steps), [EPIC_BUILDING, SetStatus(22, None, (QUEUED,))])

    def test_a_step_whose_dependency_is_finished_may_start(self):
        steps = (finished(21, "S1", self.TWO), step_issue(22, "S2", self.TWO))
        self.assertEqual(run_steps(steps_epic(*steps, parsed=self.TWO), *steps), [EPIC_BUILDING, *starts_step(22)])

    def test_the_step_that_is_not_next_is_not_blocked_by_a_dropped_dependency_of_its_own(self):
        three = plan_of(("S1", "none"), ("S2", "none"), ("S3", "S1"))
        steps = (step_issue(21, "S1", three, open=False), step_issue(22, "S2", three), step_issue(23, "S3", three))
        self.assertEqual(run_steps(steps_epic(*steps), *steps), [EPIC_BUILDING, *starts_step(22)])


class MergedStepWithALaterPullRequestTest(unittest.TestCase):
    """A step run published after its pull request merged may have opened a second one: the merged one is the step's."""

    def listed(self, github: FakeGitHub, number: int, pulls: list) -> None:
        params = {"head": f"owner:factory/step-{number}", "state": "all", "per_page": "10"}
        github.answers[(f"{github.repo}/pulls", tuple(sorted(params.items())))] = pulls

    def test_the_closed_step_is_finished_the_next_one_starts_and_the_epic_is_not_blocked(self):
        github = FakeGitHub()
        head = {"ref": "factory/step-21", "sha": "b" * 40, "repo": {"full_name": "owner/name"}}
        first = {"number": 61, "state": "closed", "merged_at": "2026-01-01T10:50:00Z", "head": head,
                 "html_url": "https://github.com/owner/name/pull/61", "node_id": "PR_61"}
        later = {"number": 62, "state": "open", "merged_at": None, "head": head, "draft": True,
                 "html_url": "https://github.com/owner/name/pull/62", "node_id": "PR_62"}
        self.listed(github, 21, [later, first])
        found = snapshot_module._pull_request_of(github, 21, "step")
        two = plan_of(("S1", "none"), ("S2", "S1"))
        steps = (finished(21, "S1", two, pr=found), step_issue(22, "S2", two))

        actions = run_steps(steps_epic(*steps, parsed=two), *steps)

        self.assertEqual(found.number, 61)
        self.assertEqual(actions, [EPIC_BUILDING, *starts_step(22)])
        self.assertNotIn(PostNotice(12, "step-blocked"), actions)


class StepStartsTest(unittest.TestCase):
    def test_the_next_step_starts_with_building_and_a_step_waiting_for_earlier_ones_gets_no_status(self):
        steps = (step_issue(21, "S1"), step_issue(22, "S2", labels=(STEP, BUILDING)), step_issue(23, "S3"))
        self.assertEqual(run_steps(steps_epic(*steps), *steps), [EPIC_BUILDING, *starts_step(21), SetStatus(22, None, (BUILDING,))])

    def test_a_step_record_built_with_a_trigger_that_is_not_the_factorys_step_starts_nothing(self):
        """The snapshot gives a trigger only to counting steps, so these records are built directly with one: the
        step guards (the counting epic, the standing) are what keep each of them from starting, not rule 3."""
        stranger = step_issue(21, "S1", linked=False, author="stranger", trigger="Marfusios")
        unlabelled = step_issue(21, "S1", labels=(), trigger="Marfusios")
        other_epic = step_issue(21, "S1", epic=99, trigger="Marfusios")
        for name, odd in (("created by another account", stranger), ("without the label", unlabelled),
                          ("naming another epic", other_epic)):
            with self.subTest(name=name):
                epic = steps_epic(odd)
                actions = run_steps(epic, odd)
                self.assertFalse(any(isinstance(a, StartJob) for a in actions))
                self.assertFalse(any(getattr(a, "issue", 0) == 21 for a in actions))

    def test_an_open_step_without_the_label_is_open_for_the_order_and_for_done(self):
        taken = step_issue(21, "S1", labels=())
        rest = (step_issue(22, "S2"), step_issue(23, "S3"))
        epic = steps_epic(taken, *rest)
        self.assertEqual(run_steps(epic, taken, *rest), [EPIC_BUILDING])
        closed = (finished(21, "S1"), finished(22, "S2"), step_issue(23, "S3", labels=()))
        self.assertEqual(run_steps(steps_epic(*closed), *closed), [EPIC_BUILDING])

    def test_a_step_whose_identifier_is_not_in_the_plan_does_not_start(self):
        old = plan_of(("S1", "none"), ("S2", "none"), ("S3", "S1"), ("S9", "none"))
        gone = step_issue(21, "S9", old)
        epic = steps_epic(gone)
        actions = run_steps(epic, gone)
        self.assertFalse(any(isinstance(a, StartJob) for a in actions))
        self.assertIsInstance(actions[0], SyncSteps)

    def test_a_started_step_needs_only_the_plan_and_the_gates_to_start_again(self):
        asked = step_issue(22, "S2", labels=(STEP, NEEDS_HUMAN),
                           comments=(stage_comment(3, "step", "needs_input"), comment(4)))
        steps = (in_progress(21, "S1"), asked)  # an earlier step is open and the split has a create to make
        epic = steps_epic(*steps)
        actions = run_steps(epic, *steps)
        self.assertIsInstance(actions[0], SyncSteps)
        self.assertEqual(actions[1:], [EPIC_BUILDING, SetStatus(22, BUILDING, (NEEDS_HUMAN,)), StartJob(22, "demo", "step")])

    def test_a_step_that_started_and_is_no_longer_in_the_plan_does_not_start_again(self):
        old = plan_of(("S1", "none"), ("S2", "none"))
        keep = plan_of(("S1", "none"))
        removed = step_issue(22, "S2", old, labels=(STEP, NEEDS_HUMAN),
                             comments=(stage_comment(3, "step", "needs_input"), digest_notice(4, "step-changed", plan.REMOVED), comment(5)))
        steps = (finished(21, "S1", old), removed)
        epic = steps_epic(*steps, parsed=keep)
        self.assertEqual(run_steps(epic, *steps), [EPIC_BUILDING])

    def test_a_pause_on_the_step_or_its_epic_a_halt_and_a_live_job_queue_the_step(self):
        steps = three_steps()
        epic = steps_epic(*steps)
        paused_step = (step_issue(21, "S1", labels=(STEP, PAUSE)), *steps[1:])
        self.assertEqual(run_steps(steps_epic(*paused_step), *paused_step), [EPIC_BUILDING, SetStatus(21, QUEUED, ())])
        self.assertEqual(run_steps(epic, *steps, halted=True), [EPIC_BUILDING, SetStatus(21, QUEUED, ())])
        running = [JobView("j", 13, "running")]
        self.assertEqual(run_steps(epic, *steps, issue(13), jobs=running),
                         [EPIC_BUILDING, SetStatus(13, BUILDING, ()), SetStatus(21, QUEUED, ())])

    def test_a_usage_limit_ahead_queues_the_step(self):
        waiting = with_marker(13, "usage_limit", retry_at=FUTURE)
        steps = three_steps()
        self.assertEqual(run_steps(steps_epic(*steps), *steps, waiting),
                         [EPIC_BUILDING, SetStatus(13, QUEUED, ()), SetStatus(21, QUEUED, ())])

    def test_a_job_that_is_settling_queues_the_step_and_the_step_with_the_job_does_nothing(self):
        steps = three_steps()
        closed = JobView(f"{JOB_AT}-step-21-0a1b2c3d", 21, "closed")
        self.assertEqual(run_steps(steps_epic(*steps), *steps, jobs=[closed]), [EPIC_BUILDING])
        self.assertEqual(run_steps(steps_epic(*steps), *steps, issue(30), jobs=[closed]), [EPIC_BUILDING, SetStatus(30, QUEUED, ())])

    def test_the_epics_app_is_the_steps_app(self):
        steps = three_steps()
        epic = steps_epic(*steps, form="### App\n\nbeta\n")
        self.assertEqual(run_steps(epic, *steps, apps=("alpha", "beta"))[-1], StartJob(21, "beta", "step"))

    def test_a_step_and_other_units_compete_lowest_number_first(self):
        steps = three_steps()
        epic = steps_epic(*steps)
        self.assertEqual(run_steps(issue(11), epic, *steps), [SetStatus(11, BUILDING, ()), StartJob(11, "demo"), EPIC_BUILDING, SetStatus(21, QUEUED, ())])
        self.assertEqual(run_steps(epic, *steps, issue(30)), [EPIC_BUILDING, *starts_step(21), SetStatus(30, QUEUED, ())])
        design = epic_issue(5)
        self.assertEqual(run_steps(design, epic, *steps), [SetStatus(5, DESIGN_STATUS, ()), StartJob(5, "demo", "design"), EPIC_BUILDING, SetStatus(21, QUEUED, ())])

    def test_the_jobs_of_a_step_are_published_shown_and_settled_as_for_any_unit(self):
        steps = three_steps()
        epic = steps_epic(*steps)
        self.assertEqual(run_steps(epic, *steps, jobs=[JobView("j", 21, "finished", 12)]), [EPIC_BUILDING, PublishRun("j", 21)])
        self.assertEqual(run_steps(epic, *steps, jobs=[JobView("j", 21, "running", 12)]), [EPIC_BUILDING, SetStatus(21, BUILDING, ())])


class StepChangedTest(unittest.TestCase):
    NEW = plan_of(("S1", "none"), criterion="Changed.")
    OLD_DIGEST = PLAN1.step("S1").digest
    NEW_DIGEST = NEW.step("S1").digest

    def epic_of(self, step: Issue, parsed: plan.Plan | None = None, **options) -> Issue:
        return steps_epic(step, parsed=parsed or self.NEW, **options)

    def started(self, *comments: Comment, labels=(STEP, BUILDING), **options) -> Issue:
        return in_progress(21, "S1", PLAN1, *comments, labels=labels, **options)

    def test_a_started_step_whose_text_changed_gets_the_notice_with_its_new_digest(self):
        step = self.started()
        expected = [EPIC_BUILDING, PostNotice(21, "step-changed", self.NEW_DIGEST), SetStatus(21, NEEDS_HUMAN, (BUILDING,))]
        self.assertEqual(run_steps(self.epic_of(step), step), expected)

    def test_the_notice_is_posted_once_for_a_digest_wherever_it_stands_in_the_stream(self):
        notice = digest_notice(4, "step-changed", self.NEW_DIGEST)
        step = self.started(notice, labels=(STEP, NEEDS_HUMAN))
        self.assertEqual(run_steps(self.epic_of(step), step), [EPIC_BUILDING])
        after_a_run = self.started(notice, comment(5), stage_comment(6, "step"), labels=(STEP, NEEDS_HUMAN))
        self.assertEqual(run_steps(self.epic_of(after_a_run), after_a_run),
                         [EPIC_BUILDING, SetStatus(21, BUILDING, (NEEDS_HUMAN,))])

    def test_a_later_digest_gets_a_notice_again(self):
        old_notice = digest_notice(4, "step-changed", "b" * 64)
        step = self.started(old_notice, stage_comment(6, "step"), labels=(STEP, NEEDS_HUMAN))
        actions = run_steps(self.epic_of(step), step)
        self.assertIn(PostNotice(21, "step-changed", self.NEW_DIGEST), actions)

    def test_text_that_went_on_to_b_and_back_to_a_is_not_waited_for_and_the_step_goes_on(self):
        """The notice for B no longer names the plan's digest, which is the one the body was written from."""
        notice = digest_notice(4, "step-changed", self.NEW_DIGEST)
        step = self.started(notice, labels=(STEP, NEEDS_HUMAN))
        self.assertEqual(run_steps(steps_epic(step, parsed=PLAN1), step),
                         [EPIC_BUILDING, SetStatus(21, BUILDING, (NEEDS_HUMAN,))])

    def test_text_back_to_a_hands_over_passing_checks_and_reads_a_reply_as_before_the_notice_was_posted(self):
        notice = digest_notice(4, "step-changed", self.NEW_DIGEST)
        passed = self.started(notice, labels=(STEP, NEEDS_HUMAN), pr=checks_pull("passed"))
        self.assertEqual(run_steps(steps_epic(passed, parsed=PLAN1), passed), [EPIC_BUILDING, HandOff(21)])
        failed = self.started(notice, labels=(STEP, BUILDING), pr=checks_pull("failed"))
        self.assertEqual(run_steps(steps_epic(failed, parsed=PLAN1), failed),
                         [EPIC_BUILDING, StartJob(21, "demo", "fix", 1)])

    def test_text_that_went_on_from_b_to_c_looks_through_the_notice_for_b_and_is_told_once_for_c(self):
        third = plan_of(("S1", "none"), criterion="A third text.")
        for_b = digest_notice(4, "step-changed", self.NEW_DIGEST)
        step = self.started(for_b, labels=(STEP, NEEDS_HUMAN))
        self.assertEqual(run_steps(steps_epic(step, parsed=third), step),
                         [EPIC_BUILDING, PostNotice(21, "step-changed", third.step("S1").digest)])
        answered = self.started(for_b, comment(5), labels=(STEP, NEEDS_HUMAN))
        self.assertIn(PostNotice(21, "step-changed", third.step("S1").digest),
                      run_steps(steps_epic(answered, parsed=third), answered))
        for_c = digest_notice(5, "step-changed", third.step("S1").digest)
        told = self.started(for_b, for_c, labels=(STEP, NEEDS_HUMAN))
        self.assertEqual(run_steps(steps_epic(told, parsed=third), told), [EPIC_BUILDING])

    def test_a_trusted_reply_after_the_notice_for_the_current_text_starts_step_again(self):
        notice = digest_notice(4, "step-changed", self.NEW_DIGEST)
        step = self.started(notice, comment(5), labels=(STEP, NEEDS_HUMAN))
        self.assertEqual(run_steps(self.epic_of(step), step),
                         [EPIC_BUILDING, SetStatus(21, BUILDING, (NEEDS_HUMAN,)), StartJob(21, "demo", "step")])

    def test_a_trusted_reply_after_the_notice_starts_step_again(self):
        notice = digest_notice(4, "step-changed", self.NEW_DIGEST)
        step = self.started(notice, comment(5), labels=(STEP, NEEDS_HUMAN))
        self.assertEqual(run_steps(self.epic_of(step), step), [EPIC_BUILDING, SetStatus(21, BUILDING, (NEEDS_HUMAN,)), StartJob(21, "demo", "step")])

    def test_a_step_removed_from_the_plan_gets_the_notice_with_the_removed_digest_and_never_starts_again(self):
        old = plan_of(("S1", "none"), ("S2", "none"))
        keep = plan_of(("S1", "none"))
        first = finished(21, "S1", old)
        removed = in_progress(22, "S2", old)
        epic = steps_epic(first, removed, parsed=keep)
        expected = [EPIC_BUILDING, PostNotice(22, "step-changed", plan.REMOVED), SetStatus(22, NEEDS_HUMAN, (BUILDING,))]
        self.assertEqual(run_steps(epic, first, removed), expected)

    def test_a_started_step_whose_text_did_not_change_gets_no_notice(self):
        step = in_progress(21, "S1", PLAN1)
        epic = steps_epic(step, parsed=PLAN1)
        self.assertEqual(run_steps(epic, step), [EPIC_BUILDING])

    def test_a_finished_or_closed_step_is_left_alone(self):
        for step in (finished(21, "S1", PLAN1), step_issue(21, "S1", PLAN1, open=False)):
            with self.subTest(open=step.open):
                actions = run_steps(self.epic_of(step), step)
                self.assertFalse(any(isinstance(a, PostNotice) and a.key == "step-changed" for a in actions))

    def test_a_merged_pull_request_shows_done_before_the_text_is_compared(self):
        step = self.started(pr=merged(40, "2026-01-01T10:50:00Z"))
        actions = run_steps(self.epic_of(step), step)
        self.assertIn(SetStatus(21, DONE, (BUILDING,)), actions)
        self.assertFalse(any(isinstance(a, PostNotice) for a in actions))

    def test_a_not_started_step_whose_text_changed_is_rewritten_and_not_noticed(self):
        step = step_issue(21, "S1", PLAN1)
        epic = self.epic_of(step)
        actions = run_steps(epic, step)
        self.assertEqual(actions[0], SyncSteps(12, DIGEST, (Write("rewrite", "S1", 21, *write_text(self.NEW, "S1")),)))
        self.assertFalse(any(isinstance(a, PostNotice) for a in actions))

    def test_a_plan_that_cannot_be_used_makes_no_step_look_removed(self):
        step = self.started()
        for documents in (docs(plan.parse("not a plan", epic=12)), None, EpicDocuments(MAIN, "", None, "")):
            with self.subTest(documents=documents):
                actions = run_steps(steps_epic(step, documents=documents), step)
                self.assertFalse(any(isinstance(a, PostNotice) and a.key == "step-changed" for a in actions))


class StepLifeTest(unittest.TestCase):
    """A step's pull request has the life plan 3 gave pull requests, read in the step's own stream."""

    def epic_and(self, step: Issue, parsed: plan.Plan = PLAN1) -> list:
        return run_steps(steps_epic(step, parsed=parsed), step)

    def step(self, *comments: Comment, pr: PullRequest | None, labels=(STEP, BUILDING)) -> Issue:
        return in_progress(21, "S1", PLAN1, *comments, labels=labels, pr=pr)

    def test_a_failed_check_starts_a_fix_run_at_round_one_and_then_the_next_round(self):
        failed = checks_pull("failed")
        step = self.step(pr=failed)
        self.assertEqual(self.epic_and(step), [EPIC_BUILDING, StartJob(21, "demo", "fix", 1)])
        later = self.step(stage_comment(4, "fix", round=2), pr=failed)
        self.assertEqual(self.epic_and(later), [EPIC_BUILDING, StartJob(21, "demo", "fix", 3)])

    def test_the_last_round_gives_the_notice_and_a_retry_starts_it_again(self):
        failed = checks_pull("failed")
        step = self.step(stage_comment(4, "fix", round=3), pr=failed)
        self.assertEqual(self.epic_and(step), [EPIC_BUILDING, PostNotice(21, "fix-rounds-exhausted"), SetStatus(21, NEEDS_HUMAN, (BUILDING,))])
        retried = self.step(stage_comment(4, "fix", round=3), notice_comment(5, "fix-rounds-exhausted"), comment(6, "/factory retry"), pr=failed)
        self.assertEqual(self.epic_and(retried), [EPIC_BUILDING, StartJob(21, "demo", "fix", 1)])

    def test_a_retry_of_a_failed_fix_run_reads_the_checks_first(self):
        history = (stage_comment(4, "fix", "failed", round=1), comment(5, "/factory retry"))
        waiting = (STEP, NEEDS_HUMAN)
        back_to_building = SetStatus(21, BUILDING, (NEEDS_HUMAN,))
        passed = self.step(*history, pr=checks_pull("passed"), labels=waiting)
        self.assertEqual(self.epic_and(passed), [EPIC_BUILDING, back_to_building, HandOff(21)])
        pending = self.step(*history, pr=checks_pull("pending"), labels=waiting)
        self.assertEqual(self.epic_and(pending), [EPIC_BUILDING, back_to_building])
        failed = self.step(*history, pr=checks_pull("failed"), labels=waiting)
        self.assertEqual(self.epic_and(failed), [EPIC_BUILDING, back_to_building, StartJob(21, "demo", "fix", 1)])

    def test_passing_checks_hand_the_pull_request_over_once(self):
        passed = checks_pull("passed")
        self.assertEqual(self.epic_and(self.step(pr=passed)), [EPIC_BUILDING, HandOff(21)])
        handed = self.step(handoff_comment(4), pr=passed)
        self.assertEqual(self.epic_and(handed), [EPIC_BUILDING])

    def test_a_review_after_the_hand_off_starts_a_revise_run(self):
        asked = dataclasses.replace(checks_pull("passed"), reviews=(review("changes_requested", at=LATER),))
        step = self.step(handoff_comment(4), pr=asked)
        self.assertEqual(self.epic_and(step), [EPIC_BUILDING, StartJob(21, "demo", "revise")])

    def test_a_question_waits_for_a_trusted_reply_and_the_reply_starts_step_again(self):
        asked = step_issue(21, "S1", PLAN1, comments=(stage_comment(3, "step", "needs_input"),), labels=(STEP, NEEDS_HUMAN))
        self.assertEqual(self.epic_and(asked), [EPIC_BUILDING])
        stranger = dataclasses.replace(asked, comments=(*asked.comments, comment(4, "hi", author="stranger")))
        self.assertEqual(self.epic_and(stranger), [EPIC_BUILDING])
        answered = dataclasses.replace(asked, comments=(*asked.comments, comment(4)))
        self.assertEqual(self.epic_and(answered), [EPIC_BUILDING, SetStatus(21, BUILDING, (NEEDS_HUMAN,)), StartJob(21, "demo", "step")])

    def test_a_failure_waits_for_a_retry_which_starts_step_again(self):
        failed = step_issue(21, "S1", PLAN1, comments=(stage_comment(3, "step", "failed"),), labels=(STEP, NEEDS_HUMAN))
        self.assertEqual(self.epic_and(failed), [EPIC_BUILDING])
        retried = dataclasses.replace(failed, comments=(*failed.comments, comment(4, "/factory retry")))
        self.assertEqual(self.epic_and(retried), [EPIC_BUILDING, SetStatus(21, BUILDING, (NEEDS_HUMAN,)), StartJob(21, "demo", "step")])

    def test_a_usage_limit_waits_for_its_time_and_then_starts_step(self):
        later = step_issue(21, "S1", PLAN1, comments=(stage_comment(3, "step", "usage_limit", retry_at=FUTURE),), labels=(STEP, QUEUED))
        self.assertEqual(self.epic_and(later), [EPIC_BUILDING])
        due = step_issue(21, "S1", PLAN1, comments=(stage_comment(3, "step", "usage_limit", retry_at=PAST),), labels=(STEP, QUEUED))
        self.assertEqual(self.epic_and(due), [EPIC_BUILDING, SetStatus(21, BUILDING, (QUEUED,)), StartJob(21, "demo", "step")])

    def test_a_step_that_ran_without_a_pull_request_and_whose_run_ended_done_does_nothing(self):
        step = step_issue(21, "S1", PLAN1, comments=(stage_comment(3, "step"),), labels=(STEP, BUILDING))
        self.assertEqual(self.epic_and(step), [EPIC_BUILDING])

    def test_a_closed_pull_request_gets_the_notice_and_a_retry_starts_step_again(self):
        closed = dataclasses.replace(checks_pull("pending"), open=False)
        step = self.step(pr=closed)
        self.assertEqual(self.epic_and(step), [EPIC_BUILDING, PostNotice(21, "pr-closed"), SetStatus(21, NEEDS_HUMAN, (BUILDING,))])

    def test_a_step_issue_has_no_untrusted_author_row(self):
        closed = dataclasses.replace(checks_pull("pending"), open=False)
        step = step_issue(21, "S1", PLAN1, pr=closed, labels=(STEP, BUILDING))
        self.assertEqual(step.author, BOT.login)
        actions = self.epic_and(step)
        self.assertFalse(any(isinstance(a, PostNotice) and a.key == "untrusted-author" for a in actions))
        self.assertEqual(actions, [EPIC_BUILDING, StartJob(21, "demo", "step")])

    def test_a_started_step_waiting_on_the_pull_requests_checks_does_nothing(self):
        self.assertEqual(self.epic_and(self.step(pr=checks_pull("pending"))), [EPIC_BUILDING])


class ClosedStepIssueTest(unittest.TestCase):
    def test_a_counting_closed_step_follows_its_pull_request(self):
        merged_one = finished(21, "S1", labels=(STEP, BUILDING))
        dropped = step_issue(22, "S2", open=False, labels=(STEP, BUILDING))
        rest = step_issue(23, "S3", open=False, labels=(STEP, DONE), pr=merged(44, "2026-01-01T10:50:00Z"))
        steps = (merged_one, dropped, rest)
        actions = run_steps(steps_epic(*steps), *steps)
        self.assertIn(SetStatus(21, DONE, (BUILDING,)), actions)
        self.assertIn(SetStatus(22, None, (BUILDING,)), actions)
        self.assertNotIn(SetStatus(23, DONE, ()), actions)

    def test_a_closed_step_that_does_not_count_gets_no_action(self):
        epic = steps_epic()
        alone = run_steps(epic)
        labels = (STEP, BUILDING)
        odd = {
            "another account's": step_issue(21, "S1", open=False, labels=labels, linked=False, author="stranger"),
            "another epic's": step_issue(21, "S1", open=False, labels=labels, epic=99),
            "not listed by its epic": step_issue(21, "S1", open=False, labels=labels, pr=merged(40, "2026-01-01T10:50:00Z")),
        }
        for name, step in odd.items():
            with self.subTest(name=name):
                self.assertEqual(run_steps(epic, step), alone)


class JobsOfStepsTest(unittest.TestCase):
    def unreadable_epic(self, **options) -> Issue:
        return dataclasses.replace(epic_issue(12, trigger=None, **options), unreadable=True, epic=None)

    def test_a_queued_or_finished_step_job_stays_while_its_epic_is_unreadable(self):
        for state in ("queued", "finished", "running"):
            with self.subTest(state=state):
                job = JobView("j", 21, state, epic=12)
                self.assertEqual(run_steps(self.unreadable_epic(), jobs=[job]), [])

    def test_a_closed_or_unlabelled_epic_still_loses_the_jobs_of_its_steps(self):
        job = JobView("j", 21, "queued", epic=12)
        self.assertEqual(run_steps(epic_issue(12, open=False), jobs=[job]), [CloseJob("j", CLOSE_REASON)])
        self.assertEqual(run_steps(jobs=[job]), [CloseJob("j", CLOSE_REASON)])
        self.assertEqual(run_steps(epic_issue(12, trigger="stranger"), jobs=[job]), [CloseJob("j", CLOSE_REASON)])

    def test_another_epics_unreadability_keeps_nothing_and_a_job_without_an_epic_is_closed_as_before(self):
        other = dataclasses.replace(epic_issue(13, trigger=None), unreadable=True, epic=None)
        self.assertEqual(run_steps(other, jobs=[JobView("j", 21, "queued", epic=12)]), [CloseJob("j", CLOSE_REASON)])
        self.assertEqual(run_steps(self.unreadable_epic(), jobs=[JobView("j", 21, "queued")]), [CloseJob("j", CLOSE_REASON)])

    def test_a_job_view_names_no_epic_unless_told(self):
        self.assertEqual(JobView("j", 21, "queued").epic, 0)

    def test_the_jobs_of_a_step_issue_that_does_not_count_are_closed_by_rule_one(self):
        """Its marker names an epic that does not list it (or none the snapshot holds): it has no rows."""
        unlisted, queued = step_issue(21, "S1"), step_issue(22, "S2")
        elsewhere = step_issue(23, "S3", epic=99)
        jobs = [JobView("j1", 21, "finished", 12), JobView("j2", 22, "queued", 12), JobView("j3", 23, "queued", 99)]
        actions = run_steps(steps_epic(), unlisted, queued, elsewhere, jobs=jobs)
        self.assertEqual([a for a in actions if not isinstance(a, SyncSteps)],
                         [CloseJob("j1", CLOSE_REASON), CloseJob("j2", CLOSE_REASON), CloseJob("j3", CLOSE_REASON),
                          EPIC_BUILDING])

    def test_the_jobs_of_a_step_issue_its_epic_lists_stay(self):
        steps = three_steps()
        jobs = [JobView("j1", 21, "finished", 12), JobView("j2", 22, "queued", 12)]
        actions = run_steps(steps_epic(*steps), *steps, jobs=jobs)
        self.assertIn(PublishRun("j1", 21), actions)
        self.assertFalse(any(isinstance(a, CloseJob) for a in actions))


def only_12(actions: list) -> list:
    return [action for action in actions if getattr(action, "issue", 0) == 12]


class UsageLimitReadTest(unittest.TestCase):
    """The limit that holds every start is the newest run marker of an open trusted issue's whole stream."""

    def limited_step(self, *later: Comment) -> Issue:
        limit = stage_comment(4, "step", "usage_limit", retry_at=FUTURE)
        return in_progress(21, "S1", PLAN1, limit, *later, labels=(STEP, QUEUED))

    def test_a_notice_of_a_step_after_a_limit_does_not_lift_it(self):
        """S1's change merges and `step-changed` is posted on its issue; a small change must still wait."""
        changed = plan_of(("S1", "none"), criterion="Changed.")
        notice = digest_notice(5, "step-changed", changed.step("S1").digest)
        step = self.limited_step(notice)
        actions = run_steps(steps_epic(step, parsed=changed), step, issue(30))
        self.assertNotIn(StartJob(30, "demo"), actions)
        self.assertIn(SetStatus(30, QUEUED, ()), actions)

    def test_the_other_issue_starts_once_the_time_has_come(self):
        changed = plan_of(("S1", "none"), criterion="Changed.")
        notice = digest_notice(5, "step-changed", changed.step("S1").digest)
        limit = stage_comment(4, "step", "usage_limit", retry_at=PAST)
        step = in_progress(21, "S1", PLAN1, limit, notice, labels=(STEP, NEEDS_HUMAN))
        actions = run_steps(steps_epic(step, parsed=changed), step, issue(30))
        self.assertIn(StartJob(30, "demo"), actions)

    def test_the_other_notices_and_the_summary_after_a_limit_do_not_lift_it_either(self):
        for key in ("needs-app", "plan-invalid", "step-blocked", "untrusted-author", "pr-closed"):
            with self.subTest(key=key):
                waiting = issue(11, comments=(marker_comment(3, "usage_limit", retry_at=FUTURE), notice_comment(4, key)))
                self.assertEqual(only_12(run(waiting, issue(12))), [SetStatus(12, QUEUED, ())])
        summary = bot_comment(4, compose.epic_summary((compose.SummaryEntry("S1", "T", 21, 40, True),)))
        held = issue(11, comments=(marker_comment(3, "usage_limit", retry_at=FUTURE), summary))
        self.assertEqual(only_12(run(held, issue(12))), [SetStatus(12, QUEUED, ())])

    def test_a_needs_app_notice_after_a_limit_on_an_epic_does_not_lift_it(self):
        limited = dataclasses.replace(stage_comment(3, "design", "usage_limit", retry_at=FUTURE), created_at=BEFORE)
        asked = dataclasses.replace(notice_comment(4, "needs-app"), created_at=LATER)
        epic = epic_issue(5, comments=(limited, asked))
        actions = run(epic, issue(12))
        self.assertNotIn(StartJob(12, "demo"), actions)
        self.assertIn(SetStatus(12, QUEUED, ()), actions)

    def test_a_marker_of_an_unknown_kind_after_a_limit_is_skipped_too(self):
        odd = odd_marker_comment(4, {"kind": "something-else", "outcome": "done"})
        waiting = issue(11, comments=(marker_comment(3, "usage_limit", retry_at=FUTURE), odd))
        self.assertEqual(only_12(run(waiting, issue(12))), [SetStatus(12, QUEUED, ())])

    def test_a_newer_run_marker_with_another_outcome_lifts_the_limit(self):
        for outcome in ("done", "failed", "needs_input"):
            with self.subTest(outcome=outcome):
                lifted = issue(11, comments=(marker_comment(3, "usage_limit", retry_at=FUTURE),
                                             marker_comment(4, outcome)))
                self.assertIn(StartJob(12, "demo"), run(lifted, issue(12)))

    def test_a_newer_limit_that_has_passed_lifts_an_older_one_that_was_ahead(self):
        lifted = issue(11, comments=(marker_comment(3, "usage_limit", retry_at=FUTURE),
                                     marker_comment(4, "usage_limit", retry_at=PAST)))
        self.assertIn(StartJob(11, "demo"), run(lifted, issue(12)))  # nothing holds it: issue 11 resumes itself


class StepsComputedOnceTest(unittest.TestCase):
    def test_an_epics_steps_are_read_once_per_decision_not_once_per_step_issue(self):
        five = plan_of(*((f"S{n}", "none") for n in range(1, 6)))
        steps = tuple(step_issue(20 + n, f"S{n}", five) for n in range(1, 6))
        epic = steps_epic(*steps, parsed=five)
        with mock.patch.object(compose, "step_body", wraps=compose.step_body) as built:
            actions = run_steps(epic, *steps)
        self.assertEqual(actions[0], EPIC_BUILDING)
        self.assertGreater(built.call_count, 0)
        self.assertLessEqual(built.call_count, 2 * 5)


class StepsEpicReadByTheRevisePathTest(unittest.TestCase):
    """`reviews_to_answer` and `revise_instruction` give an epic in its steps phase what its view gives.

    That is harmless: the snapshot gives such an epic no pull request of its own, and `decide` starts no revise run
    for an epic without one, so neither function is asked about it in a real poll. The test pins what they say.
    """

    def epic(self) -> Issue:
        before = dataclasses.replace(comment(3, "/factory revise from the design"), created_at=BEFORE)
        after = comment(4, "/factory revise from the steps phase")
        asked = review("changes_requested", at=STEPS_LATER)
        old = review("changes_requested", at=BEFORE, id=2)
        epic = steps_epic(comments=(after,), earlier=(before,))
        return dataclasses.replace(epic, pull_request=checks_pull("passed", reviews=(old, asked)))

    def test_the_instruction_is_the_newest_one_of_the_steps_phases_view(self):
        self.assertEqual(revise_instruction(self.epic(), CONFIG, BOT), "from the steps phase")

    def test_the_reviews_are_those_of_an_open_pull_request_without_a_done_revise_run_in_the_view(self):
        self.assertEqual([r.id for r in reviews_to_answer(self.epic(), CONFIG, BOT)], [2, 1])

    def test_an_epic_in_the_steps_phase_starts_no_revise_run(self):
        actions = run_steps(self.epic())
        self.assertFalse(any(isinstance(a, StartJob) and a.stage == "revise" for a in actions))


class StepActionsTest(unittest.TestCase):
    def test_describe_is_one_plain_line(self):
        sync = SyncSteps(12, DIGEST, (Write("create", "S1"), Write("checklist")))
        self.assertEqual(sync.describe(), "issue #12: sync the step issues with the plan (2 writes)")
        one = SyncSteps(12, DIGEST, (Write("checklist"),))
        self.assertEqual(one.describe(), "issue #12: sync the step issues with the plan (1 write)")
        finish = FinishEpic(12, (compose.SummaryEntry("S1", "@someone\nTitle", 21, 40, True),))
        self.assertEqual(finish.describe(), "issue #12: post the epic's summary")
        notice = PostNotice(21, "step-changed", DIGEST)
        self.assertEqual(notice.describe(), "issue #21: post the step-changed notice")

    def test_a_notice_has_no_digest_by_default(self):
        self.assertEqual(PostNotice(12, "needs-app").digest, "")


if __name__ == "__main__":
    unittest.main()
