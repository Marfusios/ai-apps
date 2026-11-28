"""The plan format of factory/PLAN_FORMAT.md: parse a PLAN.md into steps with digests, and check a change to one."""

import hashlib
import re
from dataclasses import dataclass

MAX_PLAN_BYTES = 200_000
MAX_STEPS = 30
MAX_STEP_CHARS = 20_000
MAX_TITLE_CHARS = 120
MAX_PLAN_TITLE_CHARS = 300
MAX_PROBLEMS = 100  # a plan or a change reports at most this many problems, then one that says more were left out
RISKS = ("low", "medium", "high")
STEP_ID = re.compile(r"S[1-9][0-9]{0,3}")
EPIC_DIRECTORY = re.compile(r"([1-9][0-9]{0,8})-[a-z0-9]+(?:-[a-z0-9]+)*")  # an epic's directory: <issue number>-<slug>
MAX_EPIC_DIRECTORY_CHARS = 100  # the longest name of an epic's directory, so that its paths stay within the readers' limit
REMOVED = hashlib.sha256(b"").hexdigest()  # the digest of a step that is no longer in the plan

_TITLE_PREFIX = "# Plan: "
_OVERVIEW_HEADING = "## Overview"
_ACCEPTANCE = "### Acceptance criteria"
_VERIFICATION = "### Verification"
_FIELD_NAMES = ("Depends on", "Risk", "Scope")
_BLANK_CHARS = " \t"  # what a line may end in without changing it; every other character is content
_BYTE_ORDER_MARK = "\ufeff"

# Why no pattern backtracks badly: each is anchored at its start, searched or matched once per line, and holds no
# nested or overlapping repeat. `_ATX` is up to three spaces, one to six `#`, then a space, a tab or the end: the
# repeats are bounded by 3 and 6 and the next token cannot be the repeated character, so a failure costs at most a
# few dozen steps. `_EPIC_LINE` is a literal and one to nine digits. `_STEP_NUMBER` and `STEP_ID` are a literal and
# digits, matched in full. `_CONTROL` is one character class, scanned once. `EPIC_DIRECTORY` is the format of
# `[a-z0-9]+(-[a-z0-9]+)*`: the hyphen between the groups separates them, so no text splits two ways.
_ATX = re.compile(r" {0,3}(#{1,6})(?:[ \t]|\Z)")
_EPIC_LINE = re.compile(r"Epic: #([1-9][0-9]{0,8})")
_STEP_NUMBER = re.compile(r"S[0-9]+")
_CONTROL = re.compile("[\x00-\x08\x0a-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069\ud800-\udfff]")

# The fixed sentences of the problems. None of them holds a word of the plan. `_say` registers every sentence the
# module can put in a Problem (the two that hold `{number}` are templates, filled only with the digits of an
# identifier that matched `STEP_ID`), so that a test can require that no problem is built from another text.
_RULE_SENTENCES: list[str] = []


def _say(sentence: str) -> str:
    _RULE_SENTENCES.append(sentence)
    return sentence


