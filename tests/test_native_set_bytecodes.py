import dis
from pathlib import Path
import runpy

import pytest

ROOT = Path(__file__).resolve().parents[1]
plan = runpy.run_path(str(ROOT / "tools/_native_run.py"))["plan"]
EXAMPLES = ROOT / "tools/kernel_lab/opcode_examples"


@pytest.mark.parametrize("opcode", ["BUILD_SET", "SET_ADD", "SET_UPDATE"])
def test_stdlib_kernels(opcode):
    source = (EXAMPLES / (opcode.lower() + ".py")).read_bytes()
    code = compile(source, "<kernel>", "exec").co_consts[0]
    assert opcode in {i.opname for i in dis.get_instructions(code)}
    assert plan(source)


@pytest.mark.parametrize("expr", [
    "{n, -1, n, 0}", "{True, 1, False, n}", "{i % 5 for i in range(n) if i % 2}",
    "{'x', 'y', 'z'}", "{*range(n), -1, *range(1, n, 2)}", "{n, *[1, 1, n]}", "{0, 1, 3, 4, 6}",
])
def test_private_integer_sets(expr):
    assert plan(f"def f(n): return len({expr})\nprint(f(25))")


@pytest.mark.parametrize("expr", [
    "{1.5, n}", "{n, 1180591620717411303424, 0}", "{'x', n}", "{*n}", "{[n]}",
    "{x * 0.5 for x in range(n)}", "{i for i in range(n) if i > 1.0j}",
])
def test_unproved_elements_decline(expr):
    assert not plan(f"def f(n): return len({expr})\nprint(f(25))")


def test_set_order_never_assumed():
    assert not plan("def f(n): return list({n, 42})\nprint(f(7))")
