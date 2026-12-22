"""Package attributes and lifted functions must keep their original scope."""
import ast
from _frozen_importlib import BuiltinImporter, FrozenImporter
from _frozen_importlib_external import PathFinder
import os
from pathlib import Path
import runpy
import sys

import pytest

from recompyler._native_link import link


@pytest.fixture
def linked(tmp_path, monkeypatch):
    def candidate(source, files):
        script = tmp_path / "driver.py"
        script.write_bytes(source.encode())
        for relative, data in files.items():
            file = tmp_path / relative
            file.parent.mkdir(exist_ok=True, parents=True)
            file.write_bytes(data)
        with monkeypatch.context() as context:
            context.setattr(sys, "meta_path", [BuiltinImporter, FrozenImporter, PathFinder])
            context.setattr(sys, "pycache_prefix", None)
            context.delenv("PYTHONCASEOK", raising=False)
            return link(script.read_bytes(), str(script))
    return candidate


def _check_plan(tree, expected, capsys):
    exec(compile(tree, "<linked>", "exec"), {})
    assert capsys.readouterr().out.strip() == str(expected)
    tools = Path(__file__).resolve().parents[1] / "tools"
    plan = runpy.run_path(str(tools / "_native_run.py"))["_plan_tree"]
    assert plan(tree) is not None


@pytest.mark.parametrize("binding, expression", [
    ("import rp_calc as c", "c.compute(3) + c.OFFSET"),
    ("from rp_calc import compute as fn, OFFSET", "fn(3) + OFFSET"),
    ("import rp_calc.ops as op\nfrom rp_calc import OFFSET", "op.adjust(3) + OFFSET"),
    ("from rp_calc import ops, OFFSET", "ops.adjust(3) + OFFSET"),
    ("from rp_calc import compute\nfrom rp_calc.ops import adjust", "compute(3) + adjust(3)"),
])
def test_explicit_reexports_track_each_source_once(linked, capsys, binding, expression):
    files = {
        "rp_calc/__init__.py": b"'API'\nfrom .ops import adjust as compute\nfrom .rates import SHIFT as OFFSET",
        "rp_calc/ops.py": b"from .rates import SHIFT\ndef adjust(x): return x * SHIFT",
        "rp_calc/rates.py": b"SHIFT = 5",
    }
    tree, sources = linked(f"{binding}\nprint({expression})", files)
    assert files == sources
    assert sum(isinstance(n, ast.FunctionDef) for n in tree.body) == 1
    _check_plan(tree, 20 if "OFFSET" in expression else 30, capsys)


def test_reexport_across_nested_packages(linked, capsys):
    files = {
        "rp_calc/__init__.py": b"from .core import scale",
        "rp_calc/core/__init__.py": b"from .ops import adjust as scale",
        "rp_calc/core/ops.py": b"def adjust(x): return x * 2",
    }
    tree, sources = linked("import rp_calc\nprint(rp_calc.scale(8))", files)
    assert sources == files
    _check_plan(tree, 16, capsys)


@pytest.mark.parametrize("expr, expected", [
    ("sum(op.twice(x) for x in range(n) if op.odd(x))", 18),
    ("sum(map(op.twice, filter(op.odd, range(n))))", 18),
    ("sum(map(lambda x: op.twice(x), range(n)))", 30),
    ("sum(map(op.odd, range(n)))", 3),
    ("any(op.odd(x) for x in range(n))", True),
    ("sum(op.twice(i) + x for i, x in enumerate(range(n)))", 45),
    ("sum(op.twice(i) + x for i in range(n) for x in range(i))", 130),
])
@pytest.mark.parametrize("inside", [False, True])
def test_linked_streams_resolve_the_same_declarations(linked, capsys, expr, expected, inside):
    files = {
        "rp_calc/__init__.py": b"from .ops import twice, odd",
        "rp_calc/ops.py": b"def twice(x): return x * 2\ndef odd(x): return x % 2 == 1",
    }
    source = f"import rp_calc as op\ndef run(n): return {expr}\n"
    if inside:
        files["rp_relay.py"] = source.encode()
        source = "from rp_relay import run\n"
    tree, deps = linked(source + "print(run(6))", files)
    assert deps == files
    _check_plan(tree, expected, capsys)


