"""Stop hook: hold an unattended factory run open until it leaves its work in a publishable state."""

import contextlib
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import hooklib

REPO_ROOT = Path(__file__).resolve().parents[2]
GIT_TIMEOUT = 120
KILL_GRACE = 5
DEFAULT_QUICK_TIMEOUT = 600
MAX_QUICK_TIMEOUT = 600
# Below the 900 seconds of the Stop hook in settings.json: a hook that times out does not block.
DEADLINE_SECONDS = 840
OUTPUT_TAIL_LINES = 40
NO_COMMIT_STAGES = ("revise", "fix")
# The stages whose runs install the app's dependencies; the others write documents only.
QUICK_STAGES = ("step", "fix", "revise", "fix_issue")
REQUIRED_VARIABLES = ("FACTORY_STAGE", "FACTORY_RESULT_PATH", "FACTORY_BASE_SHA")
MAX_JOB_FILE_BYTES = 1_000_000
MAX_SCOPE_PROBLEMS = 20
COMMIT_ID = re.compile(r"[0-9a-f]{40}")  # what scripts/check_repo.py accepts as its --plan-base
SHOWN_PATH = 200
REGULAR_MODES = ("100644", "100755")  # a file the readers of the dispatcher's mirror read
REGULAR_MODE = "100644"  # what a design or plan branch may add or change
# `git log --raw -z` prints `:<old mode> <new mode> <old id> <new id> <status>`, then the path, each ended by a NUL
RAW_ENTRY = re.compile(r":[0-7]{6} ([0-7]{6}) [0-9a-f]{40} [0-9a-f]{40} ([A-Z])")
TREE_RECORD = re.compile(r"([0-7]{6}) (blob|tree|commit) [0-9a-f]{40}\t(.+)", re.DOTALL)  # `git ls-tree -z`
SCOPE_RULE = {
    "design": "a design may change only apps/README.md, AGENTS.md, README.md, factory.toml and .env.example of its "
              "app, and files under the app's docs/ (never a PLAN.md).",
    "plan": "a plan may change only the PLAN.md of the epic's directory.",
}

Run = Callable[[Sequence[str], Path, int], tuple[int, str]]


def tail(output: str, lines: int = OUTPUT_TAIL_LINES) -> str:
    return "\n".join(output.rstrip().splitlines()[-lines:])


def quick_timeout(env: Mapping[str, str]) -> int:
    try:
        seconds = int(float(env.get("FACTORY_QUICK_TIMEOUT", "")))
    except (ValueError, OverflowError):
        return DEFAULT_QUICK_TIMEOUT
    return min(seconds, MAX_QUICK_TIMEOUT) if seconds > 0 else DEFAULT_QUICK_TIMEOUT


def touched_apps(changed: Sequence[str]) -> list[str]:
    parts = (path.replace("\\", "/").split("/") for path in changed)
    return sorted({p[1] for p in parts if len(p) >= 3 and p[0] == "apps" and p[1]})


def shown(path: str) -> str:
    """A path as a problem may show it: printable ASCII only and cut short."""
    return "".join(char if " " <= char <= "~" else "?" for char in path)[:SHOWN_PATH]


def commit_paths_argv(base: str) -> list[str]:
    """The command that lists what every commit above the base changes, oldest first, with the new modes."""
    return ["-c", "core.quotePath=false", "log", "-z", "-m", "--reverse", "--no-renames", "--raw", "--no-abbrev",
            "--format=", f"{base}..HEAD"]


def changed_entries(log: str) -> list[tuple[str, bool, str]] | None:
    """The `(new mode, deleted, path)` of each entry in the output of `commit_paths_argv`; None when it is not in the
    form git prints (a path is read as the field after its meta field, so a tab or a newline in it is harmless)."""
    fields = log.split("\0")
    if fields.pop() != "" or len(fields) % 2:
        return None
    entries = []
    for meta, path in zip(fields[0::2], fields[1::2]):
        match = RAW_ENTRY.fullmatch(meta)
        if match is None:
            return None
        entries.append((match.group(1), match.group(2) == "D", path))
    return entries


