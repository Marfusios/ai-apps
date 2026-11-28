"""Tests for the snapshot of GitHub state."""

import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from factory import config as factory_config
from factory import compose, markers, plan, snapshot
from factory.github_api import GitHubError, RateLimited
from factory.snapshot import Bot
from factory.tests.fakes import FakeGitHub

CONFIG = factory_config.load()
BOT = Bot("mk-factory[bot]", 4242)
OPEN_LIST = {"state": "open", "labels": "factory:fix", "per_page": "100"}
CLOSED_LIST = {
    "state": "closed", "labels": "factory:fix", "sort": "updated", "direction": "desc", "per_page": "30",
}
HALT_LIST = {"state": "open", "labels": "factory:halt", "per_page": "1"}
EPIC_OPEN_LIST = {"state": "open", "labels": "factory:epic", "per_page": "100"}
EPIC_CLOSED_LIST = {
    "state": "closed", "labels": "factory:epic", "sort": "updated", "direction": "desc", "per_page": "30",
}
MAIN = "c" * 40


def key(path: str, params: dict | None = None) -> tuple:
    return (path, tuple(sorted((params or {}).items())))


def issue_json(number: object, *, state: str = "open", labels: tuple = ("factory:fix",), **extra) -> dict:
    entry = {
        "number": number, "title": f"Issue {number}", "body": "text", "user": {"login": "Marfusios"},
        "state": state, "labels": [{"name": name} for name in labels],
    }
    entry.update(extra)
    return entry


def comment_json(comment_id: int, login: str, user_id: int, body: str = "hello") -> dict:
    return {
        "id": comment_id, "user": {"login": login, "id": user_id}, "created_at": f"2026-01-0{comment_id % 9}T00:00:00Z",
        "body": body,
    }


def labeled(actor: str | None, name: str = "factory:fix") -> dict:
    return {"event": "labeled", "actor": {"login": actor} if actor else None, "label": {"name": name}}


HEAD = "a" * 40


def pull_json(
    number: int, *, state: str = "open", merged_at: str | None = None, head: object = HEAD,
    branch: str = "factory/fix-12", repository: str = "owner/name", **extra,
) -> dict:
    entry = {
        "number": number, "state": state, "merged_at": merged_at, "html_url": f"https://example.test/pull/{number}",
        "draft": False, "node_id": f"PR_{number}",
        "head": {"sha": head, "ref": branch, "repo": {"full_name": repository}},
    }
    entry.update(extra)
    return entry


def github_with(
    open_issues: list, closed_issues: list | None = None, *, epics: list | None = None,
    closed_epics: list | None = None,
) -> FakeGitHub:
    """A fake with empty halt list and apps, main's head, and a quiet history for each small change listed.

    The epics, when given, are listed without any history: a test adds what it expects `fetch` to read.
    """
    github = FakeGitHub()
    repo = github.repo
    github.answers[key(f"{repo}/issues", OPEN_LIST)] = open_issues
    github.answers[key(f"{repo}/issues", CLOSED_LIST)] = closed_issues or []
    github.answers[key(f"{repo}/issues", EPIC_OPEN_LIST)] = epics or []
    github.answers[key(f"{repo}/issues", EPIC_CLOSED_LIST)] = closed_epics or []
    github.answers[key(f"{repo}/git/ref/heads/main")] = {"object": {"sha": MAIN}}
    github.answers[key(f"{repo}/issues", HALT_LIST)] = []
    github.answers[key(f"{repo}/contents/apps")] = []
    for entry in [*open_issues, *(closed_issues or [])]:
        if isinstance(entry, dict) and isinstance(entry.get("number"), int):
            add_history(github, entry["number"])
    return github


def add_history(
    github: FakeGitHub, number: int, *, events: list | None = None, comments: list | None = None, pulls: list | None = None
) -> None:
    repo = github.repo
    github.answers[key(f"{repo}/issues/{number}/events", {"per_page": "100"})] = events or []
    github.answers[key(f"{repo}/issues/{number}/comments", {"per_page": "100"})] = comments or []
    head = {"head": f"owner:factory/fix-{number}", "state": "all", "per_page": "10"}
    github.answers[key(f"{repo}/pulls", head)] = pulls or []
    add_open_pull_details(github, pulls)


def add_open_pull_details(github: FakeGitHub, pulls: list | None) -> None:
    for pull in _objects_of(pulls):
        if pull.get("state") == "open" and isinstance(pull.get("number"), int):
            add_pull_details(github, pull["number"], pull.get("head"))


def _objects_of(items: list | None) -> list[dict]:
    return [item for item in items or [] if isinstance(item, dict)]


def add_pull_details(
    github: FakeGitHub, pull: int, head: object, *, checks: list | None = None, comments: list | None = None,
    reviews: list | None = None, total_count: int | None = None, check_runs: bool = True,
) -> None:
    """Quiet answers for what `fetch` reads about an open pull request, and check runs unless `check_runs` is off."""
    repo = github.repo
    github.answers[key(f"{repo}/issues/{pull}/comments", {"per_page": "100"})] = comments or []
    github.answers[key(f"{repo}/pulls/{pull}/reviews", {"per_page": "100"})] = reviews or []
    sha = head.get("sha") if isinstance(head, dict) else None
    if check_runs and isinstance(sha, str):
        github.answers[key(f"{repo}/commits/{sha}/check-runs", {"per_page": "100"})] = {
            "total_count": len(checks or []) if total_count is None else total_count, "check_runs": checks or [],
        }


class FetchTest(unittest.TestCase):
    def test_fetch_builds_issues_with_trigger_comments_and_pull_request(self) -> None:
        github = github_with([issue_json(12, title="Fix it", body="details", labels=("factory:fix", "status:working"))])
        add_history(
            github, 12,
            events=[labeled("Marfusios")],
            comments=[comment_json(7, "someone", 1, "first"), comment_json(8, BOT.login, BOT.user_id, "second")],
            pulls=[pull_json(30, state="closed"), pull_json(31, state="open")],
        )

        result = snapshot.fetch(github, CONFIG, BOT)

        self.assertEqual(len(result.issues), 1)
        issue = result.issues[0]
        self.assertEqual((issue.number, issue.title, issue.body, issue.author, issue.open), (12, "Fix it", "details", "Marfusios", True))
        self.assertEqual(issue.labels, ("factory:fix", "status:working"))
        self.assertEqual(issue.trigger_actor, "Marfusios")
        self.assertEqual([(c.id, c.author, c.author_id, c.body) for c in issue.comments],
                         [(7, "someone", 1, "first"), (8, BOT.login, BOT.user_id, "second")])
        self.assertEqual(issue.pull_request, snapshot.PullRequest(
            31, True, False, "https://example.test/pull/31", False, HEAD, "PR_31", branch="factory/fix-12"))

    def test_the_last_labeled_event_names_the_trigger_actor(self) -> None:
        github = github_with([issue_json(12)])
        add_history(github, 12, events=[
            labeled("outsider"),
            {"event": "unlabeled", "actor": {"login": "outsider"}, "label": {"name": "factory:fix"}},
            labeled("someone-else", "other-label"),
            labeled("Marfusios"),
        ])

        self.assertEqual(snapshot.fetch(github, CONFIG, BOT).issues[0].trigger_actor, "Marfusios")

    def test_a_missing_actor_or_no_labeled_event_leaves_no_trigger_actor(self) -> None:
        github = github_with([issue_json(12), issue_json(13)])
        add_history(github, 12, events=[labeled(None)])
        add_history(github, 13, events=[{"event": "closed", "actor": {"login": "x"}}])

        issues = snapshot.fetch(github, CONFIG, BOT).issues

        self.assertEqual([i.trigger_actor for i in issues], [None, None])

    def test_comments_are_sorted_by_id_whatever_the_api_order(self) -> None:
        github = github_with([issue_json(12)])
        add_history(github, 12, comments=[comment_json(9, "a", 1), comment_json(3, "b", 2), comment_json(5, "c", 3)])

        self.assertEqual([c.id for c in snapshot.fetch(github, CONFIG, BOT).issues[0].comments], [3, 5, 9])

    def test_pull_requests_in_the_issue_list_are_dropped(self) -> None:
        github = github_with([issue_json(12), issue_json(13, pull_request={"url": "x"})])

        self.assertEqual([i.number for i in snapshot.fetch(github, CONFIG, BOT).issues], [12])

    def test_a_merged_pull_request_is_closed_and_merged(self) -> None:
        github = github_with([issue_json(12)])
        add_history(github, 12, pulls=[pull_json(40, state="closed", merged_at="2026-01-01T00:00:00Z")])

        pull = snapshot.fetch(github, CONFIG, BOT).issues[0].pull_request

        self.assertEqual((pull.open, pull.merged), (False, True))

    def test_closed_issues_are_kept_only_while_they_carry_an_unfinished_status(self) -> None:
        closed = [
            issue_json(20, state="closed", labels=("factory:fix", "status:failed")),
            issue_json(21, state="closed", labels=("factory:fix", "status:done")),
            issue_json(22, state="closed", labels=("factory:fix",)),
            issue_json(23, state="closed", labels=("factory:fix", "status:done", "status:working")),
            issue_json(24, state="closed", labels=("factory:fix", "status:failed"), pull_request={"url": "x"}),
        ]
        github = github_with([], closed)
        add_history(github, 20, pulls=[pull_json(50, state="closed", branch="factory/fix-20")])
        for number in (20, 23):  # a request for events or comments of a closed issue now fails the test
            del github.answers[key(f"{github.repo}/issues/{number}/events", {"per_page": "100"})]
            del github.answers[key(f"{github.repo}/issues/{number}/comments", {"per_page": "100"})]

        result = snapshot.fetch(github, CONFIG, BOT)

        self.assertEqual([i.number for i in result.issues], [20, 23])
        kept = result.issues[0]
        self.assertEqual((kept.open, kept.trigger_actor, kept.comments), (False, None, ()))
        self.assertEqual(kept.pull_request, snapshot.PullRequest(
            50, False, False, "https://example.test/pull/50", False, HEAD, "PR_50", branch="factory/fix-20"))

    def test_halted_and_apps(self) -> None:
        github = github_with([])
        github.answers[key(f"{github.repo}/issues", HALT_LIST)] = [issue_json(1, labels=("factory:halt",))]
        github.answers[key(f"{github.repo}/contents/apps")] = [
            {"name": "zeta", "type": "dir"}, {"name": "README.md", "type": "file"}, {"name": "alpha", "type": "dir"},
        ]

        result = snapshot.fetch(github, CONFIG, BOT)

        self.assertTrue(result.halted)
        self.assertEqual(result.apps, ("alpha", "zeta"))

    def test_an_answer_that_is_not_a_list_halts(self) -> None:
        github = github_with([])
        github.answers[key(f"{github.repo}/issues", HALT_LIST)] = {"message": "odd"}

        self.assertTrue(snapshot.fetch(github, CONFIG, BOT).halted)

    def test_the_same_issue_twice_in_the_open_list_gives_one_issue(self) -> None:
        github = github_with([issue_json(12, title="first"), issue_json(12, title="second")])

        issues = snapshot.fetch(github, CONFIG, BOT).issues

        self.assertEqual([(i.number, i.title) for i in issues], [(12, "first")])

    def test_an_issue_in_both_lists_is_one_open_issue_with_its_history(self) -> None:
        github = github_with(
            [issue_json(12, labels=("factory:fix", "status:working"))],
            [issue_json(12, state="closed", labels=("factory:fix", "status:failed"))],
        )
        add_history(github, 12, events=[labeled("Marfusios")], comments=[comment_json(3, "a", 1)])

        issues = snapshot.fetch(github, CONFIG, BOT).issues

        self.assertEqual(len(issues), 1)
        self.assertEqual((issues[0].open, issues[0].trigger_actor, len(issues[0].comments)), (True, "Marfusios", 1))

    def test_openness_comes_from_the_list_not_the_state_field(self) -> None:
        entry = issue_json(12)
        del entry["state"]
        closed = issue_json(20, state="open", labels=("factory:fix", "status:failed"))
        github = github_with([entry], [closed])

        issues = snapshot.fetch(github, CONFIG, BOT).issues

        self.assertEqual([(i.number, i.open) for i in issues], [(12, True), (20, False)])

    def test_not_halted_when_the_halt_list_is_empty(self) -> None:
        self.assertFalse(snapshot.fetch(github_with([]), CONFIG, BOT).halted)

    def test_a_missing_apps_directory_means_no_apps(self) -> None:
        github = github_with([])
        github.answers[key(f"{github.repo}/contents/apps")] = {"message": "Not Found"}

        self.assertEqual(snapshot.fetch(github, CONFIG, BOT).apps, ())

    def test_an_open_issue_that_cannot_be_read_is_unreadable_and_the_fetch_goes_on(self) -> None:
        reads = {
            "events": ("issues/12/events", {"per_page": "100"}),
            "comments": ("issues/12/comments", {"per_page": "100"}),
            "pull request": ("pulls", {"head": "owner:factory/fix-12", "state": "all", "per_page": "10"}),
        }
        for name, (path, params) in reads.items():
            with self.subTest(name):
                github = github_with([issue_json(12, labels=("factory:fix", "status:building")), issue_json(13)])
                add_history(github, 12, events=[labeled("Marfusios")], comments=[comment_json(3, "Marfusios", 1)],
                            pulls=[pull_json(30)])
                add_history(github, 13, events=[labeled("Marfusios")])
                github.raises[key(f"{github.repo}/{path}", params)] = GitHubError(0, "answered more than 10000000 bytes")

                unreadable, readable = snapshot.fetch(github, CONFIG, BOT).issues

                self.assertEqual((unreadable.number, unreadable.unreadable, unreadable.trigger_actor,
                                  unreadable.comments, unreadable.pull_request), (12, True, None, (), None))
                self.assertEqual((unreadable.labels, unreadable.open), (("factory:fix", "status:building"), True))
                self.assertEqual((readable.number, readable.unreadable, readable.trigger_actor), (13, False, "Marfusios"))

    def test_a_rate_limit_while_reading_one_issue_still_ends_the_fetch(self) -> None:
        github = github_with([issue_json(12)])
        github.raises[key(f"{github.repo}/issues/12/comments", {"per_page": "100"})] = RateLimited(429, "limit", 0.0)

        with self.assertRaises(RateLimited):
            snapshot.fetch(github, CONFIG, BOT)

    def test_a_failing_list_request_ends_the_fetch(self) -> None:
        for listing in (OPEN_LIST, CLOSED_LIST, EPIC_OPEN_LIST, EPIC_CLOSED_LIST, HALT_LIST, None):
            with self.subTest(listing=listing):
                github = github_with([issue_json(12)])
                path = f"{github.repo}/contents/apps" if listing is None else f"{github.repo}/issues"
                github.raises[key(path, listing)] = GitHubError(502, "down")

                with self.assertRaises(GitHubError):
                    snapshot.fetch(github, CONFIG, BOT)

    def test_odd_json_does_not_crash(self) -> None:
        odd = {"number": 12, "title": None, "body": None, "user": None, "state": "open"}  # no labels at all
        github = github_with([odd, "a string", None, issue_json(0), issue_json(-3), issue_json("7"), issue_json(True)])
        add_history(
            github, 12,
            events=["x", {"event": "labeled", "label": None}, None],
            comments=[{"id": 4, "user": None, "body": None}, "text", 5],
            pulls=["x", {"number": "y"}],
        )

        result = snapshot.fetch(github, CONFIG, BOT)

        self.assertEqual([i.number for i in result.issues], [12])
        issue = result.issues[0]
        self.assertEqual((issue.title, issue.body, issue.author, issue.labels, issue.trigger_actor), ("", "", "", (), None))
        self.assertEqual([(c.id, c.author, c.author_id, c.body) for c in issue.comments], [(4, "", 0, "")])
        self.assertIsNone(issue.pull_request)


