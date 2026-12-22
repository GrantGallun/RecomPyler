"""Transactional ordinary-array SIMD. Manual adapter and guarded owner dispatch."""
from array import array
import ctypes
import math
import random

import pytest


pytestmark = pytest.mark.skipif(
    not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
    reason="requires fork native frames",
)
SAXPY = (("multiply", (1, 2), 3), ("add", (3, 0), 0))
QUOTIENT = (("divide", (0, 2), 0),)


def test_lower_repeated_load_after_value_numbering():
    from recompyler import _stencil_compile as st
    from tools.kernel_lab.bench_stencil_simd import blend, lower, shifted

    spec = st.compile_stencil(blend, require_loop=True, arg0=0.35)
    assert lower(spec) == ((("subtract", (2, 0), 3), ("multiply", (3, 1), 4),
                            ("add", (4, 0), 0)), (2, 0, 1))
    assert lower(st.compile_stencil(shifted, require_loop=True, arg0=0.35)) is None


@pytest.fixture
def execute():
    from _recompyler_adapter import adapter

    fn = getattr(adapter, "run_stencil_simd", None)
    if not fn:
        pytest.skip("requires the Windows stencil SIMD adapter")
    x = array("d", [1.0]) * 4
    if fn(SAXPY, (x, 0.35, x)) is None:
        pytest.skip("AVX2 with standard FP environment and executable pages required")
    return fn


@pytest.mark.parametrize("n", [4, 5, 6, 7, 4095, 4096, 4097, 4098, 4099, 8193, 65537])
@pytest.mark.parametrize("aliased", [False, True])
def test_same_index_byte_exact(execute, n, aliased):
    rng = random.Random(n)
    x = array("d", (rng.uniform(-100.0, 100.0) for _ in range(n)))
    y = x if aliased else x[::-1]
    x[0], x[1] = -0.0, 0.0
    y[0], y[1] = -0.0, 0.0
    expected = array("d", (0.35 * a + b for a, b in zip(x, y)))
    with memoryview(y) as exported:
        assert type(execute(SAXPY, (y, 0.35, x))) is int
        assert exported.tobytes() == expected.tobytes()
        assert math.copysign(1, y[0]) == -1 and math.copysign(1, y[1]) == 1


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -float("inf"), 0.0, -0.0,
                                 1e-320, 1e308])
def test_late_fp_exit_discards_every_store(execute, bad):
    x = array("d", [2.0]) * 8195
    y = array("d", [1.0]) * len(x)
    x[-1] = bad
    before = y.tobytes()
    assert execute(QUOTIENT, (y, 1.0, x)) is False
    assert y.tobytes() == before
    if bad == 0.0:
        with pytest.raises(ZeroDivisionError):
            for i in range(len(y)):
                y[i] /= x[i]
        assert y[-2] == 0.5 and y[-1] == 1.0
    # A failed kernel must not poison the next call.
    x[-1] = 2.0
    assert type(execute(QUOTIENT, (y, 1.0, x))) is int


def test_rejected_schedules_and_bindings_leave_no_exports(execute):
    class Dynamic(array):
        pass

    y = array("d", [2.0]) * 64
    x = array("d", [1.0]) * len(y)
    before = y.tobytes()
    for args in ((y, 1, x), (y, float("nan"), x), (y, 1.0, x[:-1]), (y, 1.0, list(x)),
                 (y, 1.0, memoryview(x)), (y, 1.0, array("f", x)), (y, 1.0),
                 (Dynamic("d", y), 1.0, Dynamic("d", x))):
        assert execute(SAXPY, args) is None
    for steps in ((), (("multiply", (3, 2), 0),), (("add", (0, 2), 1),),
                  (("maximum", (0, 2), 0),), (("add", (0, 2), 0),) * 2,
                  (("add", (0, 2), 0),) * 33):
        assert execute(steps, (y, 0.35, x)) is None
    assert y.tobytes() == before
    y.append(0.0)
    x.append(0.0)


@pytest.fixture
def automatic(execute, monkeypatch):
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st

    if getattr(adapter, "STENCIL_SIMD_PLAN", None) != 2:
        pytest.skip("requires the stencil owner SIMD ABI")
    monkeypatch.delenv("RECOMPYLER_STENCIL_SIMD", raising=False)
    handles = []

    def install(fn, *, plan=None):
        spec = st.compile_stencil(fn, require_loop=True, arg0=0.35)
        assert spec is not None
        extra = spec[-1]
        if plan is not None:
            extra = extra[:8] + (None, 0, None, plan)
        handle = adapter.install_stencil(fn, *spec[:-1], extra)
        handles.append(handle)
        return handle.owner, extra[4]

    yield install
    for handle in reversed(handles):
        handle.close()


