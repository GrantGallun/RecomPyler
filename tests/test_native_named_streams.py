"""Whole-program admission for immediately consumed, private generators."""
import ast
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
plan = runpy.run_path(str(ROOT / "tools/_native_run.py"))["plan"]

SEQ = """def seq(n):
    for i in range(n):
        yield (i * 17 + 3) % 997
"""


def program(expr, definition=SEQ):
    return definition + f"def compute(n):\n    return {expr}\nprint(compute(100003))\n"


@pytest.mark.parametrize("consumer", ["sum({})", "len(set({}))", "sum(list({}))", "sum(tuple({}))"])
def test_private_generator_admitted_like_inline_form(consumer):
    assert plan(program(consumer.format("seq(n)")))


def test_filter_and_capture_use_producer_scope():
    from recompyler._native_named_streams import normalize
    source = """def seq(n, scale):
    for i in range(n, -7, -2):
        if i % 3:
            yield i * scale
def compute(i):
    return sum(seq(7, scale=i)) + i
print(compute(5))
"""
    tree = ast.parse(source)
    before = ast.dump(tree, include_attributes=True)
    candidate = normalize(tree)
    assert candidate and ast.dump(tree, include_attributes=True) == before
    namespace = {}
    exec(compile(candidate, "<candidate>", "exec"), namespace)
    assert namespace["compute"](5) == 40


@pytest.mark.parametrize("expr", ["sum(seq())", "sum(seq(2, 3))", "sum(seq(m=n))", "sum(seq(*[n]))",
                                  "sum(seq(missing))", "sum(seq(side_effect()))", "next(seq(n))",
                                  "seq(n)", "sum(seq(n)) + int(seq is seq)"])
def test_escaping_or_unbound_calls_decline(expr):
    assert plan(program(expr)) is None


@pytest.mark.parametrize("prefix", [
    "range = list\n", "sum = tuple\n", "seq = list\n", "def other(seq): return sum(seq(4))\n",
    "def other(range): return sum(seq(4))\n", "def other(): return seq\n",
    "def other():\n    global seq\n    seq = list\n",
])
def test_shadowed_bindings_never_rewritten(prefix):
    from recompyler._native_named_streams import normalize
    assert normalize(ast.parse(program("sum(seq(n))", SEQ + prefix))) is None



def test_single_use_local_goes_native():
    assert plan(SEQ + """def compute(n):
    values = seq(n)
    return len(set(values))
print(compute(25))
""")


@pytest.mark.parametrize("body", [
    "values = seq(n)\n    return sum(values) + sum(values)",
    "values = seq(n)\n    n = 1\n    return sum(values)",
    "values = seq(n)\n    alias = values\n    return sum(alias)",
    "values = seq(n)\n    return next(values)",
    "values = seq(n)\n    return sum(sum(values) for _ in range(2))",
    "values = seq(n)\n    return tuple(values) is values",
    "values = seq(n)\n    return sum(i for i in values)",
])
def test_observable_or_late_iterator_binding_declines(body):
    from recompyler._native_named_streams import normalize
    source = SEQ + f"def compute(n):\n    {body}\nprint(compute(10))\n"
    assert normalize(ast.parse(source)) is None



@pytest.mark.parametrize("body", [
    "yield from (i * 7 for i in range(n) if i % 2)",
    "return (i * 7 for i in range(n) if i % 2)",
    "yield from range(1, n, 2)",
])
def test_immediate_delegation_and_return(body):
    assert plan(program("sum(seq(n))", f"def seq(n):\n    {body}\n"))


def test_forwarded_generator_with_renamed_parameter():
    assert plan(program("sum(relay(n))", SEQ + "def relay(stop):\n    yield from seq(stop)\n"))


@pytest.mark.parametrize("body", [
    "yield from seq(n)", "yield from other(n)", "yield from (f(i) for i in range(n))",
    "yield from (j for i in range(n) for j in range(i))", "yield from (n for n in range(n))",
    "return (i for i in other(n))", "return (i for i in range(n) if side_effect(i))",
    "yield from range(n)\n    yield 1", "return range(n)",
])
def test_incompatible_stream_shapes_decline(body):
    from recompyler._native_named_streams import normalize
    assert normalize(ast.parse(program("sum(seq(n))", f"def seq(n):\n    {body}\n"))) is None



