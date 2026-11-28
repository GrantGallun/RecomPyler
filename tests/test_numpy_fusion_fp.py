"""Floating-point policy regressions in the NumPy fusion dispatcher."""

import ctypes
from types import SimpleNamespace

import pytest


pytestmark = pytest.mark.skipif(
    not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
    reason="requires fork native frames",
)


@pytest.mark.parametrize("dtype_name", ["float32", "float64"])
@pytest.mark.parametrize("size", [262143, 262144, 262151])
def test_numpy_fusion_replays_underflow_rounded_to_min_normal(dtype_name, size):
    np = pytest.importorskip("numpy")
    pytest.importorskip("llvmlite")
    from _recompyler_adapter import adapter
    from recompyler._numpy_fusion import compile_fused_np

    if not hasattr(adapter, "install_fused_np"):
        pytest.skip("requires fork adapter with NumPy DAG fusion")

    def scaled(a, b):
        return (a * b) + 0.0

    dtype = np.dtype(dtype_name)
    tiny = np.finfo(dtype).tiny
    a = np.ones(size, dtype=dtype)
    b = np.ones_like(a)
    a[-1] = tiny
    b[-1] = np.nextafter(dtype.type(1), dtype.type(0))

    with np.errstate(under="ignore"):
        expected = scaled(a, b)
    assert expected[-1] == tiny

    with np.errstate(under="raise"):
        try:
            scaled(a, b)
        except FloatingPointError as exc:
            expected_error = str(exc)
        else:
            pytest.skip("NumPy does not signal underflow when this product rounds to normal")

    spec, obs = compile_fused_np(scaled, frame=SimpleNamespace(f_locals={"a": a, "b": b}))
    handle = adapter.install_fused_np(scaled, *spec)
    try:
        normal = np.ones_like(a)
        np.testing.assert_array_equal(scaled(normal, normal), normal)
        assert obs[0]

        with np.errstate(under="raise"), pytest.raises(FloatingPointError) as caught:
            scaled(a, b)
        assert str(caught.value) == expected_error

        with np.errstate(under="ignore"):
            np.testing.assert_array_equal(scaled(a, b), expected)
    finally:
        handle.close()