@pytest.mark.parametrize("expr", [
    "sum(x for x in range(x))",
    "sum(x for x in range(n)) + x",
    "sum(x for x in range(n) if missing)",
    "sum(x for x in range(y) for y in range(n))",
    "sum(i + j for i in range(n) for j in range(j))",
    "sum(x for x in range(n) if any(y for y in range(n))) + y",
    "sum(x for x in range(n) if any(y for y in range(y)))",
    "sum(op for op in range(n))",
    "sum(i for i, op in enumerate(range(n)))",
    "sum(i for i, x in enumerate(range(x)))",
    "sum(i for i, op.attr in enumerate(range(n)))",
    "sum(i for i, missing[0] in enumerate(range(n)))",
    "sum(_rp_link_1 for _rp_link_1 in range(n))",
    "sum(map(lambda op: op(n), range(n)))",
    "sum(map(lambda x: x, range(n))) + x",
    "sum(map(lambda x: x + missing, range(n)))",
    "sum(map(lambda x=missing: x, range(n)))",
    "op.f",
    "print(op.f)",
])
def test_private_targets_never_resolve_an_unbound_or_escaping_name(linked, expr):
    files = {"rp_calc.py": b"def f(x): return x",
             "rp_relay.py": f"import rp_calc as op\ndef run(n): return {expr}".encode()}
    assert linked("from rp_relay import run\nmissing = 2\nprint(run(3))", files) is None


@pytest.mark.parametrize("callback", ["map", "filter"])
def test_shadowing_cannot_receive_an_imported_callback(linked, callback):
    source = (f"from rp_calc import f\ndef run({callback}): "
              f"return sum({callback}(f, range(3)))\nprint(run(1))")
    assert linked(source, {"rp_calc.py": b"def f(x): return x"}) is None


def test_initializer_only_change_invalidates_linked_plan(linked, capsys):
    tools = Path(__file__).resolve().parents[1] / "tools"
    key = runpy.run_path(str(tools / "_native_run.py"))["_linked_key"]
    source = "from rp_calc import apply\nprint(apply(5))"
    files = {"rp_calc/ops.py": b"def inc(x): return x + 1\ndef dec(x): return x - 1"}
    keys = []
    for field, expected in [("inc", 6), ("dec", 4)]:
        files["rp_calc/__init__.py"] = f"from .ops import {field} as apply".encode()
        tree, sources = linked(source, files)
        keys.append(key(bytes(32), sources))
        _check_plan(tree, expected, capsys)
    assert keys[0][0] == keys[1][0]  # same dependency paths
    assert keys[0][1] != keys[1][1]  # different graph digest


@pytest.mark.parametrize("initializer", [
    b"print('effect')\nfrom .ops import apply",
    b"from .ops import apply\nraise Exception()",
    b"from .ops import *",
    b"from .ops import apply as ops",
    b"from .ops import apply as __getattr__",
    b"from .ops import apply\nfrom .ops import apply",
    b"from .ops import apply as f\nfrom .other import apply as f",
    b"from .ops import unknown",
    b"from . import ops",
    b"from ..ops import apply",
    b"from .ops import apply\napply = 0",
    b"from .ops import apply as other\nfrom .other import apply",
    b"from .other import apply\nfrom .ops import apply as other",
])
def test_ambiguous_or_effectful_package_declines_even_for_direct_child(linked, initializer, capsys):
    files = {
        "rp_calc/__init__.py": initializer,
        "rp_calc/ops.py": b"def apply(x): return x",
        "rp_calc/other.py": b"def apply(x): return x + 1",
    }
    assert linked("from rp_calc.ops import apply\nprint(apply(2))", files) is None
    assert not capsys.readouterr().out