def test_delegated_producer_escape_does_not_get_erased():
    from recompyler._native_named_streams import normalize
    source = program("sum(relay(n)) + next(relay(n))", SEQ + "def relay(n): yield from seq(n)\n")
    assert normalize(ast.parse(source)) is None



@pytest.mark.parametrize("setup, source", [("", "seq(n)"), ("    values = seq(n)\n", "values")])
def test_direct_iteration_can_break_before_a_late_exception(setup, source):
    code = f"""def seq(n):
    for i in range(n):
        yield 10 // (4 - i)
def compute(n):
    total = 0
{setup}    for x in {source}:
        total += x
        if x > 4:
            break
    return total
print(compute(8))
"""
    assert plan(code)


@pytest.mark.parametrize("before, loop", [
    ("    values = seq(n)\n", "    for x in values:\n        n += x"),
    ("    values = seq(n)\n", "    for x in values:\n        return next(values)"),
    ("    values = seq(n)\n", "    for x in values:\n        values = x"),
    ("", "    for x in seq(n):\n        n = x"),
])
def test_loop_cannot_change_a_captured_binding(before, loop):
    from recompyler._native_named_streams import normalize
    src = SEQ + f"def compute(n):\n{before}{loop}\n    return n\nprint(compute(8))\n"
    assert normalize(ast.parse(src)) is None



def test_returned_expression_must_create_its_range_before_a_short_circuit():
    from recompyler._native_named_streams import normalize
    code = """def seq(n):
    return (i for i in range(10 // n))
def compute(n):
    values = seq(n)
    return 1 or sum(values)
print(compute(0))
"""
    assert normalize(ast.parse(code)) is None



@pytest.mark.parametrize("driver", [
    'if __name__ == "__main__":\n    print(compute(25))',
    "size = 25\nprint(compute(size))",
    "size = 25\nprint(sum(seq(size)))",
])
def test_closed_driver_variants(driver):
    assert plan(SEQ + "def compute(n): return sum(seq(n))\n" + driver)


@pytest.mark.parametrize("factory", ["list", "tuple"])
def test_sequence_parameter(factory):
    source = SEQ.replace("range(n)", "n")
    assert plan(source + "def compute(n): return sum(seq(n))\n" +
                f"print(compute({factory}(range(15))))")


@pytest.mark.parametrize("driver", [
    "seq = list\nprint(compute(2))",
    "print(compute(2))\nseq = 1",
    "def compute(n): return 2\nprint(compute(2))",
    "if __name__ == '__main__':\n    sum = list\n    print(compute(2))",
])
def test_driver_bindings_remain_observable(driver):
    from recompyler._native_named_streams import normalize
    assert normalize(ast.parse(SEQ + "def compute(n): return sum(seq(n))\n" + driver)) is None



@pytest.mark.parametrize("expr", ["sum(seq(n))", "len(set(seq(n)))", "sum(list(seq(n)))"])
def test_worker_preserves_dynamic_inputs_and_exception_recovery(tmp_path, expr):
    source = f"""import sys
def seq(n):
    for i in range(n):
        if i % 2:
            yield 20 // (7 - i)
def compute(n):
    return {expr}
print(compute(int(sys.argv[1])))
"""
    check_stream_worker(tmp_path, source, ["child", "native", "reused", "child", "reused"])


def check_stream_worker(tmp_path, source, routes):
    from recompyler.engine import NativeEngine
    exe = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not exe:
        pytest.skip("requires portable release")
    path = tmp_path / "stream.py"
    path.write_text(source)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(RECOMPYLER_CACHE=str(tmp_path / "cache"), RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "lib"))
    with NativeEngine(exe, env=env) as engine:
        for n, route in zip((3, 5, 0, 8, 7), routes, strict=True):
            expected = subprocess.run([sys.executable, "-B", path, str(n)], capture_output=True, env=env)
            actual = engine.run(path, [str(n)], timeout=20)
            assert (actual.returncode, actual.stdout) == (expected.returncode, expected.stdout)
            assert actual.stderr.splitlines()[-1:] == expected.stderr.splitlines()[-1:]
            assert actual.route == route



@pytest.mark.parametrize("prefix, value", [("", "10"), ("n = 20\n", "n")])
def test_reducer_result_in_setup_before_output(prefix, value):
    assert plan(SEQ + prefix + f"score = sum(seq({value}))\nprint(score)\n")


