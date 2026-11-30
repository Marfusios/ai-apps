"""The dispatcher's own git: a mirror of GitHub, a work repository that borrows its objects, and pushes.

Every git command runs isolated from inherited settings and without background maintenance, under a timeout that
holds even when a child of git keeps its pipes open, with its standard error discarded, and with its output read
as it comes so that a caller can cap it.
"""

import base64
import contextlib
import os
import re
import signal
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO

WORK_BRANCH = re.compile(r"factory/[a-z0-9][a-z0-9-]{0,60}")
SHA = re.compile(r"[0-9a-f]{40}")
TIMEOUT_SECONDS = 300
LINGER_SECONDS = 2  # how long the threads of a stopped git may take to end before they are abandoned
ANSWERED_NO = 1  # the exit status of a yes-or-no git command, such as `merge-base --is-ancestor`, for "no"
CHUNK = 65536
PUSH_OUTPUT_LIMIT = 100_000  # bytes of `git push --porcelain` output that are read, far more than a push prints
# Automatic gc and maintenance would start a git that outlives the call and holds its pipes.
NO_MAINTENANCE = ("-c", "gc.auto=0", "-c", "maintenance.auto=false")
NO_REPLACE = "--no-replace-objects"  # a replace ref in pushed content must not change what a read returns
PATH_COMPONENT = re.compile(r"[A-Za-z0-9._-]+")
MAX_PATH_CHARS = 512
ENTRY_LIMIT = 4096  # bytes of the one `ls-tree` line a path can give: a mode, a type, an id and a path
DIRECTORY_LIMIT = 1_000_000  # bytes of a directory listing that are read
NOT_A_COMMIT = 1  # `rev-parse --verify --quiet` exits 1 when the name is no commit, 128 when git itself fails
UNKNOWN_COMMIT = 128  # `merge-base --is-ancestor` exits 128 for a commit the repository lacks, and for a failure
REGULAR_FILE_MODES = ("100644", "100755")
TREE_MODE = "040000"
LISTED_TYPES = ("blob", "tree", "commit")


class GitError(Exception):
    """A git command failed, timed out, was refused or could not start.

    It names the command and how it ended, never its arguments, output or environment, which can hold a URL, a host
    path or a token. `ending` is git's exit status, or the words for how it ended otherwise; `status` is the exit
    status, None when git did not exit on its own (a timeout, too much output) or never ran.
    """

    def __init__(self, subcommand: str, ending: int | str) -> None:
        self.subcommand = subcommand
        self.status: int | None = ending if isinstance(ending, int) else None
        super().__init__(f"git {subcommand} failed: {f'exit status {ending}' if isinstance(ending, int) else ending}")


class PushRefused(GitError):
    """A push failed because the remote, or git, rejected the ref; a failure in transit is a plain GitError."""


class GitOutputTooLarge(GitError):
    """A git command printed more than its caller allowed, and was stopped there."""

    def __init__(self, subcommand: str, limit: int) -> None:
        super().__init__(subcommand, f"more than {limit} bytes of output")


def _subcommand(args: tuple[str, ...]) -> str:
    """The git command's name, past the `-c name=value` pairs and the global options that may come before it."""
    index = 0
    while index < len(args) and args[index] in ("-c", NO_REPLACE):
        index += 2 if args[index] == "-c" else 1
    return args[index] if index < len(args) else ""


def _environment(token: str | None) -> dict[str, str]:
    """The dispatcher's environment without any git setting it inherited.

    No GIT_ variable, no system or global configuration and no prompt reach git. A token travels only as an HTTP
    header in environment configuration, never on the command line.
    """
    env = {name: value for name, value in os.environ.items() if not name.upper().startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    if token is not None:
        credentials = base64.b64encode(f"x-access-token:{token}".encode("utf-8")).decode("ascii")
        env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.extraHeader",
                   GIT_CONFIG_VALUE_0=f"Authorization: Basic {credentials}")
    return env


