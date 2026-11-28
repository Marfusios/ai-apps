"""Keep the deployment files, the host guide, the design, the README and the issue forms in line with the code."""

import importlib.util
import re
import unittest
from collections.abc import Callable, Mapping
from pathlib import Path

from factory import compose, dispatcher, hygiene, jobs, pod, runner, snapshot, spool
from factory.config import load as load_config

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "factory" / "deploy"
GUIDE = ROOT / "docs" / "factory" / "HOST_SETUP.md"
DESIGN = ROOT / "docs" / "factory" / "DESIGN.md"
README = ROOT / "README.md"
CONFIG = load_config()
EPIC_NOTICES = ("needs-app", "plan-invalid", "step-blocked", "step-changed")  # the notices an epic or a step can get
FORMS = ROOT / ".github" / "ISSUE_TEMPLATE"
REVIEW_WORKFLOW = ROOT / ".github" / "workflows" / "review.yml"
EXAMPLES = ("dispatcher.env.example", "runner.env.example")
COMMANDS = ("factory.dispatcher", "factory.runner", "factory.image.build")
MISSING = re.compile(r"([A-Z][A-Z0-9_]*) is missing")
ASSIGNMENT = re.compile(r"([A-Z][A-Z0-9_]*)=(.*)")
FORM_FIELD_TYPES = {"markdown", "input", "textarea", "dropdown", "checkboxes"}


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def required_variables(settings_from_env: Callable[[Mapping[str, str]], object], error: type[Exception]) -> list[str]:
    """The variables a settings function needs, named by the error it raises for an empty environment."""
    try:
        settings_from_env({})
    except error as raised:
        return MISSING.findall(str(raised))
    raise AssertionError("an empty environment was accepted")


def dispatcher_variables() -> list[str]:
    return required_variables(dispatcher.settings_from_env, dispatcher.SettingsError)


def runner_variables() -> list[str]:
    return required_variables(runner.settings_from_env, runner.SettingsError)


def unit_entries(name: str) -> list[tuple[str, str, str]]:
    """(section, key, value) for each setting of a unit file, in order, with repeated keys kept."""
    entries, section = [], ""
    for line in read(DEPLOY / name).splitlines():
        line = line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
            continue
        key, separator, value = line.partition("=")
        if not separator:
            raise ValueError(f"{name}: not a setting: {line}")
        entries.append((section, key.strip(), value.strip()))
    return entries


def review_settings(kind: str) -> list[str]:
    """The names of the repository's `secrets` or `vars` that the review workflow reads, sorted."""
    return sorted(set(re.findall(rf"\b{kind}\.([A-Z][A-Z0-9_]*)", read(REVIEW_WORKFLOW))))


def notice_text(key: str) -> str:
    """The text a person reads in the fixed notice `key`, without its hidden marker."""
    digest = "0" * 64 if key in compose.DIGEST_NOTICES else ""
    return compose.notice(key, digest=digest).partition("\n\n<!--")[0]


def lead_lines(kind: str) -> list[str]:
    """The lines the dispatcher writes at the top of a pull request of the kind, with the guide's placeholders."""
    lead = compose.pull_request_lead(kind, 21, epic=12, step_id="S3")
    issue = {"fix": "#<issue>", "step": "#<step issue>"}.get(kind, "#<epic>")
    lead = lead.replace("#21", issue).replace("#12", "#<epic>").replace("S3", "S<n>")
    return lead.split("\n\n")


def flowing(text: str) -> str:
    """The text with every run of white space as one space, so a line break inside a phrase is a space."""
    return " ".join(text.split())


def assignments(name: str) -> dict[str, str]:
    """The variables an example file assigns, with their values; comments and blank lines are skipped."""
    found = {}
    for line in read(DEPLOY / name).splitlines():
        match = ASSIGNMENT.fullmatch(line)
        if match:
            found[match.group(1)] = match.group(2)
    return found