def job_file(env: Mapping[str, str]) -> dict | None:
    """The run's `$FACTORY_JOB_DIR/job.json` as an object, or None when it is missing, too large or not one."""
    directory = env.get("FACTORY_JOB_DIR")
    if not directory:
        return None
    try:
        with open(Path(directory) / "job.json", "rb") as stream:
            data = stream.read(MAX_JOB_FILE_BYTES + 1)
        record = json.loads(data) if len(data) <= MAX_JOB_FILE_BYTES else None
    except (OSError, ValueError, RecursionError):  # ValueError: bytes that are not UTF-8, or text that is not JSON
        return None
    return record if isinstance(record, dict) else None


def own_issue(job: Mapping | None) -> int | None:
    """The issue the run is for, which its commit messages may name; None when the job file does not say."""
    issue = job.get("issue") if job else None
    number = issue.get("number") if isinstance(issue, dict) else None
    return number if isinstance(number, int) and not isinstance(number, bool) and number > 0 else None


def posted_text_problems(data: Mapping) -> list[str]:
    """What the dispatcher would refuse in the texts of a valid result that it posts: the field and the label."""
    from factory import hygiene, result

    return [f"The result's {field} contains {label}. The dispatcher posts no such text and publishes nothing of "
            "the run: take it out of the result."
            for field, text in result.posted_texts(data)
            for label in dict.fromkeys(label for _, label in hygiene.text_problems(text))]


def commit_message_problems(log: str, issue: int | None, epic: int | None = None) -> list[str]:
    """What the dispatcher would refuse in the messages `git log -z --format=%h%x00%B` lists, commit by commit.

    The problems name the commit and the label, never the text that matched. With an `epic` (the run is on a design
    or plan branch) a message that would close it when the pull request merges is refused too.
    """
    from factory import hygiene

    fields = log.split("\0")
    reword = "Reword the commit, amending or rebasing only above FACTORY_BASE_SHA."
    problems = []
    for sha, message in zip(fields[0::2], fields[1::2]):
        labels = list(dict.fromkeys(label for _, label in hygiene.text_problems(message)))
        if labels:
            problems.append(f"The message of commit {sha} contains {' and '.join(labels)}, which the dispatcher "
                            f"does not publish. {reword}")
        mentions = hygiene.message_problems(message, issue)
        if mentions:
            problems.append(f"The message of commit {sha} holds {' and '.join(mentions)}. GitHub acts on these when "
                            "the commit is pushed, so the dispatcher publishes a commit only when its message "
                            f"mentions no person and refers to no issue but its own, as #<issue>. {reword}")
        if epic is not None and hygiene.closes_epic(message, epic):
            problems.append(f"The message of commit {sha} has a closing keyword before the epic's number: merging "
                            "the pull request would close the epic, and only a person closes an epic, once its steps "
                            f"are done. Say `See #{epic}` or leave the number out. {reword}")
    return problems


def document_branch(job: Mapping | None) -> tuple[str, str | None, int | None] | None:
    """The kind of a design or plan branch the job file names, with its usable app and epic (None where unusable).

    None when the job file does not name such a branch; then the run is checked as any other.
    """
    from factory import epics, snapshot

    branch = job.get("branch") if job else None
    named = snapshot.branch_kind(branch) if isinstance(branch, str) else None
    if named is None or named[0] not in epics.SCOPED_KINDS:
        return None
    app, epic = job.get("app"), job.get("epic")
    usable = epics.names_a_path(app, epic)
    return named[0], app if usable else None, epic if usable else None


class Budget:
    """Runs commands against one overall deadline and notes the checks it had no time left to start."""

    def __init__(self, run: Run, now: Callable[[], float], seconds: int = DEADLINE_SECONDS):
        self._run, self._now = run, now
        self._deadline = now() + seconds
        self.skipped: list[str] = []

    def __call__(self, label: str, argv: Sequence[str], cwd: Path, timeout: int) -> tuple[int, str] | None:
        left = self._deadline - self._now()
        if left <= 0:
            self.skipped.append(label)
            return None
        return self._run(argv, cwd, max(1, int(min(timeout, left))))


