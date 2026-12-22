"""Range binding, exact integer operations and rounded decimal folds."""
import ast
import subprocess
import sys

import pytest
from test_native_decimal import api, launch, recipe

from recompyler import _stencil_ops as st
from recompyler._native_decimal import lower
from recompyler.engine import NativeEngine


HEADER = """from decimal import Decimal as D, getcontext as ctx
ctx().prec = 5
"""
DIRECT = 'print(sum(D(i)/3 for i in range(2500)))'
MAPPED = """def term(x, scale):
    a = D(x*x + 3)
    return (a / scale) - x
print(sum(term(i-1, 17) for i in range(103, -40, -3)))
"""
LOOP = """def series():
    a, b = D(1), D(-9)
    for j in range(-18, 61, 2):
        a, b = b + j, a / 3
    return a - b
print(series())
"""


@pytest.mark.parametrize('body', [
    DIRECT, MAPPED, LOOP,
    'print(sum(D(i + 7) for i in range(-9, 5)))',
    'print(sum(D(1) / (i + 1) for i in range(89)))',
    'print(sum(((i % 13) - D(7)) * (i // 3) for i in range(-31, 45, 2)))',
    'print(sum(D(i) * D(i) for i in range(10003)))',
    'print(sum(i / D(7) for i in range(5, -25, -1)))',
    'print(sum(D(i) for i in range(9223372036854775804,9223372036854775807,2)))',
    'print(sum(D(i) for i in range(-9223372036854775806,-9223372036854775808,-3)))',
    'print(sum(D(17) / 3 for t in range(99,-45,-2)))',
    'print(sum(D(i) / 7 for i in range(5)))\nprint(sum(D(i) for i in range(3)))',
    'def f(k): return D(k) / 9\nprint(f(3))\nprint(sum(f(i) for i in range(10)))',
    'def f():\n    x=D(0)\n    for i in range(100): x += i\n    return x\nprint(f())',
])
def test_exact_range_folds(launch, body):
    source = HEADER + body
    assert recipe(source)
    run, _, _, _ = launch
    expected = run(source, stock=True)
    assert not expected.returncode
    for bare, route in ((False, b'native-cold'), (True, b'native-run')):
        result = run(source, isolated=bare)
        assert not result.returncode and result.stdout == expected.stdout, result
        assert b'mode=' + route in result.stderr


@pytest.mark.parametrize('body', [
    'print(sum(term(i) for i in range(4)))\ndef term(x): return D(x)',
    'def term(x): return D(x)\ndef term(y): return D(3)\nprint(term(1))',
    'def term(x=print(1)): return D(x)\nprint(term(1))',
    'def D(x): return x\nprint(D(3))',
    'print(sum(D(i) for i in range(300000)))\nprint(sum(D(i) for i in range(300000)))',
    DIRECT.replace('D(i)', 'D(True)'), DIRECT.replace('D(i)', 'D(i/3)'),
    DIRECT.replace('D(i)', 'D(i + 2.5)'), DIRECT.replace('D(i)', 'D(external)'),
    DIRECT.replace('D(i)', 'i'), DIRECT.replace('D(i)', 'D(1 << 65)'),
    DIRECT.replace('2500', '0'), DIRECT.replace('2500', '0, 3, 0'),
    DIRECT.replace('2500', '-9223372036854775808,9223372036854775807'),
    DIRECT.replace('2500', 'True'), DIRECT.replace('2500', '1.2'),
    DIRECT.replace('2500', '500001'), DIRECT.replace('2500', '400000'),
    DIRECT.replace('for i', 'for D'), DIRECT.replace('for i', 'for i,j'),
    DIRECT.replace('2500)', '2500) if i'), DIRECT.replace('D(i)', 'D(i := 1)'),
    MAPPED.replace('i-1', 'unknown'), MAPPED.replace('i-1', 'i, i'),
    MAPPED.replace('scale):', 'scale=2):'), MAPPED.replace('x*x', 'i*i'),
    MAPPED.replace('x*x', 'x / 2'), MAPPED.replace('a =', 'x ='),
    MAPPED.replace('term(i-1, 17)', 'term(i-1, scale=17)'),
    LOOP.replace('for j', 'for a'), LOOP.replace('for j', 'for D'),
    LOOP.replace('return a - b', 'return D(j)'), LOOP.replace('a, b = b + j', 'j, b = b + j'),
    LOOP.replace('a, b = b + j', 'c, b = b + j'), LOOP.replace('a / 3', 'log(a)'),
    LOOP.replace('a / 3', 'a / 3\n        break'), LOOP.replace('range(-18, 61, 2)', 'range(0)'),
])
def test_decline_unproven_bindings_and_over_budget(body):
    assert recipe(HEADER + body) is None


def test_invariant_decimal_terms_move_before_index_loop():
    source = HEADER + 'print(sum(D(i)*(D(1)/7) + D(i) for i in range(150000)))'
    spec = lower(ast.parse(source), literal=api['_literal_number'])
    assert spec
    rows = spec[2]
    head, = [row[5] for row in rows if row[0] == st.ST_JMP]
    helpers = lambda block: [row[4] for row in block if row[0] == st.ST_CALL_HELPER]
    assert st.ST_DEC_DIV in helpers(rows[:head])
    assert helpers(rows[head:]) == [st.ST_DEC_INT, st.ST_DEC_MUL, st.ST_DEC_ADD, st.ST_DEC_ADD]


def test_request_budget_counts_only_the_instructions_that_repeat():
    # 333332 iterations times three operations plus the two initial constants.
    assert recipe(HEADER + DIRECT.replace('2500', '333332'))
    assert recipe(HEADER + DIRECT.replace('2500', '333333')) is None


@pytest.mark.parametrize('value,error', [
    ('D(1) / (i-3)', b'DivisionByZero'),
    ('D(i) / (i-i)', b'InvalidOperation'),
    ('D(i // (i-2))', b'ZeroDivisionError'),
    ('D(i % (i-4))', b'ZeroDivisionError'),
])
def test_restart_preserves_exception_and_output(launch, value, error):
    source = HEADER + 'print(D(91))\n' + DIRECT.replace('D(i)/3', value)
    assert recipe(source)
    run, _, _, _ = launch
    for _ in range(2):
        p = run(source)
        assert p.returncode and p.stdout.splitlines() == [b'91']
        assert error in p.stderr and b'mode=native-' not in p.stderr, p


def test_overflow_restarts_exact_integers_and_worker_recovers(launch):
    _, exe, script, env = launch
    source = HEADER + 'print(D(91))\n' + DIRECT.replace('D(i)', 'D(i * 9223372036854775807)')
    assert recipe(source)
    with NativeEngine(exe, env=env) as worker:
        for text, routes in [(HEADER + DIRECT, ('child', 'native', 'reused')),
                             (source, ('child', 'child')), (HEADER + DIRECT, ('reused',))]:
            script.write_text(text)
            expected = subprocess.check_output([sys.executable, '-B', script], env=env)
            for route in routes:
                p = worker.run(script, [], timeout=20)
                assert p.route == route and not p.returncode and p.stdout == expected, p
