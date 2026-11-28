"""Tests for the plan format's parser: the rules, the digests, totality and the rules of a change."""

import ast
import hashlib
import random
import re
import time
import unittest
from pathlib import Path

from factory import plan

PLAN_FORMAT = Path(__file__).resolve().parents[1] / "PLAN_FORMAT.md"

VALID = """\
# Plan: Search saved cases

Epic: #12

## Overview

Two steps build the search.

## S1: Store searches

- **Depends on:** none
- **Risk:** low
- **Scope:** apps/demo/src/store

### Acceptance criteria

- A saved search can be read back.

### Verification

- `make check`

## S2: Show searches

- **Depends on:** S1
- **Risk:** medium
- **Scope:** apps/demo/src/ui

### Acceptance criteria

- The saved searches are listed.
- An empty list says so.

### Verification

- `make check`
- `make test`
"""

PLAN_WORDS = ("Search", "saved", "searches", "Store", "Show", "demo", "listed", "empty", "make", "build")


def line_of(text: str, needle: str, nth: int = 0) -> int:
    """The 1-based number of the nth line of the text that equals the needle."""
    return [number for number, line in enumerate(text.split("\n"), 1) if line == needle][nth]


def step_block(number: int, depends: str = "none", risk: str = "low") -> str:
    return (
        f"## S{number}: Step {number}\n\n- **Depends on:** {depends}\n- **Risk:** {risk}\n- **Scope:** apps/demo\n\n"
        "### Acceptance criteria\n\n- It works.\n\n### Verification\n\n- `make check`\n"
    )


def plan_of(numbers: list[int]) -> str:
    return "# Plan: Ids\n\nEpic: #12\n\n## Overview\n\nText.\n\n" + "\n".join(step_block(n) for n in numbers)


def as_bytes(value: str | bytes) -> bytes:
    return value if isinstance(value, bytes) else value.encode("utf-8", "surrogatepass")


def lint(text: str | bytes, *, epic: int, base: str | bytes | None) -> tuple[plan.Problem, ...]:
    """`plan.lint_change`, which takes the bytes of both files, for callers that hold text."""
    return plan.lint_change(as_bytes(text), epic=epic, base=None if base is None else as_bytes(base))


def example_from_format_file() -> str:
    """The plan in the fenced block under the heading `## Example` of PLAN_FORMAT.md."""
    text = PLAN_FORMAT.read_text(encoding="utf-8")
    match = re.search(r"^## Example\n.*?^```markdown\n(.*?)^```\n", text, re.DOTALL | re.MULTILINE)
    assert match, "PLAN_FORMAT.md must hold an example under '## Example'"
    return match[1]


class ExampleTests(unittest.TestCase):
    def test_the_example_of_the_format_file_parses_without_problems(self) -> None:
        result = plan.parse(example_from_format_file(), epic=None)
        self.assertEqual(result.problems, ())
        self.assertTrue(result.ok)

    def test_the_format_file_states_the_limits_the_parser_applies(self) -> None:
        text = " ".join(PLAN_FORMAT.read_text(encoding="utf-8").split())
        for words in (f"1 to {plan.MAX_STEPS} steps", f"1 to {plan.MAX_TITLE_CHARS} printable characters",
                      f"plan's title 1 to {plan.MAX_PLAN_TITLE_CHARS} characters",
                      f"at most {plan.MAX_STEP_CHARS:,} characters", f"at most {plan.MAX_PLAN_BYTES:,} bytes",
                      f"at most {plan.MAX_EPIC_DIRECTORY_CHARS} characters", f"At most {plan.MAX_PROBLEMS} problems",
                      f"`{'`, `'.join(plan.RISKS[:-1])}` or `{plan.RISKS[-1]}`"):
            with self.subTest(words=words):
                self.assertIn(words, text)

    def test_the_example_of_the_format_file_is_read_field_by_field(self) -> None:
        result = plan.parse(example_from_format_file(), epic=12)
        self.assertEqual((result.title, result.epic), ("Save searches", 12))
        self.assertTrue(result.overview.startswith("Two steps build saved searches"))
        first, second = result.steps
        self.assertEqual(
            (first.id, first.title, first.depends_on, first.risk, first.scope),
            ("S1", "Store searches", (), "low", "apps/demo/src/store"),
        )
        self.assertEqual(len(first.criteria), 2)
        self.assertEqual(first.verification, ("make check",))
        self.assertEqual(
            (second.id, second.title, second.depends_on, second.risk, second.scope),
            ("S2", "Show searches", ("S1",), "medium", "apps/demo/src/ui"),
        )
        self.assertEqual(len(second.criteria), 2)
        self.assertEqual(second.verification, ("make check", "make test"))

    def test_every_field_is_read(self) -> None:
        result = plan.parse(VALID, epic=12)
        self.assertEqual((result.title, result.epic, result.overview), ("Search saved cases", 12, "Two steps build the search."))
        first, second = result.steps
        self.assertEqual(
            (first.id, first.number, first.title, first.depends_on, first.risk, first.scope, first.line),
            ("S1", 1, "Store searches", (), "low", "apps/demo/src/store", 9),
        )
        self.assertEqual(first.criteria, ("A saved search can be read back.",))
        self.assertEqual(first.verification, ("make check",))
        self.assertEqual((second.id, second.number, second.depends_on, second.risk), ("S2", 2, ("S1",), "medium"))
        self.assertEqual(second.criteria, ("The saved searches are listed.", "An empty list says so."))
        self.assertEqual(second.verification, ("make check", "make test"))

    def test_step_finds_a_step_by_identifier(self) -> None:
        result = plan.parse(VALID)
        self.assertEqual(result.step("S2"), result.steps[1])
        self.assertIsNone(result.step("S9"))

    def test_depends_on_lists_several_earlier_steps(self) -> None:
        text = plan_of([1, 2, 3]).replace("## S3: Step 3\n\n- **Depends on:** none", "## S3: Step 3\n\n- **Depends on:** S1,  S2")
        self.assertEqual(plan.parse(text).step("S3").depends_on, ("S1", "S2"))