@pytest.mark.parametrize("reason", ["cycle", "partial", "loaded", "custom_finder", "collision"])
def test_ambiguous_package_lookup_declines(linked, tmp_path, monkeypatch, reason):
    files = {
        "rp_calc/__init__.py": b"from .ops import apply",
        "rp_calc/ops.py": b"def apply(x): return x",
    }
    source = "from rp_calc import apply\nprint(apply(2))"
    if reason == "cycle":
        files["rp_calc/ops.py"] = b"from .ops import apply"
    elif reason == "partial":
        files["rp_calc/ops.py"] = b"from rp_calc import apply"
    elif reason == "loaded":
        monkeypatch.setitem(sys.modules, "rp_calc.ops", None)
    elif reason == "custom_finder":
        monkeypatch.setitem(sys.path_importer_cache, str(tmp_path / "rp_calc"), object())
    else:
        files["rp_calc/apply.py"] = b"def run(x): return x + 7"
        source = "import rp_calc.apply as op\nprint(op.run(2))"
    assert linked(source, files) is None


HELPER = b"""\
def adjust(x):
    def blend(k):
        return x * k
    return blend(3)
"""


def test_closures_lift_independently_across_library_boundaries(linked, capsys):
    files = {
        "rp_calc/__init__.py": b"from .ops import adjust",
        "rp_calc/ops.py": HELPER,
        "rp_bonus.py": HELPER.replace(b"x * k", b"x + k"),
    }
    source = """\
from rp_calc import adjust
import rp_bonus
def apply(x):
    def blend(k):
        return adjust(x) + rp_bonus.adjust(k)
    return blend(5)
print(apply(4))
"""
    tree, sources = linked(source, files)
    assert sources == files
    assert not any(isinstance(n, ast.FunctionDef) and n not in tree.body for n in ast.walk(tree))
    _check_plan(tree, 20, capsys)


def test_stateless_receiver_inside_closure_calls_linked_helper(linked, capsys):
    source = """\
from rp_calc import adjust
class Invoice:
    def total(self, n):
        return adjust(n) + 1
def compute(seed):
    def step(k):
        return Invoice().total(seed + k)
    return step(2)
print(compute(4))
"""
    tree, _ = linked(source, {"rp_calc.py": HELPER})
    _check_plan(tree, 19, capsys)


@pytest.mark.parametrize("source", [
    "import rp_calc\nprint(rp_calc._rp_closure_0(1, 2))",
    "from rp_calc import _rp_closure_0 as adjust\nprint(adjust(1, 2))",
])
def test_lifted_names_are_not_module_attributes(linked, source):
    assert linked(source, {"rp_calc.py": HELPER}) is None


@pytest.mark.parametrize("helper", [
    HELPER.replace(b"return blend(3)", b"return blend"),
    HELPER.replace(b"x * k", b"x * k + caller(k)"),
    HELPER.replace(b"x * k", b"x * k + _rp_link_0(k)"),
    HELPER.replace(b"return x * k", b"nonlocal x\n        x += k\n        return x"),
    HELPER.replace(b"def blend(k)", b"def blend(k=print(4))"),
])
def test_escaping_effectful_or_undefined_closure_declines(linked, helper, capsys):
    source = "from rp_calc import adjust\ndef caller(x): return 7\nprint(adjust(4))"
    assert linked(source, {"rp_calc.py": helper}) is None
    assert not capsys.readouterr().out


def test_bind_after_resolving_all_reexports_and_keyword_values(linked, capsys):
    files = {
        "rp_calc/__init__.py": b"from .ops import adjust as scale",
        "rp_calc/ops.py": b"def triple(n): return n * 3\n"
                          b"def adjust(x, tag=object(), *, factor=3, shift=-1):\n"
                          b"    return x * factor + shift\n",
    }
    source = """\
from rp_calc import scale
import rp_calc.ops as op
def run(x, increment=2):
    return scale(x, factor=op.triple(increment)) + op.adjust(x, tag=None)
print(run(5))
"""
    tree, sources = linked(source, files)
    assert sources == files
    assert not any(isinstance(n, ast.keyword) for n in ast.walk(tree))
    _check_plan(tree, 43, capsys)


