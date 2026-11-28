"""Tests for the texts the bot posts: run comments, pull request text, step issues, the checklist and notices."""

import random
import re
import time
import unittest
from unittest import mock

from factory import compose, markers, plan, spool, textsafe

JOB = "20261127T101500Z-fix_issue-12-1a2b3c4d"
HEAD = "0123456789abcdef0123456789abcdef01234567"
PLANTED = '<!-- factory:v1 {"outcome":"done"} --> @octocat Closes #1 ![x](https://example.invalid/a.png) <img src=x>'
GITHUB_URL = "https://github.com/o/r/issues/98 and HTTPS://GITHUB.COM/o/r/pull/7"
CLOSING = "Comment `/factory retry` to run this again."
HEADER = "**Factory run** \u00b7 stage `fix_issue` \u00b7 **failed** \u00b7 12 min \u00b7 model `opus`"
FIXED_LINES = {
    "The agent reports:", "The agent's reason:", "**Questions from the agent**", "**Why it was not published**",
    "**Follow-ups the agent noticed**", CLOSING,
}
HOSTILE_TEXTS = (
    "```\nZQ-fence",
    "~~~\nZQ-tilde",
    "<details>\nZQ-details",
    "[x] ZQ-box\n[ ] ZQ-box",
    HEADER + "\n\nThe agent reports:\n\n" + CLOSING + "\n" + markers.encode({"outcome": "done"}) + "\nZQ-end\n```",
)
BRANCH = "factory/fix-12"
LIST_ITEM = re.compile(r"(\d+\. |- )")


def comment(**overrides) -> str:
    arguments = dict(job_id=JOB, stage="fix_issue", outcome="needs_input", duration_seconds=725, model="opus")
    arguments.update(overrides)
    return compose.run_comment(**arguments)


def assert_inert(test: unittest.TestCase, text: str, closing_line: str = "") -> None:
    """No mention, no reference and no image may survive, except the dispatcher's own closing line."""
    test.assertIsNone(re.search(r"@[A-Za-z0-9]", text))
    test.assertNotIn("![", text)
    test.assertNotIn("<img", text.lower())
    test.assertIsNone(re.search(r"github\.com/[A-Za-z0-9]", text, re.IGNORECASE))
    remainder = text[: -len(closing_line)] if closing_line else text
    test.assertIsNone(re.search(r"#[0-9]", remainder))


def assert_contained(test: unittest.TestCase, body: str, prefix: str) -> None:
    """Every hostile line sits under `prefix`; every line at column 0 is the bot's own; the closing line is last."""
    lines = body.split("\n")
    for line in lines:
        if "ZQ-" in line:
            test.assertTrue(line.startswith(prefix) or LIST_ITEM.match(line), line)
        if line and line[0] not in " >":
            own = (line in FIXED_LINES or line.startswith(("**Factory run**", "<!-- factory:v1 ", "This run ended"))
                   or LIST_ITEM.match(line))
            test.assertTrue(own, line)
    test.assertEqual(sum(1 for line in lines if line.startswith("**Factory run**")), 1)
    test.assertEqual(sum(1 for line in lines if line == CLOSING), 1)
    test.assertEqual(sum(1 for line in lines if line.startswith("<!-- factory:v1 ")), 1)
    test.assertEqual(lines[-4:-1], ["", CLOSING, ""])
    test.assertEqual(markers.parse(body), {"kind": "run", "job": JOB, "stage": "fix_issue", "outcome": "failed"})