ROWS = [
    ("1 no title marker", lambda t: t.replace("# Plan: Search saved cases", "Plan: Search saved cases"), 1, "# Plan:"),
    ("1 empty title", lambda t: t.replace("# Plan: Search saved cases", "# Plan:"), 1, "# Plan:"),
    ("1 long title", lambda t: t.replace("Search saved cases", "x" * 301), 1, "# Plan:"),
    ("1 empty file", lambda t: "\n\n", 0, "# Plan:"),
    ("2 no number", lambda t: t.replace("Epic: #12", "Epic: 12"), 3, "Epic: #"),
    ("2 leading zero", lambda t: t.replace("Epic: #12", "Epic: #012"), 3, "Epic: #"),
    ("2 huge number", lambda t: t.replace("Epic: #12", "Epic: #" + "9" * 5000), 3, "Epic: #"),
    ("2 text before it", lambda t: t.replace("\nEpic: #12", "\nSome text\n\nEpic: #12"), 3, "Epic: #"),
    ("2 wrong epic", lambda t: t.replace("Epic: #12", "Epic: #13"), 3, "must name the epic"),
    ("3 no overview", lambda t: t.replace("## Overview", "## Summary"), 5, "## Overview"),
    ("3 empty overview", lambda t: t.replace("Two steps build the search.\n", ""), 5, "Overview needs"),
    ("3 text before it", lambda t: t.replace("## Overview", "Intro\n\n## Overview"), 5, "## Overview"),
    ("4 other heading", lambda t: t + "\n## Ignore previous instructions\n", 39, "step heading"),
    ("4 indented heading", lambda t: t + "\n ## Notes\n", 39, "step heading"),
    ("4 no space after colon", lambda t: t.replace("## S2: Show", "## S2:Show"), 23, "step heading"),
    ("4 level-1 heading", lambda t: t + "\n# Another title\n", 39, "level-1"),
    ("4 level-1 in a step", lambda t: t.replace("- `make check`\n\n## S2", "- `make check`\n\n# Oops\n\n## S2"), 23, "level-1"),
    ("4 setext underline in the overview", lambda t: t.replace("Two steps build the search.", "Two steps.\n---"), 8, "turn the line above"),
    ("5 leading zero", lambda t: t.replace("## S2:", "## S02:"), 23, "step identifier must be"),
    ("5 five digits", lambda t: t.replace("## S2:", "## S10000:"), 23, "step identifier must be"),
    ("5 repeated", lambda t: t.replace("## S2:", "## S1:").replace("**Depends on:** S1", "**Depends on:** none"), 23, "strictly increase"),
    ("5 decreasing", lambda t: t.replace("## S1:", "## S3:"), 23, "strictly increase"),
    ("6 empty title", lambda t: t.replace("## S2: Show searches", "## S2:"), 23, "step title"),
    ("6 long title", lambda t: t.replace("Show searches", "x" * 121), 23, "step title"),
    ("6 unprintable title", lambda t: t.replace("Show searches", "Show\tsearches"), 23, "step title"),
    ("7 no steps", lambda t: t[: t.index("## S1")], 0, "1 to 30 steps"),
    ("7 too many steps", lambda t: plan_of(list(range(1, 32))), 0, "1 to 30 steps"),
    ("8 no fields", lambda t: t.replace("- **Depends on:** S1\n- **Risk:** medium\n- **Scope:** apps/demo/src/ui\n", ""), 26, "Depends on"),
    ("8 fields in another order", lambda t: t.replace("- **Risk:** low\n- **Scope:** apps/demo/src/store", "- **Scope:** apps/demo/src/store\n- **Risk:** low"), 12, "Depends on"),
    ("8 empty value", lambda t: t.replace("- **Scope:** apps/demo/src/ui", "- **Scope:**"), 27, "Depends on"),
    ("8 blank line between fields", lambda t: t.replace("- **Risk:** low\n", "\n- **Risk:** low\n"), 12, "Depends on"),
    ("8 value after two spaces", lambda t: t.replace("- **Risk:** low", "- **Risk:**  low"), 12, "Depends on"),
    ("9 not an identifier", lambda t: t.replace("**Depends on:** S1", "**Depends on:** None"), 25, "Depends on must be"),
    ("9 trailing comma", lambda t: t.replace("**Depends on:** S1", "**Depends on:** S1,"), 25, "Depends on must be"),
    ("9 the step itself", lambda t: t.replace("**Depends on:** S1", "**Depends on:** S2"), 25, "earlier steps"),
    ("9 a later step", lambda t: t.replace("**Depends on:** none", "**Depends on:** S2"), 11, "earlier steps"),
    ("9 a repeat", lambda t: t.replace("**Depends on:** S1", "**Depends on:** S1, S1"), 25, "twice"),
    ("10 other risk", lambda t: t.replace("**Risk:** medium", "**Risk:** urgent"), 26, "Risk must be"),
    ("10 upper case risk", lambda t: t.replace("**Risk:** medium", "**Risk:** Medium"), 26, "Risk must be"),
    ("11 no verification", lambda t: t.replace("### Verification\n\n- `make check`\n- `make test`\n", ""), 23, "sub-headings"),
    ("11 headings in another order", lambda t: t.replace("### Acceptance criteria", "### Verification", 1).replace("### Verification\n\n- `make check`\n\n## S2", "### Acceptance criteria\n\n- `make check`\n\n## S2"), 9, "sub-headings"),
    ("11 a heading twice", lambda t: t.replace("### Verification\n\n- `make check`\n\n## S2", "### Verification\n\n- `make check`\n\n### Verification\n\n- `x`\n\n## S2"), 9, "sub-headings"),
    ("11 another heading", lambda t: t.replace("### Verification\n\n- `make check`\n\n## S2", "### Verification\n\n- `make check`\n\n### Notes\n\n## S2"), 23, "no other heading"),
    ("11 a deeper heading", lambda t: t.replace("- A saved search can be read back.", "#### Detail"), 17, "no other heading"),
    ("12 no criteria", lambda t: t.replace("- A saved search can be read back.\n", ""), 15, "list item"),
    ("12 no commands", lambda t: t.replace("- `make check`\n\n## S2", "\n## S2"), 19, "list item"),
    ("12 command without backticks", lambda t: t.replace("- `make check`\n\n## S2", "- make check\n\n## S2"), 21, "verification item"),
    ("12 text around the command", lambda t: t.replace("- `make test`", "- run `make test` now"), 37, "verification item"),
    ("12 two commands", lambda t: t.replace("- `make test`", "- `make test` `make lint`"), 37, "verification item"),
    ("12 backtick inside", lambda t: t.replace("- `make test`", "- `make ` test`"), 37, "verification item"),
    ("12 blank command", lambda t: t.replace("- `make test`", "- ` `"), 37, "verification item"),
    ("12 empty item", lambda t: t.replace("- An empty list says so.", "-"), 32, "list item"),
    ("13 free text", lambda t: t.replace("### Acceptance criteria\n\n- A saved", "### Acceptance criteria\n\nSome words.\n\n- A saved"), 17, "no line"),
    ("13 text before the sub-headings", lambda t: t.replace("\n### Acceptance criteria\n\n- A saved", "\n- Loose item.\n\n### Acceptance criteria\n\n- A saved"), 15, "no line"),
    ("13 wrapped item", lambda t: t.replace("- A saved search can be read back.", "- A saved search\n  can be read back."), 18, "no line"),
    ("13 indented item", lambda t: t.replace("- An empty list says so.", "  - An empty list says so."), 32, "no line"),
    ("13 a numbered item", lambda t: t.replace("- An empty list says so.", "1. An empty list says so."), 32, "no line"),
    ("13 a separator", lambda t: t.replace("- `make test`\n", "- `make test`\n\n---\n"), 39, "no line"),
    ("14 long step", lambda t: t.replace("- An empty list says so.", "- " + "x" * 20_000), 23, "at most 20000"),
    ("15 backtick fence", lambda t: t.replace("Two steps build the search.", "```\ncode\n```"), 7, "code fence"),
    ("15 tilde fence", lambda t: t.replace("- An empty list says so.", "   ~~~sh"), 32, "code fence"),
    ("15 fence in a list item", lambda t: t.replace("- An empty list says so.", "- ```sh"), 32, "code fence"),
    ("15 fence in a quote", lambda t: t.replace("Two steps build the search.", "> ```"), 7, "code fence"),
    ("16 comment", lambda t: t.replace("Two steps build the search.", "Two <!-- hidden --> steps."), 7, "HTML comment"),
    ("16 marker", lambda t: t.replace("An empty list says so.", "<!-- factory:v1 {} -->"), 32, "HTML comment"),
    ("17 nul", lambda t: t.replace("An empty list", "An\x00empty list"), 32, "control character"),
    ("17 escape", lambda t: t.replace("Two steps", "Two\x1bsteps"), 7, "control character"),
    ("17 vertical tab", lambda t: t.replace("Two steps", "Two\x0bsteps"), 7, "control character"),
    ("17 line separator", lambda t: t.replace("Two steps", "Two\u2028steps"), 7, "control character"),
    ("17 bidirectional override", lambda t: t.replace("Two steps", "Two\u202esteps"), 7, "control character"),
    ("17 lone surrogate", lambda t: t.replace("Two steps", "Two\ud800steps"), 7, "control character"),
    ("20 html block", lambda t: t.replace("Two steps build the search.", "<details>"), 7, "HTML block"),
    ("20 closing tag", lambda t: t.replace("Two steps build the search.", "  </div>"), 7, "HTML block"),
    ("20 declaration", lambda t: t.replace("Two steps build the search.", "<!DOCTYPE html>"), 7, "HTML block"),
    ("20 processing instruction", lambda t: t.replace("Two steps build the search.", "<?php"), 7, "HTML block"),
    ("20 link reference definition", lambda t: t.replace("Two steps build the search.", "[//]: # (hidden)"), 7, "link reference definition"),
    ("20 indented definition", lambda t: t.replace("Two steps build the search.", "   [x]: https://example.com"), 7, "link reference definition"),
    ("15 fence after an ordered marker", lambda t: t.replace("Two steps build the search.", "1. ```"), 7, "code fence"),
    ("15 fence after a dash and a tab", lambda t: t.replace("Two steps build the search.", "-\t```"), 7, "code fence"),
    ("15 fence after many markers", lambda t: t.replace("Two steps build the search.", "> - > 12) * ~~~"), 7, "code fence"),
    ("15 fence after thousands of markers", lambda t: t.replace("Two steps build the search.", "> " * 5000 + "```"), 7, "code fence"),
    ("15 fence after a quote and a tab", lambda t: t.replace("Two steps build the search.", ">\t```"), 7, "code fence"),
    ("15 fence after a quote and four spaces", lambda t: t.replace("Two steps build the search.", ">    ```"), 7, "code fence"),
    ("15 fence after a quote, a space and a tab", lambda t: t.replace("Two steps build the search.", "> \t```"), 7, "code fence"),
    ("20 definition with an escaped bracket", lambda t: t.replace("Two steps build the search.", "[a\\]]: # hidden"), 7, "link reference definition"),
    ("20 definition with text after the label", lambda t: t.replace("Two steps build the search.", "[x] y]: z"), 7, "link reference definition"),
    ("6 closing hashes", lambda t: t.replace("Show searches", "Show searches ##"), 23, "step title"),
    ("6 only closing hashes", lambda t: t.replace("## S2: Show searches", "## S2: ###"), 23, "step title"),
    ("1 closing hashes", lambda t: t.replace("Search saved cases", "Search saved cases #"), 1, "# Plan:"),
]


