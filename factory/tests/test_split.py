"""Tests for the split and the summary on GitHub: an in-memory GitHub, step texts built by compose, plans by the parser."""

import dataclasses
import hashlib
import unittest
from datetime import datetime, timezone

from factory import compose, epics, plan, snapshot, spool
from factory import config as factory_config
from factory.decide import FinishEpic, SyncSteps
from factory.epics import Write
from factory.github_api import GitHubError
from factory.snapshot import Bot, EpicDocuments, EpicState, Issue
from factory.split import MAX_CHECKLIST_BODY, MAX_SYNC_WRITES, SYNC_REASONS, Splitter, SyncResult
from factory.tests.fakes import FIRST_NUMBER, FakeGitHub

CONFIG = factory_config.load()
BOT = Bot("factory-test[bot]", 4242)
EPIC = 12
ROOT = "/repos/owner/name"
REPOSITORY = "owner/name"
DIRECTORY = "apps/demo/docs/epics/12-search"
PLAN_PATH = f"{DIRECTORY}/PLAN.md"
MAIN = "a" * 40
NOW = datetime(2026, 11, 27, 10, 15, 0, tzinfo=timezone.utc)
STEP_LABEL = "factory:step"
ISSUES = f"{ROOT}/issues"
SUB_ISSUES = f"{ROOT}/issues/{EPIC}/sub_issues"
EPIC_COMMENTS = f"{ROOT}/issues/{EPIC}/comments"
PAGE = {"per_page": "100"}
OPEN_STEPS = {"state": "open", "labels": STEP_LABEL, "per_page": "100"}
OWN_OPEN = {"state": "open", "creator": BOT.login, "per_page": "100"}  # the bot's open issues, labelled or not
STARTED_AT = "2026-01-01T00:00:00Z"


def key(path: str, params: dict | None = None) -> tuple:
    return (path, tuple(sorted((params or {}).items())))


def plan_text(*step_ids: str, title: str = "Title") -> str:
    lines = ["# Plan: Search", "", "Epic: #12", "", "## Overview", "", "The overview.", ""]
    for step_id in step_ids:
        lines += [
            f"## {step_id}: {title} {step_id}", "", "- **Depends on:** none", "- **Risk:** low",
            "- **Scope:** apps/demo", "", "### Acceptance criteria", "", "- It works.", "", "### Verification", "",
            "- `make check`", "",
        ]
    return "\n".join(lines)


def documents_of(*step_ids: str, title: str = "Title") -> EpicDocuments:
    text = plan_text(*step_ids, title=title)
    parsed = plan.parse(text, epic=EPIC)
    if not parsed.ok:
        raise AssertionError("the fixture plan must be valid")
    return EpicDocuments(MAIN, DIRECTORY, parsed, hashlib.sha256(text.encode("utf-8")).hexdigest())


class FlakyGitHub(FakeGitHub):
    """A FakeGitHub that fails its `fail_write`-th write once, with `fail_status`, before the write takes effect or,
    with `after_effect`, after it did (the answer was lost). Reads that nothing scripted answer with no comments and
    no pull requests, which is what a step issue that was just created has."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fail_write: int | None = None
        self.after_effect = False
        self.fail_status = 502
        self.writes_made = 0
        self.failed = False

    def get(self, path, params=None):
        found = key(path, params)
        quiet = path.endswith("/comments") or (path == f"{ROOT}/pulls" and "head" in (params or {}))
        if quiet and found not in self.answers:
            self.answers[found] = []
        return super().get(path, params)

    def _write(self, method, path, body):
        index = self.writes_made
        self.writes_made += 1
        failing = index == self.fail_write
        if failing and not self.after_effect:
            self.failed = True
            raise GitHubError(self.fail_status, f"{method} {path} failed")
        answer = super()._write(method, path, body)
        if failing:
            self.failed = True
            raise GitHubError(self.fail_status, f"{method} {path} failed")
        return answer


class World:
    """An epic with a plan on `main` and whatever step issues the splitter has made so far, as the next poll sees them."""

    def __init__(self, *step_ids: str, body: str = "Describe the epic.\n") -> None:
        self.github = FlakyGitHub(REPOSITORY, user={"login": BOT.login, "id": BOT.user_id})
        self.documents: EpicDocuments | None = documents_of(*step_ids)
        self.epic = {"number": EPIC, "id": 9_012, "state": "open", "body": body, "title": "An epic",
                     "user": {"login": "person", "id": 1}, "labels": [{"name": "factory:epic"}]}
        self.github.answers[key(f"{ISSUES}/{EPIC}")] = self.epic
        self.github.answers[key(SUB_ISSUES, PAGE)] = []
        self.github.answers[key(ISSUES, OPEN_STEPS)] = []
        self.reads = 0
        self.splitter = Splitter(self.github, CONFIG, BOT, self.read_documents)

    def read_documents(self, epic: Issue) -> EpicDocuments | None:
        self.reads += 1
        return self.documents

    @property
    def digest(self) -> str:
        return self.documents.digest

    def plan_is(self, *step_ids: str, title: str = "Title") -> None:
        self.documents = documents_of(*step_ids, title=title)

    def listing(self) -> list[dict]:
        return self.github.get_all(SUB_ISSUES, PAGE, max_pages=1)

    def step_issue(self, entry: dict) -> Issue:
        user = entry["user"]
        body = entry["body"] or ""  # GitHub gives null for no body, which the snapshot reads as an empty one
        return Issue(
            entry["number"], entry["title"], body, user["login"], entry["state"] == "open",
            tuple(label["name"] for label in entry["labels"]), None, (), None, kind="step", author_id=user["id"],
            database_id=entry["id"], state_reason=entry["state_reason"] or "",
            step=snapshot.step_link(body, user["id"], BOT))

    def epic_issue(self) -> Issue:
        issues = [self.step_issue(entry) for entry in self.listing()]
        state = EpicState(None, None, tuple(issue.number for issue in issues))
        return Issue(EPIC, "An epic", self.github.issue(EPIC)["body"], "person", True, ("factory:epic",), "person", (),
                     None, kind="epic", author_id=1, database_id=9_012, epic=state)

    def poll(self, started: tuple[int, ...] = ()) -> SyncSteps | None:
        """What the decision plans from what GitHub shows now: the next poll's `SyncSteps`, or None for a split in sync."""
        epic = self.epic_issue()
        issues = {issue.number: issue for issue in (self.step_issue(entry) for entry in self.listing())}
        by_id, duplicates = epics.step_issues(epic, issues)
        standings = {issue.number: epics.standing(issue, issue.number in started)
                     for issue in (*by_id.values(), *duplicates)}
        writes = epics.planned_writes(epic, self.documents, by_id, duplicates, standings, REPOSITORY)
        return SyncSteps(EPIC, self.digest, writes) if writes else None

    def run(self, action: SyncSteps | None = None) -> SyncResult:
        return self.splitter.sync(self.epic_issue(), action or self.poll())

    def sync(self, action: SyncSteps | None = None) -> int:
        """The number of writing requests a sync made."""
        return self.run(action).written

    def converge(self, rounds: int = 12) -> int:
        """Poll and sync until the split is in sync, as the dispatcher does; a failed request ends one round only."""
        for done in range(rounds):
            action = self.poll()
            if action is None:
                return done
            try:
                self.splitter.sync(self.epic_issue(), action)
            except GitHubError:
                pass
        raise AssertionError("the split did not settle")

    def action(self, *writes: Write) -> SyncSteps:
        return SyncSteps(EPIC, self.digest, tuple(writes))

    def issue_of(self, step_id: str) -> dict:
        """The step issue the listing shows for the step, as GitHub gives it now."""
        [entry] = [e for e in self.listing() if snapshot.step_link(e["body"], e["user"]["id"], BOT).step_id == step_id]
        return self.github.issue(entry["number"])

    def writes(self, method: str, path: str) -> list:
        return [body for called_method, called, body in self.github.calls if (called_method, called) == (method, path)]

    def open_issues_of_steps(self) -> dict[str, list[dict]]:
        """The open step issues of the bot in the fake's own store, by step: whatever a listing would show of them."""
        found: dict[str, list[dict]] = {}
        for issue in self.github.created_issues():
            link = snapshot.step_link(issue["body"], issue["user"]["id"], BOT)
            if issue["state"] == "open" and link is not None and link.epic == EPIC:
                found.setdefault(link.step_id, []).append(issue)
        return found

    def comments_of(self, number: int, *comments: tuple[int, str, int, str]) -> None:
        self.github.answers[key(f"{ROOT}/issues/{number}/comments", PAGE)] = [
            {"id": comment_id, "user": {"login": login, "id": user_id}, "created_at": STARTED_AT, "body": text}
            for comment_id, login, user_id, text in comments]

    def pulls_of(self, number: int, *pulls: dict) -> None:
        branch = f"factory/step-{number}"
        self.github.answers[key(f"{ROOT}/pulls", {"head": f"owner:{branch}", "state": "all", "per_page": "10"})] = [
            {"head": {"ref": branch}, **pull} for pull in pulls]