def git(budget: Budget, repo: Path, label: str, *args: str) -> tuple[str | None, str]:
    """Run a git command; return its output, or None and the problem when it fails or was not started."""
    ran = budget(label, ["git", *args], repo, GIT_TIMEOUT)
    if ran is None:
        return None, ""
    code, output = ran
    if code != 0:
        return None, f"`git {' '.join(args)}` failed, so the finish check cannot tell whether your work is ready: {tail(output)}"
    return output, ""


def tree_entries(budget: Budget, repo: Path, label: str, rev: str, spec: str) -> tuple[list[tuple[str, str, str]] | None, str]:
    """The `(mode, type, path)` of what `git ls-tree -z <rev> -- <spec>` lists, read from git's own tree and never from
    the working tree; None and the problem when git fails or prints what this cannot read. `rev` is a full commit id
    or `HEAD` and `spec` is built from a validated app, epic number and directory name."""
    out, problem = git(budget, repo, label, "ls-tree", "-z", rev, "--", spec)
    if out is None:
        return None, problem
    entries = []
    for record in out.split("\0"):
        match = TREE_RECORD.fullmatch(record) if record else None
        if record and match is None:
            return None, "`git ls-tree` printed what the finish check cannot read, so it cannot tell whether your work is ready."
        if match:
            entries.append((match.group(1), match.group(2), match.group(3)))
    return entries, ""


def epic_directories_at(budget: Budget, repo: Path, rev: str, app: str, epic: int) -> tuple[list[str] | None, str]:
    """The names of the epic's directories under the app's epics directory in the tree of `rev`."""
    from factory import epics

    root = epics.EPICS_ROOT.format(app=app)
    entries, problem = tree_entries(budget, repo, f"the listing of {root} at {rev[:12]}", rev, f"{root}/")
    if entries is None:
        return None, problem
    return epics.epic_directories([path.rpartition("/")[2] for _, kind, path in entries if kind == "tree"], epic), ""


def has_regular_file(budget: Budget, repo: Path, rev: str, path: str) -> tuple[bool | None, str]:
    """Whether the tree of `rev` holds a regular file at `path` (not a link, a submodule or a directory)."""
    entries, problem = tree_entries(budget, repo, f"the entry {path} at {rev[:12]}", rev, path)
    if entries is None:
        return None, problem
    return any(kind == "blob" and found == path and mode in REGULAR_MODES for mode, kind, found in entries), ""


def design_directory(budget: Budget, repo: Path, rev: str, app: str, epic: int) -> tuple[list[str] | None, str]:
    """The epic's directories at `rev` that hold a regular `DESIGN.md`."""
    from factory import epics

    names, problem = epic_directories_at(budget, repo, rev, app, epic)
    if names is None:
        return None, problem
    found = []
    for name in names:
        present, problem = has_regular_file(budget, repo, rev, epics.document_paths(app, name)[1])
        if present is None:
            return None, problem
        if present:
            found.append(name)
    return found, ""


