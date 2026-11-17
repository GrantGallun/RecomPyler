"""Z3 certificates for an ordered IEEE binary64 zero predicate.

The rule only licenses removing a division-by-zero check for the expression
((x*x)+(y*y))+c. It never licenses replacing arithmetic, boxing, NaN payloads,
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
            (good(x), z3.Not(z3.fpEQ(added, zero))),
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
    payload = ('ordered-squares-positive-nonzero-v1', constant_bits, roundings, version, 'predicate-only')
    return ProvedFloatPredicate(constant_bits, roundings, 15, version,
                                sha256(marshal.dumps(payload)).hexdigest())