def run_comment(number: int) -> str:
    return compose.run_comment(job_id=spool.new_job_id("step", number, NOW), stage="step", outcome="needs_input",
                               duration_seconds=5, model="some-model", summary="A question.", questions=["Which?"])


def step_entry(step: plan.Step, number: int, *, id: int, user: tuple[str, int] = (BOT.login, BOT.user_id),
               epic: int = EPIC, state: str = "open", labels: tuple[str, ...] = (STEP_LABEL,)) -> dict:
    """An issue as GitHub lists it that holds the step body of `step`."""
    body = compose.step_body(step, epic=epic, repository=REPOSITORY, plan_path=f"apps/demo/docs/epics/{epic}-search/PLAN.md")
    return {"number": number, "id": id, "title": compose.step_title(step), "body": body, "state": state,
            "state_reason": None, "user": {"login": user[0], "id": user[1]}, "labels": [{"name": n} for n in labels]}


class CreateTest(unittest.TestCase):
    def test_a_sync_creates_and_attaches_each_missing_step_issue_in_plan_order(self):
        world = World("S1", "S2", "S3")
        self.assertEqual(world.sync(), 6)
        parsed = world.documents.plan
        created = world.writes("POST", ISSUES)
        self.assertEqual([body["title"] for body in created], [compose.step_title(step) for step in parsed.steps])
        for body, step in zip(created, parsed.steps):
            self.assertEqual(body["body"], compose.step_body(step, epic=EPIC, repository=REPOSITORY, plan_path=PLAN_PATH))
            self.assertEqual(body["labels"], [STEP_LABEL])
        numbers = [FIRST_NUMBER, FIRST_NUMBER + 1, FIRST_NUMBER + 2]
        attached = [body["sub_issue_id"] for body in world.writes("POST", SUB_ISSUES)]
        self.assertEqual(attached, [world.github.issue(number)["id"] for number in numbers])
        order = [(method, path) for method, path, _ in world.github.calls]
        self.assertEqual(order, [("POST", ISSUES), ("POST", SUB_ISSUES)] * 3)

    def test_the_checklist_follows_once_every_step_has_its_issue(self):
        world = World("S1", "S2")
        self.assertEqual(world.sync(), 4)
        [write] = world.poll().writes
        self.assertEqual(write.kind, "checklist")
        self.assertEqual(world.sync(), 1)
        entries = [compose.ChecklistEntry(step.id, step.title, FIRST_NUMBER + index, False)
                   for index, step in enumerate(world.documents.plan.steps)]
        self.assertEqual(compose.checklist_of(world.github.issue(EPIC)["body"]), compose.checklist(entries))
        self.assertIsNone(world.poll())

    def test_two_polls_that_decide_the_same_split_make_the_writes_once(self):
        world = World("S1", "S2", "S3")
        first, second = world.poll(), world.poll()
        self.assertEqual(first, second)
        self.assertEqual(world.sync(first), 6)
        self.assertEqual(world.sync(second), 0)
        self.assertEqual(len(world.writes("POST", ISSUES)), 3)
        self.assertEqual(len(world.writes("POST", SUB_ISSUES)), 3)

    def test_a_label_github_dropped_is_added_before_the_issue_is_attached(self):
        world = World("S1")
        world.github.drop_labels = True
        self.assertEqual(world.sync(), 3)
        labels = f"{ROOT}/issues/{FIRST_NUMBER}/labels"
        self.assertEqual([(m, p) for m, p, _ in world.github.calls],
                         [("POST", ISSUES), ("POST", labels), ("POST", SUB_ISSUES)])
        self.assertEqual(world.writes("POST", labels), [{"labels": [STEP_LABEL]}])
        self.assertEqual([label["name"] for label in world.github.issue(FIRST_NUMBER)["labels"]], [STEP_LABEL])

    def test_an_answer_without_the_new_issues_number_and_id_is_an_error_naming_no_text(self):
        world = World("S1")
        world.github.responses[("POST", ISSUES)] = {"title": "nothing useful"}
        with self.assertRaises(GitHubError) as raised:
            world.sync()
        self.assertNotIn(compose.step_title(world.documents.plan.steps[0]), str(raised.exception))
        self.assertEqual(world.writes("POST", SUB_ISSUES), [])


