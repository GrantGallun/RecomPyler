"""The raw-region handoff reuses FloatOps and never invents a source replay."""
import ctypes
import math
import random
import struct

import pytest
from llvmlite import binding, ir


def bits(value):
    return struct.pack('!d', value)


@pytest.fixture(scope='module')
def chain():
    from recompyler.ir.numeric_ops import FloatOps
    provider = FloatOps()
    module = ir.Module(name='raw_float_chain')
    binding.initialize_native_target()
    binding.initialize_native_asmprinter()
    module.triple = binding.get_process_triple()
    double = ir.DoubleType()
    status = ir.IntType(32)
    function = ir.Function(module, ir.FunctionType(status,
                           [double, double, double, double.as_pointer()]), 'chain')
    left, right, factor, output = function.args
    builder = ir.IRBuilder(function.append_basic_block('entry'))
    def stage(oparg, left, right, number):
        miss = function.append_basic_block('miss_' + str(number))
        value = provider.emit_unboxed_binary(builder, oparg, left, right, miss)
        hot = builder.block
        builder.position_at_end(miss)
        builder.store(left, output)
        builder.store(right, builder.gep(output, [ir.Constant(status, 1)]))
        builder.ret(ir.Constant(status, number))
        builder.position_at_end(hot)
        return value
    value = stage(0, left, right, 1)
    value = stage(5, value, factor, 2)
    value = stage(11, value, right, 3)
    builder.store(value, output)
    builder.ret(ir.Constant(status, 0))
    machine = binding.Target.from_default_triple().create_target_machine(opt=3)
    native = binding.parse_assembly(str(module))
    native.verify()
    from recompyler.ir.llvm_semantics import optimize_module
    optimize_module(native, machine)
    engine = binding.create_mcjit_compiler(binding.parse_assembly(''), machine)
    engine.add_module(native)
    engine.finalize_object()
    address = engine.get_function_address('chain')
    call = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_double, ctypes.c_double,
                           ctypes.c_double, ctypes.POINTER(ctypes.c_double))(address)
    def invoke(left, right, factor):
        output = (ctypes.c_double * 2)()
        result = call(left, right, factor, output)
        return result, tuple(output)
    return invoke, module, engine, native


def test_raw_chain_has_no_boxing_or_api_calls_and_keeps_strict_operation_order(chain):
    invoke, module, _, native = chain
    assert invoke(1.25, 2.5, -3.0) == (0, (-4.5, 0.0))
    text = str(module)
    assert all(operation in text for operation in ('constrained.fadd.f64', 'constrained.fmul.f64', 'constrained.fdiv.f64'))
    assert 'PyFloat_FromDouble' not in str(native)
    assert all('llvm.experimental.constrained.' in line for line in text.splitlines() if ' call ' in line)
    assert ' fast ' not in text and 'contract ' not in text
    rng = random.Random(17157)
    for _ in range(1000):
        values = [rng.uniform(-1e40, 1e40) for _ in range(3)]
        left, right, factor = values
        status, result = invoke(*values)
        assert status == 0 and bits(result[0]) == bits(((left + right) * factor) / right)


@pytest.mark.parametrize('values,site,operands', [
    ((float('inf'), 2.0, 3.0), 1, (float('inf'), 2.0)),
    ((1e308, 1e308, 3.0), 2, (float('inf'), 3.0)),
    ((1.0, 1.0, float('inf')), 2, (2.0, float('inf'))),
    ((1.0, 1.0, 1e308), 3, (float('inf'), 1.0)),
    ((1.0, -0.0, 3.0), 3, (3.0, -0.0)),
    ((1.0, 5e-324, 3.0), 3, (3.0, 5e-324)),
])
def test_each_miss_exposes_current_operands_at_that_operation(chain, values, site, operands):
    status, actual = chain[0](*values)
    assert status == site
    assert [bits(value) for value in actual] == [bits(value) for value in operands]


@pytest.mark.parametrize('oparg', [13, 24, True, 'add'])
def test_raw_emitter_rejects_unsupported_or_inplace_operations(oparg):
    from recompyler.ir.numeric_ops import FloatOps
    module = ir.Module()
    double = ir.DoubleType()
    function = ir.Function(module, ir.FunctionType(double, [double, double]), 'invalid')
    builder = ir.IRBuilder(function.append_basic_block('entry'))
    miss = function.append_basic_block('miss')
    with pytest.raises(ValueError, match='binary'):
        FloatOps().emit_unboxed_binary(builder, oparg, *function.args, miss)
    assert not list(builder.block.instructions)