REVIEW_BOT = Bot(CONFIG.review.bot_login, CONFIG.review.bot_user_id)


def run_json(run_id: int, name: object, status: object, conclusion: object, app: str = "github-actions") -> dict:
    return {"id": run_id, "name": name, "status": status, "conclusion": conclusion, "app": {"slug": app}}


def review_comment(comment_id: int, head: str, verdict: str, text: str = "Looks fine.", *, bot: Bot = REVIEW_BOT) -> dict:
    body = f"{text}\n\n{markers.encode_review({'head': head, 'verdict': verdict})}"
    return comment_json(comment_id, bot.login, bot.user_id, body)


def review_json(review_id: int, state: str = "APPROVED", *, submitted_at: str | None = "2026-01-02T00:00:00Z", **extra) -> dict:
    entry = {
        "id": review_id, "user": {"login": "Marfusios", "id": 5}, "state": state, "body": "ok", "submitted_at": submitted_at,
    }
    entry.update(extra)
    return entry


def open_pull(
    github: FakeGitHub, *, checks=None, comments=None, reviews=None, issue_comments=None, total_count=None,
    check_runs=True, **pull_extra,
):
    """Fetch issue 12 with an open pull request 31 and return the issue."""
    pull = pull_json(31, **pull_extra)
    add_history(github, 12, pulls=[pull], comments=issue_comments)
    add_pull_details(
        github, 31, pull["head"], checks=checks, comments=comments, reviews=reviews, total_count=total_count,
        check_runs=check_runs,
    )
    return snapshot.fetch(github, CONFIG, BOT).issues[0]


class PullRequestOfIssueTest(unittest.TestCase):
    def test_a_pull_request_from_another_branch_or_repository_is_ignored(self) -> None:
        ignored = {
            "other branch": pull_json(90, branch="factory/fix-13"),
            "other repository": pull_json(91, repository="someone/name"),
        }
        for name, other in ignored.items():
            with self.subTest(name):
                github = github_with([issue_json(12)])
                add_history(github, 12, pulls=[pull_json(31), other])

                pull = snapshot.fetch(github, CONFIG, BOT).issues[0].pull_request

                self.assertEqual(pull.number, 31)

    def test_the_repository_name_is_compared_without_case(self) -> None:
        github = github_with([issue_json(12)])
        add_history(github, 12, pulls=[pull_json(31, repository="Owner/NAME")])

        self.assertEqual(snapshot.fetch(github, CONFIG, BOT).issues[0].pull_request.number, 31)

    def test_an_entry_without_a_head_repository_name_is_kept_and_one_without_a_head_is_not(self) -> None:
        bare = pull_json(31)
        bare["head"] = {"sha": HEAD, "ref": "factory/fix-12", "repo": None}
        github = github_with([issue_json(12)])
        add_history(github, 12, pulls=[bare, {**pull_json(40), "head": None}])

        self.assertEqual(snapshot.fetch(github, CONFIG, BOT).issues[0].pull_request.number, 31)

    def test_only_pull_requests_of_other_branches_mean_no_pull_request(self) -> None:
        github = github_with([issue_json(12)])
        add_history(github, 12, pulls=[pull_json(31, branch="factory/fix-13")])

        self.assertIsNone(snapshot.fetch(github, CONFIG, BOT).issues[0].pull_request)


