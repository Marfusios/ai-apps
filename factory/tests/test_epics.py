"""Tests for an epic's documents: the choice of its directory, reading `PLAN.md`, and when the documents may be read."""

import hashlib
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from factory import config as factory_config
from factory import compose, epics, plan
from factory.gitops import GitError, GitOutputTooLarge, MirrorReader
from factory.tests.gitrepo import Repo
from factory.snapshot import Bot, Comment, EpicDocuments, EpicState, Issue, PullRequest, Snapshot, StepLink, step_link

CONFIG = factory_config.load()
MAIN = "a" * 40
MERGE = "b" * 40
OTHER_MERGE = "c" * 40
ROOT = "apps/alpha/docs/epics"
VALID = """\
# Plan: Search

Epic: #12

## Overview

One step.

## S1: Store

- **Depends on:** none
- **Risk:** low
- **Scope:** apps/alpha

### Acceptance criteria

- It stores.

### Verification

- `make check`
"""


class FakeMirror:
    """A mirror from a table of directories and files, which records what it was asked and can fail on demand."""

    def __init__(self, *, ancestors: tuple[tuple[str, str], ...] = ((MERGE, MAIN),), commits: tuple[str, ...] = (MAIN, MERGE),
                 directories: dict[str, tuple[tuple[str, str], ...]] | None = None,
                 files: dict[str, bytes] | None = None, failing: tuple[str, ...] = ()) -> None:
        self.ancestors = ancestors
        self.commits = commits
        self.directories = {ROOT: (("tree", "12-search"),)} if directories is None else directories
        self.files = {f"{ROOT}/12-search/PLAN.md": VALID.encode()} if files is None else files
        self.failing = failing
        self.calls: list[tuple] = []

    def has_commit(self, sha):
        self.calls.append(("has_commit", sha))
        return sha in self.commits

    def is_ancestor(self, ancestor, descendant):
        self.calls.append(("is_ancestor", ancestor, descendant))
        return (ancestor, descendant) in self.ancestors

    def list_directory(self, commit, path):
        self.calls.append(("list_directory", commit, path))
        self.fail_for(path)
        return self.directories.get(path)

    def read_file(self, commit, path, limit):
        self.calls.append(("read_file", commit, path, limit))
        self.fail_for(path)
        data = self.files.get(path)
        if data is not None and len(data) > limit:
            raise GitOutputTooLarge("cat-file", limit)
        return data

    def fail_for(self, path):
        if any(part in path for part in self.failing):
            raise GitError("ls-tree", 128)


def pull(number: int, *, merged: bool = True, merge: str = MERGE) -> PullRequest:
    return PullRequest(number, not merged, merged, f"https://example.com/pull/{number}", merge_commit_sha=merge if merged else "")


def epic_issue(number: int = 12, *, app: str | None = "alpha", state: EpicState | None = None, open: bool = True,
               unreadable: bool = False, kind: str = "epic") -> Issue:
    body = f"### App\n\n{app}\n" if app else "no form"
    if state is None:
        state = EpicState(pull(1), pull(2))
    return Issue(number, "An epic", body, "Marfusios", open, ("factory:epic",), None, (), None,
                 unreadable=unreadable, kind=kind, epic=state)


def snapshot(*issues: Issue, main_sha: str = MAIN) -> Snapshot:
    return Snapshot(tuple(issues), False, ("alpha", "beta"), main_sha=main_sha)


class EpicDirectoryTest(unittest.TestCase):
    def test_the_one_directory_with_the_epics_number_is_chosen(self):
        self.assertEqual(epics.epic_directory(["11-other", "12-search", "120-more"], 12), "12-search")

    def test_none_or_several_give_none(self):
        self.assertIsNone(epics.epic_directory(["11-other"], 12))
        self.assertIsNone(epics.epic_directory([], 12))
        self.assertIsNone(epics.epic_directory(["12-search", "12-search-again"], 12))

    def test_a_name_the_pattern_does_not_match_in_full_is_not_the_epics(self):
        for name in ("012-x", "12", "12-", "12-Search", "12-search/", "12-search\n", "x12-search", "12_search"):
            with self.subTest(name=name):
                self.assertIsNone(epics.epic_directory([name], 12))
        self.assertIsNone(epics.epic_directory(["12-search"], 1))

    def test_a_name_of_the_longest_length_is_the_epics_and_a_longer_one_is_not(self):
        longest = "12-" + "a" * (plan.MAX_EPIC_DIRECTORY_CHARS - 3)
        self.assertEqual(plan.MAX_EPIC_DIRECTORY_CHARS, 100)
        self.assertEqual(len(longest), 100)
        self.assertEqual(epics.epic_directory([longest], 12), longest)
        self.assertIsNone(epics.epic_directory([longest + "a"], 12))
        self.assertEqual(epics.epic_directories([longest + "a", "12-ok"], 12), ["12-ok"])

    def test_document_paths_lie_under_the_repository_root(self):
        self.assertEqual(epics.document_paths("alpha", "12-search"), (
            "apps/alpha/docs/epics/12-search", "apps/alpha/docs/epics/12-search/DESIGN.md",
            "apps/alpha/docs/epics/12-search/PLAN.md"))


class EpicDirectoriesTest(unittest.TestCase):
    def test_every_name_with_the_epics_number_is_listed_in_the_order_given(self):
        self.assertEqual(epics.epic_directories(["12-b", "11-x", "12-a", "012-c", 12, "12-A"], 12), ["12-b", "12-a"])
        self.assertEqual(epics.epic_directories([], 12), [])


DESIGN = f"{ROOT}/12-search/DESIGN.md"
PLAN = f"{ROOT}/12-search/PLAN.md"