_NOT_UTF8 = _say("the file is not valid UTF-8")
_TOO_BIG = _say(f"the file is larger than {MAX_PLAN_BYTES} bytes")
_TITLE = _say(f"the first line that is not blank must be '# Plan: <title>' with a title of 1 to {MAX_PLAN_TITLE_CHARS} characters, no leading space and no closing run of '#'")
_EPIC = _say("the next line that is not blank must be 'Epic: #<n>' with a positive number without leading zeros")
_EPIC_MISMATCH = _say("the Epic line must name the epic this plan belongs to")
_OVERVIEW = _say("the next line that is not blank must be '## Overview'")
_OVERVIEW_EMPTY = _say("the Overview needs at least one line that is not blank")
_NOT_A_STEP = _say("after the Overview every level-2 heading must be a step heading '## S<n>: <title>'")
_LEVEL_ONE = _say("a level-1 heading may appear only as the first line")
_UNDERLINE = _say("a line of only '=' or '-' characters could turn the line above it into a heading")
_ID_FORM = _say("a step identifier must be S followed by a positive number of at most four digits without leading zeros")
_ID_ORDER = _say("step identifiers must strictly increase")
_STEP_TITLE = _say(f"a step title must have 1 to {MAX_TITLE_CHARS} printable characters, no leading space and no closing run of '#'")
_STEP_COUNT = _say(f"a plan must have 1 to {MAX_STEPS} steps")
_FIELDS = _say(
    "the first three lines of a step that are not blank must be '- **Depends on:** <value>', '- **Risk:** <value>' and "
    "'- **Scope:** <value>' in that order, one directly after the other, each with a value"
)
_DEPENDS = _say("Depends on must be 'none' or step identifiers separated by commas")
_DEPENDS_TWICE = _say("Depends on names a step twice")
_DEPENDS_EARLIER = _say("Depends on must name only earlier steps of this plan")
_RISK = _say("Risk must be low, medium or high")
_SUB_HEADINGS = _say("a step needs the sub-headings '### Acceptance criteria' and '### Verification', each once, in that order")
_OTHER_HEADING = _say("a step may hold no other heading of level 3 or deeper")
_ITEMS = _say("each sub-heading needs at least one list item '- <text>' on one line")
_COMMAND = _say("a verification item must be exactly one command in one pair of backticks, with no backtick inside")
_OTHER_LINE = _say("a step may hold no line that is not blank except its fields, its sub-headings and their list items")
_STEP_SIZE = _say(f"a step section may hold at most {MAX_STEP_CHARS} characters")
_OVERVIEW_HIDDEN = _say(
    "a line of the Overview may not start an HTML block or be a link reference definition, which a reader of the page "
    "does not see"
)
_FENCE = _say("a line may not be a code fence, also after quote or list markers")
_COMMENT = _say("an HTML comment hides text from the rendered page and may not appear")
_CONTROL_CHARACTER = _say("a line holds a control character other than tab")
_GAP = _say("the identifier S{number} leaves a gap: a new plan numbers its steps S1, S2, ... without gaps")
_REUSED = _say("S{number} is below the highest identifier of the base: a step added later takes the next unused number")
_MORE = _say("more problems were left out")

PARSE_SENTENCES = tuple(_RULE_SENTENCES)


@dataclass(frozen=True)
class Problem:
    """A way a plan breaks the format: a fixed sentence at a line, or at line 0 for the file as a whole."""

    line: int
    text: str

    def __str__(self) -> str:
        return f"line {self.line}: {self.text}" if self.line else self.text


@dataclass(frozen=True)
class Step:
    """One step of a plan; `text` is its section with LF line ends and no trailing spaces or blank lines."""

    id: str
    number: int
    title: str
    depends_on: tuple[str, ...]
    risk: str
    scope: str
    criteria: tuple[str, ...]
    verification: tuple[str, ...]
    text: str
    digest: str
    line: int


@dataclass(frozen=True)
class Plan:
    """A parsed plan. `steps` is empty unless the plan has no problem at all, so a caller that forgets `ok` finds nothing
    to act on. `problems` holds at most `MAX_PROBLEMS` problems, then one of line 0 that says more were left out."""

    title: str
    epic: int | None
    overview: str
    steps: tuple[Step, ...]
    problems: tuple[Problem, ...]

    @property
    def ok(self) -> bool:
        return not self.problems

    def step(self, id: str) -> Step | None:
        return next((step for step in self.steps if step.id == id), None)


@dataclass(frozen=True)
class _Parsed:
    plan: Plan
    found: tuple[Problem, ...]  # every problem, in line order, before the cap of `Plan.problems`
    heading_ids: tuple[tuple[int, int], ...]  # (line, number) of every step heading with a valid identifier


class _Problems:
    """The problems found so far, each (line, sentence) once."""

    def __init__(self) -> None:
        self._found: dict[tuple[int, str], None] = {}

    def add(self, line: int, text: str) -> None:
        self._found.setdefault((line, text))

    def merge(self, other: "_Problems") -> None:
        self._found.update(other._found)

    def __bool__(self) -> bool:
        return bool(self._found)

    def result(self) -> tuple[Problem, ...]:
        return tuple(Problem(line, text) for line, text in sorted(self._found, key=lambda key: key[0]))


