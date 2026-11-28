"""Tests for the finish check hook: when a factory run may end its turn."""

import contextlib
import gc
import io
import json
import os
import tempfile
import shutil
import subprocess
import sys
import time
import unittest
import warnings
from collections.abc import Sequence
from pathlib import Path
from unittest import mock

from factory import hygiene
from factory.tests.hookload import load_hook

finish_check = load_hook("finish_check")

BASE = "0123abc"
FULL_BASE = "0123abc" + "0" * 33  # a full commit id, which the repository checker accepts as its --plan-base
FACTORY_TOML = """schema = 1
[commands]
setup = "true"
check = "true"
{quick}
[quality]
format = "ruff"
lint = "ruff"
types = "mypy"
tests = "pytest"
"""
QUICK_LINE = 'quick = "make quick"'
DIFF_ARGV = ("git", "-c", "core.quotePath=false", "diff", "--no-renames", "--name-only", f"{BASE}...HEAD")
LOG_ARGV = ("git", "log", "-z", "--format=%h%x00%B", f"{BASE}..HEAD")


def paths_argv(base: str) -> tuple[str, ...]:
    """The command that lists the paths every commit above the base changes, the oldest commit first."""
    return ("git", "-c", "core.quotePath=false", "log", "-z", "-m", "--reverse", "--no-renames", "--raw",
            "--no-abbrev", "--format=", f"{base}..HEAD")


REGULAR = "100644"
NULL_ID = "0" * 40
KEY = "sk-" + "a" * 24  # built at run time: the repository checker refuses a literal that looks like a key
HOME_PATH = "/" + "home/someone/project"


class Clock:
    """A clock the tests move by hand."""

    def __init__(self) -> None:
        self.seconds = 0.0

    def __call__(self) -> float:
        return self.seconds


class FakeRun:
    """Stands in for the subprocess runner: answers each command from a table and records the calls."""

    def __init__(self, status: str = "", count: str = "1", diff: str = "apps/x/a.ts\n",
                 checker: tuple[int, str] = (0, ""), quick: tuple[int, str] = (0, ""),
                 ancestor: tuple[int, str] = (0, ""), log: str = "", paths: str = "", base: str = BASE,
                 trees: dict[str, dict[str, str]] | None = None, failing: tuple[str, ...] = ()):
        self.answers = {
            ("git", "status", "--porcelain"): (0, status),
            ("git", "merge-base", "--is-ancestor", base, "HEAD"): ancestor,
            ("git", "rev-list", "--count", f"{base}..HEAD"): (0, count),
            ("git", "log", "-z", "--format=%h%x00%B", f"{base}..HEAD"): (0, log),
            ("git", "-c", "core.quotePath=false", "diff", "--no-renames", "--name-only", f"{base}...HEAD"): (0, diff),
            paths_argv(base): (0, paths),
            ("checker",): checker,
            ("sh", "-c", "make quick"): quick,
        }
        self.trees = trees or {}  # a commit (or HEAD) to the files of its tree, each with its mode
        self.failing = failing  # the specs of the `git ls-tree` calls that fail
        self.calls: list[tuple[tuple[str, ...], Path, int]] = []

    def ls_tree(self, rev: str, spec: str) -> tuple[int, str]:
        """What `git ls-tree -z <rev> -- <spec>` prints for the tree of `rev`: the entries below `spec/`, or `spec`."""
        if spec in self.failing:
            return 128, "fatal: not a tree object"
        files = self.trees.get(rev, {})
        found: dict[str, tuple[str, str]] = {}
        if spec.endswith("/"):
            for path, mode in files.items():
                if path.startswith(spec):
                    rest = path[len(spec):]
                    found[spec + rest.split("/")[0]] = ("040000", "tree") if "/" in rest else (mode, "blob")
        else:
            for path, mode in files.items():
                if path == spec:
                    found[path] = (mode, "blob")
                elif path.startswith(spec + "/"):
                    found[spec] = ("040000", "tree")
        return 0, "".join(f"{mode} {kind} {'a' * 40}\t{path}\0" for path, (mode, kind) in found.items())

    def __call__(self, argv: Sequence[str], cwd: Path, timeout: int) -> tuple[int, str]:
        key = ("checker",) if any(part.endswith("check_repo.py") for part in argv) else tuple(argv)
        self.calls.append((tuple(argv), cwd, timeout))
        if tuple(argv[:3]) == ("git", "ls-tree", "-z"):
            assert argv[4] == "--", argv
            return self.ls_tree(argv[3], argv[5])
        return self.answers[key]

    def commands(self) -> list[tuple[str, ...]]:
        return [call[0] for call in self.calls]


class SlowRun(FakeRun):
    """A FakeRun whose commands advance a Clock by a fixed number of seconds each."""

    def __init__(self, clock: Clock, step: float, **kwargs):
        super().__init__(**kwargs)
        self.clock, self.step = clock, step

    def __call__(self, argv: Sequence[str], cwd: Path, timeout: int) -> tuple[int, str]:
        result = super().__call__(argv, cwd, timeout)
        self.clock.seconds += self.step
        return result


class EvaluateFixture(unittest.TestCase):
    """A checkout, a result file and a job directory in a temporary directory, and `evaluate` over a FakeRun."""

    def setUp(self) -> None:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name)
        self.repo = self.root / "repo"
        (self.repo / "apps" / "x").mkdir(parents=True)
        self.result_path = self.root / "result.json"

    def write_app(self, quick: bool = True, name: str = "x") -> None:
        app = self.repo / "apps" / name
        app.mkdir(parents=True, exist_ok=True)
        (app / "factory.toml").write_text(FACTORY_TOML.format(quick=QUICK_LINE if quick else ""), encoding="utf-8")

    def write_result(self, outcome: str = "done", stage: str = "step", **fields: object) -> None:
        data: dict = {"schema": 1, "outcome": outcome, "summary": "Did the work."}
        if outcome == "done":
            data["verification"] = [{"command": "make quick", "exit_code": 0, "summary": "passed"}]
            if stage not in ("revise", "fix"):
                data["pull_request"] = {"title": "Add x", "body": "Adds x."}
        elif outcome == "needs_input":
            data["questions"] = ["Which one?"]
        else:
            data["failure_reason"] = "Could not build it."
        self.result_path.write_text(json.dumps({**data, **fields}), encoding="utf-8")

    def write_job(self, issue: int) -> Path:
        """The read-only job directory of the run, with its job.json for the issue."""
        job_dir = self.root / "job"
        job_dir.mkdir(exist_ok=True)
        (job_dir / "job.json").write_text(json.dumps({"schema": 1, "stage": "fix_issue", "issue": {
            "number": issue, "title": "T"}, "base_sha": BASE}), encoding="utf-8")
        return job_dir

    def env(self, stage: str = "step", **extra: str) -> dict[str, str]:
        env = {"FACTORY_RUN": "1", "FACTORY_STAGE": stage, "FACTORY_RESULT_PATH": str(self.result_path),
               "FACTORY_BASE_SHA": BASE}
        env.update(extra)
        return env

    def evaluate(self, run: FakeRun, stage: str = "step", **extra: str) -> list[str]:
        return finish_check.evaluate(self.env(stage, **extra), self.repo, run)