class UnitTests(unittest.TestCase):
    def assert_unit(self, name: str, module: str, environment_files: list[str]) -> list[tuple[str, str]]:
        entries = unit_entries(name)
        service = [(key, value) for section, key, value in entries if section == "Service"]
        self.assertIsNotNone(importlib.util.find_spec(module), module)
        self.assertIn(("ExecStart", f"/usr/bin/python3 -m {module}"), service)
        self.assertEqual([value for key, value in service if key == "EnvironmentFile"], environment_files)
        for setting in (("WorkingDirectory", "/srv/factory/app"), ("Restart", "always"), ("RestartSec", "15"),
                        ("UMask", "0027"), ("Environment", "PYTHONDONTWRITEBYTECODE=1"),
                        ("Environment", "PYTHONUNBUFFERED=1")):
            self.assertIn(setting, service)
        self.assertIn(("Install", "WantedBy", "default.target"), entries)
        return service

    def test_the_dispatcher_unit_runs_the_dispatcher_with_its_settings_and_no_new_privileges(self):
        service = self.assert_unit("factory-dispatcher.service", "factory.dispatcher",
                                   ["%h/.config/factory/dispatcher.env"])
        self.assertIn(("NoNewPrivileges", "yes"), service)

    def test_the_runner_unit_reads_the_token_file_and_leaves_stopping_the_container_to_the_runner(self):
        service = self.assert_unit("factory-runner.service", "factory.runner",
                                   ["%h/.config/factory/runner.env", "%h/.config/factory/claude.env"])
        self.assertIn(("KillMode", "mixed"), service)
        self.assertIn(("TimeoutStopSec", "60"), service)
        # rootless Podman needs its setuid helpers, which no new privileges would disable
        self.assertNotIn("NoNewPrivileges", [key for key, _ in service])


class ExampleEnvironmentTests(unittest.TestCase):
    def test_the_dispatcher_example_assigns_exactly_the_variables_the_dispatcher_reads(self):
        self.assertEqual(sorted(assignments("dispatcher.env.example")), sorted(dispatcher_variables()))

    def test_the_runner_example_assigns_all_but_the_token_and_says_where_the_token_goes(self):
        variables = runner_variables()
        self.assertIn(pod.TOKEN_VARIABLE, variables)
        self.assertEqual(sorted(assignments("runner.env.example")), sorted(set(variables) - {pod.TOKEN_VARIABLE}))
        text = read(DEPLOY / "runner.env.example")
        self.assertIn(pod.TOKEN_VARIABLE, text)
        self.assertIn("claude.env", text)

    def test_the_shared_directories_are_the_guides_defaults(self):
        for name in EXAMPLES:
            values = assignments(name)
            self.assertEqual(values["FACTORY_SPOOL_DIR"], "/srv/factory/spool", name)
            self.assertEqual(values["FACTORY_MIRROR_DIR"], "/srv/factory/mirror", name)

    def test_every_line_reads_the_same_to_systemd_and_to_the_shell(self):
        for name in EXAMPLES:
            for number, line in enumerate(read(DEPLOY / name).splitlines(), 1):
                with self.subTest(file=name, line=number):
                    if line and not line.startswith("#"):
                        match = ASSIGNMENT.fullmatch(line)
                        self.assertIsNotNone(match)
                        self.assertIsNone(re.search(r"[\s'\"#$`\\]", match.group(2)))

    def test_no_line_of_an_example_has_a_hygiene_finding(self):
        for name in EXAMPLES:
            for number, line in enumerate(read(DEPLOY / name).splitlines(), 1):
                self.assertEqual(hygiene.line_problems(line), [], f"{name}:{number}")


class HostGuideTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = read(GUIDE)

    def test_the_guide_explains_every_reason_a_run_can_record_in_the_words_of_its_comment(self):
        self.assertEqual(set(compose.REASON_WORDS), set(spool.RUN_REASONS))
        for reason in spool.RUN_REASONS:
            self.assertIn(f"`{reason}`", self.text)
            self.assertIn(compose.REASON_WORDS[reason], self.text)

    def test_the_guide_explains_every_outcome_word_of_a_run_comment(self):
        for word in compose.OUTCOME_WORDS.values():
            self.assertIn(word, self.text)

    def test_the_guide_names_every_environment_variable(self):
        for variable in {*dispatcher_variables(), *runner_variables()}:
            self.assertIn(f"`{variable}`", self.text)

    def test_the_guide_runs_the_three_commands(self):
        for module in COMMANDS:
            self.assertIn(f"python3 -m {module}", self.text)

    def section(self, number: int) -> str:
        return self.text.partition(f"\n## {number}. ")[2].partition("\n## ")[0]

    def assert_says(self, text: str, *words: str) -> None:
        flowing = " ".join(text.split())  # a line break inside a phrase is a space
        for word in words:
            with self.subTest(words=word):
                self.assertIn(word, flowing)

    def test_section_1_counts_tini_as_part_of_the_image(self):
        self.assert_says(self.section(1), "`tini`", "the agent image brings")

    def test_section_4_bounds_the_disk_the_runner_can_fill(self):
        self.assert_says(self.section(4), "file system of a fixed size", "disk quota", "`FACTORY_WORK_DIR`",
                         "container storage", f"{runner.TRANSCRIPT_CAP // 1_000_000} MB")

    def test_section_4_names_the_cpus_setting_beside_the_slice_cap_it_should_agree_with(self):
        self.assert_says(self.section(4), "`cpus`", "`[agent]`", f"cpus = {CONFIG.agent.cpus}",
                         f"CPUQuota={CONFIG.agent.cpus}00%")

    def test_the_check_prints_four_lines_with_the_cpus_the_runner_uses(self):
        step = self.section(7).partition("\n6. ")[2].partition("\n7. ")[0]
        self.assert_says(step, "these four lines", f"cpus: {CONFIG.agent.cpus}")

    def test_the_log_shows_each_action_and_the_end_of_each_publication(self):
        self.assert_says(self.text, "each action it takes", "published as")

    def test_section_5_says_where_the_downloaded_key_may_wait_and_deletes_it(self):
        self.assert_says(self.section(5), "only its owner can read", "rm <downloaded-key-file>")

    def test_section_8_sets_the_umask_before_the_pull_and_stops_the_dispatcher_before_once(self):
        step = self.section(8).partition("\n3. ")[2].partition("\n4. ")[0]
        self.assertLess(step.index("umask 0027"), step.index("pull --ff-only"))
        self.assert_says(step, "`--once`", "stop the dispatcher's service")

    def test_the_guide_says_what_to_do_when_nothing_seems_to_happen(self):
        part = self.text.partition("### When nothing seems to happen\n")[2].partition("\n### ")[0]
        self.assert_says(part, "`status:building`", "eight", "Removing `factory:fix`", "Restart the runner",
                         "merged", "re-applies", "status label", "could not be read in full")

    def test_the_image_paragraph_claims_only_what_keeps_the_guards_on(self):
        step = self.section(7).partition("\n5. ")[2].partition("\n6. ")[0]
        self.assert_says(step, "`-E -s`", "`FACTORY_RUN`", "`tini`")
        self.assertNotIn("nothing the agent can write comes before", " ".join(self.text.split()))

    def test_a_rejected_run_and_an_internal_error_name_what_publishing_can_meet(self):
        self.assert_says(self.text, "the work branch changed on GitHub", "GitHub refused the push",
                         "eight times", "`attempts.json`")

    def operating(self) -> str:
        return self.section(9)

    def test_the_operating_section_names_each_check_the_factory_waits_for_and_the_round_limit(self):
        checks = CONFIG.dispatcher.required_checks
        self.assertTrue(checks)
        self.assert_says(self.operating(), *(f"`{name}`" for name in checks), "`max_fix_rounds`",
                         f"`max_fix_rounds = {CONFIG.dispatcher.max_fix_rounds}`")

    def test_the_operating_section_spells_the_commands_a_person_writes_on_a_pull_request(self):
        self.assert_says(self.operating(), f"`{jobs.REVISE_COMMAND} <instruction>`", f"`{jobs.RETRY_COMMAND}`")

    def test_the_operating_section_quotes_the_exhausted_notice_and_each_hand_off_comment(self):
        for text in (notice_text("fix-rounds-exhausted"), *compose.HANDOFF_TEXTS.values()):
            with self.subTest(text=text):
                self.assertIn(flowing(text), flowing(self.operating()))

    def test_the_operating_section_has_a_part_on_taking_a_pull_request_over(self):
        part = flowing(self.operating().partition("### Taking a pull request over\n")[2].partition("\n### ")[0])
        self.assertTrue(part)
        self.assert_says(part, "`factory:pause`", "`factory:halt`", "hand-off", "`factory:fix`",
                         "`fix-rounds-exhausted`", f"`{jobs.RETRY_COMMAND}`")

    def test_the_guide_calls_a_cause_that_goes_away_a_temporary_fault(self):
        self.assert_says(self.text, "temporary fault", "every line below the command")
        self.assertNotIn("passing fault", self.text)

    def test_section_5_names_the_secret_and_the_variables_the_review_reads(self):
        secrets, variables = review_settings("secrets"), review_settings("vars")
        self.assertTrue(secrets and variables)
        self.assert_says(self.section(5), *(f"`{name}`" for name in (*secrets, *variables)))

    def test_what_is_built_says_the_epic_pipeline_is_built_and_has_run_live(self):
        part = self.text.partition("## What is built and what is not\n")[2].partition("\n## ")[0]
        self.assert_says(part, "`factory:epic`", "built and running", "first live run was",
                         "plans/04-epic-pipeline.md#from-the-rehearsal")
        self.assertNotIn("has not run against GitHub", part)
        self.assertNotIn("starts nothing", part)

    def test_the_operating_section_names_every_label_of_the_configuration(self):
        self.assertTrue(CONFIG.labels)
        self.assert_says(self.operating(), *(f"`{label.name}`" for label in CONFIG.labels))
        self.assertNotIn("starts nothing yet", self.operating())

    def test_the_operating_section_names_the_work_branch_of_each_kind(self):
        self.assertEqual(snapshot.WORK_KINDS, ("fix", "design", "plan", "step"))
        self.assert_says(self.operating(), "`factory/fix-<issue>`", "`factory/design-<epic>`",
                         "`factory/plan-<epic>`", "`factory/step-<step issue>`")

    def epics(self) -> str:
        return self.operating().partition("\n### Epics\n")[2].partition("\n### ")[0]

    def test_the_epics_part_quotes_the_lead_the_dispatcher_writes_on_each_pull_request_of_an_epic(self):
        for kind in ("design", "plan", "step"):
            for line in lead_lines(kind):
                with self.subTest(kind=kind, line=line):
                    self.assertIn(f"`{line}`", flowing(self.epics()))

    def test_the_epics_part_names_each_notice_and_quotes_the_three_of_the_epic_pipeline(self):
        self.assert_says(self.epics(), *(f"`{key}`" for key in EPIC_NOTICES))
        for key in ("plan-invalid", "step-blocked", "step-changed"):
            with self.subTest(key=key):
                self.assertIn(flowing(notice_text(key)), flowing(self.epics()))

    def test_the_epics_part_names_the_markers_of_the_checklist_and_the_summary(self):
        summary = compose.epic_summary([compose.SummaryEntry("S1", "A step", 21, 31, True)])
        self.assert_says(self.epics(), f"`{compose.CHECKLIST_BEGIN}`", f"`{compose.CHECKLIST_END}`",
                         summary.partition("\n")[0], "the factory never closes an epic")

    def test_the_epics_part_says_how_to_steer_change_and_end_an_epic(self):
        part = self.epics()
        for heading in ("#### Starting an epic", "#### What you see in each phase", "#### Steering an epic",
                        "#### Changing a plan mid-epic", "#### Taking a step over or dropping it",
                        "#### The notices of an epic", "#### Ending an epic", "#### Known limits"):
            with self.subTest(heading=heading):
                self.assertIn(f"\n{heading}\n", part)
        self.assert_says(part, "`factory:pause`", "`factory:halt`", f"`{jobs.RETRY_COMMAND}`",
                         f"`{jobs.REVISE_COMMAND} <instruction>`", "a blank line", "`app: <name>`")

    def test_nothing_seems_to_happen_covers_the_waits_of_an_epic(self):
        part = self.text.partition("### When nothing seems to happen\n")[2].partition("\n### ")[0]
        self.assert_says(part, "the plan's merge", "an earlier step", "ten minutes", "at most ten writes")

    def test_updating_says_the_epic_pipeline_adds_no_variable_and_checks_the_labels(self):
        self.assert_says(self.section(8), "build step 4", "no environment variable", "python3 -m factory.labels")

    def test_updating_has_every_job_closed_before_the_restart_and_says_how_to_check_and_what_to_do(self):
        step = self.section(8).partition("\n2. ")[2].partition("\n3. ")[0]
        self.assert_says(step, "every job is closed", "no `closed.json`", "close the issue or remove its label",
                         "holds every start")

    def test_the_epics_part_counts_the_notices_once_and_says_what_clears_needs_app_in_each_phase(self):
        guide = flowing(self.text)
        self.assertNotIn("three notices more", guide)
        self.assertNotIn("four notices", guide)
        part = flowing(self.epics().partition("#### The notices of an epic\n")[2].partition("\n#### ")[0])
        self.assertIn("three new notices", part)
        for words in ("In the design and plan phases", "In the steps phase", "`app: <name>`"):
            with self.subTest(words=words):
                self.assertIn(words, part)

    def test_the_epics_part_names_the_limits_a_person_can_meet(self):
        limits = flowing(self.epics().partition("#### Known limits\n")[2])
        for words in ("more than a thousand comments", "holds every start in the factory",
                      "keeps the factory's one start slot", "can still change its epic's `PLAN.md`",
                      "is not posted a second time", "has run one live epic", "tested offline only",
                      "up to ten minutes after a merge"):
            with self.subTest(words=words):
                self.assertIn(words, limits)
        head = flowing(self.epics().partition("\n#### ")[0])
        self.assertIn("The first live epic went through every part below", head)
        self.assertNotIn("tested offline", head)


class DesignTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = read(DESIGN)

    def test_an_issue_carries_at_most_one_status_label(self):
        self.assertIn("At most one at a time.", self.text)
        self.assertNotIn("Exactly one at a time", self.text)

    def test_the_checks_before_publishing_name_the_commit_message_rule(self):
        checks = self.text.partition("**What the dispatcher checks before publishing a result.**")[2]
        checks = checks.partition("**What the bot posts.**")[0]
        for words in ("commit message mentions no person", "`#<issue>`"):
            with self.subTest(words=words):
                self.assertIn(words, checks)

    def test_a_check_run_that_waits_for_approval_is_neither_failed_nor_passed(self):
        checks = flowing(self.text.partition("**What the dispatcher reads.**")[2].partition("\n\n## ")[0])
        self.assertIn("waiting for a person's approval", checks)

    def test_the_resource_cap_names_the_disk(self):
        (line,) = [line for line in self.text.splitlines() if "resource cap" in line]
        self.assertIn("disk", line)

    def test_the_confinement_says_a_run_sees_only_the_cpus_it_may_use(self):
        confinement = " ".join(self.text.partition("**Confinement on the host.**")[2].partition("**Residual")[0].split())
        self.assertIn("`cpus` in `factory/config.toml`", confinement)

    def test_the_hooks_paragraph_says_how_the_image_starts_them_and_what_it_fixes(self):
        hooks = self.text.partition("**Hooks** (`.claude/hooks/`")[2].partition("### 9.1")[0]
        for words in ("`-E -s`", "user site directory", "`FACTORY_RUN`", "managed settings"):
            with self.subTest(words=words):
                self.assertIn(words, hooks)

    def test_the_automated_review_names_the_variables_it_reads_and_the_checks_the_factory_waits_for(self):
        review = flowing(self.text.partition("\n## 11. ")[2].partition("\n## ")[0])
        for words in (*(f"`{name}`" for name in (*review_settings("secrets"), *review_settings("vars"))),
                      *(f"`{name}`" for name in CONFIG.dispatcher.required_checks)):
            with self.subTest(words=words):
                self.assertIn(words, review)

    def section(self, number: str) -> str:
        return self.text.partition(f"\n## {number} ")[2].partition("\n## ")[0]

    def test_the_documents_review_follows_the_branch_of_a_design_or_plan(self):
        self.assertIn("`factory/design-<epic>` or `factory/plan-<epic>`", flowing(self.section("11.")))

    def test_the_labels_table_names_every_label_of_the_configuration(self):
        labels = self.section("6.").partition("### 6.1 Labels")[2].partition("### 6.2")[0]
        for label in CONFIG.labels:
            with self.subTest(label=label.name):
                self.assertIn(f"`{label.name}`", labels)

    def test_the_build_order_marks_step_4_built_and_run_live_once(self):
        order = flowing(self.section("14."))
        self.assertIn("Steps 0 to 4 are built and running", order)
        self.assertIn("had its first live run", order)
        self.assertIn("plans/04-epic-pipeline.md#from-the-rehearsal", order)
        self.assertIn("Step 5 is later.", order)
        self.assertNotIn("is next", order)
        self.assertNotIn("are next", order)

    def test_closing_a_step_issue_makes_a_dependent_wait_only_when_its_pull_request_did_not_merge(self):
        (row,) = [line for line in self.text.splitlines() if line.startswith("| Closing a step issue |")]
        self.assertIn("did not merge", row)

    def test_trust_says_which_step_issue_counts_and_that_a_design_or_plan_branch_carries_documents_only(self):
        trust = flowing(self.section("7."))
        for words in ("the bot created it", "`factory:step`", "sub-issue", "documents only", "closing keyword",
                      "neutralised"):
            with self.subTest(words=words):
                self.assertIn(words, trust)

    def test_the_epic_pipeline_says_the_factory_never_closes_an_epic(self):
        pipeline = flowing(self.section("6.").partition("### 6.2 Epic pipeline")[2].partition("### 6.3")[0])
        for words in ("a person closes", f"`{compose.CHECKLIST_BEGIN}`", "`factory/step-<step issue>`",
                      "a blank line"):
            with self.subTest(words=words):
                self.assertIn(words, pipeline)


class EpicPlanDocumentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = read(ROOT / "docs" / "factory" / "plans" / "04-epic-pipeline.md")

    def test_the_api_table_and_as_built_agree_that_the_pull_request_list_carries_the_merge_commit(self):
        self.assertNotIn("to confirm on the first live run whether the list carries it", flowing(self.text))
        (row,) = [line for line in self.text.splitlines() if line.startswith("| `GET /pulls` with")]
        self.assertIn("confirmed on 2026-11-28", row)

    def test_the_known_limits_ruling_points_to_as_built_where_it_is_corrected(self):
        (ruling,) = [line for line in self.text.splitlines() if line.startswith("- **Known limits, kept")]
        self.assertIn("corrected in \"As built\"", ruling)

    def test_as_built_lists_no_text_that_says_what_is_not_so(self):
        as_built = flowing(self.text.partition("\n## As built\n")[2])
        self.assertNotIn("Two texts the agent reads", as_built)


class ReadmeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = read(README)

    def test_the_status_table_shows_the_epic_track_built_and_running(self):
        (row,) = [line for line in self.text.splitlines() if line.startswith("| Epic track |")]
        self.assertIn("| Built and running |", row)
        self.assertNotIn("first live run", row)
        self.assertNotIn("Not built", row)

    def test_the_epic_section_describes_the_flow_as_built(self):
        epic = self.text.partition("\n### Epic (`factory:epic`)")[2].partition("\n## ")[0]
        self.assertNotIn("not built", epic.partition("\n")[0])
        self.assertNotIn("by hand", epic)
        for words in ("`factory:step`", "sub-issue", "checklist", "summary", "a person closes"):
            with self.subTest(words=words):
                self.assertIn(words, flowing(epic))

    def test_the_epic_diagram_names_every_stage_and_that_a_person_merges_each_pull_request(self):
        epic = self.text.partition("\n### Epic (`factory:epic`)")[2].partition("\n## ")[0]
        diagram = epic.partition("```mermaid\n")[2].partition("```")[0]
        self.assertTrue(diagram)
        for words in ("Design pull request", "Plan pull request", "Split", "Step pull request", "Summary comment"):
            with self.subTest(words=words):
                self.assertIn(words, diagram)
        merges = [line for line in diagram.splitlines() if "a person merges" in line]
        self.assertEqual(len(merges), 3)  # the design's, the plan's and each step's
        for source, target in (("design", "plan"), ("plan", "split"), ("step", "left")):
            with self.subTest(source=source):
                self.assertTrue(any(line.split("--")[0].strip() == source and line.endswith(f"--> {target}")
                                    for line in merges))
        self.assertIn("so a number is never reused for another step", flowing(epic))

    def test_the_steering_table_names_the_signals_of_an_epic(self):
        steering = self.text.partition("All steering happens on GitHub:")[2].partition("\n### ")[0]
        for words in ("`factory:epic`", "`PLAN.md`", "`factory:step`"):
            with self.subTest(words=words):
                self.assertIn(words, steering)