class PullRequestDetailsTest(unittest.TestCase):
    def test_a_pull_request_carries_its_draft_flag_head_and_node_id(self) -> None:
        issue = open_pull(github_with([issue_json(12)]), draft=True)

        pull = issue.pull_request
        self.assertEqual((pull.draft, pull.head_sha, pull.node_id), (True, HEAD, "PR_31"))

    def test_the_check_runs_are_read_before_the_comments_that_carry_the_verdict(self) -> None:
        reads: list[str] = []

        class Recording(FakeGitHub):
            def get(self, path, params=None):
                reads.append(path)
                return super().get(path, params)

        github = Recording()
        base = github_with([issue_json(12)])
        github.answers.update(base.answers)
        open_pull(github)

        repo = github.repo
        checks = reads.index(f"{repo}/commits/{HEAD}/check-runs")
        self.assertLess(checks, reads.index(f"{repo}/issues/31/comments"))
        self.assertLess(checks, reads.index(f"{repo}/pulls/31/reviews"))

    def test_check_runs_map_to_the_four_states(self) -> None:
        runs = [
            run_json(1, "ok", "completed", "success"), run_json(2, "bad", "completed", "failure"),
            run_json(3, "slow", "completed", "timed_out"), run_json(4, "manual", "completed", "action_required"),
            run_json(5, "cancelled", "completed", "cancelled"), run_json(6, "skipped", "completed", "skipped"),
            run_json(7, "neutral", "completed", "neutral"), run_json(8, "queued", "queued", None),
            run_json(9, "running", "in_progress", None), run_json(10, "odd", "completed", None),
        ]

        pull = open_pull(github_with([issue_json(12)]), checks=runs).pull_request

        self.assertEqual(
            {check.name: check.state for check in pull.checks},
            {"ok": "passed", "bad": "failed", "slow": "failed", "manual": "other", "cancelled": "other",
             "skipped": "other", "neutral": "other", "queued": "pending", "running": "pending", "odd": "other"},
        )
        self.assertEqual({check.name: check.job_id for check in pull.checks}["bad"], 2)

    def test_a_check_waiting_for_a_persons_approval_leaves_the_head_pending(self) -> None:
        runs = [run_json(1, "apps", "completed", "action_required")]

        pull = open_pull(github_with([issue_json(12)]), checks=runs).pull_request

        self.assertEqual(snapshot.checks_state(pull, ["apps"]), "pending")

    def test_of_two_runs_with_one_name_the_highest_id_counts(self) -> None:
        runs = [run_json(9, "check", "completed", "success"), run_json(4, "check", "completed", "failure")]

        pull = open_pull(github_with([issue_json(12)]), checks=runs).pull_request

        self.assertEqual(pull.checks, (snapshot.Check("check", "passed", 9),))

    def test_a_head_that_is_not_a_full_lower_case_sha_gets_no_checks_and_no_verdict(self) -> None:
        for head in ("abc", "A" * 40, "../" + "a" * 37, "a" * 41, None):
            with self.subTest(head=head):
                # no check-runs answer is registered, so a request for one fails the fake, and the review names
                # this very head, so a verdict would be found if the head were not checked
                named = head if isinstance(head, str) else ""
                github = github_with([issue_json(12)])
                issue = open_pull(github, head=head, check_runs=False, comments=[review_comment(5, named, "pass")])

                self.assertEqual((issue.pull_request.checks, issue.pull_request.verdict), ((), ""))

    def test_the_verdict_comes_from_the_review_bot_for_this_head(self) -> None:
        pull = open_pull(
            github_with([issue_json(12)]), comments=[review_comment(5, HEAD, "fail", "Problems found.")],
        ).pull_request

        self.assertEqual((pull.verdict, pull.review_text), ("fail", "Problems found."))

    def test_a_review_of_an_older_head_gives_no_verdict(self) -> None:
        pull = open_pull(github_with([issue_json(12)]), comments=[review_comment(5, "b" * 40, "pass")]).pull_request

        self.assertEqual((pull.verdict, pull.review_text), ("", ""))

    def test_a_review_marker_from_another_account_gives_no_verdict(self) -> None:
        impostors = [Bot(REVIEW_BOT.login, REVIEW_BOT.user_id + 1), Bot("someone", REVIEW_BOT.user_id)]
        for impostor in impostors:
            with self.subTest(impostor=impostor):
                comments = [review_comment(5, HEAD, "pass", bot=impostor)]

                pull = open_pull(github_with([issue_json(12)]), comments=comments).pull_request

                self.assertEqual(pull.verdict, "")

    def test_the_newest_review_for_the_head_wins(self) -> None:
        comments = [review_comment(8, HEAD, "pass", "second"), review_comment(3, HEAD, "fail", "first")]

        pull = open_pull(github_with([issue_json(12)]), comments=comments).pull_request

        self.assertEqual((pull.verdict, pull.review_text), ("pass", "second"))

    def test_a_verdict_outside_the_three_known_ones_is_no_verdict(self) -> None:
        pull = open_pull(github_with([issue_json(12)]), comments=[review_comment(5, HEAD, "maybe")]).pull_request

        self.assertEqual(pull.verdict, "")

    def test_a_newer_review_with_an_unknown_verdict_hides_an_older_valid_one(self) -> None:
        comments = [review_comment(3, HEAD, "pass", "older"), review_comment(8, HEAD, "maybe", "newer")]

        pull = open_pull(github_with([issue_json(12)]), comments=comments).pull_request

        self.assertEqual((pull.verdict, pull.review_text), ("", ""))

    def test_every_known_verdict_is_read(self) -> None:
        for verdict in ("pass", "fail", "unavailable"):
            with self.subTest(verdict=verdict):
                pull = open_pull(github_with([issue_json(12)]), comments=[review_comment(5, HEAD, verdict)]).pull_request

                self.assertEqual(pull.verdict, verdict)

    def test_the_review_text_is_cut_before_the_marker_stripped_and_limited(self) -> None:
        comments = [review_comment(5, HEAD, "pass", "  " + "x" * 30000 + "  ")]

        pull = open_pull(github_with([issue_json(12)]), comments=comments).pull_request

        self.assertEqual(pull.review_text, "x" * 20000)

    def test_the_review_text_stops_at_the_last_marker_the_verdict_is_read_from(self) -> None:
        early = markers.encode_review({"head": "b" * 40, "verdict": "fail"})
        text = f"Quoted: {early} and more."
        comments = [review_comment(5, HEAD, "pass", text)]

        pull = open_pull(github_with([issue_json(12)]), comments=comments).pull_request

        self.assertEqual((pull.verdict, pull.review_text), ("pass", text))

    def test_pull_request_comments_join_the_issue_comments_in_id_order(self) -> None:
        issue = open_pull(
            github_with([issue_json(12)]),
            issue_comments=[comment_json(2, "a", 1), comment_json(6, "b", 2)],
            comments=[comment_json(4, "c", 3), comment_json(7, "d", 4)],
        )

        self.assertEqual([comment.id for comment in issue.comments], [2, 4, 6, 7])

    def test_a_comment_listed_twice_is_kept_once(self) -> None:
        issue = open_pull(
            github_with([issue_json(12)]), issue_comments=[comment_json(4, "a", 1)], comments=[comment_json(4, "a", 1)],
        )

        self.assertEqual([comment.id for comment in issue.comments], [4])

    def test_the_bots_markers_in_pull_request_comments_are_found(self) -> None:
        comments = [comment_json(4, BOT.login, BOT.user_id, markers.encode({"n": 4}))]

        issue = open_pull(github_with([issue_json(12)]), comments=comments)

        self.assertEqual([marker.data["n"] for marker in issue.markers(BOT)], [4])

    def test_reviews_are_parsed_and_a_pending_one_is_dropped(self) -> None:
        reviews = [
            review_json(2, "CHANGES_REQUESTED", body=None), review_json(1, "APPROVED"),
            review_json(3, "COMMENTED", submitted_at=None), review_json(4, "DISMISSED"),
        ]

        pull = open_pull(github_with([issue_json(12)]), reviews=reviews).pull_request

        self.assertEqual(
            pull.reviews,
            (snapshot.Review(2, "Marfusios", "changes_requested", "2026-01-02T00:00:00Z", ""),
             snapshot.Review(1, "Marfusios", "approved", "2026-01-02T00:00:00Z", "ok"),
             snapshot.Review(4, "Marfusios", "dismissed", "2026-01-02T00:00:00Z", "ok")),
        )

    def test_a_closed_or_merged_pull_request_triggers_no_extra_request(self) -> None:
        for pull in (pull_json(31, state="closed"), pull_json(31, state="closed", merged_at="2026-01-01T00:00:00Z")):
            with self.subTest(merged=pull["merged_at"]):
                github = github_with([issue_json(12)])
                add_history(github, 12, pulls=[pull])

                snapshot.fetch(github, CONFIG, BOT)  # an unexpected request fails the fake

    def test_a_failing_request_about_the_pull_request_makes_the_issue_unreadable(self) -> None:
        for path in ("issues/31/comments", "pulls/31/reviews", f"commits/{HEAD}/check-runs"):
            with self.subTest(path=path):
                github = github_with([issue_json(12)])
                add_history(github, 12, pulls=[pull_json(31)])
                github.raises[key(f"{github.repo}/{path}", {"per_page": "100"})] = GitHubError(0, "too large")

                issue = snapshot.fetch(github, CONFIG, BOT).issues[0]

                self.assertEqual((issue.unreadable, issue.pull_request), (True, None))

    def test_odd_json_about_the_pull_request_does_not_crash(self) -> None:
        github = github_with([issue_json(12)])
        add_history(github, 12, pulls=[pull_json(31, draft="yes", node_id=None)])
        github.answers[key(f"{github.repo}/commits/{HEAD}/check-runs", {"per_page": "100"})] = {
            "check_runs": [
                "x", None, {"id": "1", "name": 3}, run_json(2, "ok", 7, 8),
                run_json(3, "listed", "completed", ["failure"]), run_json(4, "mapped", "completed", {}),
                run_json(5, "status-list", ["completed"], None),
            ],
        }
        github.answers[key(f"{github.repo}/pulls/31/reviews", {"per_page": "100"})] = ["x", None, {"state": 3}]
        github.answers[key(f"{github.repo}/issues/31/comments", {"per_page": "100"})] = ["x", 5]

        result = snapshot.fetch(github, CONFIG, BOT).issues[0].pull_request

        self.assertEqual((result.draft, result.node_id, result.reviews), (False, "", ()))
        self.assertEqual(
            result.checks,
            (snapshot.Check("ok", "pending", 2), snapshot.Check("listed", "other", 3),
             snapshot.Check("mapped", "other", 4), snapshot.Check("status-list", "pending", 5)),
        )

    def test_a_verdict_that_is_a_list_or_an_object_is_no_verdict(self) -> None:
        for verdict in (["pass"], {"pass": 1}, 3, None):
            with self.subTest(verdict=verdict):
                body = "text " + markers.encode_review({"head": HEAD, "verdict": verdict})
                comments = [comment_json(5, REVIEW_BOT.login, REVIEW_BOT.user_id, body)]

                pull = open_pull(github_with([issue_json(12)]), comments=comments).pull_request

                self.assertEqual((pull.verdict, pull.review_text), ("", ""))

    def test_a_review_state_that_is_a_list_or_an_object_reads_as_empty(self) -> None:
        reviews = [review_json(1, ["APPROVED"]), review_json(2, {})]

        pull = open_pull(github_with([issue_json(12)]), reviews=reviews).pull_request

        self.assertEqual([review.state for review in pull.reviews], ["", ""])

    def test_only_check_runs_of_the_configured_app_count(self) -> None:
        runs = [
            run_json(1, "repository", "completed", "success"),
            run_json(2, "repository", "completed", "failure", app="other-app"),
            run_json(3, "apps", "completed", "success", app="other-app"),
            {"id": 4, "name": "no-app", "status": "completed", "conclusion": "success"},
            {"id": 5, "name": "odd-app", "status": "completed", "conclusion": "success", "app": "github-actions"},
        ]

        pull = open_pull(github_with([issue_json(12)]), checks=runs).pull_request

        self.assertEqual(pull.checks, (snapshot.Check("repository", "passed", 1),))

    def test_more_check_runs_than_were_returned_leave_the_checks_incomplete(self) -> None:
        runs = [run_json(1, "repository", "completed", "success")]

        incomplete = open_pull(github_with([issue_json(12)]), checks=runs, total_count=150).pull_request
        complete = open_pull(github_with([issue_json(12)]), checks=runs, total_count=1).pull_request
        odd = open_pull(github_with([issue_json(12)]), checks=runs, total_count="150").pull_request

        self.assertEqual((incomplete.checks_complete, complete.checks_complete, odd.checks_complete),
                         (False, True, True))

    def test_a_check_runs_answer_that_is_not_an_object_means_no_checks(self) -> None:
        github = github_with([issue_json(12)])
        add_history(github, 12, pulls=[pull_json(31)])
        github.answers[key(f"{github.repo}/commits/{HEAD}/check-runs", {"per_page": "100"})] = ["x"]

        self.assertEqual(snapshot.fetch(github, CONFIG, BOT).issues[0].pull_request.checks, ())


def pull_with(*checks: snapshot.Check, head_sha: str = HEAD) -> snapshot.PullRequest:
    return snapshot.PullRequest(31, True, False, "u", head_sha=head_sha, checks=checks)


