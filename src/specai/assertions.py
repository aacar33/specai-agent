"""One assertion language for every product type, and the mechanical grounding check."""

from __future__ import annotations

import json
import re

EXTRACT_KINDS = ("whole", "trimmed", "line", "regex", "json_pointer", "json_count")
COMPARES = ("equals", "contains", "not_contains", "matches", "type")
BASES = ("literal", "inferred")
TYPES = {
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: type(v) is int,
    "number": lambda v: type(v) in (int, float),
    "boolean": lambda v: type(v) is bool,
    "null": lambda v: v is None,
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
}
PATTERN_LIMIT = 200


class ExtractionError(ValueError):
    """The observation does not contain the value the assertion reads."""


def normalize(text: str) -> str:
    return " ".join(str(text).split()).strip()


def render(value) -> str:
    if isinstance(value, bool) or value is None:
        return json.dumps(value)
    if isinstance(value, (int, float)):
        return json.dumps(value)
    return str(value)


def _json(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError as error:
            raise ExtractionError(f"Observed value is not JSON: {error.msg}") from error
    return value


def _pointer(document, pointer: str):
    if pointer == "":
        return document
    if not pointer.startswith("/"):
        raise ExtractionError("A JSON pointer starts with /")
    value = document
    for token in pointer[1:].split("/"):
        token = token.replace("~1", "/").replace("~0", "~")
        if isinstance(value, dict) and token in value:
            value = value[token]
        elif isinstance(value, list) and token.isdigit() and int(token) < len(value):
            value = value[int(token)]
        else:
            raise ExtractionError(f"JSON pointer {pointer} is absent")
    return value


def extract(value, kind: str, arg: str):
    if kind == "whole":
        return value
    if kind == "trimmed":
        return str(value).strip()
    if kind == "line":
        try:
            index = int(arg)
        except ValueError as error:
            raise ExtractionError("line needs an integer argument") from error
        lines = str(value).splitlines()
        position = index - 1 if index > 0 else index
        if index == 0 or not -len(lines) <= position < len(lines):
            raise ExtractionError(f"Line {index} is absent ({len(lines)} lines observed)")
        return lines[position]
    if kind == "regex":
        if len(arg) > PATTERN_LIMIT:
            raise ExtractionError("Pattern is too long")
        try:
            match = re.search(arg, str(value), re.MULTILINE)
        except re.error as error:
            raise ExtractionError(f"Invalid pattern: {error}") from error
        if not match:
            raise ExtractionError("Pattern did not match")
        return match[1] if match.re.groups else match[0]
    if kind == "json_pointer":
        return _pointer(_json(value), arg)
    if kind == "json_count":
        target = _pointer(_json(value), arg)
        if not isinstance(target, (list, dict)):
            raise ExtractionError("json_count needs an array or object")
        return len(target)
    raise ExtractionError(f"Unknown extraction {kind}")


def compare(actual, op: str, expected) -> bool:
    if op == "equals":
        if isinstance(expected, bool) or isinstance(actual, bool):
            return type(actual) is type(expected) and actual == expected
        if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
            return actual == expected
        return type(actual) is type(expected) and actual == expected
    if op == "contains":
        return isinstance(actual, str) and render(expected) in actual
    if op == "not_contains":
        return isinstance(actual, str) and render(expected) not in actual
    if op == "matches":
        pattern = render(expected)
        if len(pattern) > PATTERN_LIMIT:
            return False
        try:
            return re.fullmatch(pattern, render(actual), re.DOTALL) is not None
        except re.error:
            return False
    if op == "type":
        check = TYPES.get(render(expected))
        return bool(check and check(actual))
    return False


def evaluate(assertion: dict, observation: dict) -> dict:
    field = assertion["field"]
    if field not in observation:
        return {"passed": False, "actual": None, "error": f"Field {field} was not observed"}
    try:
        actual = extract(observation[field], assertion["extract"]["kind"], assertion["extract"]["arg"])
    except ExtractionError as error:
        return {"passed": False, "actual": None, "error": str(error)}
    return {"passed": compare(actual, assertion["compare"], assertion["expected"]), "actual": actual, "error": None}


def form_problems(assertion: dict) -> list[str]:
    """Catch assertions that could never evaluate, before anyone reviews them."""
    problems = []
    kind, arg = assertion["extract"]["kind"], assertion["extract"]["arg"]
    if kind == "line" and not re.fullmatch(r"-?[1-9]\d*", arg.strip()):
        problems.append(
            f"extract line arg must be the line number in digits, such as \"1\" for the first line or "
            f"\"-1\" for the last. {arg!r} is not a line number, so this assertion cannot be read"
        )
    elif kind == "regex":
        try:
            re.compile(arg)
        except re.error as error:
            problems.append(f"extract regex arg did not compile ({error}). The arg is the pattern itself")
        if not arg or len(arg) > PATTERN_LIMIT:
            problems.append(f"extract regex needs a pattern of 1 to {PATTERN_LIMIT} characters")
    elif kind in {"json_pointer", "json_count"} and arg and not arg.startswith("/"):
        problems.append(
            f"extract {kind} arg must be empty or a JSON pointer starting with /, such as /0/qty. Got {arg!r}"
        )
    expected = assertion["expected"]
    if assertion["compare"] == "matches":
        try:
            re.compile(render(expected))
        except re.error as error:
            problems.append(f"matches expected a regular expression, but {render(expected)!r} did not compile ({error})")
    elif assertion["compare"] == "type" and render(expected) not in TYPES:
        problems.append(f"type expected one of {', '.join(TYPES)}. Got {render(expected)!r}")
    return problems


def _named_fixture(requirement: str, relative: str) -> bool:
    leaf = relative.rsplit("/", 1)[-1]
    return re.search(rf"(?<![\w./-]){re.escape(leaf)}(?![\w./-])", requirement) is not None


def _conversions(requirement: str):
    lowered = requirement.lower()
    transforms = []
    if "uppercase" in lowered:
        transforms.append(str.upper)
    if "lowercase" in lowered:
        transforms.append(str.lower)
    return transforms


def _fixture_match(requirement: str, fixtures: dict[str, str] | None, expected: str):
    """The named fixture after the stated conversion, when expected is that text or lacks its final line break."""
    if not fixtures or not isinstance(expected, str):
        return None
    transforms = _conversions(requirement)
    if not transforms:
        return None
    wanted = expected.replace("\r\n", "\n")
    for name, content in fixtures.items():
        if not _named_fixture(requirement, name):
            continue
        text = content.replace("\r\n", "\n")
        for transform in transforms:
            converted = transform(text)
            if wanted == converted or (converted.endswith("\n") and wanted == converted[:-1]):
                return name.rsplit("/", 1)[-1], converted, wanted != converted
    return None


def _fixture_expectation(requirement: str, fixtures: dict[str, str] | None, expected: str) -> bool:
    """A named fixture after the conversion the requirement states is part of the contract."""
    found = _fixture_match(requirement, fixtures, expected)
    return bool(found and not found[2])


def _fixture_correction(name: str, converted: str, *, basis: str, missing_break: bool) -> str:
    shown = json.dumps(converted, ensure_ascii=False)
    if missing_break:
        text = (f"expected value is {name} after the conversion the requirement states, "
                f"apart from the final line break. The expected text is {shown}.")
    else:
        text = (f"expected value is {name} after the conversion the requirement states. "
                f"The expected text is {shown}.")
    if basis == "literal":
        text += " Mark the assertion inferred."
    return text


def grounding_problems(assertion: dict, requirement: str, fixtures: dict[str, str] | None = None) -> list[str]:
    """Check that each expectation is anchored in the contract, independently of any model."""
    problems = []
    quote = normalize(assertion.get("quote", ""))
    if not quote or quote not in normalize(requirement):
        problems.append("quote must be an exact, contiguous span of the requirement text")
    basis = assertion.get("basis")
    if basis not in BASES:
        problems.append("basis must be literal or inferred")
    elif basis == "literal":
        expected = normalize(render(assertion.get("expected")))
        if assertion.get("compare") == "matches":
            problems.append("a regular-expression expectation is never literal; mark it inferred")
        elif not expected:
            problems.append("an empty expected value is never literal")
        elif quote and expected not in quote:
            found = _fixture_match(requirement, fixtures, assertion.get("expected"))
            if found:
                problems.append(_fixture_correction(found[0], found[1], basis="literal", missing_break=found[2]))
            else:
                problems.append(
                    f"expected value {render(assertion.get('expected'))!r} does not appear in the quote; "
                    "copy it from the contract or mark the assertion inferred"
                )
    elif (basis == "inferred" and assertion.get("compare") in {"equals", "contains", "not_contains"}
          and isinstance(assertion.get("expected"), str)):
        expected = assertion.get("expected")
        if (normalize(expected) and normalize(expected) not in normalize(requirement)
                and not _fixture_expectation(requirement, fixtures, expected)):
            found = _fixture_match(requirement, fixtures, expected)
            if found:
                problems.append(_fixture_correction(found[0], found[1], basis="inferred", missing_break=True))
            else:
                problems.append(
                    f"expected value {expected!r} appears nowhere in the requirement. "
                    "What the probe observed is evidence of how to run the product, not the expected value. "
                    "If the requirement says a named fixture is printed or converted, the expected text is "
                    "that fixture after the conversion, including its line breaks. "
                    "Use text the requirement states. Reserve inferred for a value the contract implies "
                    "without spelling it, such as an exit code."
                )
    return problems
