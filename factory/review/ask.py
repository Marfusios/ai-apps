"""Ask the review model about a pull request: gather the change from git objects and send it in one API request.

Nothing of the pull request is run, and only git objects are read. The changed files come from one listing of two
commits and are read as blobs by their ids, so a file name never reaches git as a path and a link is never
followed; the standards and the epic documents are read at the base commit through the factory's strict readers.
No replace ref changes what is read, and attributes come from the empty tree, not from the directory git runs in.
Git older than 2.43 does not know that setting and would read a `.gitattributes` there, so run this module in a
checkout of the base commit, as the workflow does, and never in one that holds the pull request's files.

The answer is written as the model gave it: `factory.review.report` checks it.
"""

import argparse
import contextlib
import functools
import http.client
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from factory import gitops
from factory.github_api import NoRedirect
from factory.review import report

API_URL = "https://api.openai.com/v1/responses"
TIMEOUT_SECONDS = 600  # one answer may take minutes of reasoning; past this the other model is asked
ATTEMPTS = 2  # per model: a busy or broken server is asked once more
# All attempts with one model. The workflow's step must leave room for two models: a test holds the two together.
MODEL_SECONDS = 660
MIN_ATTEMPT_SECONDS = 60  # a second attempt with less time than this is not worth making
RETRIED = frozenset({429, 500, 502, 503, 504})
RETRY_SECONDS = 10
MAX_RETRY_SECONDS = 60
MAX_RESPONSE_BYTES = 2_000_000
MAX_ERROR_BYTES = 20_000
MAX_REASON = 300  # characters of the server's own words that reach the log
MAX_OUTPUT_TOKENS = 64_000  # reasoning included; the largest valid answer is about a third of it
MAX_ANSWER_BYTES = 100_000  # what the workflow passes on from this job to the report: a test holds the two together

# What one request may hold, in characters as they are sent. A change past its limit gets no review at all, so that
# a verdict never stands for a diff or a new file that was cut for its size. A deleted file is given by its name
# alone, and what is context is left out instead, and named to the model.
MAX_FILES = 300
# The sections of the changed files together, each whole as it is sent, with the line that marks it and names its
# file: a name may be written out far longer than it is, and what bounds these lines bounds the other places that
# write the same names.
MAX_CHANGE = 400_000
MAX_FILE = 100_000  # the text of one modified file given whole, with its line numbers
MAX_CONTENTS = 300_000  # those texts of the modified files given whole, together
UTF8_BYTES = 4  # the most that one character takes
MAX_EPIC_DOCUMENTS = 100_000
MAX_STANDARD = 200_000  # one standards file
MAX_DESCRIPTION = 60_000
MAX_TITLE = 300
MAX_COMMITS = 200
MAX_MESSAGES_BYTES = 100_000
MAX_LISTING_BYTES = 1_000_000
MAX_LINK_BYTES = 1000

HERE = Path(__file__).parent
PROMPTS = {"code": "code.md", "document": "document.md"}
DOCUMENT_BRANCH = re.compile(r"factory/(?:design|plan)-[0-9]+")
EPIC_PATH = re.compile(r"apps/[^/]+/docs/epics/.+")
APP = re.compile(r"apps/([a-z0-9][a-z0-9-]{0,62})/")
EPIC_DIRECTORY = re.compile(r"([0-9]{1,9})-[a-z0-9][a-z0-9-]*")
EPIC_DOCUMENTS = ("DESIGN.md", "PLAN.md")
STANDARDS = ("AGENTS.md", "docs/engineering.md")  # of the whole repository; each touched app adds its own
LOCKFILES = frozenset({
    "pnpm-lock.yaml", "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "bun.lock", "uv.lock", "poetry.lock",
    "Pipfile.lock", "Cargo.lock", "go.sum", "composer.lock", "Gemfile.lock", "packages.lock.json",
})
LINK_MODE = "120000"
SUBMODULE_MODE = "160000"
BINARY_PREFIX = 8000  # git's own rule: a NUL byte in a file's first 8,000 bytes makes it binary
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"  # git knows the empty tree without storing it
# Git takes the directory it runs in for the work tree and reads `.gitattributes` there even for two blobs.
# Attributes are read from the empty tree instead (git 2.43 and later). What is text and what is binary is not
# left to attributes in any case: the request reads each file's start itself and asks git for a diff of text.
NO_ATTRIBUTES = ("-c", f"attr.tree={EMPTY_TREE}")
LONE_SURROGATE = re.compile(f"[{chr(0xD800)}-{chr(0xDFFF)}]")
NO_COMMON_COMMIT = 1  # the exit status of `merge-base` for two commits that share none
RAW_ENTRY = re.compile(rb":([0-7]{6}) ([0-7]{6}) ([0-9a-f]{40}) ([0-9a-f]{40}) ([ADMT])")
HAPPENED = {"A": "added", "M": "changed", "T": "changed"}
MODEL = re.compile(r"[A-Za-z0-9._:-]{1,100}")
EFFORT = re.compile(r"[a-z]{1,12}")
WORD = re.compile(r"[A-Za-z0-9_.-]{1,60}")
TOO_LARGE = "for its size"