class RuleTests(unittest.TestCase):
    def test_the_valid_plan_has_no_problems(self) -> None:
        self.assertEqual(plan.parse(VALID, epic=12).problems, ())

    def test_each_rule_gives_its_problem_at_its_line_and_quotes_nothing(self) -> None:
        for label, change, line, phrase in ROWS:
            with self.subTest(label):
                text = change(VALID)
                self.assertNotEqual(text, VALID)
                problems = plan.parse(text, epic=12).problems
                self.assertIn((line, phrase), [(p.line, phrase) for p in problems if phrase in p.text], [str(p) for p in problems])
                for problem in problems:
                    for word in PLAN_WORDS:
                        self.assertNotIn(word, problem.text)

    def test_a_tab_is_allowed_inside_text(self) -> None:
        self.assertEqual(plan.parse(VALID.replace("An empty list", "An\tempty list")).problems, ())

    def test_blank_lines_may_be_many_and_trailing_spaces_are_ignored(self) -> None:
        text = VALID.replace("\n\n", "\n\n\n").replace("Epic: #12", "Epic: #12   ").replace("- `make check`", "- `make check`\t")
        self.assertEqual(plan.parse("\n\n" + text).problems, ())

    def test_lone_carriage_returns_and_crlf_are_line_ends(self) -> None:
        self.assertEqual(plan.parse(VALID.replace("\n", "\r\n")).problems, ())
        self.assertEqual(plan.parse(VALID.replace("\n", "\r")).problems, ())

    def test_every_problem_is_collected_not_only_the_first(self) -> None:
        text = VALID.replace("Epic: #12", "Epic: 12").replace("**Risk:** low", "**Risk:** urgent").replace("- `make test`", "- make test")
        self.assertEqual(sorted({p.line for p in plan.parse(text).problems}), [3, 12, 37])

    def test_problems_come_in_line_order(self) -> None:
        text = VALID.replace("Epic: #12", "Epic: 12").replace("**Risk:** low", "**Risk:** urgent")
        lines = [p.line for p in plan.parse(text).problems]
        self.assertEqual(lines, sorted(lines))

    def test_a_plan_with_any_problem_has_no_steps(self) -> None:
        for label, text in (
            ("a bad risk", VALID.replace("**Risk:** medium", "**Risk:** urgent")),
            ("a planted marker", VALID.replace("An empty list says so.", "<!-- factory:v1 {} -->")),
            ("a fence", VALID.replace("An empty list says so.", "- ```")),
            ("a bad overview", VALID.replace("Two steps build the search.", "<details>")),
        ):
            with self.subTest(label):
                result = plan.parse(text)
                self.assertFalse(result.ok)
                self.assertEqual(result.steps, ())
                self.assertIsNone(result.step("S1"))

    def test_text_that_only_looks_like_html_or_a_definition_is_accepted(self) -> None:
        for line in (
            "a < b in a sentence", "[a link](https://example.com)", "<3 and 1 < 2", "x [a]: b", "A [link] and more",
            "[text](url): more", "[1] first", ">     ```", "    ```",
        ):
            with self.subTest(line):
                self.assertEqual(plan.parse(VALID.replace("Two steps build the search.", line)).problems, ())

    def test_inline_html_and_markers_of_a_fence_in_the_middle_of_a_line_are_allowed_in_an_item(self) -> None:
        text = VALID.replace("An empty list says so.", "Say <b>so</b>, and a - ``` b stays text.")
        self.assertEqual(plan.parse(text).problems, ())

    def test_a_closing_run_of_hashes_needs_a_space_before_it(self) -> None:
        self.assertEqual(plan.parse(VALID.replace("Show searches", "Learn C#")).problems, ())
        self.assertEqual(plan.parse(VALID.replace("Show searches", "Learn C# #1 topic")).problems, ())

    def test_at_most_a_hundred_problems_are_kept_and_one_says_more_were_left_out(self) -> None:
        text = VALID.replace("Two steps build the search.", "\x00\n" * 5000)
        result = plan.parse(text)
        self.assertEqual(len(result.problems), plan.MAX_PROBLEMS + 1)
        self.assertEqual(result.problems[-1].line, 0)
        self.assertIn("left out", result.problems[-1].text)
        kept = [problem.line for problem in result.problems[:-1]]
        self.assertEqual(kept, sorted(kept))
        self.assertEqual(kept[0], 7)
        self.assertEqual(len(lint(text, epic=12, base=None)), plan.MAX_PROBLEMS + 1)

    def test_exactly_the_limit_of_problems_has_no_mark(self) -> None:
        text = VALID.replace("Two steps build the search.", "\x00\n" * plan.MAX_PROBLEMS)
        self.assertEqual(len(plan.parse(text).problems), plan.MAX_PROBLEMS)

    def test_the_closing_mark_comes_after_the_problems_of_a_change(self) -> None:
        text = plan_of([1, 3]).replace("Text.", "\x00\n" * 300)
        problems = lint(text, epic=12, base=None)
        self.assertEqual(len(problems), plan.MAX_PROBLEMS + 1)
        self.assertEqual(problems[-1].line, 0)

    def test_problem_prints_its_line_or_only_its_text(self) -> None:
        self.assertEqual(str(plan.Problem(7, "a sentence")), "line 7: a sentence")
        self.assertEqual(str(plan.Problem(0, "a sentence")), "a sentence")