def _capped(problems: tuple[Problem, ...]) -> tuple[Problem, ...]:
    if len(problems) <= MAX_PROBLEMS:
        return problems
    return problems[:MAX_PROBLEMS] + (Problem(0, _MORE),)


def _lines(text: str) -> list[str]:
    """The lines of a text: CRLF and lone CR are LF, and no line ends in a space or a tab."""
    return [line.rstrip(_BLANK_CHARS) for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]


def _level(line: str) -> int:
    """The level of the Markdown heading a line starts, or 0 when it starts none."""
    match = _ATX.match(line)
    return len(match[1]) if match else 0


def _next_nonblank(lines: list[str], start: int) -> int | None:
    return next((index for index in range(start, len(lines)) if lines[index]), None)


def _skip_indent(line: str) -> str:
    count = 0
    while count < 3 and count < len(line) and line[count] == " ":
        count += 1
    return line[count:]


def _is_digit(char: str) -> bool:
    return char.isascii() and char.isdecimal()


def _opens_fence(line: str) -> bool:
    """Whether a line is a fence: after any run of quote and list markers, each with up to three spaces before it.

    A quote marker is `>`, which may be followed by one more space or tab; a list marker is `-`, `*` or `+`, or one to
    nine digits and `.` or `)`, followed by a space or a tab. After a marker a tab counts as a space, since a renderer
    reads it as up to four. Every step moves the index forward, so a line of markers costs one pass.
    """
    index, size = 0, len(line)
    indent = " "  # only spaces indent a line itself; after a marker a tab does too
    while True:
        spaces = 0
        while spaces < 3 and index < size and line[index] in indent:
            index += 1
            spaces += 1
        if line.startswith(("```", "~~~"), index):
            return True
        indent = " \t"
        if line.startswith(">", index):
            index += 1
            if line[index:index + 1] in (" ", "\t"):
                index += 1
        elif line[index:index + 1] in ("-", "*", "+") and line[index + 1:index + 2] in (" ", "\t"):
            index += 2
        else:
            digits = 0
            while digits < 10 and _is_digit(line[index + digits:index + digits + 1]):
                digits += 1
            marker = index + digits
            if not 1 <= digits <= 9 or line[marker:marker + 1] not in (".", ")") or line[marker + 1:marker + 2] not in (" ", "\t"):
                return False
            index = marker + 2


def _is_underline(line: str) -> bool:
    body = _skip_indent(line)
    return bool(body) and (not body.strip("=") or not body.strip("-"))


def _check_lines(lines: list[str], title_index: int | None, problems: _Problems) -> None:
    """Rules 15 to 17 on every line, and rule 4's ban on a level-1 heading after the first line."""
    for index, line in enumerate(lines):
        number = index + 1
        if _CONTROL.search(line):
            problems.add(number, _CONTROL_CHARACTER)
        if "<!--" in line:
            problems.add(number, _COMMENT)
        if _opens_fence(line):
            problems.add(number, _FENCE)
        if index != title_index and _level(line) == 1:
            problems.add(number, _LEVEL_ONE)


def _valid_title(title: str, limit: int) -> bool:
    """A title of 1 to `limit` characters with no leading space and no closing run of `#` that a heading would hide."""
    if not 1 <= len(title) <= limit or title[0] in _BLANK_CHARS:
        return False
    kept = title.rstrip("#")
    return kept == title or (kept != "" and kept[-1] not in _BLANK_CHARS)


def _hides_text(line: str) -> bool:
    """Whether a line starts an HTML block or a link reference definition, which the rendered page does not show."""
    body = _skip_indent(line)
    if body.startswith("<"):
        following = body[1:2]
        return following in ("/", "!", "?") or (following.isascii() and following.isalpha())
    close = body.find("]") if body.startswith("[") else -1
    return close != -1 and body[close + 1:close + 2] != "(" and "]:" in body[close:]


def _command(item: str) -> str | None:
    """The command of a verification item: one pair of backticks around text that holds none and has no edge space."""
    inner = item[1:-1]
    if len(item) < 3 or item[0] != "`" or item[-1] != "`" or "`" in inner or inner[0] in _BLANK_CHARS or inner[-1] in _BLANK_CHARS:
        return None
    return inner