DEFAULT_OPENER = urllib.request.build_opener(NoRedirect).open


class NoAnswer(Exception):
    """Why the review model gave no answer, in words that may stand in a public log."""


@dataclass(frozen=True)
class PullRequest:
    number: int
    base: str
    head: str
    head_ref: str
    title: str
    body: str


@dataclass(frozen=True)
class Change:
    """One changed path: what happened to it, and its mode and blob on each side (zeros where there is none).

    A byte of the path that is no UTF-8 stands in `path` as a lone surrogate, as Python's `surrogateescape` has it,
    so that every name stays its own. Such a path is only ever shown through `_quoted`, which writes it in ASCII.
    """

    status: str
    path: str
    old_mode: str
    new_mode: str
    old: str
    new: str


@dataclass(frozen=True)
class Material:
    kind: str  # "code" or "document": which prompt the change is reviewed with
    files: int
    text: str


def read_event(path: Path) -> PullRequest:
    """The pull request of a `pull_request` event file as the runner wrote it; every text in it is untrusted."""
    try:
        pull = json.loads(Path(path).read_text(encoding="utf-8"))["pull_request"]
        found = PullRequest(number=pull["number"], base=pull["base"]["sha"], head=pull["head"]["sha"],
                            head_ref=pull["head"]["ref"], title=pull["title"], body=pull["body"] or "")
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        raise NoAnswer("the event file holds no pull request") from None
    texts = (found.base, found.head, found.head_ref, found.title, found.body)
    plain_number = isinstance(found.number, int) and not isinstance(found.number, bool)
    if not plain_number or not all(isinstance(text, str) for text in texts):
        raise NoAnswer("the event file holds no pull request")
    if not gitops.SHA.fullmatch(found.base) or not gitops.SHA.fullmatch(found.head):
        raise NoAnswer("the event file names a commit of another form")
    return found


def kind_of(head_ref: str, paths: Sequence[str]) -> str:
    """`document` for a design or a plan branch whatever it touches, and for a change to epic documents only.

    The branch decides before the paths because a design also updates the app's own files; a label could not
    decide, since the bot labels a pull request only after it has opened it.
    """
    only_documents = bool(paths) and all(EPIC_PATH.fullmatch(path) for path in paths)
    return "document" if DOCUMENT_BRANCH.fullmatch(head_ref) or only_documents else "code"


def _git(repo: Path, *args: str, max_output: int) -> bytes:
    """Run git on the repository's objects alone: neither a replace ref nor an attributes file changes what is read."""
    return gitops.run_git(repo, gitops.NO_REPLACE, *NO_ATTRIBUTES, *args, max_output=max_output)


def _merge_base(repo: Path, base: str, head: str) -> str:
    status, output = gitops.run_git_status(repo, gitops.NO_REPLACE, "merge-base", base, head, max_output=100)
    if status == NO_COMMON_COMMIT:
        raise NoAnswer("the pull request and its base branch share no commit")
    found = output.decode("ascii", "replace").strip()
    if status != 0 or not gitops.SHA.fullmatch(found):
        raise gitops.GitError("merge-base", status or "output of an unexpected form")
    return found


