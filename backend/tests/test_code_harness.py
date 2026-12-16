"""Candidate code harness: correct solutions must pass in every language (issue #57)."""

import shutil
import subprocess
import sys

import pytest

import interviewee_answers
import questions_bank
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
    """Stand-in for the code runner: run the wrapped source, answer like Piston's run."""
    completed = subprocess.run(
        [*_INTERPRETERS[language], source],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    return {
        "stdout": completed.stdout,
        "stderr": completed.stderr,
        "code": completed.returncode,
        "signal": None,
        "status": None if completed.returncode == 0 else "RE",
    }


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
    "is_palindrome": {
        "python": (
            "def is_palindrome(s):\n"
            "    kept = [ch.lower() for ch in s if ch.isalnum()]\n"
            "    return kept == kept[::-1]\n"
        ),
        "javascript": (
            "function isPalindrome(s) {\n"
            "  const kept = s.toLowerCase().replace(/[^a-z0-9]/g, '');\n"
            "  return kept === [...kept].reverse().join('');\n"
            "}\n"
        ),
    },
    "max_profit": {
        "python": (
            "def max_profit(prices):\n"
            "    best, low = 0, float('inf')\n"
            "    for price in prices:\n"
            "        low = min(low, price)\n"
            "        best = max(best, price - low)\n"
            "    return best\n"
        ),
        "javascript": (
            "function maxProfit(prices) {\n"
            "  let best = 0, low = Infinity;\n"
            "  for (const price of prices) {\n"
            "    low = Math.min(low, price);\n"
            "    best = Math.max(best, price - low);\n"
            "  }\n"
            "  return best;\n"
            "}\n"
        ),
    },
    "length_of_longest_substring": {
        "python": (
            "def length_of_longest_substring(s):\n"
            "    last, start, best = {}, 0, 0\n"
            "    for i, ch in enumerate(s):\n"
            "        if last.get(ch, -1) >= start:\n"
            "            start = last[ch] + 1\n"
            "        last[ch] = i\n"
            "        best = max(best, i - start + 1)\n"
            "    return best\n"
        ),
        "javascript": (
            "function lengthOfLongestSubstring(s) {\n"
            "  const last = new Map(); let start = 0, best = 0;\n"
            "  for (let i = 0; i < s.length; i++) {\n"
            "    if (last.has(s[i]) && last.get(s[i]) >= start) start = last.get(s[i]) + 1;\n"
            "    last.set(s[i], i);\n"
            "    best = Math.max(best, i - start + 1);\n"
            "  }\n"
            "  return best;\n"
            "}\n"
        ),
    },
    "merge_intervals": {
        "python": (
            "def merge_intervals(intervals):\n"
            "    merged = []\n"
            "    for start, end in sorted(intervals):\n"
            "        if merged and start <= merged[-1][1]:\n"
            "            merged[-1][1] = max(merged[-1][1], end)\n"
            "        else:\n"
            "            merged.append([start, end])\n"
            "    return merged\n"
        ),
        "javascript": (
            "function mergeIntervals(intervals) {\n"
            "  const merged = [];\n"
            "  for (const [start, end] of [...intervals].sort((a, b) => a[0] - b[0])) {\n"
            "    const last = merged[merged.length - 1];\n"
            "    if (last && start <= last[1]) last[1] = Math.max(last[1], end);\n"
            "    else merged.push([start, end]);\n"
            "  }\n"
            "  return merged;\n"
            "}\n"
        ),
    },
    "trap": {
        "python": (
            "def trap(height):\n"
            "    left, right, left_max, right_max, water = 0, len(height) - 1, 0, 0, 0\n"
            "    while left < right:\n"
            "        if height[left] < height[right]:\n"
            "            left_max = max(left_max, height[left])\n"
            "            water += left_max - height[left]\n"
            "            left += 1\n"
            "        else:\n"
            "            right_max = max(right_max, height[right])\n"
            "            water += right_max - height[right]\n"
            "            right -= 1\n"
            "    return water\n"
        ),
        "javascript": (
            "function trap(height) {\n"
            "  let left = 0, right = height.length - 1, leftMax = 0, rightMax = 0, water = 0;\n"
            "  while (left < right) {\n"
            "    if (height[left] < height[right]) {\n"
            "      leftMax = Math.max(leftMax, height[left]);\n"
            "      water += leftMax - height[left++];\n"
            "    } else {\n"
            "      rightMax = Math.max(rightMax, height[right]);\n"
            "      water += rightMax - height[right--];\n"
            "    }\n"
            "  }\n"
            "  return water;\n"
            "}\n"
        ),
    },
}


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize(
    "problem", questions_bank.CODING_PROBLEMS, ids=lambda problem: problem["title"]
)
def test_correct_solutions_pass_every_fallback_problem(monkeypatch, problem, language):
    starter = questions_bank.normalize_starter_code(problem["starter_code"])
    python_name = questions_bank.get_starter_function_name(starter["python"], "python")
    monkeypatch.setattr(interviewee_answers, "_call_runner", run_locally)

    passed, total, cases = interviewee_answers._evaluate_server_side(
        SOLUTIONS[python_name][language], language, problem["test_cases"], starter
    )
    assert [case["passed"] for case in cases] == [True] * total

    assert total == len(problem["test_cases"][:10])
    assert passed == total


@pytest.mark.parametrize("language", LANGUAGES)
def test_wrong_and_crashing_solutions_fail(monkeypatch, language):
    problem = next(p for p in questions_bank.CODING_PROBLEMS if p["title"] == "Two Sum")
    starter = questions_bank.normalize_starter_code(problem["starter_code"])
    monkeypatch.setattr(interviewee_answers, "_call_runner", run_locally)
    wrong = {
        "python": "def two_sum(nums, target):\n    return [1, 0]\n",
        "javascript": "function twoSum(nums, target) { return [1, 0]; }\n",
    }
    crash = {
        "python": "def two_sum(nums, target):\n    raise ValueError('boom')\n",
        "javascript": "function twoSum(nums, target) { throw new Error('boom'); }\n",
    }

    for source in (wrong[language], crash[language]):
        passed, total, _cases = interviewee_answers._evaluate_server_side(
            source, language, problem["test_cases"], starter
        )
        assert (passed, total) == (0, len(problem["test_cases"]))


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
        run = run_locally(build_wrapper(source, language, tc_input, "echo"), language)
        _printed, result = split_output(run["stdout"])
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
