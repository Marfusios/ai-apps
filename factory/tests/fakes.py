"""Test doubles for the GitHub client: a scripted opener and an in-memory GitHub."""

import copy
import email.message
import io
import itertools
import json
import re
import urllib.error
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass

from factory.github_api import GitHubError

ISSUE_COMMENTS = re.compile(r"/issues/[0-9]+/comments")
ISSUE_PATH = re.compile(r"/issues/([0-9]+)")
ISSUE_LABELS = re.compile(r"/issues/([0-9]+)/labels")
SUB_ISSUES = re.compile(r"/issues/[0-9]+/sub_issues")
FIRST_NUMBER = 1000  # the number FakeGitHub gives the first pull request, comment or issue it creates
FIRST_ISSUE_ID = 500_000  # the `id` of the first issue it creates: never the number, as on GitHub
ISSUE_FILTERS = frozenset({"state", "labels", "creator", "per_page"})  # what a listing of issues is filtered by here


def message(headers: Mapping[str, str]) -> email.message.Message:
    """Headers with the case-insensitive `get` that urllib's responses have."""
    message = email.message.Message()
    for name, value in headers.items():
        message[name] = value
    return message


@dataclass(frozen=True)
class Recorded:
    method: str
    url: str
    headers: dict[str, str]  # names in lower case
    body: bytes | None


class FakeResponse:
    def __init__(self, status: int, headers: Mapping[str, str], body: bytes) -> None:
        self.status = status
        self.headers = message(headers)
        self._stream = io.BytesIO(body)

    def read(self, amount: int = -1) -> bytes:
        return self._stream.read(amount)

    def close(self) -> None:
        self._stream.close()


class FakeOpener:
    """Answers requests in order from `(method, url suffix, status, headers, body)` tuples.

    Like `urllib.request.urlopen`, it raises HTTPError for 304 and for statuses of 400 and more.
    A body that is not bytes or text is sent as JSON. Where the status is an exception, it is raised.
    """

    def __init__(self, answers: list[tuple]) -> None:
        self._pending = list(answers)
        self.requests: list[Recorded] = []

    def __call__(self, request, timeout=None):
        recorded = Recorded(
            request.get_method(),
            request.full_url,
            {name.lower(): value for name, value in request.header_items()},
            request.data,
        )
        self.requests.append(recorded)
        if not self._pending:
            raise AssertionError(f"unexpected request {recorded.method} {recorded.url}")
        method, suffix, status, headers, body = self._pending.pop(0)
        if recorded.method != method or not recorded.url.endswith(suffix):
            raise AssertionError(f"expected {method} ...{suffix}, got {recorded.method} {recorded.url}")
        if isinstance(status, Exception):
            raise status
        data = body if isinstance(body, bytes) else body.encode() if isinstance(body, str) else json.dumps(body).encode()
        if status == 304 or status >= 400:
            raise urllib.error.HTTPError(recorded.url, status, "answer", message(headers), io.BytesIO(data))
        return FakeResponse(status, headers, data)