class EvaluateTests(EvaluateFixture):
    def test_interactive_session_is_never_blocked(self) -> None:
        run = FakeRun()
        self.assertEqual(finish_check.evaluate({}, self.repo, run), [])
        self.assertEqual(finish_check.evaluate({"FACTORY_RUN": "0"}, self.repo, run), [])
        self.assertEqual(run.calls, [])

    def test_missing_environment_variables_are_named(self) -> None:
        run = FakeRun()
        problems = finish_check.evaluate({"FACTORY_RUN": "1", "FACTORY_STAGE": "step"}, self.repo, run)
        self.assertEqual(len(problems), 2)
        self.assertIn("FACTORY_RESULT_PATH", problems[0])
        self.assertIn("FACTORY_BASE_SHA", problems[1])
        self.assertEqual(run.calls, [])

    def test_missing_result_file_blocks(self) -> None:
        run = FakeRun()
        problems = self.evaluate(run)
        self.assertEqual(problems, ["No result file yet. Write it at the path in FACTORY_RESULT_PATH, "
                                    "in the shape factory/AGENT_CONTRACT.md describes."])
        self.assertEqual(run.calls, [])

    def test_unreadable_result_file_is_named_by_error_type_without_the_path(self) -> None:
        self.result_path.mkdir()  # a directory cannot be read as a file, whatever the platform says about it
        run = FakeRun()
        problems = self.evaluate(run)
        self.assertEqual(len(problems), 1)
        self.assertRegex(problems[0], r"^The result file cannot be read \(\w+\)\.$")
        self.assertNotIn(str(self.result_path), problems[0])
        self.assertEqual(run.calls, [])

    def test_invalid_result_blocks_with_its_problems_only(self) -> None:
        self.result_path.write_text(json.dumps({"schema": 2, "outcome": "done"}), encoding="utf-8")
        run = FakeRun()
        problems = self.evaluate(run)
        self.assertTrue(any("schema: must be 1" in p for p in problems))
        self.assertTrue(any("summary" in p for p in problems))
        self.assertEqual(run.calls, [])

    def test_needs_input_skips_repository_checks(self) -> None:
        for outcome in ("needs_input", "failed"):
            with self.subTest(outcome=outcome):
                self.write_result(outcome)
                run = FakeRun(status=" M apps/x/a.ts\n")
                self.assertEqual(self.evaluate(run), [])
                self.assertEqual(run.calls, [])

    def test_a_posted_text_the_dispatcher_would_refuse_blocks_whatever_the_outcome(self) -> None:
        cases = {
            "done": ({"summary": f"Used {KEY}."}, "summary"),
            "needs_input": ({"questions": ["Which one?", f"Is {HOME_PATH} right?"]}, "questions[1]"),
            "failed": ({"failure_reason": f"The key {KEY} was refused."}, "failure_reason"),
        }
        for outcome, (fields, field) in cases.items():
            with self.subTest(outcome=outcome):
                self.write_result(outcome, **fields)
                self.write_app()
                run = FakeRun()
                problems = self.evaluate(run)
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(f"The result's {field} contains", problems[0])
                self.assertNotIn(KEY, problems[0])
                self.assertNotIn(HOME_PATH, problems[0])
                if outcome != "done":
                    self.assertEqual(run.calls, [])

    def test_every_posted_field_of_the_result_is_checked_and_the_verification_is_not(self) -> None:
        self.write_app()
        self.write_result(pull_request={"title": "Add x", "body": f"Built in {HOME_PATH}."},
                          follow_ups=[{"title": f"Rotate {KEY}", "reason": "It leaked."}],
                          verification=[{"command": f"cat {HOME_PATH}/a", "exit_code": 0, "summary": "ok"}])
        problems = self.evaluate(FakeRun())
        self.assertEqual([problem.split(" contains ")[0] for problem in problems],
                         ["The result's pull_request.body", "The result's follow_ups[0].title"])

    def test_a_commit_message_the_dispatcher_would_refuse_blocks_and_names_the_commit(self) -> None:
        self.write_result()
        self.write_app()
        log = f"abc1234\0Fix it\n\nwith {KEY}\n\0def5678\0Thanks @someone, see #4\n\0"
        problems = self.evaluate(FakeRun(log=log), FACTORY_JOB_DIR=str(self.write_job(12)))
        self.assertEqual(len(problems), 2, problems)
        self.assertIn("commit abc1234", problems[0])
        self.assertIn("possible provider key", problems[0])
        self.assertIn("commit def5678", problems[1])
        mention, _, other_issue = hygiene.MESSAGE_LABELS
        self.assertIn(f"{mention} and {other_issue}", problems[1])
        self.assertNotIn(KEY, "\n".join(problems))
        self.assertNotIn("someone", "\n".join(problems))

    def test_a_commit_message_may_close_the_issue_the_job_file_names(self) -> None:
        self.write_result()
        self.write_app()
        log = "abc1234\0Fix the greeting\n\nCloses #12\n\0"
        self.assertEqual(self.evaluate(FakeRun(log=log), FACTORY_JOB_DIR=str(self.write_job(12))), [])
        problems = self.evaluate(FakeRun(log=log), FACTORY_JOB_DIR=str(self.write_job(13)))
        self.assertEqual(len(problems), 1)
        self.assertIn("commit abc1234", problems[0])
        self.assertEqual(len(self.evaluate(FakeRun(log=log))), 1)  # without a job file no issue is its own

    def test_the_job_file_names_the_stage_and_the_base_whatever_the_environment_says(self) -> None:
        self.write_result(stage="revise")
        self.write_app()
        job_dir = self.write_job(12)
        job = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
        (job_dir / "job.json").write_text(json.dumps({**job, "stage": "revise"}), encoding="utf-8")
        cases = {"decoys": {"FACTORY_STAGE": "step", "FACTORY_BASE_SHA": "decoy"},
                 "nothing": {"FACTORY_STAGE": "", "FACTORY_BASE_SHA": ""}}
        for name, variables in cases.items():
            with self.subTest(name):
                run = FakeRun(count="0")  # a FakeRun knows only BASE: a command with the decoy fails the test
                problems = finish_check.evaluate({**self.env(**variables), "FACTORY_JOB_DIR": str(job_dir)},
                                                 self.repo, run)
                self.assertEqual(problems, [])
                self.assertNotIn(("git", "rev-list", "--count", f"{BASE}..HEAD"), run.commands())  # revise

    def test_without_a_usable_job_file_the_environment_names_the_stage_and_the_base(self) -> None:
        self.write_result()
        self.write_app()
        job_dir = self.root / "job"
        job_dir.mkdir()
        for content in (None, "not json", json.dumps({"stage": 5, "base_sha": BASE}), json.dumps(["x"])):
            with self.subTest(content=content):
                if content is not None:
                    (job_dir / "job.json").write_text(content, encoding="utf-8")
                run = FakeRun(count="0")
                problems = finish_check.evaluate({**self.env(), "FACTORY_JOB_DIR": str(job_dir)}, self.repo, run)
                self.assertEqual(len(problems), 1)
                self.assertIn("no commits", problems[0])  # the stage is the environment's step

    def test_a_check_started_with_the_environment_ignored_starts_the_repository_checker_so_too(self) -> None:
        self.write_result()
        self.write_app()
        for ignored, flags in ((1, ("-E", "-s")), (0, ())):
            with self.subTest(ignored=ignored):
                run = FakeRun()
                started = mock.Mock(executable=sys.executable, flags=mock.Mock(ignore_environment=ignored))
                with mock.patch.object(finish_check, "sys", started):
                    self.assertEqual(self.evaluate(run), [])
                (checker,) = [argv for argv in run.commands() if argv[-1].endswith("check_repo.py")]
                self.assertEqual(checker, (sys.executable, *flags, "scripts/check_repo.py"))

    def test_done_and_clean_is_allowed(self) -> None:
        self.write_result()
        self.write_app()
        run = FakeRun()
        self.assertEqual(self.evaluate(run), [])
        quick_call = [call for call in run.calls if call[0] == ("sh", "-c", "make quick")]
        self.assertEqual(quick_call, [(("sh", "-c", "make quick"), self.repo / "apps" / "x", 600)])

    def test_done_with_uncommitted_work_blocks(self) -> None:
        self.write_result()
        self.write_app()
        problems = self.evaluate(FakeRun(status=" M apps/x/a.ts\n"))
        self.assertEqual(len(problems), 1)
        self.assertIn("uncommitted", problems[0])
        self.assertIn("apps/x/a.ts", problems[0])

    def test_done_step_without_commits_blocks_but_revise_does_not(self) -> None:
        self.write_app()
        self.write_result(stage="step")
        problems = self.evaluate(FakeRun(count="0"), stage="step")
        self.assertEqual(len(problems), 1)
        self.assertIn("no commits", problems[0])
        self.write_result(stage="revise")
        run = FakeRun(count="0")
        self.assertEqual(self.evaluate(run, stage="revise"), [])
        self.assertNotIn(("git", "rev-list", "--count", f"{BASE}..HEAD"), run.commands())
        self.write_result(stage="fix")
        self.assertEqual(self.evaluate(FakeRun(count="0"), stage="fix"), [])

    def test_done_touching_a_protected_path_blocks(self) -> None:
        self.write_result()
        self.write_app()
        problems = self.evaluate(FakeRun(diff="apps/x/a.ts\nAGENTS.md\n"))
        self.assertEqual(len(problems), 1)
        self.assertIn("AGENTS.md", problems[0])
        self.assertIn("may not write", problems[0])

    def test_a_protected_file_moved_into_an_app_is_still_refused(self) -> None:
        # with renames detected git would list only the new name; the command asks for both
        self.write_result()
        self.write_app()
        run = FakeRun(diff="AGENTS.md\napps/x/notes.md\n")
        problems = self.evaluate(run)
        self.assertEqual(len(problems), 1)
        self.assertIn("AGENTS.md", problems[0])
        self.assertIn("may not write", problems[0])
        self.assertIn(DIFF_ARGV, run.commands())

    def test_failing_repository_checker_blocks(self) -> None:
        self.write_result()
        self.write_app()
        problems = self.evaluate(FakeRun(checker=(1, "secret found in apps/x/a.ts")))
        self.assertEqual(len(problems), 1)
        self.assertIn("scripts/check_repo.py", problems[0])
        self.assertIn("secret found", problems[0])

    def test_failing_quick_command_blocks_with_output_tail(self) -> None:
        self.write_result()
        self.write_app()
        output = "\n".join(f"line {n}" for n in range(1, 61))
        problems = self.evaluate(FakeRun(quick=(2, output)))
        self.assertEqual(len(problems), 1)
        self.assertIn("apps/x", problems[0])
        self.assertIn("line 60", problems[0])
        self.assertIn("line 21", problems[0])
        self.assertNotIn("line 20\n", problems[0] + "\n")

    def test_app_without_quick_command_is_not_run(self) -> None:
        self.write_result()
        self.write_app(quick=False)
        run = FakeRun()
        self.assertEqual(self.evaluate(run), [])
        self.assertNotIn(("sh", "-c", "make quick"), run.commands())

    def test_quick_command_timeout_is_a_problem_not_a_crash(self) -> None:
        self.write_result()
        self.write_app()
        problems = self.evaluate(FakeRun(quick=(124, "timed out after 600 seconds")), FACTORY_QUICK_TIMEOUT="600")
        self.assertEqual(len(problems), 1)
        self.assertIn("timed out after 600 seconds", problems[0])

    def test_quick_timeout_comes_from_the_environment_or_defaults(self) -> None:
        self.write_result()
        self.write_app()
        for value, expected in (("30", 30), ("abc", 600), ("0", 600), ("-5", 600), ("", 600), ("nan", 600), ("inf", 600)):
            with self.subTest(value=value):
                run = FakeRun()
                self.evaluate(run, FACTORY_QUICK_TIMEOUT=value)
                timeouts = [call[2] for call in run.calls if call[0][0] == "sh"]
                self.assertEqual(timeouts, [expected])

    def test_app_whose_factory_toml_does_not_load_blocks(self) -> None:
        self.write_result()
        (self.repo / "apps" / "x" / "factory.toml").write_text("schema = 2\n", encoding="utf-8")
        problems = self.evaluate(FakeRun())
        self.assertEqual(len(problems), 1)
        self.assertIn("apps/x/factory.toml", problems[0])
        self.assertIn("schema: must be 1", problems[0])

    def test_deleted_app_directory_is_skipped(self) -> None:
        self.write_result()
        run = FakeRun(diff="apps/gone/a.ts\n")
        self.assertEqual(self.evaluate(run), [])

    def test_apps_are_processed_in_sorted_order(self) -> None:
        self.write_result()
        self.write_app(name="b")
        self.write_app(name="a")
        problems = self.evaluate(FakeRun(diff="apps/b/x\napps/a/y\napps/a/z\n", quick=(1, "boom")))
        self.assertEqual(len(problems), 2)
        self.assertIn("apps/a", problems[0])
        self.assertIn("apps/b", problems[1])

    def test_failing_git_command_is_a_problem_carrying_its_output(self) -> None:
        self.write_result()
        self.write_app()
        run = FakeRun()
        run.answers[("git", "status", "--porcelain")] = (128, "fatal: not a git repository")
        problems = self.evaluate(run)
        self.assertEqual(len(problems), 1)
        self.assertIn("git status --porcelain", problems[0])
        self.assertIn("not a git repository", problems[0])

    def test_non_ascii_path_marks_its_app_as_touched(self) -> None:
        self.write_result()
        self.write_app()
        run = FakeRun(diff="apps/x/café.ts\n", quick=(1, "boom"))
        problems = self.evaluate(run)
        self.assertEqual(len(problems), 1)
        self.assertIn("apps/x", problems[0])
        diff_calls = [argv for argv in run.commands() if "diff" in argv]
        self.assertEqual(diff_calls, [DIFF_ARGV])

    def test_unreadable_factory_config_keeps_the_problems_already_found(self) -> None:
        from factory import config as factory_config

        self.write_result()
        self.write_app()
        broken = self.root / "broken.toml"
        broken.write_text("not = [valid", encoding="utf-8")
        run = FakeRun(status=" M apps/x/a.ts\n", checker=(1, "secret found"))
        with mock.patch.object(factory_config, "DEFAULT_PATH", broken):
            problems = self.evaluate(run)
        self.assertEqual(len(problems), 3)
        self.assertIn("uncommitted", problems[0])
        self.assertIn("factory configuration", problems[1])
        self.assertIn(broken.name, problems[1])
        self.assertIn("scripts/check_repo.py", problems[2])
        self.assertNotIn(("sh", "-c", "make quick"), run.commands())

    def test_quick_command_runs_only_for_stages_that_install_dependencies(self) -> None:
        for stage, runs in (("design", False), ("plan", False), ("step", True), ("fix", True), ("revise", True),
                            ("fix_issue", True)):
            with self.subTest(stage=stage):
                self.write_result(stage=stage)
                self.write_app()
                run = FakeRun(quick=(1, "boom"))
                problems = self.evaluate(run, stage=stage)
                self.assertEqual(("sh", "-c", "make quick") in run.commands(), runs)
                self.assertEqual(len(problems), 1 if runs else 0, problems)

    def test_history_rewritten_below_the_base_blocks(self) -> None:
        self.write_result()
        self.write_app()
        run = FakeRun(ancestor=(1, ""))
        problems = self.evaluate(run)
        self.assertEqual(len(problems), 1)
        self.assertIn("rewritten", problems[0])
        self.assertIn("Restore the base commit", problems[0])
        commands = run.commands()
        self.assertLess(commands.index(("git", "status", "--porcelain")),
                        commands.index(("git", "merge-base", "--is-ancestor", BASE, "HEAD")))

    def test_base_that_is_an_ancestor_adds_no_problem(self) -> None:
        self.write_result()
        self.write_app()
        run = FakeRun(ancestor=(0, ""))
        self.assertEqual(self.evaluate(run), [])
        self.assertIn(("git", "merge-base", "--is-ancestor", BASE, "HEAD"), run.commands())

    def test_quick_timeout_above_the_ceiling_is_clamped(self) -> None:
        self.write_result()
        self.write_app()
        run = FakeRun()
        self.evaluate(run, FACTORY_QUICK_TIMEOUT="5000")
        self.assertEqual([call[2] for call in run.calls if call[0][0] == "sh"], [600])

    def test_deadline_reached_before_the_quick_command_skips_it_and_says_so(self) -> None:
        self.write_result()
        self.write_app()
        clock = Clock()
        run = SlowRun(clock, 300)  # the deadline passes while the git calls run, before the checker and the quick command
        problems = finish_check.evaluate(self.env(), self.repo, run, now=clock)
        self.assertNotIn(("sh", "-c", "make quick"), run.commands())
        self.assertEqual(len(problems), 1)
        self.assertIn("ran out of time", problems[0])
        self.assertIn("840", problems[0])
        self.assertIn("did not run", problems[0])

    def test_deadline_names_the_quick_command_that_did_not_run(self) -> None:
        self.write_result()
        self.write_app()
        clock = Clock()

        class Late(FakeRun):
            def __call__(self, argv, cwd, timeout):
                result = super().__call__(argv, cwd, timeout)
                if argv[-1].endswith("check_repo.py"):
                    clock.seconds = 840
                return result

        run = Late()
        problems = finish_check.evaluate(self.env(), self.repo, run, now=clock)
        self.assertNotIn(("sh", "-c", "make quick"), run.commands())
        self.assertEqual(len(problems), 1)
        self.assertIn("apps/x", problems[0])
        self.assertIn("ran out of time", problems[0])

    def test_every_call_gets_the_smaller_of_its_timeout_and_the_time_left(self) -> None:
        self.write_result()
        self.write_app()
        clock = Clock()

        class AfterStatus(FakeRun):
            def __call__(self, argv, cwd, timeout):
                result = super().__call__(argv, cwd, timeout)
                if tuple(argv) == ("git", "status", "--porcelain"):
                    clock.seconds = 740  # leaves 100 seconds
                return result

        run = AfterStatus()
        self.assertEqual(finish_check.evaluate(self.env(), self.repo, run, now=clock), [])
        self.assertEqual(run.calls[0][2], 120)  # the first call still had the whole budget
        self.assertEqual([call[2] for call in run.calls[1:]], [100, 100, 100, 100, 100, 100])

    def test_touched_apps_ignores_files_outside_an_app(self) -> None:
        paths = ["apps/README.md", "apps/x/a", "apps/x/b/c", "docs/apps/y/z", "apps/w/q"]
        self.assertEqual(finish_check.touched_apps(paths), ["w", "x"])


