"""Only empty finally suites may disappear before ordinary native planning."""
import ast
from _frozen_importlib import BuiltinImporter, FrozenImporter
from _frozen_importlib_external import PathFinder
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from recompyler._native_cleanup import normalize


ROOT = Path(__file__).resolve().parents[1]
FUNCTION = """\
def compute(n):
    try:
        def bump(x): return x + n
        total = 0
        for i in range(n):
            try:
                total += bump(i)
            finally:
                ...
        return total // n
    finally:
        pass
"""
DRIVER = """\
try:
    print(compute(int(sys.argv[1])))
finally:
    pass
"""
PROGRAM = "import sys\n" + FUNCTION + DRIVER
LINKED = "import sys\nfrom rp_math import compute\n" + DRIVER


def _candidate(source):
    tree = ast.parse(source)
    before = ast.dump(tree, include_attributes=True)
    result = normalize(tree)
    assert ast.dump(tree, include_attributes=True) == before
    assert result is not tree
    return result


@pytest.mark.parametrize("suite", ["pass", "...", "pass; pass", "None; 42; 'ignored'; ..."])
def test_empty_finally_preserves_early_exit_and_exception(suite):
    source = f"""\
def collect(limit, divisor, trace):
    try:
        for n in range(limit):
            try:
                if n == 1: continue
                if n == 3: break
                trace.append(n)
            finally:
                {suite}
        return len(trace) // divisor
    finally:
        {suite}
"""
    result = _candidate(source)
    assert result is not None
    assert not any(isinstance(n, ast.Try) for n in ast.walk(result))
    assert normalize(result) is None
    for tree in (ast.parse(source), result):
        ns = {}
        exec(compile(tree, "<cleanup>", "exec"), ns)
        trace = []
        assert ns["collect"](10, 2, trace) == 1 and trace == [0, 2]
        trace.clear()
        with pytest.raises(ZeroDivisionError):
            ns["collect"](8, 0, trace)
        assert trace == [0, 2]


@pytest.mark.parametrize("doc", ["", "'real doc'"])
def test_flattening_cannot_promote_a_string_to_a_docstring(doc):
    source = f"""\
{doc}
try:
    "module expression"
    class Example:
        {doc}
        try:
            "class expression"
            def method(self):
                {doc}
                try:
                    try:
                        "function expression"
                        return 42
                    finally:
                        pass
                finally:
                    ...
        finally:
            pass
finally:
    "not a docstring"
"""
    result = _candidate(source)
    assert result is not None
    for tree in (ast.parse(source), result):
        ns = {}
        exec(compile(tree, "<cleanup>", "exec"), ns)
        cls = ns["Example"]
        assert cls().method() == 42
        assert [ns.get("__doc__"), cls.__doc__, cls.method.__doc__] == ["real doc" if doc else None] * 3


@pytest.mark.parametrize("final", [
    "total = 4", "total: int", "global missing", "if False: total = 8",
    "unknown", "print(1)", "1 / n", "assert n", "raise", "return 1",
    "pass; del n", "yield n", "f'{n}'", "n.real", "pass; total += 1",
])
def test_effects_and_scope_changes_are_never_discarded(final):
    source = f"""\
def run(n):
    try:
        return total + n
    finally:
        {final}
"""
    assert _candidate(source) is None


@pytest.mark.parametrize("source", [
    "x = 0",
    "try: x = 0\nexcept: pass",
    "try: x = 0\nexcept TypeError: pass\nelse: pass\nfinally: pass",
    "try: x = 0\nexcept* TypeError: pass\nfinally: pass",
    "try:\n    try: x = 0\n    finally: pass\nfinally: print(x)",
])
def test_handlers_or_partial_cleanup_decline(source):
    assert _candidate(source) is None


def test_application_planner_validates_the_original_module():
    plan = runpy.run_path(str(ROOT / "tools/_native_run.py"))["plan"]
    # Flattening would make this misplaced future import appear legal.
    with pytest.raises(SyntaxError):
        plan("try:\n    from __future__ import annotations\nfinally:\n    pass\nprint(1)")


def test_application_plan_flattens_before_closure_analysis():
    plan = runpy.run_path(str(ROOT / "tools/_native_run.py"))["plan"]
    assert plan(PROGRAM)
    assert plan(FUNCTION.replace("...", "total += 1") + "print(compute(3))") is None


def test_linked_helper_keeps_effects_and_source_fingerprint(tmp_path, monkeypatch):
    from recompyler._native_link import link

    monkeypatch.setattr(sys, "meta_path", [BuiltinImporter, FrozenImporter, PathFinder])
    monkeypatch.setattr(sys, "pycache_prefix", None)
    monkeypatch.delenv("PYTHONCASEOK", raising=False)
    script = tmp_path / "app.py"
    source = LINKED.encode()
    script.write_bytes(source)
    helper = tmp_path / "rp_math.py"
    raw = FUNCTION.encode()
    helper.write_bytes(raw)
    tree, files = link(source, str(script))
    assert files == {"rp_math.py": raw}
    assert runpy.run_path(str(ROOT / "tools/_native_run.py"))["_plan_tree"](tree)
    for bad in (raw.replace(b"pass", b"print(n)"), b"try: from __future__ import annotations\nfinally: pass\n" + raw):
        helper.write_bytes(bad)
        assert link(source, str(script)) is None


@pytest.mark.parametrize("linked", [False, True])
def test_resident_cleanup_preserves_exception_fallback(tmp_path, linked):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires the portable launcher")
    from recompyler.engine import NativeEngine

    app = tmp_path / "cleanup.py"
    if linked:
        (tmp_path / "rp_math.py").write_text(FUNCTION, encoding="utf8")
    app.write_text(LINKED if linked else PROGRAM, encoding="utf8")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"), PYTHONNOUSERSITE="1",
               PYTHONDONTWRITEBYTECODE="1")
    with NativeEngine(launcher, env=env) as worker:
        for route, n in (("child", "5"), ("native", "7"), ("child", "0"), ("reused", "11")):
            expected = subprocess.run([sys.executable, app, n], env=env, capture_output=True)
            result = worker.run(app, [n])
            assert result.route == route and result.returncode == expected.returncode, result
            assert result.stdout == expected.stdout
            assert result.stderr.splitlines()[-1:] == expected.stderr.splitlines()[-1:]