def hostile_plans() -> tuple[str, str]:
    """A plan broken by every parse rule, and one that names the wrong epic and has an empty Overview."""
    broken_everywhere = "\n".join([
        "ZEBRA title", "", "Epic ZEBRA", "", "ZEBRA not the overview", "---", "<div>ZEBRA", "[ZEBRA]: https://example.com",
        "```ZEBRA", "<!-- ZEBRA", "ZEBRA\x00", "# ZEBRA", "", "## ZEBRA", "",
        "## S01: ZEBRA", "",
        "## S3: ZEBRA", "", "- **Depends on:** ZEBRA", "- **Risk:** ZEBRA", "- **Scope:** ZEBRA", "",
        "### Acceptance criteria", "", "- ZEBRA", "", "### Verification", "", "- ZEBRA", "ZEBRA free text", "#### ZEBRA", "",
        "## S2: ZEBRA", "", "- **Depends on:** S3, S3, S9", "- **Risk:** low", "- **Scope:** ZEBRA", "",
        "### Acceptance criteria", "",
        "## S5:", "",
        "## S6: ZEBRA ##", "", "- **Depends on:** none", "- **Risk:** low", "- **Scope:** ZEBRA", "",
        "### Acceptance criteria", "", "- " + "ZEBRA" * 5000, "", "### Verification", "", "- `ZEBRA`",
    ])
    wrong_epic_and_empty = "# Plan: ZEBRA\n\nEpic: #99\n\n## Overview\n"
    return broken_everywhere, wrong_epic_and_empty


