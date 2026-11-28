"""Tests for the credential, personal path and private address patterns shared with the checker."""

import time
import unittest
from pathlib import PurePosixPath

from factory import hygiene

PRIVATE = ".".join(["10", "0", "0", "5"])  # joined at run time: the repository checker refuses the literal
OTHER_PRIVATE = ".".join(["192", "168", "1", "20"])


class LineProblemTests(unittest.TestCase):
    def test_line_problems(self) -> None:
        key = "sk-" + "a" * 24
        private = ".".join(["192", "168", "1", "20"])
        self.assertEqual(hygiene.line_problems(f"token {key}"), ["possible provider key"])
        self.assertEqual(hygiene.line_problems(f"{private} and {private}"), ["private network address"])
        self.assertEqual(hygiene.line_problems("8.8.8.8 is public"), [])

    def test_labels_follow_the_pattern_order_then_the_address(self) -> None:
        key = "sk-" + "a" * 24
        home = "/" + "home" + "/someone/x"
        private = ".".join(["10", "0", "0", "5"])
        self.assertEqual(
            hygiene.line_problems(f"{private} {home} {key}"),
            ["possible provider key", "personal filesystem path", "private network address"],
        )

    def test_a_malformed_address_is_not_a_problem(self) -> None:
        self.assertEqual(hygiene.line_problems("version 10.999.1.1 released"), [])

    def test_an_address_ending_a_sentence_or_a_clause_is_a_problem(self) -> None:
        for text in (f"It is at {PRIVATE}.", f"It is at {PRIVATE}...", f"At {OTHER_PRIVATE}, then elsewhere."):
            with self.subTest(text):
                self.assertEqual(hygiene.line_problems(text), ["private network address"])

    def test_a_longer_dotted_number_is_not_an_address(self) -> None:
        for text in (f"version {PRIVATE}.2", f"version {PRIVATE}.2.", "version 1.2.3.4.5"):
            with self.subTest(text):
                self.assertEqual(hygiene.line_problems(text), [])

    def test_a_control_character_cannot_split_a_finding(self) -> None:
        """compose removes control characters before posting, so a match must not depend on them."""
        key = "sk-" + "a" * 10 + "\x1c" + "a" * 14
        home = "/" + "ho\x01me" + "/someone/x"
        address = "10.0" + "\x7f" + ".0.5"
        cases = {key: "possible provider key", home: "personal filesystem path", address: "private network address"}
        for text, label in cases.items():
            with self.subTest(label):
                self.assertEqual(hygiene.line_problems(f"see {text} here"), [label])
                self.assertEqual(hygiene.text_problems(f"first line\nsee {text} here"), [(2, label)])

    def test_a_line_or_paragraph_separator_cannot_split_a_finding(self) -> None:
        """compose removes them before posting too."""
        for separator in (" ", " "):
            with self.subTest(separator=repr(separator)):
                key = "sk-" + "a" * 10 + separator + "a" * 14
                self.assertEqual(hygiene.text_problems(f"see {key} here"), [(1, "possible provider key")])

    def test_a_windows_home_directory_is_a_personal_path(self) -> None:
        for drive, users in (("C:", "Users"), ("d:", "users")):
            with self.subTest(drive=drive):
                path = "\\".join([drive, users, "someone", "project"])  # built from parts: the checker refuses it
                self.assertEqual(hygiene.line_problems(f"at {path} now"), ["personal filesystem path"])
        self.assertEqual(hygiene.line_problems("\\".join(["C:", "Program Files", "x"])), [])

    def test_a_tab_still_separates(self) -> None:
        self.assertEqual(hygiene.line_problems("sk-" + "a" * 10 + "\t" + "a" * 14), [])


class TextProblemTests(unittest.TestCase):
    def test_text_problems_gives_line_numbers(self) -> None:
        home = "/" + "home" + "/someone/x"
        self.assertEqual(hygiene.text_problems(f"ok\n{home}\n"), [(2, "personal filesystem path")])

    def test_text_without_problems_gives_none(self) -> None:
        self.assertEqual(hygiene.text_problems("one\ntwo\n"), [])

    def test_lines_end_only_at_a_newline(self) -> None:
        home = "/" + "home" + "/someone/x"
        self.assertEqual(hygiene.text_problems(f"ok\r\n{home}\r\n"), [(2, "personal filesystem path")])
        self.assertEqual(hygiene.text_problems(f"ok\x1d{home}"), [(1, "personal filesystem path")])


    def test_a_limit_ends_the_scan_after_that_many_problems(self) -> None:
        home = "/" + "home" + "/someone/x"
        text = "\n".join([home] * 5)
        self.assertEqual(hygiene.text_problems(text, limit=2), [(1, "personal filesystem path"),
                                                               (2, "personal filesystem path")])
        self.assertEqual(len(hygiene.text_problems(text)), 5)


