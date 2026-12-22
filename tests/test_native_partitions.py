"""A private partition and traversal can cancel only in the original order."""
import ast
import os
from pathlib import Path
import runpy
import subprocess
import sys
import pytest

ROOT = Path(__file__).resolve().parents[1]
plan = runpy.run_path(str(ROOT / "tools/_native_run.py"))["plan"]
PROGRAM = """class Branch:
    def __init__(node, a, b, c):
        node.first = a
        node.item = b
        node.last = c
    def __iter__(node):
        if node.first:
            yield from node.first
        yield node.item
        if node.last:
            yield from node.last
def build(seq):
    count = len(seq)
    if count == 0:
        return None
    mid = count // 3
    return Branch(build(seq[:mid]), seq[mid], build(seq[mid + 1:]))
root = build(range(100, -5, -3))
print(tuple(root))
"""
IMPORTS = "from __future__ import annotations\nfrom collections.abc import Iterator\n"


@pytest.mark.parametrize("consumer", ["tuple(root)", "list(root)", "sum(root)", "hash(tuple(root))"])
def test_fuse_private_partition(consumer):
    assert plan(PROGRAM.replace("tuple(root)", consumer))


@pytest.mark.parametrize("old,new", [
    ("seq[:mid]", "seq[:mid+1]"), ("seq[mid]", "seq[0]"),
    ("yield from node.last", "yield from node.first"), ("yield node.item", "yield 1"),
    ("node.last = c", "node.last = a"), ("count // 3", "count // 1"),
    ("return None", "return 1"), ("tuple(root)", "len(root)"),
    ("tuple(root)", "(list(root), root.item)"), ("range(100, -5, -3)", "range(0)"),
    ("class Branch:", "class Branch(list):"), ("def build(seq)", "@custom\ndef build(seq)"),
    ("class Branch:", "print('effect')\nclass Branch:"), ("node.item = b", "node.item = b + 1"),
    ("yield node.item", "yield node.item\n        print(node.item)"),
    ("class Branch:", "class Branch:\n    def __bool__(self): return False"),
    ("node.last = c", "node.__class__ = c"),
])
def test_decline_observable_partition(old, new):
    from recompyler._native_partitions import normalize
    assert normalize(ast.parse(PROGRAM.replace(old, new))) is None


def test_imports_require_real_lookup_and_recheck_local_overrides(tmp_path):
    exe = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not exe:
        pytest.skip("requires portable executable")
    from recompyler.engine import NativeEngine
    path = tmp_path / "input.py"
    path.write_text(IMPORTS + PROGRAM)
    assert not plan(path.read_bytes())
    expected = subprocess.check_output([sys.executable, "-I", "-B", path])
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(RECOMPYLER_CACHE=str(tmp_path / "cache"), PYTHONNOUSERSITE="1",
               RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "library"))
    with NativeEngine(exe, env=env) as engine:
        for route in ("child", "native", "reused"):
            r = engine.run(path, [], timeout=30)
            assert r.route == route and r.stdout == expected and r.returncode == 0
        for name in ("__future__", "collections"):
            local = tmp_path / (name + ".py")
            local.write_text("raise SystemExit(27)\n")
            r = engine.run(path, [], timeout=30)
            assert r.route == "child" and r.returncode == 27
            local.unlink()
            r = engine.run(path, [], timeout=30)
            assert r.route == "reused" and r.stdout == expected
