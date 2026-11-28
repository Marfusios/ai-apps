"""Keep the Claude Code harness files (settings, skills, agents, AGENTS.md) consistent with each other."""

import json
import os
import re
import subprocess
import unittest
from pathlib import Path

from factory import compose, epics, jobs, plan, units
from factory.config import load as load_config
from factory.snapshot import Issue

ROOT = Path(__file__).resolve().parents[2]
CLAUDE = ROOT / ".claude"
HOOKS = CLAUDE / "hooks"
SETTINGS = CLAUDE / "settings.json"
CONTRACT = ROOT / "factory" / "AGENT_CONTRACT.md"
SKILLS = CLAUDE / "skills"
READ_ONLY_AGENTS = {"design-critic", "step-reviewer"}
READ_ONLY_TOOLS = {"Read", "Grep", "Glob"}
HOOK_COMMAND = re.compile(r"""^sh "\$CLAUDE_PROJECT_DIR/\.claude/hooks/run" (\w+)$""")


def parse_frontmatter(text: str) -> dict[str, str]:
    """Read the `key: value` lines between the first two `---` lines; values may be quoted."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    fields: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            return fields
        key, separator, value = line.partition(":")
        if separator and key.strip():
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            fields[key.strip()] = value
    return {}


def read_frontmatter(path: Path) -> dict[str, str]:
    return parse_frontmatter(path.read_text(encoding="utf-8"))


def load_settings() -> dict:
    return json.loads(SETTINGS.read_text(encoding="utf-8"))


def flowing(path: Path) -> str:
    """The file's text with every run of white space as one space, so a line break inside a phrase is a space."""
    return " ".join(path.read_text(encoding="utf-8").split())


def fix_headings() -> list[str]:
    """The headings the dispatcher writes into a fix run's context, with `<name>` for the check's name."""
    sections = jobs.fix_sections([("<name>", "a log")] * (jobs.MAX_FAILED_CHECKS + 1), "a finding")
    return list(dict.fromkeys(heading for heading, _ in sections))


def revise_headings() -> list[str]:
    """The headings the dispatcher writes into a revise run's context, with placeholders for what varies."""
    config = load_config()
    stamp = "2026-01-02T03:04:05Z"
    thread = jobs.Thread("THREAD", "PATH", 7, 1, ((config.trusted_logins[0], "a comment"),))
    sections = jobs.revise_sections([(stamp, "a review")], [thread], "an instruction", config)
    return [heading.replace(stamp, "<time>").replace("THREAD", "<id>").replace("PATH", "<path>")
            .replace(":7)", ":<line>)") for heading, _ in sections]


def placeholders(text: str) -> str:
    """A text of a step's lead with the placeholders the documents use for what varies."""
    return (text.replace("S7", "S<n>").replace("#12", "#<epic>").replace("TITLE", "<title>")
            .replace("PLANPATH", "<plan path>").replace("COMMIT", "<commit>"))


def step_lead() -> list[str]:
    """The blocks that open a step's context, as the dispatcher writes them, with placeholders."""
    step = plan.Step("S7", 7, "TITLE", (), "low", "apps/x", ("works",), ("make check",), "## S7: TITLE", "0" * 64, 9)
    blocks = jobs.step_lead(step, "OVERVIEW", epic=12, plan_path="PLANPATH", design_path="DESIGNPATH",
                            commit="COMMIT")
    return [placeholders(block) for block in blocks]


def step_headings() -> list[str]:
    """The headings of a step's context, in order: the lead's, then the comments'."""
    return [block.partition("\n")[0] for block in step_lead() if block.startswith("#")] + ["## Comments"]


def lead_lines(kind: str) -> list[str]:
    """The lines the dispatcher writes at the top of a pull request of the kind, with placeholders."""
    lead = compose.pull_request_lead(kind, 21, epic=12, step_id="S3")
    issue = {"fix": "#<issue>", "step": "#<step issue>"}.get(kind, "#<epic>")
    return lead.replace("#21", issue).replace("#12", "#<epic>").replace("S3", "S<n>").split("\n\n")