def test_future_setup_cannot_bind_a_generator_argument():
    from recompyler._native_named_streams import normalize
    code = SEQ + "total = sum(seq(n))\nn = 1\nprint(total)\n"
    assert normalize(ast.parse(code)) is None


def test_module_docstring_before_stream_and_guard():
    assert plan('"""Evaluate a bounded sum."""\n' + SEQ + 'if __name__ == "__main__":\n    print(sum(seq(8)))\n')


@pytest.mark.parametrize("form", ["yield", "return", "yield from", "inline"])
@pytest.mark.parametrize("sink", ["sum({})", "sum(list({}))", "sum(tuple({}))"])
def test_numeric_helper_calls_preserve_binding_and_order(form, sink):
    from recompyler import _native_generators, _native_named_streams
    prefix = """def scale(x, /, shift):
    return x * 3 + shift
def mask(x):
    return x % 5
n = 19
"""
    expr = "scale(mask(i), shift=i-1)"
    loop = "for i in range(n) if mask(i) > 1"
    inline = f"({expr} {loop})"
    if form == "inline":
        source = prefix + "print(" + sink.format(inline) + ")\n"
    else:
        body = (f"for i in range(n):\n        if mask(i) > 1:\n            yield {expr}"
                if form == "yield" else f"{form} {inline}")
        source = prefix + f"def seq(n):\n    {body}\nprint(" + sink.format("seq(n)") + ")\n"
    tree = ast.parse(source)
    before = ast.dump(tree, include_attributes=True)
    candidate = tree if form == "inline" else _native_named_streams.normalize(tree)
    assert candidate
    if sink != "sum({})":
        # Leave these calls to the existing inline compiler. A second
        # materialization pass would replace an already supported plan.
        assert _native_generators.normalize(candidate) is None
    assert ast.dump(tree, include_attributes=True) == before
    output = []
    exec(compile(candidate, "<candidate>", "exec"), {"print": output.append})
    assert output == [sum((i % 5) * 3 + i - 1 for i in range(19) if i % 5 > 1)]
    assert plan(source)


@pytest.mark.parametrize("helper, expr", [
    ("def f(x): return next(x)", "f(i)"),
    ("def f(x): raise StopIteration", "f(i)"),
    ("def f(x): yield x", "f(i)"),
    ("def f(x): return f(x)", "f(i)"),
    ("def f(x): return x + external", "f(i)"),
    ("def f(x=1): return x", "f()"),
    ("@wrap\ndef f(x): return x", "f(i)"),
    ("def f(x): return x\nf = callback", "f(i)"),
    ("def f(x): return x\ndef f(x): return 5", "f(i)"),
    ("def f(x): return x\ndef other(f): return f", "f(i)"),
    ("def f(x): return x", "f(i) + f"),
    ("def f(x): return x", "f(i, i)"),
    ("def f(x): return x", "f(*[i])"),
    ("def f(x): return x", "f(next(it))"),
    ("def f(x): return x", "f(i, **kw)"),
    ("def f(x, /): return x", "f(x=i)"),
    ("def f(x, y): return x", "f(y=i, x=i)"),
])
def test_unproven_calls_decline_both_stream_transforms(helper, expr):
    from recompyler import _native_generators, _native_named_streams
    source = helper + f"\ndef seq(n):\n    for i in range(n): yield {expr}\nprint(sum(seq(3)))\n"
    assert _native_named_streams.normalize(ast.parse(source)) is None
    direct = helper + f"\nprint(list({expr} for i in range(3)))\n"
    assert _native_generators.normalize(ast.parse(direct)) is None


@pytest.mark.parametrize("setup", [
    "n = sum(seq(5))", "n = seq", "n = missing", "n = f(4)", "n = int(sys.argv[1])",
    "n = 1\nn = 2", "f = 3", "range = tuple", "n = 3\nimport sys",
])
def test_setup_before_stream_must_be_independent(setup):
    from recompyler._native_named_streams import normalize
    source = "def f(x): return x + 7\n" + setup + "\n" + SEQ + "print(sum(seq(4)))\n"
    assert normalize(ast.parse(source)) is None


@pytest.mark.parametrize("expr", ["sum(seq(n))", "sum(tuple(seq(n)))", "any(seq(n))"])
def test_worker_private_call_preserves_lazy_failure_and_recovery(tmp_path, expr):
    source = f"""import sys
def quotient(x):
    return 20 // (7 - x)
n = int(sys.argv[1])
def seq(limit):
    for i in range(limit):
        if i % 2:
            yield quotient(i)
print({expr})
"""
    expected_routes = ["child", "native", "reused", "reused" if expr.startswith("any") else "child", "reused"]
    check_stream_worker(tmp_path, source, expected_routes)


