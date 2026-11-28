"""Tests for the unit of work a run belongs to: its branch, its epic and step, and what must hold before it starts."""

import ast
import dataclasses
import unittest
from pathlib import Path

from factory import compose, plan, units
from factory.snapshot import Bot, Comment, EpicDocuments, EpicState, Issue, PullRequest, step_link
from factory.units import (
    NotReady, PlanChanged, Unit, design_path, is_first_run, job_title, require_dependencies, require_design_in,
    require_first_text, require_main, require_merges_known, require_step_unmoved, step_lead, step_to_build, unit_of, with_plan_base,
)

BOT = Bot("factory-test[bot]", 4242)
MAIN = "a" * 40
MERGE = "b" * 40
REPOSITORY = "owner/name"
DIRECTORY = "apps/demo/docs/epics/12-search"
URL = "https://github.com/owner/name/pull/5"


class StubMirror:
    """The four readers of `epics.Mirror` over a fixed set of commits, ancestry pairs and directories."""

    def __init__(self, commits=(), ancestors=(), directories=None) -> None:
        self.commits = set(commits)
        self.ancestors = set(ancestors)
        self.directories = directories or {}

    def has_commit(self, sha):
        return sha in self.commits

    def is_ancestor(self, ancestor, descendant):
        return (ancestor, descendant) in self.ancestors

    def list_directory(self, commit, path):
        return self.directories.get((commit, path))

    def read_file(self, commit, path, limit):
        return None


def parsed_plan(depends: str = "S1") -> plan.Plan:
    lines = ["# Plan: Search", "", "Epic: #12", "", "## Overview", "", "The overview.", ""]
    for step_id, needs in (("S1", "none"), ("S2", depends)):
        lines += [f"## {step_id}: Build {step_id}", "", f"- **Depends on:** {needs}", "- **Risk:** low",
                  "- **Scope:** apps/demo", "", "### Acceptance criteria", "", "- It works.", "", "### Verification", "",
                  "- `make check`", ""]
    found = plan.parse("\n".join(lines), epic=12)
    assert found.ok
    return found


def small_change(number: int = 12) -> Issue:
    return Issue(number, "t", "b", "p", True, ("factory:fix",), "p", (), None)


def epic_issue(number: int = 12) -> Issue:
    return Issue(number, "t", "b", "p", True, ("factory:epic",), "p", (), None, kind="epic", epic=EpicState(None, None))


def step_issue(number: int = 22, step_id: str = "S2", *, pull=None, comments=(), digest=None) -> Issue:
    step = parsed_plan().step(step_id)
    if digest is not None:
        step = dataclasses.replace(step, digest=digest)
    body = compose.step_body(step, epic=12, repository=REPOSITORY, plan_path=f"{DIRECTORY}/PLAN.md")
    return Issue(number, "S2: t", body, BOT.login, True, ("factory:step",), "p", comments, pull, kind="step",
                 author_id=BOT.user_id, step=step_link(body, BOT.user_id, BOT))


def pull(branch: str = "", **fields) -> PullRequest:
    values = {"number": 5, "open": True, "merged": False, "url": URL, "branch": branch}
    return PullRequest(**{**values, **fields})


def merged_pull(merge: str) -> PullRequest:
    return PullRequest(9, False, True, URL, merged_at="2026-01-01T10:30:00Z", merge_commit_sha=merge)


