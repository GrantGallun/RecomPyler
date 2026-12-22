"""Fail-closed scalar AOT admission, linking and differential CLI checks."""
import os
from pathlib import Path
import random
import struct
import subprocess
import sys

import pytest

from tools import build_standalone as aot
from tools.build_release import _find_vcvars

st = aot.st
EXAMPLE = Path(__file__).resolve().parents[1] / 'examples/scalar_kernel.py'
msvc = pytest.mark.skipif(sys.platform != 'win32' or not _find_vcvars(), reason='needs MSVC')


@pytest.mark.parametrize('source', [
    'raise Exception()\ndef f(n:int): return n',
    '@print\ndef f(n:int): return n',
    'def f(n:print(1)): return n',
    'def f(n:int=print(1)): return n',
    'def f(n): return n',
    'def f(n:int): return print(n)',
    'def f(n:int): return (n, n)',
    'def f(n:int):\n if n: x=1\n return x',
    'def f(n:int): return n**2',  # currently uses ST_CALL_HELPER
    'def f(n:int): return lambda: n',
])
def test_declines_non_scalar_dependencies_without_execution(source, capsys):
    with pytest.raises(ValueError):
        aot.plan(source)
    assert capsys.readouterr().out == ''


def test_classification_rejects_unknown_ops_and_runtime_metadata():
    args, count, ops, flags, pc, extra = aot.plan(EXAMPLE.read_bytes())
    extended = (((0, st.ST_ARG_PYOBJ, 0),), count,
                ops + ((999, 0, 0, 0, 0, 0), (st.ST_CALL_HELPER, 0, 0, 0, 0, 0)),
                flags | st.ST_GUARD_LIST, pc, extra[:7] + ((1,), ()))
    assert set(aot.runtime_dependencies(extended)) == {
        'unknown operation 999', 'ST_CALL_HELPER', 'runtime guards',
        'object or buffer arguments', 'Python frame resumption', 'extended runtime metadata'}
    with pytest.raises(ValueError):
        aot.kernel_ir(extended)


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows x64 object format')
def test_every_admitted_template_links_to_a_closed_control_flow_graph():
    pytest.importorskip('llvmlite')
    from recompyler._stencil_dependencies import _SCALAR_OPS
    args, _, _, flags, pc, extra = aot.plan('def f(n:int): return n')
    for op in _SCALAR_OPS:
        program = ((op, 0, 8, 16, 0, 1), (st.ST_DEOPT, 0, 0, 0, 0, 0))
        assert aot.emit_object((args, 4, program, flags, pc, extra)).startswith(b'd\x86')


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows x64 object format')
def test_configured_templates_preserve_literals_and_control_flow():
    pytest.importorskip('llvmlite')
    for expr in ('x + 0x1122334455667788', 'x + 0x11220000', '(x << 63) & 127',
                 'abs(x) if x < 0 else x', 'x / 5', 'True', 'None'):
        spec = aot.plan('def f(x:int): return ' + expr)
        ir = aot.kernel_ir(spec)
        assert '@__' not in ir and '%brk' not in ir
        if '0x' in expr:
            assert str(int(expr.split()[-1], 16)) in ir
        assert aot.emit_object(spec).startswith(b'd\x86')


def compile_cli(tmp_path, source):
    exe = tmp_path / 'test kernel.exe'
    assert [x.lower() for x in aot.build(aot.plan(source), exe)] == ['kernel32.dll']
    assert list(tmp_path.iterdir()) == [exe]
    with pytest.raises(FileExistsError):
        aot.build(aot.plan(source), exe)

    def invoke(*args, rc=0):
        env = {'SystemRoot': os.environ['SystemRoot'], 'PATH': ''}
        reply = subprocess.run([exe, *map(str, args)], cwd=tmp_path, env=env,
                               capture_output=True, text=True, timeout=5)
        assert reply.returncode == rc, (args, reply.stderr)
        if rc:
            assert not reply.stdout and reply.stderr
        else:
            assert not reply.stderr
        return reply.stdout.strip()
    return invoke


@msvc
def test_masked_recurrence_matches_python_without_python_environment(tmp_path):
    from examples.scalar_kernel import checksum
    run = compile_cli(tmp_path, EXAMPLE.read_bytes())
    rng = random.Random(123)
    for n in [-8, 0, 1, 2, 8192, *range(13, 200, 13)]:
        seed = rng.randrange(-2**63, 2**63)
        assert int(run(n, seed)) == checksum(n, seed)
    for invalid in [(), (1,), (1, 2, 3), (1, ''), (1, '4x'), (1, 2**63), (1, -2**63-1)]:
        run(*invalid, rc=2)


@msvc
def test_signed_floor_mod_and_checked_exits(tmp_path):
    run = compile_cli(tmp_path, """def f(x:int, y:int):
    if y == 1:
        return x + 1
    return (x // y) * 10 + x % y
""")
    for x in (-735, -1, 0, 1, 735):
        for y in (-12, -5, -1, 2, 11):
            assert int(run(x, y)) == (x // y) * 10 + x % y
    run(1, 0, rc=3)
    run(2**63 - 1, 1, rc=3)
    run(-2**63, -1, rc=3)


@msvc
def test_mixed_arguments_and_float_round_trip(tmp_path):
    run = compile_cli(tmp_path, """def f(n:int, x:float, y:float):
    if n < 1:
        return x
    return (x + n) / y
""")
    for n, x, y in [(0, -0.0, 5), (0, 5e-324, 1), (3, -1.5, 2.7), (21, 1e100, -7.0)]:
        want = x if n < 1 else (x + n) / y
        assert struct.pack('d', float(run(n, x, y))) == struct.pack('d', want)
    for bad in ('nan', 'inf', '1e', '1e500', '0x1p2'):
        run(1, bad, 1, rc=2)
    run(1, 2.0, -0.0, rc=3)