class _Output:
    """Git's standard output, collected up to a limit by a thread that alone reads and closes the pipe."""

    def __init__(self, stream: BinaryIO, limit: int | None, keep_prefix: bool = False) -> None:
        self._stream = stream
        self._limit = limit
        self._keep_prefix = keep_prefix  # past the limit, keep the output up to it instead of none of it
        self._chunks: list[bytes] = []
        self._size = 0
        self.too_large = False
        self.broken = False

    def collect(self) -> None:
        try:
            while chunk := self._stream.read(CHUNK):
                self._size += len(chunk)
                if self._limit is not None and self._size > self._limit:
                    if self._keep_prefix:
                        self._chunks.append(chunk[:self._limit - (self._size - len(chunk))])
                    self.too_large = True
                    return
                self._chunks.append(chunk)
        except OSError:
            self.broken = True
        finally:
            # Closing our end breaks git's: a git that cannot be killed, such as the real git behind Git for
            # Windows' launcher, then fails on its next write instead of filling the pipe and waiting forever.
            self._stream.close()

    @property
    def data(self) -> bytes:
        return b"".join(self._chunks)


def _feed(stream: BinaryIO, data: bytes) -> None:
    """Write git's input, then close it so that git sees its end; the thread doing this alone closes the pipe."""
    view = memoryview(data)
    try:
        while view:
            view = view[stream.write(view):]
    except OSError:
        pass  # git stopped reading: it finished early, failed or was stopped, and its exit status says which
    finally:
        stream.close()


def _start(target: Callable[..., None], *args: object) -> threading.Thread:
    thread = threading.Thread(target=target, args=args, daemon=True)  # a stuck one must not keep the program up
    thread.start()
    return thread


def _exits_by(process: subprocess.Popen, deadline: float) -> bool:
    try:
        process.wait(max(deadline - time.monotonic(), 0))
    except subprocess.TimeoutExpired:
        return False
    return True


def _kill(process: subprocess.Popen) -> None:
    """Kill git and, on POSIX, every process in its session, since a child of git can hold its pipes open."""
    if os.name == "posix":
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
    else:
        process.kill()


def _run(argv: list[str], env: dict[str, str], input: bytes | None, timeout: int,
         limit: int | None, keep_prefix: bool = False) -> tuple[int | None, bytes | None]:
    """Run git and return its exit status and output.

    When git printed more than `limit` it was killed and has no status of its own: the status is then None, which
    no exit of a process is, and the output is None too, or with `keep_prefix` its first `limit` bytes.

    Threads read git's output and write its input, each the only user of its pipe. On an overflow or at the
    timeout git is killed, and the threads then have LINGER_SECONDS to end before they are abandoned, so a
    descendant of git that keeps a pipe open cannot keep the call waiting.
    """
    deadline = time.monotonic() + timeout
    with subprocess.Popen(argv, bufsize=0, stdin=subprocess.DEVNULL if input is None else subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env,
                          start_new_session=os.name == "posix") as process:
        output = _Output(process.stdout, limit, keep_prefix)
        threads = [_start(output.collect)]
        if input is not None:
            threads.append(_start(_feed, process.stdin, input))
        process.stdout = process.stdin = None  # the threads close these; Popen must not close them under the threads
        threads[0].join(timeout)
        exited = not threads[0].is_alive() and not output.too_large and _exits_by(process, deadline)
        if not exited:
            _kill(process)
        linger = time.monotonic() + LINGER_SECONDS
        for thread in threads:
            thread.join(max(linger - time.monotonic(), 0))
    if output.too_large:
        return None, output.data if keep_prefix else None
    if not exited:
        raise subprocess.TimeoutExpired(argv, timeout)
    if output.broken:
        raise OSError("git's output could not be read")
    return process.returncode, output.data