class MainTests(unittest.TestCase):
    def run_main(self, env: dict[str, str]) -> tuple[str, int]:
        out = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(out), \
                mock.patch("sys.stdin", io.TextIOWrapper(io.BytesIO(b"{}"))):
            with self.assertRaises(SystemExit) as raised:
                finish_check.main()
        return out.getvalue(), raised.exception.code

    def test_interactive_session_prints_nothing_and_exits_zero(self) -> None:
        with mock.patch.object(finish_check, "evaluate", side_effect=AssertionError("must not run")):
            self.assertEqual(self.run_main({}), ("", 0))

    def test_factory_run_with_problems_prints_a_block_decision(self) -> None:
        with mock.patch.object(finish_check, "evaluate", return_value=["one", "two"]):
            out, code = self.run_main({"FACTORY_RUN": "1"})
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), {"decision": "block", "reason": "one\ntwo"})

    def test_factory_run_without_problems_prints_nothing(self) -> None:
        with mock.patch.object(finish_check, "evaluate", return_value=[]):
            self.assertEqual(self.run_main({"FACTORY_RUN": "1"}), ("", 0))

    def test_unexpected_exception_becomes_one_readable_problem(self) -> None:
        with mock.patch.object(finish_check, "evaluate", side_effect=KeyError("secret detail")):
            out, code = self.run_main({"FACTORY_RUN": "1"})
        self.assertEqual(code, 0)
        reason = json.loads(out)["reason"]
        self.assertIn("finish check itself failed", reason)
        self.assertIn("KeyError", reason)
        self.assertNotIn("Traceback", reason)