class GuardTest(unittest.TestCase):
    """The create's guard: an issue of the bot that names this epic and this step is never created again."""

    def create_for(self, world: World, step_id: str = "S1") -> SyncSteps:
        step = world.documents.plan.step(step_id)
        text = (compose.step_title(step), compose.step_body(step, epic=EPIC, repository=REPOSITORY, plan_path=PLAN_PATH))
        return world.action(Write("create", step_id, 0, *text))

    def test_an_orphan_from_an_interrupted_create_is_attached_and_not_created_again(self):
        world = World("S1", "S2", "S3")
        orphan = step_entry(world.documents.plan.step("S1"), 31, id=777)
        world.github.answers[key(ISSUES, OPEN_STEPS)] = [orphan]
        self.assertEqual(world.sync(), 5)
        self.assertEqual(world.writes("POST", SUB_ISSUES)[0], {"sub_issue_id": 777})
        self.assertEqual(len(world.writes("POST", ISSUES)), 2)
        titles = [body["title"] for body in world.writes("POST", ISSUES)]
        self.assertEqual(titles, [compose.step_title(world.documents.plan.step(s)) for s in ("S2", "S3")])

    def test_an_orphan_without_its_label_is_labelled_and_attached_and_not_created_again(self):
        world = World("S1")
        orphan = step_entry(world.documents.plan.step("S1"), 31, id=777, labels=())
        world.github.answers[key(ISSUES, OWN_OPEN)] = [orphan]  # GitHub dropped its label: only this listing has it
        self.assertEqual(world.sync(self.create_for(world)), 2)
        self.assertEqual(world.writes("POST", ISSUES), [])
        self.assertEqual(world.writes("POST", f"{ROOT}/issues/31/labels"), [{"labels": [STEP_LABEL]}])
        self.assertEqual(world.writes("POST", SUB_ISSUES), [{"sub_issue_id": 777}])

    def test_a_labelled_orphan_the_unlabelled_listing_shows_is_only_attached(self):
        world = World("S1")
        orphan = step_entry(world.documents.plan.step("S1"), 31, id=777)
        world.github.answers[key(ISSUES, OWN_OPEN)] = [orphan]
        self.assertEqual(world.sync(self.create_for(world)), 1)
        self.assertEqual(world.writes("POST", SUB_ISSUES), [{"sub_issue_id": 777}])
        self.assertEqual(world.writes("POST", f"{ROOT}/issues/31/labels"), [])

    def test_the_repair_of_an_orphan_without_its_label_needs_room_for_both_requests(self):
        world = World(*(f"S{n}" for n in range(1, 5)))
        world.github.drop_labels = True  # each create costs its issue, its label and its attach
        orphan = step_entry(world.documents.plan.step("S4"), 31, id=777, labels=())
        world.github.answers[key(ISSUES, OWN_OPEN)] = [orphan]
        creates = [Write("create", step.id, 0, compose.step_title(step),
                         compose.step_body(step, epic=EPIC, repository=REPOSITORY, plan_path=PLAN_PATH))
                   for step in world.documents.plan.steps]
        # S1 to S3 take 9 requests; S4's orphan needs a label and an attach, which would make 11: it waits for the
        # next sync instead of being labelled and left unattached
        self.assertEqual(world.sync(world.action(*creates)), 9)
        self.assertEqual(world.writes("POST", f"{ROOT}/issues/31/labels"), [])
        self.assertNotIn({"sub_issue_id": 777}, world.writes("POST", SUB_ISSUES))

    def test_an_unlabelled_issue_that_is_not_the_bots_step_issue_of_this_step_is_left_alone(self):
        step = documents_of("S1").plan.step("S1")
        other = documents_of("S1", "S2").plan.step("S2")
        cases = {
            "a stranger's copy of the marker": step_entry(step, 31, id=777, user=("stranger", 9), labels=()),
            "the bot's name with another id": step_entry(step, 31, id=777, user=(BOT.login, 77), labels=()),
            "another epic's": step_entry(step, 31, id=777, epic=99, labels=()),
            "another step's": step_entry(other, 31, id=777, labels=()),
            "a pull request": {**step_entry(step, 31, id=777, labels=()), "pull_request": {}},
        }
        for name, entry in cases.items():
            with self.subTest(name):
                world = World("S1", "S2")
                world.github.answers[key(ISSUES, OWN_OPEN)] = [entry]
                self.assertEqual(world.sync(self.create_for(world)), 2)
                self.assertEqual(len(world.writes("POST", ISSUES)), 1)
                self.assertEqual(world.writes("POST", f"{ROOT}/issues/31/labels"), [])
                self.assertNotIn({"sub_issue_id": 777}, world.writes("POST", SUB_ISSUES))

    def test_an_open_issue_of_the_step_that_another_parent_holds_stops_the_sync_at_the_attach_and_repeats(self):
        """A known limit: an issue the factory made for this step that a person attached to another parent can be
        attached to one parent only, so the attach is refused (422) on every poll and the epic's split stays stopped
        until a person detaches or closes that issue. The sync still creates no second issue for the step."""
        world = World("S1")
        step = world.documents.plan.step("S1")
        elsewhere = world.github.post(ISSUES, {
            "title": compose.step_title(step), "labels": [STEP_LABEL],
            "body": compose.step_body(step, epic=EPIC, repository=REPOSITORY, plan_path=PLAN_PATH)})
        world.github.post(f"{ROOT}/issues/99/sub_issues", {"sub_issue_id": elsewhere["id"]})
        world.github.calls.clear()
        for _ in range(2):
            with self.assertRaises(GitHubError) as raised:
                world.sync(self.create_for(world))
            self.assertEqual(raised.exception.status, 422)
        self.assertEqual(world.writes("POST", ISSUES), [])
        self.assertEqual(len(world.open_issues_of_steps()["S1"]), 1)
        self.assertEqual(world.listing(), [])

    def test_an_issue_the_epic_lists_already_is_neither_created_nor_attached_again(self):
        for state in ("open", "closed"):
            with self.subTest(state):
                world = World("S1")
                shown = step_entry(world.documents.plan.step("S1"), 31, id=777, state=state)
                world.github.answers[key(SUB_ISSUES, PAGE)] = [shown]
                self.assertEqual(world.sync(self.create_for(world)), 0)
                self.assertEqual(world.github.calls, [])

    def test_the_lowest_numbered_issue_of_the_step_is_the_one_attached(self):
        world = World("S1")
        step = world.documents.plan.step("S1")
        world.github.answers[key(ISSUES, OPEN_STEPS)] = [step_entry(step, 41, id=901), step_entry(step, 33, id=902)]
        self.assertEqual(world.sync(self.create_for(world)), 1)
        self.assertEqual(world.writes("POST", SUB_ISSUES), [{"sub_issue_id": 902}])

    def test_an_issue_that_is_not_the_bots_step_issue_of_this_epic_does_not_stop_the_create(self):
        step = documents_of("S1").plan.step("S1")
        other = documents_of("S1", "S2").plan.step("S2")
        cases = {
            "another account's copy": step_entry(step, 31, id=777, user=("stranger", 9)),
            "the bot's name with another id": step_entry(step, 31, id=777, user=(BOT.login, 77)),
            "another epic's": step_entry(step, 31, id=777, epic=99),
            "another step's": step_entry(other, 31, id=777),
        }
        for name, entry in cases.items():
            with self.subTest(name):
                world = World("S1", "S2")
                world.github.answers[key(ISSUES, OPEN_STEPS)] = [entry]
                self.assertEqual(world.sync(self.create_for(world)), 2)
                self.assertEqual(len(world.writes("POST", ISSUES)), 1)

    def test_a_422_from_an_attach_that_a_fresh_listing_shows_done_is_tolerated(self):
        world = World("S1")
        world.github.fail_write, world.github.after_effect, world.github.fail_status = 1, True, 422
        self.assertEqual(world.sync(), 2)
        self.assertTrue(world.github.failed)
        self.assertEqual(len(world.listing()), 1)

    def test_a_422_from_an_attach_that_nothing_shows_is_raised(self):
        world = World("S1")
        world.github.fail_write, world.github.fail_status = 1, 422
        with self.assertRaises(GitHubError) as raised:
            world.sync()
        self.assertEqual(raised.exception.status, 422)
        self.assertEqual(world.listing(), [])

    def test_any_other_failure_of_an_attach_is_raised_even_when_the_issue_is_attached(self):
        world = World("S1")
        world.github.fail_write, world.github.after_effect = 1, True
        with self.assertRaises(GitHubError):
            world.sync()