class ChecksStateTest(unittest.TestCase):
    def test_every_required_check_passed_is_passed(self) -> None:
        pull = pull_with(snapshot.Check("a", "passed", 1), snapshot.Check("b", "other", 2))

        self.assertEqual(snapshot.checks_state(pull, ["a"]), "passed")

    def test_a_required_check_not_passed_is_pending(self) -> None:
        for state in ("pending", "other"):
            with self.subTest(state=state):
                pull = pull_with(snapshot.Check("a", state, 1))

                self.assertEqual(snapshot.checks_state(pull, ["a"]), "pending")

    def test_a_required_check_that_is_missing_is_pending(self) -> None:
        pull = pull_with(snapshot.Check("a", "passed", 1))

        self.assertEqual(snapshot.checks_state(pull, ["a", "b"]), "pending")

    def test_a_failed_required_check_fails(self) -> None:
        pull = pull_with(snapshot.Check("a", "failed", 1), snapshot.Check("b", "pending", 2))

        self.assertEqual(snapshot.checks_state(pull, ["a", "b", "missing"]), "failed")

    def test_a_failed_check_that_is_not_required_does_not_decide(self) -> None:
        passed = pull_with(snapshot.Check("a", "passed", 1), snapshot.Check("extra", "failed", 2))
        waiting = pull_with(snapshot.Check("a", "pending", 1), snapshot.Check("extra", "failed", 2))

        self.assertEqual(snapshot.checks_state(passed, ["a"]), "passed")
        self.assertEqual(snapshot.checks_state(waiting, ["a"]), "pending")

    def test_a_head_that_is_not_a_full_commit_id_is_pending(self) -> None:
        for head in ("abc", "A" * 40, "a" * 41):
            with self.subTest(head=head):
                self.assertEqual(snapshot.checks_state(pull_with(head_sha=head), []), "pending")

    def test_incomplete_checks_are_pending_unless_a_required_one_failed(self) -> None:
        passed = replace(pull_with(snapshot.Check("a", "passed", 1)), checks_complete=False)
        failed = replace(pull_with(snapshot.Check("a", "failed", 1)), checks_complete=False)

        self.assertEqual(snapshot.checks_state(passed, ["a"]), "pending")
        self.assertEqual(snapshot.checks_state(failed, ["a"]), "failed")

    def test_a_pull_request_without_a_head_is_pending(self) -> None:
        self.assertEqual(snapshot.checks_state(pull_with(head_sha=""), []), "pending")

    def test_no_required_checks_and_none_failed_is_passed(self) -> None:
        self.assertEqual(snapshot.checks_state(pull_with(), []), "passed")


class MarkerTest(unittest.TestCase):
    def test_markers_count_only_in_the_bots_own_comments(self) -> None:
        github = github_with([issue_json(12)])
        add_history(github, 12, comments=[
            comment_json(1, "Marfusios", 99, markers.encode({"n": 1})),
            comment_json(2, BOT.login, 7, markers.encode({"n": 2})),  # same name, another account
            comment_json(3, BOT.login, BOT.user_id, markers.encode({"n": 3})),
            comment_json(4, BOT.login, BOT.user_id, "no marker here"),
        ])

        issue = snapshot.fetch(github, CONFIG, BOT).issues[0]

        self.assertEqual([m.data["n"] for m in issue.markers(BOT)], [3])
        self.assertEqual(issue.markers(BOT)[0].comment_id, 3)

    def test_markers_come_oldest_first(self) -> None:
        github = github_with([issue_json(12)])
        add_history(github, 12, comments=[
            comment_json(6, BOT.login, BOT.user_id, markers.encode({"n": 6})),
            comment_json(2, BOT.login, BOT.user_id, markers.encode({"n": 2})),
        ])

        issue = snapshot.fetch(github, CONFIG, BOT).issues[0]

        self.assertEqual([m.data["n"] for m in issue.markers(BOT)], [2, 6])

    def test_a_bot_without_a_login_or_id_matches_no_comment(self) -> None:
        github = github_with([issue_json(12)])
        add_history(github, 12, comments=[{"id": 1, "user": None, "body": markers.encode({"n": 1})}])

        issue = snapshot.fetch(github, CONFIG, BOT).issues[0]

        self.assertEqual(issue.markers(Bot("", 0)), ())

    def test_the_outcome_is_the_marker_text_or_empty(self) -> None:
        text = snapshot.Marker(1, "t", {"outcome": "published"})
        other = snapshot.Marker(1, "t", {"outcome": 3})

        self.assertEqual((text.outcome, other.outcome, snapshot.Marker(1, "t", {}).outcome), ("published", "", ""))


class CommentFromTest(unittest.TestCase):
    def test_a_listed_comment_becomes_a_comment(self) -> None:
        self.assertEqual(snapshot.comment_from(comment_json(7, "someone", 5, "hi")),
                         snapshot.Comment(7, "someone", 5, "2026-01-07T00:00:00Z", "hi"))

    def test_odd_fields_read_as_empty(self) -> None:
        odd = {"id": "4", "user": {"login": 3, "id": True}, "created_at": None, "body": None}
        self.assertEqual(snapshot.comment_from(odd), snapshot.Comment(0, "", 0, "", ""))
        self.assertEqual(snapshot.comment_from({"id": 4, "user": "x"}), snapshot.Comment(4, "", 0, "", ""))

    def test_an_entry_that_is_not_an_object_is_no_comment(self) -> None:
        for entry in ("text", 5, None, [], True):
            with self.subTest(entry=entry):
                self.assertIsNone(snapshot.comment_from(entry))


DIGEST = "d" * 64
MERGED = "2026-01-05T10:00:00Z"
MERGE_SHA = "b" * 40
EPIC_USER = {"login": "Marfusios", "id": 5}
STRANGER = 99


def plan_step(step: str = "S1", digest: str = DIGEST) -> plan.Step:
    return plan.Step(step, int(step[1:]), "A step", (), "low", "one module", ("it works",), ("true",), "text", digest, 1)


def step_body(epic: int, step: str = "S1", digest: str = DIGEST) -> str:
    """A step issue's body as production writes it, marker included."""
    path = f"apps/demo/docs/epics/{epic}-search/PLAN.md"
    return compose.step_body(plan_step(step, digest), epic=epic, repository="owner/name", plan_path=path)


def copied_marker(epic: int, step: str = "S1", digest: str = DIGEST) -> str:
    """A bare step marker, as a person could copy it into an issue of their own."""
    return markers.encode({"kind": "step", "epic": epic, "step": step, "digest": digest})


def epic_json(number: int, *, labels: tuple = ("factory:epic",), **extra) -> dict:
    return issue_json(number, labels=labels, user=EPIC_USER, id=number * 10, **extra)


def step_json(
    number: int, epic: int, *, step: str = "S1", user_id: int = BOT.user_id, labels: tuple = ("factory:step",),
    state: str = "open", body: str | None = None, **extra,
) -> dict:
    text = body if body is not None else step_body(epic, step)
    user = {"login": BOT.login, "id": user_id}
    return issue_json(number, labels=labels, state=state, body=text, user=user, id=number * 10 + 7, **extra)


def design_pull(number: int, epic: int = 12, **extra) -> dict:
    return pull_json(number, branch=f"factory/design-{epic}", **extra)


def plan_pull(number: int, epic: int = 12, **extra) -> dict:
    return pull_json(number, branch=f"factory/plan-{epic}", **extra)


def step_pull(number: int, step_issue: int, **extra) -> dict:
    return pull_json(number, branch=f"factory/step-{step_issue}", **extra)


def merged(pull: dict, **extra) -> dict:
    return {**pull, "state": "closed", "merged_at": MERGED, **extra}


def pulls_key(github: FakeGitHub, branch: str) -> tuple:
    """The request for a branch's pull requests: a step's page holds 10, an epic's design and plan branches 100."""
    per_page = "10" if branch.startswith("factory/step-") else "100"
    return key(f"{github.repo}/pulls", {"head": f"owner:{branch}", "state": "all", "per_page": per_page})


def add_epic_history(
    github: FakeGitHub, number: int, *, events: list | None = None, comments: list | None = None,
    design: list | None = None, plan: list | None = None,
) -> None:
    repo = github.repo
    trigger = [labeled("Marfusios", "factory:epic")] if events is None else events
    github.answers[key(f"{repo}/issues/{number}/events", {"per_page": "100"})] = trigger
    github.answers[key(f"{repo}/issues/{number}/comments", {"per_page": "100"})] = comments or []
    for kind, pulls in (("design", design), ("plan", plan)):
        github.answers[pulls_key(github, f"factory/{kind}-{number}")] = pulls or []
        add_open_pull_details(github, pulls)


def add_step_history(
    github: FakeGitHub, number: int, *, pulls: list | None = None, comments: list | None = None, closed: bool = False,
) -> None:
    """What `fetch` reads about a trusted step issue: its pull requests and, while it is open, its comments."""
    if not closed:
        github.answers[key(f"{github.repo}/issues/{number}/comments", {"per_page": "100"})] = comments or []
    github.answers[pulls_key(github, f"factory/step-{number}")] = pulls or []
    add_open_pull_details(github, pulls)


def add_sub_issues(github: FakeGitHub, epic: int, entries: list) -> None:
    github.answers[key(f"{github.repo}/issues/{epic}/sub_issues", {"per_page": "100"})] = entries


def steps_phase(
    *, fix: tuple = (), extra: tuple = (), events: list | None = None, merge_sha: bool = True,
) -> FakeGitHub:
    """Epic 12 with its design and plan merged, and a sub-issue listing of the cases a poll must tell apart.

    101 is the bot's open step S1 with an open pull request, 102 its closed step S2 with a merged one, 103 a copy of
    a step made by another account, and 104 a step of the bot that names epic 13. `extra` entries are listed last and
    get no history.
    """
    github = github_with(list(fix), epics=[epic_json(12)])
    plan = merged(plan_pull(41))
    if merge_sha:
        plan["merge_commit_sha"] = MERGE_SHA
    add_epic_history(github, 12, events=events, design=[merged(design_pull(40))], plan=[plan])
    add_sub_issues(github, 12, [
        step_json(101, 12), step_json(102, 12, step="S2", state="closed", state_reason="completed"),
        step_json(103, 12, user_id=STRANGER), step_json(104, 13), *extra,
    ])
    add_step_history(github, 101, comments=[comment_json(7, "Marfusios", 5, "go on")], pulls=[step_pull(60, 101)])
    add_step_history(github, 102, pulls=[merged(step_pull(61, 102))], closed=True)
    return github


def by_number(github: FakeGitHub) -> dict[int, snapshot.Issue]:
    return {issue.number: issue for issue in snapshot.fetch(github, CONFIG, BOT).issues}


class Recording(FakeGitHub):
    """A fake that remembers every read it answers, as the key it was registered under."""

    def __init__(self, answers: dict) -> None:
        super().__init__()
        self.answers = answers
        self.reads: list[tuple] = []

    def get(self, path, params=None):
        self.reads.append(key(path, params))
        return super().get(path, params)


