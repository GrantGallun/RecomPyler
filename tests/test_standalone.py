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


def compile_cli(tmp_path, source, entry=None):
    exe = tmp_path / 'test kernel.exe'
    program = aot.plan_module(source, entry=entry)
    assert [x.lower() for x in aot.build(program, exe)] == ['kernel32.dll']
    assert list(tmp_path.iterdir()) == [exe]
    with pytest.raises(FileExistsError):
        aot.build(program, exe)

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


@pytest.mark.parametrize('source', [
    'def main(n:int): return f(n)\ndef f(n:float): return n',
    'def main(n:int): return f(n)\ndef f(n:int)->float: return n',
    'def main(n:int): return f(n)\ndef f(n:int):\n if n: return n\n return 0.5',
    'def main(n:int): return f(n)\ndef f(n:int): return print(n)',
    'def main(n:int): return f(x=n)\ndef f(x:int, /): return x',
    'def main(n:int): return f(n,n)\ndef f(n:int): return n',
    'def main(n:int): return main(n-1)',
    'def main(n:int): return n\ndef main(n:int): return 0',
    'def first(n:int): return n\ndef second(n:int): return n',
])
def test_reject_ambiguous_or_unsafe_call_graph(source):
    with pytest.raises(ValueError):
        aot.plan_module(source)


def test_unlinked_direct_calls_are_not_scalar_templates():
    linked = aot.plan_module(EXAMPLE.with_name('linked_checksum.py').read_bytes())
    assert set(linked) == {'main', 'step'}
    assert aot.runtime_dependencies(linked['main']) == ('unresolved call to step',)
    with pytest.raises(ValueError):
        aot.kernel_ir(linked['main'])


@msvc
def test_multi_function_entry_and_nested_keyword_calls(tmp_path):
    run = compile_cli(tmp_path, """def unused(n:int): return print(n)
def solve(n:int, x:float):
    return mix(x, n, y=twice(x)) + mix(x, y=twice(x + 1.0), n=n)
def mix(x:float, n:int, y:float):
    if n < 0:
        return x
    return x*n + y
def twice(x:float):
    return x*2.0
""", entry='solve')
    for n in (-1, 0, 7):
        for x in (-3.25, 10.125):
            want = 2*x if n < 0 else (x*n + 2*x) + (x*n + 2*(x+1))
            assert float(run(n, x)) == want


@msvc
def test_recursive_calls_and_nested_guard_exits(tmp_path):
    run = compile_cli(tmp_path, """def main(n:int, d:int):
    return fib(n) + guarded(n, d)
def fib(n:int) -> int:
    if n < 2:
        return n
    return fib(n-1) + fib(n-2)
def guarded(n:int, d:int):
    return n // d
""")
    assert int(run(20, 2)) == 6775
    assert int(run(-8, 1)) == -16
    run(20, 0, rc=3)
    run(10000, 1, rc=4)


@msvc
def test_mutual_recursion_uses_distinct_frames(tmp_path):
    run = compile_cli(tmp_path, """def main(n:int) -> int:
    if n < 1: return 0
    return n + other(n - 1)
def other(n:int) -> int:
    if n < 1: return 0
    return main(n - 1) - n
""")
    for n in (0, 1, 50, 101):
        assert int(run(n)) == (n+1)//2
    run(3000, rc=4)


@pytest.mark.parametrize('body', [
    'x[0] = 1.5\n return x[0]', 'x = n\n return x', 'return x',
    'return x.append(n)', 'return x[1:]', 'return x is x',
])
def test_decline_mixed_resized_or_observable_inputs(body):
    with pytest.raises(ValueError):
        aot.plan_module('def f(x:list[int], n:int):\n ' + body)


def test_borrowed_arrays_require_a_proven_descriptor():
    spec = aot.plan('def f(x:list[int], i:int): return x[i]')
    args, count, ops, flags, pc, extra = spec
    for op in [(st.ST_MOV, 16, 0, 0, 0, 0), (st.ST_MOV, 16, 0, 8, 0, 0),
               (st.ST_ARR_LOAD, 16, 16, 24, 0, 0), (st.ST_SEQ_NEXT, 0, 8, 24, 0, 0)]:
        with pytest.raises(ValueError):
            aot.kernel_ir((args, count, (op, *ops), flags, pc, extra))
    with pytest.raises(ValueError):
        aot._call_slots(spec, spec, (2, 0))


@pytest.mark.parametrize('body', [
    'x=[]\n x.append(n)\n x.append(1.5)\n return len(x)',
    'x=[1.0]*n\n x[0]=1\n return x[0]',
    'x=[0]*n\n return x',
    'if n: x=[0]*n\n return x[0]',
    'x=[]\n x.append(x)\n return 0',
])
def test_local_arrays_decline_type_changes_and_escapes(body):
    with pytest.raises(ValueError):
        aot.plan_module('def main(n:int):\n ' + body)