class InterruptionTest(unittest.TestCase):
    def converged(self, world: World) -> None:
        parsed = world.documents.plan
        entries = world.listing()
        self.assertEqual(len(entries), len(parsed.steps))  # attached once each
        # no duplicate and no orphan, counted in the store itself: a listing by label cannot show an unlabelled one
        stored = world.open_issues_of_steps()
        self.assertEqual({step_id: len(issues) for step_id, issues in stored.items()},
                         {step.id: 1 for step in parsed.steps})
        for issue in (issues[0] for issues in stored.values()):
            self.assertEqual([label["name"] for label in issue["labels"]], [STEP_LABEL])
        checklist = []
        for step in parsed.steps:
            [entry] = [e for e in entries if snapshot.step_link(e["body"], e["user"]["id"], BOT).step_id == step.id]
            self.assertEqual(entry["title"], compose.step_title(step))
            self.assertEqual(entry["body"], compose.step_body(step, epic=EPIC, repository=REPOSITORY, plan_path=PLAN_PATH))
            self.assertEqual(entry["state"], "open")
            checklist.append(compose.ChecklistEntry(step.id, step.title, entry["number"], False))
        self.assertEqual(compose.checklist_of(world.github.issue(EPIC)["body"]), compose.checklist(checklist))

    def test_a_sync_interrupted_after_each_of_its_writes_and_repeated_ends_in_the_same_state(self):
        # three creates, three attaches and the checklist; and a label added after each create when GitHub drops it
        for drop_labels, expected in ((False, 7), (True, 10)):
            clean = World("S1", "S2", "S3")
            clean.github.drop_labels = drop_labels
            clean.converge()
            total = clean.github.writes_made
            self.assertEqual(total, expected)
            for index in range(total):
                for after_effect in (False, True):
                    with self.subTest(drop_labels=drop_labels, write=index, answer_lost=after_effect):
                        world = World("S1", "S2", "S3")
                        world.github.drop_labels = drop_labels
                        world.github.fail_write, world.github.after_effect = index, after_effect
                        world.converge()
                        self.assertTrue(world.github.failed)
                        self.converged(world)

    def test_an_issue_created_without_its_label_is_found_by_the_next_sync_whatever_stopped_the_first(self):
        for stopped_at, after_effect in ((1, False), (1, True), (2, False)):  # the label, the label's answer, the attach
            with self.subTest(stopped_at=stopped_at, answer_lost=after_effect):
                world = World("S1")
                world.github.drop_labels = True
                world.github.fail_write, world.github.after_effect = stopped_at, after_effect
                with self.assertRaises(GitHubError):
                    world.sync()
                world.converge()
                self.assertEqual(len(world.writes("POST", ISSUES)), 1)
                self.converged(world)

    def test_a_stranger_s_open_issue_with_a_copied_marker_is_never_labelled_attached_or_counted(self):
        for drop_labels in (False, True):
            with self.subTest(drop_labels=drop_labels):
                world = World("S1")
                world.github.drop_labels = drop_labels
                copy = step_entry(world.documents.plan.step("S1"), 31, id=777, user=("stranger", 9), labels=())
                world.github.answers[key(ISSUES, OWN_OPEN)] = [copy]
                world.converge()
                self.assertEqual(world.writes("POST", f"{ROOT}/issues/31/labels"), [])
                self.assertNotIn({"sub_issue_id": 777}, world.writes("POST", SUB_ISSUES))
                self.assertEqual({step_id: len(issues) for step_id, issues in world.open_issues_of_steps().items()},
                                 {"S1": 1})
                self.converged(world)

    def test_the_failure_of_a_request_ends_the_sync_where_it_happened(self):
        world = World("S1", "S2")
        world.github.fail_write = 2  # the second step's create
        with self.assertRaises(GitHubError):
            world.sync()
        self.assertEqual([m for m, _, _ in world.github.calls], ["POST", "POST"])  # the first step's create and attach
        self.assertEqual(len(world.listing()), 1)


