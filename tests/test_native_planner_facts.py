"""Cold discovery must share scans only while their source tree is current."""
import ast
from pathlib import Path
import runpy
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
planner = runpy.run_path(str(ROOT / "tools/_native_run.py"))
plan = planner["plan"]


def test_plain_plan_skips_unneeded_normalizers():
    code = f"""
import sys
sys.path[:0] = {[str(ROOT / 'src'), str(ROOT / 'tools')]!r}
from _native_run import plan
assert plan("def f(n): return sum([i for i in range(n)])\\nprint(f(5))")
modules = {{'cleanup', 'generators', 'closures', 'methods', 'bindings', 'order'}}
assert not any('recompyler._native_' + m in sys.modules for m in modules)
"""
    subprocess.run([sys.executable, "-I", "-S", "-B", "-c", code], check=True)


@pytest.mark.parametrize("source, local", [
    ("import math, sys", False),
    ("from math import sqrt", False),
    ("import math, rp_local.query", True),
    ("from . import helpers", True),
    ("def f():\n    if False: from rp_unknown import read", True),
    ("try:\n    import rp_local\nfinally: pass", True),
])
def test_unresolved_imports_still_prevent_source_only_caching(source, local):
    assert planner["_PlanFacts"](ast.parse(source)).local_imports is local


@pytest.mark.parametrize("source", [
    "def f(x, tag): return x\nprint(f(4, object()))",
    "def f(x, /, y=7): return x + y\nprint(f(4))",
    "def f(x, *, y): return x + y\nprint(f(4, y=7))",
    "def f(x): return [x + i for i in range(4)]\ntry: print(f(3))\nfinally: pass",
    "def f(x):\n    try:\n        def g(y): return y + x\n    finally: pass\n    return g(2)\nprint(f(5))",
    "def f(x): return x * scale\nscale = 3\nprint(f(7))",
])
def test_rewrite_eligibility_survives_scan(source):
    assert plan(source)


def test_changed_tree_retains_explicit_handler_and_import_guards():
    assert plan("def f(x):\n    try: return [i for i in range(x)]\n"
                "    finally: print(x)\nprint(f(4))") is None
    assert plan("import math\ntry: math=3\nfinally: pass\nprint(math)") is None


def test_original_syntax_checked_even_after_cleanup():
    with pytest.raises(SyntaxError):
        plan("try:\n    break\nfinally: pass\nprint(1)")
