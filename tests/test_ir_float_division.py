"""Strict float division extends the existing optional numeric_ops provider."""
import random
import struct
import sys

import pytest
from test_ir_existing_frame import frame_entry


def divide(left, right):
    return left / right


def prepare(function=divide, provider=None):
    from recompyler.ir.numeric_ops import FloatOps
    return frame_entry(function, lowering_options={
        'numeric_ops': FloatOps() if provider is None else provider})


def bits(value):
    return struct.pack('!d', value)


def test_float_provider_emits_strict_division_on_the_same_interface():
    from recompyler.ir.numeric_ops import FloatOps
    provider = FloatOps()
    entry, lowered, status = prepare(provider=provider)
    assert entry(3.0, 2.0) == 1.5 and status.value == 1
    assert provider in lowered.execution_owner.providers
    text = str(lowered.module)
    assert 'constrained.fdiv.f64' in text
    assert ' fast ' not in text and 'contract ' not in text


def test_division_fast_lane_rejects_zero_nonfinite_and_dynamic_operands():
    from llvmlite import ir
    from recompyler.ir.numeric_ops import FloatOps
    class Sentinel(FloatOps):
        def emit_binary(self, builder, oparg, left, right, generic):
            def miss():
                box = self.symbols.declare(builder.module, 'PyLong_FromLongLong',
                                           left.type, [ir.IntType(64)])
                return builder.call(box, [ir.Constant(ir.IntType(64), 999)])
            return super().emit_binary(builder, oparg, left, right, miss)
    entry, _, _ = prepare(provider=Sentinel())
    assert type(entry(3.0, 2.0)) is float and entry(3.0, 2.0) == 1.5
    assert bits(entry(-0.0, 2.0)) == bits(-0.0)
    for left, right in ((1.0, 0.0), (1.0, -0.0), (float('inf'), 2.0),
                        (1.0, float('nan')), (1.0, 5e-324), (1, 2), (1.0, 2), (True, 2.0)):
        assert entry(left, right) == 999
    class Value(float):
        pass
    assert entry(Value(1), 2.0) == 999


def test_division_matches_bits_across_extremes_payloads_and_finite_words():
    entry, _, _ = prepare()
    values = [0.0, -0.0, 1.0, -1.0, 5e-324, -5e-324,
              sys.float_info.min, sys.float_info.max,
              float('inf'), float('-inf')]
    values += [struct.unpack('!d', struct.pack('!Q', word))[0] for word in
               (0x7ff8000000000001, 0xfff8000000004321, 0x7ff0000000000011)]
    rng = random.Random(17155)
    pairs = [(left, right) for left in values for right in values if right != 0]
    pairs += [(struct.unpack('!d', struct.pack('!Q', rng.getrandbits(64)))[0],
               struct.unpack('!d', struct.pack('!Q', rng.getrandbits(64)))[0])
              for _ in range(1000)]
    for left, right in pairs:
        if right == 0:
            continue
        expected = divide(left, right)
        actual = entry(left, right)
        assert type(actual) is float and bits(actual) == bits(expected)


@pytest.mark.parametrize('denominator', [0.0, -0.0])
def test_zero_division_uses_original_error_pc_without_replaying_effects(denominator):
    events = []
    def target(left, right):
        events.append('before')
        result = left / right
        events.append('after')
        return result
    entry, _, _ = prepare(target)
    with pytest.raises(ZeroDivisionError) as source:
        target(2.0, denominator)
    events.clear()
    with pytest.raises(ZeroDivisionError) as native:
        entry(2.0, denominator)
    assert str(native.value) == str(source.value) and events == ['before']
    def source_sites(error):
        trace = error.__traceback__
        result = []
        while trace:
            if trace.tb_frame.f_code is target.__code__:
                result.append((trace.tb_lineno, trace.tb_lasti,
                               trace.tb_frame.f_locals['right']))
            trace = trace.tb_next
        return result
    assert source_sites(native.value) == source_sites(source.value)


def test_float_subclass_dispatch_observes_original_frame_once():
    seen = []
    class Right(float):
        def __rtruediv__(self, left):
            frame = sys._getframe(1)
            seen.append((frame.f_code, frame.f_lasti, frame.f_locals['right'] is self))
            return ('reflected', left)
    right = Right(2)
    expected = divide(1.0, right)
    source = seen.pop()
    entry, _, _ = prepare()
    assert entry(1.0, right) == expected and seen == [source]


def test_legacy_numeric_provider_is_not_called_at_new_division_sites():
    from recompyler.ir.numeric_ops import TaggedIntOps
    class Legacy(TaggedIntOps):
        def emit_binary(self, *args):
            raise AssertionError('new operation sent to a legacy provider')
    entry, _, _ = prepare(provider=Legacy())
    assert entry(3.0, 2.0) == 1.5 and entry(3, 2) == 1.5


@pytest.mark.parametrize('capability', [None, [11], (True,), (13,), ('11',)])
def test_malformed_operation_capability_rejects_before_emission(capability):
    from recompyler.ir.numeric_ops import TaggedIntOps
    class Invalid(TaggedIntOps):
        binary_opargs = capability
    with pytest.raises(TypeError, match='numeric_ops.*binary_opargs'):
        prepare(provider=Invalid())

def dll_divide(left, right):
    for index in range(3):
        pass
    return left / right


