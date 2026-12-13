"""Candidate code harness: correct solutions must pass in every language (issue #57)."""

import shutil
import subprocess
import sys

import pytest

import interviewee_answers
import questions_bank
from ai_question_generator import AIQuestionGenerator
from code_harness import (
    RESULT_MARKER,
    build_wrapper,
    canonical_expected,
    outputs_match,
    split_output,
)

_INTERPRETERS = {"python": [sys.executable, "-I", "-c"], "javascript": ["node", "-e"]}
_HAS_NODE = shutil.which("node") is not None
LANGUAGES = [
    "python",
    pytest.param(
        "javascript", marks=pytest.mark.skipif(not _HAS_NODE, reason="node is not installed")
    ),
]


def run_locally(source, language):
    """Stand-in for Piston: run the wrapped source and return stdout, or None on failure."""
    completed = subprocess.run(
        [*_INTERPRETERS[language], source],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    return completed.stdout.strip() if completed.returncode == 0 else None


SOLUTIONS = {
    "two_sum": {
        "python": (
            "def two_sum(nums, target):\n"
            "    seen = {}\n"
            "    for i, n in enumerate(nums):\n"
            "        if target - n in seen:\n"
            "            return [seen[target - n], i]\n"
            "        seen[n] = i\n"
        ),
        "javascript": (
            "function twoSum(nums, target) {\n"
            "  const seen = new Map();\n"
            "  for (let i = 0; i < nums.length; i++) {\n"
            "    if (seen.has(target - nums[i])) return [seen.get(target - nums[i]), i];\n"
            "    seen.set(nums[i], i);\n"
            "  }\n"
            "}\n"
        ),
    },
    "is_valid": {
        "python": (
            "def is_valid(s):\n"
            "    pairs, stack = {')': '(', ']': '[', '}': '{'}, []\n"
            "    for ch in s:\n"
            "        if ch in pairs:\n"
            "            if not stack or stack.pop() != pairs[ch]:\n"
            "                return False\n"
            "        else:\n"
            "            stack.append(ch)\n"
            "    return not stack\n"
        ),
        "javascript": (
            "function isValid(s) {\n"
            "  const pairs = { ')': '(', ']': '[', '}': '{' }; const stack = [];\n"
            "  for (const ch of s) {\n"
            "    if (pairs[ch]) { if (stack.pop() !== pairs[ch]) return false; }\n"
            "    else stack.push(ch);\n"
            "  }\n"
            "  return stack.length === 0;\n"
            "}\n"
        ),
    },
    "merge_k_lists": {
        "python": (
            "import heapq\n\n"
            "def merge_k_lists(lists):\n"
            "    print('debugging output is fine')\n"
            "    return list(heapq.merge(*lists))\n"
        ),
        "javascript": (
            "function mergeKLists(lists) {\n"
            "  console.log('debugging output is fine');\n"
            "  return lists.flat().sort((a, b) => a - b);\n"
            "}\n"
        ),
    },
}


def _fallback_problems():
    generator = AIQuestionGenerator.__new__(AIQuestionGenerator)
    problems = [generator._get_fallback_coding_problem(level) for level in ("easy", "medium", "hard")]
    problems += [questions_bank.get_coding_problem(level) for level in ("easy", "medium")]
    return problems


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("problem", _fallback_problems(), ids=lambda problem: problem["title"])
def test_correct_solutions_pass_every_fallback_problem(monkeypatch, problem, language):
    starter = questions_bank.normalize_starter_code(problem["starter_code"])
    python_name = questions_bank.get_starter_function_name(starter["python"], "python")
    monkeypatch.setattr(interviewee_answers, "_run_one_piston", run_locally)

    passed, total = interviewee_answers._evaluate_server_side(
        SOLUTIONS[python_name][language], language, problem["test_cases"], starter
    )

    assert total == len(problem["test_cases"][:10])
    assert passed == total


@pytest.mark.parametrize("language", LANGUAGES)
def test_wrong_and_crashing_solutions_fail(monkeypatch, language):
    problem = questions_bank.get_coding_problem("easy")
    starter = questions_bank.normalize_starter_code(problem["starter_code"])
    monkeypatch.setattr(interviewee_answers, "_run_one_piston", run_locally)
    wrong = {
        "python": "def two_sum(nums, target):\n    return [1, 0]\n",
        "javascript": "function twoSum(nums, target) { return [1, 0]; }\n",
    }
    crash = {
        "python": "def two_sum(nums, target):\n    raise ValueError('boom')\n",
        "javascript": "function twoSum(nums, target) { throw new Error('boom'); }\n",
    }

    for source in (wrong[language], crash[language]):
        assert interviewee_answers._evaluate_server_side(
            source, language, problem["test_cases"], starter
        ) == (0, 2)


@pytest.mark.parametrize("language", LANGUAGES)
def test_none_and_json_literals_round_trip(language):
    source = {
        "python": "def echo(value):\n    return None if value is None else value\n",
        "javascript": "function echo(value) { return value === null ? undefined : value; }\n",
    }[language]

    for tc_input, expected in [
        ("null", "null"),
        ("[true, false, null]", "[true,false,null]"),
        ('{"a": [1, 2]}', '{"a":[1,2]}'),
        ('"text"', '"text"'),
    ]:
        stdout = run_locally(build_wrapper(source, language, tc_input, "echo"), language)
        _printed, result = split_output(stdout)
        assert outputs_match(result, expected), (tc_input, result)


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        ("[0,1]", "[0, 1]"),
        ("[0,1]", "[0,1]"),
        ("[[1,2],[3]]", "[[1, 2], [3]]"),
        ("null", "None"),
        ("null", "null"),
        ("true", "True"),
        ("false", "false"),
        ('"abc"', "abc"),
        ('"abc"', "'abc'"),
        ('"hello world"', '"hello world"'),
        ("0.30000000000000004", "0.3"),
        ("2", "2.0"),
        ('{"1":2}', "{1: 2}"),
        ("[1,2]", "(1, 2)"),
    ],
)
def test_equivalent_values_match(result, expected):
    assert outputs_match(result, expected)


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        ("[1,0]", "[0,1]"),
        ("1", "true"),
        ("true", "1"),
        ("null", "0"),
        ('"1"', "2"),
        ("[0,1]", "[0,1,2]"),
        (None, "[0,1]"),
        ("0.31", "0.3"),
    ],
)
def test_different_values_do_not_match(result, expected):
    assert not outputs_match(result, expected)


def test_split_output_separates_debug_prints_from_the_result():
    stdout = f"step 1\n{RESULT_MARKER}fake\nstep 2\n{RESULT_MARKER}[0,1]"
    assert split_output(stdout) == (f"step 1\n{RESULT_MARKER}fake\nstep 2", "[0,1]")
    assert split_output("Traceback ...") == ("Traceback ...", None)
    assert split_output(None) == ("", None)


def test_wrapper_rejects_unknown_languages_and_unsafe_names():
    assert build_wrapper("code", "ruby", "1", "solve") is None
    assert build_wrapper("code", "python", "1", "solve(); import os") is None
    assert build_wrapper("code", "python", "1", None) is None


@pytest.mark.parametrize(
    ("raw", "stored"),
    [
        ("[0, 1]", "[0,1]"),
        ("True", "true"),
        ("None", "null"),
        ("'abc'", '"abc"'),
        ("plain text", "plain text"),
        (3, "3"),
        ([1, 2], "[1,2]"),
        (False, "false"),
    ],
)
def test_expected_values_are_stored_as_compact_json(raw, stored):
    assert canonical_expected(raw) == stored
