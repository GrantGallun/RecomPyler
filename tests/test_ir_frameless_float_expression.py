"""Pure float expressions retain source owners and deopt the CURRENT stack."""
import gc
import math
import random
import struct
import sys
import weakref
from types import FunctionType

import pytest


def expression(a, b, c, d):
    return ((a + b) * c) / d


def branch_stack(a, b, c, d, e):
    return (a + b) * c + d / e


def prepare(source=expression, *, counted=True):
    from recompyler.ir.frameless import prepare_frameless
    from recompyler.ir.numeric_ops import FloatOps
    function = FunctionType(source.__code__.replace(), {})
    candidate = prepare_frameless(function, counted=counted, numeric_ops=FloatOps())
    assert candidate is not None, 'retained-argument pure arithmetic was refused'
    return function, candidate


def bits(value):
    return struct.pack('!d', value)


def test_raw_expression_boxes_only_final_result_and_matches_cpython_bits():
    function, candidate = prepare()
    text = str(candidate.owner.module)
    assert text.count('call i8* @"PyFloat_FromDouble"') == 1
    assert all(op in text for op in ('constrained.fadd.f64', 'constrained.fmul.f64', 'constrained.fdiv.f64'))
    assert ' fast ' not in text and 'contract ' not in text
    rng = random.Random(17165)
    candidate.install()
    try:
        for _ in range(1000):
            args = [rng.uniform(-1e40, 1e40) for _ in range(4)]
            actual = function(*args)
            assert type(actual) is float and bits(actual) == bits(expression(*args))
        assert candidate.native_calls == 1000
    finally:
        candidate.close()


@pytest.mark.parametrize('args', [
    (0.0, -0.0, 2.0, 3.0), (-0.0, -0.0, 2.0, -3.0),
    (1e308, 1e308, 0.0, 2.0), (math.inf, 2.0, 3.0, 4.0),
    (1.0, 2.0, math.inf, math.inf), (1.0, 2.0, 3.0, 5e-324),
    (struct.unpack('!d', bytes.fromhex('7ff0000000000042'))[0], 1.0, 2.0, 3.0),
    (1, 2, 3, 4), (True, 2.0, 3.0, 4.0),
])
def test_edge_types_values_and_nonfinite_current_stack(args):
    function, candidate = prepare()
    expected = expression(*args)
    candidate.install()
    try:
        actual = function(*args)
        assert type(actual) is type(expected) and bits(actual) == bits(expected)
    finally:
        candidate.close()


def test_late_callback_observes_original_pc_current_intermediate_and_argument_owners():
    function, candidate = prepare(branch_stack)
    from recompyler.ir import bytecode as dis
    division = next(i.offset for i in dis.get_instructions(function) if i.opname == 'BINARY_OP' and i.arg == 11)
    events = []
    class Divisor:
        def __rtruediv__(self, left):
            frame = sys._getframe(1)
            events.append((left, frame.f_code is function.__code__, frame.f_lasti,
                           frame.f_locals.copy(), sys.exception()))
            candidate.close()  # Executable must stay pinned while Python runs.
            return 2.25
    value = Divisor()
    candidate.install()
    try:
        assert function(1.25, 2.5, 3.0, 9.0, value) == 13.5
        assert events == [(9.0, True, division,
                           dict(a=1.25, b=2.5, c=3.0, d=9.0, e=value), None)]
        assert candidate.native_calls == 0
    finally:
        candidate.close()


def test_second_operation_callback_sees_current_double_once_and_keeps_handled_exception():
    function, candidate = prepare()
    events = []
    class Factor:
        def __rmul__(self, left):
            events.append((bits(left), sys._getframe(1).f_code is function.__code__, sys.exception()))
            return 12.0
    factor = Factor()
    candidate.install()
    try:
        try:
            raise LookupError('outer')
        except LookupError as outer:
            assert function(1.25, 2.75, factor, 3.0) == 4.0
            assert events == [(bits(4.0), True, outer)]
            assert sys.exception() is outer
    finally:
        candidate.close()


@pytest.mark.parametrize('zero', [0.0, -0.0])
def test_division_error_has_source_pc_and_exact_live_arguments(zero):
    function, candidate = prepare()
    from recompyler.ir import bytecode as dis
    division = next(i.offset for i in dis.get_instructions(function) if i.opname == 'BINARY_OP' and i.arg == 11)
    candidate.install()
    try:
        with pytest.raises(ZeroDivisionError) as caught:
            function(1.0, 2.0, 3.0, zero)
        trace = caught.value.__traceback__
        while trace and trace.tb_frame.f_code is not function.__code__:
            trace = trace.tb_next
        assert trace is not None and trace.tb_lasti == division
        assert trace.tb_frame.f_locals == dict(a=1.0, b=2.0, c=3.0, d=zero)
        assert candidate.native_calls == 0 and function(1.0, 2.0, 3.0, 3.0) == 3.0
    finally:
        candidate.close()


def test_cold_temporary_argument_finalizer_and_weakref_order_match_source():
    def observe(installed):
        events = []
        refs = []
        function, candidate = prepare()
        class Factor:
            def __init__(self):
                refs.append(weakref.ref(self, lambda _: events.append('weakref')))
            def __rmul__(self, left):
                events.append(('multiply', left))
                return 6.0
            def __del__(self):
                events.append('finalizer')
        if installed:
            candidate.install()
        try:
            assert function(1.0, 2.0, Factor(), 2.0) == 3.0
            assert refs[0]() is None
            events.append('returned')
            return events
        finally:
            candidate.close()
    assert observe(False) == observe(True) == [('multiply', 3.0), 'finalizer', 'weakref', 'returned']