class EpicFetchTest(unittest.TestCase):
    def test_an_open_epic_has_its_trigger_actor_comments_and_pull_requests(self) -> None:
        github = github_with([], epics=[epic_json(12, title="Search", body="wanted")])
        add_epic_history(
            github, 12,
            events=[labeled("outsider", "factory:epic"), labeled("someone", "factory:fix"),
                    labeled("Marfusios", "factory:epic")],
            comments=[comment_json(8, "Marfusios", 5, "later"), comment_json(3, "x", 2)],
            design=[design_pull(40)], plan=[plan_pull(41)],
        )

        (epic,) = snapshot.fetch(github, CONFIG, BOT).issues

        self.assertEqual((epic.kind, epic.number, epic.title, epic.body, epic.open), ("epic", 12, "Search", "wanted", True))
        self.assertEqual((epic.author, epic.author_id, epic.database_id, epic.labels), ("Marfusios", 5, 120, ("factory:epic",)))
        self.assertEqual(epic.trigger_actor, "Marfusios")
        self.assertEqual([comment.id for comment in epic.comments], [3, 8])
        self.assertEqual((epic.epic.design.number, epic.epic.plan.number), (40, 41))
        self.assertEqual((epic.epic.steps, epic.epic.documents, epic.step, epic.unreadable), ((), None, None, False))

    def test_the_epics_current_pull_request_follows_the_phase(self) -> None:
        design_open, design_merged = design_pull(40), merged(design_pull(40))
        cases = {
            "nothing yet": ([], [], None),
            "design open": ([design_open], [], 40),
            "design closed unmerged": ([design_pull(40, state="closed")], [plan_pull(41)], 40),
            "design merged, plan not begun": ([design_merged], [], None),
            "design merged, plan open": ([design_merged], [plan_pull(41)], 41),
            "design merged, plan closed unmerged": ([design_merged], [plan_pull(41, state="closed")], 41),
            "plan merged": ([design_merged], [merged(plan_pull(41), merge_commit_sha=MERGE_SHA)], None),
        }
        for name, (design, plan, expected) in cases.items():
            with self.subTest(name):
                github = github_with([], epics=[epic_json(12)])
                add_epic_history(github, 12, design=design, plan=plan)
                add_sub_issues(github, 12, [])

                (epic,) = snapshot.fetch(github, CONFIG, BOT).issues

                self.assertEqual(epic.pull_request.number if epic.pull_request else None, expected)

    def test_the_open_current_pull_request_is_read_in_full_and_the_epic_shows_its_comments(self) -> None:
        github = github_with([], epics=[epic_json(12)])
        design = [design_pull(40)]
        add_epic_history(github, 12, comments=[comment_json(2, "a", 1)], design=design)
        runs = [run_json(1, "repository", "completed", "success")]
        add_pull_details(github, 40, design[0]["head"], checks=runs, comments=[comment_json(5, "b", 2)],
                         reviews=[review_json(9)])

        (epic,) = snapshot.fetch(github, CONFIG, BOT).issues

        self.assertEqual([comment.id for comment in epic.comments], [2, 5])
        self.assertEqual((epic.pull_request.checks, len(epic.pull_request.reviews)),
                         ((snapshot.Check("repository", "passed", 1),), 1))
        self.assertEqual(epic.epic.design, epic.pull_request)

    def test_the_first_merged_pull_request_of_a_branch_wins_over_a_newer_one(self) -> None:
        cases = {
            "merged older than a closed one": ([merged(design_pull(40)), design_pull(41, state="closed")], 40, True),
            "two closed": ([design_pull(40, state="closed"), design_pull(41, state="closed")], 41, False),
            "closed then open": ([design_pull(40, state="closed"), design_pull(41)], 41, False),
            "two merged: the first merge wins": (
                [merged(design_pull(40), merged_at="2026-01-06T10:00:00Z"), merged(design_pull(41)),
                 merged(design_pull(42), merged_at="2026-01-07T10:00:00Z")], 41, True),
            "two merged at one time: the lowest number": ([merged(design_pull(42)), merged(design_pull(40))], 40, True),
            "two merged at odd times: the lowest number": (
                [merged(design_pull(42), merged_at="soon"), merged(design_pull(40), merged_at=7)], 40, True),
        }
        for name, (pulls, number, is_merged) in cases.items():
            with self.subTest(name):
                github = github_with([], epics=[epic_json(12)])
                add_epic_history(github, 12, design=pulls)

                (epic,) = snapshot.fetch(github, CONFIG, BOT).issues

                self.assertEqual((epic.epic.design.number, epic.epic.design.merged), (number, is_merged))

    def test_no_sub_issues_are_read_before_the_plan_merged(self) -> None:
        for plan in ([], [plan_pull(41)], [plan_pull(41, state="closed")]):
            with self.subTest(plan=plan):
                github = github_with([], epics=[epic_json(12)])
                add_epic_history(github, 12, design=[merged(design_pull(40))], plan=plan)

                (epic,) = snapshot.fetch(github, CONFIG, BOT).issues  # a sub-issue request fails the fake

                self.assertEqual(epic.epic.steps, ())

    def test_no_sub_issues_are_read_unless_the_design_and_the_plan_are_both_merged(self) -> None:
        designs = {"design closed unmerged": [design_pull(40, state="closed")], "no design": []}
        for name, design in designs.items():
            with self.subTest(name):
                github = github_with([], epics=[epic_json(12)])
                add_epic_history(github, 12, design=design, plan=[merged(plan_pull(41), merge_commit_sha=MERGE_SHA)])
                add_sub_issues(github, 12, [step_json(101, 12)])
                add_step_history(github, 101)
                recording = Recording(github.answers)

                issues = snapshot.fetch(recording, CONFIG, BOT).issues

                self.assertEqual([(issue.number, issue.kind, issue.trigger_actor) for issue in issues],
                                 [(12, "epic", "Marfusios")])
                self.assertEqual(issues[0].epic.steps, ())
                self.assertNotIn(key(f"{github.repo}/issues/12/sub_issues", {"per_page": "100"}), recording.reads)

    def test_a_merged_pull_request_among_eleven_from_the_branch_is_still_found(self) -> None:
        later = [design_pull(number, state="closed") for number in range(41, 51)]
        github = github_with([], epics=[epic_json(12)])
        add_epic_history(github, 12, design=[merged(design_pull(40)), *later])

        (epic,) = snapshot.fetch(github, CONFIG, BOT).issues

        self.assertEqual((epic.epic.design.number, epic.epic.design.merged), (40, True))

    def test_a_full_page_of_a_branch_without_a_merged_pull_request_makes_the_epic_unreadable(self) -> None:
        full = [design_pull(number, state="closed") for number in range(41, 141)]
        for branch in ("design", "plan"):
            with self.subTest(branch):
                github = steps_phase(fix=(issue_json(13),))
                github.answers[pulls_key(github, f"factory/{branch}-12")] = [
                    {**pull, "head": {**pull["head"], "ref": f"factory/{branch}-12"}} for pull in full
                ]
                recording = Recording(github.answers)

                issues = snapshot.fetch(recording, CONFIG, BOT).issues

                self.assertEqual([(issue.number, issue.unreadable) for issue in issues], [(12, True), (13, False)])
                self.assertNotIn(key(f"{github.repo}/issues/12/sub_issues", {"per_page": "100"}), recording.reads)

    def test_a_full_page_that_holds_a_merged_pull_request_is_read(self) -> None:
        full = [merged(design_pull(40)), *(design_pull(number, state="closed") for number in range(41, 140))]
        github = github_with([], epics=[epic_json(12)])
        add_epic_history(github, 12, design=full)

        (epic,) = snapshot.fetch(github, CONFIG, BOT).issues

        self.assertEqual((epic.unreadable, epic.epic.design.number), (False, 40))

    def test_a_merged_plan_gives_the_steps_their_issues_in_listing_order(self) -> None:
        github = steps_phase(extra=(issue_json(105, labels=()), step_json(106, 12, labels=())))
        add_step_history(github, 106)

        issues = snapshot.fetch(github, CONFIG, BOT).issues

        self.assertEqual([issue.number for issue in issues], [12, 101, 102, 103, 104, 106])
        found = {issue.number: issue for issue in issues}
        self.assertEqual(found[12].epic.steps, (101, 102, 106))
        link = snapshot.StepLink(12, "S1", DIGEST)
        step = found[101]
        self.assertEqual((step.kind, step.step, step.trigger_actor, step.open), ("step", link, "Marfusios", True))
        self.assertEqual((step.author_id, step.database_id, step.labels), (BOT.user_id, 1017, ("factory:step",)))
        self.assertEqual((step.pull_request.number, step.pull_request.branch), (60, "factory/step-101"))
        self.assertEqual([comment.id for comment in step.comments], [7])

    def test_only_a_step_the_bot_made_for_this_epic_gets_a_trigger_actor(self) -> None:
        github = steps_phase(extra=(step_json(106, 12, labels=()),))
        add_step_history(github, 106)

        found = by_number(github)

        self.assertEqual(found[101].trigger_actor, "Marfusios")
        self.assertEqual(found[102].trigger_actor, None)  # closed
        self.assertEqual((found[103].kind, found[103].step, found[103].trigger_actor), ("step", None, None))  # copied
        self.assertEqual((found[104].step, found[104].trigger_actor), (snapshot.StepLink(13, "S1", DIGEST), None))
        self.assertEqual((found[106].step, found[106].trigger_actor), (snapshot.StepLink(12, "S1", DIGEST), None))

    def test_steps_that_are_not_the_epics_are_not_its_steps_and_cost_no_request(self) -> None:
        github = steps_phase()  # 103 and 104 have no history registered: a request for it fails the fake

        found = by_number(github)

        self.assertEqual(found[12].epic.steps, (101, 102))
        for number in (103, 104):
            self.assertEqual((found[number].comments, found[number].pull_request), ((), None))

    def test_a_step_gets_no_trigger_actor_when_its_epic_has_none(self) -> None:
        found = by_number(steps_phase(events=[]))

        self.assertEqual([issue.trigger_actor for issue in found.values()], [None] * 5)

    def test_a_closed_step_gets_its_pull_request_and_no_comments(self) -> None:
        found = by_number(steps_phase())  # no comments of 102 are registered

        closed = found[102]
        self.assertEqual((closed.open, closed.state_reason, closed.comments, closed.trigger_actor),
                         (False, "completed", (), None))
        self.assertEqual((closed.pull_request.number, closed.pull_request.merged), (61, True))

    def test_a_step_pull_request_is_the_merged_one_of_its_branch_even_when_a_newer_one_is_not(self) -> None:
        github = steps_phase()
        add_step_history(github, 102, pulls=[step_pull(62, 102, state="closed"), merged(step_pull(61, 102))], closed=True)

        pull = by_number(github)[102].pull_request

        self.assertEqual((pull.number, pull.merged), (61, True))

    def test_of_two_merged_step_pull_requests_the_earliest_merge_is_the_steps(self) -> None:
        github = steps_phase()
        pulls = [merged(step_pull(62, 102), merged_at="2026-11-27T10:00:00Z"),
                 merged(step_pull(61, 102), merged_at="2026-11-27T09:00:00Z")]
        add_step_history(github, 102, pulls=pulls, closed=True)

        self.assertEqual(by_number(github)[102].pull_request.number, 61)

    def test_without_a_merged_one_a_step_pull_request_is_the_newest_of_its_branch(self) -> None:
        github = steps_phase()
        add_step_history(github, 102, pulls=[step_pull(61, 102, state="closed"), step_pull(62, 102, state="closed")],
                         closed=True)

        self.assertEqual(by_number(github)[102].pull_request.number, 62)

    def test_a_small_change_pull_request_is_still_the_newest_of_its_branch_merged_or_not(self) -> None:
        github = github_with([issue_json(12)])
        add_history(github, 12, pulls=[merged(pull_json(31)), pull_json(32, state="closed")])

        self.assertEqual(snapshot.fetch(github, CONFIG, BOT).issues[0].pull_request.number, 32)

    def test_a_full_page_of_a_steps_branch_without_a_merged_one_is_still_read_as_ten(self) -> None:
        github = steps_phase()
        pulls = [step_pull(70 + n, 102, state="closed") for n in range(10)]
        add_step_history(github, 102, pulls=pulls, closed=True)

        self.assertEqual(by_number(github)[102].pull_request.number, 79)

    def test_an_open_step_with_an_open_pull_request_reads_its_details(self) -> None:
        github = steps_phase()
        pull = step_pull(60, 101)
        add_pull_details(github, 60, pull["head"], comments=[comment_json(9, "z", 3)], reviews=[review_json(4)])

        step = by_number(github)[101]

        self.assertEqual([comment.id for comment in step.comments], [7, 9])
        self.assertEqual(len(step.pull_request.reviews), 1)

    def test_a_step_issue_that_also_carries_the_fix_label_is_not_read_as_a_small_change(self) -> None:
        github = steps_phase()
        both = step_json(101, 12, labels=("factory:step", "factory:fix"))
        github.answers[key(f"{github.repo}/issues", OPEN_LIST)] = [both]  # no events of 101 are registered

        issues = snapshot.fetch(github, CONFIG, BOT).issues

        self.assertEqual([issue.number for issue in issues if issue.number == 101], [101])
        self.assertEqual(by_number(github)[101].kind, "step")

    def test_an_issue_the_bot_made_for_a_step_is_not_a_small_change_without_the_step_label(self) -> None:
        github = steps_phase()
        github.answers[key(f"{github.repo}/issues", OPEN_LIST)] = [step_json(101, 12, labels=("factory:fix",))]

        self.assertEqual([issue.kind for issue in snapshot.fetch(github, CONFIG, BOT).issues if issue.number == 101], ["step"])

    def test_a_person_who_copies_a_marker_into_a_small_change_still_has_a_small_change(self) -> None:
        copy = issue_json(30, body=copied_marker(12), user={"login": "Marfusios", "id": 5})
        github = github_with([copy])

        (issue,) = snapshot.fetch(github, CONFIG, BOT).issues

        self.assertEqual((issue.kind, issue.step), ("fix", None))

    def test_an_issue_with_both_the_epic_and_the_fix_label_is_one_epic(self) -> None:
        both = ("factory:epic", "factory:fix")
        opened = github_with([epic_json(12, labels=both)], epics=[epic_json(12, labels=both)])
        add_epic_history(opened, 12)
        stuck = ("factory:epic", "factory:fix", "status:failed")
        closed = github_with([], [epic_json(12, state="closed", labels=stuck)],
                             closed_epics=[epic_json(12, state="closed", labels=stuck)])

        for name, github in (("open", opened), ("closed", closed)):
            with self.subTest(name):
                issues = snapshot.fetch(github, CONFIG, BOT).issues

                self.assertEqual([(issue.number, issue.kind) for issue in issues], [(12, "epic")])

    def test_a_step_issue_is_not_read_as_an_epic(self) -> None:
        github = github_with([], epics=[
            step_json(101, 12, labels=("factory:epic", "factory:step")),
            step_json(102, 12, labels=("factory:epic",)),
            issue_json(103, labels=("factory:epic", "factory:step"), user=EPIC_USER),
        ])  # no history is registered for any of them

        self.assertEqual(snapshot.fetch(github, CONFIG, BOT).issues, ())

    def test_an_epic_in_both_lists_is_one_open_epic(self) -> None:
        github = github_with([], epics=[epic_json(12)], closed_epics=[
            epic_json(12, state="closed", labels=("factory:epic", "status:failed")),
        ])
        add_epic_history(github, 12)

        (epic,) = snapshot.fetch(github, CONFIG, BOT).issues

        self.assertEqual((epic.open, epic.trigger_actor), (True, "Marfusios"))

    def test_closed_epics_are_kept_only_while_they_carry_an_unfinished_status_and_cost_no_request(self) -> None:
        closed = [
            epic_json(30, state="closed", labels=("factory:epic", "status:failed")),
            epic_json(31, state="closed", labels=("factory:epic", "status:done")),
            epic_json(32, state="closed"),
            epic_json(33, state="closed", labels=("factory:epic", "status:building"), pull_request={"url": "x"}),
            epic_json(34, state="closed", labels=("factory:epic", "status:building")),
            step_json(35, 12, state="closed", labels=("factory:epic", "status:building")),
        ]
        github = github_with([], closed_epics=closed)  # a request for any history fails the fake

        issues = snapshot.fetch(github, CONFIG, BOT).issues

        self.assertEqual([issue.number for issue in issues], [30, 34])
        for issue in issues:
            self.assertEqual(
                (issue.kind, issue.open, issue.trigger_actor, issue.comments, issue.pull_request, issue.epic),
                ("epic", False, None, (), None, snapshot.EpicState(None, None)),
            )

    def test_a_merged_plan_without_a_merge_commit_in_the_list_is_read_once_more_by_number(self) -> None:
        listed = {
            "absent": None, "upper case": "B" * 40, "short": "b" * 39, "long": "b" * 41, "a number": 7, "null": None,
        }
        for name, value in listed.items():
            with self.subTest(name):
                github = steps_phase(merge_sha=False)
                if name != "absent":
                    github.answers[pulls_key(github, "factory/plan-12")][0]["merge_commit_sha"] = value
                github.answers[key(f"{github.repo}/pulls/41")] = {"merge_commit_sha": MERGE_SHA}

                self.assertEqual(by_number(github)[12].epic.plan.merge_commit_sha, MERGE_SHA)

    def test_a_merge_commit_in_the_list_is_not_read_again(self) -> None:
        github = steps_phase()  # nothing is registered for pulls/41

        self.assertEqual(by_number(github)[12].epic.plan.merge_commit_sha, MERGE_SHA)

    def test_an_odd_answer_by_number_leaves_the_merge_commit_empty(self) -> None:
        for answer in ({"merge_commit_sha": "xyz"}, {"merge_commit_sha": None}, {}, ["x"], "text", None):
            with self.subTest(answer=answer):
                github = steps_phase(merge_sha=False)
                github.answers[key(f"{github.repo}/pulls/41")] = answer

                self.assertEqual(by_number(github)[12].epic.plan.merge_commit_sha, "")

    def test_an_unmerged_plan_is_not_read_by_number(self) -> None:
        github = github_with([], epics=[epic_json(12)])
        add_epic_history(github, 12, design=[merged(design_pull(40))], plan=[plan_pull(41, merge_commit_sha=MERGE_SHA)])

        by_number(github)  # a request for pulls/41 fails the fake

    def test_a_pull_request_keeps_its_branch_merge_time_and_merge_commit_only_in_the_exact_form(self) -> None:
        cases = {
            "exact": (MERGED, MERGE_SHA, MERGED, MERGE_SHA),
            "space instead of T": ("2026-01-05 10:00:00", "B" * 40, "", ""),
            "offset": ("2026-01-05T10:00:00+00:00", "b" * 39, "", ""),
            "trailing newline": (MERGED + "\n", "b" * 41, "", ""),
            "other digits": ("2026-01-05T\u0661\u0660:00:00Z", 7, "", ""),
            "a number": (5, None, "", ""),
            "a list": (["x"], ["b" * 40], "", ""),
        }
        for name, (merged_at, sha, want_time, want_sha) in cases.items():
            with self.subTest(name):
                github = github_with([issue_json(12)])
                add_history(github, 12, pulls=[pull_json(40, state="closed", merged_at=merged_at, merge_commit_sha=sha)])

                pull = snapshot.fetch(github, CONFIG, BOT).issues[0].pull_request

                self.assertEqual((pull.branch, pull.merged_at, pull.merge_commit_sha), ("factory/fix-12", want_time, want_sha))

    def test_a_pull_request_that_is_not_merged_has_no_merge_time(self) -> None:
        github = github_with([issue_json(12)])
        add_history(github, 12, pulls=[pull_json(40, state="closed")])

        pull = snapshot.fetch(github, CONFIG, BOT).issues[0].pull_request

        self.assertEqual((pull.merged, pull.merged_at, pull.merge_commit_sha), (False, "", ""))

    def test_a_step_issue_listed_twice_is_one_issue(self) -> None:
        github = steps_phase(extra=(step_json(101, 12),))

        numbers = [issue.number for issue in snapshot.fetch(github, CONFIG, BOT).issues]

        self.assertEqual(numbers.count(101), 1)

    def test_a_step_issue_listed_under_two_epics_goes_to_the_epic_its_link_names_whichever_is_read_first(self) -> None:
        results = {}
        for order in ((12, 13), (13, 12)):
            github = steps_phase()
            github.answers[key(f"{github.repo}/issues", EPIC_OPEN_LIST)] = [epic_json(number) for number in order]
            add_epic_history(github, 13, events=[labeled("someone-else", "factory:epic")],
                             design=[merged(design_pull(42, 13))],
                             plan=[merged(plan_pull(43, 13), merge_commit_sha=MERGE_SHA)])
            add_sub_issues(github, 13, [step_json(101, 12)])  # GitHub allows one parent; were it two, the link decides

            issues = snapshot.fetch(github, CONFIG, BOT).issues

            self.assertEqual([issue.number for issue in issues].count(101), 1)
            found = {issue.number: issue for issue in issues}
            self.assertEqual((found[12].epic.steps, found[13].epic.steps), ((101, 102), ()))
            self.assertEqual(found[101].trigger_actor, "Marfusios")
            results[order] = found
        self.assertEqual(results[(12, 13)], results[(13, 12)])

    def test_the_snapshot_names_the_repository_and_main(self) -> None:
        result = snapshot.fetch(github_with([]), CONFIG, BOT)

        self.assertEqual((result.repository, result.main_sha), ("owner/name", MAIN))