def run_git_status(
    repo: Path | None, *args: str, token: str | None = None, input: bytes | None = None,
    timeout: int = TIMEOUT_SECONDS, max_output: int | None = None,
) -> tuple[int, bytes]:
    """Run git on `repo` and return its exit status and standard output, whatever the status is.

    `repo` is passed as --git-dir, so git never looks for a repository. Standard error is discarded, since nothing
    of it may reach an error message. With `max_output`, git is stopped as soon as it prints more than that many
    bytes, and GitOutputTooLarge is raised, so a caller can bound what a hostile repository makes it hold. A timeout
    or a git that cannot run raises GitError; a failed command does not, so the caller must look at the status.
    """
    argv = ["git", *([f"--git-dir={repo}"] if repo is not None else []), *NO_MAINTENANCE, *args]
    subcommand = _subcommand(args)
    try:
        status, output = _run(argv, _environment(token), input, timeout, max_output)
    except subprocess.TimeoutExpired:
        raise GitError(subcommand, "timeout") from None
    except OSError as error:
        raise GitError(subcommand, type(error).__name__) from None
    if output is None:
        raise GitOutputTooLarge(subcommand, max_output)
    return status, output


def run_git(
    repo: Path | None, *args: str, token: str | None = None, input: bytes | None = None,
    timeout: int = TIMEOUT_SECONDS, max_output: int | None = None,
) -> bytes:
    """Run git on `repo` and return its standard output; a command that fails raises GitError, which keeps no output."""
    status, output = run_git_status(repo, *args, token=token, input=input, timeout=timeout, max_output=max_output)
    if status != 0:
        raise GitError(_subcommand(args), status)
    return output


def _ensure_bare(repo: Path) -> None:
    if not (repo / "HEAD").is_file():
        run_git(repo, "init", "--bare", "--quiet")


def ensure_mirror(mirror: Path, url: str, token: str) -> None:
    """Create the mirror when it is missing and bring every branch up to date with `url`."""
    _ensure_bare(mirror)
    run_git(mirror, "symbolic-ref", "HEAD", "refs/heads/main")
    run_git(mirror, "fetch", "--prune", "--", url, "+refs/heads/*:refs/heads/*", token=token)


def ensure_workrepo(workrepo: Path, mirror: Path) -> None:
    """Create the bare repository that bundles are fetched into; it reads the mirror's objects, not its refs."""
    _ensure_bare(workrepo)
    alternates = workrepo / "objects" / "info" / "alternates"
    # newline="\n": git would read a Windows line ending as part of the path
    alternates.write_text((mirror / "objects").absolute().as_posix() + "\n", encoding="utf-8", newline="\n")


def resolve(repo: Path, ref: str) -> str | None:
    """The commit a ref names, or None when it names none."""
    try:
        output = run_git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}")
    except GitError as error:
        if error.status == ANSWERED_NO:
            return None
        raise
    return output.decode("ascii").strip()


def push(workrepo: Path, url: str, token: str, sha: str, branch: str) -> None:
    """Point a factory branch at `sha`. Only a fast-forward can succeed: there is no force flag and no `+`."""
    is_factory_branch = isinstance(branch, str) and WORK_BRANCH.fullmatch(branch)
    is_commit = isinstance(sha, str) and SHA.fullmatch(sha)
    if not (is_factory_branch and is_commit):
        raise GitError("push", "refused: only a commit pushed to a factory branch is allowed")
    status, output = run_git_status(workrepo, "push", "--porcelain", "--", url, f"{sha}:refs/heads/{branch}",
                                    token=token, max_output=PUSH_OUTPUT_LIMIT)
    if status == 0:
        return
    # A rejected ref has its own porcelain line, flagged "!". Without one the push failed in transit (a server
    # error, a dropped connection) or at signing in, and trying again can succeed.
    if any(line.startswith("!	") for line in output.decode("utf-8", "replace").splitlines()):
        raise PushRefused("push", status)
    raise GitError("push", status)


# Reading the mirror as data. What is in a commit is whatever was pushed to GitHub, so these readers run only
# plumbing that prints stored objects (`rev-parse`, `merge-base`, `ls-tree`, `cat-file blob`): none of them checks
# anything out, runs a hook, or applies a filter, a textconv or an external diff, which belong to porcelain such as
# `diff` and `checkout` and to `cat-file --filters` and `--textconv`, never used here. `.gitattributes` in the
# content is therefore never read. A replace ref could change what an id returns, and it comes with the content,
# so every command runs with `--no-replace-objects`. A commit is taken only as 40 lower-case hex digits and a path
# only in a strict form, both refused before git runs, so neither can be read as an option, a revision expression
# or a pathspec with magic.


