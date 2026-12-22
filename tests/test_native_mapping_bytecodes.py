import dis
from pathlib import Path
import runpy

import pytest

ROOT = Path(__file__).resolve().parents[1]
plan = runpy.run_path(str(ROOT / "tools/_native_run.py"))["plan"]


@pytest.mark.parametrize("op", ["DICT_MERGE", "DICT_UPDATE", "CALL_FUNCTION_EX"])
def test_mapping_kernels(op):
    source = (ROOT / "tools/kernel_lab/opcode_examples" / (op.lower() + ".py")).read_bytes()
    assert op in {i.opname for code in compile(source, "<kernel>", "exec").co_consts
                  if hasattr(code, "co_code") for i in dis.get_instructions(code)}
    assert plan(source)


@pytest.mark.parametrize("expr", [
    "g(**{'b': n, 'a': 2})", "g(n, **{'b': 1})", "g(**{'a': 2}, **{'b': n})",
    "g(*(n, 42))", "g(**{'a': 1.25, 'b': 2.5})",
])
def test_closed_keyword_call(expr):
    assert plan(f"def g(a,b): return a - b\ndef f(n): return {expr}\nprint(f(9))")


@pytest.mark.parametrize("expr", [
    "g(**{1:n})", "g(*(n,))", "g(**{'a': [], 'b': n})", "g(*n)",
    "g(**{'a': n, 'b': 1.5})",
])
def test_unproved_pack_declines(expr):
    assert not plan(f"def g(a,b): return a - b\ndef f(n): return {expr}\nprint(f(9))")