class OutsideScopeTest(unittest.TestCase):
    def outside(self, kind, changed, app="alpha", epic=12, plan_directory="12-search"):
        return epics.outside_scope(kind, app, epic, changed, plan_directory=plan_directory)

    def test_a_design_may_change_its_documents_the_apps_description_and_the_catalog(self):
        allowed = ["apps/README.md", "apps/alpha/AGENTS.md", "apps/alpha/README.md", "apps/alpha/factory.toml",
                   "apps/alpha/.env.example", DESIGN, f"{ROOT}/12-search/diagram.svg", "apps/alpha/docs/glossary.md",
                   "apps/alpha/docs/deep/er/note.md", "apps/alpha/docs/notes.txt", "apps/alpha/docs/a.png",
                   "apps/alpha/docs/a.jpg", "apps/alpha/docs/a.jpeg", "apps/alpha/docs/a.gif", "apps/alpha/docs/a.webp",
                   "apps/alpha/docs/a.svg", f"{ROOT}/12-search/img/shot.png"]
        self.assertEqual(epics.DESIGN_FILES, ("AGENTS.md", "README.md", "factory.toml", ".env.example"))
        self.assertEqual(self.outside("design", allowed), [])

    def test_a_design_may_change_nothing_else(self):
        refused = ["apps/alpha/src/x.ts", "apps/alpha/tests/x.ts", "apps/alpha/package.json", "apps/alpha/.gitignore",
                   "apps/alpha/docs", "apps/alpha/docs.md", "apps/alpha/sub/README.md", "apps/alpha/agents.md",
                   "apps/beta/README.md", "apps/beta/docs/x.md", "apps/README.md/x", "apps/Readme.md", "README.md",
                   "packages/p/x.py", "factory/x.py", ".github/workflows/x.yml", "apps/alpha/README.md/", "", "apps"]
        self.assertEqual(self.outside("design", refused), refused)
        self.assertEqual(self.outside("design", ["apps/alpha/src/x.ts", DESIGN, "README.md"]),
                         ["apps/alpha/src/x.ts", "README.md"])

    def test_a_design_may_change_only_its_own_epics_directory_under_epics(self):
        refused = [f"{ROOT}/13-other/DESIGN.md", f"{ROOT}/13-other/img/a.png", f"{ROOT}/012-search/DESIGN.md",
                   f"{ROOT}/12/DESIGN.md", f"{ROOT}/12-Search/DESIGN.md", f"{ROOT}/note.md", f"{ROOT}/12-search",
                   f"{ROOT}/12-" + "a" * 99 + "/DESIGN.md"]
        self.assertEqual(self.outside("design", refused), refused)
        self.assertEqual(self.outside("design", [DESIGN, f"{ROOT}/13-other/DESIGN.md"], epic=13),
                         [DESIGN])

    def test_a_design_may_add_only_documents_and_images_under_docs(self):
        refused = ["apps/alpha/docs/run.sh", "apps/alpha/docs/page.html", "apps/alpha/docs/data.json",
                   "apps/alpha/docs/NOTES.MD", "apps/alpha/docs/a.PNG", "apps/alpha/docs/noextension",
                   "apps/alpha/docs/a.md.exe", "apps/alpha/docs/x.mdx", f"{ROOT}/12-search/tool.py",
                   f"{ROOT}/12-search/notes"]
        self.assertEqual(self.outside("design", refused), refused)

    def test_a_design_may_not_use_a_name_that_starts_with_a_dot_under_docs(self):
        refused = ["apps/alpha/docs/.hidden.md", "apps/alpha/docs/.github/notes.md", "apps/alpha/docs/a/.b/c.md",
                   f"{ROOT}/12-search/.notes.md", f"{ROOT}/12-search/.cache/a.md", "apps/alpha/docs/.md"]
        self.assertEqual(self.outside("design", refused), refused)

    def test_a_design_may_not_change_any_plan(self):
        paths = [PLAN, f"{ROOT}/13-other/PLAN.md", f"{ROOT}/odd name/PLAN.md", f"{ROOT}/12-search/more/PLAN.md"]
        self.assertEqual(self.outside("design", paths), paths)
        self.assertEqual(self.outside("design", [f"{ROOT}/12-search/plan.md", f"{ROOT}/12-search/PLAN.md.txt",
                                                 "apps/alpha/docs/PLAN.md"]), [])

    def test_a_plan_may_change_the_plan_of_the_directory_it_is_given_and_nothing_else(self):
        self.assertEqual(self.outside("plan", [PLAN]), [])
        self.assertEqual(self.outside("plan", [PLAN, PLAN]), [])
        refused = [DESIGN, "apps/README.md", "apps/alpha/README.md", "apps/alpha/docs/x.md", f"{ROOT}/12-search/x/PLAN.md",
                   f"{ROOT}/13-other/PLAN.md", f"{ROOT}/012-search/PLAN.md", f"{ROOT}/12/PLAN.md",
                   f"{ROOT}/12-Search/PLAN.md", f"{ROOT}/12-search/plan.md", "apps/beta/docs/epics/12-search/PLAN.md",
                   "PLAN.md", ""]
        self.assertEqual(self.outside("plan", refused), refused)

    def test_a_plan_in_a_second_directory_is_outside_whichever_was_written_first(self):
        second = f"{ROOT}/12-search-again/PLAN.md"
        self.assertEqual(self.outside("plan", [second, PLAN]), [second])
        self.assertEqual(self.outside("plan", [PLAN, second, PLAN]), [second])
        self.assertEqual(self.outside("plan", [second, PLAN], plan_directory="12-search-again"), [PLAN])

    def test_a_plan_without_a_usable_directory_may_change_nothing(self):
        for directory in (None, "", "13-other", "012-search", "12-Search", "../x", 12, "12-" + "a" * 99):
            with self.subTest(directory=directory):
                self.assertEqual(self.outside("plan", [PLAN], plan_directory=directory), [PLAN])
        self.assertEqual(epics.outside_scope("plan", "alpha", 12, [PLAN]), [PLAN])

    def test_the_paths_come_back_in_the_order_given_and_repeated(self):
        self.assertEqual(self.outside("design", ["b/x", "apps/README.md", "a/x", "b/x"]), ["b/x", "a/x", "b/x"])

    def test_other_kinds_are_not_limited(self):
        for kind in ("fix", "step", "revise", "", "unknown"):
            with self.subTest(kind=kind):
                self.assertEqual(self.outside(kind, ["README.md", "x/../y"]), [])

    def test_a_path_that_climbs_or_holds_odd_characters_is_outside(self):
        paths = ["apps/alpha/docs/../src/x.ts", "apps/alpha/docs/./x.md", "apps/alpha/docs//x.md",
                 "apps/alpha/docs/x\\..\\..\\x.md", "apps/alpha/docs/a\nb.md", "apps/alpha/docs/a\x00.md",
                 "apps/alpha/docs/a​b.md", "/apps/alpha/docs/x.md", "apps/alpha/docs/x.md\n",
                 "apps/alpha/docs/a�b.md"]
        self.assertEqual(self.outside("design", paths), paths)
        self.assertEqual(self.outside("plan", [f"{ROOT}/12-search/PLAN.md\n", f"{ROOT}/../epics/12-search/PLAN.md"]),
                         [f"{ROOT}/12-search/PLAN.md\n", f"{ROOT}/../epics/12-search/PLAN.md"])

    def test_an_app_or_epic_that_cannot_form_a_path_puts_everything_outside(self):
        paths = ["apps/README.md", DESIGN, PLAN]
        for app in ("", "..", "a/b", "Alpha", "alpha/", "a" * 65, "alpha\n", None, 5):
            for kind in ("design", "plan"):
                with self.subTest(app=app, kind=kind):
                    self.assertEqual(epics.outside_scope(kind, app, 12, paths, plan_directory="12-search"), paths)
        for epic in (0, -3, True, None, "12", 1.5):
            for kind in ("design", "plan"):
                with self.subTest(epic=epic, kind=kind):
                    self.assertEqual(epics.outside_scope(kind, "alpha", epic, paths, plan_directory="12-search"), paths)

    def test_a_path_that_is_no_string_is_outside_and_nothing_raises(self):
        self.assertEqual(self.outside("design", [None, 5, b"apps/README.md", "apps/README.md"]),
                         [None, 5, b"apps/README.md"])
        self.assertEqual(self.outside(None, ["x"]), [])
        self.assertEqual(self.outside("plan", [None, PLAN]), [None])


class NewAppScaffoldTest(unittest.TestCase):
    """What `scripts/new_app.py` copies into a new app is what a design may change: a file added to the template
    without a change to the design scope would make every new app's design refused by the bundle check."""

    TEMPLATE = Path(__file__).resolve().parents[2] / "templates" / "app"
    APP = "scaffold-app"  # the script copies the files under their own names, filling only their text

    def scaffold_paths(self) -> list[str]:
        found = sorted(path.relative_to(self.TEMPLATE).as_posix() for path in self.TEMPLATE.rglob("*") if path.is_file())
        self.assertTrue(found, "the template holds no file")
        return found

    def test_a_design_may_change_every_file_of_a_new_apps_scaffold_and_the_catalog(self):
        paths = [f"apps/{self.APP}/{relative}" for relative in self.scaffold_paths()]
        self.assertEqual(epics.outside_scope("design", self.APP, 12, [*paths, "apps/README.md"]), [])

    def test_each_scaffold_file_passes_the_name_rules_of_the_design_scope(self):
        for relative in self.scaffold_paths():
            with self.subTest(relative):
                parts = relative.split("/")
                if len(parts) == 1:
                    self.assertIn(parts[0], epics.DESIGN_FILES)
                else:
                    self.assertEqual(parts[0], "docs")
                    self.assertFalse(any(name.startswith(".") for name in parts[1:]))
                    self.assertTrue(parts[-1].endswith(epics.DOCUMENT_SUFFIXES))


