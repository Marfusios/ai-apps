"""Tests for an epic's documents: the choice of its directory, reading `PLAN.md`, and when the documents may be read."""

import hashlib
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from factory import config as factory_config
from factory import epics, plan
from factory.gitops import GitError, GitOutputTooLarge, MirrorReader
from factory.tests.gitrepo import Repo
from factory.snapshot import EpicDocuments, EpicState, Issue, PullRequest, Snapshot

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

    def test_document_paths_lie_under_the_repository_root(self):
        self.assertEqual(epics.document_paths("alpha", "12-search"), (
            "apps/alpha/docs/epics/12-search", "apps/alpha/docs/epics/12-search/DESIGN.md",
            "apps/alpha/docs/epics/12-search/PLAN.md"))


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
        result = epics.with_documents(snapshot(epic_issue()), FakeMirror(), CONFIG)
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
        result = epics.with_documents(original, mirror, CONFIG)
        self.assertEqual(result, original)
        self.assertEqual(mirror.calls, [])

    def test_a_main_that_could_not_be_read_gives_no_documents_and_asks_nothing(self):
        mirror = FakeMirror()
        original = snapshot(epic_issue(), main_sha="")
        self.assertEqual(epics.with_documents(original, mirror, CONFIG), original)
        self.assertEqual(mirror.calls, [])

    def test_a_merge_that_is_not_visible_leaves_the_documents_none(self):
        original = snapshot(epic_issue())
        mirror = FakeMirror(ancestors=())
        self.assertEqual(epics.with_documents(original, mirror, CONFIG), original)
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
        result = epics.with_documents(snapshot(epic_issue(12), third, epic_issue(14)), mirror, CONFIG)
        self.assertIsNone(self.documents_of(result, 13))
        self.assertTrue(self.documents_of(result, 12).plan.ok)
        self.assertTrue(self.documents_of(result, 14).plan.ok)

    def test_a_failure_in_the_visibility_check_leaves_the_epic_none_and_raises_nothing(self):
        class Broken(FakeMirror):
            def has_commit(self, sha):
                raise GitError("rev-parse", 128)

        original = snapshot(epic_issue())
        self.assertEqual(epics.with_documents(original, Broken(), CONFIG), original)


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


if __name__ == "__main__":
    unittest.main()
