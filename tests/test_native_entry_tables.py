"""Import admission and numeric projection inside ordinary Python applications."""
import ast
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys

import pytest

from recompyler import _native_link, _native_discovery, _stencil_compile as st
from recompyler.engine import NativeEngine


planner = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))


@pytest.mark.parametrize("tail", [
    "if False:\n    import local_data",
    "def f():\n    from . import sub",
    "try:\n    pass\nexcept ValueError:\n    import local_data",
    "try:\n    pass\nfinally:\n    from some_local import data",
    "match n:\n    case 1:\n        import local_data",
    "class A:\n    def read(self):\n        import local_data",
])
def test_permanent_import_decline_preserves_dependency_information(tail):
    tree = ast.parse("import pathlib\n" + tail)
    facts = planner["_PlanFacts"](tree)
    assert facts.unsupported_import and facts.local_imports
    assert planner["_plan_tree"](tree, facts) is None


def test_import_decline_avoids_expression_walk(monkeypatch):
    def unexpected(*args):
        pytest.fail("unnecessary expression analysis")

    monkeypatch.setitem(planner["plan"].__globals__, "walk", unexpected)
    assert planner["plan"]("from pathlib import Path\nclass A: pass\nprint(Path.cwd())") is None
    with pytest.raises(SyntaxError):
        planner["plan"]("import pathlib\ndef f(x, x): pass")


def test_parsed_driver_still_checks_encoding_and_scope(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("driver parsed more than once")

    source = b"import local_input\nprint(local_input.value)"
    tree = ast.parse(source)
    invalid = ast.parse("return 3")
    monkeypatch.setattr(_native_link.ast, "parse", unexpected)
    assert len(_native_link._body(source, application=True, parsed=tree)) == 2
    with pytest.raises(SyntaxError):
        _native_link._body(b"return 3", application=True, parsed=invalid)
    with pytest.raises(_native_link._Decline):
        _native_link._body(b"# coding: latin-1\n" + source, application=True, parsed=tree)


def test_one_use_validation_rechecks_source_and_config(monkeypatch, tmp_path):
    from _recompyler_run import _validated_script
    from recompyler import _stencil_cache

    class Adapter:
        columns = True

        def script_config(self):
            return self.columns

        def run_cache_build(self):
            return True

    adapter = Adapter()
    path = tmp_path / "driver.py"
    source = b"import pathlib\nanswer = 42\n"
    monkeypatch.setenv("RECOMPYLER_LIBRARY_CACHE", str(tmp_path))
    monkeypatch.setattr(_stencil_cache, "_publish_recipe", lambda *a, **kw: True)

    def plan_once(raw):
        path.write_bytes(raw)
        fallback = []
        assert not planner["prepare"](adapter, str(path), b"abi", fallback=fallback)
        return fallback

    retained = plan_once(source)
    code = _validated_script(adapter, str(path), retained)
    assert not retained and code.co_filename == str(path)
    namespace = {}
    exec(code, namespace)
    assert namespace["answer"] == 42
    for replacement in (source.replace(b"42", b"43"), source + b"#", source[:-1]):
        retained = plan_once(source)
        path.write_bytes(replacement)
        assert _validated_script(adapter, str(path), retained) is None
        assert not retained
    retained = plan_once(source)
    adapter.columns = False
    assert _validated_script(adapter, str(path), retained) is None
    assert not plan_once(b"# coding: utf-8\n" + source)
    assert not plan_once(source + b"#" * 16384)
    adapter.columns = None
    assert not plan_once(source)


@pytest.mark.parametrize("expr", [
    "min(n, -0.0, True)", "max(False, n, 0.0)", "min(n, n + 1)", "max(1.5, 3.5, -0.0)",
])
def test_positional_extrema_plan(expr):
    assert planner["plan"](f"import sys\nn=int(sys.argv[1])\nprint({expr})")


def test_observable_list_is_not_a_virtual_table():
    def mutate(x, i):
        values = [x, x + 1]
        other = values
        other[0] = 4
        return values[i]

    def escape(x, i):
        values = [x, x + 1]
        return values, values[i]

    for fn in (mutate, escape):
        assert not st._prepare_stencil(fn.__code__, False, None).indexed_tables


@pytest.mark.parametrize("expr", ["[v, v+1, v*3]", "(v, v+1, v*3, v-2, v*2)", "[v, v+1]"])
def test_local_table_is_a_numeric_candidate(expr):
    ns = {}
    exec(f"def select(v, i):\n    data = {expr}\n    return data[i]\n", ns)
    fn = ns["select"]
    assert _native_discovery._may_have_stencil_loop(fn.__code__)
    assert st.compile_stencil(fn, require_loop=True) is not None


def test_partial_native_application_with_imports_and_errors(tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    path = tmp_path / "app.py"
    path.write_text("""import json
def interpolate(x, i):
    samples = [x, min(x + 0.25, 5.0), max(-2.0, 2.5*x), -x]
    return samples[i] + samples[-1]
out = [interpolate(k/8, k % 8 - 4) for k in range(800)]
for i in (-5, 4):
    try:
        interpolate(1.0, i)
    except IndexError:
        out.append(i)
print(json.dumps(out))
""")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(RECOMPYLER_CACHE=str(tmp_path / "cache"), RECOMPYLER_STATS="1",
               RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "lib"), PYTHONNOUSERSITE="1", PYTHON_JIT="0")
    expected = subprocess.check_output([sys.executable, "-I", "-B", path])
    with NativeEngine(Path(launcher).resolve(), env=env) as engine:
        for _ in range(2):
            result = engine.run(path, timeout=25)
            assert result.route == "child" and result.returncode == 0, result.stderr
            assert result.stdout == expected
            assert b"interpolate" in result.stderr and re.search(rb"\bhits=[1-9]", result.stderr)


def test_positional_mixed_extrema_are_stable_in_worker(tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    path = tmp_path / "main.py"
    path.write_text("""import sys
n=int(sys.argv[1])
print(min(n, -0.0, True), max(False, n, 0.0), min(9007199254740992.0, n))
""")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "lib"))
    with NativeEngine(Path(launcher).resolve(), env=env) as engine:
        for i, x in enumerate([1, 0, -2, 2**53+1, 2**63-1, -2**63]):
            result = engine.run(path, [str(x)], timeout=20)
            expected = subprocess.check_output([sys.executable, "-I", "-B", path, str(x)])
            assert result.route == ("child" if not i else "native" if i == 1 else "reused")
            assert result.returncode == 0 and result.stdout == expected and not result.stderr
