"""Offline proof of deriving AVX2 schedules from ordinary Python stencil IR.

Run under the Windows fork with PYTHONPATH pointing to src. The harness
compares installed scalar stencils against the existing one-worker SIMD
adapter. Both plans are derived once. The vector timing includes the type
guards, fresh output allocation, per-call code generation and copy back.
build_us is the subset reported inside the adapter for lowering and JIT.

Only the fixed single-threaded fixtures below are executed. The default
adapter releases the GIL. Pass --held to use the internal single-step
adapter that checks pending events and commits under the GIL. Neither
route automatically replaces Python loops or their binding guards.
"""
import os
from argparse import ArgumentParser
from array import array
from functools import partial
from statistics import median
from time import perf_counter_ns

from _recompyler_adapter import adapter
from recompyler import _stencil_compile as st


def saxpy(alpha, x, y):
    for i in range(len(x)):
        y[i] = alpha * x[i] + y[i]


def blend(alpha, x, y):
    for i in range(len(x)):
        y[i] = (x[i] - y[i]) * alpha + y[i]


def shifted(alpha, x, y):
    for i in range(len(x)):
        y[i] = alpha * x[i - 1] + y[i]


def ratio(alpha, x, y):
    for i in range(len(x)):
        y[i] = alpha * y[i] / x[i]


def lower(spec):
    from recompyler._stencil_ir import vector_plan
    return vector_plan(spec)


def execute(plan, args, *, held):
    schedule, order = plan
    inputs = tuple(args[i] for i in order)
    if held:
        return adapter.run_stencil_simd(schedule, inputs)
    y, alpha, x = inputs
    if (type(alpha) is not float or type(x) is not array or type(y) is not array
            or x.typecode != 'd' or y.typecode != 'd' or len(x) != len(y) or len(x) < 4):
        return
    out = array('d', [0.0]) * len(y)
    ns = adapter.run_array_simd(schedule, inputs, (out,), len(schedule) - 1, 1, 1)
    if type(ns) is int:
        y[:] = out
    return ns


def check(execute):
    window = st.compile_stencil(shifted, arg0=0.35)
    assert window is not None and lower(window) is None
    plan = lower(st.compile_stencil(saxpy, arg0=0.35))
    for n in range(4, 19):
        x = array('d', [-0., 0., 2., -1.] * 5)[:n]
        expected = x[:]
        saxpy(0.35, expected, expected)
        assert type(execute(plan, (0.35, x, x))) is int
        assert x.tobytes() == expected.tobytes()
    for n in (0, 1, 2, 3):
        assert execute(plan, (0.35, x[:n], x[:n])) is None
    y = array('d', [1.0]) * 7
    x = array('d', [1.0]) * 7
    x[-1] = 0.0
    original = y.tobytes()
    assert execute(plan, (0.35, x[:-1], y)) is None
    assert execute(plan, (0.35, list(x), y)) is None
    assert execute(plan, (0.35, array('f', x), y)) is None
    assert execute(plan, (float('inf'), x, y)) is None
    division = lower(st.compile_stencil(ratio, arg0=0.35))
    # The zero is in the final lane. Even a partially populated result
    # must leave the destination untouched on fallback.
    assert execute(division, (0.35, x, y)) is False
    assert y.tobytes() == original


def benchmark(fn, n, pairs, execute):
    x = array('d', ((i % 97) * 0.01 - 0.5 for i in range(n)))
    seed = array('d', ((i % 53) * 0.02 for i in range(n)))
    expected = seed[:]
    fn(0.35, x, expected)
    reference = expected.tobytes()
    spec = st.compile_stencil(fn, require_loop=True, arg0=0.35)
    plan = lower(spec)
    if plan is None:
        raise RuntimeError(f"failed to lower {fn.__name__} to a SIMD schedule")
    handle = adapter.install_stencil(fn, *spec)
    # Both sides get exactly the same addresses and input bytes.
    y = seed[:]
    args = 0.35, x, y
    samples = [[], []]
    compiles = []
    try:
        for pair in range(pairs + 2):
            for side in (pair % 2, 1 - pair % 2):
                y[:] = seed
                start = perf_counter_ns()
                if side:
                    ns = execute(plan, args)
                else:
                    fn(*args)
                elapsed = perf_counter_ns() - start
                if (side and type(ns) is not int) or y.tobytes() != reference:
                    raise RuntimeError((fn.__name__, n, pair, side))
                if pair >= 2:
                    samples[side].append(elapsed)
                    if side:
                        compiles.append(ns)
        assert handle.owner.hits == pairs + 2
    finally:
        handle.close()
    scalar, vector = map(median, samples)
    wins = sum(a > b for a, b in zip(*samples))
    print(f"{fn.__name__:8} {n:8} {scalar/1000:10.2f} {vector/1000:10.2f} "
          f"{median(compiles)/1000:9.2f} {scalar/vector:6.2f}x {wins}/{pairs}")


if __name__ == "__main__":
    # The baseline must stay scalar even on builds with automatic dispatch.
    os.environ["RECOMPYLER_STENCIL_SIMD"] = "0"
    if not __debug__:
        raise SystemExit("Run with assertions enabled to verify the experiment.")
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--pairs", type=int, default=32)
    parser.add_argument("--held", action="store_true", help="use the GIL-held transactional adapter")
    options = parser.parse_args()
    if options.pairs < 1:
        parser.error("positive pair count required")
    run = partial(execute, held=options.held)
    check(run)
    print("function        n  stencil_us  vector_us  build_us   ratio wins")
    for fn in (saxpy, blend):
        for size in (256, 2048, 4096, 6144, 8192, 20000, 65537, 262144):
            benchmark(fn, size, options.pairs, run)
