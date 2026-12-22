"""Pinned CPython workloads exercise the closed bytecode handlers."""
import ast
import json
import subprocess
from pathlib import Path
import runpy
import sys

import pytest

from recompyler import _native_closed_frames, _stencil_compile as st
from test_native_opcode_worker import worker


ROOT = Path(__file__).resolve().parents[1]
driver = runpy.run_path(str(ROOT / 'tools/_native_run.py'))
panel = runpy.run_path(str(ROOT / 'tools/kernel_lab/coverage41.py'))
cases = panel["CASES"]


def test_complete_targets():
    previous = json.loads((ROOT / 'docs/real-opcode-evidence.json').read_bytes())
    gaps = {k for k, v in previous["summary"]["opcode_cases"].items() if not v}
    assert {op for spec in cases.values() for op in spec['executed']} == gaps


def source_for(case):
    root = Path(sys.base_prefix) / 'Lib'
    if sys.version_info[:3] != (3, 14, 4):
        pytest.skip('pinned to CPython 3.14.4')
    if not all((root / part['path']).is_file() for part in cases[case]['parts']):
        pytest.skip('requires full CPython 3.14.4 Lib')
    return panel["verified"](root, case)[0].decode()


@pytest.mark.parametrize("case", cases)
def test_dispatch(case, monkeypatch):
    source = source_for(case)
    visits = set()
    monkeypatch.setattr(st, "_direct_site", visits.add)
    if case == "future_annotation":
        assert driver["_direct_frames"](driver["_parse"](source), closed=True)
    else:
        assert driver["plan"](source)
    assert set(cases[case]["executed"]) <= visits


@pytest.mark.parametrize("case,old,new", [
    ("templates", "age = 0", "age = 12"),
    ("group", "except* ValueError", "except* KeyError"),
    ("task_done", "return False", "return True"),
    ("task_done", "return False", "return traceback"),
    ("task_done", "check(1)", "check(0)"),
    ("deleted_cell", "except NameError", "except UnboundLocalError"),
    ("teardown", "del self.textvar", "del self.textvar; del self.textvar"),
    ("teardown", "class Base:", "class Base:\n    def __del__(self): print(42)"),
    ("async_collect", ".send(None)", ".send(1)"),
    ("async_collect", "reader(iterate", "reader(generate(2)); reader(iterate"),
    ("delegate", "it.close()", "it.throw(ValueError)"),
    ("record_match", "'y': 'y'", "'y': 'bad'"),
    ("triple_match", "(a,b,c))", "(a,b))"),
    ("call", "a=i", "missing=i"),
    ("call", "pos, a=i", "pos, i, a=i"),
    ("subelement", "size=14", "attrib=14"),
    ("topmost", "('library', 'utils', 'script.py')", "()"),
])
def test_decline(case, old, new):
    source = source_for(case)
    assert old in source
    assert not _native_closed_frames.lower(ast.parse(source.replace(old, new)))


@pytest.mark.parametrize("case,old,new", [
    ("templates", "Lys", "Lin"),
    ("group", "12000", "0"),
    ("group", "12000", "11"),
    ("tk_root", "False", "True"),
    ("class_cell", "43", "71"),
    ("future_annotation", "3000", "921"),
    ("teardown", "self.calls = 0", "self.calls = 8"),
    ("task_done", "check(1)", "check(3)"),
    ("deleted_cell", "7000", "17"),
    ("async_collect", "32000", "0"),
    ("async_collect", "32000", "101"),
    ("delegate", "50000", "6"),
    ("record_match", "27, 4", "910, 312"),
    ("triple_match", "3,5,7", "7,11,15"),
    ("subelement", "size=14", "size=19"),
    ("call", "45000", "9"),
    ("topmost", "'library'", "'project_module'"),
])
def test_worker_variant(worker, tmp_path, case, old, new):
    source = source_for(case)
    assert old in source
    path = tmp_path / "case.py"
    path.write_text(source.replace(old, new), encoding="utf8")
    engine, env = worker
    stock = subprocess.run([sys.executable, "-I", "-B", path], capture_output=True, env=env, check=True)
    for route in ("child", "native", "reused"):
        result = engine.run(path, [], timeout=30)
        assert (result.returncode, result.stdout, result.stderr) == (0, stock.stdout, stock.stderr)
        assert result.route == route


@pytest.mark.parametrize("body", [
    "for index in range(3):\n        pass\n    return len(locals())",
    "n = 8\n    snapshot = locals()\n    n = 13\n    for _ in range(2):\n        n += 1\n    return snapshot['n']",
    "n = 8\n    saved = (n, 2)\n    for _ in range(2):\n        n += 1\n    first, *rest = saved\n    return first",
    "n = 8\n    total = 0\n    for _ in range(2):\n        saved = (n, 2)\n        n += 1\n        first, *rest = saved\n        total += first\n    return total",
])
def test_closed_values_survive_scalar_rebinding(worker, tmp_path, body):
    path = tmp_path / "capture.py"
    path.write_text(f"def read():\n    {body}\nprint(read())\n", encoding="utf8")
    engine, env = worker
    stock = subprocess.run([sys.executable, "-I", "-B", path], capture_output=True, env=env, check=True)
    for _ in range(3):
        run = engine.run(path, [], timeout=30)
        assert (run.returncode, run.stdout, run.stderr) == (0, stock.stdout, stock.stderr), run.route


@pytest.mark.parametrize("definition", [
    "if True:\n        def __del__(self): print(42)",
    "async def __del__(self): pass",
])
def test_closed_class_declines_indirect_finalizer(definition):
    source = f"""\
class Item:
    {definition}
def run():
    x = Item()
    del x
    return 3
print(run())
"""
    assert not _native_closed_frames.lower(ast.parse(source))
