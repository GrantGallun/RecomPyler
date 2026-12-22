from pathlib import Path
import runpy

import pytest

from test_native_opcode_worker import worker

ROOT = Path(__file__).resolve().parents[1]
plan = runpy.run_path(str(ROOT / "tools/_native_run.py"))["plan"]


@pytest.mark.parametrize("case", ["module_names", "private_globals", "delete_fast"])
def test_namespace_workloads(case):
    assert plan((ROOT / "tools/kernel_lab/opcode_examples" / (case + ".py")).read_bytes())


@pytest.mark.parametrize("source", [
    "x=1\ndel x\nx=3\nprint(x)",
    "def f(x):\n    del x\n    x=42\n    return x\nprint(f(1))",
    "def f(x):\n    global out\n    out=x\n    out+=7\n    return out\nprint(f(1))",
])
def test_private_bindings(source):
    assert plan(source)


@pytest.mark.parametrize("source", [
    "x=1\ndel len\nprint(x)", "x=1\ndel __name__\nprint(x)",
    "x=1\ndel x\nprint(globals())", "del never_bound\nprint(1)",
    "def f(x):\n    global len\n    len=x\n    return len\nprint(f(2))",
    "def f(x):\n    global state\n    state=x\n    return x\nprint(f(2),state)",
    "def f(x):\n    global state\n    state=x\n    return f(x-1) if x else state\nprint(f(2))",
])
def test_observable_globals_decline(source):
    try:
        result = plan(source)
    except ValueError:
        return
    assert not result



@pytest.mark.parametrize("source", [
    "x=1\ndel x\nx=3\nprint(x)",
    "for x in range(0): pass\ndel x\nprint(1)",
    "for x in range(20): pass\ndel x\nprint(42)",
    "x=1\ndel x\ndel x\nprint(0)",
    "def f(x):\n    y=x\n    a=sum(i+y for i in range(x))\n    del y\n    return y\nprint(f(5))",
    "def f(x):\n    y=x\n    a=sum(i+y for i in range(x))\n    del y\n    y=3\n    return a+y\nprint(f(5))",
    "x=1\ndel x\nprint(x)",
    "def f(x):\n    if x: del x\n    return x\nprint(f(0))",
    "def f(x):\n    if x: del x\n    return x\nprint(f(1))",
    "def f(x):\n    global out\n    out=x\n    out+=7\n    return out\nprint(f(1))",
    "def f(x):\n    global out\n    out=x\n    del out\n    return out\nprint(f(1))",
    "def f(x):\n    global out\n    for i in range(x): out=i\n    del out\n    return 3\nprint(f(0))",
])
def test_delete_and_rebinding(worker, tmp_path, source):
    import subprocess
    import sys
    engine, env = worker
    path = tmp_path / "program.py"
    path.write_text(source)
    expected = subprocess.run([sys.executable, "-I", "-B", path], capture_output=True, env=env)
    for _ in range(3):
        result = engine.run(path, [], timeout=30)
        assert result.returncode == expected.returncode and result.stdout == expected.stdout
        if expected.returncode:
            assert result.stderr.splitlines()[-1] == expected.stderr.splitlines()[-1]
        else:
            assert not result.stderr
    assert result.route == ("child" if expected.returncode else "reused")


@pytest.mark.parametrize("case", ["store_deref", "delete_deref"])
def test_consumed_cell(case):
    assert plan((ROOT / "tools/kernel_lab/opcode_examples" / (case + ".py")).read_bytes())


@pytest.mark.parametrize("stmt", ["del offset", "offset = 5"])
def test_stored_generator_retains_cell(stmt):
    assert not plan(f"""def f(n):
    offset = n + 1
    stream = (x + offset for x in range(n))
    {stmt}
    return sum(stream)
print(f(7))
""")