class DigestTest(unittest.TestCase):
    def test_a_plan_whose_digest_changed_between_the_decision_and_the_sync_makes_no_write(self):
        world = World("S1", "S2")
        action = world.poll()
        world.plan_is("S1", "S2", "S3")
        self.assertEqual(world.run(action), SyncResult(0, "plan-changed"))
        self.assertEqual(world.github.calls, [])
        self.assertEqual(world.sync(world.poll()), 6)  # the next poll decides again, on the new plan

    def test_a_digest_that_is_not_64_lower_case_hex_digits_makes_no_write_and_reads_nothing(self):
        world = World("S1")
        for digest in ("", "abc", "A" * 64, "g" * 64, "a" * 63, "a" * 65, "a" * 64 + "\n"):
            with self.subTest(digest=digest):
                action = SyncSteps(EPIC, digest, world.poll().writes)
                self.assertEqual(world.run(action), SyncResult(0, "bad-action"))
        self.assertEqual((world.reads, world.github.calls), (0, []))

    def test_documents_that_cannot_be_read_or_used_make_no_write(self):
        world = World("S1")
        action = world.poll()
        directory = EpicDocuments(MAIN, DIRECTORY, None, "")
        broken = EpicDocuments(MAIN, DIRECTORY, plan.parse("not a plan", epic=EPIC), world.digest)
        cases = {"none": None, "no plan": directory, "a plan that is not ok": broken}
        for name, documents in cases.items():
            with self.subTest(name):
                world.documents = documents
                self.assertEqual(world.splitter.sync(world.epic_issue(), action), SyncResult(0, "no-documents"))
                self.assertEqual(world.github.calls, [])

    def test_an_action_for_another_issue_is_refused_before_anything_is_read(self):
        world = World("S1")
        action = dataclasses.replace(world.poll(), issue=EPIC + 1)
        with self.assertRaises(ValueError):
            world.sync(action)
        self.assertEqual(world.github.calls, [])

    def test_a_write_of_an_unknown_kind_is_refused(self):
        world = World("S1")
        with self.assertRaises(ValueError):
            world.sync(world.action(Write("close-everything")))


class EpicStateTest(unittest.TestCase):
    """The epic itself is read afresh: nothing is written for one that is closed or no longer an epic."""

    CHANGES = {
        "closed": {"state": "closed"},
        "without the epic label": {"labels": [{"name": "factory:fix"}]},
        "without any label": {"labels": []},
    }

    def test_an_epic_closed_or_unlabelled_between_the_decision_and_the_sync_gets_no_write(self):
        for name, change in self.CHANGES.items():
            with self.subTest(name):
                world = World("S1", "S2")
                action = world.poll()
                world.epic.update(change)
                self.assertEqual(world.run(action), SyncResult(0, "not-an-epic"))
                self.assertEqual(world.github.calls, [])
                self.assertEqual(world.reads, 0)

    def test_an_epic_that_is_open_and_labelled_is_written_to(self):
        world = World("S1")
        self.assertEqual(world.run(), SyncResult(2, "done"))

    def test_an_answer_for_the_epic_that_is_not_an_issue_stops_the_sync_with_an_error(self):
        world = World("S1")
        action, epic = world.poll(), world.epic_issue()
        world.github.answers[key(f"{ISSUES}/{EPIC}")] = ["not an issue"]
        with self.assertRaises(GitHubError):
            world.splitter.sync(epic, action)
        self.assertEqual(world.github.calls, [])

    def test_the_summary_of_an_epic_that_is_closed_or_unlabelled_is_not_posted(self):
        for name, change in self.CHANGES.items():
            with self.subTest(name):
                world = World("S1", "S2")
                world.comments_of(EPIC)
                world.epic.update(change)
                self.assertFalse(world.splitter.finish(world.epic_issue(), FinishEpic(EPIC, FinishTest.ENTRIES)))
                self.assertEqual(world.github.calls, [])

    def test_the_epic_is_read_at_the_start_of_a_sync_and_again_just_before_the_checklist_is_written(self):
        epic_path = f"{ISSUES}/{EPIC}"
        world = World("S1", body="Text.\n")
        steps = world.documents.plan.steps
        creates = [Write("create", step.id, 0, compose.step_title(step), compose.step_body(
            step, epic=EPIC, repository=REPOSITORY, plan_path=PLAN_PATH)) for step in steps]
        section = compose.checklist([compose.ChecklistEntry("S1", "Title S1", FIRST_NUMBER, False)])
        self.assertEqual(world.sync(world.action(*creates, Write("checklist", body=section))), 3)
        self.assertEqual(world.github.gets.count(epic_path), 2)
        self.assertEqual(world.github.issue(EPIC)["body"], "Text.\n\n" + section)

    def test_a_persons_edit_that_lands_during_the_sync_is_kept_by_the_checklist_write(self):
        """The body is taken as GitHub gives it at the write, not as the sync's first read gave it."""
        world = World("S1", body="Text.\n")
        step = world.documents.plan.steps[0]
        create = Write("create", step.id, 0, compose.step_title(step), compose.step_body(
            step, epic=EPIC, repository=REPOSITORY, plan_path=PLAN_PATH))
        section = compose.checklist([compose.ChecklistEntry("S1", "Title S1", FIRST_NUMBER, False)])
        edited = "Text, rewritten by a person during the sync.\r\n"
        post = world.github.post

        def post_then_a_person_edits(path, body):
            answer = post(path, body)  # the sync is under way: the edit lands after its first write
            world.epic["body"] = edited
            return answer

        world.github.post = post_then_a_person_edits
        world.sync(world.action(create, Write("checklist", body=section)))
        self.assertEqual(world.github.issue(EPIC)["body"], compose.with_checklist(edited, section))
        self.assertTrue(world.github.issue(EPIC)["body"].startswith(edited))

    def test_an_epic_closed_during_the_sync_gets_no_checklist(self):
        world = World("S1", body="Text.\n")
        section = compose.checklist([compose.ChecklistEntry("S1", "Title S1", FIRST_NUMBER, False)])
        read = world.read_documents

        def read_then_a_person_closes(epic):
            documents = read(epic)
            world.epic["state"] = "closed"
            return documents

        world.splitter = Splitter(world.github, CONFIG, BOT, read_then_a_person_closes)
        world.sync(world.action(Write("checklist", body=section)))
        self.assertEqual(world.writes("PATCH", f"{ROOT}/issues/{EPIC}"), [])

    def test_a_sync_without_a_checklist_reads_the_epic_once_too(self):
        world = World("S1")
        world.sync()
        self.assertEqual(world.github.gets.count(f"{ISSUES}/{EPIC}"), 1)