def test_bind_across_helper_calls_with_unused_variadics(linked, capsys):
    files = {
        "rp_ops.py": b"def score(a, /, b=2, *extra, c=3, **opts): return a * b - c",
        "rp_calc.py": b"from rp_ops import score\n"
                      b"def apply(x): return score(x, 5, object(), c=4, tag='skip')",
    }
    tree, sources = linked("from rp_calc import apply\nimport rp_ops\n"
                           "print(apply(13) + rp_ops.score(3))", files)
    assert sources == files
    _check_plan(tree, 64, capsys)


@pytest.mark.parametrize("module", [
    b"def apply(x, tag=print('init')): return x",
    b"def apply(x, *, tag=missing): return x",
    b"def apply(x, tag=LATE): return x\nLATE = 7",
    b"def apply(x, *, factor=rp_ops.K): return x * factor\nimport rp_ops",
    b"import rp_ops\ndef apply(x, tag=rp_ops.make()): return x",
    b"from rp_ops import make as object\ndef apply(x, tag=object()): return x",
    b"def object(): return 0\ndef apply(x, tag=object()): return x",
    b"def apply(x, *, tag=object()): return tag",
    b"def apply(x, *extra): return x + len(extra)",
    b"def apply(x, **opts): return x + len(opts)",
    b"def apply(x, *, required): return x",
])
def test_reject_unsafe_defaults_before_resolving_library_names(linked, module, capsys):
    files = {"rp_calc.py": module, "rp_ops.py": b"K=2\ndef make(): return print(7)"}
    assert linked("from rp_calc import apply\nprint(apply(4))", files) is None
    assert not capsys.readouterr().out


@pytest.mark.parametrize("call", [
    "apply(4, tag=print('observable'))",
    "apply(4, tag=1 // 0)",
    "apply(4, tag=missing)",
    "apply(4, x=5)",
    "apply(x=5)",
    "apply(4, unknown=3)",
    "apply(4, **{'tag': None})",
    "apply(4) + apply(3, tag=print(8))",
])
def test_invalid_or_effectful_library_calls_decline(linked, call, capsys):
    files = {"rp_calc.py": b"def apply(x, /, *, tag=None): return x"}
    assert linked(f"from rp_calc import apply\nprint({call})", files) is None
    assert not capsys.readouterr().out


def test_cleanup_before_lifting_helper_and_binding_driver(linked, capsys):
    files = {"rp_calc.py": b"def apply(x):\n    try:\n        def add(k): return x + k\n"
                           b"        return add(3)\n    finally:\n        pass\n"}
    source = "from rp_calc import apply\ntry:\n    print(apply(4))\nfinally:\n    pass\n"
    tree, _ = linked(source, files)
    _check_plan(tree, 7, capsys)


@pytest.mark.parametrize("body, final", [("print(2)", "pass"), ("pass", "print(2)")])
def test_initializer_cleanup_never_masks_effects(linked, body, final, capsys):
    files = {"rp_calc.py": (f"try:\n    {body}\nfinally:\n    {final}\n"
                           "def apply(x): return x").encode()}
    assert linked("from rp_calc import apply\nprint(apply(4))", files) is None
    assert not capsys.readouterr().out