def document_problems(kind: str, app: str, epic: int, repo: Path, base: str, budget: Budget) -> list[str]:
    """What a design or plan branch may not hold: a changed path outside the kind's scope in any commit above the
    base (the dispatcher judges every commit, so a later commit that undoes a change does not help), a changed entry
    that is not a regular file that is not executable, and a `HEAD` without the epic's one directory and its
    documents. Everything is read from git's trees, never from the working tree. A plan may change only the
    `PLAN.md` of the directory that holds the epic's `DESIGN.md` at the base."""
    from factory import epics

    where = f"{epics.EPICS_ROOT.format(app=app)}/{epic}-<slug>"
    problems: list[str] = []
    plan_directory = None
    scope_known = True
    if kind == "plan":
        designed, problem = design_directory(budget, repo, base, app, epic)
        if designed is None:
            return [problem] if problem else []
        if len(designed) == 1:
            plan_directory = designed[0]
        else:
            scope_known = False
            problems.append(f"{where} must hold the epic's one DESIGN.md at FACTORY_BASE_SHA ({len(designed)} found), "
                            "so the finish check cannot tell which directory a plan may change; tell the person.")
    if scope_known:
        log, problem = git(budget, repo, "git log, with the scope checks that depend on it", *commit_paths_argv(base))
        if log is None:
            return problems + [problem] if problem else problems
        entries = changed_entries(log)
        if entries is None:
            return problems + ["`git log` printed the changed paths in a form the finish check cannot read, so it "
                               "cannot tell whether your work is ready."]
        outside = epics.outside_scope(kind, app, epic, [path for _, _, path in entries], plan_directory=plan_directory)
        for path in outside[:MAX_SCOPE_PROBLEMS]:
            problems.append(f"{path} is changed by a commit of this {kind} branch, and {SCOPE_RULE[kind]} Take the change "
                            "out of every commit above FACTORY_BASE_SHA, not only the last: the dispatcher judges each.")
        if len(outside) > MAX_SCOPE_PROBLEMS:
            problems.append(f"and {len(outside) - MAX_SCOPE_PROBLEMS} more paths outside what a {kind} may change.")
        refused = [path for mode, deleted, path in entries if not deleted and mode != REGULAR_MODE and path not in outside]
        for path in refused[:MAX_SCOPE_PROBLEMS]:
            problems.append(f"{shown(path)} is changed by a commit of this {kind} branch as a link, a submodule or an "
                            f"executable, and a {kind} may change only regular files that are not executable. Take the "
                            "change out of every commit above FACTORY_BASE_SHA: the dispatcher judges each.")
    found, problem = epic_directories_at(budget, repo, "HEAD", app, epic)
    if found is None:
        return problems + [problem] if problem else problems
    if len(found) != 1:
        return problems + [f"{where} must be the one directory of epic #{epic} ({len(found)} found); "
                           f"{epics.DESIGN_FILE} goes in it, and for a plan {epics.PLAN_FILE} too."]
    required = (epics.DESIGN_FILE, epics.PLAN_FILE) if kind == "plan" else (epics.DESIGN_FILE,)
    for name in required:
        path = f"{epics.EPICS_ROOT.format(app=app)}/{found[0]}/{name}"
        present, problem = has_regular_file(budget, repo, "HEAD", path)
        if present is None:
            problems.extend([problem] if problem else [])
        elif not present:
            problems.append(f"{path} must be a regular file; the dispatcher refuses a {kind} without it.")
    return problems


def plan_base_problems(job: Mapping | None, base: str, scoped: bool) -> tuple[tuple[str, ...], list[str]]:
    """The arguments that give the repository checker the commit to judge a plan's change rules against, and what is
    wrong with the commits the job file names.

    That is the job file's `plan_base` when it is a full commit id, else the job's base when that is one. A
    `plan_base` that is present but not one is a problem, and on a design or plan branch so is a base that is not
    one; neither is ever handed to git.
    """
    problems = []
    plan_base = job.get("plan_base") if job else None
    if plan_base not in (None, "") and not (isinstance(plan_base, str) and COMMIT_ID.fullmatch(plan_base)):
        problems.append("The job file's plan_base is not a full commit id (40 lower-case hexadecimal digits), so the "
                        "finish check cannot judge the plan's changes against main; tell the person.")
    if scoped and not COMMIT_ID.fullmatch(base):
        problems.append("The job file's base is not a full commit id (40 lower-case hexadecimal digits), so the finish "
                        "check cannot read the documents of this design or plan branch; tell the person.")
    for candidate in (plan_base, base):
        if isinstance(candidate, str) and COMMIT_ID.fullmatch(candidate):
            return ("--plan-base", candidate), problems
    return (), problems