class DocumentsTest(unittest.TestCase):
    def read(self, mirror: FakeMirror, app: str = "alpha", epic: int = 12, commit: str = MAIN) -> EpicDocuments:
        return epics.documents(mirror, commit=commit, app=app, epic=epic)

    def test_the_documents_of_an_epic_at_a_commit(self):
        found = self.read(FakeMirror())
        self.assertEqual(found.commit, MAIN)
        self.assertEqual(found.directory, f"{ROOT}/12-search")
        self.assertEqual(found.digest, hashlib.sha256(VALID.encode()).hexdigest())
        self.assertEqual(found.plan, plan.parse_bytes(VALID.encode(), epic=12))
        self.assertTrue(found.plan.ok)

    def test_the_plan_is_read_with_the_limit_of_a_plan(self):
        mirror = FakeMirror()
        self.read(mirror)
        self.assertIn(("read_file", MAIN, f"{ROOT}/12-search/PLAN.md", plan.MAX_PLAN_BYTES), mirror.calls)
        self.assertIn(("list_directory", MAIN, ROOT), mirror.calls)

    def test_no_directory_or_several_give_an_empty_directory(self):
        cases = {
            "none": {ROOT: (("tree", "11-other"),)},
            "several": {ROOT: (("tree", "12-search"), ("tree", "12-search-again"))},
            "no epics directory": {},
            "a file of that name": {ROOT: (("blob", "12-search"),)},
            "leading zero": {ROOT: (("tree", "012-x"),)},
        }
        for label, directories in cases.items():
            with self.subTest(label):
                found = self.read(FakeMirror(directories=directories))
                self.assertEqual(found, EpicDocuments(MAIN, "", None, ""))

    def test_a_file_that_is_another_kind_of_entry_beside_the_directory_is_ignored(self):
        mirror = FakeMirror(directories={ROOT: (("blob", "README.md"), ("tree", "12-search"), ("commit", "13-sub"))})
        self.assertEqual(self.read(mirror).directory, f"{ROOT}/12-search")

    def test_no_plan_file_gives_no_plan(self):
        found = self.read(FakeMirror(files={}))
        self.assertEqual(found, EpicDocuments(MAIN, f"{ROOT}/12-search", None, ""))

    def test_a_file_over_the_limit_gives_the_one_problem_the_parser_gives(self):
        big = b"x" * (plan.MAX_PLAN_BYTES + 1)
        found = self.read(FakeMirror(files={f"{ROOT}/12-search/PLAN.md": big}))
        self.assertEqual(found.directory, f"{ROOT}/12-search")
        self.assertEqual(found.plan, plan.parse_bytes(big, epic=12))
        self.assertFalse(found.plan.ok)
        self.assertEqual(len(found.plan.problems), 1)
        self.assertEqual(found.plan.steps, ())

    def test_a_file_of_exactly_the_limit_is_parsed(self):
        data = b"x" * plan.MAX_PLAN_BYTES
        found = self.read(FakeMirror(files={f"{ROOT}/12-search/PLAN.md": data}))
        self.assertEqual(found.plan, plan.parse_bytes(data, epic=12))
        self.assertEqual(found.digest, hashlib.sha256(data).hexdigest())

    def test_an_invalid_plan_gives_its_problems_and_the_digest_of_its_bytes(self):
        data = VALID.replace("Epic: #12", "Epic: #13").encode()
        found = self.read(FakeMirror(files={f"{ROOT}/12-search/PLAN.md": data}))
        self.assertFalse(found.plan.ok)
        self.assertEqual(found.plan, plan.parse_bytes(data, epic=12))
        self.assertEqual(found.digest, hashlib.sha256(data).hexdigest())

    def test_an_app_or_commit_or_epic_that_cannot_name_a_path_is_not_asked_about(self):
        cases = [("../x", MAIN, 12), ("Alpha", MAIN, 12), ("a/b", MAIN, 12), ("-a", MAIN, 12), ("", MAIN, 12),
                 ("a" * 65, MAIN, 12), ("alpha", "", 12), ("alpha", "HEAD", 12), ("alpha", MAIN.upper(), 12),
                 ("alpha", MAIN, True), ("alpha", MAIN, "12"), (None, MAIN, 12), ("alpha", None, 12)]
        for app, commit, epic in cases:
            with self.subTest(app=app, commit=commit, epic=epic):
                mirror = FakeMirror()
                found = epics.documents(mirror, commit=commit, app=app, epic=epic)
                self.assertEqual(found, EpicDocuments(commit, "", None, ""))
                self.assertEqual(mirror.calls, [])

    def test_a_listing_over_the_cap_reads_as_no_directory(self):
        class Huge(FakeMirror):
            def list_directory(self, commit, path):
                raise GitOutputTooLarge("ls-tree", 1_000_000)

        self.assertEqual(self.read(Huge()), EpicDocuments(MAIN, "", None, ""))

    def test_a_directory_name_over_the_limit_is_not_the_epics_and_the_mirror_is_not_asked_to_read_it(self):
        name = "12-" + "a" * (plan.MAX_EPIC_DIRECTORY_CHARS - 2)
        self.assertEqual(len(name), plan.MAX_EPIC_DIRECTORY_CHARS + 1)
        mirror = FakeMirror(directories={ROOT: (("tree", name),)})
        self.assertEqual(self.read(mirror), EpicDocuments(MAIN, "", None, ""))
        self.assertFalse(any(call[0] == "read_file" for call in mirror.calls))

    def test_a_failure_of_the_mirror_reaches_the_caller(self):
        with self.assertRaises(GitError):
            self.read(FakeMirror(failing=("epics",)))


class NeedsDocumentsTest(unittest.TestCase):
    def test_an_open_readable_epic_with_both_pull_requests_merged_needs_them(self):
        self.assertTrue(epics.needs_documents(epic_issue()))

    def test_other_epics_do_not(self):
        cases = {
            "closed": epic_issue(open=False),
            "unreadable": epic_issue(unreadable=True),
            "no state": replace(epic_issue(), epic=None),
            "not an epic": epic_issue(kind="fix"),
            "design phase": epic_issue(state=EpicState(pull(1, merged=False), None)),
            "no design": epic_issue(state=EpicState(None, pull(2))),
            "plan phase": epic_issue(state=EpicState(pull(1), pull(2, merged=False))),
            "no plan": epic_issue(state=EpicState(pull(1), None)),
        }
        for label, issue in cases.items():
            with self.subTest(label):
                self.assertFalse(epics.needs_documents(issue))


class VisibleTest(unittest.TestCase):
    def test_a_merge_in_the_history_of_a_main_the_mirror_holds_is_visible(self):
        self.assertTrue(epics.visible(FakeMirror(), epic_issue(), MAIN))

    def test_a_merge_that_is_not_an_ancestor_of_main_is_not(self):
        issue = epic_issue(state=EpicState(pull(1), pull(2, merge=OTHER_MERGE)))
        self.assertFalse(epics.visible(FakeMirror(commits=(MAIN, MERGE, OTHER_MERGE)), issue, MAIN))

    def test_a_main_the_mirror_lacks_is_not_visible(self):
        self.assertFalse(epics.visible(FakeMirror(commits=(MERGE,)), epic_issue(), MAIN))

    def test_a_main_that_is_no_full_commit_id_is_not_visible_and_the_mirror_is_not_asked(self):
        for main_sha in ("", "main", MAIN[:12], MAIN.upper(), MAIN + "0", None):
            with self.subTest(main_sha=main_sha):
                mirror = FakeMirror()
                self.assertFalse(epics.visible(mirror, epic_issue(), main_sha))
                self.assertEqual(mirror.calls, [])

    def test_a_plan_pull_request_without_a_full_merge_commit_is_not_visible_and_the_mirror_is_not_asked(self):
        for merge in ("", "abc", MERGE.upper(), MERGE + "0"):
            with self.subTest(merge=merge):
                mirror = FakeMirror()
                issue = epic_issue(state=EpicState(pull(1), pull(2, merge=merge)))
                self.assertFalse(epics.visible(mirror, issue, MAIN))
                self.assertEqual(mirror.calls, [])

    def test_an_epic_without_a_plan_pull_request_is_not_visible(self):
        mirror = FakeMirror()
        self.assertFalse(epics.visible(mirror, epic_issue(state=EpicState(pull(1), None)), MAIN))
        self.assertEqual(mirror.calls, [])