def _changes(repo: Path, merge_base: str, head: str) -> list[Change]:
    try:
        listing = _git(repo, "diff", "--raw", "-z", "--no-renames", "--no-abbrev", merge_base, head,
                       max_output=MAX_LISTING_BYTES)
    except gitops.GitOutputTooLarge:
        raise NoAnswer("the list of changed files is longer than the review reads") from None
    fields = listing.split(b"\0")[:-1]  # every record ends with a NUL
    found = []
    for header, path in zip(fields[::2], fields[1::2], strict=False):
        entry = RAW_ENTRY.fullmatch(header)
        if entry is None:
            raise NoAnswer("git listed the change in a form the review does not know")
        old_mode, new_mode, old, new, status = (group.decode("ascii") for group in entry.groups())
        found.append(Change(status, path.decode("utf-8", "surrogateescape"), old_mode, new_mode, old, new))
    if len(fields) % 2:
        raise NoAnswer("git listed the change in a form the review does not know")
    return found


def _blob(repo: Path, sha: str, limit: int) -> bytes | None:
    """The blob's bytes, None when it holds more than `limit`."""
    try:
        return _git(repo, "cat-file", "blob", sha, max_output=limit)
    except gitops.GitOutputTooLarge:
        return None


def _is_binary(data: bytes) -> bool:
    return b"\0" in data[:BINARY_PREFIX]


def _starts_binary(repo: Path, sha: str) -> bool:
    """Whether the blob is binary by git's own rule, told from its first bytes alone, whatever its size.

    Only that start is taken from git. Git's word on a pair of blobs is not asked: it is about either side, and it
    calls a text file past `core.bigFileThreshold` binary too.
    """
    return _is_binary(gitops.read_blob_prefix(repo, sha, BINARY_PREFIX))


def _decoded(data: bytes) -> str:
    """The bytes as text. A NUL byte past the start leaves a file text, and is given as the replacement character."""
    return data.decode("utf-8", "replace").replace("\0", "�")


def _numbered(text: str) -> str:
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    return "\n".join(f"{number}| {line.removesuffix(chr(13))}" for number, line in enumerate(lines, 1)) or "(empty)"


def _quoted(path: str) -> str:
    """The path as a JSON string, so that no file name can start a line or a section.

    A byte of the name that is no UTF-8 is written as the escape of the surrogate that stands for it, `\\udcff`
    for the byte ff. No valid name reads like that, since a backslash of its own is written as two.
    """
    quoted = json.dumps(path, ensure_ascii=False)
    return LONE_SURROGATE.sub(lambda found: f"\\u{ord(found.group()):04x}", quoted)


def _too_large() -> NoAnswer:
    return NoAnswer(f"the change is larger than the review reads: the sections of its changed files come to more than "
                    f"{MAX_CHANGE:,} characters, or a diff or a new file alone to more than {MAX_CHANGE:,} bytes")


def _hunks(repo: Path, change: Change) -> str:
    """The hunks of a diff of two text blobs, without git's header lines, which name only the two blob ids.

    The caller has seen that both blobs are text, so git is told to take them for text: neither an attribute nor
    a file's size then makes git call one binary and give no hunk.
    """
    try:
        diff = _git(repo, "diff", "--text", "--no-color", "--no-ext-diff", "--no-textconv", "--unified=5",
                    change.old, change.new, max_output=MAX_CHANGE)
    except gitops.GitOutputTooLarge:
        raise _too_large() from None
    lines = _decoded(diff).split("\n")
    first = next((index for index, line in enumerate(lines) if line.startswith("@@")), None)
    if first is None:  # two blobs that differ always give a hunk; an empty change must not pass for one that was read
        raise gitops.GitError("diff", "output of an unexpected form")
    return "\n".join(lines[first:]).rstrip("\n")


@dataclass(frozen=True)
class _Shown:
    """How one change is given: its section and, for a modified text file, the whole file as context.

    `context` says that the whole file is wanted; `whole` is then its text with line numbers, as it is sent, and
    None when that text is over the limit of one file.
    """

    title: str
    body: str
    context: bool = False
    whole: str | None = None


