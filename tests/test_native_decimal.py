"""Decimal operation semantics across planner, launcher and worker."""
import ast
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys

import pytest

from recompyler._native_decimal import lower
from recompyler.engine import NativeEngine


api = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'tools/_native_run.py'))
SERIES = """import decimal as dec
def series():
    D = dec.Decimal
    n, a, b = D(8), D(1), D(2)
    while n > 0:
        a, b = b, a + b
        n -= 1
    return (a - b) / 7

for precision in (2, 8, 21):
    dec.getcontext().prec = precision
    print(sum(series() for i in range(71)))
"""


def recipe(source):
    tree = ast.parse(source)
    before = ast.dump(tree, include_attributes=True)
    spec = lower(tree, literal=api['_literal_number'])
    assert ast.dump(tree, include_attributes=True) == before
    return None if spec is None else api['_encode_spec'](spec, (), (), None)


def test_decimal_lowering_only_emits_guarded_instructions(capsys):
    assert recipe(SERIES) and recipe(SERIES) == recipe(SERIES.encode())
    assert api['plan'](SERIES) is None  # No unguarded import bypass.
    assert capsys.readouterr().out == ''


@pytest.mark.parametrize('before,after', [
    ('import decimal', 'import other'), ('def series', '@dec.something\ndef series'),
    ('def series():', 'def series(n=2):'), ('def series():', 'def series() -> dec.Decimal:'),
    ('D = dec.Decimal', 'D = dec.getcontext'), ('D(1)', 'D(1.0)'), ('D(8)', 'D(True)'),
    ('series() for', 'series() + i for'), ('series() for i', 'series() for series'),
    ('range(71)', 'range(0)'), ('range(71)', 'range(-1)'), ('range(71)', 'range(500001)'),
    ('range(71)', 'range(71) if i'), ('sum(series()', 'max(series()'),
    ('n -= 1', 'n -= 1\n        print(n)'), ('n -= 1', 'n -= 1\n        temp = n'),
    ('(a - b)', '(3 - 2)'), ('(a - b)', 'dec.getcontext().flags'), ('D(1)', 'D(1 << 65)'),
    ('(2, 8, 21)', '(0, 8)'), ('(2, 8, 21)', '(257, 8)'), ('for precision', 'for sum'),
    ('for precision', 'for dec'), ('for precision', 'for series'),
    ('prec = precision', 'traps = precision'), ('prec = precision', 'rounding = dec.UNKNOWN'),
    ('def series', 'print = dec.Decimal\ndef series'), ('D(1)', 'D(9223372036854775808)'),
    ('D(8)', 'D(precision)'), ('n > 0', 'n > 0 < a'), ('a + b', 'a ** b'),
])
def test_unsupported_inputs_decline(before, after):
    assert before in SERIES
    assert recipe(SERIES.replace(before, after)) is None


@pytest.fixture
def launch(tmp_path):
    path = os.environ.get('RECOMPYLER_TEST_LAUNCHER')
    if not path:
        pytest.skip('set RECOMPYLER_TEST_LAUNCHER to a portable Windows exe')
    exe = Path(path).resolve()
    bare = tmp_path / 'standalone.exe'
    shutil.copy2(exe, bare)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(('PYTHON', 'RECOMPYLER_', '_RECOMPYLER_'))}
    env.update(PYTHONNOUSERSITE='1', PYTHONDONTWRITEBYTECODE='1',
               RECOMPYLER_LIBRARY_CACHE=str(tmp_path / 'cache'))
    script = tmp_path / 'job.py'

    def run(source, *, isolated=False, stock=False):
        script.write_text(source, encoding='utf-8')
        cmd = [sys.executable, '-B'] if stock else [bare if isolated else exe, 'run', '--native', '--stats']
        return subprocess.run([*cmd, script], cwd=tmp_path, capture_output=True, env=env, timeout=20)
    return run, exe, script, env


@pytest.mark.parametrize('mode', ['UP', 'DOWN', 'CEILING', 'FLOOR', 'HALF_UP', 'HALF_DOWN', 'HALF_EVEN', '05UP'])
def test_round_each_step_then_fold(launch, mode):
    run, _, _, _ = launch
    source = SERIES.replace('for precision', f'dec.getcontext().rounding = dec.ROUND_{mode}\nfor precision')
    expected = run(source, stock=True)
    assert expected.returncode == 0
    for bare, route in [(False, b'native-cold'), (True, b'native-run')]:
        result = run(source, isolated=bare)
        assert result.returncode == 0 and result.stdout == expected.stdout, result
        assert b'mode=' + route in result.stderr


@pytest.mark.parametrize('body', [
    'print(D(-9223372036854775808))\nprint(D(9223372036854775807))',
    'print(D(-1) * 0)\nprint(D(1) / 1000000000)\nprint(7 / D(-3))',
    'ctx().prec = 1\nprint(D(9123))\nprint(sum(D(15) for i in range(4)))',
    'print(sum(D(1) / 9 for i in range(731)))',
    'ctx().prec = 256\nprint(D(1) / 3)',
])
def test_constructors_and_serialization(launch, body):
    run, _, _, _ = launch
    source = 'from decimal import Decimal as D, getcontext as ctx\n' + body
    expected = run(source, stock=True)
    assert expected.returncode == 0
    for bare in (False, True):
        result = run(source, isolated=bare)
        assert not result.returncode and result.stdout == expected.stdout, result
        assert b'mode=native-' in result.stderr


@pytest.mark.parametrize('expression,exc', [('D(1)/0', b'DivisionByZero'), ('D(0)/0', b'InvalidOperation')])
def test_guard_failure_restarts_without_partial_print(launch, expression, exc):
    run, _, _, _ = launch
    source = f'from decimal import Decimal as D\nprint(D(9))\nprint({expression})'
    assert recipe(source)
    for _ in range(2):
        result = run(source)
        assert result.returncode and result.stdout.splitlines() == [b'9']
        assert exc in result.stderr and b'mode=native-' not in result.stderr


@pytest.mark.parametrize('provider', ['decimal', '_decimal', 'numbers', 'keyword', 'operator', 'reprlib', 'collections'])
def test_resident_import_precedence(launch, provider):
    _, exe, script, env = launch
    script.write_text(SERIES)
    expected = subprocess.check_output([sys.executable, '-B', script], env=env)
    with NativeEngine(exe, env=env) as worker:
        for route in ('child', 'native', 'reused'):
            p = worker.run(script, [], timeout=20)
            assert p.route == route and p.stdout == expected and not p.returncode, p
        override = script.with_name(provider + '.py')
        override.write_text('raise RuntimeError("local override")')
        p = worker.run(script, [], timeout=20)
        assert p.route == 'child' and p.returncode and b'local override' in p.stderr, p
        override.unlink()
        p = worker.run(script, [], timeout=20)
        assert p.route == 'reused' and p.stdout == expected, p
