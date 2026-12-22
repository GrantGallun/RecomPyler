"""Observe bytecode dispatch independently of native route selection."""
import runpy
from pathlib import Path

import pytest

from recompyler import _stencil_compile as st
from test_native_opcode_worker import worker

ROOT = Path(__file__).resolve().parents[1]
driver = runpy.run_path(str(ROOT / "tools/_native_run.py"))
cases = runpy.run_path(str(ROOT / "tools/kernel_lab/native_opcode_cases.py"))["CASES"]


@pytest.mark.parametrize("name", (
    "module_names private_globals store_deref delete_deref class_scope annotation_scope "
    "setup_annotations load_build_class load_super_attr load_special exception_group mapping_get "
    "raise_varargs reraise with_except_start cleanup_throw delegate async_for await_value "
    "import_name import_from"
).split())
def test_direct(monkeypatch, name):
    seen = set()
    monkeypatch.setattr(st, "_direct_site", seen.add)
    source = (ROOT / "tools/kernel_lab/opcode_examples" / (name + ".py")).read_bytes()
    if name == "setup_annotations":
        # Provider validation happens in prepare(), which requires the worker.
        assert driver["_direct_frames"](driver["_parse"](source))
    else:
        assert driver["plan"](source)
    assert set(cases[name][2]) <= seen


def test_raw_frame_handlers_match_cpython_exception_table():
    import dis
    from recompyler._stencil_frames import exception_entries
    from types import CodeType

    def visit(code):
        assert list(exception_entries(code)) == list(dis.Bytecode(code).exception_entries)
        for item in code.co_consts:
            if isinstance(item, CodeType):
                visit(item)

    for name in cases:
        script = ROOT / "tools/kernel_lab/opcode_examples" / (name + ".py")
        visit(compile(script.read_bytes(), str(script), "exec"))


def test_direct_before_rewrites(monkeypatch):
    from recompyler import (_native_class_scope, _native_exceptions, _native_immediate,
                            _native_protocols, _native_tree)

    def forbidden(*args, **kw):
        pytest.fail("direct lowering used the source fallback")

    for mod in (_native_exceptions, _native_immediate, _native_class_scope, _native_protocols):
        monkeypatch.setattr(mod, "normalize", forbidden)
    monkeypatch.setattr(_native_tree, "clone", forbidden)
    for name in ("class_scope", "load_super_attr", "load_special", "async_for",
                 "reraise", "mapping_get", "with_except_start", "delegate"):
        source = (ROOT / "tools/kernel_lab/opcode_examples" / (name + ".py")).read_bytes()
        assert driver["plan"](source)


def test_direct_tuple_handler(monkeypatch):
    source = """def score(n):
    total = 0
    for i in range(n):
        try:
            if i % 3:
                raise IndexError
            total += i
        except (ValueError, LookupError):
            total += 2
    return total
print(score(17))"""
    sites = set()
    monkeypatch.setattr(st, "_direct_site", sites.add)
    assert driver["plan"](source)
    assert {"CHECK_EXC_MATCH", "RAISE_VARARGS", "PUSH_EXC_INFO", "POP_EXCEPT"} <= sites


@pytest.mark.parametrize("name,before,after", [
    ("raise_varargs", "except LookupError:", "except ArithmeticError:"),
    ("mapping_get", "raise KeyError(key)", "raise KeyError(key) from None"),
    ("exception_group", "except* ValueError:", "except* TypeError:"),
    ("class_scope", "return Spec.mode + Spec._flags_", "return Spec"),
    ("delegate", "yield from result", "yield from unknown(result)"),
    ("load_special", "pass", "return True"),
    ("cleanup_throw", "items.close()", "items.throw(ValueError)"),
    ("async_for", "send(None)", "send(3)"),
    ("await_value", "await score(i)", "await third_party(i)"),
    ("import_from", "math import", "unknown import"),
])
def test_unsupported_never_certified(monkeypatch, name, before, after):
    sites = set()
    monkeypatch.setattr(st, "_direct_site", sites.add)
    source = (ROOT / "tools/kernel_lab/opcode_examples" / (name + ".py")).read_text()
    assert before in source
    try:
        assert not driver["plan"](source.replace(before, after))
    except ValueError:
        pass
    assert not sites