def _unshown(change: Change, repo: Path) -> str | None:
    """The one sentence for an entry whose content is not given, None for a file that is shown."""
    happened = HAPPENED[change.status]
    if change.new_mode == LINK_MODE:
        target = _blob(repo, change.new, MAX_LINK_BYTES)
        shown = target is not None  # written like a changed path, so that a target reads like the file it names
        named = _quoted(target.decode("utf-8", "surrogateescape")) if shown else "a target too long to show"
        return f"A symbolic link, {happened}, to {named}; the review does not follow it."
    if change.new_mode == SUBMODULE_MODE:
        return f"A submodule, {happened}, at commit {change.new}; its content is not shown."
    if PurePosixPath(change.path).name in LOCKFILES:
        return f"A lockfile, {happened}; its content is not shown."
    return None


def _whole(repo: Path, sha: str) -> str | None:
    """A modified file's text with line numbers, as it is sent; None when that is more than one file may take.

    The limit is of characters, so the read allows for the bytes that so many characters can take in UTF-8. A text
    past the limit is dropped here and not kept for a choice it cannot win.
    """
    data = _blob(repo, sha, MAX_FILE * UTF8_BYTES)
    numbered = None if data is None else _numbered(_decoded(data))
    return None if numbered is None or len(numbered) > MAX_FILE else numbered


def _show(repo: Path, change: Change) -> _Shown:
    path = _quoted(change.path)
    if change.status == "D":
        return _Shown(f"deleted file {path}", "The file was removed.")
    sentence = _unshown(change, repo)
    if sentence is not None:
        return _Shown(f"change to {path}", sentence)
    if change.old == change.new and change.old_mode in gitops.REGULAR_FILE_MODES:
        # Only between two regular files does the same blob mean that the mode alone changed: a link's target is a
        # blob too, and the file that holds the same bytes is new content to be read.
        return _Shown(f"change to {path}", f"The mode changed from {change.old_mode} to {change.new_mode}.")
    if _starts_binary(repo, change.new):  # asked of the file itself, before anything is asked of git about the pair
        return _Shown(f"change to {path}", f"A binary file, {HAPPENED[change.status]}; its content is not shown.")
    was_file = change.old_mode in gitops.REGULAR_FILE_MODES
    if was_file and not _starts_binary(repo, change.old):
        mode_changed = change.old_mode != change.new_mode
        mode = f"The mode changed from {change.old_mode} to {change.new_mode}.\n" if mode_changed else ""
        hunks = mode + _hunks(repo, change)
        return _Shown(f"change to {path}", hunks, context=True, whole=_whole(repo, change.new))
    # There is no text before to compare with, so the new content is the change and is given whole.
    data = _blob(repo, change.new, MAX_CHANGE)
    if data is None:
        raise _too_large()
    whole = _numbered(_decoded(data))
    if change.status == "A":
        return _Shown(f"added file {path}, with line numbers", whole)
    before = "A binary file before and text now" if was_file else "A regular file now"
    return _Shown(f"change to {path}", f"{before}, given whole with line numbers:\n{whole}")


def _apps(paths: Sequence[str]) -> list[str]:
    return sorted({found.group(1) for found in map(APP.match, paths) if found})


def _epic_documents(repo: Path, base: str, apps: Sequence[str], paths: Sequence[str]) -> list[str]:
    """The designs and plans of the touched apps at the base.

    The epics the change touches come first, whichever app they are in; then each app's other epics, the newest
    first. The order matters because the documents share one limit of size.
    """
    epics = []  # (untouched, the app's place, minus the epic's number, the epic's directory)
    for place, app in enumerate(apps):
        root = f"apps/{app}/docs/epics"
        for kind, name in gitops.list_directory(repo, base, root) or ():
            number = EPIC_DIRECTORY.fullmatch(name) if kind == "tree" else None
            if number is not None:
                untouched = not any(path.startswith(f"{root}/{name}/") for path in paths)
                epics.append((untouched, place, -int(number.group(1)), f"{root}/{name}"))
    found = []
    for *_, directory in sorted(epics):
        files = {name for kind, name in gitops.list_directory(repo, base, directory) or () if kind == "blob"}
        found += [f"{directory}/{name}" for name in EPIC_DOCUMENTS if name in files]
    return found


def _read_at(repo: Path, commit: str, path: str, limit: int) -> str | None:
    """The text of the regular file at a plain path; None when there is none or it is binary."""
    data = gitops.read_file(repo, commit, path, limit)
    return None if data is None or _is_binary(data) else _decoded(data)