class WithDocumentsTest(unittest.TestCase):
    def documents_of(self, result: Snapshot, number: int) -> EpicDocuments | None:
        return next(issue for issue in result.issues if issue.number == number).epic.documents

    def test_an_epic_in_the_steps_phase_gets_its_documents_at_the_head_of_main(self):
        result, failed = epics.with_documents(snapshot(epic_issue()), FakeMirror(), CONFIG)
        self.assertEqual(failed, ())
        found = self.documents_of(result, 12)
        self.assertEqual(found.commit, MAIN)
        self.assertEqual(found.directory, f"{ROOT}/12-search")
        self.assertTrue(found.plan.ok)

    def test_other_epics_keep_none_and_the_snapshot_is_otherwise_unchanged(self):
        issues = (epic_issue(1, state=EpicState(pull(1, merged=False), None)), epic_issue(2, app=None),
                  epic_issue(3, app="gamma"), epic_issue(4, open=False), epic_issue(5, unreadable=True),
                  epic_issue(6, state=EpicState(pull(1), pull(2, merged=False))), epic_issue(7, kind="fix"))
        original = snapshot(*issues)
        mirror = FakeMirror()
        result, failed = epics.with_documents(original, mirror, CONFIG)
        self.assertEqual(result, original)
        self.assertEqual(failed, ())
        self.assertEqual(mirror.calls, [])

    def test_a_main_that_could_not_be_read_gives_no_documents_and_asks_nothing(self):
        mirror = FakeMirror()
        original = snapshot(epic_issue(), main_sha="")
        self.assertEqual(epics.with_documents(original, mirror, CONFIG), (original, ()))
        self.assertEqual(mirror.calls, [])

    def test_a_merge_that_is_not_visible_leaves_the_documents_none(self):
        original = snapshot(epic_issue())
        mirror = FakeMirror(ancestors=())
        self.assertEqual(epics.with_documents(original, mirror, CONFIG), (original, ()))
        self.assertFalse(any(call[0] in ("list_directory", "read_file") for call in mirror.calls))

    def test_a_failing_read_leaves_that_epic_none_and_the_others_are_still_read(self):
        mirror = FakeMirror(
            directories={ROOT: (("tree", "12-search"), ("tree", "14-more")),
                         "apps/beta/docs/epics": (("tree", "13-other"),)},
            files={f"{ROOT}/12-search/PLAN.md": VALID.encode(),
                   f"{ROOT}/14-more/PLAN.md": VALID.replace("#12", "#14").encode()},
            failing=("beta",),
        )
        third = replace(epic_issue(13), body="### App\n\nbeta\n")
        result, failed = epics.with_documents(snapshot(epic_issue(12), third, epic_issue(14)), mirror, CONFIG)
        self.assertEqual(failed, (13,))
        self.assertIsNone(self.documents_of(result, 13))
        self.assertTrue(self.documents_of(result, 12).plan.ok)
        self.assertTrue(self.documents_of(result, 14).plan.ok)

    def test_a_failure_in_the_visibility_check_leaves_the_epic_none_and_raises_nothing(self):
        class Broken(FakeMirror):
            def has_commit(self, sha):
                raise GitError("rev-parse", 128)

        original = snapshot(epic_issue())
        self.assertEqual(epics.with_documents(original, Broken(), CONFIG), (original, (12,)))

    def test_the_failed_epics_are_named_in_ascending_order_whatever_the_order_of_the_snapshot(self):
        mirror = FakeMirror(failing=("epics",))
        _, failed = epics.with_documents(snapshot(epic_issue(30), epic_issue(4), epic_issue(12)), mirror, CONFIG)
        self.assertEqual(failed, (4, 12, 30))

    def test_a_listing_over_the_cap_is_content_and_not_a_failure(self):
        class Huge(FakeMirror):
            def list_directory(self, commit, path):
                raise GitOutputTooLarge("ls-tree", 1_000_000)

        result, failed = epics.with_documents(snapshot(epic_issue()), Huge(), CONFIG)
        self.assertEqual(failed, ())
        self.assertEqual(self.documents_of(result, 12), EpicDocuments(MAIN, "", None, ""))

    def test_a_plan_over_the_cap_is_the_parsers_problem_and_not_a_failure(self):
        big = b"x" * (plan.MAX_PLAN_BYTES + 1)
        mirror = FakeMirror(files={f"{ROOT}/12-search/PLAN.md": big})
        result, failed = epics.with_documents(snapshot(epic_issue()), mirror, CONFIG)
        self.assertEqual(failed, ())
        self.assertEqual(self.documents_of(result, 12).plan, plan.parse_bytes(big, epic=12))

    def test_an_empty_merge_commit_and_a_main_the_mirror_lacks_are_not_visible_and_not_failures(self):
        cases = {
            "empty merge commit": (snapshot(epic_issue(state=EpicState(pull(1), pull(2, merge="")))), FakeMirror()),
            "main the mirror lacks": (snapshot(epic_issue()), FakeMirror(commits=(MERGE,))),
        }
        for label, (original, mirror) in cases.items():
            with self.subTest(label):
                self.assertEqual(epics.with_documents(original, mirror, CONFIG), (original, ()))
                self.assertFalse(any(call[0] in ("list_directory", "read_file") for call in mirror.calls))


class RealMirrorTest(unittest.TestCase):
    """The documents read through the real reader from a real repository."""

    def test_a_plan_and_a_link_named_plan_md_in_a_real_mirror(self):
        with tempfile.TemporaryDirectory() as tmp:
            upstream = Repo(Path(tmp) / "upstream")
            sha = upstream.commit(
                {f"{ROOT}/12-search/PLAN.md": VALID, f"{ROOT}/13-link/PLAN.md": upstream.blob("../12-search/PLAN.md")},
                mode={f"{ROOT}/13-link/PLAN.md": "120000"})
            mirror = MirrorReader(upstream.bare_clone(Path(tmp) / "mirror.git"))
            self.assertTrue(epics.documents(mirror, commit=sha, app="alpha", epic=12).plan.ok)
            linked = epics.documents(mirror, commit=sha, app="alpha", epic=13)
            self.assertEqual(linked, EpicDocuments(sha, f"{ROOT}/13-link", None, ""))


DESIGN_MERGED_AT = "2026-01-01T10:30:00Z"
PLAN_MERGED_AT = "2026-01-01T12:30:00Z"


def merged_pull(number: int, merged_at: str) -> PullRequest:
    return replace(pull(number), merged_at=merged_at)


def comment_at(id: int, created_at: str) -> Comment:
    return Comment(id, "Marfusios", 1, created_at, f"comment {id}")


def stream_epic(state: EpicState | None, *comments: Comment) -> Issue:
    return replace(epic_issue(state=state), comments=comments)


class PhaseTest(unittest.TestCase):
    def test_an_epic_is_in_the_design_phase_until_its_design_pull_request_is_merged(self):
        self.assertEqual(epics.PHASES, ("design", "plan", "steps"))
        for design in (None, pull(1, merged=False)):
            with self.subTest(design=design):
                self.assertEqual(epics.phase(EpicState(design, None)), "design")

    def test_then_in_the_plan_phase_until_its_plan_pull_request_is_merged(self):
        for plan_pull in (None, pull(2, merged=False)):
            with self.subTest(plan_pull=plan_pull):
                self.assertEqual(epics.phase(EpicState(pull(1), plan_pull)), "plan")

    def test_then_in_the_steps_phase(self):
        self.assertEqual(epics.phase(EpicState(pull(1), pull(2))), "steps")

    def test_a_merged_plan_pull_request_does_not_skip_the_design_phase(self):
        self.assertEqual(epics.phase(EpicState(pull(1, merged=False), pull(2))), "design")
        self.assertEqual(epics.phase(EpicState(None, pull(2))), "design")