class SyncResultTest(unittest.TestCase):
    def test_the_record_is_frozen_and_the_reasons_are_the_seven_fixed_words(self):
        result = SyncResult(3, "done")
        with self.assertRaises(dataclasses.FrozenInstanceError):
            result.written = 4
        self.assertEqual(SYNC_REASONS, ("done", "limit", "plan-changed", "no-documents", "not-an-epic", "bad-action",
                                        "nothing-needed"))

    def test_a_sync_that_made_all_its_writes_says_done_and_one_that_hit_the_limit_says_limit(self):
        world = World("S1")
        self.assertEqual(world.run(), SyncResult(2, "done"))
        world = World(*(f"S{n}" for n in range(1, 13)))
        self.assertEqual(world.run(), SyncResult(8, "limit"))

    def test_a_sync_whose_planned_writes_were_all_made_already_says_nothing_needed(self):
        world = World("S1", "S2")
        action = world.poll()
        self.assertEqual(world.run(action), SyncResult(4, "done"))
        self.assertEqual(world.run(action), SyncResult(0, "nothing-needed"))  # the same creates, found made

    def test_a_sync_with_one_needed_write_among_unneeded_ones_says_done(self):
        world = World("S1", "S2")
        action = world.poll()
        first_create = world.action(action.writes[0])
        self.assertEqual(world.run(first_create), SyncResult(2, "done"))
        self.assertEqual(world.run(action), SyncResult(2, "done"))  # S1 is made, S2 is not

    def test_an_action_without_a_write_says_done_not_nothing_needed(self):
        world = World("S1")
        self.assertEqual(world.run(world.action()), SyncResult(0, "done"))

    def test_a_sync_that_made_nothing_because_it_stopped_says_why_and_not_nothing_needed(self):
        world = World("S1")
        action = world.poll()
        world.plan_is("S1", title="Another")
        self.assertEqual(world.run(action), SyncResult(0, "plan-changed"))

    def test_a_sync_that_ends_exactly_at_the_limit_with_nothing_left_says_done(self):
        world = World(*(f"S{n}" for n in range(1, 13)))
        world.converge()
        world.plan_is("S1", "S2", "S3")
        action = world.poll()
        self.assertEqual(len(action.writes), MAX_SYNC_WRITES)
        self.assertEqual(world.run(action), SyncResult(MAX_SYNC_WRITES, "done"))


class FreshReadTest(unittest.TestCase):
    """Each write after a fresh read that shows it is still needed."""

    def two_issues(self) -> tuple[World, int, int]:
        world = World("S1", "S2")
        world.converge()
        first, second = world.issue_of("S1")["number"], world.issue_of("S2")["number"]
        world.github.calls.clear()
        return world, first, second

    def patches(self, world: World, number: int) -> list:
        return world.writes("PATCH", f"{ROOT}/issues/{number}")

    def duplicate_of_s1(self, world: World) -> int:
        step = world.documents.plan.step("S1")
        issue = world.github.post(ISSUES, {"title": compose.step_title(step), "labels": [STEP_LABEL],
                                           "body": compose.step_body(step, epic=EPIC, repository=REPOSITORY,
                                                                     plan_path=PLAN_PATH)})
        world.github.post(SUB_ISSUES, {"sub_issue_id": issue["id"]})
        world.github.calls.clear()
        return issue["number"]

    def started_by(self, world: World, number: int, how: str) -> None:
        if how == "a run marker":
            world.comments_of(number, (5, BOT.login, BOT.user_id, run_comment(number)))
        else:
            world.pulls_of(number, {"number": 7, "state": "open", "merged_at": None})

    def test_a_rewrite_is_made_for_a_step_not_started_and_skipped_for_one_that_started(self):
        for how in (None, "a run marker", "a pull request"):
            with self.subTest(how):
                world, first, _ = self.two_issues()
                world.plan_is("S1", "S2", title="Another title")
                action = world.poll()
                self.assertEqual([w.kind for w in action.writes], ["rewrite", "rewrite", "checklist"])
                if how:
                    self.started_by(world, first, how)
                world.sync(action)
                expected = [] if how else [{"title": action.writes[0].title, "body": action.writes[0].body}]
                self.assertEqual(self.patches(world, first), expected)

    def test_a_close_of_a_removed_step_is_skipped_for_one_that_started(self):
        for how in (None, "a run marker", "a pull request"):
            with self.subTest(how):
                world, _, second = self.two_issues()
                world.plan_is("S1")
                action = world.poll()
                self.assertIn(Write("close-removed", "S2", second), action.writes)
                if how:
                    self.started_by(world, second, how)
                world.sync(action)
                closed = {"state": "closed", "state_reason": "not_planned"}
                self.assertEqual(self.patches(world, second), [] if how else [closed])

    def test_a_close_of_a_duplicate_is_skipped_for_one_that_started(self):
        for how in (None, "a run marker", "a pull request"):
            with self.subTest(how):
                world, _, _ = self.two_issues()
                duplicate = self.duplicate_of_s1(world)
                action = world.poll()
                self.assertIn(Write("close-duplicate", "S1", duplicate), action.writes)
                if how:
                    self.started_by(world, duplicate, how)
                world.sync(action)
                closed = {"state": "closed", "state_reason": "not_planned"}
                self.assertEqual(self.patches(world, duplicate), [] if how else [closed])

    def test_a_reply_a_notice_or_a_stranger_s_run_marker_does_not_make_a_step_started(self):
        reply = compose.thread_reply("Done.", job_id=spool.new_job_id("step", 1, NOW), thread_id="PRRT_abc")
        notice = compose.notice("step-changed", digest="b" * 64)
        comments = {
            "a reply": [(5, BOT.login, BOT.user_id, reply)],
            "a notice": [(5, BOT.login, BOT.user_id, notice)],
            "a run marker by another account": [(5, "stranger", 9, "text\n\n" + run_comment(1))],
            "a run marker by the bot's name and another id": [(5, BOT.login, 77, run_comment(1))],
            "a person's words": [(5, "person", 1, "please start")],
        }
        for name, listed in comments.items():
            with self.subTest(name):
                world, first, _ = self.two_issues()
                world.plan_is("S1", "S2", title="Another title")
                action = world.poll()
                world.comments_of(first, *listed)
                world.sync(action)
                self.assertEqual(len(self.patches(world, first)), 1)

    def test_a_rewrite_whose_text_is_already_there_is_skipped(self):
        world, first, _ = self.two_issues()
        world.plan_is("S1", "S2", title="Another title")
        action = world.poll()
        rewrite = action.writes[0]
        world.github.patch(f"{ROOT}/issues/{first}", {"title": rewrite.title, "body": rewrite.body})
        world.github.calls.clear()
        world.sync(action)
        self.assertEqual(self.patches(world, first), [])

    def test_a_body_github_returns_with_crlf_line_ends_gets_no_rewrite_on_a_first_sync_or_a_repeat(self):
        world, first, second = self.two_issues()
        world.plan_is("S1", "S2", title="Another title")
        action = world.poll()
        for number, write in zip((first, second), action.writes):
            world.github.patch(f"{ROOT}/issues/{number}", {
                "title": write.title, "body": write.body.replace("\n", "\r\n")})  # stored by the web editor
        world.github.calls.clear()
        self.assertEqual(world.sync(action), 1)  # the checklist only
        self.assertEqual(world.sync(action), 0)
        self.assertEqual((self.patches(world, first), self.patches(world, second)), ([], []))

    def test_a_lone_carriage_return_is_a_line_end_too_and_a_title_that_is_no_text_is_an_empty_one(self):
        world, first, second = self.two_issues()
        world.plan_is("S1", "S2", title="Another title")
        action = world.poll()
        world.github.patch(f"{ROOT}/issues/{first}", {
            "title": action.writes[0].title, "body": action.writes[0].body.replace("\n", "\r")})
        world.github.patch(f"{ROOT}/issues/{second}", {"title": None, "body": action.writes[1].body})
        world.github.calls.clear()
        world.sync(action)
        self.assertEqual(self.patches(world, first), [])
        self.assertEqual(self.patches(world, second), [{"title": action.writes[1].title, "body": action.writes[1].body}])

    def test_a_real_difference_gets_one_rewrite_and_the_repeat_none(self):
        world, first, _ = self.two_issues()
        world.plan_is("S1", "S2", title="Another title")
        action = world.poll()
        world.sync(action)
        world.sync(action)
        self.assertEqual(len(self.patches(world, first)), 1)
        self.assertIsNone(world.poll())

    def test_a_step_issue_a_person_took_over_or_closed_or_that_is_not_the_bots_gets_no_write(self):
        cases = {
            "the label removed": {"labels": []},
            "closed": {"state": "closed"},
            "another account's": {"user": {"login": "stranger", "id": 9}},
            "another epic's": None,
        }
        for name, change in cases.items():
            with self.subTest(name):
                world, _, second = self.two_issues()
                world.plan_is("S1")
                action = world.poll()
                if change is None:
                    other = step_entry(world.documents.plan.step("S1"), second, id=world.github.issue(second)["id"], epic=99)
                    change = {"body": other["body"]}
                world.github.patch(f"{ROOT}/issues/{second}", change)
                world.github.calls.clear()
                world.sync(action)
                self.assertEqual(self.patches(world, second), [])

    def test_a_finished_step_is_closed_as_completed_only_when_its_pull_request_is_merged(self):
        merged = {"number": 7, "state": "closed", "merged_at": STARTED_AT}
        cases = {
            "merged": ([merged], [{"state": "closed", "state_reason": "completed"}]),
            "open": ([{"number": 7, "state": "open", "merged_at": None}], []),
            "closed without a merge": ([{"number": 7, "state": "closed", "merged_at": None}], []),
            "no pull request": ([], []),
        }
        for name, (pulls, expected) in cases.items():
            with self.subTest(name):
                world, first, _ = self.two_issues()
                world.pulls_of(first, *pulls)
                world.sync(world.action(Write("close-finished", "S1", first)))
                self.assertEqual(self.patches(world, first), expected)

    def test_a_finished_step_that_is_closed_already_is_left_alone(self):
        world, first, _ = self.two_issues()
        world.github.patch(f"{ROOT}/issues/{first}", {"state": "closed"})
        world.github.calls.clear()
        world.pulls_of(first, {"number": 7, "state": "closed", "merged_at": STARTED_AT})
        world.sync(world.action(Write("close-finished", "S1", first)))
        self.assertEqual(world.github.calls, [])

    def test_a_removed_step_the_plan_has_again_is_not_closed(self):
        world, _, second = self.two_issues()
        world.plan_is("S2")
        made = world.sync(world.action(Write("close-removed", "S2", second)))
        self.assertEqual((made, self.patches(world, second)), (0, []))


