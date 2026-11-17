"""Only normalized CPython API results carry LLVM range facts."""
import ctypes
import weakref

import pytest
from llvmlite import binding, ir

from recompyler.ir.symbols import CPythonSymbols


RANGES = {
    'PyType_IsSubtype': (0, 2),
    'Py_Is': (0, 2),
    'Py_IsNone': (0, 2),
    'Py_IsTrue': (0, 2),
    'Py_IsFalse': (0, 2),
    'PyDict_GetItemRef': (-1, 2),
    'PyDict_Contains': (-1, 2),
    'PySet_Contains': (-1, 2),
}


def prototype(name):
    pointer = ir.IntType(8).as_pointer()
    count = 1 if name in {'Py_IsNone', 'Py_IsTrue', 'Py_IsFalse', 'PyObject_IsTrue', 'PyObject_Not'} else 2
    arguments = [pointer] * count
    if name == 'PyDict_GetItemRef': arguments.append(pointer.as_pointer())
    if name == 'PyObject_RichCompareBool': arguments.append(ir.IntType(32))
    return ir.FunctionType(ir.IntType(32), arguments)


def probe(name):
    module = ir.Module(name='normalized_result')
    signature = prototype(name)
    function = ir.Function(module, signature, 'probe')
    builder = ir.IRBuilder(function.append_basic_block('entry'))
    symbols = CPythonSymbols()
    result = symbols.call(builder, name, ir.IntType(32), list(function.args))
    return module, builder, result


@pytest.mark.parametrize('name,expected', RANGES.items())
def test_normalized_api_call_has_exact_signed_range(name, expected):
    module, builder, result = probe(name)
    builder.ret(result)
    assert tuple(item.constant for item in result.metadata['range'].operands) == expected
    binding.parse_assembly(str(module)).verify()


@pytest.mark.parametrize('name', ['PyObject_IsTrue', 'PyObject_Not', 'PyObject_RichCompareBool', 'PySequence_Contains'])
def test_protocol_result_is_not_assumed_to_be_normalized(name):
    module, builder, result = probe(name)
    builder.ret(result)
    assert 'range' not in result.metadata
    binding.parse_assembly(str(module)).verify()


def test_unknown_runtime_helper_and_non_c_int_results_keep_no_range():
    from recompyler.ir.llvm_semantics import annotate_call
    module = ir.Module()
    function = ir.Function(module, ir.FunctionType(ir.IntType(64), []), 'probe')
    builder = ir.IRBuilder(function.append_basic_block('entry'))
    for name in ['rc_structure_contains', 'PyDict_Contains']:
        callee = ir.Function(module, ir.FunctionType(ir.IntType(64), []), name)
        result = annotate_call(builder.call(callee, []))
        assert 'range' not in result.metadata
    builder.ret(result)
    binding.parse_assembly(str(module)).verify()