@pytest.fixture(scope='module')
def division_dll(tmp_path_factory):
    from recompyler.ir import build
    from recompyler.ir.lower_llvm import lower
    from recompyler.ir.numeric_ops import FloatOps
    from recompyler.libraries.native_dll import build_native_dll
    path = tmp_path_factory.mktemp('division-dll') / 'division.dll'
    body = lower(build(dll_divide), frame_entry=True, numeric_ops=FloatOps())
    build_native_dll({'divide': (dll_divide, body)}, path, counted=True)
    return path


def test_division_dll_runs_fresh_without_compiler_or_numpy(division_dll):
    import os
    from pathlib import Path
    import subprocess
    root = Path(__file__).resolve().parents[1] / 'src'
    script = '''import ctypes,struct,sys
ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(),0x4000)
sys.path.insert(0,sys.argv[1])
def dll_divide(left, right):
    for index in range(3):
        pass
    return left / right
class Block:
 def find_spec(self,name,path=None,target=None):
  assert name.split('.')[0] not in ('llvmlite','numba','numpy','setuptools'),name
  assert name not in ('recompyler.ir','recompyler.heap','recompyler.lift'),name
sys.meta_path.insert(0,Block())
def audit(event,args):assert event!='compile',event
sys.addaudithook(audit)
from recompyler import _rploader
try:dll_divide(1.0,-0.0)
except ZeroDivisionError as error:expected_error=str(error)
else:raise AssertionError('source zero division did not raise')
handle=_rploader.attach(dll_divide,sys.argv[2],'divide')
assert handle is not None and handle.active
library=ctypes.WinDLL(sys.argv[2]);hits=library.Recompyler_EntryHits
hits.argtypes=[ctypes.c_size_t];hits.restype=ctypes.c_uint64
before=hits(0)
for left,right in ((3.0,2.0),(-0.0,2.0),(5e-324,sys.float_info.max),
                   (sys.float_info.max,5e-324),(1.0,float('inf'))):
 expected=left/right;actual=dll_divide(left,right)
 assert type(actual) is float and struct.pack('!d',actual)==struct.pack('!d',expected)
assert hits(0)==before+5
try:dll_divide(1.0,-0.0)
except ZeroDivisionError as error:assert str(error)==expected_error
else:raise AssertionError('zero division did not raise')
handle.close()
assert 'recompyler.ir' not in sys.modules
print('division-linked-exact')
'''
    result = subprocess.run([sys.executable, '-S', '-P', '-c', script,
                             str(root), str(division_dll)],
                            capture_output=True, text=True, timeout=60,
                            creationflags=0x08004000,
                            env=dict(os.environ, PYTHON_JIT='1'))
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'division-linked-exact' in result.stdout

@pytest.mark.parametrize('mode', [0x02000000, 0x01000000, 0x03000000])
def test_process_local_denormal_modes_match_cpython(mode):
    # Floating-point modes belong to this test child only; restore even on RED.
    import os
    from pathlib import Path
    import subprocess
    root = Path(__file__).resolve().parents[1]
    script = '''import ctypes,struct,sys
ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(),0x4000)
from test_ir_float_division import prepare,divide
entry,_,_=prepare()
control=ctypes.CDLL('ucrtbase')._controlfp_s
control.argtypes=[ctypes.POINTER(ctypes.c_uint),ctypes.c_uint,ctypes.c_uint]
control.restype=ctypes.c_int
prior=ctypes.c_uint();current=ctypes.c_uint()
assert control(ctypes.byref(prior),0,0)==0
values=[struct.unpack('!d',struct.pack('!Q',word))[0] for word in
        (1,0x8000000000000001,0x000fffffffffffff,0x0010000000000000)]
def outcome(function,left,right):
 try:
  result=function(left,right)
  return type(result).__name__,struct.pack('!d',result).hex()
 except Exception as error:return type(error).__name__,str(error)
try:
 assert control(ctypes.byref(current),int(sys.argv[1]),0x03000000)==0
 for value in values:
  actual=outcome(entry,1.0,value);expected=outcome(divide,1.0,value)
  assert actual==expected,(sys.argv[1],struct.pack('!d',value).hex(),actual,expected)
  actual=outcome(entry,value,2.0);expected=outcome(divide,value,2.0)
  assert actual==expected,(sys.argv[1],struct.pack('!d',value).hex(),actual,expected)
finally:
 assert control(ctypes.byref(current),prior.value,0x03000000)==0
print('denormal-mode-exact')
'''
    result = subprocess.run([sys.executable, '-P', '-c', script, str(mode)],
                            capture_output=True, text=True, timeout=60,
                            creationflags=0x08004000,
                            env=dict(os.environ, PYTHON_JIT='1', PYTHONPATH=';'.join(
                                str(path) for path in (root/'src',root,root/'tests'))))
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'denormal-mode-exact' in result.stdout

def test_inplace_division_keeps_original_dispatch_outside_numeric_provider():
    from recompyler.ir.numeric_ops import FloatOps
    class NoBinary(FloatOps):
        def emit_binary(self, *args):
            raise AssertionError('in-place dispatch reached numeric provider')
    seen = []
    class Value:
        def __itruediv__(self, right):
            seen.append(right)
            return self
    def target(left, right):
        left /= right
        return left
    entry, _, _ = prepare(target, NoBinary())
    value = Value()
    assert entry(value, 2.0) is value and seen == [2.0]
