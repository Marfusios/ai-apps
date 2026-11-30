"""Text checks of the GitHub workflow files; there is no YAML library, so they read lines."""

import re
import unittest
from pathlib import Path

from factory.review import ask

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
PINNED_ACTION = re.compile(r"^\s*(?:-\s+)?uses:\s*\S+@[0-9a-f]{40}\s+# v\d")


def workflow_files() -> list[Path]:
    return sorted(WORKFLOWS.glob("*.yml"))


def read(name: str) -> str:
    return (WORKFLOWS / name).read_text(encoding="utf-8")


def jobs(text: str) -> dict[str, str]:
    """Return each job's text block, keyed by the job's name."""
    blocks: dict[str, list[str]] = {}
    current = None
    in_jobs = False
    for line in text.splitlines():
        if re.match(r"^\S", line):
            in_jobs = line.startswith("jobs:")
            current = None
        elif in_jobs and (match := re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)):
            current = match.group(1)
            blocks[current] = []
        elif current is not None:
            blocks[current].append(line)
    return {name: "\n".join(lines) for name, lines in blocks.items()}


def run_blocks(text: str) -> list[str]:
    """Return the script text of every `run:` step, single-line or block."""
    scripts: list[str] = []
    lines = text.splitlines()
    for index, line in enumerate(lines):
        match = re.match(r"^(\s*)(?:-\s+)?run:\s*(.*)$", line)
        if not match:
            continue
        if match.group(2) not in ("|", ">", "|-", ">-"):
            scripts.append(match.group(2))
            continue
        indent = len(match.group(1))
        body = []
        for following in lines[index + 1:]:
            if following.strip() and len(following) - len(following.lstrip()) <= indent:
                break
            body.append(following)
        scripts.append("\n".join(body))
    return scripts


def permission_lines(text: str) -> list[str]:
    """Return the indented lines of every `permissions:` mapping."""
    found: list[str] = []
    lines = text.splitlines()
    for index, line in enumerate(lines):
        match = re.match(r"^(\s*)permissions:\s*$", line)
        if not match:
            continue
        for following in lines[index + 1:]:
            if not following.strip() or len(following) - len(following.lstrip()) <= len(match.group(1)):
                break
            found.append(following.strip())
    return found


class EveryWorkflowTests(unittest.TestCase):
    def test_there_are_workflows_to_check(self) -> None:
        self.assertTrue(workflow_files())

    def test_every_action_is_pinned_to_a_commit_with_a_version_comment(self) -> None:
        for path in workflow_files():
            for line in path.read_text(encoding="utf-8").splitlines():
                if re.match(r"^\s*(?:-\s+)?uses:", line):
                    self.assertRegex(line, PINNED_ACTION, f"{path.name}: {line.strip()}")

    def test_no_workflow_uses_pull_request_target(self) -> None:
        for path in workflow_files():
            self.assertNotIn("pull_request_target", path.read_text(encoding="utf-8"), path.name)


class AppChecksWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = read("app-checks.yml")

    def test_has_the_three_jobs_the_dispatcher_and_the_matrix_rely_on(self) -> None:
        self.assertEqual(set(jobs(self.text)), {"plan", "app", "apps"})

    def test_may_only_read_the_repository(self) -> None:
        self.assertEqual(permission_lines(self.text), ["contents: read"])

    def test_no_event_value_is_expanded_inside_a_script(self) -> None:
        for script in run_blocks(self.text):
            self.assertNotIn("${{ github.event", script)

    def test_no_script_expands_an_expression_at_all(self) -> None:
        for script in run_blocks(self.text):
            self.assertNotIn("${{", script)

    def test_the_app_job_never_runs_the_bare_python_the_app_may_replace(self) -> None:
        block = jobs(self.text)["app"]
        for script in run_blocks(block):
            self.assertNotRegex(script, r"(?<![\w$\"/.-])python3?\b")
        tools = re.search(r"- uses: actions/setup-python.*?(?=\n      - )", block, re.S).group(0)
        self.assertIn("id: tools", tools)
        self.assertIn("update-environment: false", tools)
        self.assertIn("steps.tools.outputs.python-path", block)

    def test_the_apps_job_reads_both_results_and_accepts_a_skipped_app(self) -> None:
        block = jobs(self.text)["apps"]
        self.assertIn("needs.plan.result", block)
        self.assertIn("needs.app.result", block)
        self.assertRegex(block, r"success \| skipped\) ;;")

    def test_the_apps_job_is_the_single_gate(self) -> None:
        block = jobs(self.text)["apps"]
        self.assertIn("if: ${{ !cancelled() }}", block)  # a superseded run is not reported as a failure
        self.assertNotIn("always()", block)
        self.assertRegex(block, r"needs:\s*\[plan, app\]")


class ChecksWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.job = jobs(read("checks.yml"))["repository"]
        self.steps = steps(self.job)

    def test_the_checkout_holds_the_whole_history_so_the_plan_base_can_be_read(self) -> None:
        checkout = self.steps["uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1"]
        self.assertIn("fetch-depth: 0", checkout)
        self.assertIn("persist-credentials: false", checkout)

    def test_the_base_commit_reaches_the_conventions_check_through_the_environment(self) -> None:
        step = self.steps["Check repository conventions"]
        self.assertIn("BASE_SHA: ${{ github.event.pull_request.base.sha }}", step)
        script = run_blocks(step)[0]
        self.assertIn('if [ -n "$BASE_SHA" ]; then', script)
        self.assertIn('python scripts/check_repo.py --plan-base "$BASE_SHA"', script)
        self.assertRegex(script, r"(?m)^\s+python scripts/check_repo\.py$")

    def test_no_script_expands_an_expression(self) -> None:
        for script in run_blocks(self.job):
            self.assertNotIn("${{", script)

    def test_the_job_keeps_its_name_and_the_unit_tests(self) -> None:
        self.assertIn("python -m unittest discover -s factory/tests -t .", run_blocks(self.job))
        self.assertEqual(permission_lines(read("checks.yml")), ["contents: read"])


SAME_REPOSITORY = "github.event.pull_request.head.repo.full_name == github.repository"
CHECKOUT = "uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1"


def step_blocks(block: str) -> list[str]:
    """Return the text of each step of a job, in order; two steps alike are two entries."""
    return re.split(r"\n      - (?=\S)", block)[1:]


def steps(block: str) -> dict[str, str]:
    """Return each step's text of a job, keyed by its id (or its name when it has none).

    Two steps with the same key, such as two unnamed uses of one action, leave one entry: count with `step_blocks`.
    """
    found: dict[str, str] = {}
    for chunk in step_blocks(block):
        key = re.search(r"^\s*id:\s*(\S+)", chunk, re.M) or re.search(r"^(?:name:\s*)?(.+)$", chunk, re.M)
        found[key.group(1)] = chunk
    return found


class StepReadingTests(unittest.TestCase):
    def test_two_unnamed_uses_of_one_action_are_two_steps(self) -> None:
        block = f"    steps:\n      - {CHECKOUT}\n      - {CHECKOUT}\n        with:\n          ref: x\n      - run: true"
        self.assertEqual(len([step for step in step_blocks(block) if "actions/checkout@" in step]), 2)
        self.assertEqual(len(steps(block)), 2)  # which is why a count must not go through the dictionary


class ReviewWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = read("review.yml")
        self.jobs = jobs(self.text)

    def test_runs_on_pull_requests_with_no_permissions_by_default(self) -> None:
        self.assertEqual(set(self.jobs), {"ask", "review"})
        self.assertRegex(self.text, r"(?m)^permissions: \{\}$")
        self.assertNotRegex(self.text, r"(?m)^permissions:\s*$")
        self.assertRegex(self.text, r"types: \[opened, synchronize, reopened\]")
        self.assertNotIn("ready_for_review", self.text)

    def test_one_review_per_pull_request_and_a_new_push_cancels_the_old(self) -> None:
        self.assertRegex(self.text, r"group: review-\$\{\{ github\.event\.pull_request\.number \}\}")
        self.assertIn("cancel-in-progress: true", self.text)

    def test_both_jobs_run_only_for_a_branch_of_this_repository(self) -> None:
        for name, block in self.jobs.items():
            with self.subTest(name):
                self.assertRegex(block, rf"(?m)^    if: .*{re.escape(SAME_REPOSITORY)}")

    def test_the_api_key_reaches_one_step_of_the_job_that_only_reads(self) -> None:
        ask = self.jobs["ask"]
        self.assertEqual(permission_lines(ask), ["contents: read"])
        self.assertNotIn("write", ask)
        self.assertEqual(self.text.count("secrets."), 1)
        holders = [key for key, step in steps(ask).items() if "secrets." in step]
        self.assertEqual(holders, ["ask"])
        self.assertIn("OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }}", steps(ask)["ask"])

    def test_each_job_checks_out_once_and_only_the_base_commit(self) -> None:
        self.assertNotIn("refs/pull", self.text)
        for name, block in self.jobs.items():
            with self.subTest(name):
                checkouts = [step for step in step_blocks(block) if "actions/checkout@" in step]  # named or not
                self.assertEqual(len(checkouts), 1)
                self.assertIn("ref: ${{ github.event.pull_request.base.sha }}", checkouts[0])
                self.assertIn("persist-credentials: false", checkouts[0])

    def test_no_action_of_a_model_provider_is_used(self) -> None:
        used = sorted(set(re.findall(r"uses:\s*(\S+)@", self.text)))
        self.assertEqual(used, ["actions/checkout", "actions/setup-python"])
        self.assertNotIn("codex", self.text.lower())

    def test_the_ask_job_has_the_whole_history_and_the_head_commit_as_objects(self) -> None:
        found = steps(self.jobs["ask"])
        self.assertIn("fetch-depth: 0", found[CHECKOUT])
        fetch = found["Fetch the head commit"]
        self.assertIn("HEAD_SHA: ${{ github.event.pull_request.head.sha }}", fetch)
        self.assertEqual(run_blocks(fetch), ['git fetch --no-tags origin "$HEAD_SHA"'])

    def test_both_jobs_run_python_3_11(self) -> None:
        for name, block in self.jobs.items():
            with self.subTest(name):
                self.assertIn('python-version: "3.11"', block)

    def test_the_request_is_the_base_commits_and_reads_the_event_file(self) -> None:
        script = run_blocks(steps(self.jobs["ask"])["ask"])[0]
        self.assertIn('python -m factory.review.ask --event "$GITHUB_EVENT_PATH"', script)
        for argument in ('--model "$MODEL"', '--fallback-model "$FALLBACK_MODEL"', '--effort "$EFFORT"',
                         '--answer-out "$RUNNER_TEMP/answer.json"', '--model-out "$RUNNER_TEMP/model.txt"'):
            with self.subTest(argument):
                self.assertIn(argument, script)

    def test_a_base_without_the_request_asks_nothing(self) -> None:
        script = run_blocks(steps(self.jobs["ask"])["ask"])[0]
        self.assertIn("if [ ! -f factory/review/ask.py ]; then", script)
        self.assertLess(script.index("exit 0"), script.index("python -m factory.review.ask"))

    def test_the_models_and_the_effort_are_variables_with_a_default_each(self) -> None:
        step = steps(self.jobs["ask"])["ask"]
        self.assertIn("MODEL: ${{ vars.FACTORY_REVIEW_MODEL || 'gpt-6.2-astra' }}", step)
        self.assertIn("FALLBACK_MODEL: ${{ vars.FACTORY_REVIEW_FALLBACK_MODEL || 'gpt-6.2-sol' }}", step)
        self.assertIn("EFFORT: ${{ vars.FACTORY_REVIEW_EFFORT || 'high' }}", step)

    def test_the_design_and_the_host_guide_name_the_same_defaults(self) -> None:
        defaults = dict(re.findall(r"vars\.(FACTORY_REVIEW_[A-Z_]+) \|\| '([^']+)'", steps(self.jobs["ask"])["ask"]))
        self.assertEqual(len(defaults), 3)
        for name in ("DESIGN.md", "HOST_SETUP.md"):
            text = " ".join((WORKFLOWS.parents[1] / "docs" / "factory" / name).read_text(encoding="utf-8").split())
            for variable, default in defaults.items():
                with self.subTest(document=name, variable=variable):
                    self.assertRegex(text, rf"`{variable}`.{{0,120}}?`{re.escape(default)}`")

    def test_a_failed_or_hung_request_ends_inside_its_step_so_the_report_still_runs(self) -> None:
        step = steps(self.jobs["ask"])["ask"]
        self.assertIn("continue-on-error: true", step)
        self.assertIn("timeout-minutes: 25", step)
        self.assertRegex(self.jobs["ask"], r"(?m)^    timeout-minutes: 30$")

    def test_the_step_leaves_both_models_their_whole_time(self) -> None:
        minutes = int(re.search(r"timeout-minutes: (\d+)", steps(self.jobs["ask"])["ask"]).group(1))
        gathering = 120  # seconds, far more than reading the change from git takes
        self.assertGreaterEqual(minutes * 60, 2 * ask.MODEL_SECONDS + gathering)

    def test_the_review_job_is_the_check_other_programs_wait_for(self) -> None:
        block = self.jobs["review"]
        self.assertRegex(block, r"(?m)^    needs: ask$")
        # `!cancelled()` and not `always()`: a run that a newer push superseded must not post "could not run" for
        # the old head. The expression is wrapped, since a plain value cannot start with `!` in YAML.
        self.assertRegex(block, r"(?m)^    if: \$\{\{ !cancelled\(\) && ")
        self.assertNotIn("always()", block)

    def test_the_answer_step_is_the_last_and_runs_unless_the_run_was_cancelled(self) -> None:
        found = steps(self.jobs["ask"])
        self.assertEqual(list(found)[-1], "answer")
        self.assertRegex(found["answer"], r"(?m)^        if: \$\{\{ !cancelled\(\) \}\}$")
        self.assertNotIn("always()", found["answer"])

    def test_the_job_passes_on_a_small_enough_answer_and_the_model_that_gave_it(self) -> None:
        block = self.jobs["ask"]
        self.assertIn("answer: ${{ steps.answer.outputs.answer }}", block)
        self.assertIn("model: ${{ steps.answer.outputs.model }}", block)
        script = run_blocks(steps(block)["answer"])[0]
        self.assertIn('size=$(wc -c < "$RUNNER_TEMP/answer.json")', script)
        self.assertIn('if [ "$size" -gt 0 ] && [ "$size" -le 100000 ]; then', script)
        self.assertEqual(ask.MAX_ANSWER_BYTES, 100000)  # the request holds itself to what this step passes on
        self.assertIn('cat "$RUNNER_TEMP/answer.json"', script)
        self.assertIn('echo "answer<<$delimiter"', script)
        self.assertIn("/dev/urandom", script)
        self.assertIn(">> \"$GITHUB_OUTPUT\"", script)
        # The name is the request's own argument, already checked; it is still cut down to a model name's characters.
        self.assertIn("tr -cd 'A-Za-z0-9._:-' < \"$RUNNER_TEMP/model.txt\"", script)
        self.assertIn('echo "model=$model"', script)

    def test_an_answer_too_large_to_pass_on_is_said_in_the_log_and_not_in_the_output(self) -> None:
        script = run_blocks(steps(self.jobs["ask"])["answer"])[0]
        self.assertIn('if [ "$size" -gt 100000 ]; then', script)
        warning = re.search(r'echo "::warning::[^"`]+"', script)
        self.assertIsNotNone(warning, "the dropped answer is reported by a warning line")
        self.assertIn("$size bytes", warning.group(0))
        self.assertLess(warning.start(), script.index("{"))  # before the lines that go to the output file

    def test_the_job_that_comments_holds_no_secret_and_runs_only_base_code(self) -> None:
        block = self.jobs["review"]
        self.assertEqual(permission_lines(block), ["contents: read", "pull-requests: write"])
        self.assertNotIn("secrets.", block)
        self.assertNotIn("OPENAI", block)
        self.assertNotIn("fetch-depth", block)

    def test_the_report_runs_from_the_base_and_posts_before_it_exits_with_its_status(self) -> None:
        script = run_blocks(steps(self.jobs["review"])["Report the verdict as a comment"])[0]
        self.assertIn("if [ ! -f factory/review/report.py ]", script)
        self.assertIn("python -m factory.review.report --answer-file \"$RUNNER_TEMP/answer.json\" "
                      "--head \"$HEAD_SHA\" --model \"$MODEL\" --out \"$RUNNER_TEMP/comment.md\"", script)
        self.assertIn("|| status=$?", script)
        self.assertIn('if [ -s "$RUNNER_TEMP/comment.md" ]; then', script)
        self.assertLess(script.index("gh api"), script.index('exit "$status"'))
        self.assertIn("GH_TOKEN: ${{ github.token }}", self.jobs["review"])
        self.assertIn("ANSWER: ${{ needs.ask.outputs.answer }}", self.jobs["review"])
        self.assertIn("MODEL: ${{ needs.ask.outputs.model }}", self.jobs["review"])

    def test_a_comment_that_cannot_be_posted_is_a_warning_and_never_the_check(self) -> None:
        script = run_blocks(steps(self.jobs["review"])["Report the verdict as a comment"])[0]
        self.assertIn("for attempt in 1 2 3; do", script)
        self.assertIn('if gh api "repos/$REPOSITORY/issues/$PR_NUMBER/comments" -F "body=@$RUNNER_TEMP/comment.md"; then',
                      script)
        self.assertIn("sleep 5", script)
        warning = re.search(r'echo "::warning::[^"$`]+"', script)
        self.assertIsNotNone(warning, "the failed post is reported by a fixed warning line")
        self.assertLess(script.index("gh api"), script.index("::warning::"))
        self.assertLess(script.index("::warning::"), script.index('exit "$status"'))
        # the status of the post is never the job's: only the verdict's status leaves the script
        self.assertEqual(re.findall(r"exit \S+", script), ["exit 0", 'exit "$status"'])
        self.assertNotIn("status=$?", script.split("for attempt")[1])

    def test_no_script_expands_an_expression(self) -> None:
        for script in run_blocks(self.text):
            self.assertNotIn("${{", script)


if __name__ == "__main__":
    unittest.main()