def _section(token: str, title: str, body: str) -> str:
    """One section as it is sent: the empty line after the section before it, the line that marks it, and its body.

    The material is these texts one after another, so the length of one is what its section takes of a request.
    """
    return f"\n===== {token} {title} =====\n{body.rstrip(chr(10))}\n"


class _Sections:
    """The material being put together: its sections in order, and what was left out for its size."""

    def __init__(self, token: str) -> None:
        self._token = token
        self._parts: list[str] = []
        self.left_out: list[str] = []

    def add(self, title: str, body: str) -> None:
        self._parts.append(_section(self._token, title, body))

    def leave_out(self, path: str, what: str) -> None:
        self.left_out.append(f"{_quoted(path)}: {what}, {TOO_LARGE}")

    def text(self) -> str:
        if self.left_out:
            self.add("not shown", "\n".join(self.left_out))
        return "".join(self._parts).removeprefix("\n")  # nothing comes before the first section


def _pull_request_text(pull: PullRequest) -> str:
    title = " ".join(pull.title.split())[:MAX_TITLE]
    body = pull.body.strip() or "(no description)"
    if len(body) > MAX_DESCRIPTION:
        body = f"{body[:MAX_DESCRIPTION]}\n(the description is cut here)"
    return f"Number: {pull.number}\nTitle: {title}\n\n{body}"


def _messages(repo: Path, merge_base: str, head: str) -> str:
    """The commit messages, the oldest first; past the limit the newest are kept and the cut is said."""
    try:  # git takes the newest commits first and only then reverses them; one more than the limit shows a cut
        log = _git(repo, "log", "--reverse", "--format=%B%x00", f"--max-count={MAX_COMMITS + 1}",
                   f"{merge_base}..{head}", max_output=MAX_MESSAGES_BYTES)
    except gitops.GitOutputTooLarge:
        return "(too long to show)"
    records = [_decoded(record).strip() for record in log.split(b"\0")[:-1]]  # every message ends with a NUL
    messages = "\n\n".join(message for message in records[-MAX_COMMITS:] if message) or "(none)"
    return f"(older messages are not shown)\n\n{messages}" if len(records) > MAX_COMMITS else messages


def _add_standards(sections: _Sections, repo: Path, base: str, kind: str, apps: Sequence[str]) -> None:
    paths = [*STANDARDS, *(f"apps/{app}/AGENTS.md" for app in apps)]
    for path in [*paths, "factory/PLAN_FORMAT.md"] if kind == "document" else paths:
        try:
            text = _read_at(repo, base, path, MAX_STANDARD)
        except gitops.GitOutputTooLarge:
            sections.leave_out(path, "a standards file")
            continue
        if text is not None:
            sections.add(f"standards at the base commit: {path}", text)


def _add_epic_documents(sections: _Sections, repo: Path, base: str, documents: Sequence[str]) -> None:
    """Add the documents in their order while they fit; from the first that does not, the rest are left out."""
    room = MAX_EPIC_DOCUMENTS
    for index, path in enumerate(documents):
        try:
            text = _read_at(repo, base, path, room)
        except gitops.GitOutputTooLarge:
            for later in documents[index:]:
                sections.leave_out(later, "an epic document")
            return
        if text is not None:
            room -= len(text)
            sections.add(f"epic document at the base commit: {path}", text)


def _add_whole_files(sections: _Sections, shown: Sequence[tuple[Change, _Shown]]) -> None:
    """Add the modified files whole, the smallest first while they fit, in the order of the listing.

    A file's size is that of its text as it is sent: line numbers make a file of short lines several times longer.
    """
    candidates = sorted((len(given.whole), index) for index, (_, given) in enumerate(shown) if given.whole is not None)
    room = MAX_CONTENTS
    kept = set()
    for size, index in candidates:
        if size <= room:
            room -= size
            kept.add(index)
    for index, (change, given) in enumerate(shown):
        if index in kept:
            sections.add(f"file {_quoted(change.path)} at the head commit, with line numbers", given.whole)
        elif given.context:
            sections.leave_out(change.path, "the whole file at the head commit")