class UnitOfTest(unittest.TestCase):
    def test_a_first_stage_works_on_the_branch_of_its_own_kind(self):
        cases = (
            (small_change(), "fix_issue", Unit("fix", "factory/fix-12", 0, "")),
            (epic_issue(), "design", Unit("design", "factory/design-12", 12, "")),
            (epic_issue(), "plan", Unit("plan", "factory/plan-12", 12, "")),
            (step_issue(22, "S2"), "step", Unit("step", "factory/step-22", 12, "S2")),
        )
        for issue, stage, expected in cases:
            with self.subTest(stage=stage):
                self.assertEqual(unit_of(issue, stage, None), expected)

    def test_a_fix_or_revise_run_works_on_the_branch_of_the_pull_request(self):
        cases = (
            (epic_issue(), "factory/design-12", Unit("design", "factory/design-12", 12, "")),
            (epic_issue(), "factory/plan-12", Unit("plan", "factory/plan-12", 12, "")),
            (step_issue(22, "S2"), "factory/step-22", Unit("step", "factory/step-22", 12, "S2")),
            (small_change(), "factory/fix-12", Unit("fix", "factory/fix-12", 0, "")),
        )
        for stage in ("fix", "revise"):
            for issue, branch, expected in cases:
                with self.subTest(stage=stage, branch=branch):
                    self.assertEqual(unit_of(issue, stage, pull(branch)), expected)

    def test_a_small_changes_pull_request_without_a_branch_is_on_the_issues_own_branch(self):
        self.assertEqual(unit_of(small_change(), "fix", pull("")), Unit("fix", "factory/fix-12", 0, ""))

    def test_a_branch_that_is_not_this_issues_or_not_of_its_kind_is_refused(self):
        cases = (
            (epic_issue(), "fix", "factory/fix-12"), (epic_issue(), "fix", "factory/step-12"),
            (epic_issue(), "revise", "factory/design-13"), (epic_issue(), "fix", ""), (epic_issue(), "fix", "main"),
            (step_issue(22), "fix", "factory/design-22"), (step_issue(22), "revise", "factory/step-23"),
            (small_change(), "fix", "factory/design-12"), (small_change(), "fix", "factory/fix-13"),
        )
        for issue, stage, branch in cases:
            with self.subTest(kind=issue.kind, branch=branch):
                with self.assertRaises(ValueError):
                    unit_of(issue, stage, pull(branch))

    def test_a_first_stage_of_another_kind_of_issue_is_refused(self):
        for issue, stage in ((small_change(), "design"), (small_change(), "step"), (epic_issue(), "fix_issue"),
                             (epic_issue(), "step"), (step_issue(), "plan"), (step_issue(), "fix_issue")):
            with self.subTest(kind=issue.kind, stage=stage):
                with self.assertRaises(ValueError):
                    unit_of(issue, stage, None)

    def test_a_step_issue_without_its_link_is_refused(self):
        with self.assertRaises(ValueError):
            unit_of(dataclasses.replace(step_issue(), step=None), "step", None)


def run_comment(stage: str = "step", outcome: str = "failed") -> Comment:
    body = compose.run_comment(job_id=f"20260101T000000Z-{stage}-22-0a1b2c3d", stage=stage, outcome=outcome,
                               duration_seconds=60, model="opus")
    return Comment(7, BOT.login, BOT.user_id, "2026-01-01T10:00:00Z", body)


class FirstRunTest(unittest.TestCase):
    def test_a_step_issue_that_never_ran_is_a_first_run(self):
        self.assertTrue(is_first_run(step_issue(), BOT))

    def test_a_run_marker_or_a_pull_request_makes_it_a_restart(self):
        self.assertFalse(is_first_run(step_issue(comments=(run_comment(),)), BOT))
        self.assertFalse(is_first_run(step_issue(pull=pull("factory/step-22")), BOT))

    def test_a_notice_or_a_strangers_marker_is_no_run(self):
        notice = Comment(8, BOT.login, BOT.user_id, "2026-01-01T10:00:00Z", compose.notice("needs-app"))
        copied = dataclasses.replace(run_comment(), author="stranger", author_id=1)
        self.assertTrue(is_first_run(step_issue(comments=(notice, copied)), BOT))


class RequireMainTest(unittest.TestCase):
    def test_main_must_be_a_commit_the_mirror_holds(self):
        require_main(StubMirror([MAIN]), MAIN)
        for sha in ("", "main", MAIN.upper(), MAIN[:10], "b" * 40):
            with self.subTest(sha=sha), self.assertRaises(NotReady):
                require_main(StubMirror([MAIN]), sha)

    def test_an_odd_id_is_never_asked_of_the_mirror(self):
        class Strict(StubMirror):
            def has_commit(self, sha):
                raise AssertionError("asked")

        with self.assertRaises(NotReady):
            require_main(Strict(), "")


class PlanBaseTest(unittest.TestCase):
    def test_a_plan_branch_names_the_head_of_main_and_any_other_names_none(self):
        mirror = StubMirror([MAIN])
        for kind, expected in (("plan", MAIN), ("design", ""), ("step", ""), ("fix", "")):
            with self.subTest(kind=kind):
                record = with_plan_base({"stage": "x"}, Unit(kind, f"factory/{kind}-12", 12, ""), mirror, MAIN)
                self.assertEqual(record, {"stage": "x", "plan_base": expected})

    def test_a_plan_branch_needs_a_head_of_main_the_mirror_holds(self):
        with self.assertRaises(NotReady):
            with_plan_base({}, Unit("plan", "factory/plan-12", 12, ""), StubMirror(), MAIN)

    def test_another_branch_needs_no_main_at_all(self):
        self.assertEqual(with_plan_base({}, Unit("step", "factory/step-22", 12, "S2"), StubMirror(), ""),
                         {"plan_base": ""})


