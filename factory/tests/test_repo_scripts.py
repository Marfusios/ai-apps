"""Tests for scripts/new_app.py and scripts/check_repo.py, run in a throwaway git repository."""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HAVE_GIT = shutil.which("git") is not None


def _run(script: Path, cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(script), *args], cwd=cwd, capture_output=True, text=True, check=False
    )


@unittest.skipUnless(HAVE_GIT, "git is not on PATH")
class RepoScriptTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        for name in ("scripts", "templates"):
            shutil.copytree(ROOT / name, self.repo / name, ignore=shutil.ignore_patterns("__pycache__"))
        # The factory's Markdown links into docs/, which the throwaway repository does not have.
        shutil.copytree(
            ROOT / "factory", self.repo / "factory", ignore=shutil.ignore_patterns("__pycache__", "*.md")
        )
        (self.repo / "apps").mkdir()
        (self.repo / "apps" / "README.md").write_text(
            "# Apps\n\n| App | Purpose | Status |\n| --- | --- | --- |\n<!-- app-catalog -->\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True, capture_output=True)

    def new_app(self, name: str = "demo-app") -> subprocess.CompletedProcess:
        return _run(self.repo / "scripts" / "new_app.py", self.repo, name)

    def check(self) -> subprocess.CompletedProcess:
        return _run(self.repo / "scripts" / "check_repo.py", self.repo)

    def test_new_app_fills_placeholders_in_every_file(self) -> None:
        result = self.new_app()
        self.assertEqual(result.returncode, 0, result.stderr)
        files = [p for p in (self.repo / "apps" / "demo-app").rglob("*") if p.is_file()]
        self.assertIn("AGENTS.md", {p.name for p in files})
        for path in files:
            self.assertNotIn("{{", path.read_text(encoding="utf-8"), path.name)
        agents = (self.repo / "apps" / "demo-app" / "AGENTS.md").read_text(encoding="utf-8")
        self.assertTrue(agents.startswith("# Demo App: notes for agents"))

    def test_new_app_output_passes_check_repo(self) -> None:
        self.assertEqual(self.new_app().returncode, 0)
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_check_repo_requires_agents_md_and_factory_toml(self) -> None:
        for required in ("AGENTS.md", "factory.toml"):
            with self.subTest(required=required):
                if not (self.repo / "apps" / "demo-app").exists():
                    self.assertEqual(self.new_app().returncode, 0)
                target = self.repo / "apps" / "demo-app" / required
                saved = target.read_text(encoding="utf-8")
                target.unlink()
                result = self.check()
                target.write_text(saved, encoding="utf-8")
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"apps/demo-app: missing {required}", result.stdout)

    def test_check_repo_reports_factory_toml_problems(self) -> None:
        self.assertEqual(self.new_app().returncode, 0)
        path = self.repo / "apps" / "demo-app" / "factory.toml"
        path.write_text(
            path.read_text(encoding="utf-8").replace("[commands]", "[commands]\nextra = \"x\""),
            encoding="utf-8",
        )
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("apps/demo-app/factory.toml: commands.extra", result.stdout)

    def test_check_repo_survives_unloadable_factory_config(self) -> None:
        self.assertEqual(self.new_app().returncode, 0)
        (self.repo / "factory" / "config.toml").write_text("not valid = = toml", encoding="utf-8")
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("factory/config.toml", result.stdout)
        self.assertNotIn("Traceback", result.stderr)

    def test_check_repo_scans_lines_as_the_bot_posts_them_and_names_each_problem(self) -> None:
        self.assertEqual(self.new_app().returncode, 0)
        key = "sk-" + "a" * 24
        home = "/" + "home" + "/someone/x"
        address = ".".join(("192", "168", "1", "1"))
        notes = self.repo / "apps" / "demo-app" / "notes.txt"
        notes.write_text(f"fine\n{home}\n{address}\n{key[:10]}\x1c{key[10:]}\n", encoding="utf-8")
        result = self.check()
        self.assertEqual(result.returncode, 1)
        prefix = f"  {Path('apps', 'demo-app', 'notes.txt')}"
        self.assertEqual([line for line in result.stdout.splitlines() if "notes.txt" in line], [
            f"{prefix}:2: personal filesystem path; remove it before committing",
            f"{prefix}:3: private network address; use portable configuration",
            f"{prefix}:4: possible provider key; remove it before committing",
        ])

    # The plan linter: the plans live in a throwaway repository next to an app that passes every other check.

    def check_with(self, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
        return _run(self.repo / "scripts" / "check_repo.py", cwd or self.repo, *args)

    def git(self, *args: str) -> str:
        done = subprocess.run(
            ["git", "-c", "user.name=tester", "-c", "user.email=tester@example.invalid",
             "-c", "commit.gpgsign=false", *args],
            cwd=self.repo, check=True, capture_output=True, text=True,
        )
        return done.stdout.strip()

    def commit_everything(self) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "A state to compare plans against")
        return self.git("rev-parse", "HEAD")

    def plan_path(self, directory: str = "12-search") -> Path:
        return self.repo / "apps" / "demo-app" / "docs" / "epics" / directory / "PLAN.md"

    def write_plan(self, text: str | bytes, directory: str = "12-search", design: bool = True) -> Path:
        path = self.plan_path(directory)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
        if design:
            (path.parent / "DESIGN.md").write_text("# Design\n", encoding="utf-8")
        return path

    @staticmethod
    def plan_text(*numbers: int, epic: int = 12, risk: str = "low", title: str = "Search") -> str:
        steps = "".join(
            f"\n## S{number}: Step {number}\n- **Depends on:** none\n- **Risk:** {risk}\n- **Scope:** one file\n\n"
            "### Acceptance criteria\n- It works\n\n### Verification\n- `true`\n"
            for number in numbers
        )
        return f"# Plan: {title}\nEpic: #{epic}\n\n## Overview\nAdd search.\n{steps}"

    def plan_lines(self, result: subprocess.CompletedProcess) -> list[str]:
        return [line.strip() for line in result.stdout.splitlines() if "PLAN.md" in line]

    def test_a_valid_plan_beside_its_design_passes(self) -> None:
        self.assertEqual(self.new_app().returncode, 0)
        self.write_plan(self.plan_text(1, 2))
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_plan_with_a_problem_fails_at_its_line_and_the_output_holds_no_word_of_it(self) -> None:
        self.assertEqual(self.new_app().returncode, 0)
        path = self.write_plan(self.plan_text(1, risk="zebrafish", title="Quokka"))
        result = self.check()
        self.assertEqual(result.returncode, 1)
        relative = path.relative_to(self.repo)
        self.assertEqual(self.plan_lines(result), [f"{relative}:9: Risk must be low, medium or high"])
        for word in ("zebrafish", "Quokka", "Add search"):
            self.assertNotIn(word, result.stdout + result.stderr)

    def test_a_problem_of_the_whole_file_has_no_line_number(self) -> None:
        self.assertEqual(self.new_app().returncode, 0)
        path = self.write_plan(b"\xff\xfe not text")
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.plan_lines(result), [f"{path.relative_to(self.repo)}: the file is not valid UTF-8"])

    def test_a_plan_for_another_epic_than_its_directory_names_fails(self) -> None:
        self.assertEqual(self.new_app().returncode, 0)
        self.write_plan(self.plan_text(1, epic=13))
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn(":2: the Epic line must name the epic this plan belongs to", result.stdout)

    def test_a_plan_without_the_design_beside_it_fails(self) -> None:
        self.assertEqual(self.new_app().returncode, 0)
        path = self.write_plan(self.plan_text(1), design=False)
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(
            self.plan_lines(result),
            [f"{path.relative_to(self.repo)}: a plan needs the epic's DESIGN.md beside it"],
        )

    def test_a_directory_that_is_not_an_issue_number_and_a_slug_fails(self) -> None:
        self.assertEqual(self.new_app().returncode, 0)
        for directory in ("twelve-search", "012-search", "12-Search", "12"):
            with self.subTest(directory=directory):
                path = self.write_plan(self.plan_text(1), directory)
                result = self.check()
                self.assertEqual(result.returncode, 1)
                self.assertEqual(
                    self.plan_lines(result),
                    [f"{path.relative_to(self.repo)}: an epic's directory must be named <issue number>-<slug>"],
                )
                shutil.rmtree(path.parent)

    def test_a_plan_deeper_than_an_epics_directory_is_not_read_as_an_epics(self) -> None:
        self.assertEqual(self.new_app().returncode, 0)
        deeper = self.repo / "apps" / "demo-app" / "docs" / "epics" / "12-search" / "extra" / "PLAN.md"
        deeper.parent.mkdir(parents=True)
        deeper.write_text(self.plan_text(1), encoding="utf-8")
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("an epic's directory must be named <issue number>-<slug>", result.stdout)

    def test_the_plan_base_must_be_a_full_lower_case_commit_id(self) -> None:
        self.assertEqual(self.new_app().returncode, 0)
        self.commit_everything()
        for value in ("HEAD", "abc123", "A" * 40, "g" * 40, "a" * 41, ""):
            with self.subTest(value=value):
                result = self.check_with("--plan-base", value)
                self.assertEqual(result.returncode, 2)
                self.assertNotIn("Repository checks", result.stdout)

    def test_a_plan_base_is_checked_before_any_file_is(self) -> None:
        self.assertEqual(self.new_app().returncode, 0)
        (self.repo / "apps" / "demo-app" / "AGENTS.md").unlink()
        result = self.check_with("--plan-base", "HEAD")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")

    def test_a_plan_base_that_git_cannot_read_has_a_fixed_error(self) -> None:
        self.assertEqual(self.new_app().returncode, 0)
        self.commit_everything()
        result = self.check_with("--plan-base", "0" * 40)
        self.assertEqual(result.returncode, 1)
        self.assertIn("--plan-base names a commit git cannot read", result.stdout)

    def test_a_step_below_the_highest_of_the_base_that_it_lacks_is_refused_and_a_later_one_is_not(self) -> None:
        self.assertEqual(self.new_app().returncode, 0)
        path = self.write_plan(self.plan_text(1, 3))
        base = self.commit_everything()
        for numbers, status in (((1, 2, 3), 1), ((1, 3, 4), 0)):
            with self.subTest(numbers=numbers):
                path.write_text(self.plan_text(*numbers), encoding="utf-8")
                result = self.check_with("--plan-base", base)
                self.assertEqual(result.returncode, status, result.stdout + result.stderr)
                if status:
                    self.assertEqual(len(self.plan_lines(result)), 1)
                    self.assertIn("S2 is below the highest identifier of the base", result.stdout)

    def test_a_plan_unchanged_from_a_base_that_has_a_gap_passes(self) -> None:
        self.assertEqual(self.new_app().returncode, 0)
        self.write_plan(self.plan_text(1, 3))
        base = self.commit_everything()
        result = self.check_with("--plan-base", base)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_new_plan_with_a_gap_fails_with_a_base_and_passes_without_one(self) -> None:
        self.assertEqual(self.new_app().returncode, 0)
        base = self.commit_everything()
        self.write_plan(self.plan_text(1, 3))
        with_base = self.check_with("--plan-base", base)
        self.assertEqual(with_base.returncode, 1)
        self.assertIn("the identifier S3 leaves a gap", with_base.stdout)
        without = self.check()
        self.assertEqual(without.returncode, 0, without.stdout + without.stderr)

    def test_a_plan_whose_base_file_is_not_a_plan_is_read_as_having_no_known_steps(self) -> None:
        self.assertEqual(self.new_app().returncode, 0)
        path = self.write_plan(b"\xff not a plan")
        base = self.commit_everything()
        path.write_text(self.plan_text(1, 2), encoding="utf-8")
        result = self.check_with("--plan-base", base)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_the_plan_base_is_read_from_the_repository_whatever_the_working_directory(self) -> None:
        self.assertEqual(self.new_app().returncode, 0)
        self.write_plan(self.plan_text(1, 3))
        base = self.commit_everything()
        self.plan_path().write_text(self.plan_text(1, 2, 3), encoding="utf-8")
        result = self.check_with("--plan-base", base, cwd=self.repo / "apps" / "demo-app")
        self.assertEqual(result.returncode, 1)
        self.assertIn("S2 is below the highest identifier of the base", result.stdout)

    def test_this_repository_passes(self) -> None:
        result = _run(ROOT / "scripts" / "check_repo.py", ROOT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