class PhaseViewTest(unittest.TestCase):
    BEFORE = comment_at(1, "2026-01-01T10:00:00Z")
    SAME_SECOND = comment_at(2, DESIGN_MERGED_AT)
    AFTER = comment_at(3, "2026-01-01T10:30:01Z")
    LATER = comment_at(4, "2026-01-01T13:00:00Z")
    ALL = (BEFORE, SAME_SECOND, AFTER, LATER)

    def view(self, state: EpicState | None, *comments: Comment) -> Issue | None:
        return epics.phase_view(stream_epic(state, *comments))

    def test_the_design_phase_sees_the_whole_stream(self):
        original = stream_epic(EpicState(pull(1, merged=False), None), *self.ALL)
        self.assertEqual(epics.phase_view(original), original)

    def test_the_plan_phase_sees_the_comments_strictly_after_the_design_merge(self):
        state = EpicState(merged_pull(1, DESIGN_MERGED_AT), pull(2, merged=False))
        self.assertEqual(self.view(state, *self.ALL).comments, (self.AFTER, self.LATER))

    def test_the_view_keeps_everything_but_the_comments(self):
        state = EpicState(merged_pull(1, DESIGN_MERGED_AT), pull(2, merged=False))
        original = stream_epic(state, *self.ALL)
        self.assertEqual(epics.phase_view(original), replace(original, comments=(self.AFTER, self.LATER)))

    def test_a_comment_whose_time_does_not_parse_is_not_in_a_later_phases_view(self):
        state = EpicState(merged_pull(1, DESIGN_MERGED_AT), None)
        odd = [comment_at(9, text) for text in ("", "yesterday", "2026-01-01 11:00:00", "2026-01-01T11:00:00+00:00")]
        self.assertEqual(self.view(state, *odd, self.AFTER).comments, (self.AFTER,))

    def test_a_cut_time_that_does_not_parse_gives_no_view(self):
        for merged_at in ("", "2026-01-01 10:30:00", "2026-01-01T10:30:00+00:00", "2026-13-01T10:30:00Z", "x"):
            with self.subTest(merged_at=merged_at):
                self.assertIsNone(self.view(EpicState(merged_pull(1, merged_at), None), *self.ALL))

    def test_the_steps_phase_sees_the_comments_after_the_plan_merge(self):
        state = EpicState(merged_pull(1, DESIGN_MERGED_AT), merged_pull(2, PLAN_MERGED_AT))
        after_plan = comment_at(6, "2026-01-01T12:30:01Z")
        view = self.view(state, self.BEFORE, self.AFTER, comment_at(5, PLAN_MERGED_AT), after_plan)
        self.assertEqual(view.comments, (after_plan,))
        odd_plan = EpicState(merged_pull(1, DESIGN_MERGED_AT), merged_pull(2, ""))
        self.assertIsNone(self.view(odd_plan, *self.ALL))

    def test_an_issue_without_epic_state_has_no_view(self):
        self.assertIsNone(epics.phase_view(stream_epic(None, self.BEFORE)))


# The steps of an epic: their issues, their standing, the order and the split's writes -------------------------------

REPOSITORY = "owner/name"
BOT = Bot("factory[bot]", 4242)
DIRECTORY = f"{ROOT}/12-search"
PLAN_PATH = f"{DIRECTORY}/PLAN.md"
FORM = "### App\n\nalpha\n"
STEP_LABEL = "factory:step"


def plan_of(*steps: tuple[str, str], criterion: str = "It works.", title: str = "Title") -> plan.Plan:
    """A plan parsed from real plan text: each step is (identifier, `Depends on` value)."""
    lines = ["# Plan: Search", "", "Epic: #12", "", "## Overview", "", "The overview.", ""]
    for step_id, depends in steps:
        lines += [
            f"## {step_id}: {title} {step_id}", "", f"- **Depends on:** {depends}", "- **Risk:** low",
            "- **Scope:** apps/alpha", "", "### Acceptance criteria", "", f"- {criterion}", "", "### Verification", "",
            "- `make check`", "",
        ]
    parsed = plan.parse("\n".join(lines), epic=12)
    if not parsed.ok:
        raise AssertionError("the fixture plan must be valid")
    return parsed


def documents_of(parsed: plan.Plan | None, *, directory: str = DIRECTORY) -> EpicDocuments:
    return EpicDocuments(MAIN, directory, parsed, "d" * 64)


PLAN3 = plan_of(("S1", "none"), ("S2", "none"), ("S3", "S1"))


def step_issue(
    number: int, step: plan.Step, *, open: bool = True, labels: tuple[str, ...] = (STEP_LABEL,),
    pull_request: PullRequest | None = None, unreadable: bool = False, title: str | None = None,
    body: str | None = None, epic: int = 12, link: StepLink | None = None,
) -> Issue:
    """A step issue as the snapshot shows it: written by the bot, with the text the split writes for `step`."""
    path = f"{ROOT}/{epic}-search/PLAN.md"
    text = body if body is not None else compose.step_body(step, epic=epic, repository=REPOSITORY, plan_path=path)
    shown = title if title is not None else compose.step_title(step)
    return Issue(number, shown, text, BOT.login, open, labels, None, (), pull_request, unreadable=unreadable,
                 kind="step", author_id=BOT.user_id, step=link or step_link(text, BOT.user_id, BOT))


def issues_of(parsed: plan.Plan, *ids: str, first: int = 21, **options) -> list[Issue]:
    """One step issue for each identifier, numbered from `first`."""
    return [step_issue(first + index, parsed.step(step_id), **options) for index, step_id in enumerate(ids)]


def checklist_of_issues(parsed: plan.Plan, issues: list[Issue]) -> str:
    entries = [compose.ChecklistEntry(i.step.step_id, parsed.step(i.step.step_id).title, i.number, not i.open)
               for i in issues]
    return compose.checklist(entries)


def epic_over(*issues: Issue, body: str = FORM) -> Issue:
    state = EpicState(pull(1), pull(2), tuple(i.number for i in issues))
    return replace(epic_issue(state=state), body=body)


class StepsOf:
    """The inputs of `planned_writes` as `decide` builds them, from the issues a test lists."""

    def __init__(self, parsed: plan.Plan, issues: list[Issue], *, body: str = FORM, started: tuple[int, ...] = (),
                 repository: str = REPOSITORY, documents: EpicDocuments | None = None) -> None:
        self.parsed = parsed
        self.epic = epic_over(*issues, body=body)
        self.by_id, self.duplicates = epics.step_issues(self.epic, {i.number: i for i in issues})
        every = [*self.by_id.values(), *self.duplicates]
        self.standings = {i.number: epics.standing(i, i.number in started) for i in every if not i.unreadable}
        self.documents = documents or documents_of(parsed)
        self.repository = repository

    def writes(self) -> tuple[epics.Write, ...]:
        return epics.planned_writes(self.epic, self.documents, self.by_id, self.duplicates, self.standings,
                                    self.repository)


