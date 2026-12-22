"""Unchanged source, complete results and fallbacks through the fork launcher."""
import ctypes
import os
from pathlib import Path
import random
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.skipif(
    not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
    reason="requires fork native frames",
)
ROOT = Path(__file__).resolve().parents[1] / "src"


@pytest.mark.parametrize("simd", ["0", "1"])
def test_shadowed_range_and_gradual_underflow(monkeypatch, simd):
    np = pytest.importorskip("numpy")
    from recompyler._array_loops import arm_script, disarm_script
    monkeypatch.setenv("RECOMPYLER_ARRAY_SIMD", simd)
    source = "for i in range(64):\n    x = x * 0.7\nout = i, x.tobytes()"
    for shadow in (True, False):
        code = compile(source, "probe.py", "exec")
        x = np.full(65537, 1e-300)
        expected = x
        for _ in range(2 if shadow else 64):
            expected = expected * 0.7
        g = {}
        local = {"range": lambda n: range(2)} if shadow else g
        local["x"] = x
        hits = arm_script("probe.py", False, compiled=code)
        try:
            exec(code, g, local)
        finally:
            disarm_script()
        assert local["out"] == (1 if shadow else 63, expected.tobytes())
        assert hits == [int(not shadow)]


@pytest.mark.parametrize("name", ["sin", "cos", "sqrt", "tanh", "exp", "square"])
def test_uneven_chunks_match_full_array(name):
    np = pytest.importorskip("numpy")
    from recompyler._array_loops import _bind, _chunk, plans

    rng = np.random.default_rng(734)
    core = np._core._multiarray_umath
    unary = getattr(np, name)
    for n in (65537, 98305, 100003, 262149):
        # Keep exp near its stable fixed point to test successful execution.
        if name == "exp":
            initial = rng.uniform(.94, 1.02, n)
            scale, combine = 1.8, np.subtract
        else:
            initial = rng.uniform(.01, .5, n)
            scale, combine = .02, np.add
        reference = initial
        for _ in range(16):
            reference = combine(unary(reference), scale * reference)
        w = min(8, n // 24576)
        symbol = "-" if name == "exp" else "+"
        source = f"for i in range(16):\n    x = np.{name}(x) {symbol} scale * x\nprint(x)"
        plan, = plans(compile(source, "case.py", "exec")).values()
        program = plan[3]
        assert program.buffers == 1
        env = {"x": initial, "np": np, "scale": scale}
        _, values, ops = _bind(SimpleNamespace(f_locals=env, f_globals=env), np, core, program, 80)
        chunks = [_chunk(np, core, program, values, ops, 16, n*i//w, n*(i+1)//w)[0]
                  for i in range(w)]
        assert np.concatenate(chunks).tobytes() == reference.tobytes()


def check(tmp_path, text, *, hit, repeat=False, options=(), enabled=True, backend=None, workers=None,
          hoisted=None):
    pytest.importorskip("numpy")
    script = tmp_path / "program.py"
    script.write_text(text, encoding="utf-8")
    cache = tmp_path / "cache"
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHON_JIT="0",
               RECOMPYLER_LIBRARY_CACHE=str(cache), RECOMPYLER_ARRAY_LOOPS=str(int(enabled)))

    def launch(*flags):
        result = subprocess.run([sys.executable, *flags, str(script)], env=env, cwd=tmp_path,
                                capture_output=True, timeout=40)
        assert result.returncode == 0, result.stderr
        return result

    stock = launch()
    for _ in range(2 if repeat else 1):
        run = launch("-m", "recompyler", "run", "--stats", *options)
        assert run.stdout == stock.stdout
        assert (b"numpy_loop=" in run.stderr) == hit, run.stderr
        if backend:
            assert f"backend={backend}".encode() in run.stderr, run.stderr
        if hoisted is not None:
            assert f"hoisted={hoisted}".encode() in run.stderr, run.stderr
        if workers is not None:
            assert f"workers={min(os.process_cpu_count() or 1, workers)} ".encode() in run.stderr
        assert [line for line in run.stderr.splitlines() if not line.startswith(b"[recompyler]")] == (
            stock.stderr.splitlines())
        deadline = time.monotonic() + 40
        while any(cache.rglob("feedback")):
            assert time.monotonic() < deadline
            time.sleep(0.05)


SOURCE = """\
import numpy as np
original = x = np.linspace(-1, 1, 100003)
for i in range(48):
    x = np.sin(x) + 0.02 * x
print(i, original is x, original.tobytes().hex(), x.tobytes().hex())
"""


def test_module_loop(tmp_path):
    check(tmp_path, SOURCE, hit=True, repeat=True)


def test_coupled_loop_preserves_inputs_and_all_outputs(tmp_path):
    check(tmp_path, """\
import numpy as np
def advance(x, y, bias, gain, steps):
    for turn in range(steps):
        proposal = np.tanh(gain * x + bias)
        x = np.maximum(-0.8, np.minimum(proposal + 0.1 * y, 0.8))
        y = 0.2 * np.sin(x - y) + proposal / 3.0
    return turn, proposal, x, y
data = np.linspace(-1, 1, 257 * 401).reshape(257, 401)
data.flags.writeable = False
last, p, a, b = advance(data, data, data, 0.5, 48)
print(last, np.shares_memory(a,b), np.shares_memory(p,a))
for value in (data, p, a, b):
    print(value.shape, value.flags.owndata, value.flags.writeable, value.tobytes().hex())
""", hit=True, repeat=True)


@pytest.mark.parametrize("expr", [
    "3.72 * x * (1.0 - x)",
    "np.sin(x * 0.6 + x * 0.2) / (1.0 + np.square(x))",
    "np.add(np.log1p(np.absolute(x)), np.multiply(-0.01, x))",
    "np.maximum(-0.5, np.minimum(0.5, -x))",
    "np.sqrt(np.square(x) + 1) * 0.5",
    "np.sqrt(x**2 + 1) * 0.5",
    "np.tanh(np.expm1(-np.fabs(x)) + np.exp(-np.square(x)))",
])
def test_nested_programs(tmp_path, expr):
    check(tmp_path, SOURCE.replace("-1, 1", "0.05, 0.95").replace(
        "np.sin(x) + 0.02 * x", expr), hit=True)


def test_repeated_assignment_and_temp_reuse(tmp_path):
    check(tmp_path, """\
import numpy as np
x = np.linspace(-1, 1, 100003)
y = np.linspace(0, 1, x.size)
for step in range(48):
    t = np.tanh(x) + y
    x = np.sin(t) - 0.1 * x
    x = np.cos(x) / (1.0 + np.square(t))
    t = np.add(t, x)
print(list(globals()).index("step") < list(globals()).index("t"))
print(step, x.tobytes().hex(), t.tobytes().hex(), y.tobytes().hex())
""", hit=True)


def test_generated_expression_trees():
    """Exercise overlapping live ranges and output buffers in different orders."""
    np = pytest.importorskip("numpy")
    from recompyler._array_loops import _bind, _chunk, plans

    rng = random.Random(627)
    core = np._core._multiarray_umath
    x = np.linspace(-0.8, 0.8, 65539)
    y = x[::-1].copy()

    def expression(depth):
        if not depth:
            return rng.choice(("x", "y", "t"))
        left = expression(depth - 1)
        action = rng.randrange(5)
        if action == 0:
            return f"np.sin({left})"
        if action == 1:
            return f"({left} * -0.25)"
        right = expression(depth - 1)
        if action == 2:
            return f"np.minimum({left}, {right})"
        symbol = "+" if action == 3 else "-"
        return f"({left} {symbol} {right})"

    for _ in range(100):
        source = (f"for i in range(64):\n    t = x + y\n"
                  f"    x = np.sin({expression(3)})\n    y = np.cos({expression(2)})\n"
                  "result = t, x, y")
        code = compile(source, "generated.py", "exec")
        plan, = plans(code).values()
        program = plan[3]
        env = dict(x=x, y=y, np=np)
        _, values, ops = _bind(SimpleNamespace(f_locals=env, f_globals=env), np, core, program, 64)
        outputs = _chunk(np, core, program, values, ops, 64, 0, 137)
        small = dict(x=x[:137], y=y[:137], np=np)
        exec(code, small)
        assert [a.tobytes() for a in outputs] == [a.tobytes() for a in small["result"]], source


@pytest.mark.parametrize("body", [
    "x = x + np.sum(x) * 0.0",
    "x = x**3",
    "x = np.sin(x) + other",
    "x = np.sin(x) + step",
    "x = np.sin(x, out=x)",
    "x += np.sin(x) * 0.01",
    "x = np.sin(x) + (gain * gain)",
    "x = np.sin(x[::1])",
    "x = np.sin(x) if step % 2 else np.cos(x)",
    "z = np.sin(x)\n    x = z",
    "x = np.maximum(x, 0.5)\n    x[0] = step",
    "z = np.sin(x)\n    x = np.sqrt(z) + x * 0.2",
])
def test_general_fallback(tmp_path, body):
    check(tmp_path, f"""\
import numpy as np
other = np.array([0.01])
gain = 0.5
x = np.linspace(-1, 1, 100003)
old = x
for step in range(48):
    {body}
print(step, x.tobytes().hex(), old.tobytes().hex())
""", hit=False)


def test_function_loop(tmp_path):
    check(tmp_path, """\
import numpy as arrays
def advance(values):
    for k in range(64):
        values = arrays.cos(values) - 0.25 * values
    return k, values
for n in (10, 100003, 1):
    initial = arrays.linspace(-2, 2, n)
    initial.flags.writeable = False
    last, result = advance(initial)
    print(last, result.tobytes().hex(), initial.tobytes().hex())
""", hit=True, repeat=True)


@pytest.mark.parametrize("product", ["gain * x", "x * gain", "x * 0.125"])
def test_runtime_parameters(tmp_path, product):
    check(tmp_path, f"""\
import numpy as np
def run(x, steps, gain):
    for step in range(steps):
        x = np.tanh(x) + {product}
    return step, x
for count in (2, 64, 1):
    last, data = run(np.linspace(-2, 1, 70001), count, 0.125)
    print(last, data.tobytes().hex())
""", hit=True)


def test_reject_index_as_coefficient(tmp_path):
    check(tmp_path, SOURCE.replace("for i", "i = 0.125\nfor i").replace("0.02", "i"),
          hit=False)


@pytest.mark.parametrize("old,new", [
    ("100003", "2049"),
    ("100003)", "100003, dtype=np.float32)"),
    ("100003)", "200006)[::2]"),
    ("for i", "np.seterr(all='ignore')\nfor i"),
    ("for i", "x[9] = np.nan\nfor i"),
    ("for i", "import sys\nsys.settrace(lambda *args: None)\nfor i"),
    ("for i", "range = lambda n: [5, 6]\nfor i"),
    ("for i", "np.sin = lambda a: a\nfor i"),
    ("for i", "x = x.view(type('Array', (np.ndarray,), {}))\nfor i"),
    ("np.sin(x)", "np.sqrt(x)"),
    ("np.sin(x)", "np.exp(x)"),
    ("np.sin(x)", "np.sin(x[::-1])"),
    ("np.sin(x)", "np.sin(x) + i"),
    ("    x =", "    print(i)\n    x ="),
    ("range(48)", "range(0, 48, 2)"),
    ("range(48)", "range(3)"),
])
def test_decline(tmp_path, old, new):
    check(tmp_path, SOURCE.replace(old, new), hit=False)


def test_unbound_fast_local(tmp_path):
    check(tmp_path, """\
import numpy as np
def work(x):
    for k in range(64):
        x = np.sin(x) + 0.02 * x
    print("later" in locals(), x.sum())
    later = 42
work(np.linspace(0, 1, 100000))
""", hit=False)


def test_no_jit_and_default(tmp_path):
    check(tmp_path, SOURCE, hit=False, options=("--no-jit",))
    check(tmp_path, SOURCE, hit=False, enabled=False)


@pytest.fixture
def simd(monkeypatch):
    np = pytest.importorskip("numpy")
    from _recompyler_adapter import adapter

    if not hasattr(adapter, "run_array_simd"):
        pytest.skip("requires the Windows SIMD adapter")
    execute = adapter.run_array_simd
    x = np.arange(4, dtype="float64")
    result = execute((("add", (0, 0), 0),), (x,), (x.copy(),), 0, 1, 1)
    if result is None:
        pytest.skip("AVX2 or executable pages unavailable")
    monkeypatch.setenv("RECOMPYLER_ARRAY_SIMD", "1")
    return execute


def test_simd_runner_and_opt_out(tmp_path, simd, monkeypatch):
    text = """\
import numpy as np
original = x = np.linspace(0.05, 0.95, 257*401).reshape(257, 401)
original.flags.writeable = False
y = x
for i in range(48):
    x = 0.85 * x + 0.1 * y
    y = np.maximum(x, y)
print(i, x.shape, y.shape, x.tobytes().hex(), y.tobytes().hex(), original.tobytes().hex())
"""
    check(tmp_path, text, hit=True, backend="avx2", repeat=True)
    monkeypatch.setenv("RECOMPYLER_ARRAY_SIMD", "0")
    check(tmp_path, text, hit=True, backend="numpy")


@pytest.mark.parametrize("native", [False, True])
def test_hoisted_named_values_keep_shape_and_storage(tmp_path, simd, monkeypatch, native):
    monkeypatch.setenv("RECOMPYLER_ARRAY_SIMD", str(int(native)))
    check(tmp_path, """\
import numpy as np
data = np.linspace(-1, 1, 257 * 401).reshape(257, 401)
data.flags.writeable = False
x = y = data
for i in range(48):
    z = np.tanh(y + 0.25)
    w = np.cos(z)
    x = 0.8 * x + z - w
print(i, np.shares_memory(z, w), np.shares_memory(x, data))
for a in (data, x, z, w):
    print(a.shape, a.flags.owndata, a.flags.writeable, a.tobytes().hex())
""", hit=True, backend="avx2" if native else "numpy", hoisted=3)


@pytest.mark.parametrize("expression,backend,hoisted", [
    ("0.9 * x + y * 0.1", "avx2", 0),
    ("0.9 * x + np.sqrt(y + 1.0)", "avx2", 2),
    ("0.9 * x + np.sqrt(y)", "avx2", 1),
    ("0.9 * x + np.sin(y) * 0.1", "avx2", 2),
    ("np.tanh(x) + np.sin(y) * 0.1", "numpy", 2),
    ("0.9 * x + np.sqrt(np.sqrt(y + 1.0)) * 0.1", "avx2", 4),
    ("np.sin(x) + np.cos(x) * 0.1", "numpy", 0),
])
def test_select_recurrence_kernel(tmp_path, simd, expression, backend, hoisted):
    check(tmp_path, f"""\
import numpy as np
x = y = np.linspace(0.1, 0.9, 65539)
for i in range(64):
    x = {expression}
print(i, x.tobytes().hex(), y.tobytes().hex())
""", hit=True, backend=backend, hoisted=hoisted)


@pytest.mark.parametrize("body", [
    "x = x * 0.25 + np.log(y)",
    "x = x * 1e50 + np.sin(y)",
    "x = x * 0.25 + np.sqrt(y)",
])
def test_hoist_failure_replays_original_warnings(tmp_path, simd, body):
    check(tmp_path, f"""\
import numpy as np
x = y = np.linspace(-0.9, 0.9, 65539)
for i in range(64):
    {body}
print(i, x.tobytes().hex(), y.tobytes().hex())
""", hit=False)


def test_randomized_phase_boundaries(simd):
    import numpy as np
    from recompyler._array_program import split_steps
    from recompyler._array_loops import plans, _bind, _split_run, _native

    rng = random.Random(1214)
    core = np._core._multiarray_umath
    src = np.linspace(-0.98, 0.98, 65539)
    src[1] = -0.0
    env = dict(x=src, y=src, np=np)
    frame = SimpleNamespace(f_locals=env, f_globals=env)
    counts = [0, 0]
    unhoisted = 0
    for case in range(300):
        # Retain the original cheap controls and cover prefixes that still
        # qualify under the register cost rule, including a single division.
        if case < 180:
            fixed = rng.choice(("np.abs(y)", "np.square(y)", "np.sin(y)", "y * 0.2"))
        else:
            fixed = rng.choice(("y / 2.0", "np.sqrt(np.square(y))", "np.square(y) + 0.125"))
        moving = rng.choice(("x * 0.5", "np.abs(x)", "np.tanh(x)", "-x"))
        expr = rng.choice((f"{moving} - {fixed}", f"{fixed} + {moving}",
                           f"({moving} + {fixed}) * 0.5 - {fixed}"))
        source = f"for i in range(64):\n    x = {expr}\nresult = x"
        code = compile(source, "random.py", "exec")
        plan, = plans(code).values()
        program = plan[3]
        _, values, instructions = _bind(frame, np, core, program, 64)
        split = split_steps(program)
        assert split is not None
        shape = (11, 13)
        inputs = [x[:143] if type(x) is np.ndarray else x for x in values]
        small = dict(x=src[:143], y=src[:143], np=np)
        exec(code, small)
        for side, result in enumerate((
            _native(core, program, inputs, shape, 64, 3, split),
            _split_run(np, core, program, inputs, instructions, shape, 64, 1, split),
        )):
            if result is not None:
                assert result[0][0].tobytes() == small["result"].tobytes(), source
                counts[side] += int(result[-1] > 0)
                unhoisted += int(side == 0 and result[-1] == 0)
    assert unhoisted >= 30
    assert counts[0] >= 30 and counts[1] >= 120, counts


def test_native_prefix_requires_proven_independence_and_pinned_storage(simd):
    import numpy as np
    x = np.arange(1, 38, dtype="float64")
    out = np.full_like(x, -1)
    ops = (("sqrt", (1,), 2), ("add", (0, 2), 0))
    for count in (-1, 2, 10):
        assert simd(ops, (x, x), (out,), 1, 9, 1, True, count) is None
    invalid = [
        (("sqrt", (0,), 2), ("add", (0, 2), 0)),  # reads changing output
        (("sqrt", (1,), 0), ("add", (0, 1), 0)),  # overwritten by body
        (("sqrt", (0,), 0), ("add", (0, 1), 2)),  # self-dependence
    ]
    for schedule in invalid:
        assert simd(schedule, (x, x), (out,), 1, 9, 1, True, 1) is None
    assert simd(ops, (x, x), (out,), 5, 9, 1, True, 1) is None
    assert (out == -1).all()
    assert type(simd(ops, (x, x), (out,), 1, 9, 2, True, 1)) is int
    expected = x
    for _ in range(9):
        expected = expected + np.sqrt(x)
    assert out.tobytes() == expected.tobytes()


def test_simd_wide_arithmetic_and_transcendental_fallback(tmp_path, simd):
    check(tmp_path, SOURCE, hit=True, backend="numpy", workers=3)
    check(tmp_path, SOURCE.replace("100003", "262144"), hit=True, backend="numpy", workers=4)
    check(tmp_path, SOURCE.replace("100003", "524288"), hit=True, backend="numpy", workers=6)
    two_pass = SOURCE.replace("100003", "524288").replace("0.02 * x", "0.02 * np.cos(x)")
    check(tmp_path, two_pass, hit=True, backend="numpy", workers=8)
    wide = "((x + 0.5) * 0.3 - 0.1) / 1.2 + 0.2 + 0.04"
    check(tmp_path, SOURCE.replace("np.sin(x) + 0.02 * x", wide), hit=True, backend="avx2")


def test_wide_multi_output_runner(tmp_path, simd):
    check(tmp_path, """\
import numpy as np
src = np.linspace(-1, 1, 257 * 401).reshape(257, 401)
src.flags.writeable = False
a = b = c = d = e = f = g = h = src
for step in range(48):
    a = 0.8 * a + 0.1 * b
    b = 0.7 * b + 0.2 * c
    c = 0.6 * c + 0.3 * d
    d = 0.5 * d + 0.4 * e
    e = 0.4 * e + 0.5 * f
    f = 0.3 * f + 0.6 * g
    g = 0.2 * g + 0.7 * h
    h = np.absolute(a) - 0.1 * h
print(step)
for array in (src,a,b,c,d,e,f,g,h):
    print(array.shape, array.tobytes().hex())
""", hit=True, backend="avx2", repeat=True)


@pytest.mark.parametrize("workers", [1, 2, 3, 8])
def test_simd_uneven_slices_and_multiple_outputs(simd, workers):
    import numpy as np

    schedule = (("multiply", (2, 0), 5), ("subtract", (3, 0), 0),
                ("multiply", (5, 0), 0), ("square", (0,), 1),
                ("add", (1, 4), 1), ("sqrt", (1,), 1))
    for n in (32, 33, 34, 35, 997, 65539):
        # Use unaligned slices with sentinel elements on either side.
        x = np.linspace(0.05, 0.95, n + 1)[1:]
        before = x.tobytes()
        a, b = np.full((2, n + 2), -42.0)
        elapsed = simd(schedule, (x, None, 3.72, 1, 0.01),
                       (a[1:-1], b[1:-1]), 1, 64, workers)
        assert type(elapsed) is int and elapsed >= 0
        expected = x
        for _ in range(64):
            expected = 3.72 * expected * (1 - expected)
        assert x.tobytes() == before
        assert a[1:-1].tobytes() == expected.tobytes()
        assert b[1:-1].tobytes() == np.sqrt(expected**2 + 0.01).tobytes()
        assert a[0] == a[-1] == b[0] == b[-1] == -42


@pytest.mark.parametrize("name", ["add", "subtract", "multiply", "divide", "minimum", "maximum"])
def test_simd_signed_zero_and_operand_order(simd, name):
    import numpy as np

    x = np.array([0., -0., 0.125, -0.5] * 17)
    result = np.empty_like(x)
    for y in ([0., -0., -1.5, x[::-1].copy()] if name != "divide" else [2.0, -1.5]):
        elapsed = simd(((name, (0, 1), 0),), (x, y), (result,), 0, 1, 3)
        assert type(elapsed) is int
        assert result.tobytes() == getattr(np, name)(x, y).tobytes()


def test_simd_exception_flags_and_recovery(simd):
    import numpy as np

    output = np.zeros(129)
    for op, bad, factor in (("divide", 0., 1.), ("multiply", 1e308, 2.),
                            ("multiply", 1e-307, 1e-307), ("sqrt", -1., 1.)):
        x = np.ones_like(output)
        x[-1] = bad
        args = (0,) if op == "sqrt" else (1, 0)
        schedule = ((op, args, 0),)
        assert simd(schedule, (x, factor), (output,), 0, 1, 8) is False
        x[-1] = 1.
        assert type(simd(schedule, (x, factor), (output,), 0, 1, 8)) is int


@pytest.mark.parametrize("name", ["negative", "absolute", "fabs"])
def test_simd_sign_operations(simd, name):
    import numpy as np

    x = np.array([0., -0., 0.125, -0.5] * 19)
    result = np.empty_like(x)
    schedule = ((name, (0,), 0),)
    assert type(simd(schedule, (x,), (result,), 0, 3, 3)) is int
    assert result.tobytes() == getattr(np, name)(x).tobytes()
    assert type(simd(schedule, (x,), (result,), 63, 1, 1)) is int
    assert result.tobytes() == getattr(np, name)(x).tobytes()
    assert simd(schedule, (x,), (result,), 64, 1, 1) is None


@pytest.mark.parametrize("name", ["rint", "ceil", "floor", "trunc", "reciprocal"])
def test_simd_rounding_and_reciprocal(simd, name):
    import numpy as np

    x = np.arange(-32, 32.5, 0.5)
    x[64] = -0.0
    x[0:4] = [2.0**52, -(2.0**52), 0.25, -0.25]
    out = np.empty_like(x)
    schedule = ((name, (0,), 0),)
    if name == "reciprocal":
        assert simd(schedule, (x,), (out,), 0, 1, 8) is False
        x[64] = 1.37
    for scratch in (0, 63):
        assert type(simd(schedule, (x,), (out,), scratch, 1, 8)) is int
        assert out.tobytes() == getattr(np, name)(x).tobytes()


def test_simd_mixed_rounding_and_alias_guards(tmp_path, simd):
    body = """x = np.true_divide(np.rint(x * 31.0), 32.0)
    x = np.reciprocal(np.abs(x) + 1.125) + np.floor(x) * 0.03
    x = np.trunc(x * 32.0) / 32.0 + np.ceil(x) * 0.125"""
    text = SOURCE.replace("x = np.sin(x) + 0.02 * x", body)
    check(tmp_path, text, hit=True, backend="avx2")
    check(tmp_path, text.replace("for i", "np.abs = lambda v: v * 0.5\nfor i"), hit=False)


def test_wide_reciprocal_and_sign_at_slot_limit(simd):
    import numpy as np

    x = np.linspace(-2, -0.5, 197)
    out = np.empty_like(x)
    schedule = (("absolute", (0,), 63), ("reciprocal", (63,), 0))
    assert type(simd(schedule, (x,), (out,), 63, 3, 8)) is int
    ref = x
    for _ in range(3):
        ref = np.reciprocal(np.absolute(ref))
    assert out.tobytes() == ref.tobytes()


def test_highest_spill_slot_and_fp_replay(simd):
    import numpy as np

    x = np.linspace(0.1, 1.0, 259)
    y = x.copy()
    result = np.empty_like(x)
    ops = (("negative", (0,), 63), ("multiply", (0, 1), 62),
           ("add", (0, 2), 61), ("maximum", (0, 3), 60),
           ("minimum", (60, 61), 59), ("add", (59, 62), 58),
           ("add", (58, 63), 57), ("divide", (57, 4), 0))
    scalar = (0.75, 0.2, 0.25)
    expected = x
    for _ in range(7):
        u = np.minimum(np.maximum(expected, 0.25), expected + 0.2)
        expected = ((u + expected * 0.75) + (-expected)) / y
    assert type(simd(ops, (x, *scalar, y), (result,), 59, 7, 8)) is int
    assert result.tobytes() == expected.tobytes()
    y[-1] = 0
    assert simd(ops, (x, *scalar, y), (result,), 59, 7, 8) is False


def test_randomized_wide_schedules(simd):
    """Exercise last reads, scratch redefinitions and spilled loop state."""
    import numpy as np

    rng = random.Random(2048)
    x = np.linspace(-0.5, 0.75, 131)
    for trial in range(500):
        nout = rng.randrange(1, 9)
        initial = [x + i / 16 for i in range(nout)]
        initial += [x, x[::-1].copy(), 0.25, -0.125, 1.0]
        ntemp = rng.randrange(2, 13)
        slots = initial + [None] * ntemp
        ready = list(range(nout + 2))
        temps = list(range(len(initial), len(slots)))
        outputs = list(range(nout))
        rng.shuffle(outputs)
        destinations = temps + rng.choices(temps + outputs, k=rng.randrange(33 - ntemp - nout)) + outputs
        schedule = []
        for dst in destinations:
            name = rng.choice(("add", "multiply", "subtract", "minimum", "maximum", "negative", "fabs"))
            args = (rng.choice(ready),)
            if name not in ("negative", "fabs"):
                args += (rng.choice(ready + [nout + 2, nout + 3, nout + 4]),)
            schedule.append((name, args, dst))
            if dst not in ready:
                ready.append(dst)
        steps = rng.randrange(1, 8)
        arrays = tuple(np.empty_like(x) for _ in outputs)
        elapsed = simd(tuple(schedule), tuple(initial), arrays, ntemp, steps, rng.randrange(1, 9))
        try:
            with np.errstate(all="raise"):
                for _ in range(steps):
                    for name, args, dst in schedule:
                        slots[dst] = getattr(np, name)(*(slots[a] for a in args))
        except FloatingPointError:
            assert elapsed is False, trial
            continue
        assert type(elapsed) is int, trial
        for actual, expected in zip(arrays, slots):
            assert actual.tobytes() == expected.tobytes(), (trial, schedule)


def test_randomized_simd_schedules(simd):
    import numpy as np

    rng = random.Random(1214)
    x = np.linspace(-0.75, 0.75, 1031)
    y = np.linspace(0.75, -0.75, x.size)
    out = (np.empty_like(x), np.empty_like(y))
    for trial in range(100):
        schedule = []
        slots = [x, y, 0.25, -0.125, None, None]
        for dest in [4, 5, *rng.choices([0, 1, 4, 5], k=trial % 24), 0, 1]:
            name = rng.choice(("add", "subtract", "multiply", "minimum", "maximum"))
            ready = [0, 1] if not schedule else ([0, 1, 4] if len(schedule) == 1 else [0, 1, 4, 5])
            src = rng.choice(ready), rng.choice(ready + [2, 3])
            schedule.append((name, src, dest))
        steps = rng.randrange(1, 5)
        elapsed = simd(tuple(schedule), tuple(slots[:4]), out, 2, steps, rng.randrange(1, 9))
        try:
            with np.errstate(all="raise"):
                for _ in range(steps):
                    for name, (a, b), dest in schedule:
                        slots[dest] = getattr(np, name)(slots[a], slots[b])
        except FloatingPointError:
            assert elapsed is False, (trial, schedule)
            continue
        assert type(elapsed) is int, (trial, schedule)
        for result, ref in zip(out, slots):
            assert result.tobytes() == ref.tobytes(), (trial, schedule)


def test_simd_rejects_invalid_bindings(simd):
    import numpy as np

    x = np.ones(100)
    out = np.zeros_like(x)
    valid = (("add", (0, 1), 0),)
    for schedule in ((), valid * 33, (("add", (0, 1), 1),), (("multiply", (0, 2), 0),),
                     (("sin", (0,), 0),), (("square", (0,), -1),), (("add", (0,), 0),)):
        assert simd(schedule, (x, 1.), (out,), 1, 32, 1) is None
    assert simd(valid, (x, 1.), (x,), 0, 32, 1) is None
    assert simd(valid, (x[1:], 1.), (x[:-1],), 0, 32, 1) is None
    assert simd(valid, (x, 1.), (out[:-1],), 0, 32, 1) is None
    assert simd(valid, (x, 1.), (out,), 63, 32, 1) is None
    assert simd(valid, (x, 1.), (out,), -1, 32, 1) is None
    assert simd(valid, (x, 1.), (out,), 0, 0, 1) is None
    assert simd(valid, (x, 1.), (out,), 0, 32, 0) is None
    assert not out.any() and x.min() == x.max() == 1.


def test_jit_filter_is_limited_to_automatic_installed_dependencies():
    from _recompyler_run import _defer_dependency

    def code_at(path, expr):
        source = f"def kernel(x):\n    for i in range(32):\n        x = {expr}\n    return x"
        namespace = {}
        exec(compile(source, path, "exec"), namespace)
        for _ in range(40):
            namespace["kernel"](1)
        return namespace["kernel"].__code__

    path = os.path.abspath("Lib/site-packages/example.py")
    heavy = code_at(path, "abs(abs(abs(abs(abs(abs(abs(x)))))))")
    numeric = code_at(path, "x + i")
    entry = (4, 0)
    assert _defer_dependency(heavy, entry, "main.py", "auto", "auto")
    assert not _defer_dependency(numeric, entry, "main.py", "auto", "auto")
    assert not _defer_dependency(heavy, entry, path, "auto", "auto")
    assert not _defer_dependency(heavy, entry, "main.py", "eager", "auto")
    assert not _defer_dependency(heavy, entry, "main.py", "auto", "full")
    assert not _defer_dependency(heavy.replace(co_filename="local.py"), entry, "main.py", "auto", "auto")
