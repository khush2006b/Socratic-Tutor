"""
services/test_runner.py
Run a student's solution against a problem's examples (Python and JavaScript).

An example input looks like  `nums = [2,7,11,15], target = 9`. We parse it into
arguments, call the student's function or `Solution` method, and compare the
return value with the expected output here, outside the student's process.

Not supported: class-design problems and ListNode / TreeNode signatures.
"""

import json
import math
import re
from typing import Any, Optional

from .code_runner import Workspace, execute

SUPPORTED_LANGUAGES = ("python", "javascript")
MAX_CASES = 8

_ASSIGNMENT = re.compile(r"^\s*([A-Za-z_]\w*)\s*=(?!=)\s*(.*)$", re.DOTALL)
_NODE_TYPES = re.compile(r":\s*(?:Optional\[)?(?:ListNode|TreeNode)|\{(?:ListNode|TreeNode)\}")


# ── Parsing examples ──────────────────────────────────────────────

def _split_top_level(text: str) -> list[str]:
    """Split on commas that are not inside brackets or quotes."""
    parts, depth, quote, current = [], 0, "", ""
    escaped = False
    for ch in text:
        if quote:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch in "[{(":
            depth += 1
        elif ch in "]})":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(current)
            current = ""
            continue
        current += ch
    parts.append(current)
    return parts


def _parse_value(text: str) -> Any:
    """Parse one literal (JSON, plus single-quoted strings). Raises ValueError."""
    text = text.strip().strip("`").strip()
    if len(text) >= 2 and text[0] == text[-1] == "'":
        return text[1:-1]
    text = {"True": "true", "False": "false", "None": "null"}.get(text, text)
    return json.loads(text)


def parse_example(input_text: str, output_text: str) -> Optional[dict]:
    """Return {names, args, expected}, or None if the example isn't machine-readable."""
    names, args = [], []
    try:
        for part in _split_top_level(input_text.strip().strip("`")):
            match = _ASSIGNMENT.match(part)
            if not match:
                return None
            names.append(match.group(1))
            args.append(_parse_value(match.group(2)))
        expected = _parse_value(output_text)
    except ValueError:
        return None
    return {"names": names, "args": args, "expected": expected}


# ── Comparing results ─────────────────────────────────────────────

def _canonical(value: Any) -> str:
    if isinstance(value, list):
        return "[" + ",".join(sorted(_canonical(v) for v in value)) + "]"
    return json.dumps(value, sort_keys=True)


def values_match(actual: Any, expected: Any, any_order: bool = False) -> bool:
    if isinstance(expected, bool) or isinstance(actual, bool):
        return type(actual) is type(expected) and actual == expected
    if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
        return math.isclose(actual, expected, rel_tol=1e-9, abs_tol=1e-5)
    if isinstance(expected, list) and isinstance(actual, list):
        if len(actual) != len(expected):
            return False
        if all(values_match(a, e) for a, e in zip(actual, expected)):
            return True
        return any_order and _canonical(actual) == _canonical(expected)
    return actual == expected


# ── Harnesses ─────────────────────────────────────────────────────
# Each harness appends one JSON line per case to a results file, so partial
# results survive a timeout and the student's own prints don't interfere.

_PY_HARNESS = r'''
import contextlib, copy, inspect, io, json, sys, traceback

with open("cases.json", encoding="utf-8") as f:
    cases = json.load(f)

# LeetCode provides these names implicitly
namespace = {"__name__": "solution"}
exec("from typing import *\nfrom collections import *\nfrom functools import *\n"
     "from itertools import *\nimport collections, heapq, math, bisect, functools, itertools\n"
     "from heapq import *\nfrom bisect import *", namespace)
provided = set(namespace)
with open("solution.py", encoding="utf-8") as f:
    exec(compile(f.read(), "solution.py", "exec"), namespace)

def find_entry(names):
    solution = namespace.get("Solution")
    if inspect.isclass(solution):
        for name, member in vars(solution).items():
            if not name.startswith("_") and inspect.isfunction(member):
                return getattr(solution(), name)
    functions = [v for k, v in namespace.items()
                 if k not in provided and inspect.isfunction(v) and not k.startswith("_")]
    for fn in functions:
        if list(inspect.signature(fn).parameters) == names:
            return fn
    return functions[0] if functions else None

with open("results.jsonl", "w", encoding="utf-8") as results:
    for case in cases:
        record, printed = {"index": case["index"]}, io.StringIO()
        try:
            with contextlib.redirect_stdout(printed):
                entry = find_entry(case["names"])
                if entry is None:
                    raise RuntimeError("No function or Solution class found in your code.")
                args = copy.deepcopy(case["args"])
                value = entry(*args)
            if value is None and case["expected"] is not None and args:
                value = args[0]  # in-place problems return nothing
            record["actual"] = json.loads(json.dumps(value))
        except BaseException:
            record["error"] = traceback.format_exc(limit=-3)[-1500:]
        record["stdout"] = printed.getvalue()[:2000]
        results.write(json.dumps(record) + "\n")
        results.flush()
'''

