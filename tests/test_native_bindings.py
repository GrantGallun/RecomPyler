"""Only unobservable argument evaluation can vanish from a closed call."""
import ast
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from recompyler._native_bindings import normalize


PLAN = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["_plan_tree"]
HELPER = "def adjust(x, tag): return x + 4\n"
CLI = """\
import sys
def distance(lo, marker, /, hi, extra=None):
    return hi - lo
print(distance(int(sys.argv[1]), object(), hi=int(sys.argv[2])))
"""


@pytest.mark.parametrize("source", [
    HELPER + "print(adjust(3, object()))",
    HELPER + "print(adjust(3, tag='arbitrary'))",
    HELPER + "print(adjust(tag=False, x=9))",
    HELPER + "print(adjust(3, -2.5) + adjust(5, None))",
    "def no_input(context=object()): return 8\nprint(no_input())",
    "def calculate(x, trace=None): return x * x\nprint(calculate(8))",
    "def add(x, unused, /, y, metadata=object()): return x + y\nprint(add(3, None, y=5))",
    "def power(x, unused): return x*x\n"
    "def pair(x): return power(x, object()) + power(x+1, 'left')\nprint(pair(3))",
    "def score(values, tag):\n    s = 0\n    for v in values: s += v\n    return s\n"
    "print(score(list(range(7)), object()))",
    "def offset(discard, n, marker): return n - 2\nprint(offset(1, 4, b'ignored'))",
    "def f(x, *args):return x\nprint(f(2,object()))",
    "def f(x, tag, **options):return x\nprint(f(2,object()))",
    "def f(x, *, tag):return x\nprint(f(2,tag=object()))",
    "def f(x, *, y, z=2): return x*y + z\nprint(f(2,z=3,y=4) + f(5,y=6))",
    "def f(x=4, /, **unused): return x*2\nprint(f(x=5))",
    "def f(a, /, b=2, *extra, c=3, **options): return a*b-c\n"
    "print(f(13, 5, object(), c=4, opt='skip') + f(3))",
    "def f(*, a, b): return a-b\nprint(f(b=7, a=11))",
    "def f(x, *, factor=-3):return x*factor\ndef g(x):return f(x)+f(x,factor=8)\nprint(g(5))",
    "def f(*extra, **options): return 17\nprint(f(1, None, tag=object()))",
])
def test_rewrite_is_closed_and_preserves_results(source, capsys):
    tree = ast.parse(source)
    before = ast.dump(tree, include_attributes=True)
    transformed = normalize(tree)
    assert transformed is not None
    assert ast.dump(tree, include_attributes=True) == before
    assert not any(isinstance(n, ast.Name) and n.id == "object" for n in ast.walk(transformed))
    assert PLAN(transformed)
    assert not capsys.readouterr().out
    exec(compile(tree, "<original>", "exec"), {})
    expected = capsys.readouterr()
    exec(compile(transformed, "<native>", "exec"), {})
    assert capsys.readouterr() == expected


@pytest.mark.parametrize("source", [
    HELPER + "print(adjust(2))",
    HELPER + "print(adjust(2, object(), 3))",
    HELPER + "print(adjust(2, object(), x=3))",
    HELPER + "print(adjust(2, unknown=4))",
    HELPER + "print(adjust(*[2, 3]))",
    HELPER + "print(adjust(2, **{'tag': 3}))",
    HELPER + "print(adjust(2, 1 // 0))",
    HELPER + "print(adjust(2, missing))",
    HELPER + "print(adjust(2, int('invalid')))",
    HELPER + "print(adjust(2, object(1)))",
    HELPER + "print(adjust(2, print('observable'))) ",
    HELPER + "print(adjust(2, object()) + adjust(3, print('second')))",
    HELPER + "print(adjust(2, object()) + adjust(3))",
    HELPER + "alias = adjust\nprint(alias(2, object()))",
    HELPER + "adjust = 7\nprint(adjust(2, object()))",
    HELPER + "object = int\nprint(adjust(2, object()))",
    HELPER + "def object(): return 1\nprint(adjust(2, object()))",
    HELPER + "def outer(object): return adjust(2, object())\nprint(outer(3))",
    HELPER + "def outer(adjust): return adjust(2, object())\nprint(outer(3))",
    HELPER + "def outer():\n    object = int\n    return adjust(2, object())\nprint(outer())",
    HELPER + "def outer():\n    adjust = object\n    return adjust(2, object())\nprint(outer())",
    HELPER + "for object in range(4): pass\nprint(adjust(2, object()))",
    HELPER + "import sys as object\nprint(adjust(2, object()))",
    HELPER + "from factory import object\nprint(adjust(2, object()))",
    HELPER + "print(adjust.__code__.co_argcount, adjust(2, object()))",
    HELPER + "print(vars(adjust), adjust(2, object()))",
    HELPER + "print(globals(), adjust(2, object()))",
    HELPER + "print(adjust(2, object()), id(object()))",
    "def f(x, /):return 4\nprint(f(x=0))",
    "def f(x, y):return x+y\nprint(f(1,object()))",
    "def f(x, tag): return locals()['tag']\nprint(f(2,object()))",
    "def f(x, tag):\n    tag = x\n    return tag\nprint(f(2, object()))",
    "def f(x, tag):\n    global counter\n    counter = x\n    return x\nprint(f(2,object()))",
    "def f(x, tag=print('default')):return x\nprint(f(2))",
    "def f(x, tag=missing):return x\nprint(f(2, None))",
    "def f(x, tag: object):return x\nprint(f(2, object()))",
    "def f(x, *args):return x + len(args)\nprint(f(2,object()))",
    "def f(x, **options):return x + len(options)\nprint(f(2,tag=object()))",
    "def f(x, *args):return x\nprint(f(2,1//0))",
    "def f(x, **kwargs):return x\nprint(f(2, extra=missing))",
    "def f(x, **kwargs):return x\nprint(f(2,x=3))",
    "def f(x, /, **kwargs):return x\nprint(f(x=2))",
    "def f(x, *, tag):return x\nprint(f(2))",
    "def f(x, *, tag):return x\nprint(f(2,object()))",
    "def f(x, *, tag):return x\nprint(f(2,tag=object(),tag=3))",
    "def f(x, *, tag=None):return x\nprint(f(2,extra=3))",
    "def f(x, *, tag=print(9)):return x\nprint(f(2))",
    "def f(x, *, tag=[]):return x\nprint(f(2))",
    "def f(x, *, tag=object()):return tag\nprint(f(2))",
    "def f(*, a, b):return a*b\nprint(f(a=1//0,b=[][0]) + f(b=1//0,a=[][0]))",
    "def f(x, *args, **kwargs):return x\nprint(f(*(3,)))",
    "def f(x, *args, **kwargs):return x\nprint(f(3,**{}))",
    "def f(x, *, object):return x\nprint(f(2,object=1))",
    "@print\ndef f(x, tag):return x\nprint(f(2, object()))",
    "def f(x, tag):return x\ndef f(x, tag):return 2\nprint(f(2, object()))",
    "def f(x, x):return 1\nprint(f(2, object()))",
])
def test_observable_or_ambiguous_binding_declines(source, capsys):
    assert normalize(ast.parse(source)) is None
    assert not capsys.readouterr().out


