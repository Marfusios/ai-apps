"""The unit of work a run belongs to: its branch, its epic and step, the commits it may start from and its lead."""

from collections.abc import Mapping
from dataclasses import dataclass

from factory import epics, gitops, jobs, plan
from factory.snapshot import STAGE_KINDS, Bot, Issue, PullRequest, branch_for, branch_kind, work_branches

NO_STEP_LINE = "The plan on main no longer holds this step."
# What `NotReady` and `PlanChanged` say. The dispatcher logs these two with the action that failed, so each message is
# one of these constants: never a text of GitHub's, of a plan or a path.
MAIN_NOT_HELD = "the mirror does not hold the head of main"
PLAN_NOT_VISIBLE = "the plan is not visible in the head of main"
DESIGN_NOT_IN_BASE = "the design's merge is not in the base"
DEPENDENCY_NOT_MERGED = "a step this one depends on has no merge commit in the snapshot"
DEPENDENCY_NOT_IN_MAIN = "a step this one depends on is not in the head of main the poll saw"
STEP_NOT_IN_PLAN = "the plan on main does not hold the step"
STEP_TEXT_CHANGED = "the step's text changed since its issue was written"
PLAN_MOVED = "the plan on main changed since the poll"
OWN_KINDS = {"fix": ("fix",), "epic": ("design", "plan"), "step": ("step",)}  # the branch kinds of an issue's kind


class NotReady(Exception):
    """The commits the mirror holds do not yet show what a run needs: the next poll decides again.

    Its message never carries text from GitHub or from a plan.
    """


class PlanChanged(Exception):
    """A step was to start from a plan that no longer holds it, or holds another text than its step issue was made from.

    Its message never carries text from GitHub or from a plan either.
    """


@dataclass(frozen=True)
class Unit:
    """What a run works on: the branch of its kind, and the epic and step its job files name (0 and "" for none)."""

    kind: str  # the kind of the work branch: "fix", "design", "plan" or "step"
    branch: str
    epic: int
    step_id: str


def _step_unit(issue: Issue, branch: str) -> Unit:
    if issue.step is None:
        raise ValueError("a step issue's run needs the link its body holds")
    return Unit("step", branch, issue.step.epic, issue.step.step_id)


def unit_of(issue: Issue, stage: str, pull: PullRequest | None) -> Unit:
    """The unit a run of `stage` for `issue` works on.

    A first stage works on the branch of its own kind. A `fix` or `revise` run works on the branch of the open pull
    request, the one the snapshot read; a small change's pull request may carry none, and then it is the issue's own
    branch. Either way the branch must be a work branch of this issue, of a kind this kind of issue has: a design or
    plan branch for an epic, a step branch for a step issue, a fix branch for a small change. Anything else is a
    `ValueError`, which the dispatcher counts as a failed action.
    """
    kinds = OWN_KINDS.get(issue.kind, ())
    if stage in STAGE_KINDS:
        branch = branch_for(issue.number, STAGE_KINDS[stage])
    else:
        branch = (pull.branch if pull is not None else "") or (branch_for(issue.number) if issue.kind == "fix" else "")
    named = branch_kind(branch)
    if named is None or branch not in work_branches(issue.number) or named[0] not in kinds:
        raise ValueError("the run's branch is not a work branch of this issue's kind")
    if named[0] == "step":
        return _step_unit(issue, branch)
    return Unit(named[0], branch, issue.number if issue.kind == "epic" else 0, "")


def is_first_run(step: Issue, bot: Bot) -> bool:
    """Whether the step issue has never run: no pull request and no run marker of the bot in its stream.

    Only a first run is held to the text its step issue was made from; a restart after `step-changed` builds the
    text as `main` has it now.
    """
    return step.pull_request is None and not any(marker.data.get("kind") == "run" for marker in step.markers(bot))


def require_main(mirror: epics.Mirror, main_sha: str) -> None:
    """Raise `NotReady` unless `main_sha` is a full commit id the mirror holds."""
    if gitops.SHA.fullmatch(main_sha) is None or not mirror.has_commit(main_sha):
        raise NotReady(MAIN_NOT_HELD)


def with_plan_base(record: dict, unit: Unit, mirror: epics.Mirror, main_sha: str) -> dict:
    """The job record with `plan_base`: the head of `main` for a plan branch (the plan's rules of change are judged
    against it), and an empty string for any other, so that every `job.json` has the key."""
    if unit.kind != "plan":
        return {**record, "plan_base": ""}
    require_main(mirror, main_sha)
    return {**record, "plan_base": main_sha}