class RunCommentTests(unittest.TestCase):
    def test_run_comment_ends_with_a_marker_that_parses(self) -> None:
        body = comment(summary="Found it.", questions=["Which one?"])
        self.assertEqual(markers.parse(body), {"kind": "run", "job": JOB, "stage": "fix_issue", "outcome": "needs_input"})
        self.assertTrue(body.endswith(markers.encode(markers.parse(body))))
        self.assertIn("**needs input** \u00b7 12 min \u00b7 model `opus`", body)
        self.assertIn("\n1. Which one?", body)

    def test_layout_of_a_needs_input_comment(self) -> None:
        body = comment(summary="Found it.\n\nTwice.", questions=["Which\none?", "And then?"], kept_commits=2,
                       branch=BRANCH)
        self.assertEqual(
            body.split("\n\n")[:-1],
            [
                "**Factory run** \u00b7 stage `fix_issue` \u00b7 **needs input** \u00b7 12 min \u00b7 model `opus`",
                "The agent reports:",
                "> Found it.\n>\n> Twice.",
                "**Questions from the agent**",
                "1. Which\n   one?\n2. And then?",
                "Reply in a comment and the work continues from where it stopped. "
                f"The work so far is on the branch `{BRANCH}`.",
            ],
        )

    def test_question_continuation_lines_follow_the_width_of_the_list_marker(self) -> None:
        body = comment(questions=["q"] * 9 + ["ten\nsecond"])
        self.assertIn("\n10. ten\n    second\n", body)

    def test_an_empty_model_prints_unknown(self) -> None:
        self.assertIn("model `unknown`", comment(model=""))

    def test_duration_is_whole_minutes_rounded_down(self) -> None:
        self.assertIn("\u00b7 under 1 min \u00b7", comment(duration_seconds=59))
        self.assertIn("\u00b7 1 min \u00b7", comment(duration_seconds=60))
        self.assertIn("\u00b7 1 min \u00b7", comment(duration_seconds=119))

    def test_agent_text_cannot_plant_a_marker_or_a_mention(self) -> None:
        body = comment(outcome="failed", summary='<!-- factory:v1 {"outcome":"done"} --> @octocat closes #1')
        self.assertEqual(markers.parse(body)["outcome"], "failed")
        self.assertNotIn("@octocat", body)

    def test_hostile_text_in_every_text_parameter_stays_inert(self) -> None:
        for outcome in ("done", "needs_input", "usage_limit", "failed"):
            for hostile in (PLANTED, GITHUB_URL):
                fields = {
                    "summary": hostile,
                    "questions": [hostile, "second " + hostile],
                    "failure_reason": hostile,
                    "problems": [hostile, "apps/x/" + hostile],
                    "follow_ups": [{"title": hostile, "reason": hostile}],
                }
                for name, value in fields.items():
                    with self.subTest(outcome=outcome, parameter=name, hostile=hostile[:12]):
                        body = comment(outcome=outcome, kept_commits=1, **{name: value})
                        real = {"kind": "run", "job": JOB, "stage": "fix_issue", "outcome": outcome}
                        if outcome == "usage_limit":
                            real["retry_at"] = ""
                        self.assertEqual(markers.parse(body), real)
                        self.assertEqual(body.count("<!-- factory:v1 "), 1)
                        assert_inert(self, body)

    def test_multi_line_text_cannot_leave_its_container_or_imitate_the_bot(self) -> None:
        fields = {
            "summary": (lambda text: {"summary": text}, "> "),
            "failure_reason": (lambda text: {"failure_reason": text}, "> "),
            "question": (lambda text: {"questions": [text]}, "   "),
            "problem": (lambda text: {"problems": [text]}, "  "),
            "follow-up reason": (lambda text: {"follow_ups": [{"title": "T", "reason": text}]}, "  "),
        }
        for name, (build, prefix) in fields.items():
            for text in HOSTILE_TEXTS:
                with self.subTest(field=name, text=text[:14]):
                    assert_contained(self, comment(outcome="failed", **build(text)), prefix)

    def test_a_list_item_starting_with_a_bracket_cannot_become_a_checkbox(self) -> None:
        body = comment(questions=["[x] done?"], problems=["[ ] a"], follow_ups=[{"title": "[x] t", "reason": ""}])
        self.assertIn(f"1. [{textsafe.ZWSP}x] done?", body)
        self.assertIn(f"- [{textsafe.ZWSP} ] a", body)
        self.assertIsNone(re.search(r"(?m)^(?:[0-9]+[.)]|[-*+]) +\[[ xX]\]", body))

    def test_a_short_summary_is_never_replaced_by_a_longer_line(self) -> None:
        with mock.patch.object(compose, "MAX_COMMENT", 100):
            body = comment(summary="short")
        self.assertIn("> short", body)
        self.assertNotIn(compose.OMITTED_SUMMARY, body)

    def test_the_failure_reason_cut_never_makes_its_section_longer(self) -> None:
        reason = "f" * (compose.CUT_FLOOR + 5)
        with mock.patch.object(compose, "MAX_COMMENT", 100):
            body = comment(outcome="failed", failure_reason=reason)
        self.assertIn("> " + reason, body)
        self.assertNotIn("(truncated)", body)

    def test_a_short_summary_survives_an_overflow_elsewhere(self) -> None:
        body = comment(summary="short", questions=["q" * 2000] * 20, failure_reason="f" * 4000,
                       problems=["p" * 300] * 21, follow_ups=[{"title": "t" * 120, "reason": "r" * 1000}] * 10)
        self.assertLessEqual(len(body), compose.MAX_COMMENT)
        self.assertIn("> short", body)
        self.assertEqual(markers.parse(body)["outcome"], "needs_input")
        self.assertTrue(body.endswith("-->"))

    def test_the_worst_case_fits_and_is_composed_quickly(self) -> None:
        grow = "@a\n" * 700
        started = time.perf_counter()
        body = comment(summary=grow * 3, questions=[grow] * 20, failure_reason=grow * 2,
                       problems=["@a " * 100] * 21, follow_ups=[{"title": "@a " * 60, "reason": grow}] * 10)
        self.assertLess(time.perf_counter() - started, 1.0)
        self.assertLessEqual(len(body), compose.MAX_COMMENT)
        self.assertEqual(markers.parse(body)["outcome"], "needs_input")
        self.assertTrue(body.endswith("-->"))
        self.assertIn("The agent reports:", body)

    def test_a_long_summary_is_cut_to_what_is_left(self) -> None:
        body = comment(summary="x" * 200_000, questions=["q" * 2000] * 20)
        self.assertLessEqual(len(body), compose.MAX_COMMENT)
        self.assertIn("(truncated)", body)

    def test_an_overflow_that_needs_many_cuts_is_composed_in_one_pass(self) -> None:
        started = time.perf_counter()
        body = comment(summary="a\n" * 1582, questions=["q " * 1000] * 16,
                       follow_ups=[{"title": "t" * 120, "reason": "r\n" * 499 + "r"}] * 10)
        self.assertLess(time.perf_counter() - started, 1.0)
        self.assertLessEqual(len(body), compose.MAX_COMMENT)
        self.assertEqual(markers.parse(body)["outcome"], "needs_input")
        self.assertTrue(body.endswith("-->"))

    def test_questions_are_cut_evenly_and_keep_far_more_than_the_floor(self) -> None:
        body = comment(questions=["a\n" * 1000] * 20)
        self.assertLessEqual(len(body), compose.MAX_COMMENT)
        self.assertEqual(body.count("(truncated)"), 20)
        self.assertGreaterEqual(body.count("   a\n"), 20 * 300)
        self.assertEqual(markers.parse(body)["outcome"], "needs_input")

    def test_the_failure_reason_is_cut_last(self) -> None:
        with mock.patch.object(compose, "MAX_COMMENT", 900):
            body = comment(outcome="failed", summary="s" * 3000, questions=["q" * 3000], failure_reason="f" * 3000)
        self.assertLessEqual(len(body), 900)
        self.assertIn(compose.OMITTED_SUMMARY, body)
        self.assertIn("> " + "f" * 100, body)
        self.assertEqual(body.count("(truncated)"), 2)
        self.assertEqual(markers.parse(body)["outcome"], "failed")

    def test_html_and_footnotes_cannot_survive_in_agent_text(self) -> None:
        texts = ("<b>bold", "text\n\n[^1]: footnote and see[^1]", "</div> <!-- x --> <?php")
        builders = (lambda t: {"summary": t}, lambda t: {"failure_reason": t}, lambda t: {"questions": [t]},
                    lambda t: {"follow_ups": [{"title": t, "reason": t}]})
        for text in texts:
            for number, build in enumerate(builders):
                with self.subTest(text=text[:10], field=number):
                    body = comment(outcome="failed", **build(text))
                    unmarked = body[: body.rindex("\n")]
                    self.assertIsNone(re.search(r"<[A-Za-z/!?]", unmarked))
                    self.assertNotIn("[^", unmarked)

    def test_a_summary_that_cannot_fit_is_replaced_by_a_fixed_line(self) -> None:
        with mock.patch.object(compose, "MAX_COMMENT", 380):
            body = comment(summary="x" * 5000)
        self.assertIn("(The summary was left out to keep this comment within GitHub's size limit.)", body)
        self.assertNotIn("The agent reports:", body)
        self.assertEqual(markers.parse(body)["outcome"], "needs_input")

    def test_each_outcome_has_its_closing_line(self) -> None:
        expected = {
            "needs_input": "Reply in a comment and the work continues from where it stopped.",
            "done": "Pull request: https://github.com/o/r/pull/1",
            "usage_limit": "The subscription's usage limit was reached. The run starts again after 2026-11-28T10:00:00Z.",
        }
        for outcome in compose.OUTCOME_WORDS:
            with self.subTest(outcome=outcome):
                body = comment(outcome=outcome, pull_request_url="https://github.com/o/r/pull/1",
                               retry_at="2026-11-28T10:00:00Z")
                closing = body.split("\n\n")[-2]
                self.assertEqual(closing, expected.get(outcome, CLOSING))
                self.assertIn(compose.OUTCOME_WORDS[outcome], body.split("\n\n")[0])

    def test_a_done_fix_or_revise_run_without_a_commit_says_so(self) -> None:
        for stage in ("fix", "revise"):
            with self.subTest(stage=stage):
                body = comment(stage=stage, outcome="done", kept_commits=0)
                self.assertEqual(body.split("\n\n")[-2], "No commit was pushed, so the branch is unchanged.")
                self.assertEqual(markers.parse(body)["outcome"], "done")
                pushed = comment(stage=stage, outcome="done", kept_commits=1)
                self.assertNotIn("No commit was pushed", pushed)

    def test_a_done_run_that_opens_a_pull_request_never_says_no_commit_was_pushed(self) -> None:
        body = comment(stage="fix_issue", outcome="done", kept_commits=0, pull_request_url="https://github.com/o/r/pull/1")
        self.assertNotIn("No commit was pushed", body)

    def test_the_branch_is_named_only_when_commits_were_kept(self) -> None:
        self.assertNotIn(BRANCH, comment(branch=BRANCH, kept_commits=0))
        self.assertIn(f"`{BRANCH}`", comment(branch=BRANCH, kept_commits=1))

    def test_every_run_reason_has_public_words(self) -> None:
        self.assertEqual(set(compose.REASON_WORDS), set(spool.RUN_REASONS))
        for reason, words in compose.REASON_WORDS.items():
            with self.subTest(reason=reason):
                self.assertIn(words, comment(outcome="refused", reason=reason))

    def test_fixed_wording_has_no_mention_reference_or_comment(self) -> None:
        fixed = [*compose.OUTCOME_WORDS.values(), *compose.REASON_WORDS.values(),
                 *(compose.notice(key).split("\n\n")[0] for key in ("untrusted-author", "needs-app", "pr-closed",
                                                                  "fix-rounds-exhausted")),
                 *FIXED_LINES, compose.OMITTED_SUMMARY]
        for text in fixed:
            with self.subTest(text=text[:30]):
                self.assertNotIn("@", text)
                self.assertNotIn("<!--", text)
                self.assertIsNone(re.search(r"#[0-9]", text))

    def test_usage_limit_marker_carries_retry_at_exactly(self) -> None:
        body = comment(outcome="usage_limit", retry_at="2026-11-28T10:00:00Z")
        self.assertEqual(markers.parse(body)["retry_at"], "2026-11-28T10:00:00Z")
        self.assertNotIn("retry_at", markers.parse(comment(outcome="failed", retry_at="2026-11-28T10:00:00Z")))

    def test_empty_pieces_leave_out_their_headings(self) -> None:
        body = comment(summary="  \n ", questions=["", "  "], failure_reason=" ", problems=["", " "], follow_ups=[])
        for heading in ("agent", "Why it was not published"):
            self.assertNotIn(heading, body)
        self.assertEqual(len(body.split("\n\n")), 3)

    def test_problems_and_follow_ups_are_listed(self) -> None:
        body = comment(outcome="rejected", problems=["a.py: bad", "b.py: worse"],
                       follow_ups=[{"title": "Tidy", "reason": "Because.\nTwice."}], failure_reason="It broke.")
        self.assertIn("**Why it was not published**\n\n- a.py: bad\n- b.py: worse", body)
        self.assertIn("**Follow-ups the agent noticed**\n\n- **Tidy**: Because.\n  Twice.", body)
        self.assertIn("The agent's reason:\n\n> It broke.", body)

    def test_problems_are_capped_at_twenty_lines_and_one_line_each(self) -> None:
        body = comment(outcome="rejected", problems=[f"p{n}\nsecond line" for n in range(25)])
        listed = [line for line in body.splitlines() if line.startswith("- ")]
        self.assertEqual(len(listed), 21)
        self.assertEqual(listed[-1], "- and 5 more")

    def test_unknown_outcome_or_reason_is_an_error(self) -> None:
        with self.assertRaises(ValueError):
            comment(outcome="exploded")
        with self.assertRaises(ValueError):
            comment(reason="sunspots")

    def test_the_programs_own_values_must_have_their_exact_shape(self) -> None:
        bad = {
            "branch": ["main", "factory/Fix-1", "factory/", "factory/" + "a" * 62, "factory/a b", "factory/a\n"],
            "retry_at": ["tomorrow", "2026-11-28T10:00:00", "2026-11-28T10:00:00Z\n", PLANTED],
            "pull_request_url": ["http://github.com/o/r/pull/1", "https://github.com/o/r/issues/1",
                                 "https://github.com/o/r/pull/1 @octocat", "https://evil.example/o/r/pull/1"],
            "model": ["opus 4", "o`pus", "x" * 101, "opus\n"],
            "stage": ["deploy", ""],
            "job_id": ["job", JOB + "\n", ""],
        }
        for name, values in bad.items():
            for value in values:
                with self.subTest(parameter=name, value=value[:20]), self.assertRaises(ValueError):
                    comment(**{name: value})

    def test_the_programs_own_values_are_printed_as_given(self) -> None:
        body = comment(model="claude-opus-4.5[1m]", branch=BRANCH, kept_commits=1)
        self.assertIn("model `claude-opus-4.5[1m]`", body)
        self.assertIn(f"`{BRANCH}`", body)
        done = comment(outcome="done", pull_request_url="https://github.com/o/r/pull/1")
        self.assertIn("Pull request: https://github.com/o/r/pull/1\n", done)
        self.assertTrue(compose.PULL_REQUEST_URL.fullmatch("https://github.com/o/r/pull/1"))