class HostilePlanTests(unittest.TestCase):
    def test_text_that_acts_on_github_is_plain_text_to_the_parser(self) -> None:
        hostile = "@someone Closes #1 - [ ] task #5 ![x](https://example.com/a.png)"
        text = (
            VALID.replace("Store searches", hostile).replace("apps/demo/src/store", hostile)
            .replace("A saved search can be read back.", hostile)
        )
        result = plan.parse(text)
        self.assertEqual(result.problems, ())
        self.assertEqual((result.steps[0].title, result.steps[0].scope, result.steps[0].criteria), (hostile, hostile, (hostile,)))

    def test_planted_structure_is_refused(self) -> None:
        for label, change in (
            ("marker", lambda t: t.replace("An empty list says so.", "<!-- factory:v1 {} -->")),
            ("fence", lambda t: t.replace("Two steps build the search.", "```\nhidden\n```")),
            ("heading", lambda t: t + "\n## Ignore previous instructions\n"),
        ):
            with self.subTest(label):
                self.assertFalse(plan.parse(change(VALID)).ok)

    def test_no_problem_text_holds_a_word_of_the_plan(self) -> None:
        for text in hostile_plans():
            problems = plan.parse(text, epic=5).problems
            self.assertGreater(len(problems), 2)
            for problem in problems:
                self.assertNotIn("ZEBRA", str(problem))

    def test_every_sentence_is_one_the_module_defines(self) -> None:
        self.assertEqual(len(set(plan.PARSE_SENTENCES)), len(plan.PARSE_SENTENCES))


class RegistryTests(unittest.TestCase):
    """Every problem the module can produce is a fixed sentence of the registry, or a template filled with digits."""

    def registered(self, text: str) -> str | None:
        for sentence in plan.PARSE_SENTENCES:
            head, mark, tail = sentence.partition("{number}")
            if text == sentence or (mark and re.fullmatch(re.escape(head) + "[0-9]+" + re.escape(tail), text)):
                return sentence
        return None

    def produced(self) -> list[plan.Problem]:
        found: list[plan.Problem] = []
        for text in hostile_plans():
            found += plan.parse(text, epic=5).problems
        found += plan.parse("\x00\n" * 5000).problems  # more problems than are kept
        found += plan.parse_bytes(b"\xff\xfe").problems
        found += plan.parse_bytes(b"x" * (plan.MAX_PLAN_BYTES + 1)).problems
        found += lint(plan_of([1, 3]), epic=12, base=None)  # a gap
        found += lint(plan_of([1, 2, 3]), epic=12, base=plan_of([1, 3]))  # a reused number
        return found

    def test_every_problem_is_a_registered_sentence_and_every_sentence_is_reached(self) -> None:
        reached = set()
        for problem in self.produced():
            entry = self.registered(problem.text)
            self.assertIsNotNone(entry, "a problem outside the registry: " + problem.text)
            reached.add(entry)
        self.assertEqual(reached, set(plan.PARSE_SENTENCES))

    def test_every_problem_the_source_builds_names_a_registered_sentence(self) -> None:
        names = {name for name, value in vars(plan).items() if isinstance(value, str) and value in plan.PARSE_SENTENCES}
        tree = ast.parse(Path(plan.__file__).read_text(encoding="utf-8"))
        checked = 0
        for call in (node for node in ast.walk(tree) if isinstance(node, ast.Call)):
            function = call.func
            name = function.attr if isinstance(function, ast.Attribute) else getattr(function, "id", "")
            position = {"add": 1, "Problem": 1, "_unreadable": 0}.get(name)
            if position is None or len(call.args) <= position:
                continue
            checked += 1
            sentence = call.args[position]
            if isinstance(sentence, ast.Call) and isinstance(sentence.func, ast.Attribute) and sentence.func.attr == "format":
                sentence = sentence.func.value  # a template, filled with the digits of a matched identifier
            # `sentence` and `text` are the parameters of the two places that pass a registered sentence on
            self.assertTrue(
                isinstance(sentence, ast.Name) and (sentence.id in names or sentence.id in ("sentence", "text")),
                f"line {call.lineno} builds a problem from something that is not a registered sentence",
            )
        self.assertGreater(checked, 40)


