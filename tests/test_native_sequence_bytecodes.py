import dis
from pathlib import Path
import runpy
import pytest

ROOT = Path(__file__).resolve().parents[1]
plan = runpy.run_path(str(ROOT / "tools/_native_run.py"))["plan"]


@pytest.mark.parametrize("op", ["UNPACK_EX", "GET_LEN", "MATCH_SEQUENCE", "DELETE_SUBSCR"])
def test_sequence_kernels(op):
    key = "get_len" if op == "MATCH_SEQUENCE" else op.lower()
    source = (ROOT / "tools/kernel_lab/opcode_examples" / (key + ".py")).read_bytes()
    assert op in {i.opname for code in compile(source, "<kernel>", "exec").co_consts
                  if hasattr(code, "co_code") for i in dis.get_instructions(code)}
    assert plan(source)


@pytest.mark.parametrize("row", ["(n,n+1,7,8)", "[n,n+1,7,8]", "(n,n+1)", "list(range(n))"])
def test_starred_capture_is_fresh(row):
    assert plan(f"""def collect(n):
    row = {row}
    a, *rest, b = row
    rest.append(n)
    return a, len(rest), b, len(row)
print(collect(10))
""")


def test_no_list_deletion_for_tuples():
    assert not plan("def f(n):\n    a=(n, 3)\n    del a[-1]\n    return len(a)\nprint(f(2))")