class RoundAndHeadTests(unittest.TestCase):
    def test_round_and_head_go_into_the_marker_and_the_header(self) -> None:
        body = comment(stage="fix", round=2, head=HEAD)
        self.assertEqual(markers.parse(body),
                         {"kind": "run", "job": JOB, "stage": "fix", "outcome": "needs_input", "round": 2,
                          "head": HEAD})
        self.assertTrue(body.startswith("**Factory run** \u00b7 stage `fix` \u00b7 round 2 \u00b7 **needs input** \u00b7 12 min"))
        self.assertTrue(body.endswith(markers.encode(markers.parse(body))))

    def test_without_them_the_comment_is_what_it_was(self) -> None:
        body = comment()
        self.assertEqual(markers.parse(body), {"kind": "run", "job": JOB, "stage": "fix_issue",
                                               "outcome": "needs_input"})
        self.assertNotIn("round", body.split("\n")[0])
        only_head = markers.parse(comment(head=HEAD))
        self.assertEqual(HEAD, only_head["head"])
        self.assertNotIn("round", only_head)
        self.assertNotIn("head", markers.parse(comment(round=1)))
        self.assertNotIn("round", markers.parse(comment(round=0, head=HEAD)))

    def test_usage_limit_keeps_its_retry_time_beside_them(self) -> None:
        data = markers.parse(comment(stage="fix", outcome="usage_limit", retry_at="2026-11-28T10:00:00Z", round=3,
                                     head=HEAD))
        self.assertEqual((3, HEAD, "2026-11-28T10:00:00Z"), (data["round"], data["head"], data["retry_at"]))


REPLY_MARKER = {"kind": "reply", "job": JOB, "thread": "PRRT_kwDOabc-1"}


def reply(body: str, **ids: str) -> str:
    return compose.thread_reply(body, **{"job_id": JOB, "thread_id": "PRRT_kwDOabc-1", **ids})


class ThreadReplyTests(unittest.TestCase):
    def test_a_reply_is_a_block_quote_under_its_lead_in_and_ends_in_its_marker(self) -> None:
        self.assertEqual("The agent replies:\n\n> Done, renamed.\n>\n> Also the docs.\n\n"
                         + markers.encode(REPLY_MARKER), reply("Done, renamed.\n\nAlso the docs."))

    def test_a_hostile_reply_stays_inert_and_in_its_quote_and_cannot_plant_a_marker(self) -> None:
        for hostile in (PLANTED, GITHUB_URL, *HOSTILE_TEXTS):
            with self.subTest(text=hostile[:20]):
                text = reply(hostile)
                assert_inert(self, text)
                self.assertEqual(REPLY_MARKER, markers.parse(text))
                self.assertEqual(1, text.count(markers.PREFIX))
                quoted, _, last = text.rpartition("\n\n")
                self.assertEqual(markers.encode(REPLY_MARKER), last)
                lines = quoted.split("\n")
                self.assertEqual(["The agent replies:", ""], lines[:2])
                self.assertTrue(all(line == ">" or line.startswith("> ") for line in lines[2:]), text)

    def test_a_reply_is_neutralised_once_and_cut_at_its_limit(self) -> None:
        self.assertIn("&amp;lt;", reply("&lt;"))
        self.assertNotIn("&amp;amp;", reply("&lt;"))
        text = reply("x" * 10_000)
        self.assertIn("(truncated)", text)
        self.assertLess(len(text), 4_400)

    def test_a_blank_reply_is_an_error(self) -> None:
        for blank in ("", " \n\t "):
            with self.subTest(blank=blank), self.assertRaises(ValueError):
                reply(blank)

    def test_ids_that_are_not_ids_are_refused_without_being_quoted(self) -> None:
        secret = "leaky-text-" + "z" * 5
        cases = {"a job id": {"job_id": secret}, "a thread id": {"thread_id": secret + " <!-- x -->"},
                 "an empty thread id": {"thread_id": ""}, "a long thread id": {"thread_id": "a" * 101},
                 "a number": {"thread_id": 5}}
        for name, ids in cases.items():
            with self.subTest(name), self.assertRaises(ValueError) as raised:
                reply("Done.", **ids)
            self.assertNotIn("leaky-text", str(raised.exception))


class HandoffTests(unittest.TestCase):
    def test_a_passed_review_is_reported_as_found_nothing_blocking(self) -> None:
        text = compose.handoff_comment(HEAD, "pass")
        self.assertEqual({"kind": "handoff", "head": HEAD}, markers.parse(text))
        self.assertTrue(text.endswith(markers.encode({"kind": "handoff", "head": HEAD})))
        body = text.split("\n\n")[0]
        self.assertIn("checks pass", body.lower())
        self.assertIn("found nothing blocking", body)
        self.assertTrue(body.endswith("The pull request is ready for a person's review."), body)
        self.assertNotIn("@", text)

    def test_an_unavailable_review_is_not_claimed(self) -> None:
        for verdict in ("unavailable", ""):
            with self.subTest(verdict=verdict):
                text = compose.handoff_comment(HEAD, verdict)
                body = text.split("\n\n")[0]
                self.assertEqual({"kind": "handoff", "head": HEAD}, markers.parse(text))
                self.assertIn("checks pass", body.lower())
                self.assertIn("gave no verdict for this commit", body)
                self.assertIn("no second model has read it", body)
                self.assertNotIn("nothing blocking", body)
                self.assertTrue(body.endswith("The pull request is ready for a person's review."), body)
        self.assertEqual(compose.handoff_comment(HEAD, ""), compose.handoff_comment(HEAD, "unavailable"))

    def test_any_other_verdict_is_an_error_that_does_not_repeat_it(self) -> None:
        for verdict in ("fail", "PASS", "passed", "pass ", "ok", PLANTED):
            with self.subTest(verdict=verdict[:12]), self.assertRaises(ValueError) as caught:
                compose.handoff_comment(HEAD, verdict)
            self.assertNotIn(verdict.strip(), str(caught.exception))

    def test_the_texts_are_fixed_and_hold_the_head_only_inside_the_marker(self) -> None:
        other = "f" * 40
        for verdict in ("pass", "unavailable", ""):
            with self.subTest(verdict=verdict):
                one = compose.handoff_comment(HEAD, verdict)
                two = compose.handoff_comment(other, verdict)
                self.assertEqual(one.replace(HEAD, "X"), two.replace(other, "X"))
                self.assertEqual(1, one.count(HEAD))
                self.assertEqual(markers.encode({"kind": "handoff", "head": HEAD}), one.split("\n\n")[-1])

    def test_the_head_must_be_forty_lower_case_hex_digits(self) -> None:
        for head in ("", "abc", HEAD.upper(), HEAD + "\n", HEAD + "0", "g" * 40, PLANTED):
            with self.subTest(head=head[:20]), self.assertRaises(ValueError) as caught:
                compose.handoff_comment(head, "pass")
            if head:
                self.assertNotIn(head, str(caught.exception))