def _item(line: str) -> str | None:
    """The text of a list item `- <text>`, or None for any other line."""
    return line[2:] if line.startswith("- ") and len(line) > 2 and line[2] not in _BLANK_CHARS else None


class _StepReader:
    """Reads the step sections of one plan, keeping what each step needs to know of the steps before it."""

    def __init__(self, lines: list[str], problems: _Problems) -> None:
        self._lines = lines
        self._problems = problems
        self._earlier: set[str] = set()
        self._highest = 0
        self.steps: list[Step] = []
        self.heading_ids: list[tuple[int, int]] = []
        self.sections = 0

    def read(self, start: int, end: int) -> None:
        """Rules 4 to 14 for the section from the level-2 heading at `start` to the line before `end`."""
        number = start + 1
        shape = self._heading_shape(self._lines[start])
        if shape is None:
            self._problems.add(number, _NOT_A_STEP)
            return
        self.sections += 1
        ident, title = shape
        local = _Problems()
        valid_id = STEP_ID.fullmatch(ident) is not None
        if not valid_id:
            local.add(number, _ID_FORM)
        elif int(ident[1:]) <= self._highest:
            local.add(number, _ID_ORDER)
        if not (_valid_title(title, MAX_TITLE_CHARS) and title.isprintable()):
            local.add(number, _STEP_TITLE)
        fields, after_fields = self._read_fields(start, end, local)
        criteria, commands = self._read_lists(start, after_fields, end, local)
        text = self._text(start, end)
        if len(text) > MAX_STEP_CHARS:
            local.add(number, _STEP_SIZE)
        if valid_id:
            self.heading_ids.append((number, int(ident[1:])))
            self._highest = max(self._highest, int(ident[1:]))
            self._earlier.add(ident)
        self._problems.merge(local)
        if valid_id and fields is not None and not local:
            depends, risk, scope = fields
            digest = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()
            self.steps.append(Step(ident, int(ident[1:]), title, depends, risk, scope, criteria, commands, text, digest, number))

    @staticmethod
    def _heading_shape(heading: str) -> tuple[str, str] | None:
        """(identifier, title) of a step heading, or None when the level-2 heading is of another shape."""
        if not heading.startswith("## "):
            return None
        ident, colon, rest = heading[3:].partition(":")
        if not colon or not _STEP_NUMBER.fullmatch(ident) or rest[:1] not in ("", " "):
            return None
        return ident, rest[1:]

    def _text(self, start: int, end: int) -> str:
        stop = end
        while stop > start + 1 and not self._lines[stop - 1]:
            stop -= 1
        return "\n".join(self._lines[start:stop])

    def _read_fields(self, start: int, end: int, local: _Problems) -> tuple[tuple[tuple[str, ...], str, str] | None, int]:
        """Rules 8 to 10. Return the three fields, or None, and the index of the first line after the fields."""
        first = _next_nonblank(self._lines, start + 1)
        if first is None or first >= end:
            local.add(start + 1, _FIELDS)
            return None, end
        values: list[str] = []
        for offset, name in enumerate(_FIELD_NAMES):
            index = first + offset
            line = self._lines[index] if index < end else ""
            if not line or _level(line) > 0:
                local.add(index + 1 if index < end else start + 1, _FIELDS)
                return None, index
            value = self._field_value(line, name)
            if value is None:
                local.add(index + 1, _FIELDS)
                return None, index + 1
            values.append(value)
        depends = self._depends(values[0], first + 1, local)
        if values[1] not in RISKS:
            local.add(first + 2, _RISK)
        if depends is None or values[1] not in RISKS:
            return None, first + 3
        return (depends, values[1], values[2]), first + 3

    @staticmethod
    def _field_value(line: str, name: str) -> str | None:
        prefix = f"- **{name}:**"
        if not line.startswith(prefix):
            return None
        rest = line[len(prefix):]
        return rest[1:] if len(rest) >= 2 and rest[0] == " " and rest[1] not in _BLANK_CHARS else None

    def _depends(self, value: str, line: int, local: _Problems) -> tuple[str, ...] | None:
        """Rule 9: `none`, or identifiers of earlier steps without repeats."""
        if value == "none":
            return ()
        named: list[str] = []
        known: set[str] = set()
        valid = True
        for part in value.split(","):
            part = part.strip(" ")
            if STEP_ID.fullmatch(part) is None:
                local.add(line, _DEPENDS)
                valid = False
            elif part in known:
                local.add(line, _DEPENDS_TWICE)
                valid = False
            elif part not in self._earlier:
                local.add(line, _DEPENDS_EARLIER)
                valid = False
            else:
                named.append(part)
            known.add(part)
        return tuple(named) if valid else None

    def _read_lists(self, start: int, begin: int, end: int, local: _Problems) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Rules 11 to 13: the two sub-headings and their list items; any other line is a problem."""
        headings: list[str] = []
        heading_lines: dict[str, int] = {}
        counts = {_ACCEPTANCE: 0, _VERIFICATION: 0}
        criteria: list[str] = []
        commands: list[str] = []
        current: str | None = None
        for index in range(begin, end):
            line = self._lines[index]
            number = index + 1
            if not line:
                continue
            if line in counts:
                headings.append(line)
                heading_lines.setdefault(line, number)
                current = line
            elif _level(line) == 1:
                continue  # reported for the whole file by `_check_lines`
            elif _level(line) >= 3:
                local.add(number, _OTHER_HEADING)
            elif current is None or (line != "-" and _item(line) is None):
                local.add(number, _OTHER_LINE)
            else:
                counts[current] += 1
                text = _item(line)
                if text is None:
                    local.add(number, _ITEMS)
                elif current == _ACCEPTANCE:
                    criteria.append(text)
                elif (command := _command(text)) is None:
                    local.add(number, _COMMAND)
                else:
                    commands.append(command)
        if headings != [_ACCEPTANCE, _VERIFICATION]:
            local.add(start + 1, _SUB_HEADINGS)
        for heading, line_number in heading_lines.items():
            if counts[heading] == 0:
                local.add(line_number, _ITEMS)
        return tuple(criteria), tuple(commands)


def _read_header(lines: list[str], first: int, epic: int | None, problems: _Problems) -> tuple[str, int | None, int | None, int]:
    """Rules 1 to 3. Return the title, the epic's number, the index of the Overview heading and where the body starts."""
    line = lines[first]
    title = line[len(_TITLE_PREFIX):] if line.startswith(_TITLE_PREFIX) else ""
    if not title or not _valid_title(title, MAX_PLAN_TITLE_CHARS):
        problems.add(first + 1, _TITLE)
        title = ""
    epic_index = _next_nonblank(lines, first + 1)
    if epic_index is None:
        problems.add(0, _EPIC)
        problems.add(0, _OVERVIEW)
        return title, None, None, len(lines)
    number = None
    match = _EPIC_LINE.fullmatch(lines[epic_index])
    if match is None:
        problems.add(epic_index + 1, _EPIC)
    else:
        number = int(match[1])
        if epic is not None and number != epic:
            problems.add(epic_index + 1, _EPIC_MISMATCH)
    overview_index = _next_nonblank(lines, epic_index + 1)
    if overview_index is None:
        problems.add(0, _OVERVIEW)
        return title, number, None, len(lines)
    if lines[overview_index] == _OVERVIEW_HEADING:
        return title, number, overview_index, overview_index + 1
    problems.add(overview_index + 1, _OVERVIEW)
    return title, number, None, overview_index


