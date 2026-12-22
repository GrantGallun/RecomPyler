"""Use the shared numeric builder on checked standalone scalar requests."""
import builtins
from pathlib import Path
import runpy
import struct

import pytest

from recompyler import _stencil_compile as backend, _stencil_ops as st
from test_native_opcode_worker import worker


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
I, F = st.ST_ARG_I64, st.ST_ARG_F64


def code_for(expr):
    namespace = {}
    exec("def calc(x,y): return " + expr, namespace)
    return namespace["calc"]


@pytest.mark.parametrize("expr,kinds", [
    ("x", (I,I)), ("-x", (F,I)), ("-0.0", (I,I)), ("x//8", (I,I)),
    ("x%8", (I,I)), ("x%-2", (I,I)), ("x/(y+1)", (I,I)), ("x/7", (I,I)),
    ("x*y+3", (I,I)), ("(x*17-y)&255", (I,I)), ("(x+y)*(x-y)", (F,I)),
    ("x+y", (I,F)), ("x-y", (F,F)), ("x/y", (I,F)), ("x&y", (I,I)),
    ("x<<3", (I,I)), ("x>>y", (I,I)), ("x//0", (I,I)), ("x%0", (I,I)),
    ("x**y", (I,I)), ("x**-3", (I,I)), ("(x+y)**2", (I,I)),
    ("x%y", (I,F)), ("x%y", (F,I)), ("x%y", (F,F)), ("x%2.5", (I,I)),
])
def test_scalar_bundle_matches_existing_lowering(expr, kinds):
    fn = code_for(expr)
    code = fn.__code__
    spec = st._StencilPlan(code).scalar_entry(code, kinds)
    assert spec and spec == backend.compile_print_entry(fn, kinds)


@pytest.mark.parametrize("expr", [
    "True", "None", "x**0.5", "x==y", "x if x else y", "(x,y)", "x.real",
    "1e999", "abs(x)", "x[y]", "x+True", "x//2.5", "x+9223372036854775808",
])
def test_specialized_or_unproven_expressions_stay_with_regular_compiler(expr):
    code = code_for(expr).__code__
    assert st._StencilPlan(code).scalar_entry(code, (I,I)) is None


def test_argument_kind_and_code_identity_rechecked():
    code = code_for("x+y").__code__
    shared = st._StencilPlan(code)
    assert shared.scalar_entry(code, (I,I))[2][-1][0] == st.ST_RET_I64
    assert shared.scalar_entry(code, (F,I))[2][-1][0] == st.ST_RET_F64
    assert shared.scalar_entry(code, (I,)) is None
    assert shared.scalar_entry(code, (I,st.ST_ARG_I64_SEQ_RO)) is None
    assert shared.scalar_entry(code.replace(), (I,I)) is None


@pytest.mark.parametrize("expr", ["x>y", "x==y", "x if y else 1"])
def test_decline_keeps_decode_for_full_entry(monkeypatch, expr):
    fn = code_for(expr)
    code = fn.__code__
    shared = st._StencilPlan(code)
    assert shared.scalar_entry(code, (I,I)) is None
    assert shared.decoded is not None
    expected = backend.compile_print_entry(fn, (I,I))
    monkeypatch.setattr(backend, "_expand_bytecode", lambda *a: pytest.fail("second decode"))
    assert expected and backend.compile_print_entry(fn, (I,I), plan=shared) == expected


@pytest.mark.parametrize("expr", ["x@y", "x[y]", "True", "x>y", "(x,y)"])
def test_unrelated_operations_skip_builder(monkeypatch, expr):
    from recompyler import _scalar_region
    monkeypatch.setattr(_scalar_region, "_compile_scalar_entry", lambda *a: pytest.fail("extra lowering"))
    code = code_for(expr).__code__
    assert st._StencilPlan(code).scalar_entry(code, (I,I)) is None


def test_runtime_slots_do_not_require_full_backend(monkeypatch):
    original = builtins.__import__
    def check(name, globals=None, locals=None, fromlist=(), level=0):
        if name.endswith("_stencil_compile") or "_stencil_compile" in (fromlist or ()):
            pytest.fail("loaded full backend")
        return original(name, globals, locals, fromlist, level)
    monkeypatch.setattr(builtins, "__import__", check)
    data = plan("import sys\ndef f(x,y): return (x*7+y)&31\nprint(f(int(sys.argv[1]),int(sys.argv[2])))")
    assert struct.unpack_from("<4I", data)[1:3] == (2,0)
    assert plan("print(-0.0)")
    assert plan("import sys\nprint(int(sys.argv[1])**2)")
    assert plan("import sys\nprint(float(sys.argv[1])%3)")


