"""Native scans preserve Python's reduction order, result type and guards."""
import os
from pathlib import Path

import pytest

from recompyler import _stencil_compile as st
from recompyler.engine import NativeEngine


OPERATIONS = (sum, min, max, any, all)
# Positions are in logical traversal order. Unselected cells contain sentinels.
LAYOUTS = {
    "xs": (3, (0, 1, 2)),
    "xs[1:4]": (5, (1, 2, 3)),
    "xs[::-2]": (5, (4, 2, 0)),
}


@pytest.mark.parametrize("op", OPERATIONS)
@pytest.mark.parametrize("view", LAYOUTS)
@pytest.mark.parametrize("floating", [False, True])
def test_direct_native_scan_without_snapshot(op, view, floating):
    constructor = "tuple([i * 0.25 for i in range(n)])" if floating else "list(range(n))"
    namespace = {}
    exec(f"def scan(n):\n    xs = {constructor}\n    return {op.__name__}({view})", namespace)
    _, _, rows, arrays = st.compile_print_entry(
        namespace["scan"], (st.ST_ARG_I64,), comprehensions=True)
    if view == "xs[::-2]":
        table = st.ST_NATIVE_STRIDED_FLOAT_REDUCTIONS if floating else st.ST_NATIVE_STRIDED_REDUCTIONS
    else:
        table = st.ST_NATIVE_FLOAT_REDUCTIONS if floating else st.ST_NATIVE_REDUCTIONS
    helpers = [row[4] for row in rows if row[0] == st.ST_CALL_HELPER]
    assert len(arrays) == 1
    assert helpers.count(table[op.__name__]) == 1
    assert st.ST_HELPER_LOCAL_COPY not in helpers


@pytest.mark.parametrize("op", OPERATIONS)
def test_float_scan_cannot_read_through_mutated_snapshot(op):
    namespace = {}
    exec(f"""\
def scan(n):
    xs = [i * 0.25 for i in range(n)]
    saved = xs[::2]
    xs[0] = 1.0
    return {op.__name__}(saved)
""", namespace)
    assert st.compile_print_entry(namespace["scan"], (st.ST_ARG_I64,), comprehensions=True) is None


@pytest.fixture
def run(tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"),
               PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
    script = tmp_path / "scan.py"
    with NativeEngine(Path(launcher).resolve(), env=env) as engine:
        def check(source, cases, op):
            script.write_text(source)
            for args, values, route in cases:
                result = engine.run(script, list(map(str, args)), timeout=15)
                assert result.route == route, (args, result)
                try:
                    expected = op(values)
                except ValueError as exc:
                    assert result.returncode and not result.stdout, (args, result)
                    assert result.stderr.count(b"ValueError:") == 1 and str(exc).encode() in result.stderr
                else:
                    assert not result.returncode and not result.stderr, (args, result)
                    assert result.stdout.splitlines() == [str(expected).encode()], (args, result)
        yield check


@pytest.mark.parametrize("op", OPERATIONS)
@pytest.mark.parametrize("view", LAYOUTS)
@pytest.mark.parametrize("kind", [int, float])
def test_scan_order_truth_and_arithmetic(run, op, view, kind):
    size, positions = LAYOUTS[view]
    source = f"import sys\nxs = [{kind(-57)}] * {size}\n"
    for i, pos in enumerate(positions, 1):
        source += f"xs[{pos}] = {kind.__name__}(sys.argv[{i}])\n"
    cases = []
    for values, route in [((1, 2, 3), "child"), ((-3, 0, 4), "native"),
                          ((0, 0, 0), "reused"), ((1, -2, 3), "reused")]:
        values = tuple(map(kind, values))
        cases.append((values, values, route))
    if kind is float:
        # Produce NaN in the program to exercise native comparisons and truth
        # without relying on whether the argv parser admits special spellings.
        source += f"""\
v = float(sys.argv[4])
if v > 0.0:
    xs[{positions[0]}] = v * v - v * v
if v < 0.0:
    xs[{positions[1]}] = v * v - v * v
"""
        for values in [(-0.0, 0.0, -0.0), (0.0, -0.0, 0.0), (1e16, 1.0, -1e16),
                       (1e308, 1e308, -1e308), (5e-324, -5e-324, 5e-324)]:
            cases.append((values, values, "reused"))
        cases = [(args + (0.0,), values, route) for args, values, route in cases]
        nan = float("nan")
        nan_route = "child" if op in (min, max) else "reused"
        cases.extend([
            ((1.0, 0.0, 0.0, 1e308), (nan, 0.0, 0.0), nan_route),
            ((-1.0, 0.0, 3.0, -1e308), (-1.0, nan, 3.0), nan_route),
            ((1.5, 2.5, -7.5, 0.0), (1.5, 2.5, -7.5), "reused"),
        ])
    else:
        for values in [(2**63 - 1, 1, -1), (-2**63, -1, 1), (2**62,) * 3, (-2**62,) * 3]:
            cases.append((values, values, "child" if op is sum else "reused"))
        cases.append(((7, 8, 9), (7, 8, 9), "reused"))
    source += f"print({op.__name__}({view}))\n"
    run(source, cases, op)


@pytest.mark.parametrize("op", OPERATIONS)
@pytest.mark.parametrize("kind", [int, float])
def test_empty_dynamic_scan_and_recovery(run, op, kind):
    factor = 0.25 if kind is float else 1
    source = f"""\
import sys
xs = [i * {factor} for i in range(7)]
part = xs[int(sys.argv[1]):int(sys.argv[2]):int(sys.argv[3])]
print({op.__name__}(part))
"""
    data = [i * factor for i in range(7)]
    # An empty floating sum is the integer 0, including at the print boundary.
    empty = "child" if op in (min, max) or (op is sum and kind is float) else "reused"
    cases = [(bounds, data[slice(*bounds)], route) for bounds, route in [
        ((0, 7, 2), "child"), ((6, -8, -3), "native"), ((-50, -40, 2), empty),
        ((2, 3, -2), empty), ((1, 7, 2), "reused"), ((4, 0, -1), "reused"),
    ]]
    run(source, cases, op)