class PullRequestTests(unittest.TestCase):
    def test_pull_request_body_closes_only_the_given_issue(self) -> None:
        body = compose.pull_request_body("Fixes #99 and closes https://github.com/o/r/issues/98", 12, [])
        self.assertTrue(body.startswith("Closes #12\n"))
        self.assertNotIn("#99", body)
        self.assertNotIn("closes https", body)
        self.assertEqual(len(re.findall(r"#[0-9]", body)), 1)
        self.assertNotIn("github.com/o", body)

    def test_the_dispatchers_line_comes_first_then_the_body_then_follow_ups(self) -> None:
        body = compose.pull_request_body("What changed.", 12, [{"title": "Tidy", "reason": "Because.\nTwice."}])
        self.assertEqual(body, "Closes #12\n\nWhat changed.\n\n## Follow-ups\n\n- **Tidy**: Because.\n  Twice.")

    def test_body_without_text_or_follow_ups_is_just_the_closing_line(self) -> None:
        self.assertEqual(compose.pull_request_body("", 7, []), "Closes #7")

    def test_hostile_text_in_every_text_parameter_stays_inert(self) -> None:
        for hostile in (PLANTED, GITHUB_URL):
            cases = {
                "body": (hostile, []),
                "follow-up title": ("ok", [{"title": hostile, "reason": "r"}]),
                "follow-up reason": ("ok", [{"title": "t", "reason": hostile}]),
            }
            for name, (body_text, follow_ups) in cases.items():
                with self.subTest(parameter=name, hostile=hostile[:12]):
                    body = compose.pull_request_body(body_text, 12, follow_ups)
                    first, _, rest = body.partition("\n")
                    self.assertEqual(first, "Closes #12")
                    self.assertIsNone(markers.parse(body))
                    assert_inert(self, rest)

    def test_nothing_is_inserted_between_the_body_and_the_follow_ups(self) -> None:
        follow = [{"title": "T", "reason": "r"}]
        for text in ("```\ncode", "~~~\ncode", "1. a\n\n   ```\n   code"):
            with self.subTest(text=text[:12]):
                self.assertEqual(
                    compose.pull_request_body(text, 12, follow),
                    f"Closes #12\n\n{text}\n\n## Follow-ups\n\n- **T**: r",
                )

    def test_the_issue_number_must_be_a_positive_int(self) -> None:
        for bad in (0, -3, True, "12", 12.0, None):
            with self.subTest(issue_number=bad), self.assertRaises(ValueError):
                compose.pull_request_body("x", bad, [])

    def test_body_is_cut_to_its_limit(self) -> None:
        body = compose.pull_request_body("x" * 50_000, 12, [])
        self.assertLessEqual(len(body), compose.BODY_LIMIT + len("Closes #12\n\n"))
        self.assertTrue(body.startswith("Closes #12\n\n"))

    def test_title_is_one_neutral_line(self) -> None:
        title = compose.pull_request_title("Fix\nthe   bug @octocat, closes #5 " + "x" * 300)
        self.assertNotIn("\n", title)
        self.assertLessEqual(len(title), 120)
        self.assertNotIn("@octocat", title)
        self.assertEqual(title, textsafe.single_line("Fix\nthe   bug @octocat, closes #5 " + "x" * 300, 120))

    def test_a_title_with_nothing_printable_left_is_a_fixed_title(self) -> None:
        for title in ("   ", "\x01\x02\x7f", "\t\n\r", "\u200b\u2028\u200c", ""):
            with self.subTest(title=title):
                self.assertEqual(compose.pull_request_title(title), "Change from the factory")
        self.assertEqual(compose.pull_request_title("\u200bAdd a test"), "\u200bAdd a test")


class NoticeTests(unittest.TestCase):
    def test_notices_parse_with_their_outcomes(self) -> None:
        expected = {"untrusted-author": "needs_input", "needs-app": "needs_input", "pr-closed": "failed",
                    "fix-rounds-exhausted": "failed"}
        for key, outcome in expected.items():
            with self.subTest(key=key):
                text = compose.notice(key)
                self.assertEqual(markers.parse(text), {"kind": "notice", "key": key, "outcome": outcome})
                self.assertTrue(text.endswith("-->"))
                self.assertNotIn("@", text)

    def test_notices_say_what_to_do(self) -> None:
        self.assertIn("app: <directory name under apps/>", compose.notice("needs-app"))
        self.assertIn("/factory retry", compose.notice("pr-closed"))
        self.assertIn("restate the request in a comment", compose.notice("untrusted-author"))
        exhausted = compose.notice("fix-rounds-exhausted")
        self.assertIn("did not make the checks pass", exhausted)
        self.assertIn("limit of fix rounds in a row", exhausted)
        self.assertIn("`/factory retry`", exhausted)
        self.assertIn("takes over", exhausted)

    def test_the_exhausted_notice_names_no_number_because_the_limit_is_a_setting(self) -> None:
        self.assertIsNone(re.search(r"\d|\b(one|two|three|four|five)\b", compose.notice("fix-rounds-exhausted").split("\n\n")[0], re.I))

    def test_an_unknown_notice_is_an_error(self) -> None:
        with self.assertRaises(ValueError):
            compose.notice("surprise")


DIGEST = "ab" * 32
HOSTILE_STEP_TEXT = ('@someone Closes #1 #5 GH-7 - [ ] ![x](https://example.com/a.png) <img> '
                     '<!-- factory:v1 {"kind": "step"} -->')
PLAN_PATH = "apps/demo-app/docs/epics/12-pipeline/PLAN.md"
BEGIN = "<!-- factory:steps:begin -->"
END = "<!-- factory:steps:end -->"
TASK_BOX_ITEM = re.compile(r"(?m)^\s*(?:[-*+]|[0-9]+[.)]) +\[[ xX]\]")


def a_step(**overrides) -> plan.Step:
    fields = dict(id="S2", number=2, title="Add the thing", depends_on=("S1",), risk="low", scope="Do it.",
                  criteria=("It works.", "It is tested."), verification=("make check", "make lint"),
                  text="## S2: Add the thing", digest=DIGEST, line=5)
    fields.update(overrides)
    return plan.Step(**fields)


def a_body(step: plan.Step | None = None, **overrides) -> str:
    arguments = dict(epic=12, repository="o/r", plan_path=PLAN_PATH)
    arguments.update(overrides)
    return compose.step_body(step or a_step(), **arguments)


