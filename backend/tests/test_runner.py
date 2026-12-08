import shutil

import pytest

from app.services.code_runner import Workspace, execute, run_code
from app.services.test_runner import parse_example, run_examples, values_match

TWO_SUM = [
    {"input": "nums = [2,7,11,15], target = 9", "output": "[0,1]"},
    {"input": "nums = [3,2,4], target = 6", "output": "[1,2]"},
]

PY_CLASS = """
class Solution:
    def twoSum(self, nums: List[int], target: int) -> List[int]:
        seen = {}
        for i, n in enumerate(nums):
            if target - n in seen:
                return [seen[target - n], i]
            seen[n] = i
"""

needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node not installed")


def test_parse_example_handles_commas_inside_values():
    parsed = parse_example('s = "a,b", grid = [[1,2],[3,4]], flag = True', "'ok'")
    assert parsed["names"] == ["s", "grid", "flag"]
    assert parsed["args"] == ["a,b", [[1, 2], [3, 4]], True]
    assert parsed["expected"] == "ok"
    assert parse_example('["LRUCache","put"]', "[null]") is None


def test_values_match():
    assert values_match([1, 0], [0, 1], any_order=True)
    assert not values_match([1, 0], [0, 1])
    assert values_match(2.000001, 2.0)
    assert not values_match(1, True)


def test_python_solution_class_passes():
    result = run_examples(PY_CLASS, "python", TWO_SUM)
    assert (result["passed"], result["total"]) == (2, 2), result


def test_python_wrong_answer_and_prints_are_reported():
    code = "def two_sum(nums, target):\n    print('debug')\n    return [0, 1]\n"
    result = run_examples(code, "python", TWO_SUM)
    assert (result["passed"], result["total"]) == (1, 2)
    assert result["cases"][1]["status"] == "failed"
    assert result["cases"][1]["actual"] == "[0,1]"
    assert result["cases"][1]["stdout"] == "debug\n"


def test_python_exception_and_syntax_error():
    boom = run_examples("def two_sum(nums, target):\n    return nums[99]\n", "python", TWO_SUM)
    assert boom["cases"][0]["status"] == "error" and "IndexError" in boom["cases"][0]["error"]
    broken = run_examples("def two_sum(:\n", "python", TWO_SUM)
    assert broken["passed"] == 0 and "SyntaxError" in broken["error"]


def test_in_place_problem_compares_mutated_argument():
    code = "def rev(s):\n    s.reverse()\n"
    result = run_examples(code, "python", [{"input": 's = ["a","b"]', "output": '["b","a"]'}])
    assert result["passed"] == 1


@needs_node
@pytest.mark.parametrize("code", [
    "var twoSum = function(nums, target) { for (let i=0;i<nums.length;i++) for (let j=i+1;j<nums.length;j++) if (nums[i]+nums[j]===target) return [i,j]; };",
    "function helper(a) { return a; }\nfunction twoSum(nums, target) { const m = {}; for (let i=0;i<nums.length;i++) { if (target-nums[i] in m) return [m[target-nums[i]], i]; m[nums[i]] = i; } }",
])
def test_javascript_styles(code):
    result = run_examples(code, "javascript", TWO_SUM)
    assert (result["passed"], result["total"]) == (2, 2), result


def test_unsupported_cases_explain_themselves():
    assert "Python and JavaScript" in run_examples("x", "java", TWO_SUM)["error"]
    assert "tree" in run_examples("def f(self, root: Optional[TreeNode]): pass", "python", TWO_SUM)["error"]


def test_run_code_and_output_cap():
    assert run_code("print(input())", "python", "hi\n").stdout == "hi"
    assert "truncated" in run_code("print('x' * 200000)", "python").stdout


def test_timeout_kills_process():
    with Workspace() as ws:
        result = execute("python", ["-c", "while True: pass"], ws, timeout=1)
    assert result.timed_out and result.exit_code == 124


def test_runaway_output_is_stopped():
    result = run_code("while True: print('x' * 10000)", "python")
    assert "too much output" in result.stderr and result.exit_code == 137


def test_leetcode_snippets_become_runnable_starter_code():
    from app.services.problem_fetcher import _starter_code

    snippet = "\r\n".join(["class Solution:", "    def f(self, a: List[int]) -> Optional[int]:", "        pass"])
    starters = _starter_code([
        {"langSlug": "python3", "code": snippet},
        {"langSlug": "cpp", "code": "class Solution {};"},
        {"langSlug": "ruby", "code": "def f; end"},
    ])
    assert sorted(starters) == ["cpp", "python"]
    assert starters["python"].splitlines()[:3] == ["from typing import List, Optional", "", "class Solution:"]
    assert run_code(starters["python"], "python").exit_code == 0
    assert _starter_code(None) == {}