class StepIssuesTest(unittest.TestCase):
    def of(self, *issues: Issue, epic: Issue | None = None):
        return epics.step_issues(epic or epic_over(*issues), {i.number: i for i in issues})

    def test_each_identifier_has_its_issue_and_the_higher_numbers_are_duplicates(self):
        first, second = issues_of(PLAN3, "S1", "S2")
        again = step_issue(30, PLAN3.step("S1"))
        by_id, duplicates = self.of(again, second, first)
        self.assertEqual(by_id, {"S1": first, "S2": second})
        self.assertEqual(duplicates, (again,))

    def test_duplicates_are_listed_by_number(self):
        issues = [step_issue(n, PLAN3.step("S1")) for n in (40, 22, 31)]
        by_id, duplicates = self.of(*issues)
        self.assertEqual(by_id["S1"].number, 22)
        self.assertEqual([i.number for i in duplicates], [31, 40])

    def test_a_closed_and_an_unreadable_issue_are_step_issues_too(self):
        closed = step_issue(21, PLAN3.step("S1"), open=False)
        unreadable = step_issue(22, PLAN3.step("S2"), unreadable=True)
        by_id, duplicates = self.of(closed, unreadable)
        self.assertEqual(by_id, {"S1": closed, "S2": unreadable})
        self.assertEqual(duplicates, ())

    def test_what_is_not_the_epics_step_issue_is_left_out(self):
        mine = step_issue(21, PLAN3.step("S1"))
        other_epic = step_issue(22, PLAN3.step("S2"), epic=99)
        no_link = replace(step_issue(23, PLAN3.step("S3")), step=None)
        not_a_step = replace(step_issue(24, PLAN3.step("S3")), kind="fix")
        unlisted = step_issue(25, PLAN3.step("S3"))
        epic = epic_over(mine, other_epic, no_link, not_a_step)
        everything = {i.number: i for i in (mine, other_epic, no_link, not_a_step, unlisted)}
        self.assertEqual(epics.step_issues(epic, everything), ({"S1": mine}, ()))

    def test_a_number_the_snapshot_does_not_hold_is_skipped(self):
        mine = step_issue(21, PLAN3.step("S1"))
        epic = replace(epic_over(mine), epic=EpicState(pull(1), pull(2), (21, 77)))
        self.assertEqual(epics.step_issues(epic, {21: mine}), ({"S1": mine}, ()))

    def test_an_epic_that_was_not_read_has_no_step_issues(self):
        mine = step_issue(21, PLAN3.step("S1"))
        self.assertEqual(epics.step_issues(replace(epic_over(mine), epic=None), {21: mine}), ({}, ()))


class StandingTest(unittest.TestCase):
    STEP = PLAN3.step("S1")

    def test_the_five_standings(self):
        self.assertEqual(epics.STANDINGS, ("not_started", "in_progress", "taken_over", "finished", "dropped"))
        open_step = step_issue(21, self.STEP)
        self.assertEqual(epics.standing(open_step, False), "not_started")
        self.assertEqual(epics.standing(open_step, True), "in_progress")
        self.assertEqual(epics.standing(step_issue(21, self.STEP, labels=()), False), "taken_over")
        self.assertEqual(epics.standing(step_issue(21, self.STEP, labels=()), True), "taken_over")
        merged = step_issue(21, self.STEP, open=False, pull_request=pull(5))
        self.assertEqual(epics.standing(merged, True), "finished")

    def test_a_closed_step_without_a_merged_pull_request_is_dropped_whoever_closed_it(self):
        self.assertEqual(epics.standing(step_issue(21, self.STEP, open=False), False), "dropped")
        unmerged = step_issue(21, self.STEP, open=False, pull_request=pull(5, merged=False))
        self.assertEqual(epics.standing(unmerged, True), "dropped")
        completed = replace(step_issue(21, self.STEP, open=False), state_reason="completed")
        self.assertEqual(epics.standing(completed, False), "dropped")


class OrderTest(unittest.TestCase):
    PLAN = plan_of(("S1", "none"), ("S2", "S1"), ("S3", "none"))

    def build(self, **states: dict):
        """Step issues for the plan's steps; `states` maps an identifier to the options of its issue."""
        issues = {sid: step_issue(21 + n, self.PLAN.step(sid), **states.get(sid, {}))
                  for n, sid in enumerate(("S1", "S2", "S3")) if sid not in states or states[sid] is not None}
        standings = {i.number: epics.standing(i, False) for i in issues.values() if not i.unreadable}
        return issues, standings

    def test_the_next_step_is_the_first_whose_issue_is_open(self):
        issues, _ = self.build()
        self.assertEqual(epics.next_step(self.PLAN, issues).id, "S1")
        issues, _ = self.build(S1={"open": False}, S2={"open": False})
        self.assertEqual(epics.next_step(self.PLAN, issues).id, "S3")

    def test_a_step_without_an_issue_is_passed_over_and_none_open_gives_none(self):
        issues, _ = self.build(S1=None)
        self.assertEqual(epics.next_step(self.PLAN, issues).id, "S2")
        closed = {"S1": {"open": False}, "S2": {"open": False}, "S3": {"open": False}}
        self.assertIsNone(epics.next_step(self.PLAN, self.build(**closed)[0]))
        self.assertIsNone(epics.next_step(self.PLAN, {}))

    def test_a_taken_over_step_is_open_and_next(self):
        issues, _ = self.build(S1={"labels": ()})
        self.assertEqual(epics.next_step(self.PLAN, issues).id, "S1")

    def may(self, step_id: str, **states) -> bool:
        issues, standings = self.build(**states)
        return epics.may_start(self.PLAN.step(step_id), self.PLAN, issues, standings)

    def test_the_first_step_may_start_and_a_later_one_waits_for_every_step_before_it(self):
        self.assertTrue(self.may("S1"))
        self.assertFalse(self.may("S3"))
        self.assertTrue(self.may("S3", S1={"open": False}, S2={"open": False}))
        self.assertFalse(self.may("S3", S1={"open": False}))

    def test_a_dropped_step_counts_as_closed_for_the_order_but_not_for_a_dependency(self):
        dropped = {"open": False}
        self.assertTrue(self.may("S3", S1=dropped, S2=dropped))
        self.assertFalse(self.may("S2", S1=dropped))
        self.assertTrue(self.may("S2", S1={"open": False, "pull_request": pull(5)}))

    def test_a_step_before_it_without_an_issue_or_not_read_holds_it_back(self):
        self.assertFalse(self.may("S2", S1=None))
        self.assertFalse(self.may("S2", S1={"open": False, "unreadable": True}))

    def test_a_dependency_must_be_finished_not_only_closed(self):
        plan_dep = plan_of(("S1", "none"), ("S2", "none"), ("S3", "S1, S2"))
        issues = {
            "S1": step_issue(21, plan_dep.step("S1"), open=False, pull_request=pull(5)),
            "S2": step_issue(22, plan_dep.step("S2"), open=False),
            "S3": step_issue(23, plan_dep.step("S3")),
        }
        standings = {i.number: epics.standing(i, False) for i in issues.values()}
        self.assertFalse(epics.may_start(plan_dep.step("S3"), plan_dep, issues, standings))
        issues["S2"] = step_issue(22, plan_dep.step("S2"), open=False, pull_request=pull(6))
        standings = {i.number: epics.standing(i, False) for i in issues.values()}
        self.assertTrue(epics.may_start(plan_dep.step("S3"), plan_dep, issues, standings))

    def test_blocked_means_a_dependency_is_dropped(self):
        dropped = {"S1": {"open": False}}
        issues, standings = self.build(**dropped)
        self.assertTrue(epics.blocked(self.PLAN.step("S2"), issues, standings))
        self.assertFalse(epics.blocked(self.PLAN.step("S1"), issues, standings))
        self.assertFalse(epics.blocked(self.PLAN.step("S3"), issues, standings))

    def test_an_open_finished_or_missing_dependency_does_not_block(self):
        for state in ({}, {"open": False, "pull_request": pull(5)}, None):
            with self.subTest(state=state):
                issues, standings = self.build(S1=state)
                self.assertFalse(epics.blocked(self.PLAN.step("S2"), issues, standings))


