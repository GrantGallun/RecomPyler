"""Z3 certificates for ordered IEEE binary64 zero/lower-bound predicates.

The rule only licenses removing a division-by-zero check for the expression
((x*x)+(y*y))+c, and proves a lower bound of c for non-NaN results.
Normal positive c proves a normal result only after a separate finite guard.
It never licenses replacing arithmetic, boxing, NaN payloads,
exceptions, owner retirement or floating environment effects. A comparison
needs its own effect witness before erasure; this is a Boolean-value proof.
The backend must
prove exact binary64 operations, same-SSA squares, original association, and
literal bits; bind its graph/PC/SSA/ABI/options separately. FTZ/DAZ must not
replace IEEE subnormal semantics. Compiler/offline use only, never runtime.
Proof-front-end structure adapted from PyPy ruleopt/proof.py via ruleproof.py.
Floating-point lemmas are original.
Copyright (c) the PyPy authors (see reference/pypy/LICENSE).
The MIT License
Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:
The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.
"""
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
import marshal
from .ruleproof import ProofFailure


@dataclass(frozen=True)
class ProvedFloatPredicate:
    constant_bits: int
    roundings: tuple
    queries: int
    solver_version: str
    digest: str
    predicate_only: bool = True
    lower_bound_bits: int | None = None

    @property
    def normal_if_finite(self):
        """Positive normal lower bound; never a proof that the result is finite."""
        return (self.lower_bound_bits is not None
                and 0x0010000000000000 <= self.lower_bound_bits < 0x7ff0000000000000)


@lru_cache(maxsize=256, typed=True)
def prove_squared_sum_nonzero(constant_bits, *, timeout_ms=2000):
    """All inputs, including NaN/Inf; 15 timeout-bounded solver queries.

    Three compositional lemmas for each rounding mode avoid a monolithic FP
    bit-blast. Counterexample/unknown/missing solver refuses the certificate.
    No numerical measurement or observed type/value is a premise.
    """
    if (type(constant_bits) is not int or not 0 < constant_bits < 0x7ff0000000000000
            or type(timeout_ms) is not int or timeout_ms <= 0):
        raise ProofFailure('positive finite binary64 literal and timeout required')
    try:import z3
    except ImportError as error:raise ProofFailure('z3-solver required for float predicates') from error
    kind = z3.Float64()
    x, y = z3.FPs('float_rule_x float_rule_y', kind)
    zero = z3.fpBVToFP(z3.BitVecVal(0, 64), kind)
    literal = z3.fpBVToFP(z3.BitVecVal(constant_bits, 64), kind)
    good = lambda v: z3.Or(z3.fpIsNaN(v), z3.fpGEQ(v, zero))
    modes = (('RNE', z3.RNE()), ('RNA', z3.RNA()), ('RTP', z3.RTP()),
             ('RTN', z3.RTN()), ('RTZ', z3.RTZ()))
    for name, rounding in modes:
        added = z3.fpAdd(rounding, x, literal)
        lemmas = (
            (z3.BoolVal(True), good(z3.fpMul(rounding, x, x))),
            (z3.And(good(x), good(y)), good(z3.fpAdd(rounding, x, y))),
            (good(x), z3.And(z3.Not(z3.fpEQ(added, zero)),
                             z3.Or(z3.fpIsNaN(added), z3.fpGEQ(added, literal)))),
        )
        for premise, conclusion in lemmas:
            # Zero is an explicit witness for every premise, preventing vacuity.
            witness = z3.simplify(z3.substitute(premise, (x, zero), (y, zero)))
            if not z3.is_true(witness):raise ProofFailure('float premise has no zero witness')
            solver = z3.Solver();solver.set(timeout=timeout_ms)
            solver.add(premise, z3.Not(conclusion))
            verdict = solver.check()
            if verdict == z3.sat:raise ProofFailure('float predicate counterexample: ' + str(solver.model()))
            if verdict != z3.unsat:raise ProofFailure('float predicate unknown: ' + solver.reason_unknown())
    roundings = tuple(name for name, _ in modes)
    version = z3.get_version_string()
    payload = ('ordered-squares-positive-lower-bound-v2', constant_bits, roundings, version, 'predicate-only')
    return ProvedFloatPredicate(constant_bits, roundings, 15, version,
                                sha256(marshal.dumps(payload)).hexdigest(),
                                lower_bound_bits=constant_bits)