class RunCommandTests(unittest.TestCase):
    def test_timeout_returns_124_with_a_message(self) -> None:
        code, output = finish_check.run_command([finish_check.sys.executable, "-c", "import time; time.sleep(5)"],
                                                Path.cwd(), 1)
        self.assertEqual(code, 124)
        self.assertIn("timed out after 1 seconds", output)

    @unittest.skipUnless(shutil.which("sh"), "needs a POSIX shell")
    def test_timeout_returns_promptly_even_when_a_grandchild_holds_the_pipe(self) -> None:
        started = time.monotonic()
        code, output = finish_check.run_command(["sh", "-c", "sleep 30 & wait"], Path.cwd(), 1)
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(code, 124)
        self.assertIn("timed out after 1 seconds", output)

    @unittest.skipUnless(shutil.which("sh"), "needs a POSIX shell")
    def test_a_pipe_given_up_on_is_closed_when_its_reader_ends(self) -> None:
        # On Windows the grandchild outlives the killed shell and holds the pipe longer than the grace period.
        with warnings.catch_warnings(record=True) as caught, mock.patch.object(finish_check, "KILL_GRACE", 0.2):
            warnings.simplefilter("always", ResourceWarning)
            code, _ = finish_check.run_command(["sh", "-c", "sleep 2 & wait"], Path.cwd(), 1)
            time.sleep(2.5)
            gc.collect()
        self.assertEqual(code, 124)
        self.assertEqual([str(warning.message) for warning in caught if warning.category is ResourceWarning], [])

    @unittest.skipUnless(shutil.which("sh"), "needs a POSIX shell")
    def test_a_process_that_hit_the_timeout_with_a_grandchild_still_exits_cleanly(self) -> None:
        script = ("import sys\n"
                  "from pathlib import Path\n"
                  "from factory.tests.hookload import load_hook\n"
                  "code, output = load_hook('finish_check').run_command(['sh', '-c', 'sleep 30 & wait'], Path.cwd(), 1)\n"
                  "print(code, output)\n")
        started = time.monotonic()
        child = subprocess.run([sys.executable, "-W", "error", "-c", script], cwd=finish_check.REPO_ROOT, capture_output=True,
                               text=True, timeout=60)
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(child.returncode, 0, child.stderr)
        self.assertIn("124 timed out after 1 seconds", child.stdout)
        self.assertNotIn("Fatal Python error", child.stderr)
        self.assertNotIn("Exception ignored", child.stderr)

    def test_output_and_exit_code_are_returned(self) -> None:
        code, output = finish_check.run_command(
            [finish_check.sys.executable, "-c", "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"],
            Path.cwd(), 30)
        self.assertEqual(code, 3)
        self.assertIn("out", output)
        self.assertIn("err", output)

    def test_missing_program_is_a_result_not_a_crash(self) -> None:
        code, output = finish_check.run_command(["no-such-program-for-finish-check"], Path.cwd(), 5)
        self.assertEqual(code, 127)
        self.assertIn("could not run", output)