@pytest.mark.parametrize("name", (
    "class_scope annotation_scope setup_annotations load_build_class load_super_attr "
    "load_special exception_group mapping_get raise_varargs reraise with_except_start "
    "cleanup_throw delegate async_for await_value"
).split())
def test_small_inputs(worker, tmp_path, name):
    import re
    import subprocess
    import sys
    engine, env = worker
    source = (ROOT / "tools/kernel_lab/opcode_examples" / (name + ".py")).read_text()
    for n in (0, 1, 31):
        path = tmp_path / f"program{n}.py"
        script, count = re.subn(r"\(\d{4,}\)", f"({n})", source)
        assert count == 1
        path.write_text(script)
        stock = subprocess.run([sys.executable, "-I", "-B", path], capture_output=True, env=env, check=True)
        for _ in range(3):
            result = engine.run(path, [], timeout=30)
            assert (result.returncode, result.stdout, result.stderr) == (0, stock.stdout, stock.stderr)
        assert result.route == "reused"


@pytest.mark.parametrize("change", [
    "total += 1 // (key - 2)",
    "total += data[key + 2]",
    "total += 1 << 62",
])
def test_checked_retry(worker, tmp_path, change):
    import subprocess
    import sys
    engine, env = worker
    source = (ROOT / "tools/kernel_lab/opcode_examples/mapping_get.py").read_text()
    path = tmp_path / "retry.py"
    path.write_text(source.replace("total += data[key]", change).replace("80000", "11"))
    stock = subprocess.run([sys.executable, "-I", "-B", path], capture_output=True, env=env)
    for _ in range(3):
        result = engine.run(path, [], timeout=30)
        assert (result.returncode, result.stdout) == (stock.returncode, stock.stdout)
        if stock.returncode:
            assert result.stderr.splitlines()[-1] == stock.stderr.splitlines()[-1]
    assert result.route == "child"


def test_reentered_loop_uses_its_own_cell_scope(monkeypatch):
    source = """def weighted(rows, keys):
    total = 0
    for row in rows:
        total += sum(row[i] * i for i in keys)
    return total
rows = [tuple(range(j, j+5)) for j in range(10)]
print(weighted(rows * 10, range(5)))"""
    sites = set()
    monkeypatch.setattr(st, "_direct_site", sites.add)
    assert driver["plan"](source)
    assert "STORE_DEREF" in sites


@pytest.mark.parametrize("body", [
    "key = n\n    table = {1: key}\n    key = 3\n    total = table[1]",
    "x = n\n    y = n+2\n    x, y = y, x\n    total = x-y",
    "total = n",
])
def test_ordered_local_values_and_tuple_match(worker, tmp_path, body):
    engine, _ = worker
    source = f"""def f(n):
    {body}
    for i in range(n):
        try:
            if i % 3:
                raise IndexError
            total += i
        except (ValueError, LookupError):
            total += 2
    return total
print(f(17))"""
    import subprocess
    import sys
    path = tmp_path / "locals.py"
    path.write_text(source)
    expected = subprocess.check_output([sys.executable, "-I", "-B", path])
    for _ in range(3):
        actual = engine.run(path, [], timeout=30)
        assert actual.returncode == 0 and actual.stdout == expected
    assert actual.route == "reused"


@pytest.mark.parametrize("divisor, opcode", [(4, st.ST_IAND), (5, st.ST_IMOD), (-4, st.ST_IMOD)])
def test_remainder_and_predicate(worker, tmp_path, divisor, opcode):
    import subprocess
    import sys
    from recompyler._stencil_frames import compile_frames

    source = f"""def count(n):
    total = 0
    for i in range(-37, n):
        try:
            if i % {divisor} == 1:
                raise KeyError
            total += 2
        except LookupError:
            total -= 1
    return total
print(count(37))"""
    spec, sites = compile_frames(compile(source, "check", "exec"))
    assert "CHECK_EXC_MATCH" in sites
    assert opcode in [row[0] for row in spec[2]]
    assert sum(st.ST_BR_ILT <= row[0] <= st.ST_BR_IGE for row in spec[2]) == 1
    engine, _ = worker
    path = tmp_path / "remainder.py"
    path.write_text(source)
    expected = subprocess.check_output([sys.executable, "-I", "-B", path])
    for _ in range(3):
        result = engine.run(path, [], timeout=30)
        assert result.returncode == 0 and result.stdout == expected
    assert result.route == "reused"