def test_init_must_dominate_every_access_and_target_an_owned_buffer():
    spec = aot.plan('def f(n:int):\n x=[0]*n\n return x[0]')
    args, count, ops, flags, pc, extra = spec
    i = next(i for i, op in enumerate(ops) if op[0] == st.ST_INIT_FILL)
    for forged in (
        (*ops[:i], (st.ST_INIT_FILL, 0, 0, 0, 0, 0), *ops[i+1:]),
        (*ops[:i], (st.ST_BR_IEQ, 0, 0, 0, 0, i+2), *ops[i:]),
    ):
        with pytest.raises(ValueError):
            aot.kernel_ir((args, count, forged, flags, pc, extra))


@msvc
def test_growth_and_borrowing_on_sieve(tmp_path):
    run = compile_cli(tmp_path, EXAMPLE.with_name('prime_sieve.py').read_bytes())
    from examples.prime_sieve import main
    for n in (-500, 0, 1, 2, 3, 4, 5, 18, 128, 4096, 65537):
        assert int(run(n)) == main(n)
    assert int(run(1000000)) == 37550402023
    run(2**63-1, rc=5)


@msvc
def test_private_file_mutation_is_visible_to_aliases_only(tmp_path):
    run = compile_cli(tmp_path, """def main(xs:list[int], i:int):
    alias = xs
    update(xs, alias, i)
    return xs[-1]
def update(a:list[int], b:list[int], i:int) -> None:
    a[-1] = 100
    b[-1] += a[i]
""")
    path = tmp_path / 'numbers.bin'
    original = struct.pack('<3q', 17, 25, 33)
    path.write_bytes(original)
    assert int(run(path, -1)) == 200
    assert int(run(path, 0)) == 117
    run(path, 4, rc=3)
    assert path.read_bytes() == original


@msvc
def test_range_fill_and_reuse_inside_loop(tmp_path):
    run = compile_cli(tmp_path, """def main(n:int):
    xs = list(range(n))
    result = 0
    for i in range(len(xs)):
        tmp = [i] * (i % 17)
        tmp.append(2 * i)
        result += tmp[0] + tmp[-1] + xs[i]
    return result
""")
    for n in (-18, 0, 1, 17, 129, 100000):
        assert int(run(n)) == sum(i*(5 if i % 17 == 0 else 4) for i in range(n))


@msvc
def test_float_alias_survives_growth_and_recursive_calls(tmp_path):
    run = compile_cli(tmp_path, """def main(n:int) -> float:
    if n < 1: return 0.0
    values = []
    alias = values
    for i in range(n):
        values.append(i * 0.5)
    result = main(n - 1)
    alias[0] += values[-1]
    return values[0] + result
""")
    for n in (1, 2, 17, 76):
        assert float(run(n)) == n * (n - 1) / 4
    run(500, rc=4)


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows x64 ABI')
def test_failed_growth_releases_every_live_buffer():
    """Exercise the actual allocation edges with a moving, fallible allocator."""
    import ctypes as c
    llvm = pytest.importorskip('llvmlite.binding')
    llvm.initialize_native_target()
    llvm.initialize_native_asmprinter()
    spec = aot.plan_module("""def main(n:int, divisor:int):
    base = list(range(n))
    out = []
    for i in range(n):
        out.append(base[i])
    return out[-1] // divisor
""")
    ir = aot.kernel_ir(spec).replace('@realloc(', '@test_alloc(').replace('@free(', '@test_free(')
    mod = llvm.parse_assembly(ir)
    mod.verify()
    live, errors = {}, []
    attempts = fail_at = 0

    @c.CFUNCTYPE(c.c_void_p, c.c_void_p, c.c_size_t)
    def allocate(old, size):
        nonlocal attempts
        attempts += 1
        if attempts == fail_at:
            return None
        if not 0 < size <= 4096 or (old and old not in live):
            errors.append(('invalid growth', old, size))
            return None
        buf = c.create_string_buffer(size)
        if old:
            prev = live.pop(old)
            c.memmove(buf, prev, min(len(prev), size))
        live[c.addressof(buf)] = buf
        return c.addressof(buf)

    @c.CFUNCTYPE(None, c.c_void_p)
    def release(address):
        if address and live.pop(address, None) is None:
            errors.append(('invalid free', address))

    target = llvm.Target.from_default_triple().create_target_machine()
    with llvm.create_mcjit_compiler(mod, target) as engine:
        for name, fn in [('test_alloc', allocate), ('test_free', release)]:
            engine.add_global_mapping(mod.get_function(name), c.cast(fn, c.c_void_p).value)
        engine.finalize_object()
        kernel = c.CFUNCTYPE(c.c_int64, c.POINTER(c.c_int64))(
            engine.get_function_address('recompyler_kernel'))
        frame = (c.c_int64 * 2)(129, 1)
        assert kernel(frame) == 1 and frame[0] == 128
        assert not live and not errors
        assert 2 < attempts <= 11  # geometric growth
        for fail_at in range(1, attempts + 1):
            attempts = 0
            assert kernel((c.c_int64 * 2)(129, 1)) == -3
            assert not live and not errors
        fail_at = 0
        assert kernel((c.c_int64 * 2)(129, 0)) == -1
        assert not live and not errors