class StepTrustTest(unittest.TestCase):
    """What `fetch` makes of listings that a person or a broken client could shape."""

    def test_a_sub_issue_listing_longer_than_one_page_makes_the_epic_unreadable(self) -> None:
        github = steps_phase(fix=(issue_json(13),))
        listing = key(f"{github.repo}/issues/12/sub_issues", {"per_page": "100"})
        github.pages[listing] = [[step_json(101, 12)], [step_json(102, 12, step="S2")]]

        issues = snapshot.fetch(github, CONFIG, BOT).issues

        self.assertEqual([(issue.number, issue.unreadable) for issue in issues], [(12, True), (13, False)])

    def test_a_sub_issue_listing_of_one_page_is_read(self) -> None:
        github = steps_phase()
        github.pages[key(f"{github.repo}/issues/12/sub_issues", {"per_page": "100"})] = [[step_json(101, 12)]]

        self.assertEqual(by_number(github)[12].epic.steps, (101,))

    def test_labels_given_as_strings_leave_a_linked_step_taken_over(self) -> None:
        github = steps_phase(extra=({**step_json(106, 12), "labels": ["factory:step"]},))
        add_step_history(github, 106)

        found = by_number(github)

        self.assertEqual((found[106].trigger_actor, found[106].step), (None, snapshot.StepLink(12, "S1", DIGEST)))
        self.assertEqual((found[106].labels, found[12].epic.steps), ((), (101, 102, 106)))

    def test_a_user_id_that_is_not_an_integer_gives_no_link_and_no_trigger(self) -> None:
        for user_id in ("4242", True, 4242.0):
            with self.subTest(user_id=user_id):
                odd = {**step_json(106, 12), "user": {"login": BOT.login, "id": user_id}}
                github = steps_phase(extra=(odd,))  # no history of 106 is registered: a request for it fails the fake

                found = by_number(github)

                self.assertEqual((found[106].kind, found[106].step, found[106].trigger_actor), ("step", None, None))
                self.assertEqual(found[12].epic.steps, (101, 102))

    def test_an_epic_that_lists_itself_as_a_sub_issue_is_not_its_own_step(self) -> None:
        found = by_number(steps_phase(extra=(epic_json(12),)))

        self.assertEqual(found[12].epic.steps, (101, 102))
        self.assertEqual(found[12].kind, "epic")

    def test_an_epic_attached_under_another_epic_is_still_an_epic(self) -> None:
        github = steps_phase(extra=(epic_json(14),))
        github.answers[key(f"{github.repo}/issues", EPIC_OPEN_LIST)] = [epic_json(12), epic_json(14)]
        add_epic_history(github, 14)

        issues = snapshot.fetch(github, CONFIG, BOT).issues

        self.assertEqual([(issue.number, issue.kind) for issue in issues if issue.number == 14], [(14, "epic")])
        self.assertEqual({issue.number: issue for issue in issues}[12].epic.steps, (101, 102))

    def test_an_issue_with_the_epic_and_the_step_label_under_another_epic_is_a_step_and_not_an_epic(self) -> None:
        both = ("factory:epic", "factory:step")
        by_bot = step_json(106, 12, labels=both)
        by_person = issue_json(107, labels=both, user=EPIC_USER, body=copied_marker(12))
        github = steps_phase(extra=(by_bot, by_person))
        github.answers[key(f"{github.repo}/issues", EPIC_OPEN_LIST)] = [epic_json(12), by_bot, by_person]
        add_step_history(github, 106)  # no history of 107 is registered, and no epic history of either

        issues = snapshot.fetch(github, CONFIG, BOT).issues

        found = {issue.number: issue for issue in issues}
        self.assertEqual([issue.number for issue in issues].count(106), 1)
        self.assertEqual((found[106].kind, found[106].trigger_actor), ("step", "Marfusios"))
        self.assertEqual(found[12].epic.steps, (101, 102, 106))
        self.assertEqual((found[107].kind, found[107].step, found[107].trigger_actor), ("step", None, None))

    def test_a_closed_step_is_present_with_its_pull_request_and_none_of_its_comments_are_read(self) -> None:
        github = steps_phase()
        recording = Recording(github.answers)

        found = {issue.number: issue for issue in snapshot.fetch(recording, CONFIG, BOT).issues}

        closed = found[102]
        self.assertEqual((closed.kind, closed.open, closed.trigger_actor, closed.comments), ("step", False, None, ()))
        self.assertEqual(closed.pull_request.number, 61)
        self.assertIn(pulls_key(github, "factory/step-102"), recording.reads)
        self.assertNotIn(key(f"{github.repo}/issues/102/comments", {"per_page": "100"}), recording.reads)
        self.assertIn(102, found[12].epic.steps)


