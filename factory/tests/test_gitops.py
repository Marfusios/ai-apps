"""Tests for the dispatcher's git: the mirror, the work repository, resolving refs and pushing."""

import base64
import functools
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from factory import gitops
from factory.gitops import GitError, GitOutputTooLarge
from factory.tests.gitrepo import Repo, git

BRANCH = "factory/fix-12"
TOKEN = "token-" + "x" * 20
URL = "https://example.com/owner/repo.git"
MEGABYTE = 1024 * 1024
WATCHDOG_SECONDS = 60


def git_for_windows_launcher() -> Path | None:
    """Git for Windows' `cmd` directory, whose git.exe is a launcher that starts the real git as its child."""
    found = shutil.which("git")
    if os.name != "nt" or found is None:
        return None
    return next((parent / "cmd" for parent in Path(found).resolve().parents if (parent / "cmd" / "git.exe").is_file()),
                None)


LAUNCHER = git_for_windows_launcher()


def watched(test_case: type) -> type:
    """Run each test of the class in a thread of its own, and fail it after WATCHDOG_SECONDS.

    A hung git then fails one test instead of hanging the whole suite.
    """
    for name in [name for name in vars(test_case) if name.startswith("test_")]:
        setattr(test_case, name, _watched(getattr(test_case, name)))
    return test_case


def _watched(test):
    @functools.wraps(test)
    def bounded(self):
        raised = []

        def body():
            try:
                test(self)
            except BaseException as error:  # handed back to the test runner's own thread below
                raised.append(error)

        thread = threading.Thread(target=body, daemon=True)
        thread.start()
        thread.join(WATCHDOG_SECONDS)
        if thread.is_alive():
            self.fail(f"still running after {WATCHDOG_SECONDS} seconds")
        if raised:
            raise raised[0]

    return bounded


class FakeProcess:
    """Stands in for `subprocess.Popen`: a git that prints nothing and succeeds."""

    returncode = 0

    def __init__(self) -> None:
        self.stdin = None
        self.stdout = self

    def read(self, size: int = -1) -> bytes:
        return b""

    def close(self) -> None:
        return None

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode

    def __enter__(self) -> "FakeProcess":
        return self

    def __exit__(self, *exception: object) -> None:
        return None