def test_owner_threshold_feedback_and_reuse(automatic):
    from tools.kernel_lab.bench_stencil_simd import blend

    owner, feedback = automatic(blend)
    for call, n in enumerate((8191, 8192, 8193, 65539), 1):
        alpha = 0.125 * call
        x = array("d", [-0.0, 0.0, 1.5, -2.0]) * (n // 4 + 1)
        del x[n:]
        y = x[::-1]
        expected = array("d", ((a - b) * alpha + b for a, b in zip(x, y)))
        feedback[0] = 0
        with memoryview(y) as exported:
            assert blend(alpha, x, y) is None
            assert exported.tobytes() == expected.tobytes()
        assert feedback[0] == 1 and owner.hits == call and owner.simd_hits == call - 1
        x.append(0.0)
        y.append(0.0)


def test_owner_late_exception_replays_once(automatic):
    from tools.kernel_lab.bench_stencil_simd import ratio

    owner, feedback = automatic(ratio)
    x = array("d", [2.0]) * 8195
    y = array("d", [8.0]) * len(x)
    x[-1] = -0.0
    with pytest.raises(ZeroDivisionError):
        ratio(0.5, x, y)
    assert y == array("d", [2.0]) * (len(x) - 1) + array("d", [8.0])
    assert feedback[0] == owner.hits == owner.simd_hits == 0
    x[-1] = 8.0
    ratio(0.5, x, y)
    assert y == array("d", [0.5]) * len(x)
    assert feedback[0] == owner.hits == owner.simd_hits == 1


def test_owner_preserves_guards_after_compiling(automatic, monkeypatch):
    from tools.kernel_lab.bench_stencil_simd import saxpy

    owner, _ = automatic(saxpy)
    x = array("d", [1.0]) * 8192
    y = x[:]
    saxpy(1.0, x, y)
    assert owner.simd_hits == 1
    saxpy(1, x, y)
    saxpy(1.0, list(x), y)
    saxpy(1.0, memoryview(x), y)
    saxpy(1.0, x[:-1], y)
    assert y[0] == 6.0 and y[-1] == 5.0
    monkeypatch.setitem(saxpy.__globals__, "len", lambda obj: 1)
    saxpy(1.0, x, y)
    assert y[0] == 7.0 and y[1] == 6.0
    assert owner.simd_hits == 1


@pytest.mark.parametrize("plan", [
    (SAXPY, (0, 1, 2)),
    (SAXPY, (2, 0, 2**80)),
    ((("divide", (1, 2), 3), ("add", (3, 0), 0)), (2, 0, 1)),
    ((("multiply", (1, 2), 3), ("add", (3, 2), 0)), (2, 0, 1)),
    ((), (2, 0, 1)),
])
def test_owner_ignores_mismatched_plans(automatic, plan):
    from tools.kernel_lab.bench_stencil_simd import saxpy

    owner, _ = automatic(saxpy, plan=plan)
    x = array("d", [2.0]) * 8192
    y = array("d", [1.0]) * len(x)
    saxpy(0.5, x, y)
    assert y == x and owner.hits == 1 and owner.simd_hits == 0


def test_owner_rejects_shifted_load_with_forged_plan(automatic):
    from tools.kernel_lab.bench_stencil_simd import shifted

    owner, _ = automatic(shifted, plan=(SAXPY, (2, 0, 1)))
    x = array("d", range(8192))
    y = array("d", [0.0]) * len(x)
    shifted(1.0, x, y)
    assert y == x[-1:] + x[:-1] and owner.simd_hits == 0


def test_owner_disable_switch(automatic, monkeypatch):
    from tools.kernel_lab.bench_stencil_simd import saxpy

    monkeypatch.setenv("RECOMPYLER_STENCIL_SIMD", "0")
    owner, _ = automatic(saxpy)
    x = array("d", [2.0]) * 8192
    y = x[:]
    saxpy(0.5, x, y)
    assert y == array("d", [3.0]) * len(x)
    assert owner.hits == 1 and owner.simd_hits == 0


@pytest.mark.parametrize("alias", [False, True])
def test_owner_wide_expression_and_writable_first_alias(automatic, alias):
    def step(y, x, alpha):
        for i in range(len(y)):
            y[i] = (alpha * x[i] + y[i]) * (x[i] - y[i]) + alpha * x[i]

    x = array("d", (i / 3 for i in range(8195)))
    y = x if alias else x[::-1]
    expected = y[:]
    step(expected, x, 0.35)
    owner, _ = automatic(step)
    step(y, x, 0.35)
    assert y.tobytes() == expected.tobytes()
    assert owner.hits == owner.simd_hits == 1


@pytest.mark.parametrize("parameters,expr", [
    ("x,y", "0.25 * x[i] + y[i]"),
    ("a,x,y,b", "a * x[i] + b * y[i]"),
    ("a,x,y,z", "a * x[i] + y[i] + z[i]"),
    ("a,x,y", "-x[i] * a + y[i]"),
    ("y", "-y[i]"),
    ("x,y", "abs(x[i])"),
    ("y", "y[i] * -0.0"),
    ("x,y", "math.sqrt(abs(x[i]))"),
    ("x,y", "x[i] * x[i] + y[i]"),
    ("x,y", "(x[i] * 0.25 - 0.125) / (abs(y[i]) + 1.0)"),
    ("y,x,z,t,a,b", "(a*x[i]+b*z[i]) * (t[i]-y[i]) + abs(x[i]-t[i])"),
])
def test_generalized_bindings_bitwise(automatic, parameters, expr):
    ns = {"math": math}
    exec(f"def step({parameters}):\n    for i in range(len(y)):\n        y[i] = {expr}", ns)
    step = ns["step"]
    inputs = []
    for n, a in ((8191, 0.25), (8192, -0.25), (8195, 0.375), (20481, -0.0)):
        data = {"a": a, "b": -0.5}
        for j, name in enumerate("xyzt"):
            values = [-0.0, 0.0, 1.25, -2.5, j + 0.125]
            data[name] = array("d", (values[(i+j) % 5] for i in range(n)))
        args = [data[key] for key in parameters.split(",")]
        original = [v[:] if isinstance(v, array) else v for v in args]
        step(*args)
        inputs.append((original, data["y"].tobytes()))
    owner, _ = automatic(step)
    for i, (args, expected) in enumerate(inputs):
        step(*args)
        assert args[parameters.split(",").index("y")].tobytes() == expected
        assert owner.simd_hits == i


def test_multiple_aliases_and_unequal_lengths(automatic):
    def step(y, x, z):
        for i in range(len(y)):
            y[i] = (x[i] + z[i]) * 0.5 - y[i]

    n = 8195
    y = array("d", [0.25]) * n
    x = array("d", [1.5]) * n
    owner, _ = automatic(step)
    step(y, x, x)
    assert y == array("d", [1.25]) * n
    step(y, y, x)
    assert y == array("d", [0.125]) * n
    step(y, y, y)
    assert y == array("d", [0.0]) * n
    assert owner.simd_hits == 3
    with pytest.raises(IndexError):
        step(y, x, x[:-1])
    assert y[:-1] == x[:-1] and y[-1] == 0.0 and owner.simd_hits == 3


def test_wide_late_exception_restarts_before_committing(automatic):
    def step(y, x, z):
        for i in range(len(y)):
            y[i] = math.sqrt(abs(x[i]) + z[i]) + y[i]

    owner, feedback = automatic(step)
    x = array("d", [-2.0]) * 8195
    y = array("d", [3.0]) * len(x)
    z = array("d", [2.0]) * len(x)
    z[-1] = -3.0
    with pytest.raises(ValueError) as reference:
        math.sqrt(-1.0)
    with pytest.raises(ValueError) as error:
        step(y, x, z)
    assert error.value.args == reference.value.args
    assert y[:-1] == array("d", [5.0]) * (len(x)-1) and y[-1] == 3.0
    assert owner.hits == owner.simd_hits == feedback[0] == 0
    z[-1] = 2.0
    step(y, x, z)
    assert y[0] == 7.0 and y[-1] == 5.0 and owner.simd_hits == 1


@pytest.mark.parametrize("change", ["literal", "huge", "swapped", "duplicate", "operator", "arity"])
def test_rejects_forged_bindings_and_unary_operations(automatic, change):
    from recompyler import _stencil_compile as st

    def step(y, x, z):
        for i in range(len(y)):
            y[i] = -x[i] + z[i] * 0.25

    schedule, order = st.compile_stencil(step, require_loop=True)[5][-1]
    if change == "operator":
        schedule = (("absolute", *schedule[0][1:]), *schedule[1:])
    elif change == "literal":
        order = (*order[:-1], order[-1] - 1)
    elif change == "huge":
        order = (*order[:-1], -(2**80))
    elif change == "swapped":
        order = (0, 2, 1, order[-1])
    elif change == "duplicate":
        order = (0, 1, 1, order[-1])
    else:
        order = order[:-1]
    owner, _ = automatic(step, plan=(schedule, order))
    y = array("d", [0.0]) * 8192
    step(y, array("d", [1.5]) * len(y), array("d", [1.0]) * len(y))
    assert y == array("d", [-1.25]) * len(y)
    assert owner.simd_hits == 0 and owner.hits == 1
