"""Closed floating reductions use the existing compensated sum and extrema stencils."""
import os
from pathlib import Path
import sys

import pytest

from recompyler import _stencil_compile as st
from recompyler import _stencil_dependencies as deps
from recompyler.engine import NativeEngine


@pytest.mark.parametrize("op", [st.ST_FSUM_ACC, st.ST_FSUM_FIN, st.ST_FMIN_ACC, st.ST_FMAX_ACC])
def test_paired_state_requires_two_adjacent_scalar_words(op):
    def spec(base, operand):
        b, dst = (0, operand) if op == st.ST_FSUM_FIN else (operand, 0)
        args = ((0, st.ST_ARG_F64_SEQ_RO, 1),)
        return args, 6, [(op, base, b, dst, 0, 0)], 0, 0, ((),) * 8

    assert deps.runtime_dependencies(spec(24, 40), copy_patch=True)
    assert deps.runtime_dependencies(spec(24, 40), standalone=True)
    assert not deps.runtime_dependencies(spec(24, 40), copy_patch=True, standalone=True)
    for base, operand in [(0, 40), (8, 40), (16, 40), (40, 0), (25, 40), (-8, 40),
                          (24, 8), (24, 16), (24, 48), (24, 1), (24, -8)]:
        assert deps.runtime_dependencies(spec(base, operand), copy_patch=True, standalone=True)


def test_compaction_keeps_implicit_compensation_live():
    rows = [
        (st.ST_CONST_F64, 0, 0, 800, 0, 0),
        (st.ST_CONST_F64, 0, 0, 808, 0, 0),
        (st.ST_FSUM_ACC, 800, 8, 0, 0, 0),
        (st.ST_FSUM_FIN, 800, 0, 888, 0, 0),
        (st.ST_RET_F64, 888, 0, 0, 0, 0),
    ]
    args = ((0, st.ST_ARG_F64, 1),)
    assert deps._pack_native_slots(args, rows, (), 4) is None
    _, count, packed, _ = deps._pack_native_slots(args, rows, (), 5)
    hi = packed[0][3]
    assert count == 5 and packed[1][3] == hi + 8
    assert packed[2][1] == packed[3][1] == hi
    assert packed[3][3] == packed[4][1] and packed[3][3] not in (hi, hi + 8)


def test_integer_start_transition_plans():
    def reduce(x):
        values = [x] * 2
        values[1] = -9007199254740992.0
        return sum(values, 9007199254740992)

    # The first int + float rounds before compensation begins.
    assert reduce(1.0) == 0.0
    assert st.compile_print_entry(reduce, (st.ST_ARG_F64,)) is not None


@pytest.fixture
def run(tmp_path):
    exe = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not exe:
        pytest.skip("set RECOMPYLER_TEST_LAUNCHER to a portable launcher")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
               RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    app = tmp_path / "reduce.py"
    with NativeEngine(Path(exe).resolve(), env=env) as engine:
        def invoke(source, args, route, expected):
            app.write_text("import sys\n" + source)
            result = engine.run(app, [repr(x) for x in args], timeout=15)
            assert result.route == route, result
            if expected is ValueError:
                assert result.returncode == 1 and not result.stdout
                assert result.stderr.count(b"ValueError:") == 1
            else:
                assert result.returncode == 0 and not result.stderr
                assert result.stdout == (str(expected) + os.linesep).encode()

        yield invoke


@pytest.mark.parametrize("reduce", [sum, min, max])
def test_float_reductions_match_cpython_bits(run, reduce):
    source = f"""def combine(x, y, z):
    values = [x] * 3
    values[1] = y
    values[2] = z
    return {reduce.__name__}(values)
print(combine(float(sys.argv[1]), float(sys.argv[2]), float(sys.argv[3])).hex())
"""
    big = sys.float_info.max
    triples = [(1.0, 2.0, 3.0), (1e16, 1.0, -1e16), (-0.0, 0.0, -0.0),
               (0.0, -0.0, 0.0), (big, big, -big), (-big, -big, big),
               (5e-324, 5e-324, -5e-324), (1.0, 2.0 ** -53, 2.0 ** -53)]
    for i, values in enumerate(triples):
        route = "child" if i == 0 else "native" if i == 1 else "reused"
        run(source, values, route, reduce(values).hex())


@pytest.mark.parametrize("reduce", [sum, min, max])
def test_computed_nan_and_recovery(run, reduce):
    source = f"""def combine(x):
    values = [1.0] * 2
    values[1] = x*x - x*x
    return {reduce.__name__}(values)
print(combine(float(sys.argv[1])).hex())
"""
    big = sys.float_info.max
    for x, route in [(2.0, "child"), (3.0, "native"),
                     (big, "reused" if reduce is sum else "child"), (4.0, "reused")]:
        run(source, [x], route, reduce([1.0, x*x - x*x]).hex())


@pytest.mark.parametrize("expr,empty", [("min(values)", ValueError), ("max(values)", ValueError),
                                        ("sum(values)", 0), ("sum(values, -0.0)", -0.0)])
def test_empty_inputs_retain_start_type_and_errors(run, expr, empty):
    source = f"""def combine(n):
    values = [1.25] * n
    return {expr}
print(combine(int(sys.argv[1])))
"""
    for n, route in [(1, "child"), (1, "native"), (0, "reused" if type(empty) is float else "child"),
                     (1, "reused")]:
        run(source, [n], route, 1.25 if n else empty)


def test_float_seed_and_integer_conversion_rounding(run):
    source = """def combine(x, seed):
    return sum([x] * 2, seed * seed)
print(combine(int(sys.argv[1]), float(sys.argv[2])).hex())
"""
    edge = 1 << 53
    for x, seed, route in [(1, 1.0, "child"), (edge, 0.5, "native"), (-edge, 0.5, "reused"),
                           (edge + 1, 1.0, "reused"), (-edge - 1, 2.0, "reused"),
                           (3, sys.float_info.max, "reused")]:
        run(source, [x, seed], route, sum([x] * 2, seed * seed).hex())
