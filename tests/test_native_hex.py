"""Only exact binary64 results at the output boundary can defer hex formatting."""
import math
import os
from pathlib import Path
import random
import struct
import sys

import pytest

from recompyler import _stencil_compile as st
from recompyler.engine import NativeEngine


def test_hex_output_has_no_runtime_string_dependency():
    def render(x):
        return x.hex()

    spec = st.compile_print_entry(render, (st.ST_ARG_F64,))
    assert spec is not None
    result = spec[2][-1]
    assert result[0] == st.ST_RET_NONE
    assert result[4] == ((st.T_F64, spec[0][0][2], 19),)
    assert st.compile_print_entry(render, (st.ST_ARG_I64,)) is None
    assert st.compile_print_entry(render, (st.ST_ARG_I64_SEQ_RO,)) is None


@pytest.mark.parametrize("function", [
    lambda x: len(x.hex()),
    lambda x: x.hex(1),
    lambda x: x.hex,
    lambda x: x.hex().upper(),
    lambda x: f"{x.hex():>28}",
    lambda x: (x.hex(), x),
])
def test_hex_output_declines_other_observers(function):
    assert st.compile_print_entry(function, (st.ST_ARG_F64,)) is None


@pytest.mark.parametrize("expr", [
    "x.hex()",
    "f'left={x.hex()} right={(x * 0.5).hex()}'",
    "(x * x).hex()",
    "((x * x) - (x * x)).hex()",
])
def test_exact_hex_bits_in_resident_image(tmp_path, expr):
    exe = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not exe:
        pytest.skip("set RECOMPYLER_TEST_LAUNCHER to the portable executable")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    module = f"def render(x): return {expr}\n"
    reference = {}
    exec(module, reference)
    app = tmp_path / "render.py"
    app.write_text(f"import sys\n{module}print(render(float(sys.argv[1])))\n")
    rng = random.Random(8819)
    samples = [0.0, -0.0, 1.0, -0.125, 0.1, 5e-324, -5e-324, sys.float_info.min,
               math.nextafter(sys.float_info.min, 0), sys.float_info.max, -sys.float_info.max]
    samples.extend(struct.unpack("<d", rng.randbytes(8))[0] for _ in range(64))
    with NativeEngine(Path(exe).resolve(), env=env) as engine:
        for i, x in enumerate(samples):
            if not math.isfinite(x):
                continue
            result = engine.run(app, [repr(x)])
            assert result.route == ("child" if i == 0 else "native" if i == 1 else "reused"), result
            assert result.returncode == 0 and not result.stderr
            assert result.stdout == (reference["render"](x) + os.linesep).encode()