def _shown_changes(repo: Path, changes: Sequence[Change], token: str) -> Iterator[tuple[Change, _Shown]]:
    """Each change with how it is given; the reading stops at the change whose section passes the limit."""
    used = 0
    for change in changes:
        given = _show(repo, change)
        used += len(_section(token, given.title, given.body))
        if used > MAX_CHANGE:
            raise _too_large()
        yield change, given


def _gather(repo: Path, pull: PullRequest, token: str) -> Material:
    if not gitops.SHA.fullmatch(pull.base) or not gitops.SHA.fullmatch(pull.head):
        raise NoAnswer("a commit is named in another form")
    merge_base = _merge_base(repo, pull.base, pull.head)
    changes = _changes(repo, merge_base, pull.head)
    if not changes:
        raise NoAnswer("the pull request changes nothing")
    if len(changes) > MAX_FILES:
        raise NoAnswer(f"the change touches more than {MAX_FILES} files")
    paths = [change.path for change in changes]
    kind = kind_of(pull.head_ref, paths)
    apps = _apps(paths)
    shown = list(_shown_changes(repo, changes, token))
    sections = _Sections(token)
    sections.add("pull request", _pull_request_text(pull))
    sections.add("commit messages", _messages(repo, merge_base, pull.head))
    sections.add("changed files", "\n".join(f"{change.status} {_quoted(change.path)}" for change in changes))
    _add_standards(sections, repo, pull.base, kind, apps)
    _add_epic_documents(sections, repo, pull.base, _epic_documents(repo, pull.base, apps, paths))
    for _, given in shown:
        sections.add(given.title, given.body)
    _add_whole_files(sections, shown)
    return Material(kind, len(changes), sections.text())


def gather(repo: Path, pull: PullRequest, token: str) -> Material:
    """The material of one request: the pull request's own text, the standards, the epic documents and the change.

    `repo` is the git directory. `token` marks the section lines; it must be made for this request, after every
    reviewed text was written, so that no reviewed text can hold it.
    """
    try:
        return _gather(repo, pull, token)
    except gitops.GitError as error:
        raise NoAnswer(f"git could not read the pull request ({error})") from None


def instructions(kind: str, token: str) -> str:
    prompt = (HERE / PROMPTS[kind]).read_text(encoding="utf-8")
    return f"{prompt}\nThe section token of this request is {token}.\n"


def request_body(model: str, effort: str, instructions: str, material: str, schema: Mapping) -> dict:
    """The body of a Responses API request for one structured answer; nothing of it is stored by the provider."""
    return {
        "model": model,
        "instructions": instructions,
        "input": material,
        "reasoning": {"effort": effort},
        "max_output_tokens": MAX_OUTPUT_TOKENS,
        "store": False,
        "text": {"format": {"type": "json_schema", "name": "review", "schema": schema, "strict": True}},
    }


def _word(value: object) -> str:
    return value if isinstance(value, str) and WORD.fullmatch(value) else "unknown"


def _parts(response: Mapping) -> Iterator[Mapping]:
    output = response.get("output")
    if not isinstance(output, list):
        raise NoAnswer("the response has no output")
    for item in output:
        if isinstance(item, dict) and item.get("type") == "message":
            content = item.get("content")
            if not isinstance(content, list) or not all(isinstance(part, dict) for part in content):
                raise NoAnswer("the response's message is of an unknown form")
            yield from content


def answer_of(response: object) -> str:
    """The text of the model's message in a finished response; anything less is no answer."""
    if not isinstance(response, dict):
        raise NoAnswer("the response is not an object")
    if response.get("status") != "completed":
        details = response.get("incomplete_details") or response.get("error") or {}
        why = details.get("reason", details.get("code")) if isinstance(details, dict) else None
        raise NoAnswer(f"the response is {_word(response.get('status'))} ({_word(why)})")
    texts = []
    for part in _parts(response):
        if part.get("type") == "refusal":
            raise NoAnswer("the model refused")
        if part.get("type") == "output_text":
            if not isinstance(part.get("text"), str):
                raise NoAnswer("the response's message is of an unknown form")
            texts.append(part["text"])
    answer = "".join(texts)
    if not answer.strip():
        raise NoAnswer("the response holds no text")
    return answer


@dataclass(frozen=True)
class _Reply:
    """One HTTP exchange read to its end: the status, the body up to its limit, and what `Retry-After` named."""

    status: int
    body: bytes
    retry_after: str | None = None