_JS_HARNESS = r'''
;(() => {
  const fs = require('fs');
  const cases = JSON.parse(fs.readFileSync('cases.json', 'utf8'));
  const entries = __ENTRIES__;
  const paramsOf = (fn) => {
    const match = fn.toString().match(/^[^(]*\(([^)]*)\)/);
    return match ? match[1].split(',').map((p) => p.split('=')[0].trim()).filter(Boolean) : [];
  };
  const findEntry = (names) => {
    if (entries.solutionClass) {
      const proto = entries.solutionClass.prototype;
      const method = Object.getOwnPropertyNames(proto)
        .find((n) => n !== 'constructor' && typeof proto[n] === 'function');
      if (method) return proto[method].bind(new entries.solutionClass());
    }
    const fns = entries.functions.filter((f) => typeof f === 'function');
    return fns.find((f) => paramsOf(f).join() === names.join()) || fns[0];
  };
  const realLog = console.log;
  for (const testCase of cases) {
    const record = { index: testCase.index };
    let printed = '';
    console.log = (...a) => {
      if (printed.length < 2000) printed += a.map((v) => (typeof v === 'string' ? v : JSON.stringify(v))).join(' ') + '\n';
    };
    try {
      const fn = findEntry(testCase.names);
      if (!fn) throw new Error('No function or Solution class found in your code.');
      const args = structuredClone(testCase.args);
      let value = fn(...args);
      if (value === undefined && testCase.expected !== null && args.length) value = args[0];
      record.actual = value === undefined ? null : JSON.parse(JSON.stringify(value));
    } catch (err) {
      record.error = String((err && err.stack) || err).slice(0, 1500);
    }
    console.log = realLog;
    record.stdout = printed.slice(0, 2000);
    fs.appendFileSync('results.jsonl', JSON.stringify(record) + '\n');
  }
})();
'''

_JS_FUNCTION_NAMES = re.compile(
    r"^(?:async\s+)?function\s+([A-Za-z_$][\w$]*)"
    r"|^(?:var|let|const)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:function\b|\(|[A-Za-z_$][\w$]*\s*=>)",
    re.MULTILINE,
)


def _js_program(code: str) -> str:
    names = [a or b for a, b in _JS_FUNCTION_NAMES.findall(code)]
    solution = "typeof Solution === 'function' ? Solution : null"
    entries = f"{{ solutionClass: {solution}, functions: [{', '.join(names)}] }}"
    return code + "\n" + _JS_HARNESS.replace("__ENTRIES__", entries)


# ── Public API ────────────────────────────────────────────────────

def run_examples(code: str, language: str, examples: list[dict], statement: str = "") -> dict:
    """
    Returns {passed, total, cases: [...], error}. `total` counts runnable cases;
    unreadable examples are listed with status "skipped".
    """
    if language not in SUPPORTED_LANGUAGES:
        return _unsupported("Example tests support Python and JavaScript. Use Run for this language.")
    if _NODE_TYPES.search(code):
        return _unsupported("Linked list and tree inputs aren't supported yet. Use Run with your own driver code.")

    parsed, cases = [], []
    for index, example in enumerate(examples[:MAX_CASES]):
        case = {"index": index, "input": example.get("input", ""), "expected": example.get("output", "")}
        data = parse_example(case["input"], case["expected"])
        case["status"] = "pending" if data else "skipped"
        if data:
            parsed.append({"index": index, **data})
        cases.append(case)

    if not parsed:
        return _unsupported("These examples aren't machine-readable, so they can't be tested automatically.")

    any_order = "any order" in statement.lower()
    with Workspace() as ws:
        ws.write("cases.json", json.dumps(parsed))
        if language == "python":
            ws.write("solution.py", code)
            ws.write("harness.py", _PY_HARNESS)
            run = execute("python", ["harness.py"], ws)
        else:
            ws.write("harness.js", _js_program(code))
            run = execute("node", ["harness.js"], ws)

        records = {}
        for line in ws.read("results.jsonl").splitlines():
            try:
                record = json.loads(line)
                records[record["index"]] = record
            except (ValueError, KeyError, TypeError):
                continue

    expected = {c["index"]: c["expected"] for c in parsed}
    passed = 0
    for case in cases:
        if case["status"] == "skipped":
            continue
        record = records.get(case["index"])
        if record is None:
            case["status"] = "timeout" if run.timed_out else "error"
        elif "error" in record:
            case.update(status="error", error=record["error"])
        else:
            ok = values_match(record.get("actual"), expected[case["index"]], any_order)
            case.update(
                status="passed" if ok else "failed",
                actual=json.dumps(record.get("actual"), separators=(",", ":"))[:2000],
            )
            passed += ok
        if record:
            case["stdout"] = record.get("stdout", "")

    # A syntax error or crash at load time produces no records at all
    error = "" if records else run.stderr[-3000:]
    return {"passed": passed, "total": len(parsed), "cases": cases, "error": error}


def _unsupported(message: str) -> dict:
    return {"passed": 0, "total": 0, "cases": [], "error": message}