@watched
class GitopsTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.upstream = Repo(self.tmp / "upstream")
        self.main = self.upstream.commit({"apps/demo/a.txt": "old"})

    def symbolic_head(self, repo: Path) -> str:
        return git(f"--git-dir={repo}", "symbolic-ref", "HEAD")

    def work_repository(self) -> tuple[Path, Path]:
        """A bare remote cloned from upstream, a mirror of it and a work repository beside the mirror."""
        remote = self.upstream.bare_clone(self.tmp / "remote.git")
        mirror = self.tmp / "mirror.git"
        gitops.ensure_mirror(mirror, str(remote), TOKEN)
        workrepo = self.tmp / "workrepo.git"
        gitops.ensure_workrepo(workrepo, mirror)
        return remote, workrepo

    def take(self, workrepo: Path, name: str) -> None:
        """Bring the upstream work branch into the work repository, as a checked bundle would be."""
        gitops.run_git(workrepo, "fetch", "--", str(self.upstream.path), f"refs/heads/{BRANCH}:refs/quarantine/{name}")

    def test_ensure_mirror_fetches_branches_and_points_head_at_main(self):
        self.upstream.switch(BRANCH)
        work = self.upstream.commit({"apps/demo/a.txt": "new"})
        mirror = self.tmp / "mirror.git"
        gitops.ensure_mirror(mirror, str(self.upstream.path), TOKEN)
        self.assertEqual(gitops.resolve(mirror, "refs/heads/main"), self.main)
        self.assertEqual(gitops.resolve(mirror, f"refs/heads/{BRANCH}"), work)
        self.assertEqual(self.symbolic_head(mirror), "refs/heads/main")

        self.upstream.git("update-ref", "-d", f"refs/heads/{BRANCH}")
        gitops.ensure_mirror(mirror, str(self.upstream.path), TOKEN)
        self.assertIsNone(gitops.resolve(mirror, f"refs/heads/{BRANCH}"))
        self.assertEqual(gitops.resolve(mirror, "refs/heads/main"), self.main)

    def test_ensure_workrepo_borrows_the_mirrors_objects_and_can_be_called_again(self):
        mirror = self.upstream.bare_clone(self.tmp / "mirror.git")
        workrepo = self.tmp / "workrepo.git"
        gitops.ensure_workrepo(workrepo, mirror)
        gitops.ensure_workrepo(workrepo, mirror)
        alternates = (workrepo / "objects" / "info" / "alternates").read_text(encoding="utf-8").splitlines()
        self.assertEqual([Path(line) for line in alternates], [(mirror / "objects").absolute()])
        self.assertEqual(gitops.run_git(workrepo, "cat-file", "-t", self.main), b"commit\n")
        self.assertIsNone(gitops.resolve(workrepo, "refs/heads/main"))  # objects are shared, refs are not

    def test_resolve(self):
        mirror = self.upstream.bare_clone(self.tmp / "mirror.git")
        self.assertEqual(gitops.resolve(mirror, "refs/heads/main"), self.main)
        self.assertEqual(gitops.resolve(mirror, "main"), self.main)
        self.assertIsNone(gitops.resolve(mirror, "refs/heads/absent"))
        self.assertIsNone(gitops.resolve(mirror, "--all"))
        with self.assertRaises(GitError):
            gitops.resolve(self.tmp / "not-a-repository.git", "refs/heads/main")

    def test_push_fast_forwards_a_factory_branch(self):
        remote, workrepo = self.work_repository()
        self.upstream.switch(BRANCH)
        first = self.upstream.commit({"apps/demo/a.txt": "first"})
        self.take(workrepo, "one")
        gitops.push(workrepo, str(remote), TOKEN, first, BRANCH)
        self.assertEqual(gitops.resolve(remote, f"refs/heads/{BRANCH}"), first)

        second = self.upstream.commit({"apps/demo/a.txt": "second"})
        self.take(workrepo, "two")
        gitops.push(workrepo, str(remote), TOKEN, second, BRANCH)
        self.assertEqual(gitops.resolve(remote, f"refs/heads/{BRANCH}"), second)
        self.assertEqual(gitops.resolve(remote, "refs/heads/main"), self.main)

    def test_push_refuses_other_branches_and_never_forces(self):
        remote, workrepo = self.work_repository()
        sha = self.main
        refused = [(sha, branch) for branch in (
            "main", "factory/", "factory/../main", "factory/fix-12:refs/heads/main", "refs/heads/factory/fix-12",
            "+factory/fix-12", "-f", "factory/-fix", "Factory/fix-12", "factory/Fix-12", "factory/fix 12",
            "factory/fix-12\n", "factory/a/b", "factory/" + "x" * 62, None,
        )] + [(bad, BRANCH) for bad in ("HEAD", "+" + sha, sha.upper(), sha[:39], "-" + sha[1:], sha + "\n", None)]
        with mock.patch("factory.gitops.subprocess.Popen") as popen:
            for bad_sha, branch in refused:
                with self.subTest(sha=bad_sha, branch=branch), self.assertRaises(GitError) as raised:
                    gitops.push(workrepo, str(remote), TOKEN, bad_sha, branch)
                self.assertEqual(raised.exception.subcommand, "push")
            popen.assert_not_called()

        self.upstream.switch(BRANCH)
        pushed = self.upstream.commit({"apps/demo/a.txt": "pushed"})
        self.take(workrepo, "one")
        self.upstream.switch(BRANCH, self.main)
        sibling = self.upstream.commit({"apps/demo/a.txt": "sibling"})
        self.take(workrepo, "two")

        calls = []
        real_popen = subprocess.Popen

        def recording(argv, **options):
            calls.append(argv)
            return real_popen(argv, **options)

        with mock.patch("factory.gitops.subprocess.Popen", side_effect=recording):
            gitops.push(workrepo, str(remote), TOKEN, pushed, BRANCH)
            with self.assertRaises(GitError):
                gitops.push(workrepo, str(remote), TOKEN, sibling, BRANCH)
        self.assertEqual(gitops.resolve(remote, f"refs/heads/{BRANCH}"), pushed)
        for argv in calls:
            arguments = argv[argv.index("push") + 1:]
            self.assertFalse({"--force", "-f", "--force-with-lease", "--mirror"} & set(arguments), argv)
            self.assertFalse(any(argument.startswith("+") for argument in arguments), argv)
            self.assertIn(arguments[-1], (f"{pushed}:refs/heads/{BRANCH}", f"{sibling}:refs/heads/{BRANCH}"))

    def refused_by_the_remote(self, how: str) -> GitError:
        """Push a commit that the bare remote refuses, one way or the other, and return what push raised."""
        remote, workrepo = self.work_repository()
        self.upstream.switch(BRANCH)
        theirs = self.upstream.commit({"apps/demo/a.txt": "theirs"})
        self.take(workrepo, "theirs")
        if how == "not a fast-forward":
            gitops.push(workrepo, str(remote), TOKEN, theirs, BRANCH)
            self.upstream.switch(BRANCH, self.main)
            mine = self.upstream.commit({"apps/demo/a.txt": "mine"})
            self.take(workrepo, "mine")
        else:
            hook = remote / "hooks" / "pre-receive"
            hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8", newline="\n")
            hook.chmod(0o755)
            mine = theirs
        with self.assertRaises(GitError) as raised:
            gitops.push(workrepo, str(remote), TOKEN, mine, BRANCH)
        return raised.exception

    def assert_refused(self, error: GitError) -> None:
        self.assertIsInstance(error, gitops.PushRefused)
        self.assertEqual((error.subcommand, error.status), ("push", 1))
        self.assertEqual(str(error), "git push failed: exit status 1")

    def test_push_says_so_when_the_branch_is_not_a_fast_forward(self):
        self.assert_refused(self.refused_by_the_remote("not a fast-forward"))

    def test_push_says_so_when_a_pre_receive_hook_rejects_the_ref(self):
        self.assert_refused(self.refused_by_the_remote("a pre-receive hook"))

    def test_push_that_fails_for_another_reason_is_not_a_refusal(self):
        _, workrepo = self.work_repository()
        nowhere = self.tmp / "never-created.git"
        with self.assertRaises(GitError) as raised:
            gitops.push(workrepo, str(nowhere), TOKEN, self.main, BRANCH)
        self.assertNotIsInstance(raised.exception, gitops.PushRefused)
        for text in (str(nowhere), self.tmp.name, TOKEN, "rejected"):
            self.assertNotIn(text, str(raised.exception))

    def test_a_push_that_failed_in_transit_is_not_a_refusal_even_with_output(self):
        _, workrepo = self.work_repository()
        with mock.patch("factory.gitops.run_git_status", return_value=(1, b"To url\n=\trefs/heads/x:refs/heads/x\t[up to date]\n")):
            with self.assertRaises(GitError) as raised:
                gitops.push(workrepo, URL, TOKEN, self.main, BRANCH)
        self.assertNotIsInstance(raised.exception, gitops.PushRefused)

    def test_push_reads_the_rejected_flag_only_at_the_start_of_a_line(self):
        _, workrepo = self.work_repository()
        cases = {
            b"To url\n!\trefs/heads/x:refs/heads/x\t[rejected] (fetch first)\n": True,
            b"To url\n \trefs/heads/x:refs/heads/x\t1..2\n!\trefs/heads/y:refs/heads/y\t[remote rejected]\n": True,
            b"To url\n*\trefs/heads/x:refs/heads/x\t[new branch]\n": False,
            b"To url\n \trefs/heads/x:refs/heads/x\t! [rejected]\n": False,
            b"!no tab\n": False,
            b"\xff!\t": False,
        }
        for output, refused in cases.items():
            with self.subTest(output=output), mock.patch("factory.gitops.run_git_status", return_value=(1, output)):
                with self.assertRaises(GitError) as raised:
                    gitops.push(workrepo, URL, TOKEN, self.main, BRANCH)
                self.assertEqual(isinstance(raised.exception, gitops.PushRefused), refused)

    def test_push_stops_a_flood_of_output_and_raises_a_plain_error(self):
        _, workrepo = self.work_repository()
        with mock.patch("factory.gitops.PUSH_OUTPUT_LIMIT", 10), \
                mock.patch("factory.gitops.run_git_status", wraps=gitops.run_git_status) as run:
            with self.assertRaises(GitError):
                gitops.push(workrepo, str(self.tmp / "never-created.git"), TOKEN, self.main, BRANCH)
        self.assertEqual(run.call_args.kwargs["max_output"], 10)

    def test_run_git_still_raises_on_a_failed_command_and_discards_its_output(self):
        with self.assertRaises(GitError) as raised:
            gitops.run_git(self.tmp / "missing.git", "status")
        self.assertEqual(raised.exception.status, 128)

    def test_the_token_reaches_git_through_the_environment_only(self):
        calls = []

        def answer(argv, **options):
            calls.append((argv, options))
            return FakeProcess()

        inherited = {"GIT_DIR": str(self.tmp / "elsewhere"), "GIT_SSH_COMMAND": "ssh -o x", "git_trace": "1"}
        with mock.patch.dict(os.environ, inherited), mock.patch("factory.gitops.subprocess.Popen", side_effect=answer):
            gitops.ensure_mirror(self.tmp / "mirror.git", URL, TOKEN)
            gitops.push(self.tmp / "workrepo.git", URL, TOKEN, self.main, BRANCH)
        header = "Authorization: Basic " + base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()
        self.assertEqual(sum(1 for argv, _ in calls if {"fetch", "push"} & set(argv)), 2)
        for argv, options in calls:
            env = options["env"]
            self.assertFalse(any(TOKEN in argument for argument in argv), argv)
            self.assertFalse({"GIT_DIR", "GIT_SSH_COMMAND", "GIT_TRACE"} & {name.upper() for name in env})
            self.assertEqual((env["GIT_TERMINAL_PROMPT"], env["GIT_CONFIG_NOSYSTEM"], env["GIT_CONFIG_GLOBAL"]),
                             ("0", "1", os.devnull))
            self.assertEqual((options["stdin"], options["stderr"]), (subprocess.DEVNULL, subprocess.DEVNULL))
            self.assertEqual(argv[2:6], ["-c", "gc.auto=0", "-c", "maintenance.auto=false"])
            if {"fetch", "push"} & set(argv):
                self.assertEqual((env["GIT_CONFIG_COUNT"], env["GIT_CONFIG_KEY_0"], env["GIT_CONFIG_VALUE_0"]),
                                 ("1", "http.extraHeader", header))
            else:
                self.assertNotIn("GIT_CONFIG_COUNT", env)

    def test_a_git_error_names_the_command_and_how_it_ended_but_nothing_else(self):
        missing = self.tmp / "missing.git"
        with self.assertRaises(GitError) as raised:
            gitops.run_git(missing, "-c", "fetch.fsckObjects=true", "fetch", "--", URL, token=TOKEN)
        error = raised.exception
        self.assertEqual((error.subcommand, error.status), ("fetch", 128))
        self.assertEqual(str(error), "git fetch failed: exit status 128")
        self.assertIsNone(error.__context__)

    def test_a_git_that_did_not_exit_on_its_own_has_no_exit_status(self):
        with mock.patch("factory.gitops.subprocess.Popen", side_effect=FileNotFoundError("git")), \
                self.assertRaises(GitError) as not_started:
            gitops.run_git(self.tmp / "missing.git", "status")
        self.assertEqual((not_started.exception.status, str(not_started.exception)),
                         (None, "git status failed: FileNotFoundError"))
        with self.assertRaises(GitError) as refused:
            gitops.push(self.tmp / "workrepo.git", URL, TOKEN, self.main, "main")
        self.assertIsNone(refused.exception.status)

    @unittest.skipUnless(shutil.which("sh"), "needs sh to run a git alias whose child keeps git's output open")
    def test_the_timeout_holds_when_a_child_of_git_keeps_the_pipe_open(self):
        started = time.monotonic()
        with self.assertRaises(GitError) as raised:
            gitops.run_git(self.upstream.path / ".git", "-c", "alias.wait=!sleep 15", "wait", timeout=1)
        self.assertLess(time.monotonic() - started, 6)
        self.assertEqual((str(raised.exception), raised.exception.status), ("git wait failed: timeout", None))
        self.assertIsNone(raised.exception.__cause__)
        self.assertTrue(raised.exception.__suppress_context__)

    def assert_output_past_the_limit_stops_git_promptly(self) -> None:
        gitdir = self.upstream.path / ".git"
        blob = self.upstream.blob(b"x" * MEGABYTE)
        requests = f"{blob}\n".encode() * 10_000  # ten gigabytes of answers if nothing stopped git
        started = time.monotonic()
        with self.assertRaises(GitOutputTooLarge) as raised:
            gitops.run_git(gitdir, "cat-file", "--batch", input=requests, max_output=100_000)
        self.assertLess(time.monotonic() - started, 10)
        self.assertIsInstance(raised.exception, GitError)
        self.assertEqual(str(raised.exception), "git cat-file failed: more than 100000 bytes of output")
        self.assertIsNone(raised.exception.status)

    def test_output_past_the_limit_stops_git_promptly(self):
        self.assert_output_past_the_limit_stops_git_promptly()

    @unittest.skipUnless(LAUNCHER, "needs Git for Windows' cmd launcher, which runs the real git as its child")
    def test_output_past_the_limit_stops_git_promptly_through_the_launcher(self):
        with mock.patch.dict(os.environ, {"PATH": f"{LAUNCHER}{os.pathsep}{os.environ['PATH']}"}):
            self.assertEqual(Path(shutil.which("git")).parent, LAUNCHER)
            self.assert_output_past_the_limit_stops_git_promptly()

    def test_output_within_the_limit_is_returned_whole(self):
        gitdir = self.upstream.path / ".git"
        output = gitops.run_git(gitdir, "hash-object", "--stdin", input=b"some content", max_output=41)
        self.assertEqual(output, f"{self.upstream.blob(b'some content')}\n".encode())