class ChecklistTest(unittest.TestCase):
    def test_the_epic_s_body_as_it_is_now_keeps_a_person_s_text_byte_for_byte_and_only_the_section_changes(self):
        world = World("S1", "S2")
        world.converge()
        world.plan_is("S1", "S2", title="Another title")
        action = world.poll()
        [section] = [write.body for write in action.writes if write.kind == "checklist"]
        old = compose.checklist_of(world.github.issue(EPIC)["body"])
        before, after = "Mine, edited later\r\nwith CRLF\r\n\r\n", "\r\n\r\ntail without a final newline"
        world.epic["body"] = before + old + after  # the person's edit lands after the poll
        world.github.calls.clear()
        world.sync(action)
        self.assertEqual(world.github.issue(EPIC)["body"], before + section + after)
        self.assertEqual(len(world.writes("PATCH", f"{ROOT}/issues/{EPIC}")), 1)

    def test_a_section_the_body_does_not_have_yet_is_appended(self):
        world = World("S1")
        world.sync()
        world.epic["body"] = "Edited since the poll.\r\n"
        [write] = world.poll().writes
        world.sync(world.action(write))
        self.assertEqual(world.github.issue(EPIC)["body"], "Edited since the poll.\r\n\r\n" + write.body)

    def test_a_body_that_already_holds_the_section_is_not_written_again(self):
        world = World("S1")
        world.sync()
        [write] = world.poll().writes
        world.epic["body"] = "Text\r\n\r\n" + write.body.replace("\n", "\r\n")  # the web editor stores CRLF
        self.assertEqual(world.sync(world.action(write)), 0)
        self.assertEqual(world.writes("PATCH", f"{ROOT}/issues/{EPIC}"), [])

    def test_a_checklist_that_would_take_the_body_past_githubs_limit_is_not_written(self):
        world = World("S1")
        world.sync()
        [write] = world.poll().writes
        self.assertEqual(MAX_CHECKLIST_BODY, 65_536)
        room = MAX_CHECKLIST_BODY - len(write.body) - 1  # the person's text ends in a line feed, which one more joins
        cases = {"at the limit": (room - 1, SyncResult(1, "done"), 1), "one over": (room, SyncResult(0, "nothing-needed"), 0)}
        for name, (padding, expected, patches) in cases.items():
            with self.subTest(name):
                world.epic["body"] = "x" * padding + "\n"
                world.github.calls.clear()
                self.assertEqual(world.run(world.action(write)), expected)
                self.assertEqual(len(world.writes("PATCH", f"{ROOT}/issues/{EPIC}")), patches)
                if patches:
                    self.assertEqual(len(world.github.issue(EPIC)["body"]), MAX_CHECKLIST_BODY)

    def test_the_creates_of_a_sync_are_not_affected_by_a_checklist_that_does_not_fit(self):
        world = World("S1", "S2")
        steps = world.documents.plan.steps
        creates = [Write("create", step.id, 0, compose.step_title(step), compose.step_body(
            step, epic=EPIC, repository=REPOSITORY, plan_path=PLAN_PATH)) for step in steps]
        section = compose.checklist([compose.ChecklistEntry(step.id, step.title, FIRST_NUMBER + index, False)
                                     for index, step in enumerate(steps)])
        world.epic["body"] = "x" * MAX_CHECKLIST_BODY
        self.assertEqual(world.run(world.action(*creates, Write("checklist", body=section))), SyncResult(4, "done"))
        self.assertEqual(len(world.listing()), 2)
        self.assertEqual(world.writes("PATCH", f"{ROOT}/issues/{EPIC}"), [])
        self.assertEqual(world.github.issue(EPIC)["body"], "x" * MAX_CHECKLIST_BODY)

    def test_a_section_that_compose_did_not_write_is_refused_before_the_request(self):
        world = World("S1")
        with self.assertRaises(ValueError):
            world.sync(world.action(Write("checklist", body="- [ ] my own list")))
        self.assertEqual(world.github.calls, [])