def job_keys() -> list[str]:
    """Every key of a `job.json` the dispatcher writes: those of `jobs.job_file` and `plan_base`."""
    issue = Issue(1, "A title", "", "someone", True, (), None, (), None)
    record = jobs.job_file(stage="fix_issue", app="demo", issue=issue, branch="factory/fix-1", base_sha="0" * 40,
                           config=load_config(), epic=0, step_id="")
    return list(units.with_plan_base(record, units.Unit("fix", "factory/fix-1", 0, ""), None, ""))


def settings_commands(settings: dict) -> list[str]:
    commands = []
    for entries in settings.get("hooks", {}).values():
        for entry in entries:
            for hook in entry.get("hooks", []):
                commands.append(hook.get("command", ""))
    return commands


class SettingsTests(unittest.TestCase):
    def test_settings_is_valid_json_with_the_expected_shape(self) -> None:
        settings = load_settings()
        for kind in ("deny", "ask"):
            rules = settings["permissions"][kind]
            self.assertIsInstance(rules, list)
            self.assertTrue(all(isinstance(rule, str) for rule in rules), kind)
        for event in ("PreToolUse", "Stop"):
            for entry in settings["hooks"][event]:
                self.assertIsInstance(entry["hooks"], list)
                for hook in entry["hooks"]:
                    self.assertEqual(hook["type"], "command")
                    self.assertIsInstance(hook["command"], str)
                    self.assertIsInstance(hook["timeout"], (int, float))
                    self.assertNotIsInstance(hook["timeout"], bool)

    def test_settings_reference_existing_hooks(self) -> None:
        commands = settings_commands(load_settings())
        self.assertTrue(commands)
        for command in commands:
            match = HOOK_COMMAND.match(command)
            self.assertIsNotNone(match, command)
            self.assertTrue((HOOKS / f"{match.group(1)}.py").is_file(), command)

    def test_every_hook_file_is_registered(self) -> None:
        registered = {m.group(1) for c in settings_commands(load_settings()) if (m := HOOK_COMMAND.match(c))}
        hook_files = {p.stem for p in HOOKS.glob("guard_*.py")} | {"finish_check"}
        self.assertEqual(hook_files - registered, set())


    def test_hooks_are_registered_under_the_expected_event_and_matcher(self) -> None:
        registered = []
        for event, entries in load_settings()["hooks"].items():
            for entry in entries:
                names = [HOOK_COMMAND.match(hook["command"]).group(1) for hook in entry["hooks"]]
                registered.append((event, entry.get("matcher"), names))
        self.assertEqual(registered, [
            ("PreToolUse", "Bash|PowerShell|Monitor", ["guard_git"]),
            ("PreToolUse", "Edit|Write|MultiEdit|NotebookEdit", ["guard_paths", "guard_quality"]),
            ("Stop", None, ["finish_check"]),
        ])

    def test_the_projects_settings_switch_the_clis_attribution_off(self) -> None:
        settings = load_settings()
        self.assertEqual(settings["attribution"], {"commit": "", "pr": ""})
        self.assertIs(settings["includeCoAuthoredBy"], False)

    def test_permission_rules_do_not_contradict_the_hooks(self) -> None:
        permissions = load_settings()["permissions"]
        # the hook allows a commit whose message merely mentions the flag, so only the leading form is a rule
        self.assertIn("Bash(git commit --no-verify*)", permissions["deny"])
        self.assertNotIn("Bash(git commit * --no-verify*)", permissions["deny"])
        # listing and reading secrets and variables is allowed by the hook
        self.assertEqual([rule for rule in permissions["ask"] if rule.startswith(("Bash(gh secret", "Bash(gh variable"))],
                         ["Bash(gh secret set *)", "Bash(gh secret delete *)", "Bash(gh variable set *)",
                          "Bash(gh variable delete *)"])