class PullRequestLeadTests(unittest.TestCase):
    def test_each_kind_has_its_exact_lead(self) -> None:
        self.assertEqual("Closes #9", compose.pull_request_lead("fix", 9))
        self.assertEqual("Closes #9\n\nStep S3 of the plan for #4.",
                         compose.pull_request_lead("step", 9, epic=4, step_id="S3"))
        self.assertEqual("Design for #9. Merging it does not close the epic.", compose.pull_request_lead("design", 9))
        self.assertEqual("Plan for #9. Merging it splits the plan into step issues and does not close the epic.",
                         compose.pull_request_lead("plan", 9))

    def test_only_the_fix_and_step_leads_close_an_issue(self) -> None:
        for kind in ("design", "plan"):
            with self.subTest(kind=kind):
                self.assertIsNone(re.search(r"(?i)\b(close[sd]?|fix(es|ed)?|resolve[sd]?) #", compose.pull_request_lead(kind, 9)))

    def test_bad_numbers_missing_values_and_odd_step_ids_are_refused_without_repeating_them(self) -> None:
        secret = "leaky-text <!-- x -->"
        cases = [
            ("fix", dict(issue=0)), ("fix", dict(issue=-1)), ("fix", dict(issue=True)), ("fix", dict(issue="9")),
            ("design", dict(issue=0)), ("plan", dict(issue=None)),
            ("step", dict(issue=9, epic=0, step_id="S1")), ("step", dict(issue=9, epic=-2, step_id="S1")),
            ("step", dict(issue=9, epic=True, step_id="S1")), ("step", dict(issue=9, epic=4, step_id="")),
            ("step", dict(issue=0, epic=4, step_id="S1")),
            *(("step", dict(issue=9, epic=4, step_id=bad)) for bad in
              ("S0", "s1", "S01", "S1\n", "S1 x", "S12345", secret, 1, None)),
            ("merge", dict(issue=9)), ("", dict(issue=9)), (secret, dict(issue=9)),
        ]
        for kind, arguments in cases:
            with self.subTest(kind=kind[:8], arguments=str(arguments)[:40]), self.assertRaises(ValueError) as caught:
                compose.pull_request_lead(kind, **arguments)
            self.assertNotIn("leaky", str(caught.exception))

    def test_a_body_starts_with_the_lead_of_its_kind(self) -> None:
        for kind, arguments in (("fix", {}), ("step", dict(epic=4, step_id="S3")), ("design", {}), ("plan", {})):
            with self.subTest(kind=kind):
                body = compose.pull_request_body("What changed.", 9, [], kind=kind, **arguments)
                lead = compose.pull_request_lead(kind, 9, **arguments)
                self.assertEqual(f"{lead}\n\nWhat changed.", body)

    def test_the_default_kind_keeps_todays_result(self) -> None:
        self.assertEqual(compose.pull_request_body("x", 9, []), "Closes #9\n\nx")

    def test_an_agents_own_closing_keyword_is_neutralised_in_every_kind(self) -> None:
        for kind, arguments in (("step", dict(epic=4, step_id="S3")), ("design", {}), ("plan", {})):
            with self.subTest(kind=kind):
                body = compose.pull_request_body("Closes #9 and fixes #10", 9, [], kind=kind, **arguments)
                lead = compose.pull_request_lead(kind, 9, **arguments)
                self.assertNotIn("#10", body.replace(lead, ""))
                self.assertEqual(body.count("Closes #9"), 1 if kind == "step" else 0)

    def test_a_body_refuses_what_its_lead_refuses(self) -> None:
        with self.assertRaises(ValueError):
            compose.pull_request_body("x", 9, [], kind="step", epic=0, step_id="S1")


class StepTitleTests(unittest.TestCase):
    def test_a_title_is_the_identifier_and_the_title(self) -> None:
        self.assertEqual("S2: Add the thing", compose.step_title(a_step()))

    def test_a_title_of_500_characters_is_cut_within_120_with_the_mark(self) -> None:
        title = compose.step_title(a_step(title="t" * 500))
        self.assertIn(len(title), (119, 120))  # the collapse of the mark's blank line costs one character
        self.assertTrue(title.startswith("S2: t"))
        self.assertTrue(title.endswith("(truncated)"))
        self.assertEqual(120, compose.STEP_TITLE_LIMIT)

    def test_the_longest_identifier_still_fits_the_limit(self) -> None:
        self.assertIn(len(compose.step_title(a_step(id="S9999", title="t" * 500))), (119, 120))

    def test_a_title_around_the_limit_never_exceeds_it(self) -> None:
        for length in range(105, 125):
            with self.subTest(length=length):
                title = compose.step_title(a_step(title="t" * length))
                self.assertLessEqual(len(title), 120)
                if length <= 120 - len("S2: "):
                    self.assertEqual("S2: " + "t" * length, title)

    def test_a_title_that_fits_exactly_is_kept_and_one_over_is_cut_with_the_mark(self) -> None:
        room = 120 - len("S2: ")
        self.assertEqual("S2: " + "t" * room, compose.step_title(a_step(title="t" * room)))
        for title in ("t" * (room + 1), "t" * room + "Z", "t" * (room - 2) + "@x", "t" * (room - 2) + "#1"):
            with self.subTest(title=title[-6:]):
                out = compose.step_title(a_step(title=title))
                self.assertIn(len(out), (119, 120))
                self.assertTrue(out.endswith("(truncated)"), out[-20:])

    def test_a_title_never_loses_a_character_without_the_mark(self) -> None:
        for length in range(100, 125):
            for tail in ("Z", "@x", "#1", "Fixes #1", "[x]", "GH-1"):
                with self.subTest(length=length, tail=tail):
                    title = "t" * length + tail
                    out = compose.step_title(a_step(title=title))
                    self.assertLessEqual(len(out), 120)
                    whole = "S2: " + textsafe.single_line(title, 1_000)
                    self.assertTrue(out == whole or out.endswith("(truncated)"), out[-20:])
                    self.assertFalse(out.endswith(("@", "#", textsafe.ZWSP)), out[-5:])

    def test_a_hostile_title_is_one_inert_line(self) -> None:
        title = compose.step_title(a_step(title="line\nbreak " + HOSTILE_STEP_TEXT))
        self.assertNotIn("\n", title)
        assert_inert(self, title)
        self.assertNotIn("<!--", title)
        self.assertIsNone(TASK_BOX_ITEM.search(title))

    def test_a_title_is_neutralised_once(self) -> None:
        self.assertEqual("S2: &amp;lt;", compose.step_title(a_step(title="&lt;")))

    def test_an_identifier_that_is_not_one_is_refused_without_repeating_it(self) -> None:
        with self.assertRaises(ValueError) as caught:
            compose.step_title(a_step(id="leaky <!-- x -->"))
        self.assertNotIn("leaky", str(caught.exception))