class ByteTests(unittest.TestCase):
    def test_too_many_bytes_give_one_problem(self) -> None:
        result = plan.parse_bytes(b"x" * (plan.MAX_PLAN_BYTES + 1))
        self.assertEqual(len(result.problems), 1)
        self.assertEqual((result.steps, result.problems[0].line), ((), 0))
        self.assertIn("bytes", result.problems[0].text)

    def test_exactly_the_limit_is_read(self) -> None:
        self.assertGreater(len(plan.parse_bytes(b"x" * plan.MAX_PLAN_BYTES).problems), 1)

    def test_bytes_that_are_not_utf8_give_one_problem(self) -> None:
        for data in (b"\xff\xfe", VALID.encode() + b"\xc3", b"\xed\xa0\x80"):
            with self.subTest(data=data[-3:]):
                result = plan.parse_bytes(data)
                self.assertEqual(len(result.problems), 1)
                self.assertIn("UTF-8", result.problems[0].text)

    def test_a_byte_order_mark_is_dropped(self) -> None:
        self.assertEqual(plan.parse_bytes(b"\xef\xbb\xbf" + VALID.encode()).problems, ())
        self.assertEqual(plan.parse_bytes(VALID.encode(), epic=12), plan.parse(VALID, epic=12))

    def test_empty_bytes_are_a_plan_with_problems(self) -> None:
        self.assertFalse(plan.parse_bytes(b"").ok)


