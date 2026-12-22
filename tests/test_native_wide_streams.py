"""Closed count cursors, bounded consumption and signed integer replay."""
from pathlib import Path
import runpy
import subprocess
import sys

import pytest
from test_native_run import launch
from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'tools/_native_run.py'))['plan']
HEADER = 'from itertools import count, islice\n'
CAPTURE = """def seq():
    start, step = 10, 3
    c = count(start, step)
    while True:
        start += 1
        step += 1
        yield next(c)
"""
PAIR = """def mix(pair, term):
    a, b = pair
    return (a + b * term, b - a)

def seq():
    state = (1, 2)
    it = map(lambda x: x * 3 + 7, count(1))
    while True:
        state = mix(state, next(it))
        a, b = state
        yield a // b
"""


def check(launch, tmp_path, body):
    text = HEADER + body
    assert plan(text) and plan(text.encode()) == plan(text)
    ref = tmp_path / 'ref.py'
    ref.write_text(text)
    expected = subprocess.check_output([sys.executable, '-B', ref], cwd=tmp_path)
    for bare, mode in ((False, b'native-cold'), (True, b'native-run')):
        p = launch(text, bare=bare)
        assert not p.returncode and p.stdout == expected, p
        assert b'mode=' + mode in p.stderr, p


@pytest.mark.parametrize('body', [
    CAPTURE + 'print(list(islice(seq(), 11)))',
    CAPTURE + 'print(sum(islice(seq(), 11, 1200, 9)))',
    PAIR + 'print(list(islice(seq(), 1300)))',
    'print(list(islice(count(-7, 5), 2, 27, 4)))',
    'print(list(islice(count(), 700000, 700003)))',
    'print(sum(islice(count(), 1000000)))',
    'print(sum(islice(map(lambda x: (4*x+7)//-17, count(42,-3)), 65537)))',
    'print(sum(islice(map(lambda x: x*x, count(-400000)), 13, 900001, 3)))',
    'print(sum(islice(map(lambda x: 9223372036854775807*x, count(-1)), 3)))',
    'print(sum(islice(map(lambda x: x*3000000000000000000, count(-3)), 7)))',
    'print(sum(islice(map(lambda x: (x//-1)+x, count(-9223372036854775808)), 10)))',
    'print(sum(islice(map(lambda x: x-x, count(9223372036854775806,3)), 70000)))',
    'def f():\n    x=0\n    while True:\n        yield x\n        x+=1\nprint(sum(islice(f(),70001)))',
    'print(sum(islice(count(9, -2), 10)))',
    'print(list(islice(count(0,0), 4)))',
    'print(list(islice(map(lambda x: (x-2)//-3, count()), 12)))',
    'def f(x): return (x*7-2)//5\nprint(sum(islice(map(f,count(-30)),555)))',
    'def f():\n    a,b=1,2\n    while True:\n        yield a\n        a,b=b,a\nprint(list(islice(f(), 55)))',
    'def f():\n    n=1\n    while 1:\n        yield 9//n\n        n=0\nprint(list(islice(f(),1)))',
    'def f():\n    i=1\n    while True:\n        while i < 13: i += 2\n        yield i\n        i-=10\nprint(list(islice(f(),23)))',
    'print(list(islice(count(-9223372036854775808), 2)))',
    'print(list(islice(count(9223372036854775807), 1)))',
    'print(sum(islice(map(lambda x: x*9223372036854775807,count(-5)),11)))',
    'print(list(islice(map(lambda x: x//-3,count(-3)),8)))',
    'def collect(n): return list(islice(count(), n))\nprint(collect(1234))',
])
def test_closed_iteration(launch, tmp_path, body):
    check(launch, tmp_path, body)


@pytest.mark.parametrize('sign', [1, -1])
@pytest.mark.parametrize('adjust', [-1, 0, 1])
@pytest.mark.parametrize('factor', [1, -2, 37, -107, 9223372036854775807])
def test_wide_floor_high_words_and_remainders(launch, tmp_path, sign, adjust, factor):
    # Repeated products grow beyond 10,000 bits while the quotient stays small.
    # Subtract before narrowing, including when the intermediate exceeds int64.
    body = f"""def seq():
    a = 5
    while True:
        a *= 997
        yield ((a * {factor} + {adjust}) // (a * {sign})) - ({factor} * {sign})
print(list(islice(seq(), 1100)))
"""
    check(launch, tmp_path, body)


@pytest.mark.parametrize('body', [
    'print(list(islice(count(), 0)))',
    'print(list(islice(count(), -1)))',
    'print(list(islice(count(), 1, 4, 0)))',
    'print(list(islice(count(), True)))',
    'print(list(islice(count(), 70000)))',
    'print(list(islice(count(1.2), 5)))',
    'print(list(islice(count(start=1), 5)))',
    'print(list(islice(count(1<<70), 3)))',
    'print(list(islice(count(1, (1,2)), 3)))',
    'print(list(islice(map(str,count()), 7)))',
    'print(list(islice(map(lambda k: missing+k,count()), 7)))',
    'def f(n=print(42)): return n\nprint(list(islice(map(f,count()), 7)))',
    'def f(n): return f(n)\nprint(list(islice(map(f,count()), 7)))',
    'islice = print\nprint(list(islice(count(), 7)))',
    'count = 42\nprint(list(islice(count(), 7)))',
    'def f(c): return map(lambda x: x,c)\nprint(list(islice(f(count()),4)))',
    'def f(x): return count()\nprint(list(islice(f(list(islice(count(),2))),4)))',
    'def f():\n    bad = sum(islice(count(),5))\n    return count()\nprint(list(islice(f(),2)))',
    'def f():\n    while True:\n        print(4)\n        yield 2\nprint(list(islice(f(),4)))',
    'def f():\n    while True:\n        yield 1\n        yield 2\nprint(list(islice(f(),4)))',
    'def f():\n    while True:\n        yield 1\n        break\nprint(list(islice(f(),4)))',
    'def f():\n    x=1\n    while True:\n        while x<0: y=2\n        yield y\nprint(list(islice(f(),4)))',
    'def f():\n    while True:\n        yield (1,2)\nprint(list(islice(f(),4)))',
    'print(list(islice(count(), 7)), flush=True)',
])
def test_reject_unsupported_driver(body):
    assert plan(HEADER + body) is None