def _parse(text: str, epic: int | None) -> _Parsed:
    lines = _lines(text)
    problems = _Problems()
    first = _next_nonblank(lines, 0)
    _check_lines(lines, first, problems)
    title, number, overview_index, body = "", None, None, len(lines)
    if first is None:
        problems.add(0, _TITLE)
    else:
        title, number, overview_index, body = _read_header(lines, first, epic, problems)
    headings = [index for index in range(body, len(lines)) if _level(lines[index]) == 2]
    overview_end = headings[0] if headings else len(lines)
    if overview_index is not None and not any(lines[body:overview_end]):
        problems.add(overview_index + 1, _OVERVIEW_EMPTY)
    for index in range(body, overview_end):
        if _is_underline(lines[index]):
            problems.add(index + 1, _UNDERLINE)
        if _hides_text(lines[index]):
            problems.add(index + 1, _OVERVIEW_HIDDEN)
    reader = _StepReader(lines, problems)
    for position, start in enumerate(headings):
        reader.read(start, headings[position + 1] if position + 1 < len(headings) else len(lines))
    if not 1 <= reader.sections <= MAX_STEPS:
        problems.add(0, _STEP_COUNT)
    overview = "\n".join(lines[body:overview_end]).strip("\n") if overview_index is not None else ""
    found = problems.result()
    steps = () if found else tuple(reader.steps)
    return _Parsed(Plan(title, number, overview, steps, _capped(found)), found, tuple(reader.heading_ids))