EPIC_ROOT = "apps/x/docs/epics"
DESIGN_PATH = f"{EPIC_ROOT}/12-search/DESIGN.md"
PLAN_PATH = f"{EPIC_ROOT}/12-search/PLAN.md"


def listed(*entries: str | tuple[str, str]) -> str:
    """Entries as `git log -z --raw` lists them: a path (added as a regular file) or a path and the new mode."""
    out = ""
    for entry in entries:
        path, mode = (entry, REGULAR) if isinstance(entry, str) else entry
        status = "D" if mode == "000000" else "A"
        out += f":000000 {mode} {NULL_ID} {'1' * 40} {status}\0{path}\0"
    return out


class DocumentBranchTests(EvaluateFixture):
    """What a run on a design or a plan branch may leave behind: the dispatcher's answers, before the run ends."""

    def setUp(self) -> None:
        super().setUp()
        self.write_app()

    def job(self, kind: str, stage: str | None = None, **fields: object) -> dict[str, str]:
        """The environment of a run on the branch of `kind`; the job file is the one `jobs.job_file` writes."""
        stage = stage or kind
        self.write_result(stage=stage)
        job_dir = self.root / "job"
        job_dir.mkdir(exist_ok=True)
        record = {"schema": 1, "stage": stage, "app": "x", "issue": {"number": 12, "title": "T"}, "epic": 12,
                  "step_id": None, "branch": f"factory/{kind}-12", "base_sha": FULL_BASE, "round": 0, **fields}
        (job_dir / "job.json").write_text(json.dumps(record), encoding="utf-8")
        return {"FACTORY_JOB_DIR": str(job_dir)}

    def run_of(self, head: tuple[str, ...] = (), base: tuple[str, ...] = (DESIGN_PATH,), modes: dict | None = None,
               **kwargs) -> FakeRun:
        """A run whose tree at `HEAD` holds the files `head` and whose tree at the base holds the files `base`."""
        modes = modes or {}
        trees = {"HEAD": {path: modes.get(path, REGULAR) for path in head},
                 FULL_BASE: {path: modes.get(path, REGULAR) for path in base}}
        return FakeRun(base=FULL_BASE, trees=trees, **kwargs)

    def test_a_design_that_changes_its_documents_only_may_end_and_the_checker_gets_the_base(self) -> None:
        run = self.run_of(head=(DESIGN_PATH,), paths=listed(DESIGN_PATH, "apps/x/AGENTS.md", "apps/README.md",
                                                            "apps/x/docs/glossary.md"))
        self.assertEqual(self.evaluate(run, "design", **self.job("design")), [])
        (checker,) = [argv for argv in run.commands() if any(part.endswith("check_repo.py") for part in argv)]
        self.assertEqual(checker[-2:], ("--plan-base", FULL_BASE))
        self.assertEqual(checker[-3], "scripts/check_repo.py")

    def test_a_design_that_changed_application_code_in_any_commit_is_named(self) -> None:
        # the net change is clean: a later commit removed the code, which the dispatcher still refuses
        run = self.run_of(head=(DESIGN_PATH,), diff=f"{DESIGN_PATH}\n",
                          paths=listed("apps/x/src/a.ts", DESIGN_PATH, ("apps/x/src/a.ts", "000000")))
        problems = self.evaluate(run, "design", **self.job("design"))
        self.assertEqual(len(problems), 2, problems)
        self.assertTrue(all(problem.startswith("apps/x/src/a.ts ") for problem in problems), problems)
        self.assertIn("a design may change only", problems[0])

    def test_a_design_may_not_touch_a_plan_or_change_a_file_of_another_app_or_another_epics_directory(self) -> None:
        other = f"{EPIC_ROOT}/13-other/DESIGN.md"
        run = self.run_of(head=(DESIGN_PATH,), paths=listed(DESIGN_PATH, PLAN_PATH, "apps/y/README.md", other, "README.md"))
        problems = self.evaluate(run, "design", **self.job("design"))
        self.assertEqual([problem.split(" ")[0] for problem in problems],
                         [PLAN_PATH, "apps/y/README.md", other, "README.md"])

    def test_a_design_may_not_add_a_file_that_is_no_document_or_a_dot_file_under_docs(self) -> None:
        paths = ["apps/x/docs/run.sh", "apps/x/docs/.hidden.md", "apps/x/docs/NOTES.MD"]
        run = self.run_of(head=(DESIGN_PATH,), paths=listed(DESIGN_PATH, *paths))
        problems = self.evaluate(run, "design", **self.job("design"))
        self.assertEqual([problem.split(" ")[0] for problem in problems], paths)

    def test_a_design_without_its_document_or_with_two_directories_is_named(self) -> None:
        job = self.job("design")
        problems = self.evaluate(self.run_of(head=(), paths=listed("apps/x/AGENTS.md")), "design", **job)
        self.assertEqual(len(problems), 1, problems)
        run = self.run_of(head=(DESIGN_PATH, f"{EPIC_ROOT}/12-other/DESIGN.md"), paths=listed(DESIGN_PATH))
        problems = self.evaluate(run, "design", **job)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("12", problems[0])
        self.assertIn("one directory", problems[0])

    def test_a_design_document_that_is_no_regular_file_is_no_document(self) -> None:
        for name, modes, head in (("a link", {DESIGN_PATH: "120000"}, (DESIGN_PATH,)),
                                  ("a submodule", {DESIGN_PATH: "160000"}, (DESIGN_PATH,)),
                                  ("a directory", {}, (f"{DESIGN_PATH}/inner",))):
            with self.subTest(name):
                run = self.run_of(head=head, modes=modes, paths=listed("apps/x/AGENTS.md"))
                problems = self.evaluate(run, "design", **self.job("design"))
                self.assertEqual(len(problems), 1, problems)
                self.assertIn("DESIGN.md", problems[0])

    def test_the_working_tree_does_not_change_the_answer(self) -> None:
        folder = self.repo / "apps" / "x" / "docs" / "epics"
        (folder / "12-extra").mkdir(parents=True)  # an empty directory, which git does not track
        (folder / "12-search").mkdir()
        (folder / "12-search" / "DESIGN.md").write_text("untracked\n", encoding="utf-8")
        run = self.run_of(head=(DESIGN_PATH,), paths=listed(DESIGN_PATH))
        self.assertEqual(self.evaluate(run, "design", **self.job("design")), [])
        empty = self.run_of(head=(), paths=listed("apps/x/AGENTS.md"))  # the tree lacks the file the checkout holds
        self.assertEqual(len(self.evaluate(empty, "design", **self.job("design"))), 1)
        link = folder / "12-link"
        try:
            link.symlink_to(folder / "12-search", target_is_directory=True)
        except (OSError, NotImplementedError):
            return  # no symbolic links here
        self.assertEqual(self.evaluate(run, "design", **self.job("design")), [])

    def test_the_trees_are_read_with_git_and_an_argument_list_of_validated_parts(self) -> None:
        run = self.run_of(head=(DESIGN_PATH, PLAN_PATH), paths=listed(PLAN_PATH))
        self.evaluate(run, "plan", **self.job("plan"))
        reads = [argv for argv in run.commands() if argv[:3] == ("git", "ls-tree", "-z")]
        self.assertIn(("git", "ls-tree", "-z", FULL_BASE, "--", f"{EPIC_ROOT}/"), reads)
        self.assertIn(("git", "ls-tree", "-z", FULL_BASE, "--", DESIGN_PATH), reads)
        self.assertIn(("git", "ls-tree", "-z", "HEAD", "--", f"{EPIC_ROOT}/"), reads)
        self.assertIn(("git", "ls-tree", "-z", "HEAD", "--", PLAN_PATH), reads)

    def test_a_plan_that_changes_only_its_plan_beside_the_design_may_end(self) -> None:
        run = self.run_of(head=(DESIGN_PATH, PLAN_PATH), paths=listed(PLAN_PATH))
        self.assertEqual(self.evaluate(run, "plan", **self.job("plan")), [])

    def test_a_plan_that_also_touches_the_design_or_anything_else_is_named(self) -> None:
        run = self.run_of(head=(DESIGN_PATH, PLAN_PATH),
                          paths=listed(PLAN_PATH, DESIGN_PATH, "apps/x/AGENTS.md", f"{EPIC_ROOT}/13-other/PLAN.md"))
        problems = self.evaluate(run, "plan", **self.job("plan"))
        self.assertEqual([problem.split(" ")[0] for problem in problems],
                         [DESIGN_PATH, "apps/x/AGENTS.md", f"{EPIC_ROOT}/13-other/PLAN.md"])
        self.assertTrue(all("a plan may change only" in problem for problem in problems), problems)

    def test_a_plan_written_into_a_stray_directory_and_moved_is_told_the_strays_path(self) -> None:
        stray = f"{EPIC_ROOT}/12-stray/PLAN.md"
        run = self.run_of(head=(DESIGN_PATH, PLAN_PATH), paths=listed(stray, (stray, "000000"), PLAN_PATH))
        problems = self.evaluate(run, "plan", **self.job("plan"))
        self.assertEqual([problem.split(" ")[0] for problem in problems], [stray, stray])

    def test_a_plan_whose_base_has_no_design_or_two_is_a_problem_in_fixed_words(self) -> None:
        for name, base in (("none", ()), ("two", (DESIGN_PATH, f"{EPIC_ROOT}/12-other/DESIGN.md"))):
            with self.subTest(name):
                run = self.run_of(head=(DESIGN_PATH, PLAN_PATH), base=base, paths=listed(PLAN_PATH))
                problems = self.evaluate(run, "plan", **self.job("plan"))
                self.assertEqual(len(problems), 1, problems)
                self.assertIn("one DESIGN.md at FACTORY_BASE_SHA", problems[0])

    def test_a_plan_without_its_plan_file_is_named(self) -> None:
        run = self.run_of(head=(DESIGN_PATH,), paths=listed(DESIGN_PATH))
        problems = self.evaluate(run, "plan", **self.job("plan"))
        self.assertTrue(any("PLAN.md" in problem and "regular file" in problem for problem in problems), problems)

    def test_a_link_an_executable_and_a_submodule_are_named_for_a_design_and_a_plan(self) -> None:
        for mode in ("120000", "100755", "160000"):
            with self.subTest(mode=mode, kind="design"):
                path = "apps/x/docs/a.md"
                run = self.run_of(head=(DESIGN_PATH,), paths=listed(DESIGN_PATH, (path, mode)))
                problems = self.evaluate(run, "design", **self.job("design"))
                self.assertEqual(len(problems), 1, problems)
                self.assertTrue(problems[0].startswith(f"{path} is changed by a commit of this design branch as a link"),
                                problems)
            with self.subTest(mode=mode, kind="plan"):
                run = self.run_of(head=(DESIGN_PATH, PLAN_PATH), paths=listed((PLAN_PATH, mode)),
                                  modes={PLAN_PATH: mode})
                problems = self.evaluate(run, "plan", **self.job("plan"))
                self.assertTrue(any(problem.startswith(f"{PLAN_PATH} is changed by a commit of this plan branch as a link")
                                    for problem in problems), problems)

    def test_a_deletion_is_not_a_mode_problem(self) -> None:
        run = self.run_of(head=(DESIGN_PATH,), paths=listed(DESIGN_PATH, ("apps/x/docs/old.md", "000000")))
        self.assertEqual(self.evaluate(run, "design", **self.job("design")), [])

    def test_a_path_in_a_mode_problem_is_shown_as_printable_ascii(self) -> None:
        path = "apps/x/docs/café.md"
        run = self.run_of(head=(DESIGN_PATH,), paths=listed(DESIGN_PATH, (path, "100755")))
        (problem,) = self.evaluate(run, "design", **self.job("design"))
        self.assertTrue(problem.startswith("apps/x/docs/caf?.md is changed"), problem)

    def test_a_fix_or_revise_run_on_a_plan_branch_is_held_to_the_plans_scope(self) -> None:
        for stage in ("fix", "revise"):
            with self.subTest(stage):
                run = self.run_of(head=(DESIGN_PATH, PLAN_PATH), paths=listed(PLAN_PATH, "apps/x/a.ts"), count="0")
                problems = self.evaluate(run, stage, **self.job("plan", stage))
                self.assertEqual(len(problems), 1, problems)
                self.assertIn("apps/x/a.ts", problems[0])

    def test_a_job_file_without_a_usable_app_or_epic_is_a_problem_in_itself(self) -> None:
        for name, fields in {"no app": {"app": None}, "an app that cannot name a path": {"app": "../x"},
                             "no epic": {"epic": None}, "an epic that is a boolean": {"epic": True},
                             "an epic of zero": {"epic": 0}, "an epic that is text": {"epic": "12"}}.items():
            with self.subTest(name):
                run = self.run_of(head=(DESIGN_PATH,), paths=listed(DESIGN_PATH))
                problems = self.evaluate(run, "design", **self.job("design", **fields))
                self.assertEqual(len(problems), 1, problems)
                self.assertIn("job file", problems[0])

    def test_a_commit_that_would_close_the_epic_is_named_without_its_text(self) -> None:
        log = "abc1234\0Add the design\n\nCloses #12\n\0def5678\0See #12 for ZZQUUX\n\0"
        for stage in ("design", "fix"):
            with self.subTest(stage):
                run = self.run_of(head=(DESIGN_PATH,), paths=listed(DESIGN_PATH), log=log, count="1")
                problems = self.evaluate(run, stage, **self.job("design", stage))
                self.assertEqual(len(problems), 1, problems)
                self.assertIn("commit abc1234", problems[0])
                self.assertIn("close the epic", problems[0])
                self.assertIn("only a person closes an epic", problems[0])
                self.assertNotIn("only the factory", problems[0])
                self.assertNotIn("ZZQUUX", problems[0])

    def test_a_step_branch_is_checked_as_today(self) -> None:
        run = self.run_of(paths=listed("apps/x/src/a.ts"), diff="apps/x/a.ts\n", log="abc1234\0Closes #12\n\0")
        self.assertEqual(self.evaluate(run, "step", **self.job("step")), [])
        self.assertNotIn(paths_argv(FULL_BASE), run.commands())

    def test_a_failing_listing_of_the_commits_paths_or_of_a_tree_is_a_problem_not_a_pass(self) -> None:
        class Failing(FakeRun):
            def __call__(self, argv, cwd, timeout):
                if tuple(argv) == paths_argv(FULL_BASE):
                    return 128, "fatal"
                return super().__call__(argv, cwd, timeout)

        run = Failing(base=FULL_BASE, trees={"HEAD": {DESIGN_PATH: REGULAR}})
        problems = self.evaluate(run, "design", **self.job("design"))
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("cannot tell", problems[0])
        for spec in (f"{EPIC_ROOT}/", DESIGN_PATH):
            with self.subTest(spec=spec):
                run = self.run_of(head=(DESIGN_PATH,), paths=listed(DESIGN_PATH), failing=(spec,))
                problems = self.evaluate(run, "design", **self.job("design"))
                self.assertEqual(len(problems), 1, problems)
                self.assertIn("cannot tell", problems[0])

    def test_an_output_of_git_log_that_is_not_in_the_form_git_prints_is_a_problem(self) -> None:
        run = self.run_of(head=(DESIGN_PATH,), paths="apps/x/docs/a.md\0")
        problems = self.evaluate(run, "design", **self.job("design"))
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("cannot read", problems[0])

    def test_quick_does_not_run_for_the_stages_that_write_documents(self) -> None:
        run = self.run_of(head=(DESIGN_PATH,), paths=listed("apps/x/AGENTS.md", DESIGN_PATH))
        self.assertEqual(self.evaluate(run, "design", **self.job("design")), [])
        self.assertNotIn(("sh", "-c", "make quick"), run.commands())

    def test_the_checker_gets_the_plan_base_of_the_job_file_before_the_base(self) -> None:
        plan_base = "f" * 40
        run = self.run_of(head=(DESIGN_PATH, PLAN_PATH), paths=listed(PLAN_PATH))
        self.assertEqual(self.evaluate(run, "fix", **self.job("plan", "fix", plan_base=plan_base)), [])
        (checker,) = [argv for argv in run.commands() if any(part.endswith("check_repo.py") for part in argv)]
        self.assertEqual(checker[-2:], ("--plan-base", plan_base))

    def test_a_plan_base_that_is_present_and_not_a_full_commit_id_is_one_problem_and_is_never_passed(self) -> None:
        for value in ("HEAD", "F" * 40, "abc", 12, ["a" * 40], "-" + "a" * 39):
            with self.subTest(value=value):
                run = self.run_of(head=(DESIGN_PATH, PLAN_PATH), paths=listed(PLAN_PATH))
                problems = self.evaluate(run, "plan", **self.job("plan", plan_base=value))
                self.assertEqual(len(problems), 1, problems)
                self.assertIn("plan_base is not a full commit id", problems[0])
                (checker,) = [argv for argv in run.commands() if any(part.endswith("check_repo.py") for part in argv)]
                self.assertEqual(checker[-2:], ("--plan-base", FULL_BASE))
                if value != "HEAD":  # the revision of the listing of the tree at the end of the branch
                    self.assertFalse(any(part == value for argv in run.commands() for part in argv))
        for value in (None, ""):
            with self.subTest(value=value):
                run = self.run_of(head=(DESIGN_PATH, PLAN_PATH), paths=listed(PLAN_PATH))
                self.assertEqual(self.evaluate(run, "plan", **self.job("plan", plan_base=value)), [])

    def test_a_base_that_is_not_a_full_commit_id_on_a_design_or_plan_branch_is_one_problem_and_not_passed_to_git(self) -> None:
        run = FakeRun(trees={})
        problems = self.evaluate(run, "design", **self.job("design", base_sha=BASE))
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("job file's base is not a full commit id", problems[0])
        self.assertFalse(any(argv[:2] == ("git", "ls-tree") or argv == paths_argv(BASE) for argv in run.commands()))
        (checker,) = [argv for argv in run.commands() if any(part.endswith("check_repo.py") for part in argv)]
        self.assertNotIn("--plan-base", checker)