class FakeGitHub:
    """The public methods of `GitHub`, answering from `answers` and recording what is written.

    `answers` maps `(path, sorted params)` to what `get` returns and `get_all` lists, and `raises` maps such a key
    to the exception that reading it raises instead. `pages` maps such a key to the pages `get_all` lists, which
    raises GitHubError when there are more than its `max_pages`, as the client does. `responses` maps
    `(method, path)` to what a `post` or `patch` returns. A request whose path, or whose `(method, path)`, is in `fail` raises GitHubError(502); one in
    `fail_once` raises it on the first such request only, before it has any effect; and one in `missing` raises
    GitHubError(404).

    Like GitHub, it remembers what it creates. A pull request posted to `<repo>/pulls` or a comment posted to
    `<repo>/issues/<n>/comments`, unless `responses` scripts the answer, gets the next number from FIRST_NUMBER on and
    joins every later listing of that path, whatever its params. Both are written by `user`.

    Issues work the same way. A post to `<repo>/issues` creates an open issue by `user` with the next number, an `id`
    of its own and the labels it was given (none when `drop_labels` is set, as GitHub does for a creator without
    the right to label); it joins every later listing of `<repo>/issues` that its filters let through: `state` (open
    when the listing gives none, as on GitHub), `labels` (one of its labels) and `creator`. A listing of issues that
    `answers` does not script and that has any other parameter fails the test. A post to
    `<repo>/issues/<n>/sub_issues` attaches the issue with the `sub_issue_id` it is given (one it created, or one
    found with that `id` in `answers`) to that listing, and answers 422 for an issue that has a parent already, this
    one or another, as GitHub is believed to (an issue has one parent). `gets` lists the path of every `get`. A
    post to `<repo>/issues/<n>/labels` labels an issue it created. A patch of `<repo>/issues/<n>` changes the fields
    of an issue it created or of a dict in `answers` with that number, in place; `issue(number)` returns the current
    fields of either.

    `graphql_answers` is consumed in order by `graphql`: a dict is returned, an exception is raised, and running out
    fails the test; `graphql_calls` records each `(query, variables)`. `downloads` maps a path to the text
    `download_text` returns the last `limit` characters of; a path not in it raises GitHubError(404).
    """

    def __init__(self, repository: str = "owner/name", user: Mapping[str, object] | None = None) -> None:
        self._repository = repository
        self.user = dict(user or {"login": "fake-bot[bot]", "id": 1})
        self.answers: dict[tuple[str, tuple[tuple[str, str], ...]], object] = {}
        self.raises: dict[tuple[str, tuple[tuple[str, str], ...]], Exception] = {}
        self.pages: dict[tuple[str, tuple[tuple[str, str], ...]], list[list]] = {}
        self.responses: dict[tuple[str, str], object] = {}
        self.calls: list[tuple[str, str, Mapping | None]] = []
        self.fail: set[str | tuple[str, str]] = set()
        self.fail_once: set[str | tuple[str, str]] = set()
        self.missing: set[str | tuple[str, str]] = set()
        self.graphql_answers: list[dict | Exception] = []
        self.graphql_calls: list[tuple[str, Mapping[str, object]]] = []
        self.downloads: dict[str, str] = {}
        self.drop_labels = False
        self.gets: list[str] = []  # the path of every `get`, in order
        self._created: dict[str, list[dict]] = {}
        self._numbers = itertools.count(FIRST_NUMBER)
        self._issues: dict[int, dict] = {}
        self._attached: dict[str, list[int]] = {}
        self._issue_ids = itertools.count(FIRST_ISSUE_ID)

    @property
    def repo(self) -> str:
        return f"/repos/{self._repository}"

    def get(self, path: str, params: Mapping[str, str] | None = None) -> object:
        self._check("GET", path)
        self.gets.append(path)
        key = (path, tuple(sorted((params or {}).items())))
        if key in self.raises:
            raise self.raises[key]
        single = self._issue_of(path)
        if single is not None and key not in self.answers:
            return copy.deepcopy(single)
        if key not in self.answers and path == f"{self.repo}/issues" and set(params or {}) - ISSUE_FILTERS:
            raise AssertionError(f"unexpected GET {key}: the fake models only {sorted(ISSUE_FILTERS)} of an issue listing")
        created = [dict(item) for item in self._created.get(path, [])]
        created += self._listed_issues(path, params or {})
        if key not in self.answers and not created and not self._is_issue_listing(path):
            raise AssertionError(f"unexpected GET {key}")
        answer = self.answers.get(key, [])
        return [*answer, *created] if created else answer

    def get_all(self, path: str, params: Mapping[str, str] | None = None, *, max_pages: int = 10) -> list:
        pages = self.pages.get((path, tuple(sorted((params or {}).items()))))
        if pages is not None:
            self._check("GET", path)
            if len(pages) > max_pages:  # as the client does when GitHub names a page after the last one it may read
                raise GitHubError(0, f"GET {path} has more than {max_pages} pages")
            return [item for page in pages for item in page]
        answer = self.get(path, params)
        if not isinstance(answer, list):
            raise AssertionError(f"the answer for GET {path} is not a list")
        return list(answer)

    def post(self, path: str, body: Mapping) -> object:
        return self._write("POST", path, body)

    def patch(self, path: str, body: Mapping) -> object:
        return self._write("PATCH", path, body)

    def delete(self, path: str) -> None:
        self._check("DELETE", path)
        self.calls.append(("DELETE", path, None))

    def graphql(self, query: str, variables: Mapping[str, object]) -> dict:
        self.graphql_calls.append((query, variables))
        if not self.graphql_answers:
            raise AssertionError("unexpected GraphQL call")
        answer = self.graphql_answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def download_text(self, path: str, limit: int) -> str:
        self._check("GET", path)
        if path not in self.downloads:
            raise GitHubError(404, f"GET {path} was not found")
        text = self.downloads[path]
        return text[max(0, len(text) - limit):]

    def issue(self, number: int) -> dict:
        """The current fields of an issue this fake created or was given in `answers`; fails the test without one."""
        found = self._find_issue(lambda item: item.get("number") == number)
        if found is None:
            raise AssertionError(f"no issue #{number}")
        return copy.deepcopy(found)

    def created_issues(self) -> list[dict]:
        """Every issue this fake created, as they are now, whatever any listing shows of them."""
        return copy.deepcopy(list(self._issues.values()))

    def posted(self, path: str) -> Mapping:
        """The body of the last post to `path`; fails the test when there was none."""
        for method, called, body in reversed(self.calls):
            if method == "POST" and called == path and body is not None:
                return body
        raise AssertionError(f"nothing was posted to {path}")

    def _write(self, method: str, path: str, body: Mapping) -> object:
        self._check(method, path)
        self.calls.append((method, path, body))
        if (method, path) in self.responses:
            return self.responses[(method, path)]
        if method == "POST" and path == f"{self.repo}/pulls":
            number = next(self._numbers)
            return self._create(path, {
                "number": number, "html_url": f"https://github.com/{self._repository}/pull/{number}", "state": "open",
                "draft": body.get("draft", False), "title": body.get("title"), "body": body.get("body"),
                "head": {"ref": body.get("head")}, "base": {"ref": body.get("base")}, "user": dict(self.user),
            })
        if method == "POST" and path.startswith(self.repo) and ISSUE_COMMENTS.fullmatch(path[len(self.repo):]):
            return self._create(path, {
                "id": next(self._numbers), "user": dict(self.user), "created_at": "2026-01-01T00:00:00Z",
                "body": body.get("body"),
            })
        return self._write_issue(method, path, body)

    def _write_issue(self, method: str, path: str, body: Mapping) -> object:
        tail = path[len(self.repo):] if path.startswith(self.repo) else ""
        if method == "POST" and tail == "/issues":
            return self._create_issue(body)
        if method == "POST" and SUB_ISSUES.fullmatch(tail):
            return self._attach(path, body.get("sub_issue_id"))
        labelled = ISSUE_LABELS.fullmatch(tail)
        if method == "POST" and labelled:
            return self._label(int(labelled[1]), body.get("labels", []))
        patched = ISSUE_PATH.fullmatch(tail)
        if method == "PATCH" and patched:
            found = self._find_issue(lambda item: item.get("number") == int(patched[1]))
            if found is not None:
                found.update(body)
                return copy.deepcopy(found)
        return {}

    def _create_issue(self, body: Mapping) -> dict:
        number = next(self._numbers)
        labels = [] if self.drop_labels else [{"name": name} for name in body.get("labels", [])]
        issue = {
            "number": number, "id": next(self._issue_ids), "title": body.get("title"), "body": body.get("body"),
            "state": "open", "state_reason": None, "user": dict(self.user), "labels": labels,
            "created_at": "2026-01-01T00:00:00Z",
        }
        self._issues[number] = issue
        return copy.deepcopy(issue)

    def _label(self, number: int, names: list) -> object:
        issue = self._issues.get(number)
        if issue is None:
            return {}
        for name in names:
            if name not in [label["name"] for label in issue["labels"]]:
                issue["labels"].append({"name": name})
        return copy.deepcopy(issue["labels"])

    def _attach(self, path: str, issue_id: object) -> dict:
        found = self._find_issue(lambda item: item.get("id") == issue_id)
        if found is None:
            raise GitHubError(404, f"POST {path} names no issue")
        if any(issue_id in ids for ids in self._attached.values()):  # an issue has one parent, this one or another
            raise GitHubError(422, f"POST {path}: the issue has a parent already")
        self._attached.setdefault(path, []).append(issue_id)
        return copy.deepcopy(found)

    def _find_issue(self, wanted: Callable[[dict], bool]) -> dict | None:
        """The live dict of the first issue `wanted` accepts: the created ones first, then those inside `answers`."""
        for item in (*self._issues.values(), *self._scripted_issues()):
            if wanted(item):
                return item
        return None

    def _scripted_issues(self) -> Iterator[dict]:
        """The dicts in `answers` and `pages` that look like issues: those with a number and an id."""
        scripted = [*self.answers.values(), *(page for pages in self.pages.values() for page in pages)]
        for value in scripted:
            for item in value if isinstance(value, list) else [value]:
                if isinstance(item, dict) and "number" in item and "id" in item:
                    yield item

    def _issue_of(self, path: str) -> dict | None:
        found = ISSUE_PATH.fullmatch(path[len(self.repo):]) if path.startswith(self.repo) else None
        return self._issues.get(int(found[1])) if found else None

    def _is_issue_listing(self, path: str) -> bool:
        """Whether the path lists issues, which the fake can always answer (with none) for the filters it models."""
        return path == f"{self.repo}/issues" or path in self._attached

    def _listed_issues(self, path: str, params: Mapping[str, str]) -> list[dict]:
        """The issues the fake created that a listing of `path` shows, filtered as GitHub filters: `state` (open by
        default), `labels` (an issue with one of them) and `creator`."""
        if path in self._attached:
            found = (self._find_issue(lambda item, wanted=issue_id: item.get("id") == wanted)
                     for issue_id in self._attached[path])
            return [copy.deepcopy(item) for item in found if item is not None]
        if path != f"{self.repo}/issues":
            return []
        wanted = set(params["labels"].split(",")) if "labels" in params else None
        state = params.get("state", "open")
        return [copy.deepcopy(issue) for issue in self._issues.values()
                if (wanted is None or wanted & {label["name"] for label in issue["labels"]})
                and state in ("all", issue["state"])
                and params.get("creator", issue["user"]["login"]) == issue["user"]["login"]]

    def _create(self, path: str, item: dict) -> dict:
        self._created.setdefault(path, []).append(item)
        return dict(item)

    def _check(self, method: str, path: str) -> None:
        keys = (path, (method, path))
        once = [key for key in keys if key in self.fail_once]
        if once:
            self.fail_once.difference_update(once)
            raise GitHubError(502, f"{method} {path} failed")
        if any(key in self.fail for key in keys):
            raise GitHubError(502, f"{method} {path} failed")
        if any(key in self.missing for key in keys):
            raise GitHubError(404, f"{method} {path} was not found")