class EpicFailureTest(unittest.TestCase):
    def test_a_failing_request_of_an_open_epic_makes_it_unreadable_and_lists_none_of_its_steps(self) -> None:
        repo = "/repos/owner/name"
        per = {"per_page": "100"}
        failing = {
            "events": key(f"{repo}/issues/12/events", per),
            "comments": key(f"{repo}/issues/12/comments", per),
            "design pull requests": pulls_key(FakeGitHub(), "factory/design-12"),
            "plan pull requests": pulls_key(FakeGitHub(), "factory/plan-12"),
            "sub-issues": key(f"{repo}/issues/12/sub_issues", per),
            "a step's pull requests": pulls_key(FakeGitHub(), "factory/step-102"),
            "an open step's pull requests": pulls_key(FakeGitHub(), "factory/step-101"),
        }
        for name, request in failing.items():
            with self.subTest(name):
                github = steps_phase(fix=(issue_json(13),))
                github.raises[request] = GitHubError(0, "answered more than 10000000 bytes")

                issues = snapshot.fetch(github, CONFIG, BOT).issues

                self.assertEqual([issue.number for issue in issues], [12, 13])
                epic = issues[0]
                self.assertEqual((epic.kind, epic.unreadable, epic.trigger_actor, epic.comments, epic.pull_request),
                                 ("epic", True, None, (), None))
                self.assertEqual((epic.labels, epic.open, epic.epic), (("factory:epic",), True, None))
                self.assertFalse(issues[1].unreadable)

    def test_a_failing_request_about_the_merge_commit_or_the_current_pull_request_makes_the_epic_unreadable(self) -> None:
        github = steps_phase(merge_sha=False)
        github.raises[key(f"{github.repo}/pulls/41")] = GitHubError(404, "gone")
        self.assertEqual([(i.number, i.unreadable) for i in snapshot.fetch(github, CONFIG, BOT).issues], [(12, True)])

        for path in ("issues/40/comments", "pulls/40/reviews", f"commits/{HEAD}/check-runs"):
            with self.subTest(path=path):
                github = github_with([], epics=[epic_json(12)])
                add_epic_history(github, 12, design=[design_pull(40)])
                github.raises[key(f"{github.repo}/{path}", {"per_page": "100"})] = GitHubError(0, "too large")

                (epic,) = snapshot.fetch(github, CONFIG, BOT).issues

                self.assertEqual((epic.unreadable, epic.pull_request), (True, None))

    def test_a_rate_limit_anywhere_in_an_epic_still_ends_the_fetch(self) -> None:
        per = {"per_page": "100"}
        for path, params in (
            ("issues/12/events", per), ("issues/12/sub_issues", per), ("issues/101/comments", per),
            ("issues/60/comments", per), ("pulls/60/reviews", per),
        ):
            with self.subTest(path=path):
                github = steps_phase()
                github.raises[key(f"{github.repo}/{path}", params)] = RateLimited(429, "limit", 0.0)

                with self.assertRaises(RateLimited):
                    snapshot.fetch(github, CONFIG, BOT)

        github = steps_phase()
        github.raises[pulls_key(github, "factory/step-101")] = RateLimited(429, "limit", 0.0)
        with self.assertRaises(RateLimited):
            snapshot.fetch(github, CONFIG, BOT)

    def test_a_failing_request_of_an_open_step_makes_only_that_step_unreadable(self) -> None:
        per = {"per_page": "100"}
        for path in ("issues/101/comments", "issues/60/comments", "pulls/60/reviews", f"commits/{HEAD}/check-runs"):
            with self.subTest(path=path):
                github = steps_phase()
                github.raises[key(f"{github.repo}/{path}", per)] = GitHubError(0, "too large")

                found = by_number(github)

                step = found[101]
                self.assertEqual((step.unreadable, step.trigger_actor, step.comments, step.pull_request),
                                 (True, None, (), None))
                self.assertEqual((step.kind, step.step, step.open), ("step", snapshot.StepLink(12, "S1", DIGEST), True))
                self.assertEqual((found[12].unreadable, found[12].epic.steps), (False, (101, 102)))
                self.assertFalse(found[102].unreadable)


class EpicOddJsonTest(unittest.TestCase):
    def test_odd_json_in_an_epics_lists_and_history_does_not_crash(self) -> None:
        odd_entry = {"number": 201, "labels": [{"name": "factory:step"}], "user": None, "body": None, "state": 3, "id": "x"}
        github = github_with([], epics=[
            "text", None, 5, epic_json(0), epic_json(-1), epic_json("7"), epic_json(True), epic_json(12),
            {"number": 13, "user": 3, "labels": None, "state": None},
        ])
        add_epic_history(
            github, 12,
            events=["x", None, {"event": "labeled", "label": None}, {"event": "labeled", "label": {"name": 3}}],
            comments=["x", 5, {"id": 4, "user": None, "body": None}],
            design=["x", {"number": "y"}, {"number": 40, "head": "ref"}, merged(design_pull(41), merged_at=5)],
            plan=[{**merged(plan_pull(42)), "merge_commit_sha": ["b"]}, 7],
        )
        github.answers[key(f"{github.repo}/pulls/42")] = "text"
        add_epic_history(github, 13)
        add_sub_issues(github, 12, ["x", None, 7, ["y"], {"number": 5}, {"number": 0, "labels": [{"name": "factory:step"}]},
                                    odd_entry, step_json(101, 12)])
        add_step_history(github, 101)

        found = by_number(github)

        self.assertEqual(sorted(found), [12, 13, 101, 201])
        self.assertEqual((found[12].epic.design.number, found[12].epic.design.merged_at), (41, ""))
        self.assertEqual((found[12].epic.plan.merge_commit_sha, found[12].epic.steps), ("", (101,)))
        odd = found[201]
        self.assertEqual((odd.kind, odd.open, odd.author, odd.author_id, odd.database_id, odd.step, odd.trigger_actor),
                         ("step", False, "", 0, 0, None, None))
        self.assertEqual((found[13].kind, found[13].author, found[13].labels), ("epic", "", ()))

    def test_an_odd_main_answer_gives_no_main_sha(self) -> None:
        answers = [
            {"object": {"sha": "xyz"}}, {"object": {"sha": "A" * 40}}, {"object": {"sha": "a" * 41}},
            {"object": {"sha": 5}}, {"object": None}, {"object": ["a" * 40]}, {}, ["x"], "text", None,
        ]
        for answer in answers:
            with self.subTest(answer=answer):
                github = github_with([])
                github.answers[key(f"{github.repo}/git/ref/heads/main")] = answer

                self.assertEqual(snapshot.fetch(github, CONFIG, BOT).main_sha, "")


