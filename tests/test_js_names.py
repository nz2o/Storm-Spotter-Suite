"""A function and a variable with the same name in the same scope of a script: the variable
wins, and calling the function fails ("x is not a function"). live-map.js had one
(2026-12-12): the River gauges and Surface observations layers stopped drawing because a
helper named `again` was overwritten by the refresh's `var again = false`, and the loader's
catch hid the error.

Checked per file at the same indentation, which in these scripts is the same scope."""

import re
from pathlib import Path

JS = Path(__file__).resolve().parents[1] / "src" / "static" / "js"
FUNC = re.compile(r"^([ \t]*)function\s+([A-Za-z_$][\w$]*)\s*\(", re.M)
VAR = re.compile(r"^([ \t]*)(?:var|let|const)\s+([A-Za-z_$][\w$]*)\b", re.M)


def clashes(text):
    funcs = {(m.group(1), m.group(2)) for m in FUNC.finditer(text)}
    variables = {(m.group(1), m.group(2)) for m in VAR.finditer(text)}
    return sorted(name for indent, name in funcs & variables)


def test_no_function_is_overwritten_by_a_variable_of_the_same_name():
    found = {
        path.name: clashes(path.read_text(encoding="utf-8"))
        for path in sorted(JS.glob("*.js"))
        if ".min." not in path.name
    }
    assert {name: c for name, c in found.items() if c} == {}


def test_the_check_catches_the_bug_it_is_for():
    bug = "  function again(a) {}\n  var again = false;\n"
    assert clashes(bug) == ["again"]
    assert clashes("  function row() {}\n      var row = 1;\n") == []  # an inner scope