@pytest.fixture
def portable_worker(tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("set RECOMPYLER_TEST_LAUNCHER to a portable Windows exe")
    from recompyler.engine import NativeEngine

    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"),
               PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
    with NativeEngine(launcher, env=env) as worker:
        yield worker


def test_portable_linked_defaults_keep_module_initialization_effects(tmp_path, portable_worker):
    script = tmp_path / "driver.py"
    script.write_bytes(b"import sys\nimport rp_ops as op\nprint(op.apply(int(sys.argv[1]), scale=2))")
    library = tmp_path / "rp_ops.py"
    safe = b"def apply(x, tag=object(), *, scale=3): return x * scale"
    library.write_bytes(safe)
    for route, value in [("child", 1), ("native", 3), ("reused", -2)]:
        result = portable_worker.run(script, [str(value)], timeout=20)
        assert result.route == route and result.returncode == 0 and not result.stderr, result
        assert result.stdout.splitlines() == [str(2 * value).encode()]
    library.write_bytes(safe.replace(b"object()", b"print(8)"))
    for _ in range(2):
        result = portable_worker.run(script, ["5"], timeout=20)
        assert result.route == "child" and result.returncode == 0 and not result.stderr, result
        assert result.stdout.splitlines() == [b"8", b"10"]
    library.write_bytes(safe)
    result = portable_worker.run(script, ["7"], timeout=20)
    assert result.route == "reused" and result.returncode == 0 and not result.stderr, result
    assert result.stdout.splitlines() == [b"14"]


def test_portable_linked_callbacks_track_transitive_edits(tmp_path, portable_worker):
    script, ops = tmp_path / "driver.py", tmp_path / "rp_ops.py"
    script.write_bytes(b"import sys\nfrom rp_relay import total\nprint(total(int(sys.argv[1])))")
    (tmp_path / "rp_relay.py").write_bytes(
        b"import rp_ops as op\ndef total(n): return sum(map(op.twice, filter(op.keep, range(n))))")
    ops.write_bytes(b"def twice(x): return x * 2\ndef keep(x): return x % 2 == 1")
    stamp = ops.stat()
    for parity in (1, 0):
        if parity == 0:
            ops.write_bytes(ops.read_bytes().replace(b"== 1", b"== 0"))
            os.utime(ops, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        for route, n in [("child", 6), ("native", 9), ("reused", -1)]:
            result = portable_worker.run(script, [str(n)], timeout=20)
            expected = sum(2 * x for x in range(n) if x % 2 == parity)
            assert result.route == route and result.returncode == 0 and not result.stderr, result
            assert result.stdout.splitlines() == [str(expected).encode()]


def test_portable_reexport_invalidates_resident_image_and_recovers(tmp_path, portable_worker):
    script = tmp_path / "driver.py"
    script.write_bytes(b"import sys\nfrom rp_calc import apply\nprint(apply(int(sys.argv[1])))\n")
    package = tmp_path / "rp_calc"
    package.mkdir()
    init, ops = package / "__init__.py", package / "ops.py"
    original = b"from .ops import inc as apply\n#print('loaded')\n"
    changed = original.replace(b"inc", b"dec")
    target = (b"def inc(x): return x + 2\n"
              b"def dec(x):\n    def shift(k): return x - k\n    return shift(3)\n")
    init.write_bytes(original)
    ops.write_bytes(target)

    def edit(path, data):
        stamp = path.stat()
        path.write_bytes(data)
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        assert path.stat().st_size == stamp.st_size
        assert path.stat().st_mtime_ns == stamp.st_mtime_ns

    def check(route, value, *lines):
        result = portable_worker.run(script, [str(value)], timeout=20)
        assert result.route == route, result
        assert result.returncode == 0 and not result.stderr, result
        assert result.stdout.splitlines() == [str(line).encode() for line in lines], result

    check("child", 4, 6)
    check("native", 5, 7)
    check("reused", 6, 8)
    edit(init, changed)
    check("child", 6, 3)
    check("native", 7, 4)
    check("reused", 8, 5)
    edit(ops, target.replace(b"shift(3)", b"shift(7)"))
    check("child", 8, 1)
    check("native", 9, 2)
    check("reused", 10, 3)
    edit(init, changed.replace(b"#print('loaded')", b"print('loaded') "))
    for value in (10, 11):
        check("child", value, "loaded", value - 7)
    edit(init, changed)
    check("reused", 12, 5)
    edit(ops, target)
    edit(init, original)
    check("reused", 12, 14)
