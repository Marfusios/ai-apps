"""Tests for the plan format's parser: the rules, the digests, totality and the rules of a change."""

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
        self.assertEqual(len(result.steps), 2)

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
    ("17 line separator", lambda t: t.replace("Two steps", "Two steps"), 7, "control character"),
    ("17 bidirectional override", lambda t: t.replace("Two steps", "Two‮steps"), 7, "control character"),
    ("17 lone surrogate", lambda t: t.replace("Two steps", "Two\ud800steps"), 7, "control character"),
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

    def test_a_step_with_a_problem_is_not_among_the_steps(self) -> None:
        result = plan.parse(VALID.replace("**Risk:** medium", "**Risk:** urgent"))
        self.assertEqual([step.id for step in result.steps], ["S1"])
        self.assertFalse(result.ok)

    def test_problem_prints_its_line_or_only_its_text(self) -> None:
        self.assertEqual(str(plan.Problem(7, "a sentence")), "line 7: a sentence")
        self.assertEqual(str(plan.Problem(0, "a sentence")), "a sentence")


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
        lines = [
            "# Plan ZEBRAWORD", "", "Epic ZEBRAWORD", "", "## Overview ZEBRAWORD", "ZEBRAWORD <!-- ZEBRAWORD -->", "```ZEBRAWORD",
            "# ZEBRAWORD", "## S01: ZEBRAWORD", "- **Depends on:** ZEBRAWORD", "- **Risk:** ZEBRAWORD", "- **Scope:** ZEBRAWORD",
            "ZEBRAWORD\x00", "#### ZEBRAWORD", "- ZEBRAWORD", "### Acceptance criteria", "- ZEBRAWORD",
            "### Verification", "- ZEBRAWORD", "## S1: ZEBRAWORD", "- **Depends on:** ZEBRAWORD, S1, S1", "## ZEBRAWORD",
        ]
        problems = plan.parse("\n".join(lines), epic=5).problems
        self.assertGreater(len(problems), 10)
        for problem in problems:
            self.assertNotIn("ZEBRAWORD", problem.text)
            self.assertNotIn("ZEBRA", str(problem))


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
            ("- **Risk:** medium\n", "- **Risk:** medium  \n"), ("### Verification\n\n- `make check`\n- `make test`", "### Verification\n\n\n- `make check`\n- `make test`"),
        ):
            with self.subTest(new):
                changed = plan.parse(VALID.replace(old, new)).step("S2")
                if changed is not None:
                    self.assertNotEqual(changed.digest, original)

    def test_removed_is_the_digest_of_empty_text(self) -> None:
        self.assertEqual(plan.REMOVED, hashlib.sha256(b"").hexdigest())


class ChangeTests(unittest.TestCase):
    def test_the_problems_of_parse_come_first(self) -> None:
        text = VALID.replace("**Risk:** low", "**Risk:** urgent")
        self.assertEqual(plan.lint_change(text, epic=12, base=None), plan.parse(text, epic=12).problems)

    def test_epic_must_match(self) -> None:
        self.assertTrue(plan.lint_change(VALID, epic=13, base=None))
        self.assertEqual(plan.lint_change(VALID, epic=12, base=None), ())

    def test_a_new_plan_has_no_gaps(self) -> None:
        self.assertEqual(plan.lint_change(plan_of([1, 2, 3]), epic=12, base=None), ())
        problems = plan.lint_change(plan_of([1, 3, 4]), epic=12, base=None)
        self.assertEqual([p.line for p in problems], [line_of(plan_of([1, 3, 4]), "## S3: Step 3")])
        self.assertIn("S3", problems[0].text)
        self.assertTrue(plan.lint_change(plan_of([2, 3]), epic=12, base=None))

    def test_a_plan_on_main_may_have_gaps(self) -> None:
        self.assertEqual(plan.parse(plan_of([1, 3, 7]), epic=12).problems, ())

    def test_an_added_step_takes_the_next_unused_number(self) -> None:
        base = plan_of([1, 2, 3])
        self.assertEqual(plan.lint_change(plan_of([1, 2, 3, 4]), epic=12, base=base), ())
        self.assertEqual(plan.lint_change(plan_of([1, 2, 3, 7]), epic=12, base=base), ())

    def test_a_number_below_the_highest_of_the_base_is_refused(self) -> None:
        base = plan_of([1, 3])
        problems = plan.lint_change(plan_of([1, 2, 3]), epic=12, base=base)
        self.assertEqual([p.line for p in problems], [line_of(plan_of([1, 2, 3]), "## S2: Step 2")])
        self.assertIn("S2", problems[0].text)

    def test_a_removed_number_is_not_reused_while_the_base_has_a_higher_one(self) -> None:
        self.assertTrue(plan.lint_change(plan_of([1, 2, 5]), epic=12, base=plan_of([1, 3, 4])))

    def test_removing_a_step_is_accepted(self) -> None:
        self.assertEqual(plan.lint_change(plan_of([1, 3]), epic=12, base=plan_of([1, 2, 3])), ())

    def test_steps_of_the_base_may_stay_in_place_or_change(self) -> None:
        base = plan_of([1, 2, 3])
        self.assertEqual(plan.lint_change(base.replace("It works.", "It works well."), epic=12, base=base), ())

    def test_steps_in_the_wrong_order_are_refused(self) -> None:
        self.assertTrue(plan.lint_change(plan_of([1, 3, 2]), epic=12, base=plan_of([1, 2, 3])))

    def test_a_base_that_does_not_parse_adds_no_problem(self) -> None:
        text = plan_of([1, 2])
        for base in ("", "not a plan", plan_of([1, 2]).replace("Epic: #12", "Epic: x"), VALID.replace("**Risk:** low", "**Risk:** urgent")):
            with self.subTest(base=base[:10]):
                self.assertEqual(plan.lint_change(text, epic=12, base=base), plan.parse(text, epic=12).problems)

    def test_a_base_with_another_epic_number_still_counts(self) -> None:
        base = plan_of([1, 3]).replace("Epic: #12", "Epic: #99")
        self.assertTrue(plan.lint_change(plan_of([1, 2, 3]), epic=12, base=base))

    def test_too_many_steps_are_refused(self) -> None:
        self.assertEqual(len(plan.parse(plan_of(list(range(1, plan.MAX_STEPS + 1)))).steps), plan.MAX_STEPS)
        self.assertTrue(plan.lint_change(plan_of(list(range(1, plan.MAX_STEPS + 2))), epic=12, base=None))


def _junk(rng: random.Random) -> str:
    pieces = ["\x00", "\x1b", "\ud800", "\udfff", "\r", " ", "`", "#", "<!--", "-->", "-", " ", "\t", "\x0b", "**", ":", "S", "9", "é", "\U0001f600"]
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
        for problem in plan.lint_change(text, epic=12, base=base):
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
            plan.lint_change(VALID, epic=12, base=base)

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
        plan.lint_change(data.decode("utf-8", "ignore"), epic=12, base=VALID)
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


if __name__ == "__main__":
    unittest.main()