class LimitTest(unittest.TestCase):
    def test_the_limit_is_ten(self):
        self.assertEqual(MAX_SYNC_WRITES, 10)

    def test_a_sync_stops_before_the_request_that_would_exceed_the_limit_and_the_next_does_the_rest(self):
        world = World(*(f"S{n}" for n in range(1, 13)))
        world.converge()
        world.plan_is("S1")
        action = world.poll()
        self.assertEqual([w.kind for w in action.writes], ["close-removed"] * 11 + ["checklist"])
        world.github.calls.clear()
        self.assertEqual(world.sync(action), MAX_SYNC_WRITES)
        self.assertEqual(len(world.github.calls), MAX_SYNC_WRITES)
        second = world.poll()
        self.assertEqual([w.kind for w in second.writes], ["close-removed", "checklist"])
        self.assertEqual(world.sync(second), 2)
        self.assertEqual(world.converge(), 1)  # the checklist was planned before the last close: one more write

    def test_a_create_starts_only_when_its_create_label_and_attach_all_fit(self):
        world = World(*(f"S{n}" for n in range(1, 13)))
        made = world.sync()
        self.assertLessEqual(made, MAX_SYNC_WRITES)
        self.assertEqual(made, 8)  # a fifth create would need three more requests, past the limit
        self.assertEqual(len(world.listing()), len(world.writes("POST", ISSUES)))  # none left unattached
        self.assertEqual(world.converge(), 3)  # the rest takes two more syncs and the checklist one


class FinishTest(unittest.TestCase):
    ENTRIES = (compose.SummaryEntry("S1", "First", 21, 31, True), compose.SummaryEntry("S2", "Second", 22, 0, False))

    def test_the_summary_is_posted_once_and_a_repeat_posts_nothing(self):
        world = World("S1", "S2")
        world.github.answers[key(EPIC_COMMENTS, PAGE)] = []
        action = FinishEpic(EPIC, self.ENTRIES)
        self.assertTrue(world.splitter.finish(world.epic_issue(), action))
        self.assertEqual(world.github.posted(EPIC_COMMENTS), {"body": compose.epic_summary(self.ENTRIES)})
        self.assertFalse(world.splitter.finish(world.epic_issue(), action))
        self.assertEqual(len(world.writes("POST", EPIC_COMMENTS)), 1)

    def test_a_summary_for_other_steps_or_by_another_account_does_not_stop_it(self):
        other = compose.epic_summary((compose.SummaryEntry("S1", "First", 21, 31, True),))
        listed = {
            "the bot's summary of other steps": [(5, BOT.login, BOT.user_id, other)],
            "another account's copy": [(5, "stranger", 9, compose.epic_summary(self.ENTRIES))],
            "the bot's name and another id": [(5, BOT.login, 77, compose.epic_summary(self.ENTRIES))],
        }
        for name, comments in listed.items():
            with self.subTest(name):
                world = World("S1", "S2")
                world.comments_of(EPIC, *comments)
                self.assertTrue(world.splitter.finish(world.epic_issue(), FinishEpic(EPIC, self.ENTRIES)))

    def test_a_summary_the_fresh_comments_hold_is_not_posted_although_the_poll_missed_it(self):
        world = World("S1", "S2")
        world.comments_of(EPIC, (5, BOT.login, BOT.user_id, compose.epic_summary(self.ENTRIES)))
        self.assertFalse(world.splitter.finish(world.epic_issue(), FinishEpic(EPIC, self.ENTRIES)))
        self.assertEqual(world.github.calls, [])

    def test_a_summary_that_names_the_same_pairs_in_another_order_is_not_posted_again(self):
        world = World("S1", "S2")
        world.comments_of(EPIC, (5, BOT.login, BOT.user_id, compose.epic_summary(tuple(reversed(self.ENTRIES)))))
        self.assertFalse(world.splitter.finish(world.epic_issue(), FinishEpic(EPIC, self.ENTRIES)))
        self.assertEqual(world.github.calls, [])

    def test_a_summary_that_names_other_pairs_is_posted_though_it_lists_as_many(self):
        world = World("S1", "S2")
        other = (compose.SummaryEntry("S1", "First", 21, 31, True), compose.SummaryEntry("S2", "Second", 99, 0, False))
        world.comments_of(EPIC, (5, BOT.login, BOT.user_id, compose.epic_summary(other)))
        self.assertTrue(world.splitter.finish(world.epic_issue(), FinishEpic(EPIC, self.ENTRIES)))

    def test_a_summary_compose_refuses_is_refused_before_anything_is_read(self):
        world = World("S1")
        with self.assertRaises(ValueError):
            world.splitter.finish(world.epic_issue(), FinishEpic(EPIC, (compose.SummaryEntry("x", "T", 1, 0, False),)))
        self.assertEqual(world.github.calls, [])

    def test_an_action_for_another_issue_is_refused(self):
        world = World("S1")
        with self.assertRaises(ValueError):
            world.splitter.finish(world.epic_issue(), FinishEpic(EPIC + 1, self.ENTRIES))
        self.assertEqual(world.github.calls, [])


if __name__ == "__main__":
    unittest.main()