@msvc
def test_binary64_array_helpers_and_file_errors(tmp_path):
    run = compile_cli(tmp_path, EXAMPLE.with_name('weighted_sum.py').read_bytes())
    a = tmp_path / 'x vector.bin'
    b = tmp_path / 'w.bin'
    rng = random.Random(231)
    for n in (0, 1, 3, 4, 9, 10003):
        values = [rng.uniform(-1e3, 1e3) for _ in range(n)]
        weights = [rng.random() for _ in range(n)]
        a.write_bytes(struct.pack(f'<{n}d', *values))
        b.write_bytes(struct.pack(f'<{n}d', *weights))
        total = 0.0
        for x, y in zip(values, weights):
            total += x * y
        assert struct.pack('d', float(run(a, b, 0.125))) == struct.pack('d', total + 0.125)
    b.write_bytes(b'')
    run(a, b, 0, rc=3)
    for raw in (b'1234567', struct.pack('<d', float('inf')), struct.pack('<d', float('nan'))):
        b.write_bytes(raw)
        run(a, b, 0, rc=2)
    run(a, tmp_path / 'missing', 0, rc=2)


@msvc
def test_int64_iteration_and_signed_indices(tmp_path):
    run = compile_cli(tmp_path, """def main(x:list[int], i:int):
    if i == 99:
        return total(x)
    return x[i]
def total(xs:list[int]):
    s = 0
    for v in xs:
        s += v
    return s
""")
    data = tmp_path / 'values.bin'
    xs = [-2**63, 2**63-1, 15, -9]
    data.write_bytes(struct.pack('<4q', *xs))
    for i in range(-4, 4):
        assert int(run(data, i)) == xs[i]
    assert int(run(data, 99)) == sum(xs)
    for i in (-2**63, -5, 4, 2**63-1):
        run(data, i, rc=3)
    data.write_bytes(struct.pack('<2q', 2**63-1, 1))
    run(data, 99, rc=3)
    data.write_bytes(b'')
    assert int(run(data, 99)) == 0
    run(data, -1, rc=3)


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


PROJECTED = """def score(a: list[int], i: int) -> int:
    return a[i]*a[i] + 1

def main(n: int) -> int:
    a = [0]*n
    total = 0
    for i in range(n):
        a[i] = i + 1
        total += score(a, i)
    return total
"""


def test_direct_call_consumes_checked_value_in_separate_frame():
    original = aot.plan_module(PROJECTED)
    linked = aot._specialize_calls(original)
    assert 'score$value' in linked and 'score$value' not in original
    assert linked['score$value'][0][0][1] == st.ST_ARG_I64
    assert not any(r[0] == st.ST_ARR_LOAD for r in linked['score$value'][2])
    assert any(r[0] == st.ST_DIRECT_CALL and r[4][0] == 'score$value' for r in linked['main'][2])
    assert aot._unread_arrays(linked['main'])


@pytest.mark.parametrize('body', [
    'return a[i-1]', 'return a[i] + len(a)', 'a[i] = 1\n    return a[i]',
    'i = i + 1\n    return a[i]', 'return a[i] if i else 0',
])
def test_direct_call_keeps_observed_descriptors(body):
    original = aot.plan_module(PROJECTED.replace('return a[i]*a[i] + 1', body))
    linked = aot._specialize_calls(original)
    assert 'score$value' not in linked
    assert not aot._unread_arrays(linked['main'])


@msvc
def test_projected_direct_call_executable(tmp_path):
    run = compile_cli(tmp_path, PROJECTED)
    for n in (-1, 0, 1, 31, 100000):
        assert int(run(n)) == sum(i*i + 1 for i in range(1, n + 1))


@msvc
def test_unused_contents_still_check_negative_bound(tmp_path):
    run = compile_cli(tmp_path, """def main(i:int) -> int:
    a = [0] * 4
    a[i] = 11
    return i + 1
""")
    assert run(-4) == '-3' and run(3) == '4'
    run(4, rc=3)
    run(-5, rc=3)


@msvc
def test_projected_float_call_uses_stored_value_and_preserves_other_calls(tmp_path):
    source = """def score(a: list[float], i: int) -> float:
    return a[i] * 0.25

def main(n: int) -> float:
    a = [0.0]*n
    total = 0.0
    for i in range(n):
        a[i] = i * -0.5
        total += score(a, i)
    return total + score(a, 0)
"""
    linked = aot._specialize_calls(aot.plan_module(source))
    assert linked['score$value'][0][0][1] == st.ST_ARG_F64
    assert not aot._unread_arrays(linked['main'])
    run = compile_cli(tmp_path, source)
    for n in (1, 15, 2049):
        assert float(run(n)) == -0.125 * sum(range(n))
    run(0, rc=3)