class PlannedWritesTest(unittest.TestCase):
    def create(self, parsed: plan.Plan, step_id: str) -> epics.Write:
        step = parsed.step(step_id)
        body = compose.step_body(step, epic=12, repository=REPOSITORY, plan_path=PLAN_PATH)
        return epics.Write("create", step_id, 0, compose.step_title(step), body)

    def test_the_kinds_of_a_write(self):
        self.assertEqual(
            epics.WRITE_KINDS,
            ("create", "close-duplicate", "rewrite", "close-removed", "close-finished", "checklist"),
        )

    def test_a_plan_without_step_issues_gives_a_create_for_each_step_in_plan_order_and_no_checklist(self):
        self.assertEqual(StepsOf(PLAN3, []).writes(), tuple(self.create(PLAN3, sid) for sid in ("S1", "S2", "S3")))

    def test_a_split_in_sync_plans_nothing(self):
        issues = issues_of(PLAN3, "S1", "S2", "S3")
        body = compose.with_checklist(FORM, checklist_of_issues(PLAN3, issues))
        self.assertEqual(StepsOf(PLAN3, issues, body=body).writes(), ())

    def test_a_missing_issue_is_created_and_the_checklist_waits_for_its_number(self):
        issues = issues_of(PLAN3, "S1", "S3")
        self.assertEqual(StepsOf(PLAN3, issues).writes(), (self.create(PLAN3, "S2"),))

    def test_a_not_started_issue_edited_by_a_person_is_rewritten_from_the_plan(self):
        step = PLAN3.step("S2")
        issues = issues_of(PLAN3, "S1", "S2", "S3")
        issues[1] = replace(issues[1], title="My own title")
        wanted = epics.Write("rewrite", "S2", 22, compose.step_title(step),
                             compose.step_body(step, epic=12, repository=REPOSITORY, plan_path=PLAN_PATH))
        self.assertEqual(StepsOf(PLAN3, issues).writes()[:1], (wanted,))
        issues[1] = replace(issues[1], title=compose.step_title(step), body="edited")
        self.assertEqual(StepsOf(PLAN3, issues).writes()[:1], (wanted,))

    def test_a_changed_plan_rewrites_the_not_started_issue_with_the_new_text(self):
        issues = issues_of(PLAN3, "S1", "S2", "S3")
        changed = plan_of(("S1", "none"), ("S2", "none"), ("S3", "S1"), criterion="A new criterion.")
        body = compose.with_checklist(FORM, checklist_of_issues(changed, issues))
        writes = StepsOf(changed, issues, body=body).writes()
        self.assertEqual([(w.kind, w.step_id, w.issue) for w in writes],
                         [("rewrite", "S1", 21), ("rewrite", "S2", 22), ("rewrite", "S3", 23)])
        step = changed.step("S1")
        self.assertEqual(writes[0].body, compose.step_body(step, epic=12, repository=REPOSITORY, plan_path=PLAN_PATH))
        self.assertEqual(writes[0].title, compose.step_title(step))

    def test_only_a_not_started_issue_is_rewritten(self):
        changed = plan_of(("S1", "none"), criterion="A new criterion.")
        old = plan_of(("S1", "none"))
        cases = {
            "started": (step_issue(21, old.step("S1")), (21,)),
            "taken over": (step_issue(21, old.step("S1"), labels=()), ()),
            "finished": (step_issue(21, old.step("S1"), open=False, pull_request=pull(5)), ()),
            "dropped": (step_issue(21, old.step("S1"), open=False), ()),
            "unreadable": (step_issue(21, old.step("S1"), unreadable=True), ()),
        }
        for name, (issue, started) in cases.items():
            with self.subTest(name=name):
                writes = StepsOf(changed, [issue], started=started).writes()
                self.assertEqual([w.kind for w in writes if w.kind != "checklist"], [])

    def test_a_removed_step_not_started_is_closed_and_one_that_has_started_or_ended_is_left(self):
        kept = plan_of(("S1", "none"))
        old = plan_of(("S1", "none"), ("S2", "none"))
        first, second = issues_of(old, "S1", "S2")
        writes = StepsOf(kept, [first, second]).writes()
        self.assertEqual([w for w in writes if w.kind != "checklist"], [epics.Write("close-removed", "S2", 22)])
        cases = {
            "started": (second, (22,)),
            "taken over": (replace(second, labels=()), ()),
            "finished": (replace(second, open=False, pull_request=pull(5)), ()),
            "dropped": (replace(second, open=False), ()),
            "unreadable": (replace(second, unreadable=True), ()),
        }
        for name, (issue, started) in cases.items():
            with self.subTest(name=name):
                writes = StepsOf(kept, [first, issue], started=started).writes()
                self.assertEqual([w.kind for w in writes if w.kind != "checklist"], [])

    def test_an_open_started_step_whose_pull_request_merged_is_closed_as_finished(self):
        first, second, third = issues_of(PLAN3, "S1", "S2", "S3")
        first = replace(first, pull_request=pull(5))
        writes = StepsOf(PLAN3, [first, second, third], started=(21,)).writes()
        self.assertEqual(writes[:1], (epics.Write("close-finished", "S1", 21),))

    def test_close_finished_needs_a_started_step_with_its_label_and_an_open_issue(self):
        first = replace(issues_of(PLAN3, "S1")[0], pull_request=pull(5))
        for name, issue in (("taken over", replace(first, labels=())), ("closed", replace(first, open=False))):
            with self.subTest(name=name):
                writes = StepsOf(PLAN3, [issue], started=(21,)).writes()
                self.assertNotIn("close-finished", [w.kind for w in writes])
        unmerged = replace(first, pull_request=pull(5, merged=False))
        self.assertNotIn("close-finished", [w.kind for w in StepsOf(PLAN3, [unmerged], started=(21,)).writes()])

    def test_a_higher_numbered_duplicate_that_is_not_started_is_closed(self):
        issues = issues_of(PLAN3, "S1", "S2", "S3")
        again = step_issue(30, PLAN3.step("S1"))
        body = compose.with_checklist(FORM, checklist_of_issues(PLAN3, issues))
        writes = StepsOf(PLAN3, [*issues, again], body=body).writes()
        self.assertEqual(writes, (epics.Write("close-duplicate", "S1", 30),))

    def test_a_duplicate_that_started_or_is_closed_is_left_alone(self):
        issues = issues_of(PLAN3, "S1", "S2", "S3")
        body = compose.with_checklist(FORM, checklist_of_issues(PLAN3, issues))
        again = step_issue(30, PLAN3.step("S1"))
        for name, issue, started in (("started", again, (30,)), ("closed", replace(again, open=False), ()),
                                     ("unreadable", replace(again, unreadable=True), ())):
            with self.subTest(name=name):
                self.assertEqual(StepsOf(PLAN3, [*issues, issue], body=body, started=started).writes(), ())

    def test_the_writes_come_in_the_tables_order_and_the_checklist_waits_while_a_create_is_planned(self):
        parsed = plan_of(("S1", "none"), ("S2", "none"), ("S4", "none"))
        old = plan_of(("S1", "none"), ("S2", "none"), ("S3", "none"))
        done, edited, removed = issues_of(old, "S1", "S2", "S3")
        done = replace(done, pull_request=pull(5))
        edited = replace(edited, title="Edited")
        again = step_issue(30, old.step("S1"))
        writes = StepsOf(parsed, [done, edited, removed, again], started=(21,)).writes()
        self.assertEqual(
            [(w.kind, w.step_id, w.issue) for w in writes],
            [("create", "S4", 0), ("close-duplicate", "S1", 30), ("rewrite", "S2", 22), ("close-removed", "S3", 23),
             ("close-finished", "S1", 21)],
        )

    def test_the_checklist_is_the_last_write(self):
        issues = issues_of(PLAN3, "S1", "S2", "S3")
        issues[0] = replace(issues[0], pull_request=pull(5))
        stale = compose.with_checklist(FORM, compose.checklist([compose.ChecklistEntry("S1", "Old", 21, True)]))
        writes = StepsOf(PLAN3, issues, body=stale, started=(21,)).writes()
        self.assertEqual([w.kind for w in writes], ["close-finished", "checklist"])
        self.assertEqual(writes[-1], epics.Write("checklist", body=checklist_of_issues(PLAN3, issues)))

    def test_a_body_without_the_section_or_with_a_different_one_gets_the_checklist(self):
        issues = issues_of(PLAN3, "S1", "S2", "S3")
        wanted = (epics.Write("checklist", body=checklist_of_issues(PLAN3, issues)),)
        self.assertEqual(StepsOf(PLAN3, issues).writes(), wanted)
        other = compose.with_checklist(FORM, compose.checklist([compose.ChecklistEntry("S1", "Title S1", 21, True)]))
        self.assertEqual(StepsOf(PLAN3, issues, body=other).writes(), wanted)

    def test_the_checklist_ticks_a_closed_step(self):
        issues = issues_of(PLAN3, "S1", "S2", "S3")
        issues[0] = replace(issues[0], open=False, pull_request=pull(5))
        writes = StepsOf(PLAN3, issues).writes()
        self.assertIn("- [x] S1: Title S1 (#21)", writes[-1].body)
        self.assertIn("- [ ] S2: Title S2 (#22)", writes[-1].body)

    def test_the_checklist_is_compared_with_line_ends_read_as_line_feeds(self):
        issues = issues_of(PLAN3, "S1", "S2", "S3")
        section = checklist_of_issues(PLAN3, issues)
        for ending in ("\r\n", "\r"):
            with self.subTest(ending=repr(ending)):
                body = compose.with_checklist(f"Intro{ending}text{ending}", section.replace("\n", ending))
                self.assertEqual(StepsOf(PLAN3, issues, body=body).writes(), ())

    def test_titles_reach_compose_raw_and_a_step_gone_from_the_plan_is_listed_by_its_identifier(self):
        hostile = plan_of(("S1", "none"), title="@someone Closes #9")
        old = plan_of(("S1", "none"), ("S2", "none"))
        first, gone = issues_of(old, "S1", "S2")
        gone = replace(gone, open=False, pull_request=pull(5))
        writes = StepsOf(hostile, [first, gone]).writes()
        expected = compose.checklist([
            compose.ChecklistEntry("S1", hostile.step("S1").title, 21, False),
            compose.ChecklistEntry("S2", "S2", 22, True),
        ])
        self.assertEqual(writes[-1], epics.Write("checklist", body=expected))

    def test_an_unreadable_issue_has_no_standing_and_gets_no_write(self):
        changed = plan_of(("S1", "none"), ("S2", "none"), criterion="A new criterion.")
        old = plan_of(("S1", "none"), ("S2", "none"))
        first, second = issues_of(old, "S1", "S2")
        writes = StepsOf(changed, [first, replace(second, unreadable=True)]).writes()
        self.assertEqual([(w.kind, w.issue) for w in writes if w.kind != "checklist"], [("rewrite", 21)])

    def test_a_plan_that_is_not_ok_plans_nothing_and_does_not_look_at_its_steps(self):
        broken = plan.parse("not a plan", epic=12)
        self.assertFalse(broken.ok)
        issues = issues_of(PLAN3, "S1")
        self.assertEqual(StepsOf(PLAN3, issues, documents=documents_of(broken)).writes(), ())
        self.assertEqual(StepsOf(PLAN3, issues, documents=documents_of(None)).writes(), ())
        self.assertEqual(StepsOf(PLAN3, issues, documents=documents_of(PLAN3, directory="")).writes(), ())

    def test_a_repository_compose_refuses_plans_no_text_and_does_not_raise(self):
        issues = issues_of(PLAN3, "S1")
        edited = [replace(issues[0], title="Edited")]
        for repository in ("", "not a repository"):
            with self.subTest(repository=repository):
                writes = StepsOf(PLAN3, edited, repository=repository).writes()
                self.assertEqual([w.kind for w in writes if w.kind in ("create", "rewrite")], [])