class MainShaTest(unittest.TestCase):
    def test_main_is_read_after_every_list_of_pull_requests(self) -> None:
        github = steps_phase()
        recording = Recording(github.answers)

        snapshot.fetch(recording, CONFIG, BOT)

        main = key(f"{github.repo}/git/ref/heads/main")
        self.assertEqual(recording.reads[-1], main)
        self.assertEqual(recording.reads.count(main), 1)

    def test_a_failing_read_of_main_gives_no_main_sha_and_the_poll_goes_on(self) -> None:
        github = github_with([issue_json(12)])
        github.raises[key(f"{github.repo}/git/ref/heads/main")] = GitHubError(404, "gone")

        result = snapshot.fetch(github, CONFIG, BOT)

        self.assertEqual((result.main_sha, [issue.number for issue in result.issues]), ("", [12]))

    def test_a_rate_limit_reading_main_ends_the_fetch(self) -> None:
        github = github_with([])
        github.raises[key(f"{github.repo}/git/ref/heads/main")] = RateLimited(429, "limit", 0.0)

        with self.assertRaises(RateLimited):
            snapshot.fetch(github, CONFIG, BOT)


class RequestCountTest(unittest.TestCase):
    """The complete list of requests of a poll with one open epic: a later change that adds one shows up here."""

    def reads(self, github: FakeGitHub) -> list[tuple]:
        recording = Recording(github.answers)
        snapshot.fetch(recording, CONFIG, BOT)
        return recording.reads

    def lists(self, github: FakeGitHub) -> list[tuple]:
        repo = github.repo
        return [
            key(f"{repo}/issues", EPIC_OPEN_LIST), key(f"{repo}/issues", EPIC_CLOSED_LIST),
            key(f"{repo}/issues", OPEN_LIST), key(f"{repo}/issues", CLOSED_LIST),
        ]

    def tail(self, github: FakeGitHub) -> list[tuple]:
        repo = github.repo
        return [key(f"{repo}/issues", HALT_LIST), key(f"{repo}/contents/apps"), key(f"{repo}/git/ref/heads/main")]

    def epic_reads(self, github: FakeGitHub) -> list[tuple]:
        repo = github.repo
        return [
            key(f"{repo}/issues/12/events", {"per_page": "100"}), key(f"{repo}/issues/12/comments", {"per_page": "100"}),
            pulls_key(github, "factory/design-12"), pulls_key(github, "factory/plan-12"),
        ]

    def pull_reads(self, github: FakeGitHub, number: int) -> list[tuple]:
        repo = github.repo
        return [
            key(f"{repo}/commits/{HEAD}/check-runs", {"per_page": "100"}),
            key(f"{repo}/issues/{number}/comments", {"per_page": "100"}),
            key(f"{repo}/pulls/{number}/reviews", {"per_page": "100"}),
        ]

    def test_an_epic_in_the_design_phase(self) -> None:
        github = github_with([], epics=[epic_json(12)])
        add_epic_history(github, 12, design=[design_pull(40)])

        self.assertEqual(
            self.reads(github),
            [*self.lists(github), *self.epic_reads(github), *self.pull_reads(github, 40), *self.tail(github)],
        )

    def test_an_epic_in_the_plan_phase(self) -> None:
        github = github_with([], epics=[epic_json(12)])
        add_epic_history(github, 12, design=[merged(design_pull(40))], plan=[plan_pull(41)])

        self.assertEqual(
            self.reads(github),
            [*self.lists(github), *self.epic_reads(github), *self.pull_reads(github, 41), *self.tail(github)],
        )

    def test_an_epic_in_the_steps_phase_with_two_steps_and_two_strangers(self) -> None:
        github = steps_phase()
        repo = github.repo

        self.assertEqual(
            self.reads(github),
            [
                *self.lists(github), *self.epic_reads(github), key(f"{repo}/issues/12/sub_issues", {"per_page": "100"}),
                pulls_key(github, "factory/step-101"), pulls_key(github, "factory/step-102"),
                key(f"{repo}/issues/101/comments", {"per_page": "100"}), *self.pull_reads(github, 60),
                *self.tail(github),
            ],
        )

    def test_a_merge_commit_missing_from_the_list_adds_one_request(self) -> None:
        github = steps_phase(merge_sha=False)
        github.answers[key(f"{github.repo}/pulls/41")] = {"merge_commit_sha": MERGE_SHA}

        reads = self.reads(github)

        position = reads.index(pulls_key(github, "factory/plan-12"))
        self.assertEqual(reads[position + 1], key(f"{github.repo}/pulls/41"))
        self.assertEqual(len(reads), 19)

    def test_closed_epics_add_no_request_beyond_their_list(self) -> None:
        github = github_with([], closed_epics=[epic_json(30, state="closed", labels=("factory:epic", "status:failed"))])

        self.assertEqual(self.reads(github), [*self.lists(github), *self.tail(github)])


class StepLinkTest(unittest.TestCase):
    GOOD = {"kind": "step", "epic": 12, "step": "S1", "digest": DIGEST}

    def link(self, body: str, author_id: int = BOT.user_id, bot: Bot = BOT) -> snapshot.StepLink | None:
        return snapshot.step_link(body, author_id, bot)

    def test_the_last_marker_of_the_bots_body_gives_the_link(self) -> None:
        body = step_body(12)

        self.assertEqual(self.link(body), snapshot.StepLink(12, "S1", DIGEST))

    def test_a_body_not_written_by_the_bot_gives_no_link(self) -> None:
        body = markers.encode(self.GOOD)

        for author_id in (STRANGER, 0, BOT.user_id + 1, -BOT.user_id):
            with self.subTest(author_id=author_id):
                self.assertIsNone(self.link(body, author_id))
        self.assertIsNone(self.link(body, 0, Bot("", 0)))
        self.assertIsNone(self.link(body, BOT.user_id, Bot(BOT.login, 0)))

    def test_only_the_last_marker_counts(self) -> None:
        other = markers.encode({"kind": "run", "outcome": "done"})
        broken = "<!-- factory:v1 {oops -->"
        good = markers.encode(self.GOOD)

        self.assertIsNone(self.link(f"{good}\ntext\n{other}"))
        self.assertIsNone(self.link(f"{good}\n{broken}"))
        self.assertIsNone(self.link("no marker at all"))
        self.assertEqual(self.link(f"{other}\ntext\n{good}"), snapshot.StepLink(12, "S1", DIGEST))

    def test_each_field_of_the_marker_is_checked(self) -> None:
        bad = {
            "kind": ["summary", None, 3, ["step"]],
            "epic": [0, -1, True, "12", 1.5, None, [12]],
            "step": ["S0", "s1", "S01", "S12345", "", 1, None, "S1 ", "S\u0661", "S1\n", ["S1"]],
            "digest": ["d" * 63, "d" * 65, "D" * 64, "g" * 64, ["d" * 64], None, 5, ""],
        }
        for field, values in bad.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    self.assertIsNone(self.link(markers.encode({**self.GOOD, field: value})))
        for field in bad:
            with self.subTest(missing=field):
                self.assertIsNone(self.link(markers.encode({k: v for k, v in self.GOOD.items() if k != field})))

    def test_an_extra_key_does_not_matter(self) -> None:
        self.assertEqual(self.link(markers.encode({**self.GOOD, "more": 1})), snapshot.StepLink(12, "S1", DIGEST))


class SmallRecordsTest(unittest.TestCase):
    def test_the_bot_email_is_its_noreply_address(self) -> None:
        self.assertEqual(BOT.email, "4242+mk-factory[bot]@users.noreply.github.com")

    def test_the_branch_of_an_issue(self) -> None:
        self.assertEqual(snapshot.branch_for(12), "factory/fix-12")

    def test_the_branch_of_each_kind_of_work(self) -> None:
        for kind in ("fix", "design", "plan", "step"):
            with self.subTest(kind=kind):
                self.assertEqual(snapshot.branch_for(12, kind), f"factory/{kind}-12")

    def test_the_branch_of_an_unknown_kind_or_an_issue_below_one_is_refused(self) -> None:
        for number, kind in ((12, "epic"), (12, ""), (12, "fix-1"), (0, "fix"), (-3, "step"), (True, "fix")):
            with self.subTest(number=number, kind=kind):
                with self.assertRaises(ValueError):
                    snapshot.branch_for(number, kind)

    def test_the_work_branches_of_an_issue(self) -> None:
        self.assertEqual(snapshot.work_branches(12),
                         ("factory/fix-12", "factory/design-12", "factory/plan-12", "factory/step-12"))

    def test_the_kind_and_issue_of_a_work_branch(self) -> None:
        for kind in ("fix", "design", "plan", "step"):
            with self.subTest(kind=kind):
                self.assertEqual(snapshot.branch_kind(f"factory/{kind}-12"), (kind, 12))

    def test_a_name_that_is_no_work_branch_has_no_kind(self) -> None:
        for name in ("factory/fix-0", "factory/step-12x", "main", "", "factory/epic-12", "factory/fix-012",
                     "factory/fix-12\n", "x/factory/fix-12", "factory/fix-\u0661\u0662"):
            with self.subTest(name=name):
                self.assertIsNone(snapshot.branch_kind(name))

    def test_the_stages_that_open_a_pull_request_map_to_a_work_kind(self) -> None:
        self.assertEqual(snapshot.STAGE_KINDS,
                         {"fix_issue": "fix", "design": "design", "plan": "plan", "step": "step"})
        self.assertEqual((snapshot.EPIC_LABEL, snapshot.STEP_LABEL), ("factory:epic", "factory:step"))


class GithubTimeTest(unittest.TestCase):
    def test_the_one_form_github_writes_is_an_aware_utc_moment(self):
        parsed = snapshot.github_time("2026-01-01T10:30:05Z")
        self.assertEqual(parsed, datetime(2026, 1, 1, 10, 30, 5, tzinfo=timezone.utc))
        self.assertEqual(parsed.utcoffset(), timedelta(0))

    def test_anything_else_is_none(self):
        for text in ("", "2026-01-01 10:30:05", "2026-01-01T10:30:05", "2026-01-01T10:30:05+00:00",
                     "2026-01-01T10:30:05.000Z", " 2026-01-01T10:30:05Z", "2026-01-01T10:30:05Z\n",
                     "2026-13-01T10:30:05Z", "2026-02-30T10:30:05Z", "2026-01-01T25:30:05Z",
                     "٢026-01-01T10:30:05Z", None, 5, b"2026-01-01T10:30:05Z"):
            with self.subTest(text=text):
                self.assertIsNone(snapshot.github_time(text))


if __name__ == "__main__":
    unittest.main()