class IssueFormTests(unittest.TestCase):
    """The issue forms are simple YAML; they are checked by text, since the tools use no YAML library."""

    NAMES = ("fix.yml", "task.yml")

    def test_each_form_has_the_top_level_keys_of_an_issue_form_and_sets_no_labels(self):
        for name in self.NAMES:
            lines = read(FORMS / name).splitlines()
            top = {line.partition(":")[0] for line in lines if line and not line[0].isspace() and ":" in line}
            self.assertLessEqual({"name", "description", "body"}, top, name)
            self.assertFalse([line for line in lines if line.strip().startswith("labels:")], name)

    def test_each_field_has_a_known_type_and_a_unique_id(self):
        for name in self.NAMES:
            text = read(FORMS / name)
            types = re.findall(r"^  - type: (\S+)$", text, re.MULTILINE)
            ids = re.findall(r"^    id: (\S+)$", text, re.MULTILINE)
            self.assertTrue(types, name)
            self.assertLessEqual(set(types), FORM_FIELD_TYPES, name)
            self.assertEqual(len(ids), len(set(ids)), name)
            self.assertEqual(len(ids), len([kind for kind in types if kind != "markdown"]), name)

    def test_each_form_asks_for_the_app_under_the_heading_the_dispatcher_reads(self):
        # GitHub shows an answer under a heading made of the field's label, and the dispatcher reads that heading.
        label = jobs.APP_HEADING.removeprefix("### ")
        for name in self.NAMES:
            self.assertRegex(read(FORMS / name), rf"(?m)^    id: app\n    attributes:\n      label: {label}$", name)

    def test_each_form_says_a_maintainer_labels_it_and_only_trusted_text_reaches_the_agent(self):
        for name in self.NAMES:
            text = read(FORMS / name)
            self.assertIn("`factory:fix`", text, name)
            self.assertIn("restates the request in a comment", text, name)
            self.assertNotIn("still being built", text, name)

    def test_the_epic_form_says_the_factory_opens_a_design_pull_request_once_the_label_is_applied(self):
        text = read(FORMS / "epic.yml")
        self.assertIn("adds the `factory:epic` label", text)
        self.assertIn("then opens a design pull request", text)
        self.assertIn("restates the request in a comment", text)
        help_text = text.partition("value: |\n")[2].partition("\n\n")[0]
        for sentence in help_text.replace("\n", " ").split(". "):
            with self.subTest(sentence=sentence[:30]):
                self.assertLess(len(sentence.split()), 40)
        for stale in ("not built", "by hand", "dispatcher", "still being built"):
            with self.subTest(stale=stale):
                self.assertNotIn(stale, text)

    def test_the_epic_form_asks_for_an_existing_app_or_the_name_of_a_new_one(self):
        text = read(FORMS / "epic.yml")
        label = jobs.APP_HEADING.removeprefix("### ")
        self.assertRegex(text, rf"(?m)^    id: app\n    attributes:\n      label: {label}$")
        description = text.partition("    id: app\n")[2].partition("\n  - type:")[0]
        for words in ("an existing app under `apps/`", "kebab-case", f"at most {jobs.MAX_APP_CHARS} characters",
                      "the design creates"):
            with self.subTest(words=words):
                self.assertIn(words, description)


if __name__ == "__main__":
    unittest.main()
