"""Test selection without requiring a GPU, plus optional driver parity."""
from types import SimpleNamespace
import sys

import pytest
from recompyler import _array_cuda as gpu
from recompyler._array_loops import plans


def program(body):
    code = compile(f"for i in range(128):\n    {body}\nend = i", "schedule.py", "exec")
    return next(iter(plans(code).values()))[3]


def test_selector_charges_for_context_reuse_and_array_traffic(monkeypatch):
    p = program("x = x * 0.999 + 0.01")
    core = SimpleNamespace(ndarray=object)
    inputs = (object(), 0.999, 0.01)
    monkeypatch.setattr(gpu, "_driver", None)
    monkeypatch.setattr(gpu, "_disabled", False)
    assert not gpu.profitable(core, p, inputs, 1048576, 2048, 8, 1)
    assert gpu.profitable(core, p, inputs, 1048576, 2048, 8, 12)
    key = gpu._signature(core, p, inputs)
    monkeypatch.setattr(gpu, "_driver", SimpleNamespace(modules={key: True}))
    assert gpu.profitable(core, p, inputs, 1048576, 2048, 8, 1)
    assert not gpu.profitable(core, p, inputs, 1048576, 64, 8, 12)
    assert not gpu.supported(program("x = np.sin(x) + 0.01"))


def test_uninitialized_input_rejected_before_driver_launch():
    with pytest.raises(ValueError):
        gpu._ptx((("add", (0, 1), 0),), ("empty", "scalar"), 1, 0)


@pytest.fixture(scope="module")
def driver():
    if sys.platform != "win32":
        pytest.skip("optional Windows CUDA driver")
    try:
        d = gpu._Driver()
    except (OSError, RuntimeError, AttributeError):
        pytest.skip("no CUDA device")
    yield d
    d.close()


@pytest.mark.parametrize("expr", [
    "x * 0.999 + 0.01",
    "np.sqrt(np.square(x)) - 0.01",
    "-np.abs(x) / 1.5",
    "x + z * 0.7",
    "np.fabs(x) * 0.5",
])
def test_cuda_order_signed_zero_and_gradual_underflow(expr, driver, monkeypatch):
    np = pytest.importorskip("numpy")
    core = np._core._multiarray_umath
    monkeypatch.setattr(gpu, "_driver", driver)
    monkeypatch.setattr(gpu, "_disabled", False)
    p = program(f"x = {expr}")
    x = np.linspace(-2., 2., 131073)
    x[:6] = [0., -0., 1.e-300, -1.e-300, 5.e-324, -5.e-324]
    z = np.linspace(-1., 1., x.size)
    namespace = dict(np=np, x=x, z=z)
    values = [ref[1] if ref[0] == "constant" else namespace[ref[1]] for ref in p.bindings]
    snapshots = x.tobytes(), z.tobytes()
    for _ in range(2):
        result = gpu.run(core, p, values, x.shape, 128)
        assert result is not None
        assert (x.tobytes(), z.tobytes()) == snapshots
    for _ in range(128):
        namespace["x"] = eval(expr, namespace)
    assert result[0][0].tobytes() == namespace["x"].tobytes()


def test_cuda_earlier_exception_discarded_without_writes(driver, monkeypatch):
    np = pytest.importorskip("numpy")
    monkeypatch.setattr(gpu, "_driver", driver)
    monkeypatch.setattr(gpu, "_disabled", False)
    x = np.full(65537, 1.e308)
    before = x.tobytes()
    p = program("x = x * 2.0 + 0.5")
    with pytest.raises(FloatingPointError):
        gpu.run(np._core._multiarray_umath, p, (x, 2.0, 0.5), x.shape, 128)
    assert x.tobytes() == before


def test_multiple_outputs_and_rebound_scalars(driver, monkeypatch):
    np = pytest.importorskip("numpy")
    monkeypatch.setattr(gpu, "_driver", driver)
    monkeypatch.setattr(gpu, "_disabled", False)
    p = program("x = x * alpha + y\n    y = y * 0.8 - x")
    x, y = np.linspace(-4., 2., 65537), np.linspace(1., -0.25, 65537)
    for alpha in (0.75, -0.25):
        namespace = dict(x=x, y=y, alpha=alpha)
        values = [ref[1] if ref[0] == "constant" else namespace[ref[1]] for ref in p.bindings]
        result = gpu.run(np._core._multiarray_umath, p, values, x.shape, 128)
        assert result is not None and len(result[0]) == 2
        u, v = x, y
        for _ in range(128):
            u = u * alpha + v
            v = v * 0.8 - u
        for actual, expected in zip(result[0], (u, v), strict=True):
            assert actual.tobytes() == expected.tobytes()
            assert actual.flags.owndata