@pytest.mark.parametrize('name', ['PyType_IsSubtype', 'PyDict_Contains', 'PySet_Contains', 'PyDict_GetItemRef'])
def test_o3_eliminates_impossible_results_and_keeps_real_calls_and_errors(name):
    from recompyler.ir.llvm_semantics import optimize_module
    module, builder, result = probe(name)
    low, high = RANGES[name]
    impossible = builder.or_(builder.icmp_signed('<', result, ir.Constant(result.type, low)),
                             builder.icmp_signed('>=', result, ir.Constant(result.type, high)))
    builder.ret(builder.add(result, builder.select(impossible, ir.Constant(result.type, 100), ir.Constant(result.type, 0))))
    binding.initialize_native_target()
    binding.initialize_native_asmprinter()
    target = binding.Target.from_default_triple().create_target_machine(opt=3)
    native = binding.parse_assembly(str(module))
    optimize_module(native, target)
    text = str(native)
    assert 'icmp' not in text and 'select' not in text, text
    assert 'call i32 @' + name in text, text
    engine = binding.create_mcjit_compiler(native, target)
    engine.finalize_object()
    arguments = [ctypes.py_object] * 2
    if name == 'PyDict_GetItemRef': arguments.append(ctypes.POINTER(ctypes.c_void_p))
    run = ctypes.PYFUNCTYPE(ctypes.c_int, *arguments)(engine.get_function_address('probe'))
    if name == 'PyType_IsSubtype':
        assert run(bool, int) == 1
        assert run(int, str) == 0
        return
    events = []
    class Key:
        def __hash__(self):
            events.append('hash')
            return 43
        def __eq__(self, other):
            events.append('eq')
            return self is other
    class Victim:
        def __del__(self): events.append('finalize')
    victim = Victim()
    reference = weakref.ref(victim, lambda unused: events.append('weakref'))
    key = Key()
    owner = {key: victim} if name != 'PySet_Contains' else {key}
    events.clear()
    if name == 'PyDict_GetItemRef':
        output = ctypes.c_void_p()
        assert run(owner, key, ctypes.byref(output)) == 1
        assert output.value == id(victim)
        close = ctypes.pythonapi.Py_DecRef
        close.argtypes = [ctypes.c_void_p]
        close.restype = None
        close(output)
        assert run(owner, object(), ctypes.byref(output)) == 0 and output.value is None
        with pytest.raises(TypeError, match='unhashable'):
            run(owner, [], ctypes.byref(output))
        assert output.value is None
    else:
        assert run(owner, key) == 1
        assert run(owner, object()) == 0
        with pytest.raises(TypeError, match='unhashable'):
            run(owner, [])
    assert events == ['hash']
    assert reference() is victim
    owner.clear()
    del victim
    assert reference() is None and events == ['hash', 'finalize', 'weakref']


def test_structure_and_common_lowerer_emit_same_api_range_facts():
    from recompyler import _structure_ops_native
    from recompyler.ir import build
    from recompyler.ir.lower_llvm import lower
    from recompyler.ir.structure_lowerings import StructureCalls, select_structure_calls
    def contains(owner, key): return key in owner
    calls = StructureCalls(CPythonSymbols(), _structure_ops_native)
    body = lower(select_structure_calls(build(contains), {'contains'}), structure_calls=calls)
    instructions = [op for fn in body.module.functions for block in fn.blocks for op in block.instructions]
    relevant = [op for op in instructions if op.opname == 'call' and op.callee.name in RANGES]
    assert {op.callee.name for op in relevant} >= {'PyDict_Contains', 'PySet_Contains', 'PyType_IsSubtype'}
    assert all('range' in op.metadata for op in relevant)
    def lookup(owner, key): return owner[key]
    body = lower(select_structure_calls(build(lookup), {'getitem'}), structure_calls=calls)
    relevant = [op for fn in body.module.functions for block in fn.blocks for op in block.instructions
                if op.opname == 'call' and op.callee.name == 'PyDict_GetItemRef']
    assert relevant and all('range' in op.metadata for op in relevant)


def test_same_named_llvm_definition_is_not_a_cpython_api_declaration():
    module = ir.Module()
    signature = prototype('PyDict_Contains')
    replacement = ir.Function(module, signature, 'PyDict_Contains')
    builder = ir.IRBuilder(replacement.append_basic_block('entry'))
    builder.ret(ir.Constant(ir.IntType(32), 7))
    function = ir.Function(module, signature, 'probe')
    builder = ir.IRBuilder(function.append_basic_block('entry'))
    result = CPythonSymbols().call(builder, 'PyDict_Contains', ir.IntType(32), list(function.args))
    builder.ret(result)
    assert 'range' not in result.metadata
    binding.parse_assembly(str(module)).verify()


def test_same_named_indirect_callee_does_not_inherit_export_facts():
    from recompyler.ir.llvm_semantics import annotate_call
    module = ir.Module()
    signature = prototype('PyDict_Contains')
    function = ir.Function(module, ir.FunctionType(ir.IntType(32), [signature.as_pointer(), *signature.args]), 'probe')
    function.args[0].name = 'PyDict_Contains'
    builder = ir.IRBuilder(function.append_basic_block('entry'))
    result = annotate_call(builder.call(function.args[0], list(function.args[1:])))
    builder.ret(result)
    assert 'range' not in result.metadata
    binding.parse_assembly(str(module)).verify()