class SkillTests(unittest.TestCase):
    def test_skills_have_valid_frontmatter(self) -> None:
        for path in sorted(CLAUDE.glob("skills/*/SKILL.md")):
            fields = read_frontmatter(path)
            self.assertEqual(fields.get("name"), path.parent.name, path)
            self.assertTrue(1 <= len(fields.get("description", "")) <= 1024, path)

    def test_factory_skills_are_not_model_invocable(self) -> None:
        for path in sorted(CLAUDE.glob("skills/factory-*/SKILL.md")):
            fields = read_frontmatter(path)
            self.assertEqual(fields.get("disable-model-invocation"), "true", path)

    def test_the_fix_issue_skill_handles_each_kind_of_small_change_in_both_modes(self) -> None:
        path = CLAUDE / "skills" / "factory-fix-issue" / "SKILL.md"
        text = path.read_text(encoding="utf-8")
        self.assertIn("small change", read_frontmatter(path)["description"])
        for heading in ("## Decide which kind of small change it is", "## Fix a bug", "## Add a small feature",
                        "## Do a chore", "## When to stop and return questions"):
            self.assertIn(heading, text)
        self.assertIn("When `FACTORY_RUN` is not set", text)

    def test_a_chore_sets_up_and_checks_first_and_keeps_every_suppression_reasoned(self) -> None:
        text = (CLAUDE / "skills" / "factory-fix-issue" / "SKILL.md").read_text(encoding="utf-8")
        chore = " ".join(text.partition("## Do a chore")[2].partition("\n## ")[0].split())
        first = chore.partition("Before you change anything")[2]
        self.assertLess(first.index("`setup`"), first.index("`check`"))
        for words in ("ignore the app's own code", "suppression", "its reason", "docs/engineering.md"):
            with self.subTest(words=words):
                self.assertIn(words, chore)

    def test_every_kind_keeps_its_commit_messages_and_posted_texts_to_what_the_dispatcher_publishes(self) -> None:
        text = (CLAUDE / "skills" / "factory-fix-issue" / "SKILL.md").read_text(encoding="utf-8")
        every = " ".join(text.partition("## Then, for every kind")[2].partition("\n## ")[0].split())
        for words in ("commit message", "no person", "its own", "host path", "private address", "finish check"):
            with self.subTest(words=words):
                self.assertIn(words, every)

    def test_the_result_asks_for_a_pull_request_body_without_attribution(self) -> None:
        text = (CLAUDE / "skills" / "factory-fix-issue" / "SKILL.md").read_text(encoding="utf-8")
        result = " ".join(text.partition("## Write the result")[2].partition("\n## ")[0].split())
        self.assertIn("no attribution", result)
        contract = " ".join((ROOT / "factory" / "AGENT_CONTRACT.md").read_text(encoding="utf-8").split())
        purpose = contract.partition("- `pull_request`: ")[2].partition("- `thread_replies`")[0]
        for words in ("no attribution", "generated with", "no signature"):
            with self.subTest(words=words):
                self.assertIn(words, purpose)

    def test_the_package_store_pnpm_may_leave_in_a_checkout_is_ignored(self) -> None:
        env = {**{k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")},
               "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        checked = subprocess.run(["git", "check-ignore", "--quiet", "--no-index", ".pnpm-store/v10/index/x"],
                                 cwd=ROOT, env=env, capture_output=True, timeout=60)
        self.assertEqual(checked.returncode, 0, checked.stderr)

    def test_a_chore_that_changes_a_quality_tool_updates_the_apps_commands_with_it(self) -> None:
        text = (CLAUDE / "skills" / "factory-fix-issue" / "SKILL.md").read_text(encoding="utf-8")
        chore = text.partition("## Do a chore")[2].partition("\n## ")[0]
        for name in ("apps/<app>/factory.toml", "[quality]", "commands.check", "commands.quick", "Commands"):
            self.assertIn(name, chore)

    def test_the_placeholder_headings_are_the_ones_the_dispatcher_writes(self) -> None:
        self.assertEqual(fix_headings(), ["Failed check: <name>", "Failed checks not shown", "Automated review"])
        self.assertEqual(revise_headings(), ["Instruction", "Review (<time>)", "Review thread <id> (<path>:<line>)"])

    def test_the_fix_skill_reads_each_section_of_its_context_and_its_round(self) -> None:
        text = flowing(CLAUDE / "skills" / "factory-fix" / "SKILL.md")
        for words in (*(f"`## {heading}`" for heading in fix_headings()), "`round`", "`thread_replies`"):
            with self.subTest(words=words):
                self.assertIn(words, text)

    def test_the_revise_skill_answers_each_thread_by_the_id_in_its_heading(self) -> None:
        text = flowing(CLAUDE / "skills" / "factory-revise" / "SKILL.md")
        for words in (*(f"`## {heading}`" for heading in revise_headings()), "`thread_replies`", "`thread_id`",
                      "`resolved`", "`round`"):
            with self.subTest(words=words):
                self.assertIn(words, text)

    def test_the_fix_skill_and_the_contract_tell_the_three_cases_of_a_fix_run_with_no_commit(self) -> None:
        for path in (CLAUDE / "skills" / "factory-fix" / "SKILL.md", CONTRACT):
            text = flowing(path)
            for words in ("no failed check and no review finding", "`done` with no commit", "return `failed`",
                          "`failure_reason`"):
                with self.subTest(path=path.name, words=words):
                    self.assertIn(words, text)

    def test_the_fix_skill_says_a_failed_run_waits_for_a_retry_after_the_check_is_rerun(self) -> None:
        text = flowing(CLAUDE / "skills" / "factory-fix" / "SKILL.md")
        self.assertIn("then comments `/factory retry`", text)
        self.assertNotIn("takes the pull request over, or comments", text)
        self.assertNotIn("answered with evidence", text)

    def test_the_revise_skill_and_the_contract_take_every_line_below_the_command_as_the_instruction(self) -> None:
        for path in (CLAUDE / "skills" / "factory-revise" / "SKILL.md", CONTRACT):
            text = flowing(path)
            for words in ("every line below", "`/factory revise` with no text", "`needs_input`"):
                with self.subTest(path=path.name, words=words):
                    self.assertIn(words, text)

    def test_the_lead_of_a_steps_context_has_the_headings_the_documents_name(self) -> None:
        self.assertEqual(step_headings(), [
            "# Step S<n> of epic #<epic>: <title>", "## Step S<n> from <plan path> at <commit>", "## Plan overview",
            "## Documents", "## Comments",
        ])

    def test_the_implement_skill_names_each_heading_of_a_steps_context(self) -> None:
        text = flowing(SKILLS / "factory-implement" / "SKILL.md")
        for heading in step_headings():
            with self.subTest(heading=heading):
                self.assertIn(f"`{heading}`", text)

    def test_the_implement_skill_takes_the_quoted_step_as_the_task_and_leaves_closes_to_the_dispatcher(self) -> None:
        text = flowing(SKILLS / "factory-implement" / "SKILL.md")
        for words in (f"`{lead_lines('step')[0]}`", "the plan on `main` is the authority", "nothing beyond it",
                      "do not build a different step"):
            with self.subTest(words=words):
                self.assertIn(words, text)

    def test_the_plan_skill_states_the_rules_of_the_format_a_writer_trips_on(self) -> None:
        text = flowing(SKILLS / "factory-plan" / "SKILL.md")
        for words in (f"at most {plan.MAX_STEPS} steps", f"at most {plan.MAX_TITLE_CHARS} characters",
                      f"the plan's at most {plan.MAX_PLAN_TITLE_CHARS} characters",
                      f"at most {plan.MAX_STEP_CHARS:,} characters", "no heading of level 1 or 2",
                      "one line per list item", "no code fence", "no HTML comment", "`---`",
                      "link reference definition", "`S1`, `S2`", "never reused", "`--plan-base`",
                      "only `PLAN.md`", "closing keyword"):
            with self.subTest(words=words):
                self.assertIn(words, text)

    def test_the_plan_format_and_the_plan_skill_state_what_the_overview_may_hold(self) -> None:
        steps = ("\n\n## S1: One\n\n- **Depends on:** none\n- **Risk:** low\n- **Scope:** apps/demo\n\n"
                 "### Acceptance criteria\n\n- It works.\n\n### Verification\n\n- `make check`\n")

        def parsed(overview: str) -> plan.Plan:
            return plan.parse(f"# Plan: Demo\n\nEpic: #12\n\n## Overview\n\n{overview}{steps}", epic=12)

        for overview in ("Text.\n\n## Order\n\nMore text.", "Text.\n\n# Notes", ""):
            with self.subTest(overview=overview):
                self.assertFalse(parsed(overview).ok)
        self.assertTrue(parsed("Text.\n\n### Order\n\nMore text.").ok)
        format_file = ROOT / "factory" / "PLAN_FORMAT.md"
        for path in (format_file, SKILLS / "factory-plan" / "SKILL.md"):
            for words in ("at least one line", "no heading of level 1 or 2"):
                with self.subTest(path=path.name, words=words):
                    self.assertIn(words, flowing(path))
        self.assertIn("A heading of level 3 or deeper in the Overview is plain text", flowing(format_file))

    def test_the_plan_format_says_where_a_plan_lives_and_how_its_directory_is_named(self) -> None:
        text = flowing(ROOT / "factory" / "PLAN_FORMAT.md")
        for words in ("`<issue number>-<slug>`", f"at most {plan.MAX_EPIC_DIRECTORY_CHARS} characters",
                      "without leading zeros", "single hyphens", "A plan starts with a title"):
            with self.subTest(words=words):
                self.assertIn(words, text)
        self.assertIsNotNone(plan.EPIC_DIRECTORY.fullmatch("12-save-searches"))
        self.assertIsNone(plan.EPIC_DIRECTORY.fullmatch("012-Save--searches"))

    def test_the_design_and_plan_skills_leave_the_epic_forms_prefix_out_of_the_slug_and_the_headings(self) -> None:
        for name in ("factory-design", "factory-plan"):
            with self.subTest(skill=name):
                self.assertIn("without a leading `Epic: `", flowing(SKILLS / name / "SKILL.md"))

    def test_the_plan_skill_keeps_identifiers_on_a_revise_run_for_the_reviewers_sake(self) -> None:
        text = flowing(SKILLS / "factory-plan" / "SKILL.md")
        self.assertIn("so that the reviewer's comments keep pointing at the same steps", text)
        self.assertNotIn("as the rules in `factory/PLAN_FORMAT.md` require", text)

    def test_the_design_skill_names_the_epic_directory_and_what_a_design_may_change(self) -> None:
        text = flowing(SKILLS / "factory-design" / "SKILL.md")
        for words in ("`apps/<app>/docs/epics/<epic>-<slug>/`", f"at most {plan.MAX_EPIC_DIRECTORY_CHARS} characters",
                      "the only directory of the epic", "`apps/README.md`", "`scripts/new_app.py`",
                      "closing keyword", "return `needs_input`", *(f"`{name}`" for name in epics.DESIGN_FILES),
                      *(f"`{suffix}`" for suffix in epics.DOCUMENT_SUFFIXES), "in lower case"):
            with self.subTest(words=words):
                self.assertIn(words, text)

    def test_the_fix_and_revise_skills_say_what_differs_on_a_design_or_plan_pull_request(self) -> None:
        for name in ("factory-fix", "factory-revise"):
            path = SKILLS / name / "SKILL.md"
            part = " ".join(path.read_text(encoding="utf-8").partition("\n## On a design or plan pull request\n")[2]
                            .partition("\n## ")[0].split())
            for words in ("documents only", "closing keyword", "`--plan-base`", "`plan_base`"):
                with self.subTest(skill=name, words=words):
                    self.assertIn(words, part)


class ContractTests(unittest.TestCase):
    def test_a_reply_needs_text_and_the_contract_does_not_describe_the_old_refusal(self) -> None:
        text = flowing(CONTRACT)
        self.assertIn("A reply needs text", text)
        self.assertNotIn("white space", flowing(CLAUDE / "skills" / "factory-revise" / "SKILL.md"))

    def test_the_stage_table_names_each_stage_with_its_skill_and_every_stage_runs(self) -> None:
        text = CONTRACT.read_text(encoding="utf-8")
        (row,) = [line for line in text.splitlines() if line.startswith("| `FACTORY_STAGE` |")]
        for stage, skill in jobs.SKILLS.items():
            with self.subTest(stage=stage):
                self.assertIn(f"`{stage}`", row)
                self.assertIn(f"`{skill}`", row)
        runner = " ".join(text.partition("\n## For the runner and the dispatcher\n")[2].split())
        self.assertIn("The dispatcher starts runs of all six stages", runner)
        self.assertIn("first live run", runner)
        self.assertIn("built and tested offline", runner)
        self.assertIn("a rehearsal on one small epic", runner)

    def test_the_contract_names_every_key_of_the_job_file(self) -> None:
        text = CONTRACT.read_text(encoding="utf-8")
        for key in job_keys():
            with self.subTest(key=key):
                self.assertIn(f"\n| `{key}` |", text)

    def test_the_contract_shows_the_lead_of_a_steps_context_and_the_merged_design_section(self) -> None:
        text = flowing(CONTRACT)
        lead = step_lead()
        block = CONTRACT.read_text(encoding="utf-8").partition("```text\n")[2].partition("```")[0]
        for heading in step_headings()[:-1]:
            with self.subTest(heading=heading):
                self.assertIn(f"{heading}\n", block)
        for words in (lead[1], "`## Comments`", f"`{units.NO_STEP_LINE}`",
                      "`## Merged design`", f"`{jobs.design_section('<design path>', '<commit>')[1]}`",
                      f"`{jobs.design_section('', '<commit>')[1]}`"):
            with self.subTest(words=words):
                self.assertIn(words, text)

    def test_the_contract_names_the_commit_of_a_merged_design_and_the_title_of_a_step_the_plan_lost(self) -> None:
        text = flowing(CONTRACT)
        self.assertIn("where `<commit>` is the head of `main` that the dispatcher read", text)
        self.assertNotIn("where `<commit>` is the run's base", text)
        self.assertIn(f"`{units.NO_STEP_LINE}` The `title` in `job.json` is then `{jobs.WITHHELD_TITLE}`", text)

    def test_the_contract_defines_a_unit_of_work_where_it_first_uses_the_words(self) -> None:
        text = flowing(CONTRACT)
        self.assertIn("its unit of work (an issue with its own comments, work branch and pull requests)", text)
        self.assertEqual(text.count("unit of work"), 1)

    def test_the_contract_lists_the_document_suffixes_in_lower_case(self) -> None:
        self.assertIn("in lower case", flowing(CONTRACT))

    def test_the_contract_names_the_lead_of_each_kind_of_pull_request(self) -> None:
        text = flowing(CONTRACT)
        for kind in ("fix", "design", "plan", "step"):
            for line in lead_lines(kind):
                with self.subTest(kind=kind, line=line):
                    self.assertIn(f"`{line}`", text)

    def test_the_contract_states_the_scope_of_a_design_and_a_plan_branch(self) -> None:
        text = flowing(CONTRACT)
        for words in ("`--plan-base`", "closing keyword", "every commit", "`apps/README.md`",
                      *(f"`{name}`" for name in epics.DESIGN_FILES),
                      *(f"`{suffix}`" for suffix in epics.DOCUMENT_SUFFIXES)):
            with self.subTest(words=words):
                self.assertIn(words, text)

    def test_the_contract_names_each_section_of_a_fix_and_a_revise_runs_context(self) -> None:
        text = flowing(CONTRACT)
        for heading in (*fix_headings(), *revise_headings()):
            with self.subTest(heading=heading):
                self.assertIn(f"`## {heading}`", text)

    def test_the_contract_names_the_lead_in_of_a_posted_thread_reply(self) -> None:
        reply = compose.thread_reply("x", job_id="20260102T030405Z-revise-1-0123abcd", thread_id="T")
        self.assertIn(f"`{reply.partition(chr(10))[0]}`", flowing(CONTRACT))


class AgentTests(unittest.TestCase):
    def test_agents_have_valid_frontmatter(self) -> None:
        for path in sorted(CLAUDE.glob("agents/*.md")):
            fields = read_frontmatter(path)
            self.assertEqual(fields.get("name"), path.stem, path)
            self.assertTrue(fields.get("description"), path)
            self.assertTrue(fields.get("tools"), path)

    def test_read_only_agents_cannot_write_or_run(self) -> None:
        for name in sorted(READ_ONLY_AGENTS):
            path = CLAUDE / "agents" / f"{name}.md"
            if not path.is_file():
                continue
            tools = {t.strip() for t in read_frontmatter(path).get("tools", "").split(",") if t.strip()}
            self.assertTrue(tools <= READ_ONLY_TOOLS, f"{name}: {sorted(tools - READ_ONLY_TOOLS)}")


class AgentsMdTests(unittest.TestCase):
    def test_agents_md_is_short(self) -> None:
        text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertLessEqual(len(text.splitlines()), 150)
        self.assertIn("docs/engineering.md", text)

    def test_agents_md_names_the_three_kinds_of_small_change(self) -> None:
        text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        flow = text.partition("## How work flows")[2].partition("\n## ")[0]
        for kind in ("`factory:fix`", "bug fix", "small feature", "chore"):
            self.assertIn(kind, flow)


if __name__ == "__main__":
    unittest.main()