class StepTextDiffersTest(unittest.TestCase):
    STEP = PLAN3.step("S1")
    TITLE = compose.step_title(STEP)
    BODY = compose.step_body(STEP, epic=12, repository=REPOSITORY, plan_path=PLAN_PATH)

    def stored(self, **changes) -> Issue:
        return replace(step_issue(21, self.STEP), **changes)

    def differs(self, issue: Issue) -> bool:
        return epics.step_text_differs(issue, self.TITLE, self.BODY)

    def test_the_text_the_split_writes_does_not_differ(self):
        self.assertFalse(self.differs(self.stored()))

    def test_a_body_stored_with_crlf_or_lone_cr_line_ends_does_not_differ(self):
        for ending in ("\r\n", "\r"):
            with self.subTest(ending=repr(ending)):
                self.assertFalse(self.differs(self.stored(body=self.BODY.replace("\n", ending))))

    def test_line_ends_of_the_wanted_body_are_read_as_line_feeds_too(self):
        self.assertFalse(epics.step_text_differs(self.stored(), self.TITLE, self.BODY.replace("\n", "\r\n")))

    def test_another_body_differs(self):
        self.assertTrue(self.differs(self.stored(body=self.BODY + "More.")))
        self.assertTrue(self.differs(self.stored(body=self.BODY.replace("\n", "\r\n") + "More.")))

    def test_another_title_alone_differs(self):
        self.assertTrue(self.differs(self.stored(title="My own title")))
        self.assertTrue(self.differs(self.stored(title=self.TITLE + "\r\n")))


class StepTextRewriteTest(unittest.TestCase):
    """`planned_writes` rewrites a not started step issue only when `step_text_differs` says its text differs."""

    def with_checklist_body(self, issues: list[Issue]) -> str:
        return compose.with_checklist(FORM, checklist_of_issues(PLAN3, issues))

    def rewrites(self, issues: list[Issue]) -> list[epics.Write]:
        writes = StepsOf(PLAN3, issues, body=self.with_checklist_body(issues)).writes()
        return [w for w in writes if w.kind == "rewrite"]

    def test_bodies_stored_with_crlf_plan_no_rewrite_on_any_poll(self):
        issues = [replace(i, body=i.body.replace("\n", "\r\n")) for i in issues_of(PLAN3, "S1", "S2", "S3")]
        for poll in range(3):
            with self.subTest(poll=poll):
                self.assertEqual(self.rewrites(issues), [])

    def test_equal_texts_with_lf_bodies_plan_no_rewrite(self):
        self.assertEqual(self.rewrites(issues_of(PLAN3, "S1", "S2", "S3")), [])

    def test_a_real_difference_in_the_body_plans_a_rewrite_even_with_crlf(self):
        issues = issues_of(PLAN3, "S1", "S2", "S3")
        issues[1] = replace(issues[1], body=issues[1].body.replace("\n", "\r\n") + "A person's note.")
        self.assertEqual([(w.step_id, w.issue) for w in self.rewrites(issues)], [("S2", 22)])

    def test_a_title_difference_alone_plans_a_rewrite(self):
        issues = issues_of(PLAN3, "S1", "S2", "S3")
        issues[2] = replace(issues[2], title="Another title")
        self.assertEqual([(w.step_id, w.issue) for w in self.rewrites(issues)], [("S3", 23)])


class SummaryEntriesTest(unittest.TestCase):
    def test_an_entry_for_each_step_in_plan_order_with_its_issue_and_merged_pull_request(self):
        first, second, third = issues_of(PLAN3, "S1", "S2", "S3", open=False)
        first = replace(first, pull_request=pull(5))
        second = replace(second, pull_request=pull(6, merged=False))
        by_id = {"S3": third, "S1": first, "S2": second}
        self.assertEqual(
            epics.summary_entries(PLAN3, by_id),
            (compose.SummaryEntry("S1", "Title S1", 21, 5, True), compose.SummaryEntry("S2", "Title S2", 22, 0, False),
             compose.SummaryEntry("S3", "Title S3", 23, 0, False)),
        )

    def test_titles_are_the_plans_raw_and_a_step_gone_from_the_plan_follows_by_its_identifier(self):
        hostile = plan_of(("S1", "none"), title="@someone")
        old = plan_of(("S1", "none"), ("S2", "none"), ("S10", "none"))
        first, second, tenth = issues_of(old, "S1", "S2", "S10", open=False)
        entries = epics.summary_entries(hostile, {"S10": tenth, "S2": second, "S1": first})
        self.assertEqual([(e.step_id, e.title, e.issue) for e in entries],
                         [("S1", "@someone S1", 21), ("S2", "S2", 22), ("S10", "S10", 23)])

    def test_a_step_without_an_issue_has_no_entry(self):
        first = issues_of(PLAN3, "S1", open=False)[0]
        self.assertEqual([e.step_id for e in epics.summary_entries(PLAN3, {"S1": first})], ["S1"])


if __name__ == "__main__":
    unittest.main()