def _exchange(request: urllib.request.Request, timeout: float, opener: Callable, last: bool) -> _Reply:
    """Send the request and read the whole answer.

    An error's body only explains its status. It is not read for a status that is tried again, unless this is the
    last attempt: waiting for the explanation of a busy server could take the time of the next attempt.
    """
    try:
        with contextlib.closing(opener(request, timeout=timeout)) as response:
            return _Reply(response.status, response.read(MAX_RESPONSE_BYTES + 1))
    except urllib.error.HTTPError as error:
        try:  # a body that cannot be read is an empty one
            body = error.read(MAX_ERROR_BYTES) if last or error.code not in RETRIED else b""
        except (OSError, ValueError, AttributeError, http.client.HTTPException):  # AttributeError: it came without one
            body = b""
        with contextlib.suppress(OSError, AttributeError):
            error.close()
        return _Reply(error.code, body, error.headers.get("Retry-After") if error.headers is not None else None)


def _within(seconds: float, call: Callable[[], _Reply]) -> _Reply:
    """Run `call` and return what it returns or raise what it raises, unless it takes longer than `seconds`.

    urllib's own timeout bounds each wait for the socket, not the whole exchange: headers that come late and a
    body that trickles could take any time. So the call runs in a thread that is left behind when its time is up;
    it ends with the process.
    """
    outcome: list[tuple[_Reply | None, BaseException | None]] = []

    def run() -> None:
        try:
            outcome.append((call(), None))
        except BaseException as error:  # handed to the caller, which decides what it means
            outcome.append((None, error))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(max(seconds, 0))
    if not outcome:
        raise NoAnswer("the request took longer than the time one model has")
    reply, error = outcome[0]
    if error is not None:
        raise error
    return reply


def _reason(reply: _Reply, key: str) -> str:
    """The status and the server's own code and message, on one line, cut, and without the key."""
    reason = f"HTTP {reply.status}"
    try:
        detail = json.loads(reply.body)["error"]
        code, message = detail.get("code"), detail.get("message")
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return reason
    if isinstance(code, str) and WORD.fullmatch(code):
        reason += f", {code}"
    if isinstance(message, str) and message.strip():
        printable = "".join(char if char.isprintable() else " " for char in message.replace(key, "***"))
        reason += f": {' '.join(printable.split())[:MAX_REASON]}"
    return reason


def _wait(retry_after: str | None) -> float:
    """The seconds the server asks for in `Retry-After`, up to a minute; the usual wait when it names none."""
    try:
        named = float(retry_after)
    except (TypeError, ValueError):
        return RETRY_SECONDS
    return min(named, MAX_RETRY_SECONDS) if 0 < named < float("inf") else RETRY_SECONDS


