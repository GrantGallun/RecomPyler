"""Selection hints can influence storage but cannot replace the store guards."""
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
HEADER = "import sys\nn = int(sys.argv[1])\n"


@pytest.mark.parametrize("body", [
    "a=[0.5, -0.0]\na[0]=n\nprint(a, a[0])",
    "a=[2,3]*n\na[0]=-0.0\nprint(a)",
    "a=[n,1]\nb=a\nb[0]=0.25\nprint(a is b, b is b.copy())",
    "a=[n,1]\nb=(a,a)\na[0]=False\nprint(b)",
    "a=[0.5]*n\nprint(a)\na[0]=n\nprint(a[0])",
    "a=[i/2 for i in range(n)]\na[-1]=True\nprint(a)",
    "a=[1,2,3]\nb=a\nprint(b)\nb[n-2]=0.5\nprint(a)",
    "a=[True]*n\na[0]=9007199254740993\nprint(a)",
    "a=list(range(n))\na[-1]=-0.0\nprint(a)",
    "a=[2,3,4]\nb=a.copy()\nb[0]=False\nprint(a,b)",
    "def make(k): return [float(i) for i in range(k)]\na=make(n)\na[0]=False\nprint(a)",
    "a=[n,0.25,False]\na[0]=True\nprint(a)",
    "a=[n if n else 1.25,0]\nprint(a)",
    "a=[i for i in range(n)]\na[-1]=n if n%2 else n*1.5\nprint(a)",
    "a=[]\na.append(True)\na.append(n)\na.append(-0.0)\nprint(a)",
    "a=list(range(n))\na.insert(-99,n)\na.insert(999,n)\nprint(a)",
    "a=[i if i%2 else i/2 for i in range(n)]\nb=a\nb.insert(-1,False)\nprint(a,b.pop(0),b)",
    "a=[i if i%2 else i/2 for i in range(n)]\na.clear()\na.insert(n,True)\nprint(a)",
    "a=[1,2]\na.append(-0.0)\nprint(a)\nprint(a.pop(n-2),a)",
    "def pick(k):\n    if k>2: return True\n    if k: return k\n    return -0.0\nprint(pick(n),pick(n+1))",
    "def pick(k):\n    if k: return k*0.25\n    return False\nprint([pick(i) for i in range(n)])",
    "a=[i+0.5 for i in range(n)]\na[0]=1\nprint(a)\nprint(2//(n-2))",
])
def test_private_numeric_types_and_effects(body, tmp_path):
    source = HEADER + body + "\n"
    assert plan(source)
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires the portable launcher")
    path = tmp_path / "app.py"
    path.write_text(source)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    with NativeEngine(Path(launcher).resolve(), env=env) as worker:
        for i, arg in enumerate(("3", "1", "3", "2", "0", "-1", "3")):
            expected = subprocess.run([sys.executable, "-B", path, arg], env=env,
                                      capture_output=True, timeout=20)
            actual = worker.run(path, [arg], timeout=20)
            assert (actual.returncode, actual.stdout) == (expected.returncode, expected.stdout)
            assert actual.stderr.splitlines()[-1:] == expected.stderr.splitlines()[-1:]
            if not i or expected.returncode:
                assert actual.route == "child"
            if i in (2, 6):
                assert actual.route == "reused"

def test_exception_with_shadowed_stdlib_module(tmp_path):
    """Traceback imports can see the script through the ordinary import path."""
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires the portable launcher")
    path = tmp_path / "types.py"
    path.write_text(HEADER + "a=[0.0]*3\na[0]=n\nprint(a)\nprint(2//n)\n")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    with NativeEngine(Path(launcher).resolve(), env=env) as worker:
        for arg in ("2", "1", "0", "2"):
            # -I would suppress the directory on just one side of the comparison.
            expected = subprocess.run([sys.executable, "-B", path, arg], env=env,
                                      capture_output=True, timeout=20)
            result = worker.run(path, [arg], timeout=20)
            assert (result.returncode, result.stdout) == (expected.returncode, expected.stdout)
            assert result.stderr.splitlines()[-1:] == expected.stderr.splitlines()[-1:]

def test_missing_write_hint_cannot_authorize_coercion(monkeypatch):
    from recompyler import _stencil_products as products

    source = HEADER + "a=[-0.0]*n\na[0]=9007199254740993\nprint(a)"
    assert plan(source)
    monkeypatch.setattr(products, "numeric_writes", lambda *args: {})
    assert plan(source) is None
    assert plan(HEADER + "a=[-0.0]*n\na[0]=0.5\nprint(a)")


def test_tagged_hint_cannot_authorize_storing_objects(monkeypatch):
    from recompyler import _stencil_products as products

    monkeypatch.setattr(products, "numeric_writes", lambda *args: {"a": {products.st.T_NUMBER}})
    assert plan(HEADER + "a=[1]*n\na[0]=object()\nprint(a)") is None
