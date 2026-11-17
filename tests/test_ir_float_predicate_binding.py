"""Bind the IEEE theorem to current ordered raw-double SSA, never boxed types."""
import struct

import pytest
from llvmlite import ir

from recompyler.ir import float_ruleproof as proofs
from recompyler.ir.ruleproof import ProofFailure


def expression(kind=None, literal=.01, *, provider=False):
    kind = kind or ir.DoubleType()
    module = ir.Module(name='squared_sum')
    function = ir.Function(module, ir.FunctionType(kind, [kind, kind]), 'denominator')
    builder = ir.IRBuilder(function.append_basic_block('entry'))
    x, y = function.args
    if provider:
        from recompyler.ir.numeric_ops import FloatOps
        numeric = FloatOps()
        miss = function.append_basic_block('miss')
        def emit(code, left, right):
            return numeric.emit_unboxed_binary(builder, code, left, right, miss)
    else:
        def emit(code, left, right):return {0: builder.fadd, 5: builder.fmul}[code](left, right)
    left = emit(5, x, x)
    right = emit(5, y, y)
    total = emit(0, left, right)
    constant = ir.Constant(kind, literal)
    result = emit(0, total, constant)
    return module, function, (result, total, left, right, x, y, constant)


def test_binding_covers_current_value_identity_and_cached_theorem():
    module, function, values = expression()
    root, _, _, _, x, y, _ = values
    witness = proofs.bind_squared_sum_nonzero(root)
    assert witness.value is root and witness.inputs == (x, y)
    assert witness.predicate.predicate_only
    assert witness.predicate.constant_bits == struct.unpack('>Q', struct.pack('>d', .01))[0]
    assert witness.matches(root)
    other = expression()[2][0]
    assert not witness.matches(other)
    assert witness.predicate is proofs.prove_squared_sum_nonzero(witness.predicate.constant_bits)


def test_binding_consumes_same_floatops_raw_ssa_without_boxing_or_ir_mutation():
    module, function, values = expression(provider=True)
    before = str(module)
    witness = proofs.bind_squared_sum_nonzero(values[0])
    assert witness.matches(values[0]) and str(module) == before
    assert 'PyFloat_FromDouble' not in before
    calls = [node for block in function.blocks for node in block.instructions
             if isinstance(node, ir.instructions.CallInstr)]
    assert [node.callee.name for node in calls] == [
        'llvm.experimental.constrained.fmul.f64',
        'llvm.experimental.constrained.fmul.f64',
        'llvm.experimental.constrained.fadd.f64',
        'llvm.experimental.constrained.fadd.f64',
    ]
    assert len({value.parent for value in values[:4]}) == 4


@pytest.mark.parametrize('mutation', ['different-square', 'association', 'literal-first',
    'subtraction', 'fast-root', 'fast-square', 'metadata', 'cross-function'])
def test_nonmatching_expression_cannot_request_a_theorem(mutation, monkeypatch):
    module, function, values = expression()
    root, total, left, right, x, y, literal = values
    if mutation == 'different-square':left.operands = (x, y)
    elif mutation == 'association':
        total.operands = (right, literal)
        root.operands = (left, total)
    elif mutation == 'literal-first':root.operands = (literal, total)
    elif mutation == 'subtraction':total.opname = 'fsub'
    elif mutation == 'fast-root':root.flags.append('fast')
    elif mutation == 'fast-square':left.flags.append('nsz')
    elif mutation == 'metadata':root.metadata['fpmath'] = module.add_metadata([ir.Constant(ir.FloatType(), 1.0)])
    elif mutation == 'cross-function':
        other = ir.Function(module, function.function_type, 'other')
        left.operands = (other.args[0], other.args[0])
    def forbidden(*args, **kwargs):raise AssertionError('unmatched expression reached solver')
    monkeypatch.setattr(proofs, 'prove_squared_sum_nonzero', forbidden)
    with pytest.raises(ProofFailure):proofs.bind_squared_sum_nonzero(root)


@pytest.mark.parametrize('kind', [ir.FloatType(), ir.IntType(64)])
def test_other_representations_cannot_assert_binary64(kind):
    # The shape alone never establishes the representation.
    _, _, values = expression(kind)
    with pytest.raises(ProofFailure):proofs.bind_squared_sum_nonzero(values[0])


@pytest.mark.parametrize('literal', [0.0, -0.0, -.01, float('inf'), float('nan')])
def test_bad_literal_is_refused_before_binding(literal):
    with pytest.raises(ProofFailure):proofs.bind_squared_sum_nonzero(expression(literal=literal)[2][0])