CHOICES = """\
def format_row(values, style):
    if style == 'both': return [11, 12] + values + [17]
    if style == 'turn': return values[::-1]
    if style == 'spread': return [x for a in values for x in (a, 7, a)]
    return values
"""


@pytest.mark.parametrize("style", ["both", "turn", "spread", "plain"])
def test_literal_choice_keeps_exact_list_order(style, capsys):
    source = CHOICES + f"print(format_row([i*i for i in range(5)], {style!r}))"
    tree = ast.parse(source)
    original = ast.dump(tree, include_attributes=True)
    transformed = normalize(tree)
    assert transformed and ast.dump(tree, include_attributes=True) == original
    assert not any(isinstance(n, ast.If) for n in ast.walk(transformed))
    assert PLAN(tree)
    exec(compile(tree, "<before>", "exec"), {})
    expected = capsys.readouterr()
    exec(compile(transformed, "<after>", "exec"), {})
    assert capsys.readouterr() == expected


@pytest.mark.parametrize("calls", [
    "print(format_row([1], 'both'), format_row([2], 'turn'))",
    "style = 'plain'\nprint(format_row([3], style))",
    "print(format_row([3], b'both'))",
])
def test_literal_choice_retains_unresolved_branches(calls):
    tree = normalize(ast.parse(CHOICES + calls))
    assert tree is None or any(isinstance(n, ast.If) for n in ast.walk(tree))


def test_literal_choice_never_treats_tuples_as_lists():
    source = CHOICES + "print(format_row((1, 2), 'both'))"
    tree = ast.parse(source)
    for version in tree, normalize(tree):
        with pytest.raises(TypeError):
            exec(compile(version, "<test>", "exec"), {})


def test_literal_choice_rejects_shadowed_reverse_and_indirect_use():
    for calls in ("reversed = len\nprint(format_row([3], 'turn'))",
                  "other = format_row\nprint(other([1], 'both'))"):
        assert normalize(ast.parse(CHOICES + calls)) is None


def test_retained_arguments_keep_keyword_evaluation_order():
    source = "def diff(a, b, ignored): return a-b\nprint(diff(b=1//0, ignored=object(), a=[][0]))"
    original = ast.parse(source)
    transformed = normalize(original)
    assert transformed is not None
    for tree in original, transformed:
        with pytest.raises(ZeroDivisionError):
            exec(compile(tree, "<trial>", "exec"), {})


def test_keyword_signature_keeps_source_order_for_mutating_values():
    source = """\
def combine(a=3, *, b, c=1):
    return 100*a + 10*b + c
values = [1, 2, 3, 4, 5]
answer = combine(c=values.pop(), b=values.pop(), a=values.pop()) + combine(b=values.pop())
"""
    original = ast.parse(source)
    transformed = normalize(original)
    assert transformed is not None
    for tree in original, transformed:
        namespace = {}
        exec(compile(tree, "<trial>", "exec"), namespace)
        assert namespace["answer"] == 345 + 321
        assert namespace["values"] == [1]


@pytest.mark.parametrize("source", [CLI, """\
import sys
def distance(lo, *unused, hi, shift=1, **flags):
    return hi - lo + shift
print(distance(int(sys.argv[1]), object(), hi=int(sys.argv[2]), silent=True))
"""])
def test_portable_parameter_elision_and_guard_recovery(tmp_path, source):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires the portable launcher")
    from recompyler.engine import NativeEngine

    app = tmp_path / "distance.py"
    app.write_text(source)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"), PYTHONNOUSERSITE="1")
    with NativeEngine(launcher, env=env) as engine:
        for route, args in [("child", ["3", "7"]), ("native", ["4", "1"]), ("reused", ["-7", "2"]),
                            ("child", ["bad", "2"]), ("reused", ["2", "3"])]:
            expected = subprocess.run([sys.executable, app, *args], env=env, capture_output=True, timeout=20)
            actual = engine.run(app, args, timeout=20)
            assert actual.route == route
            assert actual.returncode == expected.returncode and actual.stdout == expected.stdout
            if expected.returncode:
                assert actual.stderr.count(b"ValueError:") == 1
            else:
                assert not actual.stderr