def test_local_alias_is_immutable():
    def calc(x, y):
        t = x*y
        saved = t
        t += x
        return t-saved
    code = calc.__code__
    _, _, rows, _ = st._StencilPlan(code).scalar_entry(code, (I,I))
    product, total, difference, end = rows
    assert product[3] != total[3]
    assert difference[1:3] == (total[3], product[3])
    assert end[1] == difference[3]


def test_published_value_blocks_mask_fusion():
    def calc(x, y):
        z = x*y
        return (z+5)&127
    code = calc.__code__
    _, _, rows, _ = st._StencilPlan(code).scalar_entry(code, (I,I))
    assert st.ST_IMUL in {r[0] for r in rows}
    assert st.ST_IMUL_ADD_MASK not in {r[0] for r in rows}


def test_slot_pressure_preserves_regular_retry():
    body = "\n".join(f"    u{i} = x+{i}" for i in range(130))
    space = {}
    exec(f"def f(x):\n{body}\n    return u129", space)
    code = space["f"].__code__
    assert st._StencilPlan(code).scalar_entry(code, (I,)) is None


def augmented(op, left, right):
    return (f"import sys\ndef calc(x,y):\n    x {op}= y\n    return x\n"
            f"print(calc({left}(sys.argv[1]), {right}(sys.argv[2])))\n")


@pytest.mark.parametrize("op,left,right", [
    ("**", "int", "int"), ("%", "float", "float"),
    ("%", "float", "int"), ("%", "int", "float"),
])
def test_augmented_numeric_rebinding(op, left, right):
    source = augmented(op, left, right)
    direct = source.replace(f"x {op}= y\n    return x", f"return x {op} y")
    assert plan(source) and plan(source) == plan(direct)


@pytest.mark.parametrize("kinds", [(F,I), (I,F), (F,F)])
def test_noninteger_power_does_not_use_integer_helper(kinds):
    code = code_for("x**y").__code__
    assert st._StencilPlan(code).scalar_entry(code, kinds) is None


@pytest.mark.parametrize("arg,left,right", [(8,I,I), (21,I,I), (6,I,F), (19,F,F)])
def test_partial_regions_do_not_acquire_standalone_helpers(arg, left, right):
    from recompyler._scalar_region import Decline, ScalarBuilder
    build = ScalarBuilder(code_for("x+y").__code__)
    with pytest.raises(Decline):
        build.binary(arg, (left, 0), (right, 1))
    assert not build.rows


@pytest.mark.parametrize("op,left,right,cases", [
    ("**", "int", "int", [
        (2, 9, "512"), (-2, 63, "-9223372036854775808"), (2, -2, "0.25"),
        (-2, 64, "18446744073709551616"), (0, -1, None), (0, 0, "1"),
    ]),
    ("%", "int", "float", [
        (0, -2.5, "-0.0"), (3, -2.5, "-2.0"), (2**53+1, 3.5, str((2**53+1) % 3.5)),
        (3, -0.0, None), (11, 0.125, "0.0"),
    ]),
])
def test_augmented_checked_replay(worker, tmp_path, op, left, right, cases):
    engine, _ = worker
    path = tmp_path / "mixed.py"
    path.write_text(augmented(op, left, right))
    for x, y, output in cases:
        result = engine.run(path, [str(x), str(y)], timeout=15)
        if output is None:
            assert result.returncode and not result.stdout and b"ZeroDivisionError" in result.stderr
            assert result.route == "child"
        else:
            assert not result.returncode and not result.stderr
            assert result.stdout.splitlines() == [output.encode()]
    assert result.route == "reused"


@pytest.mark.parametrize("right", ["int", "float"])
def test_negative_remainder_operand(worker, tmp_path, right):
    engine, _ = worker
    path = tmp_path / "signed.py"
    source = augmented("%", "float", right).replace("x %= y\n    return x", "return -x % y")
    assert plan(source)
    path.write_text(source)
    for x, y in [(4.0,-2), (3.25,2), (-2.5,-3), (-0.0,2)]:
        result = engine.run(path, [str(x), str(y)], timeout=15)
        assert not result.returncode and not result.stderr
        assert result.stdout.splitlines() == [str(-x % y).encode()]
    assert result.route == "reused"
