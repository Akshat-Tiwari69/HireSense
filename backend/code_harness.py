"""Test harness for candidate code: wrap, run output parsing, and comparison.

Every language prints the function's return value as compact JSON on a line
that starts with :data:`RESULT_MARKER`, after anything the candidate printed.
Results are compared as parsed values, so ``[0, 1]`` equals ``[0,1]``, Python's
``None`` equals ``null``, and a candidate's own debug prints never break a test.
"""

from __future__ import annotations

import ast
import json
import math

RESULT_MARKER = "__HIRESENSE_RESULT__"

_PYTHON_HARNESS = """

# __test__
import json as _hs_json


def _hs_default(value):
    if isinstance(value, (set, frozenset)):
        try:
            return sorted(value)
        except TypeError:
            return list(value)
    return repr(value)


for _hs_name, _hs_value in (("true", True), ("false", False), ("null", None)):
    globals().setdefault(_hs_name, _hs_value)
_hs_result = {func_name}({tc_input})
print("\\n{marker}" + _hs_json.dumps(_hs_result, separators=(",", ":"), default=_hs_default))
"""

_JAVASCRIPT_HARNESS = """

// __test__
const __hsResult = {func_name}({tc_input});
const __hsJson = JSON.stringify(
  __hsResult === undefined ? null : __hsResult,
  (_key, value) => (value instanceof Set ? [...value] : value instanceof Map ? Object.fromEntries(value) : value),
);
console.log("\\n{marker}" + (__hsJson === undefined ? "null" : __hsJson));
"""

_HARNESSES = {"python": _PYTHON_HARNESS, "javascript": _JAVASCRIPT_HARNESS}


def build_wrapper(code: str, language: str, tc_input: object, func_name: str) -> str | None:
    """Append a harness that calls ``func_name`` with the test input."""
    template = _HARNESSES.get(language)
    if template is None or not isinstance(func_name, str) or not func_name.isidentifier():
        return None
    return code + template.format(
        func_name=func_name,
        tc_input="" if tc_input is None else str(tc_input),
        marker=RESULT_MARKER,
    )


def split_output(stdout: object) -> tuple[str, str | None]:
    """Return ``(candidate_output, result_json)`` from harness stdout.

    ``result_json`` is None when the harness never printed a result, for
    example because the candidate's function raised.
    """
    if not isinstance(stdout, str):
        return "", None
    position = stdout.rfind(RESULT_MARKER)
    if position == -1:
        return stdout.strip(), None
    printed = stdout[:position].strip()
    result = stdout[position + len(RESULT_MARKER):].split("\n", 1)[0].strip()
    return printed, result


def _json_safe(value: object) -> object:
    """Round-trip a Python literal through JSON (tuples become lists, keys strings)."""
    def default(item):
        if isinstance(item, (set, frozenset)):
            try:
                return sorted(item)
            except TypeError:
                return list(item)
        raise TypeError(type(item).__name__)

    return json.loads(json.dumps(value, default=default))


_PARSE_ERRORS = (ValueError, TypeError, SyntaxError, MemoryError, RecursionError)


def parse_expected(text: object) -> tuple[bool, object]:
    """Parse a stored expected value as JSON, then as a Python literal."""
    if not isinstance(text, str):
        if isinstance(text, (int, float, bool)) or text is None:
            return True, text
        text = str(text)
    text = text.strip()
    try:
        return True, json.loads(text)
    except _PARSE_ERRORS:
        pass
    try:
        return True, _json_safe(ast.literal_eval(text))
    except _PARSE_ERRORS:
        return False, text


def canonical_expected(value: object) -> str:
    """Store expected values as compact JSON when they parse, else as trimmed text."""
    parsed, result = parse_expected(value)
    if not parsed:
        return str(result)
    try:
        return json.dumps(result, separators=(",", ":"), ensure_ascii=False)
    except _PARSE_ERRORS:
        return str(value).strip()


def _values_equal(actual: object, expected: object) -> bool:
    if isinstance(actual, bool) or isinstance(expected, bool):
        return isinstance(actual, bool) and isinstance(expected, bool) and actual == expected
    if isinstance(actual, (int, float)) and isinstance(expected, (int, float)):
        if isinstance(actual, int) and isinstance(expected, int):
            return actual == expected
        return math.isclose(actual, expected, rel_tol=1e-6, abs_tol=1e-9)
    if isinstance(actual, list) and isinstance(expected, list):
        return len(actual) == len(expected) and all(
            _values_equal(a, e) for a, e in zip(actual, expected)
        )
    if isinstance(actual, dict) and isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            _values_equal(actual[key], expected[key]) for key in actual
        )
    return actual == expected


def outputs_match(result_json: str | None, expected: object) -> bool:
    """Compare a harness result with a stored expected value.

    Used by both the candidate's example runs and server-side scoring.
    """
    if result_json is None:
        return False
    expected_parsed, expected_value = parse_expected(expected)
    try:
        actual_value = json.loads(result_json)
    except _PARSE_ERRORS:
        return result_json.strip() == str(expected_value).strip()
    try:
        if expected_parsed:
            return _values_equal(actual_value, expected_value)
        # An unquoted expected string such as  hello world  still matches "hello world".
        return isinstance(actual_value, str) and actual_value.strip() == expected_value
    except RecursionError:
        return False