class DesignTest(unittest.TestCase):
    def test_a_design_whose_merge_is_not_in_the_base_is_not_ready(self):
        mirror = StubMirror(ancestors=[(MERGE, MAIN)])
        require_design_in(mirror, merged_pull(MERGE), MAIN)
        with self.assertRaises(NotReady):
            require_design_in(mirror, merged_pull("c" * 40), MAIN)

    def test_a_design_without_a_known_merge_commit_is_not_held_back(self):
        require_design_in(StubMirror(), merged_pull(""), MAIN)
        require_design_in(StubMirror(), None, MAIN)

    def test_the_path_is_the_epics_directory_and_empty_without_one(self):
        root = "apps/demo/docs/epics"
        mirror = StubMirror(directories={(MAIN, root): (("tree", "12-search"), ("tree", "13-other"))})
        self.assertEqual(design_path(mirror, MAIN, "demo", 12), f"{DIRECTORY}/DESIGN.md")
        self.assertEqual(design_path(mirror, MAIN, "demo", 14), "")
        self.assertEqual(design_path(StubMirror(), MAIN, "demo", 12), "")
        two = StubMirror(directories={(MAIN, root): (("tree", "12-a"), ("tree", "12-b"))})
        self.assertEqual(design_path(two, MAIN, "demo", 12), "")


class StepTest(unittest.TestCase):
    def test_the_step_comes_from_a_usable_plan_that_holds_it(self):
        self.assertEqual(step_to_build(parsed_plan(), "S2").id, "S2")

    def test_a_missing_step_or_an_unusable_plan_is_a_changed_plan(self):
        broken = plan.parse("nothing", epic=12)
        for parsed, step_id in ((parsed_plan(), "S9"), (None, "S1"), (broken, "S1")):
            with self.subTest(step_id=step_id), self.assertRaises(PlanChanged):
                step_to_build(parsed, step_id)

    def test_the_newest_plan_must_hold_the_step_in_the_same_text(self):
        step = parsed_plan().step("S2")
        require_step_unmoved(parsed_plan(), step)
        other = dataclasses.replace(step, digest="e" * 64)
        for newest in (None, plan.parse("nothing", epic=12)):
            with self.subTest(newest=newest), self.assertRaises(PlanChanged) as raised:
                require_step_unmoved(newest, step)
            self.assertEqual(str(raised.exception), units.PLAN_MOVED)
        with self.assertRaises(PlanChanged) as raised:
            require_step_unmoved(parsed_plan(), other)
        self.assertEqual(str(raised.exception), units.PLAN_MOVED)

    def test_a_first_run_needs_the_text_its_issue_was_made_from(self):
        step = parsed_plan().step("S2")
        require_first_text(step, step_issue())
        with self.assertRaises(PlanChanged):
            require_first_text(step, step_issue(digest="e" * 64))
        with self.assertRaises(PlanChanged):
            require_first_text(step, dataclasses.replace(step_issue(), step=None))

    def test_every_dependency_must_have_merged_into_the_base(self):
        parsed = parsed_plan()
        step = parsed.step("S2")
        first = dataclasses.replace(step_issue(21, "S1"), open=False, pull_request=merged_pull(MERGE))
        mine = step_issue(22, "S2")
        epic = dataclasses.replace(epic_issue(), epic=EpicState(None, None, (21, 22)))
        issues = {21: first, 22: mine}
        require_dependencies(StubMirror(ancestors=[(MERGE, MAIN)]), step, epic, issues, MAIN)
        with self.assertRaises(NotReady):
            require_dependencies(StubMirror(), step, epic, issues, MAIN)

    def test_a_dependency_without_a_merged_pull_request_or_a_merge_commit_is_not_ready(self):
        step = parsed_plan().step("S2")
        epic = dataclasses.replace(epic_issue(), epic=EpicState(None, None, (21, 22)))
        mirror = StubMirror(ancestors=[(MERGE, MAIN), ("c" * 40, MAIN)])
        for pull_request in (None, merged_pull(""), pull("factory/step-21", merge_commit_sha=MERGE)):
            with self.subTest(pull=pull_request):
                first = dataclasses.replace(step_issue(21, "S1"), open=False, pull_request=pull_request)
                with self.assertRaises(NotReady):
                    require_dependencies(mirror, step, epic, {21: first, 22: step_issue(22)}, MAIN)

    def test_a_dependency_is_checked_against_the_head_of_main_the_poll_saw_and_nothing_else(self):
        step = parsed_plan().step("S2")
        epic = dataclasses.replace(epic_issue(), epic=EpicState(None, None, (21, 22)))
        first = dataclasses.replace(step_issue(21, "S1"), open=False, pull_request=merged_pull(MERGE))
        issues = {21: first, 22: step_issue(22)}
        branch_head = "d" * 40  # a restart's base: cut before the dependency merged, so it never shows the merge
        require_dependencies(StubMirror(ancestors=[(MERGE, MAIN)]), step, epic, issues, MAIN)
        with self.assertRaises(NotReady) as raised:
            require_dependencies(StubMirror(ancestors=[(MERGE, branch_head)]), step, epic, issues, MAIN)
        self.assertEqual(str(raised.exception), units.DEPENDENCY_NOT_IN_MAIN)

    def test_a_dependency_without_a_merge_commit_in_the_snapshot_has_its_own_message(self):
        step = parsed_plan().step("S2")
        epic = dataclasses.replace(epic_issue(), epic=EpicState(None, None, (21, 22)))
        for pull_request in (None, merged_pull(""), pull("factory/step-21", merge_commit_sha=MERGE)):
            with self.subTest(pull=pull_request):
                first = dataclasses.replace(step_issue(21, "S1"), open=False, pull_request=pull_request)
                issues = {21: first, 22: step_issue(22)}
                with self.assertRaises(NotReady) as raised:
                    require_dependencies(StubMirror(), step, epic, issues, MAIN)
                self.assertEqual(str(raised.exception), units.DEPENDENCY_NOT_MERGED)

    def test_the_early_check_reads_the_plan_the_poll_saw_and_waits_for_none(self):
        unit = unit_of(step_issue(22), "step", None)
        epic = dataclasses.replace(epic_issue(), epic=EpicState(None, None, (21, 22)))
        first = dataclasses.replace(step_issue(21, "S1"), open=False, pull_request=merged_pull(""))
        issues = {21: first, 22: step_issue(22)}
        no_documents = dataclasses.replace(epic, epic=EpicState(None, None, (21, 22), None))
        require_merges_known(unit, None, issues)
        require_merges_known(unit, no_documents, issues)  # the later reads of the start decide
        read = EpicDocuments(MAIN, DIRECTORY, parsed_plan(), "e" * 64)
        known = dataclasses.replace(epic, epic=EpicState(None, None, (21, 22), read))
        with self.assertRaises(NotReady):
            require_merges_known(unit, known, issues)
        unknown_step = dataclasses.replace(unit, step_id="S9")
        require_merges_known(unknown_step, known, issues)

    def test_a_step_without_dependencies_needs_nothing(self):
        step = parsed_plan().step("S1")
        require_dependencies(StubMirror(), step, epic_issue(), {}, MAIN)

    def test_the_lead_names_the_step_the_overview_and_the_paths_at_the_commit(self):
        parsed = parsed_plan()
        lead = "\n\n".join(step_lead(parsed.step("S2"), parsed, DIRECTORY, 12, MAIN))
        self.assertIn("# Step S2 of epic #12: Build S2", lead)
        self.assertIn(f"## Step S2 from {DIRECTORY}/PLAN.md at {MAIN}", lead)
        self.assertIn("> The overview.", lead)
        self.assertIn(f"> Design: {DIRECTORY}/DESIGN.md", lead)
        self.assertIn(f"> Plan: {DIRECTORY}/PLAN.md", lead)

    def test_the_title_is_the_identifier_and_the_plans_title(self):
        self.assertEqual(job_title(parsed_plan().step("S2")), "S2: Build S2")