class MessageProblemTests(unittest.TestCase):
    def test_a_message_may_refer_to_its_own_issue_and_hold_plain_text(self) -> None:
        for message in ("Fix the greeting\n\nCloses #12", "Fix the greeting (#12).", "A #hashtag, issue # 5, a@ b",
                        "Count to 12", "Use the gh tool and the GH- prefix"):
            with self.subTest(message=message):
                self.assertEqual(hygiene.message_problems(message, 12), [])

    def test_mentions_links_and_references_to_other_issues_are_named(self) -> None:
        mention, link, other = hygiene.MESSAGE_LABELS
        cases = {
            "Thanks @someone": [mention], "cc @org/team": [mention], "Mail me at a@example.com": [mention],
            "See github.com/o/r": [link], "See https://GitHub.COM/o/r/issues/3": [link],
            "Closes #3": [other], "Closes #12 and #13": [other], "Fixes #123": [other], "Fixes #012": [other],
            "See GH-4": [other], "See gh-12": [other], "Closes other/repo#12": [other],
            "@x github.com/ #1": [mention, link, other],
        }
        for message, labels in cases.items():
            with self.subTest(message=message):
                self.assertEqual(hygiene.message_problems(message, 12), labels)

    def test_without_an_issue_of_its_own_every_reference_is_another_issues(self) -> None:
        self.assertEqual(hygiene.message_problems("Closes #12", None), [hygiene.MESSAGE_LABELS[2]])


class ClosesEpicTests(unittest.TestCase):
    def test_a_closing_keyword_directly_before_the_epic_is_named(self) -> None:
        for message in ("Closes #12", "fixes: #12", "RESOLVED #12", "closed:#12", "Fix #12", "Resolve  #12",
                        "Add the design\n\nCloses #12", "closes\n#12", "Fixes #012",
                        "Closes https://github.com/o/r/issues/12", "Fixes github.com/o/r/pull/12",
                        "Fixes o/r#12", "Resolves GH-12", "see #3, then closes #12"):
            with self.subTest(message=message):
                self.assertTrue(hygiene.closes_epic(message, 12))

    def test_other_messages_do_not_close_the_epic(self) -> None:
        for message in ("See #12", "Closes #13", "Fixes #123", "Closes #1", "Fix the bug in #12", "Closes the epic #12",
                        "Add a prefix #12", "Closes # 12", "Count to 12", ""):
            with self.subTest(message=message):
                self.assertFalse(hygiene.closes_epic(message, 12))

    def test_the_rule_says_that_a_person_closes_an_epic_and_never_the_factory(self) -> None:
        words = " ".join((hygiene.closes_epic.__doc__ or "").split())
        self.assertIn("which only a person closes", words)
        self.assertNotIn("only the factory", words)

    def test_a_number_that_cannot_be_an_epic_closes_nothing(self) -> None:
        for epic in (0, -1, True, None, "12"):
            with self.subTest(epic=epic):
                self.assertFalse(hygiene.closes_epic("Closes #12", epic))


class LongMessageTests(unittest.TestCase):
    """A commit message is up to 100 kB: the rules that read it must not take longer for a pattern's backtracking."""

    SIZE = 100_000
    SECONDS = 2  # the bound is a few milliseconds; the rest leaves room for a slow machine

    def test_a_long_message_of_a_repeated_fragment_is_judged_by_both_rules_within_the_bound(self) -> None:
        for fragment in ("fix-", "fix.", "a", "close/", "fix-a/"):
            message = fragment * (self.SIZE // len(fragment))
            for name, rule in (("message_problems", lambda text: hygiene.message_problems(text, 12)),
                               ("closes_epic", lambda text: hygiene.closes_epic(text, 12))):
                with self.subTest(fragment=fragment, rule=name):
                    started = time.perf_counter()
                    rule(message)
                    self.assertLess(time.perf_counter() - started, self.SECONDS)

    def test_real_references_are_judged_as_before(self) -> None:
        for message in ("Resolves owner/name#12", "Closes https://github.com/owner/name/issues/12", "Closes #12",
                        "Fixes " + "o" * 39 + "/" + "n" * 100 + "#12", "closes o.w-n_er/na.me-1_#12"):
            with self.subTest(message=message):
                self.assertTrue(hygiene.closes_epic(message, 12))
        self.assertIn("a reference to an issue other than its own", hygiene.message_problems("See owner/name#12", 12))
        self.assertIn("a reference to an issue other than its own", hygiene.message_problems("Resolves owner/name#12", 12))
        self.assertEqual(hygiene.message_problems("Closes #12", 12), [])


class LabelTests(unittest.TestCase):
    def test_the_personal_path_label_is_the_one_the_patterns_carry(self) -> None:
        self.assertEqual(hygiene.PERSONAL_PATH_LABEL, "personal filesystem path")
        self.assertIn(hygiene.PERSONAL_PATH_LABEL, [label for label, _ in hygiene.PATTERNS])


class PrivateFileTests(unittest.TestCase):
    def test_private_file(self) -> None:
        for name in (".env", "apps/x/.env.local", "a/secrets/b.txt", "k.pem"):
            with self.subTest(name=name):
                self.assertTrue(hygiene.private_file(PurePosixPath(name)))
        for name in (".env.example", "apps/x/README.md"):
            with self.subTest(name=name):
                self.assertFalse(hygiene.private_file(PurePosixPath(name)))


if __name__ == "__main__":
    unittest.main()