def send(body: Mapping, key: str, *, opener: Callable = DEFAULT_OPENER,
         sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> object:
    """Post the request and return the decoded response. A redirect is never followed, so the key stays with the API.

    Every attempt together takes at most MODEL_SECONDS by the clock, so that one model's slow failures leave the
    next model its own time: an attempt is given up when that time is over, and a second attempt is made only
    while enough of it is left.
    """
    data = json.dumps(body).encode("utf-8")
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    deadline = clock() + MODEL_SECONDS
    for attempt in range(1, ATTEMPTS + 1):
        request = urllib.request.Request(API_URL, data=data, headers=headers, method="POST")
        left = deadline - clock()
        try:
            exchange = functools.partial(_exchange, request, min(TIMEOUT_SECONDS, left), opener, attempt == ATTEMPTS)
            reply = _within(left, exchange)
        except (OSError, ValueError, http.client.HTTPException) as error:  # ValueError: a URL urllib cannot use
            raise NoAnswer(f"the request did not get through ({type(error).__name__})") from None
        if reply.status == 200:
            break
        if reply.status not in RETRIED or attempt == ATTEMPTS:
            raise NoAnswer(_reason(reply, key))
        wait = _wait(reply.retry_after)
        if deadline - clock() - wait < MIN_ATTEMPT_SECONDS:  # the body was not read, so the status is all there is
            raise NoAnswer(f"{_reason(reply, key)}; too little of the model's time was left to ask again")
        sleep(wait)
    if len(reply.body) > MAX_RESPONSE_BYTES:
        raise NoAnswer("the response is too long")
    try:
        return json.loads(reply.body)
    except (ValueError, RecursionError):
        raise NoAnswer("the response is not JSON") from None


def _tokens(response: object) -> str:
    """What the provider counted for a response, in words; empty when the response does not say."""
    usage = response.get("usage") if isinstance(response, dict) else None
    counts = [usage.get(name) if isinstance(usage, dict) else None for name in ("input_tokens", "output_tokens")]
    if not all(isinstance(count, int) and not isinstance(count, bool) for count in counts):
        return ""
    return f"{counts[0]} input tokens, {counts[1]} output tokens"


def _checked(answer: str) -> str:
    """The answer when the report will take it; one that it would discard is no answer, so the next model is asked.

    The problems named never repeat the answer's own text, so they may stand in the log.
    """
    size = len(answer.encode("utf-8", "replace"))
    if size > MAX_ANSWER_BYTES:
        raise NoAnswer(f"the answer is {size:,} bytes, more than the {MAX_ANSWER_BYTES:,} that are passed on")
    try:
        problems = report.validate(json.loads(answer))
    except (ValueError, RecursionError):
        problems = ["it is not JSON"]
    if problems:
        more = f", and {len(problems) - 1} more" if len(problems) > 1 else ""
        raise NoAnswer(f"the answer is not of the form asked for: {problems[0]}{more}")
    return answer


def _review(args: argparse.Namespace, opener: Callable, sleep: Callable[[float], None]) -> tuple[str, str]:
    """The answer and the model that gave it; every line printed is safe in a public log."""
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key:
        raise NoAnswer("there is no API key")
    token = secrets.token_hex(8)  # made here, after every reviewed text was written
    material = gather(args.repo, read_event(args.event), token)
    files = f"{material.files} file{'' if material.files == 1 else 's'}"
    print(f"a {material.kind} change of {files}, {len(material.text):,} characters of material")
    schema = json.loads((HERE / "schema.json").read_text(encoding="utf-8"))
    prompt = instructions(material.kind, token)
    for model in dict.fromkeys(name for name in (args.model, args.fallback_model) if name):
        response = None
        try:
            body = request_body(model, args.effort, prompt, material.text, schema)
            response = send(body, key, opener=opener, sleep=sleep)
            answer = _checked(answer_of(response))
        except NoAnswer as error:
            counted = f" ({_tokens(response)} were counted)" if _tokens(response) else ""
            print(f"{model} gave no answer: {error}{counted}")
            continue
        print(f"{model} answered: {_tokens(response)}" if _tokens(response) else f"{model} answered")
        return answer, model
    raise NoAnswer("no model answered")


def _matching(pattern: re.Pattern, *, empty: bool = False) -> Callable[[str], str]:
    def checked(value: str) -> str:
        if not (pattern.fullmatch(value) or (empty and value == "")):
            raise argparse.ArgumentTypeError("is of another form than expected")
        return value

    return checked


def main(argv: Sequence[str] | None = None, *, opener: Callable = DEFAULT_OPENER,
         sleep: Callable[[float], None] = time.sleep) -> int:
    """Write the answer to --answer-out and the model's name to --model-out; return 1 when there is no answer.

    The name written is the model that answered, and the first model when none did, so that the report can say
    which model could not run.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event", type=Path, required=True, help="the pull_request event file of the workflow run")
    parser.add_argument("--repo", type=Path, default=Path(".git"), help="the git directory that holds both commits")
    parser.add_argument("--model", type=_matching(MODEL), required=True)
    parser.add_argument("--fallback-model", type=_matching(MODEL, empty=True), default="")
    parser.add_argument("--effort", type=_matching(EFFORT), default="high")
    parser.add_argument("--answer-out", type=Path, required=True)
    parser.add_argument("--model-out", type=Path, required=True)
    args = parser.parse_args(argv)
    args.model_out.write_bytes(args.model.encode("utf-8"))
    try:
        answer, model = _review(args, opener, sleep)
    except NoAnswer as error:
        print(f"no answer: {error}")
        return 1
    args.answer_out.write_bytes(answer.encode("utf-8", "replace"))
    args.model_out.write_bytes(model.encode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