@pytest.mark.parametrize('mutation', ['operand', 'flag', 'literal', 'function-attributes'])
def test_binding_revalidation_detects_live_mutation_without_solver(mutation, monkeypatch):
    _, function, values = expression()
    root, total, left, right, x, y, literal = values
    witness = proofs.bind_squared_sum_nonzero(root)
    if mutation == 'operand':left.operands = (y, y)
    elif mutation == 'flag':total.flags.append('reassoc')
    elif mutation == 'literal':literal.constant = .02
    elif mutation == 'function-attributes':function.attributes.add('nounwind')
    def forbidden(*args, **kwargs):raise AssertionError('revalidation reached solver')
    monkeypatch.setattr(proofs, 'prove_squared_sum_nonzero', forbidden)
    assert not witness.matches(root)


def test_subnormal_literal_binding_remains_explicitly_ieee_conditional():
    _, _, values = expression(literal=2**-1074)
    witness = proofs.bind_squared_sum_nonzero(values[0])
    assert witness.predicate.constant_bits == 1 and witness.predicate.predicate_only
    assert witness.requires_ieee_subnormals


def test_undefined_raw_operands_do_not_earn_a_predicate():
    _, _, values = expression()
    root, _, left, _, _, _, _ = values
    undefined = ir.Constant(ir.DoubleType(), ir.Undefined)
    left.operands = (undefined, undefined)
    with pytest.raises(ProofFailure):proofs.bind_squared_sum_nonzero(root)


def constrained_expression():
    module = ir.Module(name='strict_squared_sum')
    double = ir.DoubleType()
    function = ir.Function(module, ir.FunctionType(double, [double, double]), 'denominator')
    builder = ir.IRBuilder(function.append_basic_block('entry'))
    def emit(name, left, right):
        name = 'llvm.experimental.constrained.' + name + '.f64'
        intrinsic = module.globals.get(name)
        if intrinsic is None:
            intrinsic = ir.Function(module, ir.FunctionType(double,
                [double, double, ir.MetaDataType(), ir.MetaDataType()]), name)
        return builder.call(intrinsic, [left, right,
            ir.MetaDataString(module, 'round.dynamic'),
            ir.MetaDataString(module, 'fpexcept.strict')])
    x, y = function.args
    left, right = emit('fmul', x, x), emit('fmul', y, y)
    total = emit('fadd', left, right)
    literal = ir.Constant(double, .01)
    root = emit('fadd', total, literal)
    return module, function, (root, total, left, right, x, y, literal)


def test_constrained_contract_uses_same_binding_and_no_ir_mutation():
    from llvmlite import binding
    module, function, values = constrained_expression()
    root = values[0]
    before = str(module)
    witness = proofs.bind_squared_sum_nonzero(root)
    assert witness.matches(root) and witness.predicate.normal_if_finite
    assert str(module) == before
    assert witness.inputs == values[4:6]
    builder = ir.IRBuilder(function.entry_basic_block)
    builder.position_at_end(function.entry_basic_block)
    builder.ret(root)
    binding.parse_assembly(str(module)).verify()
    assert witness.matches(root)


@pytest.mark.parametrize('mutation', ['rounding', 'exceptions', 'callee-name',
    'fastmath', 'call-attribute', 'callee-attribute', 'different-square', 'foreign-callee'])
def test_constrained_stale_contract_never_matches(mutation, monkeypatch):
    module, function, values = constrained_expression()
    root, _, left, _, x, y, _ = values
    witness = proofs.bind_squared_sum_nonzero(root)
    if mutation == 'rounding':root.args[2].string = 'round.tonearest'
    elif mutation == 'exceptions':root.args[3].string = 'fpexcept.ignore'
    elif mutation == 'callee-name':root.callee.name = 'application_function'
    elif mutation == 'fastmath':root.fastmath.add('nnan')
    elif mutation == 'call-attribute':root.attributes.add('readnone')
    elif mutation == 'callee-attribute':root.callee.attributes.add('readnone')
    elif mutation == 'different-square':left.operands[2] = y
    elif mutation == 'foreign-callee':
        other = ir.Module()
        root.operands[0] = ir.Function(other, root.callee.function_type, root.callee.name)
    def forbidden(*args, **kwargs):raise AssertionError('unmatched intrinsic reached solver')
    monkeypatch.setattr(proofs, 'prove_squared_sum_nonzero', forbidden)
    assert not witness.matches(root)
    with pytest.raises(ProofFailure):proofs.bind_squared_sum_nonzero(root)