@pytest.mark.parametrize("body", [
    "doubled = x * 2\n    del x\n    return doubled - 4",
    "a, *middle, b = (x, 9, x+1, 2)\n    return a + b + middle[1]",
    "match [x]:\n        case [y] if y >= 0: return y+1",
    "match {3: x, 4: 1}:\n        case {4: b, 3: a}: return a-b",
    "xs = tuple(range(x+3))\n    return sum(xs[1:-1])",
    "xs = [tuple(range(j, j+2)) for j in range(x)]\n    return len(xs)",
])
@pytest.mark.parametrize("binding", ["n = 12", "import sys\nn = int(sys.argv[1])"])
@pytest.mark.parametrize("early", [False, True])
def test_closed_helper_keeps_inline_recipe(binding, body, early):
    from recompyler._native_named_streams import normalize
    helper = f"def cost(x):\n    {body}\n"
    prefix = binding + "\n" + helper if early else helper + binding + "\n"
    source = prefix + "def values(m):\n    for i in range(m):\n        yield cost(i)\nprint(sum(values(n)))"
    tree = ast.parse(source)
    before = ast.dump(tree, include_attributes=True)
    result = normalize(tree)
    assert result and before == ast.dump(tree, include_attributes=True)
    assert ast.dump(result.body[0]) == ast.dump(tree.body[0])
    inline = plan(prefix + "print(sum(cost(i) for i in range(n)))")
    assert inline and plan(source) == inline


@pytest.mark.parametrize("body", [
    "y = [x]\n    return next(y)",
    "y = [x]\n    return sum(y, start=other)",
    "y = list(range(x))\n    return y.pop()",
    "y = x\n    del y[0]\n    return x",
    "y = [x]\n    y[0] = x\n    return y[0]",
    "y = x\n    del outside\n    return y",
    "y = [x]\n    return sum",
    "y = [x]\n    return callback(y)",
    "y = [x]\n    return y[external]",
    "y = [j for j in range(x)]\n    return j",
    "y = [j for j in range(j)]\n    return len(y)",
    "y = [k(x) for k in range(x)]\n    return len(y)",
    "y = [len for len in range(x)]\n    return len(y)",
    "global y\n    y = x\n    return x",
    "y = x\n    raise StopIteration(y)",
    "y = x\n    yield y",
    "y = x\n    return (yield from range(y))",
    "match x:\n        case User(value): return value",
    "match [x]:\n        case [values]: return values",
    "match [x]:\n        case [*sum]: return len(sum)",
    "match {1:x}:\n        case {**cost}: return x",
    "match [x]:\n        case [v] if opaque(v): return v",
])
def test_unproven_helper_effects_and_bindings_decline(body):
    from recompyler._native_named_streams import normalize
    source = f"def cost(x):\n    {body}\ndef values(n):\n    for i in range(n): yield cost(i)\n"
    assert normalize(ast.parse(source + "print(sum(values(7)))")) is None


@pytest.mark.parametrize("stmt", ["del n", "match [n]:\n        case [n]: pass"])
def test_checked_helper_does_not_authorize_another_scope(stmt):
    from recompyler._native_named_streams import normalize
    source = f"""def cost(x):
    match [x]:
        case [v]:
            del x
            return v
def values(n):
    for i in range(n): yield cost(i)
def consume(n):
    {stmt}
    return sum(values(n))
print(consume(6))
"""
    assert normalize(ast.parse(source)) is None


@pytest.mark.parametrize("expr", ["sum(seq(n))", "any(seq(n))"])
@pytest.mark.parametrize("body", [
    "v = 7 - x\n    del x\n    return 20 // v",
    "match [x]:\n        case [v] if v != 7: return v+1",
    "xs = list(range(7))\n    return xs[x] + 1",
])
def test_closed_helper_preserves_lazy_failure_and_recovery(tmp_path, expr, body):
    source = f"""import sys
def score(x):
    {body}
n = int(sys.argv[1])
def seq(m):
    for i in range(m):
        yield score(i)
print({expr})
"""
    late = "reused" if expr.startswith("any") else "child"
    check_stream_worker(tmp_path, source, ["child", "native", "reused", late, "reused"])