class FixedMessagesTest(unittest.TestCase):
    """A message of `NotReady` or `PlanChanged` is logged with the failed action, so it is one of a few constants."""

    def raised_messages(self) -> list[tuple[str, int, ast.expr | None]]:
        found = []
        for path in sorted(Path(units.__file__).parent.glob("*.py")):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                is_raise = isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call)
                name = getattr(node.exc.func, "id", "") if is_raise else ""
                if name in ("NotReady", "PlanChanged"):
                    found.append((path.name, node.lineno, node.exc.args[0] if node.exc.args else None))
        return found

    def test_every_message_either_exception_is_raised_with_is_a_constant_of_the_units_module(self):
        raised = self.raised_messages()
        self.assertGreaterEqual(len(raised), 8)
        for file, line, argument in raised:
            with self.subTest(file=file, line=line):
                reference = argument.attr if isinstance(argument, ast.Attribute) else getattr(argument, "id", "")
                self.assertRegex(reference, r"[A-Z][A-Z_]+", "a message must be a named constant, not text built here")
                self.assertIsInstance(getattr(units, reference), str)
                if isinstance(argument, ast.Attribute):
                    self.assertEqual(argument.value.id, "units")

    def test_the_constants_are_few_and_hold_no_placeholder(self):
        used = {getattr(argument, "attr", getattr(argument, "id", "")) for _, _, argument in self.raised_messages()}
        self.assertLessEqual(len(used), 12)
        for name in used:
            self.assertNotRegex(getattr(units, name), r"[{}%]")


if __name__ == "__main__":
    unittest.main()