class RealGitTests(unittest.TestCase):
    """The output of the real `git log` command that the finish check parses, from a throwaway repository."""

    def test_the_paths_and_modes_of_real_commits_are_parsed_with_a_tab_and_a_newline_in_a_path(self) -> None:
        from factory.tests.gitrepo import Repo

        with tempfile.TemporaryDirectory() as holder:
            repo = Repo(Path(holder) / "repo")
            base = repo.commit({"z.txt": "z\n"})
            repo.commit({"a.txt": "a\n", "bin/run": "x\n", "lib": "b" * 40},
                        mode={"bin/run": "100755", "lib": "160000"})
            tab, newline = "docs/with\ttab.md", "docs/with\nnewline.md"
            # git mktree takes the names that the index refuses on some platforms
            first = repo.tree({"a.txt": "a\n", "z.txt": "z\n", "docs": {"with\ttab.md": "t\n", "with\nnewline.md": "n\n"}})
            repo.commit_tree(first, [repo.head])
            second = repo.tree({"z.txt": "z\n", "docs": {"with\ttab.md": "t2\n", "with\nnewline.md": "n\n"}})
            repo.commit_tree(second, [repo.head])
            code, output = finish_check.run_command(["git", *finish_check.commit_paths_argv(base)], repo.path, 60)
            self.assertEqual(code, 0, output)
            entries = finish_check.changed_entries(output)
            self.assertIsNotNone(entries)
            by_path: dict[str, list[tuple[str, bool]]] = {}
            for mode, deleted, path in entries:
                by_path.setdefault(path, []).append((mode, deleted))
            gone = ("000000", True)
            self.assertEqual(by_path, {
                "a.txt": [(REGULAR, False), gone], "bin/run": [("100755", False), gone],
                "lib": [("160000", False), gone], tab: [(REGULAR, False), (REGULAR, False)],
                newline: [(REGULAR, False)],
            })
            self.assertEqual(len(entries), 9)


class PlanBaseTests(EvaluateFixture):
    def setUp(self) -> None:
        super().setUp()
        self.write_app()

    def test_the_checker_is_started_with_the_base_whatever_the_branch_when_it_is_a_full_commit_id(self) -> None:
        self.write_result()
        run = FakeRun(base=FULL_BASE)
        env = self.env(FACTORY_BASE_SHA=FULL_BASE)
        self.assertEqual(finish_check.evaluate(env, self.repo, run), [])
        (checker,) = [argv for argv in run.commands() if any(part.endswith("check_repo.py") for part in argv)]
        self.assertEqual(checker[-2:], ("--plan-base", FULL_BASE))

    def test_a_base_that_is_no_full_commit_id_is_not_handed_to_the_checker(self) -> None:
        self.write_result()
        run = FakeRun()
        self.assertEqual(self.evaluate(run), [])
        (checker,) = [argv for argv in run.commands() if any(part.endswith("check_repo.py") for part in argv)]
        self.assertNotIn("--plan-base", checker)


if __name__ == "__main__":
    unittest.main()