def _unreadable(sentence: str) -> _Parsed:
    return _Parsed(Plan("", None, "", (), (Problem(0, sentence),)), (Problem(0, sentence),), ())


def _parse_text(text: str, epic: int | None) -> _Parsed:
    """The rules of the file itself, then the rules of the format: at most `MAX_PLAN_BYTES` bytes in UTF-8 (a lone
    surrogate counts three, as `surrogatepass` encodes it), and one leading byte order mark does not count as text."""
    if len(text) > MAX_PLAN_BYTES or len(text.encode("utf-8", "surrogatepass")) > MAX_PLAN_BYTES:
        return _unreadable(_TOO_BIG)
    return _parse(text.removeprefix(_BYTE_ORDER_MARK), epic)


def _parse_data(data: bytes, epic: int | None) -> _Parsed:
    """Like `_parse_text` on the bytes of a file: bytes that are not UTF-8 are one problem, and the size is the file's."""
    if len(data) > MAX_PLAN_BYTES:
        return _unreadable(_TOO_BIG)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return _unreadable(_NOT_UTF8)
    return _parse_text(text, epic)


def parse(text: str, *, epic: int | None = None) -> Plan:
    """The plan in a text, with every problem the rules find (at most `MAX_PROBLEMS`, in line order).

    The text is judged as the file it would be: over `MAX_PLAN_BYTES` bytes in UTF-8 is the one problem, and one leading
    byte order mark is dropped, so `parse` of decoded bytes equals `parse_bytes` of them. `epic`, when given, is the
    number the Epic line must name. `steps` is empty unless there is no problem at all: check `ok` first.
    """
    return _parse_text(text, epic).plan


def parse_bytes(data: bytes, *, epic: int | None = None) -> Plan:
    """The plan in a file's bytes: more than `MAX_PLAN_BYTES` bytes, or bytes that are not UTF-8, are the one problem;
    otherwise as `parse` of the decoded text, whose `steps` are likewise empty unless the plan has no problem."""
    return _parse_data(data, epic).plan


def lint_change(data: bytes, *, epic: int, base: bytes | None) -> tuple[Problem, ...]:
    """The problems of `parse_bytes` of a changed file, then those of the change, at most `MAX_PROBLEMS` of them.

    Both the file and the base are read like `parse_bytes` reads a file, so the linter and the split cannot disagree
    about what a file is. Against no base (a new file), a step number more than one above the one before it is a gap.
    Against a base, a step number that the base's step headings lack and that is below their highest is a reuse. The
    base's valid step headings count even when the base has other problems, since a person is asked to repair exactly
    such a plan; a base with no readable step heading, or one that is not a readable file, adds no problem.
    """
    parsed = _parse_data(data, epic)
    problems = _Problems()
    if base is None:
        previous = 0
        for line, number in parsed.heading_ids:
            if number > previous + 1:
                problems.add(line, _GAP.format(number=number))
            previous = number
    else:
        known = {number for _, number in _parse_data(base, None).heading_ids}
        if known:
            highest = max(known)
            for line, number in parsed.heading_ids:
                if number not in known and number < highest:
                    problems.add(line, _REUSED.format(number=number))
    return _capped(parsed.found + problems.result())