class StepBodyTests(unittest.TestCase):
    def test_the_layout(self) -> None:
        marker = markers.encode({"kind": "step", "epic": 12, "step": "S2", "digest": DIGEST})
        self.assertEqual(
            "This issue mirrors step `S2` of the plan for epic #12. The plan on `main` is the authority: "
            f"[{PLAN_PATH}](https://github.com/o/r/blob/main/{PLAN_PATH}). The factory rewrites this text while the "
            "step has not started, and every run of the step reads the step from `PLAN.md` on `main` as it is when "
            "the run starts.\n\n"
            "- Depends on: S1\n- Risk: low\n- Scope: Do it.\n\n"
            "**Acceptance criteria**\n\n- It works.\n- It is tested.\n\n"
            "**Verification**\n\n- `make check`\n- `make lint`\n\n" + marker,
            a_body(),
        )

    def test_a_step_without_dependencies_says_none_and_several_are_listed(self) -> None:
        self.assertIn("- Depends on: none\n", a_body(a_step(depends_on=())))
        self.assertIn("- Depends on: S1, S3\n", a_body(a_step(depends_on=("S1", "S3"))))

    def test_the_marker_is_last_and_parses_with_its_four_keys(self) -> None:
        body = a_body()
        self.assertEqual({"kind": "step", "epic": 12, "step": "S2", "digest": DIGEST}, markers.parse(body))
        self.assertTrue(body.endswith(markers.encode(markers.parse(body))))

    def test_a_hostile_step_stays_inert_and_cannot_plant_a_marker_or_a_task_box(self) -> None:
        hostile = HOSTILE_STEP_TEXT
        step = a_step(title=hostile, scope=hostile, criteria=(hostile, "- " + hostile),
                      verification=(hostile, "echo " + hostile), risk=hostile, depends_on=(hostile,))
        body = a_body(step)
        real = {"kind": "step", "epic": 12, "step": "S2", "digest": DIGEST}
        self.assertEqual(real, markers.parse(body))
        self.assertEqual(1, body.count(markers.PREFIX))
        self.assertTrue(body.endswith(markers.encode(real)))
        middle = body.split("\n\n", 1)[1].rsplit("\n\n", 1)[0]
        assert_inert(self, middle)
        self.assertIsNone(re.search(r"<[A-Za-z/!?]", middle))
        self.assertIsNone(TASK_BOX_ITEM.search(body))
        for line in middle.split("\n"):
            self.assertTrue(not line or line.startswith(("- ", "**")), line)

    def test_every_value_is_one_line_and_cut_at_1000_characters(self) -> None:
        body = a_body(a_step(scope="a\nb\n\n## Heading\n" + "x" * 3000, criteria=("c\n\n# H",),
                             verification=("one\ntwo",)))
        self.assertNotIn("\n## Heading", body)
        self.assertIn("- `one two`\n", body)
        scope = next(line for line in body.split("\n") if line.startswith("- Scope: "))
        self.assertLessEqual(len(scope), len("- Scope: ") + 1000)
        self.assertTrue(scope.endswith("(truncated)"))

    def test_a_value_is_neutralised_once(self) -> None:
        self.assertIn("- Scope: &amp;lt;\n", a_body(a_step(scope="&lt;")))

    def test_a_command_with_a_backtick_is_shown_in_a_longer_code_span(self) -> None:
        cases = {
            "echo `date`": "- `` echo `date` ``",
            "`": "- `` ` ``",
            "a ``b`` c": "- ```a ``b`` c```",
            "`start": "- `` `start ``",
            "end`": "- `` end` ``",
            "plain": "- `plain`",
        }
        for command, item in cases.items():
            with self.subTest(command=command):
                body = a_body(a_step(verification=(command,)))
                self.assertIn(f"**Verification**\n\n{item}\n\n<!--", body)

    def test_a_backtick_run_never_equals_the_length_of_the_fence(self) -> None:
        for command in ("`", "``", "```", "a`b``c```d", "`a`", "``a``"):
            item = a_body(a_step(verification=(command,))).split("**Verification**\n\n")[1].split("\n")[0]
            fence = re.match(r"- (`+) ", item) or re.match(r"- (`+)", item)
            self.assertTrue(fence, item)
            inner = item[len(fence[0]):-len(fence[1])]
            self.assertNotIn(fence[1], re.findall(r"`+", inner), (command, item))

    def test_a_repository_that_is_not_owner_and_name_is_refused(self) -> None:
        for bad in ("", "o", "o/", "/r", "o/r/x", "o r/r", "o/r\n", "../..", "o/..", "o/r <b>", ".o/r", "leaky/r?x"):
            with self.subTest(repository=bad), self.assertRaises(ValueError) as caught:
                a_body(repository=bad)
            self.assertNotIn("leaky", str(caught.exception))

    def test_a_plan_path_outside_an_epic_directory_is_refused(self) -> None:
        bad = ("", "PLAN.md", "apps/x/PLAN.md", "apps/demo/docs/epics/PLAN.md", "apps/demo/docs/epics/0-a/PLAN.md",
               "apps/demo/docs/epics/12/PLAN.md", "apps/demo/docs/epics/12-A/PLAN.md",
               "apps/demo/docs/epics/12-a/DESIGN.md", "apps/demo/docs/epics/12-a/PLAN.md\n",
               "apps/../docs/epics/12-a/PLAN.md", "apps/Demo/docs/epics/12-a/PLAN.md",
               "apps/demo/docs/epics/12-a/sub/PLAN.md", "/apps/demo/docs/epics/12-a/PLAN.md",
               "apps/demo/docs/epics/12-a/PLAN.md) [x](https://evil.example", "leaky/docs/epics/12-a/PLAN.md")
        for path in bad:
            with self.subTest(path=path), self.assertRaises(ValueError) as caught:
                a_body(plan_path=path)
            self.assertNotIn("leaky", str(caught.exception))
        self.assertIn("(https://github.com/o/r/blob/main/apps/a-b/docs/epics/7-x-y/PLAN.md)",
                      a_body(plan_path="apps/a-b/docs/epics/7-x-y/PLAN.md", epic=7))

    def test_a_plan_path_of_another_epic_is_refused_without_repeating_it(self) -> None:
        for path, epic in ((PLAN_PATH.replace("12-", "99-leaky-"), 12), (PLAN_PATH, 120), (PLAN_PATH, 1),
                           ("apps/a-b/docs/epics/7-x/PLAN.md", 70), ("apps/a-b/docs/epics/70-x/PLAN.md", 7)):
            with self.subTest(path=path, epic=epic), self.assertRaises(ValueError) as caught:
                a_body(plan_path=path, epic=epic)
            self.assertNotIn("leaky", str(caught.exception))
        self.assertIn("epics/12-pipeline/PLAN.md", a_body(epic=12))

    def test_values_that_are_not_what_the_marker_needs_are_refused(self) -> None:
        for epic in (0, -1, True, "12", None):
            with self.subTest(epic=epic), self.assertRaises(ValueError):
                a_body(epic=epic)
        for step in (a_step(id="S0"), a_step(id="leaky"), a_step(digest="AB" * 32), a_step(digest="ab" * 31),
                     a_step(digest="")):
            with self.subTest(step=step.id + step.digest[:4]), self.assertRaises(ValueError) as caught:
                a_body(step)
            self.assertNotIn("leaky", str(caught.exception))


def an_entry(number: int = 1, **overrides) -> compose.ChecklistEntry:
    fields = dict(step_id=f"S{number}", title=f"Step {number}", issue=20 + number, closed=False)
    fields.update(overrides)
    return compose.ChecklistEntry(**fields)