def check_app(app: str, repo: Path, env: Mapping[str, str], budget: Budget, registries: Sequence[str]) -> list[str]:
    from factory import app_config

    app_dir = repo / "apps" / app
    if not app_dir.is_dir():
        return []
    try:
        quick = app_config.load(app_dir, registries).quick
    except app_config.AppConfigError as error:
        return [f"apps/{app}/factory.toml does not load; fix it: " + "; ".join(error.problems)]
    if not quick:
        return []
    ran = budget(f"the quick command of apps/{app}", ["sh", "-c", quick], app_dir, quick_timeout(env))
    if ran is None:
        return []
    code, output = ran
    if code == 0:
        return []
    return [f"The quick command of apps/{app} (`{quick}`) failed with exit code {code}; fix what it reports. "
            f"Last lines of its output:\n{tail(output)}"]


def evaluate(env: Mapping[str, str], repo: Path, run: Run, *,
             now: Callable[[], float] = time.monotonic) -> list[str]:
    """Return what keeps this run from ending; an empty list means it may stop."""
    if not hooklib.is_factory_run(env):
        return []
    job = job_file(env)
    # The job file is mounted read-only, while a variable is the agent's to change: the file wins where it can.
    from_job = job is not None and isinstance(job.get("stage"), str) and isinstance(job.get("base_sha"), str)
    required = ("FACTORY_RESULT_PATH",) if from_job else REQUIRED_VARIABLES
    missing = [name for name in required if not env.get(name)]
    if missing:
        return [f"The factory run is missing the environment variable {name}; the finish check cannot run without it."
                for name in missing]
    from factory import config as factory_config
    from factory import result

    stage, base = (job["stage"], job["base_sha"]) if from_job else (env["FACTORY_STAGE"], env["FACTORY_BASE_SHA"])
    result_path = Path(env["FACTORY_RESULT_PATH"])
    try:
        result_path.open("rb").close()
    except FileNotFoundError:
        return ["No result file yet. Write it at the path in FACTORY_RESULT_PATH, in the shape "
                "factory/AGENT_CONTRACT.md describes."]
    except OSError as error:
        return [f"The result file cannot be read ({type(error).__name__})."]
    try:
        data = result.load(result_path, stage)
    except result.ResultError as error:
        return [f"The result file at {result_path} is not valid; write it again: {problem}" for problem in error.problems]
    problems = posted_text_problems(data)
    if data["outcome"] != "done":
        return problems

    budget = Budget(run, now)
    status, problem = git(budget, repo, "git status", "status", "--porcelain")
    if status is None:
        if problem:
            problems.append(problem)
    elif status.strip():
        problems.append("There is uncommitted work; commit it, or remove files that do not belong:\n" + tail(status))
    ancestry = budget("git merge-base", ["git", "merge-base", "--is-ancestor", base, "HEAD"], repo, GIT_TIMEOUT)
    if ancestry is not None and ancestry[0] != 0:
        problems.append("History below the base commit was rewritten: it is no longer an ancestor of HEAD. "
                        "Restore the base commit and put your work back on top of it.")
    if stage not in NO_COMMIT_STAGES:
        count, problem = git(budget, repo, "git rev-list", "rev-list", "--count", f"{base}..HEAD")
        if count is None:
            if problem:
                problems.append(problem)
        elif not count.strip().isdigit() or int(count) < 1:
            problems.append("There are no commits on top of the base; commit your work.")
    scope = document_branch(job)  # a design or plan branch: its pull request says what the run is for
    log, problem = git(budget, repo, "git log", "log", "-z", "--format=%h%x00%B", f"{base}..HEAD")
    if log is None:
        if problem:
            problems.append(problem)
    else:
        problems.extend(commit_message_problems(log, own_issue(job), scope[2] if scope else None))
    # core.quotePath=false keeps non-ASCII names readable instead of octal-escaped and quoted; --no-renames
    # lists the old path of a move too, so a protected file cannot be moved out of its place unseen
    diff, problem = git(budget, repo, "git diff, with the path and touched-app checks that depend on it",
                        "-c", "core.quotePath=false", "diff", "--no-renames", "--name-only", f"{base}...HEAD")
    changed: list[str] = []
    if diff is None:
        if problem:
            problems.append(problem)
    else:
        changed = [line.strip() for line in diff.splitlines() if line.strip()]
    try:
        settings = factory_config.load()
    except factory_config.ConfigError as error:
        settings = None
        problems.append(f"The factory configuration could not be read, so the writable paths and the apps' quick "
                        f"commands were not checked; tell the person: {error}")
    if settings:
        for path in changed:
            if not factory_config.is_writable(path, settings):
                problems.append(f"{path} is in a path that factory runs may not write; move the change out of it.")
    if scope is not None and scope[1] is None:
        problems.append("The job file names a design or plan branch but no usable app and epic number, so the finish "
                        "check cannot tell what the run may change; tell the person.")
    plan_base, base_problems = plan_base_problems(job, base, scope is not None)
    problems.extend(base_problems)
    if scope is not None and scope[1] is not None and COMMIT_ID.fullmatch(base):
        problems.extend(document_problems(scope[0], scope[1], scope[2], repo, base, budget))
    # Started with the environment ignored, as the image starts the hooks, the check starts its child the same way.
    isolated = ("-E", "-s") if sys.flags.ignore_environment else ()
    checked = budget("scripts/check_repo.py", [sys.executable, *isolated, "scripts/check_repo.py", *plan_base], repo,
                     GIT_TIMEOUT)
    if checked is not None and checked[0] != 0:
        problems.append("The repository checks (scripts/check_repo.py) fail; fix what they report:\n"
                        + tail(checked[1]))
    if stage in QUICK_STAGES:
        for app in touched_apps(changed) if settings else []:
            problems.extend(check_app(app, repo, env, budget, settings.image_registries))
    if budget.skipped:
        problems.append(f"The finish check ran out of time (it has {DEADLINE_SECONDS} seconds in total), so these "
                        f"checks did not run: {'; '.join(budget.skipped)}. Touch fewer apps in one run, then stop again.")
    return problems