def _checked_commit(sha: object) -> str:
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise GitError("read", "refused: a commit must be 40 lower-case hexadecimal digits")
    return sha


def _is_component(name: str) -> bool:
    """One path component: letters, digits, dots, hyphens and underscores, not led by `-`, not made only of dots."""
    return bool(PATH_COMPONENT.fullmatch(name)) and not name.startswith("-") and bool(name.strip("."))


def _checked_path(path: object) -> str:
    """A path of letters, digits, dots, hyphens and underscores in components, none made only of dots or led by `-`."""
    components = path.split("/") if isinstance(path, str) and len(path) <= MAX_PATH_CHARS else [""]
    for component in components:
        if not _is_component(component):
            raise GitError("read", "refused: a path must be components of letters, digits, dots, hyphens and underscores")
    return path


def _plumbing(repo: Path, *args: str, max_output: int | None = None) -> tuple[int, bytes]:
    return run_git_status(repo, NO_REPLACE, *args, max_output=max_output)


def has_commit(repo: Path, sha: str) -> bool:
    """Whether the repository holds that commit. A missing object and one that is no commit both answer False.

    The answer comes from the exit status of `rev-parse --verify --quiet`: 0 for a commit, 1 for none, and any other
    status (128 for a missing repository, say) is a failure that raises GitError. The wording of git's complaint,
    which depends on its locale and version, is never read.
    """
    status, _ = _plumbing(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{_checked_commit(sha)}^{{commit}}")
    if status == 0:
        return True
    if status == NOT_A_COMMIT:
        return False
    raise GitError("rev-parse", status)


def is_ancestor(repo: Path, ancestor: str, descendant: str) -> bool:
    """Whether `ancestor` is `descendant` or lies in its history; False too when the repository lacks either commit.

    `merge-base --is-ancestor` exits 0 for yes and 1 for no. It exits 128 both for an unknown commit and for a
    failure, so on 128 `has_commit` tells them apart by its own exit status: a lacking commit is "no", and a
    repository that cannot be read raises GitError there.
    """
    first, second = _checked_commit(ancestor), _checked_commit(descendant)
    status, _ = _plumbing(repo, "merge-base", "--is-ancestor", first, second)
    if status == 0:
        return True
    if status == ANSWERED_NO:
        return False
    if status == UNKNOWN_COMMIT and not (has_commit(repo, first) and has_commit(repo, second)):
        return False
    raise GitError("merge-base", status)


def _entry(repo: Path, commit: str, path: str) -> tuple[str, str, str] | None:
    """The mode, type and id of the one tree entry at `path`, from a single `ls-tree` answer; None when there is none.

    The record read must be the path asked for: an entry whose name differs from it is no entry.
    """
    status, output = _plumbing(repo, "ls-tree", "-z", _checked_commit(commit), "--", _checked_path(path),
                               max_output=ENTRY_LIMIT)
    if status != 0:
        raise GitError("ls-tree", status)
    records = [record for record in output.split(b"\0") if record]
    if not records:
        return None
    parsed = _parse_entry(records[0]) if len(records) == 1 else None
    if parsed is None:
        raise GitError("ls-tree", "output of an unexpected form")
    mode, kind, oid, name = parsed
    return (mode, kind, oid) if name == path else None


def _parse_entry(record: bytes) -> tuple[str, str, str, str] | None:
    head, tab, name = record.partition(b"\t")
    fields = head.decode("ascii", "replace").split(" ")
    if not tab or len(fields) != 3 or not SHA.fullmatch(fields[2]):
        return None
    try:
        return fields[0], fields[1], fields[2], name.decode("utf-8")
    except UnicodeDecodeError:
        return fields[0], fields[1], fields[2], ""


def list_directory(repo: Path, commit: str, path: str) -> tuple[tuple[str, str], ...] | None:
    """The `(type, name)` of each entry of the tree at `path` in `commit`, as git prints them (`blob`, `tree`,
    `commit`); None when that path is no tree there (a file, a link, a submodule or nothing). A commit the
    repository lacks raises GitError, not None: a caller checks `has_commit` or `visible` first.

    A name that is not a strict path component is left out, since no later path could use it. The listing is read
    under a cap of DIRECTORY_LIMIT bytes, and more raises GitOutputTooLarge; a failure of git raises GitError.
    """
    entry = _entry(repo, commit, path)
    if entry is None or entry[0] != TREE_MODE or entry[1] != "tree":
        return None
    status, output = _plumbing(repo, "ls-tree", "-z", entry[2], max_output=DIRECTORY_LIMIT)
    if status != 0:
        raise GitError("ls-tree", status)
    listed = []
    for record in output.split(b"\0"):
        parsed = _parse_entry(record) if record else None
        if parsed is not None and parsed[1] in LISTED_TYPES and _is_component(parsed[3]):
            listed.append((parsed[1], parsed[3]))
    return tuple(listed)


def read_file(repo: Path, commit: str, path: str, limit: int) -> bytes | None:
    """The bytes of the regular file at `path` in `commit`; None when there is none, or the entry is a link, a tree
    or a submodule (a link's content is only a path, which must never be followed). A commit the repository lacks
    raises GitError, not None: a caller checks `has_commit` or `visible` first.

    The entry's mode and blob id come from one `ls-tree` answer and that blob is read by its id, so the type that
    was checked is the object that is read. The read is capped at `limit` bytes: git is stopped at the first byte
    past it and GitOutputTooLarge is raised, so a huge blob is never held.
    """
    entry = _entry(repo, commit, path)
    if entry is None or entry[0] not in REGULAR_FILE_MODES or entry[1] != "blob":
        return None
    status, data = _plumbing(repo, "cat-file", "blob", entry[2], max_output=limit)
    if status != 0:
        raise GitError("cat-file", status)
    return data


def read_blob_prefix(repo: Path, blob: str, length: int) -> bytes:
    """The first `length` bytes of the blob with that id, or the whole of a shorter one.

    Git is stopped as soon as it has printed more than that: this process holds the prefix alone and takes at most
    one read of the pipe, CHUNK bytes, past it. What git itself does to produce those bytes, such as rebuilding
    a packed blob, is not bounded here. A git that fails only after it has printed more than the prefix is not
    noticed, since it is stopped at that point: the bytes it printed are returned.

    The id must be the blob's own: git would also print the blob that an annotated tag names, so the object's type
    is asked first. An id of another form, one the repository lacks, one that names no blob, a length that is no
    count, and a git that fails or dies all raise GitError.
    """
    if not isinstance(length, int) or isinstance(length, bool) or length < 0:
        raise GitError("read", "refused: a length must be a whole number that is not negative")
    kind_status, kind = _plumbing(repo, "cat-file", "-t", _checked_commit(blob), max_output=ENTRY_LIMIT)
    if kind_status != 0 or kind.strip() != b"blob":
        raise GitError("cat-file", kind_status or "refused: the id names no blob")
    argv = ["git", f"--git-dir={repo}", *NO_MAINTENANCE, NO_REPLACE, "cat-file", "blob", blob]
    try:
        status, output = _run(argv, _environment(None), None, TIMEOUT_SECONDS, length, keep_prefix=True)
    except subprocess.TimeoutExpired:
        raise GitError("cat-file", "timeout") from None
    except OSError as error:
        raise GitError("cat-file", type(error).__name__) from None
    if status not in (0, None):  # None: stopped at the limit, with the prefix read
        raise GitError("cat-file", status)
    return output


class MirrorReader:
    """The four readers on one repository, which is what `factory.epics.Mirror` asks for."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def has_commit(self, sha: str) -> bool:
        return has_commit(self.path, sha)

    def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        return is_ancestor(self.path, ancestor, descendant)

    def list_directory(self, commit: str, path: str) -> tuple[tuple[str, str], ...] | None:
        return list_directory(self.path, commit, path)

    def read_file(self, commit: str, path: str, limit: int) -> bytes | None:
        return read_file(self.path, commit, path, limit)