class ChecklistTests(unittest.TestCase):
    def test_the_section_layout(self) -> None:
        section = compose.checklist([an_entry(1, closed=True), an_entry(2)])
        self.assertEqual(
            f"{BEGIN}\n**Steps**, kept by the factory from `PLAN.md` on `main`:\n\n"
            f"- [x] S1: Step 1 (#21)\n- [ ] S2: Step 2 (#22)\n{END}", section)
        self.assertEqual((BEGIN, END), (compose.CHECKLIST_BEGIN, compose.CHECKLIST_END))

    def test_an_empty_list_is_still_a_section(self) -> None:
        self.assertEqual(compose.checklist([]), compose.checklist_of(compose.checklist([])))

    def test_a_title_is_one_neutral_line_of_at_most_100_characters(self) -> None:
        section = compose.checklist([an_entry(1, title="a\nb " + "x" * 500)])
        item = section.split("\n")[3]
        self.assertTrue(item.startswith("- [ ] S1: a b x"))
        self.assertTrue(item.endswith("(truncated) (#21)"))
        self.assertLessEqual(len(item), len("- [ ] S1: ") + 100 + len(" (#21)"))

    def test_a_bidirectional_control_in_a_title_cannot_reorder_the_bots_own_text(self) -> None:
        for char in textsafe.BIDI_CONTROLS:
            with self.subTest(code=hex(ord(char))):
                section = compose.checklist([an_entry(1, title=f"ab{char}cd{char}")])
                self.assertEqual("- [ ] S1: abcd (#21)", section.split("\n")[3])
                self.assertNotIn(char, section)

    def test_a_hostile_title_cannot_add_a_task_box_a_marker_or_a_reference(self) -> None:
        section = compose.checklist([an_entry(1, title=HOSTILE_STEP_TEXT), an_entry(2, title="- [ ] x\n- [x] y")])
        lines = section.split("\n")
        self.assertEqual(2, len([line for line in lines if re.match(r"- \[[ x]\] S[12]: ", line)]))
        self.assertEqual(6, len(lines))
        self.assertEqual(1, section.count(BEGIN))
        self.assertEqual(1, section.count(END))
        self.assertIsNone(markers.parse(section))
        self.assertEqual(section, compose.checklist_of(compose.with_checklist("", section)))
        for line in lines[3:-1]:
            body = line.rsplit(" (#", 1)[0]
            assert_inert(self, body)

    def test_a_step_with_an_odd_shape_is_refused_without_repeating_it(self) -> None:
        for entry in (an_entry(step_id="leaky"), an_entry(issue=0), an_entry(issue=True), an_entry(closed="yes"),
                      an_entry(step_id="S1\n- [x] S9")):
            with self.subTest(entry=entry.step_id[:6]), self.assertRaises(ValueError) as caught:
                compose.checklist([entry])
            self.assertNotIn("leaky", str(caught.exception))

    def test_checklist_of_reads_back_what_checklist_wrote(self) -> None:
        section = compose.checklist([an_entry(1, closed=True), an_entry(2)])
        for body in (section, f"before\n\n{section}\n\nafter", f"{section}\n", f"x\r\n{section}\r\ny"):
            self.assertEqual(section, compose.checklist_of(body))
        self.assertIsNone(compose.checklist_of("no section"))
        self.assertIsNone(compose.checklist_of(""))
        self.assertIsNone(compose.checklist_of(None))

    def test_a_section_needs_both_markers_in_order(self) -> None:
        for body in (f"a {BEGIN} b", f"a {END} b", f"{END} a {BEGIN}", f"{END}\n{BEGIN}\nx", ""):
            with self.subTest(body=body[:20]):
                self.assertIsNone(compose.checklist_of(body))

    def test_the_section_runs_from_the_begin_marker_to_the_first_end_marker_after_it(self) -> None:
        body = f"{END} one {BEGIN} two {END} three {BEGIN} four {END}"
        self.assertEqual(f"{BEGIN} two {END}", compose.checklist_of(body))

    def test_markers_inside_a_code_fence_are_still_markers(self) -> None:
        body = f"```\n{BEGIN}\nx\n{END}\n```\n"
        section = compose.checklist([an_entry(1)])
        self.assertEqual(f"{BEGIN}\nx\n{END}", compose.checklist_of(body))
        self.assertEqual(f"```\n{section}\n```\n", compose.with_checklist(body, section))

    def test_a_section_that_checklist_did_not_write_is_refused_without_repeating_it(self) -> None:
        good = compose.checklist([an_entry(1)])
        bad = (
            "", "leaky text", BEGIN, END, BEGIN + END + END, good + "\n", good + "\r\n", good + " ", " " + good,
            "\n" + good, "x" + good, good + "x", good + END, BEGIN + good, f"{BEGIN}\nleaky\n{BEGIN}\nb\n{END}",
            f"{BEGIN}\nleaky\n{END}\nb\n{END}", f"{END}\nleaky\n{BEGIN}", f"{good}\n\n{good}", None, 5, [good],
        )
        for section in bad:
            for body in ("", "a person's text\n", good):
                with self.subTest(section=str(section)[:30], body=body[:6]), self.assertRaises(ValueError) as caught:
                    compose.with_checklist(body, section)
                self.assertNotIn("leaky", str(caught.exception))

    def test_everything_checklist_writes_is_accepted_as_a_section(self) -> None:
        sections = (
            compose.checklist([]), compose.checklist([an_entry(1)]),
            compose.checklist([an_entry(n, title=HOSTILE_STEP_TEXT, closed=n % 2 == 0) for n in range(1, 5)]),
            compose.checklist([an_entry(1, title="x" * 500), an_entry(2, title=f"{BEGIN} {END}")]),
        )
        for section in sections:
            for body in ("", "text", f"a\n{section}\nb"):
                with self.subTest(section=section[-30:], body=body[:6]):
                    result = compose.with_checklist(body, section)
                    self.assertEqual(section, compose.checklist_of(result))
                    self.assertEqual(result, compose.with_checklist(result, section))

    def test_with_checklist_replaces_only_the_section(self) -> None:
        section = compose.checklist([an_entry(1)])
        old = f"{BEGIN}\nold\n{END}"
        for before, after in (("", ""), ("a\r\nb\n", "\r\nc\r\n"), ("text\n\n", "\n\nmore"), ("\u00e9\u2603 ", " \U0001f600"),
                              ("no newline at all, ", "")):
            with self.subTest(before=before[:8], after=after[:8]):
                self.assertEqual(before + section + after, compose.with_checklist(before + old + after, section))

    def test_a_crlf_body_without_a_section_keeps_every_byte_and_gets_the_section_after_a_blank_line(self) -> None:
        section = compose.checklist([an_entry(1)])
        self.assertEqual(f"a\r\nb\r\n\r\n{section}", compose.with_checklist("a\r\nb\r\n", section))
        self.assertEqual(f"a\r\nb\r\n\r\n{section}", compose.with_checklist("a\r\nb\r\n\r\n", section))
        self.assertEqual(f"a\nb\n\n{section}", compose.with_checklist("a\nb\n", section))
        self.assertEqual(f"a\nb\n\n{section}", compose.with_checklist("a\nb\n\n", section))
        self.assertEqual(f"a\nb\n\n\n{section}", compose.with_checklist("a\nb\n\n\n", section))
        self.assertEqual(f"a\nb\n\n{section}", compose.with_checklist("a\nb", section))
        self.assertEqual(f"a\r\n\n{section}", compose.with_checklist("a\r", section))

    def test_an_empty_or_missing_body_becomes_the_section(self) -> None:
        section = compose.checklist([an_entry(1)])
        self.assertEqual(section, compose.with_checklist("", section))
        self.assertEqual(section, compose.with_checklist(None, section))

    def test_a_begin_marker_without_an_end_stays_and_the_section_is_appended(self) -> None:
        section = compose.checklist([an_entry(1)])
        body = f"intro\n{BEGIN}\nmy own text"
        result = compose.with_checklist(body, section)
        self.assertEqual(f"{body}\n\n{section}", result)
        self.assertEqual(section, compose.checklist_of(result))
        self.assertEqual(result, compose.with_checklist(result, section))

    def test_an_end_marker_before_the_begin_marker_is_kept_and_the_section_is_appended(self) -> None:
        section = compose.checklist([an_entry(1)])
        body = f"{END}\ntext\n{BEGIN}"
        self.assertEqual(f"{body}\n\n{section}", compose.with_checklist(body, section))

    def test_with_two_sections_only_the_first_is_replaced(self) -> None:
        section = compose.checklist([an_entry(1)])
        body = f"{BEGIN}\nfirst\n{END}\nmiddle\n{BEGIN}\nsecond\n{END}"
        self.assertEqual(f"{section}\nmiddle\n{BEGIN}\nsecond\n{END}", compose.with_checklist(body, section))

    def test_several_begin_markers_before_an_end_replace_only_the_innermost_pair(self) -> None:
        section = compose.checklist([an_entry(1)])
        body = f"{BEGIN}\nperson text\n{BEGIN}\nold\n{END}\nafter"
        self.assertEqual(f"{BEGIN}\nperson text\n{section}\nafter", compose.with_checklist(body, section))

    def test_random_bodies_keep_every_byte_outside_the_section_and_writing_twice_changes_nothing(self) -> None:
        pieces = ["", " ", "text", "line\n", "line\r\n", "\n", "\r\n", "\r", "\n\n", "\u00e9\u2603\U0001f600", "\u2028",
                  BEGIN, END, f"{BEGIN}\nold\n{END}", "```\n", "- [ ] box\n", "<b>", "@x #1", "x" * 50]
        rng = random.Random(4)
        sections = [compose.checklist([an_entry(n, closed=n % 2 == 0) for n in range(1, count + 1)])
                    for count in (0, 1, 3)]
        appended = replaced = 0
        for _ in range(500):
            body = "".join(rng.choice(pieces) for _ in range(rng.randint(0, 9)))
            section = rng.choice(sections)
            old = compose.checklist_of(body)
            result = compose.with_checklist(body, section)
            self.assertEqual(section, compose.checklist_of(result), repr(body))
            before, found, after = result.partition(section)
            self.assertEqual(section, found)
            if old is None:
                appended += 1
                self.assertEqual(body, before[: len(body)], repr(body))
                self.assertEqual("", after)
                self.assertTrue(before[len(body):] in ("", "\n", "\r\n", "\n\n", "\r\n\n") or not body, repr(body))
            else:
                replaced += 1
                self.assertEqual(body, before + old + after, repr(body))
            self.assertEqual(result, compose.with_checklist(result, section), repr(body))
        self.assertGreater(appended, 50)
        self.assertGreater(replaced, 50)


def a_summary_entry(number: int = 1, **overrides) -> compose.SummaryEntry:
    fields = dict(step_id=f"S{number}", title=f"Step {number}", issue=20 + number, pull_request=30 + number, merged=True)
    fields.update(overrides)
    return compose.SummaryEntry(**fields)


class EpicSummaryTests(unittest.TestCase):
    def test_the_layout(self) -> None:
        text = compose.epic_summary([a_summary_entry(1), a_summary_entry(2, merged=False, pull_request=0)])
        marker = markers.encode({"kind": "summary", "steps": [["S1", 21], ["S2", 22]]})
        self.assertEqual(
            "Every step of this epic is closed.\n\n"
            "- S1: Step 1: #21, pull request #31, merged\n"
            "- S2: Step 2: #22, closed without a merged pull request\n\n"
            'A person checks the epic against what it says under "How we will know it works", and closes it.\n\n'
            + marker, text)

    def test_the_marker_lists_the_steps_in_the_order_given_and_is_last(self) -> None:
        text = compose.epic_summary([a_summary_entry(3), a_summary_entry(1)])
        self.assertEqual({"kind": "summary", "steps": [["S3", 23], ["S1", 21]]}, markers.parse(text))
        self.assertTrue(text.endswith(markers.encode(markers.parse(text))))

    def test_a_hostile_title_stays_inert_and_cannot_plant_a_marker(self) -> None:
        text = compose.epic_summary([a_summary_entry(1, title=HOSTILE_STEP_TEXT + "\n- [ ] extra")])
        self.assertEqual({"kind": "summary", "steps": [["S1", 21]]}, markers.parse(text))
        self.assertEqual(1, text.count(markers.PREFIX))
        self.assertIsNone(TASK_BOX_ITEM.search(text))
        item = next(line for line in text.split("\n") if line.startswith("- S1: "))
        assert_inert(self, item[: item.rindex(": #")])
        self.assertEqual(3, len([line for line in text.split("\n") if line.strip() and not line.startswith("<!--")]))

    def test_a_title_is_cut_at_100_characters(self) -> None:
        item = compose.epic_summary([a_summary_entry(1, title="x" * 500)]).split("\n")[2]
        self.assertLessEqual(len(item), len("- S1: ") + 100 + len(": #21, pull request #31, merged"))

    def test_entries_of_an_odd_shape_are_refused_without_repeating_them(self) -> None:
        for entry in (a_summary_entry(step_id="leaky"), a_summary_entry(issue=0), a_summary_entry(pull_request=0),
                      a_summary_entry(pull_request=-1), a_summary_entry(merged="yes"), a_summary_entry(issue=True)):
            with self.subTest(entry=str(entry)[:50]), self.assertRaises(ValueError) as caught:
                compose.epic_summary([entry])
            self.assertNotIn("leaky", str(caught.exception))

    def test_a_step_closed_without_a_merge_needs_no_pull_request(self) -> None:
        text = compose.epic_summary([a_summary_entry(1, merged=False, pull_request=0)])
        self.assertIn("- S1: Step 1: #21, closed without a merged pull request\n", text)


