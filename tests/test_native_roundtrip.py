"""The closed launcher can eliminate only a proven binary64 hex inverse."""
import math
import os
from pathlib import Path
import runpy
import sys
from types import FunctionType

import pytest

from recompyler import _stencil_compile as st
from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]


def roundtrip(x):
    return float.fromhex(x.hex())


def test_unboxed_inverse_preserves_a_nan_exit():
    spec = st.compile_print_entry(roundtrip, (st.ST_ARG_F64,))
    assert spec is not None
    ops = [row[0] for row in spec[2]]
    assert st.ST_BR_FEQ in ops and st.ST_DEOPT in ops
    assert ops[-1] == st.ST_RET_F64
    for kind in (st.ST_ARG_I64, st.ST_ARG_I64_SEQ_RO):
        assert st.compile_print_entry(roundtrip, (kind,)) is None


@pytest.mark.parametrize("namespace", [
    {"float": object()},
    {"__builtins__": {"float": object()}},
    {"__builtins__": {}},
])
def test_inverse_requires_the_actual_float_builtin(namespace):
    shadow = FunctionType(roundtrip.__code__, namespace)
    assert st.compile_print_entry(shadow, (st.ST_ARG_F64,)) is None


@pytest.mark.parametrize("fn", [
    lambda x: float.fromhex(x),
    lambda x: float.fromhex(x.hex),
    lambda x: float.fromhex(x.hex(2)),
    lambda x: float.fromhex(x.hex(), x),
    lambda x: float.fromhex(x.hex().lower()),
    lambda x: float.fromhex(str(x)),
    lambda x: float.fromhex(string=x.hex()),
    lambda float: float.fromhex(float.hex()),
])
def test_inverse_declines_other_calls(fn):
    assert st.compile_print_entry(fn, (st.ST_ARG_F64,)) is None


@pytest.mark.parametrize("body", [
    "return float.fromhex((x * 0.25).hex())",
    "return float.fromhex(float.fromhex(x.hex()).hex()) + 1.5",
    "for i in range(16):\n        x += i * 0.25\n    return float.fromhex(x.hex())",
])
def test_roundtrip_under_inlined_return(body):
    source = (f"import sys\ndef transform(x):\n    {body}\n"
              "print(transform(float(sys.argv[1])).hex())\n")
    assert plan(source) is not None


@pytest.mark.parametrize("expr", ["x", "x * x", "x * x - x * x"])
def test_roundtrip_native_and_nan_fallback(tmp_path, expr):
    exe = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not exe:
        pytest.skip("set RECOMPYLER_TEST_LAUNCHER to the portable executable")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
               RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    module = f"def convert(x): return float.fromhex(({expr}).hex())\n"
    reference = {}
    exec(module, reference)
    app = tmp_path / "inverse.py"
    app.write_text(f"import sys\n{module}print(convert(float(sys.argv[1])).hex())\n")
    with NativeEngine(Path(exe).resolve(), env=env) as worker:
        for i, x in enumerate([0.25, -0.0, 5e-324, -5e-324, sys.float_info.max, -2.5]):
            value = reference["convert"](x)
            result = worker.run(app, [repr(x)], timeout=15)
            # Finite inputs can overflow to infinity or produce NaN. Only
            # NaN needs Python canonicalization. The next call still reuses.
            expected = "child" if i == 0 or math.isnan(value) else "native" if i == 1 else "reused"
            assert result.route == expected and result.returncode == 0, result
            assert result.stdout == (value.hex() + os.linesep).encode() and not result.stderr