PLAN_PATH = "apps/demo/docs/epics/12-search/PLAN.md"
SHA_ZERO = "0" * 40


@watched
class MirrorReadersTestCase(unittest.TestCase):
    """Reading a commit of the mirror as data: a refused argument never reaches git, and no content is followed."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.upstream = Repo(self.tmp / "upstream")
        self.first = self.upstream.commit({PLAN_PATH: "# Plan: One\n", "apps/demo/docs/epics/12-search/DESIGN.md": "d"})
        self.second = self.upstream.commit({"apps/demo/other.txt": "x"})
        self.clones = 0

    def mirror(self) -> Path:
        self.clones += 1
        return self.upstream.bare_clone(self.tmp / f"mirror-{self.clones}.git")

    def test_read_file_reads_a_regular_file_at_a_commit(self):
        self.assertEqual(gitops.read_file(self.mirror(), self.first, PLAN_PATH, 1000), b"# Plan: One\n")
        later = self.upstream.commit({PLAN_PATH: "# Plan: Two\n"})
        mirror = self.mirror()
        self.assertEqual(gitops.read_file(mirror, later, PLAN_PATH, 1000), b"# Plan: Two\n")
        self.assertEqual(gitops.read_file(mirror, self.first, PLAN_PATH, 1000), b"# Plan: One\n")

    def test_read_file_reads_an_executable_file_and_binary_bytes(self):
        sha = self.upstream.commit({"apps/demo/run.sh": b"\x00\xff\r\n"}, mode={"apps/demo/run.sh": "100755"})
        self.assertEqual(gitops.read_file(self.mirror(), sha, "apps/demo/run.sh", 100), b"\x00\xff\r\n")

    def test_read_file_gives_none_for_a_missing_path_a_tree_a_link_and_a_submodule(self):
        target = self.upstream.blob("apps/demo/other.txt")
        sha = self.upstream.commit({
            "apps/demo/docs/epics/13-link/PLAN.md": target, "apps/demo/sub": self.first,
        }, mode={"apps/demo/docs/epics/13-link/PLAN.md": "120000", "apps/demo/sub": "160000"})
        mirror = self.mirror()
        for path in ("apps/demo/nothing.md", "apps/demo/docs", "apps/demo/docs/epics/13-link/PLAN.md",
                     "apps/demo/sub", "apps/demo/other.txt/below", "nothing"):
            with self.subTest(path=path):
                self.assertIsNone(gitops.read_file(mirror, sha, path, 1000))
        self.assertEqual(gitops.read_file(mirror, sha, "apps/demo/other.txt", 1000), b"x")

    def test_read_file_stops_at_the_limit(self):
        sha = self.upstream.commit({"apps/demo/big.bin": b"y" * 300_000})
        mirror = self.mirror()
        self.assertEqual(len(gitops.read_file(mirror, sha, "apps/demo/big.bin", 300_000)), 300_000)
        with self.assertRaises(GitOutputTooLarge):
            gitops.read_file(mirror, sha, "apps/demo/big.bin", 299_999)
        with self.assertRaises(GitOutputTooLarge):
            gitops.read_file(mirror, sha, "apps/demo/big.bin", 200_000)

    def test_read_blob_prefix_gives_the_first_bytes_of_a_blob_of_any_size(self):
        content = bytes(range(256)) * 2000  # 512,000 bytes, more than several reads of the pipe
        self.upstream.commit({"apps/demo/big.bin": content})
        mirror = self.mirror()
        for length in (0, 1, 8000, 65_536, 65_537, 300_000, 512_000, 600_000):
            with self.subTest(length=length):
                self.assertEqual(gitops.read_blob_prefix(mirror, self.upstream.blob(content), length), content[:length])

    def test_read_blob_prefix_gives_a_shorter_blob_whole(self):
        self.upstream.commit({"apps/demo/short.txt": b"short", "apps/demo/empty.txt": b""})
        mirror = self.mirror()
        self.assertEqual(gitops.read_blob_prefix(mirror, self.upstream.blob(b"short"), 5), b"short")
        self.assertEqual(gitops.read_blob_prefix(mirror, self.upstream.blob(b"short"), 8000), b"short")
        self.assertEqual(gitops.read_blob_prefix(mirror, self.upstream.blob(b""), 8000), b"")

    def test_read_blob_prefix_raises_for_what_is_no_blob_of_the_repository(self):
        mirror = self.mirror()
        cases = {"an id the repository lacks": "f" * 40, "a commit": self.first, "an option": "--batch",
                 "a short id": "abc123", "a path in a commit": f"{self.first}:{PLAN_PATH}", "no text": None}
        for name, value in cases.items():
            with self.subTest(name), self.assertRaises(GitError):
                gitops.read_blob_prefix(mirror, value, 10)

    def test_read_blob_prefix_takes_the_id_of_a_blob_and_not_of_a_tag_that_names_one(self):
        blob = self.upstream.blob(b"# Plan: One\n")
        self.upstream.git("tag", "-a", "-m", "a tag of a blob", "tagged", blob,
                          GIT_COMMITTER_NAME="Test Person", GIT_COMMITTER_EMAIL="person@example.com")
        tag = self.upstream.git("rev-parse", "refs/tags/tagged")
        mirror = self.mirror()
        self.assertEqual(git("-C", str(mirror), "cat-file", "blob", tag), "# Plan: One")  # git itself would peel it
        with self.assertRaises(GitError):
            gitops.read_blob_prefix(mirror, tag, 10)
        self.assertEqual(gitops.read_blob_prefix(mirror, blob, 6), b"# Plan")

    def test_read_blob_prefix_refuses_a_length_that_is_no_count(self):
        mirror = self.mirror()
        for length in (-1, -8000, 1.5, True, None, "10"):
            with self.subTest(length=length), self.assertRaises(GitError):
                gitops.read_blob_prefix(mirror, self.upstream.blob(b"# Plan: One\n"), length)

    def test_read_blob_prefix_takes_no_more_from_git_than_the_prefix_and_one_read_of_the_pipe(self):
        content = b"z" * 5_000_000
        self.upstream.commit({"apps/demo/huge.bin": content})
        mirror = self.mirror()
        taken: list[list[int]] = []  # for each git that ran, the sizes of what was read from its output

        class Counting(gitops._Output):
            def collect(self) -> None:
                stream, sizes = self._stream, []
                taken.append(sizes)

                class Counted:
                    def read(self, amount: int) -> bytes:
                        data = stream.read(amount)
                        sizes.append(len(data))
                        return data

                    def close(self) -> None:
                        stream.close()

                self._stream = Counted()
                super().collect()

        with mock.patch.object(gitops, "_Output", Counting):
            self.assertEqual(gitops.read_blob_prefix(mirror, self.upstream.blob(content), 8000), content[:8000])
        asked_the_type, read_the_content = (sum(sizes) for sizes in taken)
        self.assertEqual(asked_the_type, len(b"blob\n"))
        self.assertGreaterEqual(read_the_content, 8000)  # the count is of the blob's own bytes
        self.assertLessEqual(read_the_content, 8000 + gitops.CHUNK)

    def test_a_git_that_dies_of_a_signal_is_a_failure_and_no_prefix(self):
        mirror = self.mirror()
        died_of_a_signal = -1  # what Popen reports for a process that SIGHUP ended, where there are signals
        answers = [(0, b"blob\n"), (died_of_a_signal, b"part")]  # the type is a blob's; then the read dies
        with mock.patch.object(gitops, "_run", side_effect=answers) as run, self.assertRaises(GitError) as caught:
            gitops.read_blob_prefix(mirror, self.upstream.blob(b"# Plan: One\n"), 100)
        self.assertEqual(run.call_count, 2)
        self.assertEqual((caught.exception.subcommand, caught.exception.status), ("cat-file", died_of_a_signal))

    def test_read_file_reads_the_blob_the_entry_names(self):
        mirror = self.mirror()
        with mock.patch("factory.gitops.run_git_status", wraps=gitops.run_git_status) as run:
            gitops.read_file(mirror, self.first, PLAN_PATH, 1000)
        blob = self.upstream.git("rev-parse", f"{self.first}:{PLAN_PATH}")
        self.assertIn(blob, run.call_args.args)

    def test_a_replace_ref_for_the_blob_does_not_change_what_is_read(self):
        mirror = self.mirror()
        original = self.upstream.git("rev-parse", f"{self.first}:{PLAN_PATH}")
        forged = git(f"--git-dir={mirror}", "hash-object", "-w", "--stdin", input=b"# Plan: Forged\n")
        git(f"--git-dir={mirror}", "replace", original, forged)
        self.assertEqual(git(f"--git-dir={mirror}", "cat-file", "blob", original), "# Plan: Forged")  # plain git is fooled
        self.assertEqual(gitops.read_file(mirror, self.first, PLAN_PATH, 1000), b"# Plan: One\n")

    def test_a_replace_ref_for_a_tree_does_not_change_what_is_listed(self):
        mirror = self.mirror()
        emptied = git(f"--git-dir={mirror}", "mktree", input=b"")
        tree = self.upstream.git("rev-parse", f"{self.first}:apps/demo/docs/epics")
        git(f"--git-dir={mirror}", "replace", tree, emptied)
        self.assertEqual(git(f"--git-dir={mirror}", "ls-tree", tree), "")  # plain git is fooled
        self.assertEqual(gitops.list_directory(mirror, self.first, "apps/demo/docs/epics"), (("tree", "12-search"),))

    def test_list_directory_gives_types_and_names(self):
        sha = self.upstream.commit({"apps/demo/sub": self.first, "apps/demo/docs/epics/note.txt": "n"},
                                   mode={"apps/demo/sub": "160000"})
        mirror = self.mirror()
        self.assertEqual(gitops.list_directory(mirror, sha, "apps/demo"),
                         (("tree", "docs"), ("blob", "other.txt"), ("commit", "sub")))
        self.assertEqual(gitops.list_directory(mirror, sha, "apps/demo/docs/epics"),
                         (("tree", "12-search"), ("blob", "note.txt")))

    def test_list_directory_gives_none_for_a_missing_tree_a_file_and_a_submodule(self):
        sha = self.upstream.commit({"apps/demo/sub": self.first}, mode={"apps/demo/sub": "160000"})
        mirror = self.mirror()
        for path in ("apps/none", "apps/demo/other.txt", "apps/demo/sub", "nothing/below/this"):
            with self.subTest(path=path):
                self.assertIsNone(gitops.list_directory(mirror, sha, path))

    def test_list_directory_leaves_out_a_name_that_could_not_be_used_in_a_path(self):
        names = {"ok-1": "a", "-dash": "b", "with space": "c", "semi;colon": "d", "café": "e", "star*": "f"}
        tree = self.upstream.tree({"dir": names})
        sha = self.upstream.commit_tree(tree, [self.second])
        self.assertEqual(gitops.list_directory(self.mirror(), sha, "dir"), (("blob", "ok-1"),))

    def huge_directory(self, count: int) -> str:
        entries = {f"file-{number:05d}-{'x' * 30}": "" for number in range(count)}
        return self.upstream.commit_tree(self.upstream.tree({"dir": entries}), [self.second])

    def test_list_directory_of_a_tree_over_the_cap_raises(self):
        sha = self.huge_directory(50_000)  # about 4.7 MB of listing, far over DIRECTORY_LIMIT
        with self.assertRaises(GitOutputTooLarge):
            gitops.list_directory(self.mirror(), sha, "dir")

    def test_list_directory_of_a_tree_just_under_the_cap_lists_every_entry(self):
        sha = self.huge_directory(10_000)  # 95 bytes of listing each: 950,000 bytes, under DIRECTORY_LIMIT
        listed = gitops.list_directory(self.mirror(), sha, "dir")
        self.assertEqual(len(listed), 10_000)
        self.assertEqual(listed[0], ("blob", f"file-00000-{'x' * 30}"))

    def test_a_commit_that_is_not_forty_lower_case_hex_digits_is_refused_before_git_runs(self):
        mirror = self.mirror()
        bad = ["HEAD", "main", self.first[:12], self.first.upper(), self.first + "0", self.first[:39],
               f"{self.first}~1", f"{self.second}..{self.first}", "-" + self.first[1:], self.first + "\n", "",
               " " + self.first, None]
        readers = (
            lambda sha: gitops.has_commit(mirror, sha),
            lambda sha: gitops.is_ancestor(mirror, sha, self.first),
            lambda sha: gitops.is_ancestor(mirror, self.first, sha),
            lambda sha: gitops.list_directory(mirror, sha, "apps"),
            lambda sha: gitops.read_file(mirror, sha, PLAN_PATH, 100),
        )
        with mock.patch("factory.gitops.subprocess.Popen") as popen:
            for sha in bad:
                for reader in readers:
                    with self.subTest(sha=sha), self.assertRaises(GitError):
                        reader(sha)
            popen.assert_not_called()

    def test_a_path_that_is_not_strict_is_refused_before_git_runs(self):
        mirror = self.mirror()
        bad = ["", "..", "a/../b", "../a", "-a", "a/-b", ":(glob)a", ":a", "a\x00b", "a\\b", "a/*", "a b", "a/", "/a",
               "a//b", "a/./b", ".", "a/b/", "*", "a?", "a[b]", "café", "a\nb", "a/..", None]
        readers = (lambda path: gitops.read_file(mirror, self.first, path, 100),
                   lambda path: gitops.list_directory(mirror, self.first, path))
        with mock.patch("factory.gitops.subprocess.Popen") as popen:
            for path in bad:
                for reader in readers:
                    with self.subTest(path=path), self.assertRaises(GitError):
                        reader(path)
            popen.assert_not_called()

    def test_has_commit_is_false_for_a_commit_the_repository_lacks_and_for_other_objects(self):
        mirror = self.mirror()
        blob = self.upstream.git("rev-parse", f"{self.first}:{PLAN_PATH}")
        self.assertTrue(gitops.has_commit(mirror, self.first))
        self.assertFalse(gitops.has_commit(mirror, SHA_ZERO))
        self.assertFalse(gitops.has_commit(mirror, blob))

    def test_has_commit_raises_when_git_itself_fails(self):
        with self.assertRaises(GitError):
            gitops.has_commit(self.tmp / "no-such-repository", self.first)

    def test_is_ancestor_holds_for_an_ancestor_and_not_for_a_descendant_a_sibling_or_an_unknown_commit(self):
        self.upstream.switch("side", self.first)
        sibling = self.upstream.commit({"apps/demo/side.txt": "s"})
        mirror = self.mirror()
        self.assertTrue(gitops.is_ancestor(mirror, self.first, self.second))
        self.assertTrue(gitops.is_ancestor(mirror, self.first, self.first))
        self.assertFalse(gitops.is_ancestor(mirror, self.second, self.first))
        self.assertFalse(gitops.is_ancestor(mirror, sibling, self.second))
        self.assertFalse(gitops.is_ancestor(mirror, SHA_ZERO, self.second))
        self.assertFalse(gitops.is_ancestor(mirror, self.first, SHA_ZERO))

    def test_is_ancestor_raises_when_git_itself_fails(self):
        with self.assertRaises(GitError):
            gitops.is_ancestor(self.tmp / "no-such-repository", self.first, self.second)

    def test_the_commands_run_without_replace_refs_and_with_the_restricted_environment(self):
        mirror = self.mirror()
        with mock.patch("factory.gitops.subprocess.Popen", wraps=subprocess.Popen) as popen:
            gitops.read_file(mirror, self.first, PLAN_PATH, 1000)
            gitops.list_directory(mirror, self.first, "apps")
            gitops.has_commit(mirror, self.first)
            gitops.is_ancestor(mirror, self.first, self.second)
        self.assertGreaterEqual(len(popen.call_args_list), 5)
        for call in popen.call_args_list:
            self.assertIn("--no-replace-objects", call.args[0])
            self.assertEqual(call.kwargs["env"]["GIT_CONFIG_NOSYSTEM"], "1")

    def test_list_directory_and_read_file_raise_for_a_commit_the_repository_lacks(self):
        mirror = self.mirror()
        with self.assertRaises(GitError):
            gitops.list_directory(mirror, SHA_ZERO, "apps")
        with self.assertRaises(GitError):
            gitops.read_file(mirror, SHA_ZERO, PLAN_PATH, 100)

    def readings(self, mirror: Path, head: str, merge: str, lacking: str) -> list:
        """What every reader answers, or the kind of error it raises, about a head, a merge commit and a lacking commit."""
        def ask(call):
            try:
                return call()
            except GitError as error:
                return type(error)
        return [
            ask(lambda: gitops.has_commit(mirror, head)),
            ask(lambda: gitops.has_commit(mirror, lacking)),
            ask(lambda: gitops.is_ancestor(mirror, merge, head)),
            ask(lambda: gitops.is_ancestor(mirror, lacking, head)),
            ask(lambda: gitops.list_directory(mirror, head, "apps/demo/docs/epics")),
            ask(lambda: gitops.list_directory(mirror, lacking, "apps")),
            ask(lambda: gitops.read_file(mirror, merge, PLAN_PATH, 1000)),
            ask(lambda: gitops.read_file(mirror, head, "apps/demo/other.txt", 1000)),
            ask(lambda: gitops.read_file(mirror, lacking, PLAN_PATH, 1000)),
        ]

    def decoy_commit(self, mirror: Path) -> str:
        """A parentless commit of an empty tree, written into the mirror only."""
        tree = git(f"--git-dir={mirror}", "mktree", input=b"")
        who = {"GIT_AUTHOR_NAME": "A", "GIT_AUTHOR_EMAIL": "a@example.com",
               "GIT_COMMITTER_NAME": "A", "GIT_COMMITTER_EMAIL": "a@example.com"}
        return git(f"--git-dir={mirror}", "commit-tree", tree, "-m", "decoy", **who)

    def replace_ref(self, mirror: Path, original: str, replacement: str) -> None:
        git(f"--git-dir={mirror}", "update-ref", f"refs/replace/{original}", replacement)

    def test_a_replace_ref_for_the_head_of_main_changes_no_answer(self):
        mirror = self.mirror()
        lacking = "1" * 40
        before = self.readings(mirror, self.second, self.first, lacking)
        self.replace_ref(mirror, self.second, self.decoy_commit(mirror))
        self.assertEqual(git(f"--git-dir={mirror}", "ls-tree", self.second), "")  # plain git is fooled
        self.assertEqual(self.readings(mirror, self.second, self.first, lacking), before)
        self.assertEqual(before[4], (("tree", "12-search"),))

    def test_a_replace_ref_for_the_plans_merge_commit_changes_no_answer(self):
        mirror = self.mirror()
        lacking = "1" * 40
        before = self.readings(mirror, self.second, self.first, lacking)
        self.replace_ref(mirror, self.first, self.decoy_commit(mirror))
        self.assertEqual(git(f"--git-dir={mirror}", "ls-tree", self.first), "")  # plain git is fooled
        self.assertEqual(self.readings(mirror, self.second, self.first, lacking), before)
        self.assertEqual(before[2:4], [True, False])
        self.assertEqual(before[6], b"# Plan: One\n")

    def test_a_replace_ref_that_makes_plain_git_accept_a_lacking_commit_changes_no_answer(self):
        mirror = self.mirror()
        lacking = "1" * 40
        before = self.readings(mirror, self.second, self.first, lacking)
        self.replace_ref(mirror, lacking, self.decoy_commit(mirror))
        plain = git(f"--git-dir={mirror}", "rev-parse", "--verify", f"{lacking}^{{commit}}")
        self.assertEqual(plain, lacking)  # plain git is fooled: it finds a commit it does not have
        self.assertEqual(self.readings(mirror, self.second, self.first, lacking), before)
        self.assertEqual((before[1], before[3]), (False, False))
        self.assertEqual(before[5], GitError)
        self.assertEqual(before[8], GitError)

    def test_a_mirror_reader_is_the_four_functions_on_one_repository(self):
        reader = gitops.MirrorReader(self.mirror())
        self.assertTrue(reader.has_commit(self.first))
        self.assertTrue(reader.is_ancestor(self.first, self.second))
        self.assertEqual(reader.list_directory(self.first, "apps/demo/docs/epics"), (("tree", "12-search"),))
        self.assertEqual(reader.read_file(self.first, PLAN_PATH, 100), b"# Plan: One\n")


if __name__ == "__main__":
    unittest.main()