def require_design_in(mirror: epics.Mirror, design: PullRequest | None, base: str) -> None:
    """Raise `NotReady` when the design's merge commit is known and is not in the history of `base`.

    A merge commit that GitHub's list did not give is not known: the plan run is then told that no design was found.
    """
    merge = design.merge_commit_sha if design is not None else ""
    if gitops.SHA.fullmatch(merge) is not None and not mirror.is_ancestor(merge, base):
        raise NotReady(DESIGN_NOT_IN_BASE)


def design_path(mirror: epics.Mirror, commit: str, app: str, epic: int) -> str:
    """The path of the epic's `DESIGN.md` at `commit`; empty when the commit holds no directory for the epic.

    That happens when the design was merged without its directory, when the app holds several directories for the
    epic, and when the app's directory of epics is missing or too large to read.
    """
    found = epics.documents(mirror, commit=commit, app=app, epic=epic)
    return f"{found.directory}/{epics.DESIGN_FILE}" if found.directory else ""


def step_to_build(parsed: plan.Plan | None, step_id: str) -> plan.Step:
    """The step in the plan, or `PlanChanged` when the plan is unusable or no longer holds it."""
    found = parsed.step(step_id) if parsed is not None else None
    if found is None:
        raise PlanChanged(STEP_NOT_IN_PLAN)
    return found


def require_step_unmoved(newest: plan.Plan | None, step: plan.Step) -> None:
    """Raise `PlanChanged` unless the newest plan on `main` is usable and holds the step in the same text (digest)."""
    found = newest.step(step.id) if newest is not None else None
    if found is None or found.digest != step.digest:
        raise PlanChanged(PLAN_MOVED)


def require_first_text(step: plan.Step, issue: Issue) -> None:
    """Raise `PlanChanged` unless the step's text on `main` is the one the step issue's body was made from."""
    if issue.step is None or step.digest != issue.step.digest:
        raise PlanChanged(STEP_TEXT_CHANGED)


def _dependency_merges(step: plan.Step, epic: Issue, issues: Mapping[int, Issue]) -> list[str]:
    """The merge commit of the pull request of each step this one depends on, from the snapshot; `NotReady` for a
    dependency whose step issue has no merged pull request with a full commit id."""
    by_id, _ = epics.step_issues(epic, issues)
    merges = []
    for dependency in step.depends_on:
        found = by_id.get(dependency)
        pull = found.pull_request if found is not None else None
        merge = pull.merge_commit_sha if pull is not None and pull.merged else ""
        if gitops.SHA.fullmatch(merge) is None:
            raise NotReady(DEPENDENCY_NOT_MERGED)
        merges.append(merge)
    return merges


def require_merges_known(unit: Unit, epic: Issue | None, issues: Mapping[int, Issue]) -> None:
    """Raise `NotReady` when a step the unit's step depends on has no usable merge commit in the snapshot.

    This reads the plan the poll itself read, so it needs no fetch: a start that cannot succeed fails before any. An
    epic without documents, or a plan that is not usable or does not hold the step, is left to the reads of the start.
    """
    state = epic.epic if epic is not None else None
    parsed = epics.usable_plan(state.documents if state is not None else None)
    step = parsed.step(unit.step_id) if parsed is not None else None
    if epic is not None and step is not None:
        _dependency_merges(step, epic, issues)


def require_dependencies(
    mirror: epics.Mirror, step: plan.Step, epic: Issue, issues: Mapping[int, Issue], main_sha: str
) -> None:
    """Raise `NotReady` unless the merge commit of every step this one depends on is in the history of `main_sha`.

    `main_sha` is the head of `main` as the snapshot gave it, whether the run starts from it (a first run, where it is
    also the base) or from its own branch (a restart): a branch cut before a dependency merged never shows the merge,
    and holding the restart to it would fail every poll. The merge commit comes from the snapshot's pull request of
    the dependency's step issue; a missing one fails with its own message.
    """
    for merge in _dependency_merges(step, epic, issues):
        if not mirror.is_ancestor(merge, main_sha):
            raise NotReady(DEPENDENCY_NOT_IN_MAIN)


def step_lead(step: plan.Step, parsed: plan.Plan, documents_directory: str, epic: int, commit: str) -> list[str]:
    """The blocks that open a step's context: its text on `main` at `commit`, the overview and the paths."""
    return jobs.step_lead(
        step, parsed.overview, epic=epic, plan_path=f"{documents_directory}/{epics.PLAN_FILE}",
        design_path=f"{documents_directory}/{epics.DESIGN_FILE}", commit=commit,
    )


def job_title(step: plan.Step) -> str:
    """The title `job.json` shows for a step's run: `S<n>: <title>` from the plan."""
    return f"{step.id}: {step.title}"