def test_planning_bounds_shared_tuple_trees():
    body = 'def f(x):\n' + '    x = (x, x, x)\n'*40 + '    return 1\n'
    assert plan(HEADER + body + 'print(list(islice(map(f,count()), 3)))') is None


@pytest.mark.parametrize('body', [
    # Both factors exceed one word, but the final output is a single integer.
    'def f():\n    x=9223372036854775807*4\n    while True:\n        yield x*x-x*x\nprint(sum(islice(f(),3)))',
    # A quotient outside the one-word guard must restart even if it cancels.
    'def f():\n    x=9223372036854775807*4\n    while True:\n        yield x//1-x\nprint(sum(islice(f(),3)))',
    # Cross the magnitude limit during the skipped prefix.
    'def f():\n    x=1\n    while True:\n        x*=4294967296\n        yield 3\nprint(list(islice(f(),4096,4100)))',
    # A nested loop has dynamic cost. Hit the request guard before publication.
    'def f():\n    x=0\n    while True:\n        while x<600000: x+=1\n        yield x\nprint(list(islice(f(),2)))',
])
def test_bounded_operation_replays_before_publishing(launch, tmp_path, body):
    source = HEADER + body
    assert plan(source)
    ref = tmp_path / 'ref.py'
    ref.write_text(source)
    expected = subprocess.check_output([sys.executable, '-B', ref], cwd=tmp_path)
    for _ in range(2):
        p = launch(source)
        assert p.returncode == 0 and p.stdout == expected and b'mode=native-' not in p.stderr, p


@pytest.mark.parametrize('expression', [
    'x*x*x*x*x*x*x*x*x*x',
    '(x*9223372036854775807) * (x*9223372036854775807)',
    '(x*9223372036854775807) // 1',
    'x * 9223372036854775807',
])
def test_width_miss_never_leaks_output(launch, tmp_path, expression):
    text = HEADER + f'print(list(islice(map(lambda x: {expression}, count(1)), 110)))'
    assert plan(text)
    ref = tmp_path / 'ref.py'
    ref.write_text(text)
    expected = subprocess.check_output([sys.executable, '-B', ref], cwd=tmp_path)
    for _ in range(2):
        p = launch(text)
        assert not p.returncode and p.stdout == expected and b'mode=native-' not in p.stderr, p


@pytest.mark.parametrize('bounds', ['10', '2, 9, 4', '0, 5, 3'])
def test_skipped_and_trailing_elements_still_run(launch, bounds):
    text = HEADER + f'print(list(islice(map(lambda x: 99//(x-4),count()),{bounds})))'
    assert plan(text)
    for _ in range(2):
        p = launch(text)
        assert p.returncode and not p.stdout and b'ZeroDivisionError' in p.stderr
        assert b'mode=native-' not in p.stderr


@pytest.mark.parametrize('expression,bounds,word', [
    ('(x*7-3)//-5', '1000000', True),
    ('x*x', '0,999999,7', True),
    ('x//(x-66)', '1000', False),
    ('x*3000000000000000000', '7', False),
    ('x*9223372036854775807', '1', False),
])
def test_word_proof_covers_all_intermediates(expression, bounds, word):
    import ast
    from recompyler._native_wide_streams import lower, st
    body = f'print(sum(islice(map(lambda x: {expression}, count(-3)), {bounds})))'
    _, _, rows, _ = lower(ast.parse(HEADER + body), literal=plan.__globals__['_literal_number'])
    assert (not any(row[0] == st.ST_CALL_HELPER for row in rows)) == word


def test_fixed_work_includes_skipped_values_and_final_narrowing(launch, tmp_path):
    # Six fixed calls, four per visited element and two per selected element.
    # Keep the counter wide and cancel it to get a small, exact result.
    def program(n):
        return f'print(sum(islice(map(lambda x: x-x, count(9223372036854775807)), 0, {n}, 16)))'
    check(launch, tmp_path, program(484847))
    assert plan(HEADER + program(484848)) is None
    assert plan(HEADER + 'print(sum(islice(count(), 1000001)))') is None


def test_one_worker_restarts_private_state_after_replay(tmp_path):
    import os
    path = os.environ.get('RECOMPYLER_TEST_LAUNCHER')
    if not path:
        pytest.skip('set RECOMPYLER_TEST_LAUNCHER to a portable Windows exe')
    env = {k:v for k,v in os.environ.items() if not k.startswith(('PYTHON','RECOMPYLER_', '_RECOMPYLER_'))}
    env.update(PYTHONNOUSERSITE='1', RECOMPYLER_LIBRARY_CACHE=str(tmp_path/'cache'))
    script = tmp_path / 'stream.py'
    good = HEADER + CAPTURE + 'print(list(islice(seq(),5)))'
    bad = HEADER + 'print(list(islice(count(9223372036854775807),2)))'
    with NativeEngine(Path(path), env=env) as worker:
        for source, routes in [(good, ['child','native','reused']), (bad,['child','child']), (good,['reused'])]:
            script.write_text(source)
            expected = subprocess.check_output([sys.executable, '-B', script], env=env)
            for route in routes:
                p = worker.run(script, [], timeout=20)
                assert p.stdout == expected and p.route == route and not p.returncode, p