def _squared_sum_parts(value):
    """Inspect four current instructions; no IR traversal, mutation or solver."""
    import struct
    from llvmlite import ir
    double = ir.DoubleType()
    bindings = []
    def operands(node, name):
        if type(node) is ir.instructions.Instruction and node.opname == name:
            args = node.operands
        elif type(node) is ir.instructions.CallInstr:
            callee = node.callee
            args = node.args
            signature = ir.FunctionType(double,
                [double, double, ir.MetaDataType(), ir.MetaDataType()])
            if (type(callee) is not ir.Function
                    or callee.name != 'llvm.experimental.constrained.' + name + '.f64'
                    or callee.module is not node.function.module
                    or not callee.is_declaration or callee.function_type != signature
                    or callee.attributes or node.fastmath or node.attributes
                    or node.arg_attributes or node.cconv or node.tail or len(args) != 4):
                raise ProofFailure('strict constrained binary64 intrinsic required')
            rounding, exceptions = args[2:]
            if (type(rounding) is not ir.MetaDataString or rounding.string != 'round.dynamic'
                    or type(exceptions) is not ir.MetaDataString or exceptions.string != 'fpexcept.strict'
                    or rounding.parent is not callee.module or exceptions.parent is not callee.module):
                raise ProofFailure('dynamic rounding and strict exception metadata required')
            bindings.extend((callee, rounding, exceptions))
            args = args[:2]
        else:raise ProofFailure('ordered strict binary64 squared sum required')
        if (node.type != double or node.flags or node.metadata or len(args) != 2
                or any(operand.type != double for operand in args)):
            raise ProofFailure('ordered strict binary64 squared sum required')
        return args
    total, literal = operands(value, 'fadd')
    left, right = operands(total, 'fadd')
    x, x_again = operands(left, 'fmul')
    y, y_again = operands(right, 'fmul')
    if x is not x_again or y is not y_again:
        raise ProofFailure('square operands must be the same SSA value')
    function = value.function
    if any(node.function is not function for node in (total, left, right)):
        raise ProofFailure('squared sum crosses LLVM functions')
    for operand in (x, y):
        if isinstance(operand, ir.instructions.Instruction):
            valid = operand.function is function
        elif type(operand) is ir.Argument:
            valid = operand.parent is function
        else:
            valid = type(operand) is ir.Constant and type(operand.constant) in (int, float)
        if not valid:raise ProofFailure('defined same-function binary64 inputs required')
    if type(literal) is not ir.Constant or type(literal.constant) is not float:
        raise ProofFailure('literal binary64 bits required')
    bits = struct.unpack('>Q', struct.pack('>d', literal.constant))[0]
    if not 0 < bits < 0x7ff0000000000000:
        raise ProofFailure('positive finite binary64 literal required')
    return (value, total, left, right, x, y, literal, *bindings, function), bits


@dataclass(frozen=True, eq=False)
class SquaredSumBinding:
    """Compiler-only SSA witness, conditional on strict IEEE execution.

    This binds only the nonzero/lower-bound predicates on this value. The caller
    still verifies the LLVM module, source/PC/SSA mapping, exact-float origins,
    IEEE subnormal mode, target options, and comparison/fenv effects before any
    guard change. It grants no finite result, division or owner witness;
    normal_if_finite requires the caller to retain a separate finite guard.
    Keep it offline and recheck matches immediately before use, after IR edits.
    """
    predicate: ProvedFloatPredicate
    _values: tuple
    _function_attributes: frozenset
    requires_ieee_subnormals: bool = True

    @property
    def value(self):return self._values[0]

    @property
    def inputs(self):return self._values[4:6]

    def matches(self, value):
        """Revalidate identities, bits, flags and attributes without a solver."""
        if value is not self.value:return False
        try:values, bits = _squared_sum_parts(value)
        except ProofFailure:return False
        return (all(a is b for a, b in zip(values, self._values))
                and bits == self.predicate.constant_bits
                and frozenset(values[-1].attributes) == self._function_attributes)


def bind_squared_sum_nonzero(value):
    """Bind the existing Z3 theorem to ((x*x)+(y*y))+c in emitted LLVM SSA.

    Accepts ordinary IEEE operations or the strict constrained FloatOps lane.
    No boxed-type/profile inference,
    new IR kind, provider or emitted instruction. Four-instruction inspection
    plus function-attribute snapshot; the existing constant-key proof is cached.
    No source operations, comparisons or guards are removed by this API.
    """
    values, bits = _squared_sum_parts(value)
    return SquaredSumBinding(prove_squared_sum_nonzero(bits), values,
                             frozenset(values[-1].attributes))