def run_command(argv: Sequence[str], cwd: Path, timeout_seconds: int) -> tuple[int, str]:
    """Run a command and return its exit code and combined output; nothing here waits without a bound."""
    try:
        process = subprocess.Popen(list(argv), cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, bufsize=0, start_new_session=os.name != "nt")
    except OSError as error:
        return 127, f"could not run {argv[0]}: {error}"
    chunks: list[bytes] = []

    def read_output() -> None:
        fd = process.stdout.fileno()
        try:
            while chunk := os.read(fd, 65536):
                chunks.append(chunk)
        except OSError:
            pass
        finally:
            process.stdout.close()  # whichever thread is left to do it: an abandoned reader closes the pipe on its own

    # An unbuffered pipe read by our own thread has no lock that close() could wait on, so a reader
    # stuck behind a surviving grandchild can simply be abandoned: it closes the pipe when the grandchild lets go.
    reader = threading.Thread(target=read_output, daemon=True)
    reader.start()
    try:
        process.wait(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        # Grandchildren are killed on POSIX only; on Windows a survivor is left to finish, but the hook still returns 124.
        if os.name != "nt":
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, signal.SIGKILL)
        process.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=KILL_GRACE)
        reader.join(KILL_GRACE)
        collected = b"".join(chunks).decode("utf-8", errors="replace")
        return 124, f"timed out after {timeout_seconds} seconds" + (f"\n{tail(collected)}" if collected.strip() else "")
    reader.join(KILL_GRACE)
    return process.returncode, b"".join(chunks).decode("utf-8", errors="replace")


def main() -> None:
    if not hooklib.is_factory_run():  # first, and before anything that can fail: a person is never blocked
        sys.exit(0)
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))  # first, so that an installed package named factory cannot shadow it
    data = hooklib.read_input()
    try:
        problems = evaluate(os.environ, hooklib.project_dir(data), run_command)
    except Exception as error:  # fail closed: say that the check itself broke instead of letting the run end
        problems = [f"The finish check itself failed ({type(error).__name__}); tell the person, "
                    "and make sure your work is committed and the result file is written."]
    if problems:
        print(json.dumps({"decision": "block", "reason": "\n".join(problems)}))
    sys.exit(0)


if __name__ == "__main__":
    main()
