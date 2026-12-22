"""Semantic checks for guarded whole-program integer lowering."""
import ast
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import runpy

import pytest

from recompyler._native_reductions import normalize
from test_native_opcode_worker import worker


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]

DIGITS = """
def weight(x):
    return sum(int(k)**3 for k in str(x))
def total():
    return sum(weight(i) for i in range(130))
print(total())
"""
TABLE = """
from math import factorial
W = {str(c): factorial(c) for c in range(10)}
def weight(x):
    return sum(W[k] for k in str(x))
def total():
    stop = factorial(5)
    return sum(weight(i) for i in range(0, stop))
print(total())
"""
NESTED = """
def valid(i, j):
    return i * 3 > j + 2
def test():
    i = 7
    bias = 3
    _fold0 = 20
    x = sum(i*j + bias for i in range(i) for j in range(1, i+2)
            if i != j if valid(i, j))
    return x + i + _fold0
print(test())
"""
GCD = """
from math import gcd
def test(n=11):
    result = 0
    for j in range(-n, n):
        result += gcd(j, -6)
    return result + gcd(0, 0)
print(test())
"""
CASES = [
    NESTED, DIGITS, TABLE, GCD,
    TABLE.replace("factorial(c)", "c ** 4"),
    DIGITS.replace("**3", "**0"),
    NESTED.replace("range(i)", "range(0)"),
    """def f():
    return sum(j*(j-(2 if j%3 else 5)) for j in range(25, -1, -2))
print(f())""",
    """from math import gcd
def f():
    return sum(gcd(i, 15) for i in range(80))
print(f())""",
    *[f"""def f(n):
    a = [4, 2] + [3] * n
    return a[0]+a[1]+len(a)*10+a[-1]
print(f({count}))""" for count in (-7, 0, 3, 45)],
]


def output(tree):
    with redirect_stdout(StringIO()) as out:
        exec(compile(tree, "<case>", "exec"), {"__name__": "__main__"})
    return out.getvalue()


@pytest.mark.parametrize("source", CASES)
def test_lowering(source):
    tree = ast.parse(source)
    original = ast.dump(tree, include_attributes=True)
    candidate = normalize(tree)
    assert candidate is not None
    assert ast.dump(tree, include_attributes=True) == original
    assert output(candidate) == output(tree)
    assert plan(source)


@pytest.mark.parametrize("source", CASES)
def test_portable(worker, tmp_path, source):
    engine, _ = worker
    script = tmp_path / "whole.py"
    script.write_text(source)
    expected = output(ast.parse(source))
    for _ in range(3):
        result = engine.run(script, [], timeout=30)
        assert not result.returncode and not result.stderr
        assert result.stdout.decode().replace("\r\n", "\n") == expected
    assert result.route == "reused"


@pytest.mark.parametrize("source", [
    DIGITS.replace("range(130)", "range(-7, 10)"),
    DIGITS.replace("range(130)", "range(10, -10, -1)"),
    DIGITS.replace("weight(i)", "weight(i-30)"),
    DIGITS.replace("print(total())", "print(weight(-5))"),
    DIGITS.replace("weight(i)", "weight(1.5)"),
    DIGITS.replace("int(k)", "float(k)"),
    DIGITS.replace("**3", "**-1"),
    DIGITS.replace("**3", "**19"),
    DIGITS.replace("int(k)", "eval(k)"),
    TABLE.replace("range(10)", "range(9)"),
    TABLE.replace("factorial(5)", "factorial(21)"),
    TABLE.replace("factorial(5)", "factorial(-1)"),
    TABLE.replace("return sum(weight", "W['0'] = 7\n    return sum(weight"),
    TABLE.replace("return sum(W", "W = {}\n    return sum(W"),
    TABLE.replace("str(c)", "c"),
    TABLE.replace("str(c)", "str(str)").replace("for c in", "for str in"),
    NESTED.replace("range(1, i+2)", "range(1, j+2)"),
    NESTED.replace("bias = 3", "sum = max"),
    NESTED.replace("bias = 3", "range = len"),
    NESTED.replace("bias = 3", "bias = 3 / 7"),
    NESTED.replace("bias = 3", "bias = 3.0"),
    NESTED.replace("bias = 3", "bias = locals()"),
    NESTED.replace("return i * 3", "raise StopIteration\n    return i * 3"),
    NESTED.replace("return i * 3", "yield i * 3"),
    NESTED.replace("i*j + bias", "(bias := i*j)"),
    GCD.replace("import gcd", "import gcd as whatever"),
    GCD.replace("from math", "from private"),
    GCD.replace("gcd(0, 0)", "gcd(0, 1, 2)"),
    GCD.replace("gcd(0, 0)", "gcd(1.25, 3)"),
    GCD.replace("gcd(0, 0)", "gcd"),
    GCD.replace("result = 0", "gcd = 1"),
    GCD.replace("def test(n=11)", "def test(gcd=11)"),
])
def test_decline_unproven_bindings_and_domains(source):
    assert normalize(ast.parse(source)) is None


@pytest.mark.parametrize("source", [
    GCD.replace("gcd(0, 0)", "gcd(-9223372036854775808, 2)"),
    NESTED.replace("i*j + bias", "i*j + 9223372036854775807"),
])
def test_checked_retry(worker, tmp_path, source):
    script = tmp_path / "wide.py"
    script.write_text(source)
    engine, _ = worker
    for _ in range(3):
        result = engine.run(script, [], timeout=30)
        assert not result.returncode and not result.stderr
        assert result.stdout.decode().strip() == output(ast.parse(source)).strip()
        assert result.route == "child"
