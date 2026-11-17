"""IEEE predicate certificates preserve arithmetic, payload and fenv effects."""
import struct
import pytest
from recompyler.ir.float_ruleproof import prove_squared_sum_nonzero
from recompyler.ir.ruleproof import ProofFailure


def bits(value):return struct.unpack('>Q', struct.pack('>d', value))[0]


def test_positive_literal_certificate_covers_every_ieee_rounding_mode():
    proof = prove_squared_sum_nonzero(bits(.01))
    assert proof.constant_bits == bits(.01)
    assert proof.roundings == ('RNE', 'RNA', 'RTP', 'RTN', 'RTZ')
    assert proof.queries == 15 and len(proof.digest) == 64
    assert proof.solver_version == '5.3.1'
    assert proof.predicate_only


@pytest.mark.parametrize('value', [0.0, -0.0, -.01, float('inf'), float('-inf'), float('nan')])
def test_nonpositive_or_nonfinite_literal_cannot_earn_rule(value):
    with pytest.raises(ProofFailure):prove_squared_sum_nonzero(bits(value))


def test_subnormal_literal_is_proved_under_ieee_not_flush_to_zero():
    assert prove_squared_sum_nonzero(bits(2**-1074)).constant_bits == 1


def test_unavailable_or_unknown_solver_never_approves_rule(monkeypatch):
    import z3
    class Unknown:
        def set(self, **kwargs):pass
        def add(self, *args):pass
        def check(self):return z3.unknown
        def reason_unknown(self):return 'test unknown'
    monkeypatch.setattr(z3, 'Solver', Unknown)
    with pytest.raises(ProofFailure):prove_squared_sum_nonzero(bits(.01), timeout_ms=1)


def test_bad_literal_bits_and_timeout_are_rejected():
    for literal in (True, -1, 1 << 64, '.01'):
        with pytest.raises(ProofFailure):prove_squared_sum_nonzero(literal)
    with pytest.raises(ProofFailure):prove_squared_sum_nonzero(bits(.01), timeout_ms=0)


@pytest.mark.parametrize('value', [.01, 2**-1022, float.fromhex('0x1.fffffffffffffp+1023')])
def test_ordered_sum_certificate_has_normal_lower_bound_but_no_finite_claim(value):
    proof = prove_squared_sum_nonzero(bits(value))
    assert proof.lower_bound_bits == bits(value)
    assert proof.normal_if_finite
    assert proof.predicate_only and proof.queries == 15


def test_subnormal_lower_bound_does_not_prove_normality():
    proof = prove_squared_sum_nonzero(bits(2**-1074))
    assert proof.lower_bound_bits == 1
    assert not proof.normal_if_finite