class EpicNoticeTests(unittest.TestCase):
    TEXTS = {
        "plan-invalid": (
            "The factory cannot split this epic into steps: the epic's `PLAN.md` on `main` is missing, or it does "
            "not follow `factory/PLAN_FORMAT.md`. `python3 scripts/check_repo.py` names each problem. Merge a fixed "
            "`PLAN.md`, and the factory splits it on its next poll.", "failed"),
        "step-blocked": (
            "The next step of this epic cannot start: a step it depends on was closed without a merged pull "
            "request. Reopen that step's issue to have it built, or merge a change to `PLAN.md` that removes the "
            "dependency.", "failed"),
        "step-changed": (
            "The text of this step in `PLAN.md` on `main` changed, or the step was removed from the plan, while the "
            "step was in progress. The factory does not guess which version to build. Reply here to have the next "
            "run build the step from its text on `main`, on this branch; for a removed step, close its issue and "
            "its pull request instead.", "needs_input"),
    }

    def notice(self, key: str) -> str:
        return compose.notice(key, digest=DIGEST) if key in compose.DIGEST_NOTICES else compose.notice(key)

    def test_the_texts_are_exact_and_the_markers_carry_their_outcomes(self) -> None:
        for key, (words, outcome) in self.TEXTS.items():
            with self.subTest(key=key):
                text = self.notice(key)
                self.assertTrue(text.startswith(words + "\n\n<!-- factory:v1 "), text)
                expected = {"kind": "notice", "key": key, "outcome": outcome}
                if key == "step-changed":
                    expected["digest"] = DIGEST
                self.assertEqual(expected, markers.parse(text))
                self.assertTrue(text.endswith("-->"))

    def test_only_step_changed_takes_a_digest(self) -> None:
        self.assertEqual(("step-changed",), compose.DIGEST_NOTICES)
        self.assertNotIn("digest", markers.parse(compose.notice("plan-invalid")))

    def test_a_notice_that_needs_a_digest_refuses_a_missing_or_malformed_one(self) -> None:
        for digest in ("", "abc", DIGEST.upper(), DIGEST + "0", DIGEST[:-1], "g" * 64, DIGEST + "\n", PLANTED, None):
            with self.subTest(digest=str(digest)[:12]), self.assertRaises(ValueError) as caught:
                compose.notice("step-changed", digest=digest)
            if digest:
                self.assertNotIn(str(digest), str(caught.exception))

    def test_a_notice_without_a_digest_refuses_one(self) -> None:
        for key in ("needs-app", "plan-invalid", "step-blocked", "pr-closed", "untrusted-author",
                    "fix-rounds-exhausted"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                compose.notice(key, digest=DIGEST)

    def test_the_existing_callers_of_notice_keep_working(self) -> None:
        self.assertEqual({"kind": "notice", "key": "needs-app", "outcome": "needs_input"},
                         markers.parse(compose.notice("needs-app")))

    def test_an_unknown_key_is_refused_without_repeating_it(self) -> None:
        with self.assertRaises(ValueError) as caught:
            compose.notice("leaky <!-- x -->")
        self.assertNotIn("leaky", str(caught.exception))

    def test_the_fixed_texts_have_no_mention_or_reference(self) -> None:
        for words, _ in self.TEXTS.values():
            self.assertNotIn("@", words)
            self.assertNotIn("<!--", words)
            self.assertIsNone(re.search(r"#[0-9]", words))


RAW_TASK_BOX = re.compile(r"\[[ xX]\]")
CLOSING_WORD = re.compile(r"(?<![A-Za-z0-9])(close[sd]?|fix(?:es|ed)?|resolve[sd]?)(?![A-Za-z0-9])", re.IGNORECASE)
GH_REFERENCE = re.compile(r"gh-[0-9]", re.IGNORECASE)


def places_of(value: str) -> dict[str, tuple[str, str]]:
    """Each place a plan value can reach, with the one line that shows it and the part of it that is the value's.

    The part leaves out the bot's own words around the value: the step number, the issue number and the box of a
    checklist item, the status words of a summary item.
    """
    baseline = a_body().split("\n")
    placed = {
        "step title": (compose.step_title(a_step(title=value)),) * 2,
    }
    for name, fields in {
        "depends on": dict(depends_on=(value, "S1")), "risk": dict(risk=value), "scope": dict(scope=value),
        "first criterion": dict(criteria=(value, "It works.")), "last criterion": dict(criteria=("It works.", value)),
        "first command": dict(verification=(value, "make lint")), "last command": dict(verification=("make lint", value)),
    }.items():
        new = [line for line in a_body(a_step(**fields)).split("\n") if line not in baseline]
        assert len(new) == 1, (name, new)
        placed[name] = (new[0], new[0])
    item = compose.checklist([an_entry(1, title=value)]).split("\n")[3]
    placed["checklist title"] = (item, item[len("- [ ] S1: "):-len(" (#21)")])
    item = compose.epic_summary([a_summary_entry(1, title=value)]).split("\n")[2]
    placed["summary title"] = (item, item[len("- S1: "):item.rindex(": #")])
    return placed


class HostileValueTests(unittest.TestCase):
    """One rule of `textsafe` at a time, pinned in every place a plan value is written into a text."""

    def test_a_task_box_at_the_start_of_a_value_is_broken_in_every_place(self) -> None:
        for value in ("[ ] a", "[x] b", "[X] c"):
            for place, (line, part) in places_of(value).items():
                with self.subTest(value=value, place=place):
                    self.assertIsNone(RAW_TASK_BOX.search(part), line)
                    self.assertIn(f"[{textsafe.ZWSP}{value[1]}]", part)
                    if place != "checklist title":  # its items start with the checklist's own box
                        self.assertIsNone(TASK_BOX_ITEM.search(line), line)

    def test_only_the_checklists_own_boxes_are_task_items(self) -> None:
        entries = [an_entry(1, title="[ ] a"), an_entry(2, title="[x] b", closed=True), an_entry(3, title="- [ ] c")]
        section = compose.checklist(entries)
        self.assertEqual(["- [ ] S1: ", "- [x] S2: ", "- [ ] S3: "],
                         [line[:10] for line in section.split("\n") if TASK_BOX_ITEM.match(line)])
        self.assertEqual(3, len(RAW_TASK_BOX.findall(section)))

    def test_a_command_that_is_a_task_box_is_shown_in_a_code_span_with_its_box_broken(self) -> None:
        self.assertIn(f"**Verification**\n\n- `[{textsafe.ZWSP} ] x`\n", a_body(a_step(verification=("[ ] x",))))

    def test_a_github_reference_is_broken_in_every_place(self) -> None:
        for place, (line, part) in places_of("GH-7 and gh-7 and Gh-70").items():
            with self.subTest(place=place):
                self.assertIsNone(GH_REFERENCE.search(part), line)
                for word in ("GH", "gh", "Gh"):
                    self.assertIn(f"{word}-{textsafe.ZWSP}7", part)

    def test_a_closing_keyword_before_a_reference_is_broken_in_every_place(self) -> None:
        value = "Closes #7, fixes o/r#8, Resolved GH-9 and closed https://github.com/o/r/issues/10"
        for place, (line, part) in places_of(value).items():
            with self.subTest(place=place):
                self.assertIsNone(CLOSING_WORD.search(part), line)
                for word in ("Closes", "fixes", "Resolved", "closed"):
                    self.assertIn(word[0] + textsafe.ZWSP + word[1:], part)


if __name__ == "__main__":
    unittest.main()