def test_numeric_owner_does_not_retain_source_and_portable_export_refuses_unknown_maps(tmp_path):
    from recompyler.libraries.artifacts import UnportableBody
    from recompyler.libraries.native_dll import build_native_dll
    function, candidate = prepare(counted=False)
    with pytest.raises(UnportableBody, match='cold'):
        build_native_dll({'expression': (function, candidate)}, tmp_path / 'expression.dll')
    code = weakref.ref(function.__code__)
    source = weakref.ref(function)
    owner = candidate.owner
    del function, candidate
    gc.collect()
    assert source() is None and code() is None and owner is not None


def test_ownership_and_effectful_shapes_remain_refused():
    from recompyler.ir.frameless import prepare_frameless
    from recompyler.ir.native_calls import prepare_native_child
    def rebind(a, b):
        a = a + b
        return a
    def attribute(a, b):
        return a.value + b
    def local(a, b):
        c = a + b
        return c
    from recompyler.ir.numeric_ops import FloatOps
    for function in (rebind, attribute, local):
        assert prepare_frameless(function, numeric_ops=FloatOps()) is None
    assert prepare_frameless(expression) is None
    assert prepare_native_child(expression.__code__, frameless=True) is None


def test_cold_reentry_snapshots_shared_cell_before_nested_invocation():
    function, candidate = prepare(branch_stack)
    seen = []
    class Divisor:
        def __rtruediv__(self, left):
            seen.append(left)
            assert function(1.0, 2.0, 4.0, 8.0, 2.0) == 16.0
            return 3.0
    candidate.install()
    try:
        assert function(2.0, 3.0, 5.0, 9.0, Divisor()) == 28.0
        assert seen == [9.0] and candidate.native_calls == 1
    finally:
        candidate.close()


def test_float_constants_and_nested_operand_stack_preserve_bits():
    def target(a, b, c, d):
        return (a + 1.25) * ((b - c) / (d + 2.5))
    function, candidate = prepare(target)
    args = (2.0, 7.0, 1.5, 4.0)
    candidate.install()
    try:
        assert bits(function(*args)) == bits(target(*args)) and candidate.native_calls == 1
        # The right subtree misses with a live DOUBLE left subtree below it.
        assert bits(function(2.0, math.inf, math.inf, 4.0)) == bits(target(2.0, math.inf, math.inf, 4.0))
    finally:
        candidate.close()


def test_profile_observer_gets_original_function_and_no_numeric_hit():
    function, candidate = prepare()
    seen = []
    def profile(frame, event, arg):
        if frame.f_code is function.__code__:
            seen.append(event)
    candidate.install()
    try:
        sys.setprofile(profile)
        try:
            assert function(1.0, 2.0, 3.0, 2.0) == 4.5
        finally:
            sys.setprofile(None)
        assert seen == ['call', 'return'] and candidate.native_calls == 0
    finally:
        candidate.close()


@pytest.mark.parametrize('mode,mask', [(0x01000000, 0x03000000), (0x02000000, 0x03000000),
                                      (0x03000000, 0x03000000), (0x100, 0x300),
                                      (0x200, 0x300), (0x300, 0x300)])
def test_constant_arithmetic_obeys_callers_denormal_and_rounding_modes(mode, mask):
    import os
    import subprocess
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    script = '''import ctypes,struct,sys
ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(),0x4000)
from test_ir_frameless_float_expression import prepare

def mul(a):return a*1.0
def sub(a):return a-0.0
def div(a):return a/1.0
def add(a):return a+0.0
pairs=[(source,*prepare(source)) for source in (mul,sub,div,add)]
control=ctypes.CDLL('ucrtbase')._controlfp_s
control.argtypes=[ctypes.POINTER(ctypes.c_uint),ctypes.c_uint,ctypes.c_uint]
control.restype=ctypes.c_int
prior=ctypes.c_uint();current=ctypes.c_uint()
assert control(ctypes.byref(prior),0,0)==0
values=[struct.unpack('!d',struct.pack('!Q',word))[0] for word in
        (0,0x8000000000000000,1,0x8000000000000001,0x000fffffffffffff,0x0010000000000000,
         0x3ff0000000000001,0xbff0000000000001)]
try:
 for source,function,candidate in pairs:candidate.install()
 assert control(ctypes.byref(current),int(sys.argv[1]),int(sys.argv[2]))==0
 for source,function,candidate in pairs:
  for value in values:
   actual=struct.pack('!d',function(value));expected=struct.pack('!d',source(value))
   assert actual==expected,(source.__name__,sys.argv[1:],struct.pack('!d',value).hex(),actual.hex(),expected.hex())
finally:
 assert control(ctypes.byref(current),prior.value,0x03000300)==0
 for source,function,candidate in pairs:candidate.close()
print('process-local-fp-exact')
'''
    result = subprocess.run([sys.executable, '-P', '-c', script, str(mode), str(mask)],
                            capture_output=True, text=True, timeout=60,
                            creationflags=0x08004000,
                            env=dict(os.environ, PYTHON_JIT='1', PYTHONPATH=';'.join(
                                str(path) for path in (root/'src', root, root/'tests'))))
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'process-local-fp-exact' in result.stdout