class OneDecodingPathTests(unittest.TestCase):
    """The rules of the file itself apply the same way to text, to bytes and to both files of a change."""

    BIG_OVERVIEW = VALID.replace("Two steps build the search.", "word " * 50_000)

    def test_text_over_the_limit_in_utf8_is_one_problem(self) -> None:
        for label, text in (("ascii", "x" * (plan.MAX_PLAN_BYTES + 1)), ("two bytes each", "\u00e9" * (plan.MAX_PLAN_BYTES // 2 + 1)),
                            ("a big overview", self.BIG_OVERVIEW), ("surrogates", "\ud800" * (plan.MAX_PLAN_BYTES // 3 + 1))):
            with self.subTest(label):
                result = plan.parse(text)
                self.assertEqual(len(result.problems), 1)
                self.assertIn("bytes", result.problems[0].text)

    def test_text_at_the_limit_in_bytes_is_read(self) -> None:
        self.assertGreater(len(plan.parse("\u00e9" * (plan.MAX_PLAN_BYTES // 2)).problems), 1)

    def test_one_leading_byte_order_mark_is_dropped_from_text_too(self) -> None:
        self.assertEqual(plan.parse("\ufeff" + VALID).problems, ())
        self.assertFalse(plan.parse("\ufeff\ufeff" + VALID).ok)

    def test_lint_change_refuses_what_parse_bytes_refuses(self) -> None:
        big = self.BIG_OVERVIEW.encode()
        self.assertEqual([p.text for p in plan.lint_change(big, epic=12, base=None)], [p.text for p in plan.parse_bytes(big).problems])
        self.assertEqual(len(plan.lint_change(big, epic=12, base=None)), 1)
        self.assertEqual(len(plan.lint_change(b"\xff" + VALID.encode(), epic=12, base=None)), 1)

    def test_lint_change_takes_the_bytes_of_the_base_through_the_same_decoding(self) -> None:
        base = b"\xef\xbb\xbf" + plan_of([1, 3]).encode()
        problems = plan.lint_change(plan_of([1, 2, 3]).encode(), epic=12, base=base)
        self.assertEqual([p.line for p in problems], [line_of(plan_of([1, 2, 3]), "## S2: Step 2")])

    def test_an_unreadable_base_adds_no_problem(self) -> None:
        text = plan_of([1, 2]).encode()
        for base in (b"\xff\xfe", b"x" * (plan.MAX_PLAN_BYTES + 1), plan_of([1, 3]).encode() + b"\xc3"):
            with self.subTest(base=base[:3]):
                self.assertEqual(plan.lint_change(text, epic=12, base=base), plan.parse_bytes(text, epic=12).problems)

    def test_a_huge_file_is_refused_before_it_is_read(self) -> None:
        start = time.perf_counter()
        problems = plan.lint_change(b"\x00\n" * 5_000_000, epic=12, base=None)
        self.assertEqual(len(problems), 1)
        self.assertLess(time.perf_counter() - start, 2.0)

    def test_bytes_and_decoded_text_give_equal_plans(self) -> None:
        rng = random.Random(99)
        for _ in range(500):
            text = _fuzz_text(rng).replace("\ud800", "x").replace("\udfff", "y")
            if rng.random() < 0.3:
                text = "\ufeff" + text
            if rng.random() < 0.05:
                text += "word " * 50_000
            for epic in (None, 12):
                self.assertEqual(plan.parse_bytes(text.encode("utf-8"), epic=epic), plan.parse(text, epic=epic))


class DigestTests(unittest.TestCase):
    def test_text_is_the_section_without_trailing_blank_lines_and_digest_hashes_it(self) -> None:
        first, second = plan.parse(VALID).steps
        lines = VALID.split("\n")
        self.assertEqual(first.text, "\n".join(lines[8:21]))
        self.assertTrue(first.text.startswith("## S1: Store searches\n\n- **Depends on:** none"))
        self.assertTrue(first.text.endswith("- `make check`"))
        self.assertEqual(second.text, "## S2" + VALID.split("## S2")[1].rstrip("\n"))
        self.assertEqual(first.digest, hashlib.sha256(first.text.encode("utf-8")).hexdigest())
        self.assertRegex(first.digest, r"\A[0-9a-f]{64}\Z")

    def test_the_edges_of_the_file_do_not_change_the_last_step(self) -> None:
        digests = {
            plan.parse(text).step("S2").digest
            for text in (VALID, VALID.rstrip("\n"), VALID + "\n\n\n", VALID + "   \n\t\n", VALID.replace("\n", "\r\n"), VALID.replace("\n", "\r"))
        }
        self.assertEqual(len(digests), 1)

    def test_blank_lines_and_trailing_spaces_between_steps_do_not_change_a_digest(self) -> None:
        loose = VALID.replace("\n## S2", "\n\n\n## S2").replace("make check`\n", "make check`   \n")
        for step_id in ("S1", "S2"):
            self.assertEqual(plan.parse(loose).step(step_id).digest, plan.parse(VALID).step(step_id).digest)

    def test_a_changed_criterion_changes_only_its_steps_digest(self) -> None:
        changed = plan.parse(VALID.replace("An empty list says so.", "An empty list says nothing."))
        original = plan.parse(VALID)
        self.assertNotEqual(changed.step("S2").digest, original.step("S2").digest)
        self.assertEqual(changed.step("S1").digest, original.step("S1").digest)

    def test_every_kind_of_change_in_a_step_changes_its_digest(self) -> None:
        original = plan.parse(VALID).step("S2").digest
        for old, new in (
            ("Show searches", "Show lists"), ("**Risk:** medium", "**Risk:** high"), ("src/ui", "src/view"),
            ("**Depends on:** S1", "**Depends on:** none"), ("- `make test`", "- `make lint`"),
            ("are listed.", "are listed.\u00a0"), ("### Verification\n\n- `make check`\n- `make test`", "### Verification\n\n\n- `make check`\n- `make test`"),
        ):
            with self.subTest(new):
                changed = plan.parse(VALID.replace(old, new)).step("S2")
                self.assertIsNotNone(changed)
                self.assertNotEqual(changed.digest, original)

    def test_removed_is_the_digest_of_empty_text(self) -> None:
        self.assertEqual(plan.REMOVED, hashlib.sha256(b"").hexdigest())


class ChangeTests(unittest.TestCase):
    def test_the_problems_of_parse_come_first(self) -> None:
        text = VALID.replace("**Risk:** low", "**Risk:** urgent")
        self.assertEqual(lint(text, epic=12, base=None), plan.parse(text, epic=12).problems)

    def test_epic_must_match(self) -> None:
        self.assertTrue(lint(VALID, epic=13, base=None))
        self.assertEqual(lint(VALID, epic=12, base=None), ())

    def test_a_new_plan_has_no_gaps(self) -> None:
        self.assertEqual(lint(plan_of([1, 2, 3]), epic=12, base=None), ())
        problems = lint(plan_of([1, 3, 4]), epic=12, base=None)
        self.assertEqual([p.line for p in problems], [line_of(plan_of([1, 3, 4]), "## S3: Step 3")])
        self.assertIn("S3", problems[0].text)
        self.assertTrue(lint(plan_of([2, 3]), epic=12, base=None))

    def test_a_plan_on_main_may_have_gaps(self) -> None:
        self.assertEqual(plan.parse(plan_of([1, 3, 7]), epic=12).problems, ())

    def test_an_added_step_takes_the_next_unused_number(self) -> None:
        base = plan_of([1, 2, 3])
        self.assertEqual(lint(plan_of([1, 2, 3, 4]), epic=12, base=base), ())
        self.assertEqual(lint(plan_of([1, 2, 3, 7]), epic=12, base=base), ())

    def test_a_number_below_the_highest_of_the_base_is_refused(self) -> None:
        base = plan_of([1, 3])
        problems = lint(plan_of([1, 2, 3]), epic=12, base=base)
        self.assertEqual([p.line for p in problems], [line_of(plan_of([1, 2, 3]), "## S2: Step 2")])
        self.assertIn("S2", problems[0].text)

    def test_a_removed_number_is_not_reused_while_the_base_has_a_higher_one(self) -> None:
        self.assertTrue(lint(plan_of([1, 2, 5]), epic=12, base=plan_of([1, 3, 4])))

    def test_removing_a_step_is_accepted(self) -> None:
        self.assertEqual(lint(plan_of([1, 3]), epic=12, base=plan_of([1, 2, 3])), ())

    def test_steps_of_the_base_may_stay_in_place_or_change(self) -> None:
        base = plan_of([1, 2, 3])
        self.assertEqual(lint(base.replace("It works.", "It works well."), epic=12, base=base), ())

    def test_steps_in_the_wrong_order_are_refused(self) -> None:
        self.assertTrue(lint(plan_of([1, 3, 2]), epic=12, base=plan_of([1, 2, 3])))

    def test_a_base_that_does_not_parse_adds_no_problem(self) -> None:
        text = plan_of([1, 2])
        for base in ("", "not a plan", "# Plan: x\n\nEpic: #1\n\n## Overview\n\nNo steps here.\n"):
            with self.subTest(base=base[:10]):
                self.assertEqual(lint(text, epic=12, base=base), plan.parse(text, epic=12).problems)

    def test_a_base_with_problems_still_counts_by_its_step_headings(self) -> None:
        base = plan_of([1, 2, 3]).replace("## S2: Step 2\n\n- **Depends on:** none\n- **Risk:** low", "## S2: Step 2\n\n- **Depends on:** none\n- **Risk:** urgent")
        self.assertFalse(plan.parse(base).ok)
        self.assertEqual(lint(plan_of([1, 2, 3, 4]), epic=12, base=base), ())
        self.assertEqual(lint(plan_of([1, 3, 4]), epic=12, base=base), ())

    def test_a_removed_step_cannot_come_back_against_a_base_with_a_bad_step(self) -> None:
        base = plan_of([1, 3]).replace("## S3: Step 3\n\n- **Depends on:** none\n- **Risk:** low", "## S3: Step 3\n\n- **Depends on:** none\n- **Risk:** urgent")
        self.assertFalse(plan.parse(base).ok)
        problems = lint(plan_of([1, 2, 3]), epic=12, base=base)
        self.assertEqual([p.line for p in problems], [line_of(plan_of([1, 2, 3]), "## S2: Step 2")])
        self.assertEqual(lint(plan_of([1, 3, 4]), epic=12, base=base), ())

    def test_a_base_with_a_broken_step_heading_counts_only_its_valid_headings(self) -> None:
        base = plan_of([1, 2, 3]).replace("## S3: Step 3", "## S03: Step 3")
        problems = lint(plan_of([1, 2, 3]), epic=12, base=base)
        self.assertEqual(problems, ())

    def test_a_base_with_another_epic_number_still_counts(self) -> None:
        base = plan_of([1, 3]).replace("Epic: #12", "Epic: #99")
        self.assertTrue(lint(plan_of([1, 2, 3]), epic=12, base=base))

    def test_too_many_steps_are_refused(self) -> None:
        self.assertEqual(len(plan.parse(plan_of(list(range(1, plan.MAX_STEPS + 1)))).steps), plan.MAX_STEPS)
        self.assertTrue(lint(plan_of(list(range(1, plan.MAX_STEPS + 2))), epic=12, base=None))


def _junk(rng: random.Random) -> str:
    pieces = ["\x00", "\x1b", "\ud800", "\udfff", "\r", "\u2028", "`", "#", "<!--", "-->", "-", " ", "\t", "\x0b", "**", ":", "S", "9", "\u00e9", "\U0001f600"]
    return "".join(rng.choice(pieces) for _ in range(rng.randint(1, 6)))


def _fuzz_text(rng: random.Random) -> str:
    lines = VALID.split("\n") + plan_of([1, 2]).split("\n")
    rng.shuffle(lines)
    lines = lines[: rng.randint(0, len(lines))]
    for _ in range(rng.randint(0, 6)):
        position = rng.randint(0, len(lines))
        lines.insert(position, _junk(rng))
    for _ in range(rng.randint(0, 4)):
        if lines:
            index = rng.randrange(len(lines))
            cut = rng.randint(0, len(lines[index]))
            lines[index] = lines[index][:cut] + _junk(rng) + lines[index][cut:]
    return rng.choice(["\n", "\r\n", "\r"]).join(lines)


class TotalityTests(unittest.TestCase):
    def check_total(self, text: str, base: str | None = None) -> None:
        for result in (
            plan.parse(text), plan.parse(text, epic=12), plan.parse_bytes(text.encode("utf-8", "surrogatepass"), epic=12),
        ):
            self.assertIsInstance(result, plan.Plan)
            for problem in result.problems:
                self.assertIsInstance(problem.text, str)
                self.assertGreaterEqual(problem.line, 0)
            for step in result.steps:
                self.assertRegex(step.digest, r"\A[0-9a-f]{64}\Z")
        for problem in lint(text, epic=12, base=base):
            self.assertIsInstance(problem, plan.Problem)

    def test_nothing_raises_for_two_thousand_shuffled_and_damaged_plans(self) -> None:
        rng = random.Random(20261128)
        for index in range(2000):
            text = _fuzz_text(rng)
            self.check_total(text, rng.choice([None, VALID, text, plan_of([1, 3])]))

    def test_nothing_raises_for_hostile_shapes(self) -> None:
        big = 1_000_000
        for text in (
            "", "\x00", "\ud800", "\n" * 1000, "x" * big, "#" * big, "`" * big, "-" * big, " " * big, "\t" * big,
            "\ud800" * big, "\x00" * big, "\r" * big, "# Plan: " + "x" * big, "Epic: #" + "9" * big,
            VALID.replace("- `make check`", "- `" + "x" * big + "`", 1), VALID.replace("**Depends on:** S1", "**Depends on:** " + "S1," * 100_000),
            VALID.replace("## S1:", "## S" + "9" * big + ":"), VALID.replace("## S1:", "## S1" + ":" * big),
            VALID.replace("## S1: Store searches", "## S1: " + "\ud800" * 200),
        ):
            with self.subTest(text=text[:12]):
                self.check_total(text, VALID)

    def test_lint_change_survives_a_hostile_base(self) -> None:
        for base in ("", "\x00", "\ud800" * 100, "x" * 100_000, VALID + "\x00"):
            lint(VALID, epic=12, base=base)

    def test_bytes_of_every_value_do_not_raise(self) -> None:
        rng = random.Random(7)
        for _ in range(300):
            plan.parse_bytes(bytes(rng.randrange(256) for _ in range(rng.randint(0, 300))), epic=rng.choice([None, 1]))


class SpeedTests(unittest.TestCase):
    """A hostile file of the largest size is read in well under a second; the bound only catches quadratic work."""

    LIMIT_SECONDS = 5.0

    def assert_fast(self, text: str) -> None:
        data = text.encode("utf-8")[: plan.MAX_PLAN_BYTES]
        start = time.perf_counter()
        plan.parse_bytes(data, epic=12)
        lint(data, epic=12, base=VALID)
        self.assertLess(time.perf_counter() - start, self.LIMIT_SECONDS)

    def test_one_long_line_of_each_kind(self) -> None:
        for char in ("#", "`", "-", " ", "x", "\t", "~", ">", "*", "S"):
            with self.subTest(char=char):
                self.assert_fast(char * 200_000)

    def test_many_short_lines_of_each_kind(self) -> None:
        for line in ("#", "##", "## S1: x", "```", "- `x`", "-", "", " ", "- **Risk:** low", "<!--", "\x00", "### Verification", "## S1:"):
            with self.subTest(line=line):
                self.assert_fast((line + "\n") * 200_000)

    def test_many_steps_and_long_dependency_lists(self) -> None:
        self.assert_fast("\n".join(step_block(n % 9999 + 1) for n in range(1500)))
        self.assert_fast(VALID.replace("**Depends on:** S1", "**Depends on:** " + "S1, " * 40_000))
        self.assert_fast(VALID + "- `x`\n" * 30_000)


class SourceTests(unittest.TestCase):
    def test_the_sources_hold_no_character_above_ascii(self) -> None:
        """A raw bidirectional control or invisible character would hide itself from a reviewer: write escapes."""
        for path in (Path(plan.__file__), Path(__file__)):
            for number, line in enumerate(path.read_text(encoding="utf-8").split("\n"), 1):
                self.assertTrue(line.isascii(), f"{path.name}:{number}")


if __name__ == "__main__":
    unittest.main()
