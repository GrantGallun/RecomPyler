"""Only authenticated library observations may reach an owned buffer."""
import ast
from pathlib import Path
import runpy

import pytest

api = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))
SOURCE = """from array import array
from hashlib import sha256
def run():
    data = array('d', [0.25, -0.0]) * 10
    return sha256(data).hexdigest()
print(run())
"""


def payload(src):
    from recompyler._native_buffers import normalize
    tree = ast.parse(src)
    before = ast.dump(tree, include_attributes=True)
    result = normalize(tree)
    assert ast.dump(tree, include_attributes=True) == before
    if result is not None:
        try:
            return api["_plan_tree"](result)
        except ValueError:
            pass


@pytest.mark.parametrize("imports,call", [
    ("import hashlib", "hashlib.sha256"),
    ("import hashlib as library", "library.sha256"),
    ("from hashlib import sha256 as digest", "digest"),
    ("from hashlib import sha256", "sha256"),
])
def test_proven_terminal_array_requires_a_guarded_graph(imports, call):
    src = SOURCE.replace("from hashlib import sha256", imports).replace("sha256(data)", call + "(data)")
    assert api["plan"](src) is None
    result = payload(src)
    assert result and result[-2] == 164


@pytest.mark.parametrize("before,after", [
    ("sha256(data)", "sha256()"), ("sha256(data)", "sha256(data, data)"),
    ("sha256(data)", "sha256(data, usedforsecurity=False)"),
    ("sha256(data)", "sha256(bytes(data))"), ("hexdigest()", "digest()"),
    ("hexdigest()", "hexdigest(1)"), ("hexdigest()", "hexdigest().upper()"),
    ("array('d', [0.25, -0.0])", "[0.25, -0.0]"),
    ("return sha256", "sha256 = len\n    return sha256"),
    ("return sha256", "x = sha256\n    return sha256"),
    ("return sha256", "return 1 + sha256"),
    ("def run():", "def run(sha256):"), ("def run():", "def sha256(x): return x\ndef run():"),
    ("def run():", "sha256 = 4\ndef run():"), ("def run():", "from math import sqrt as sha256\ndef run():"),
    ("from hashlib", "from .hashlib"), ("from hashlib", "from library"),
    ("from hashlib import sha256", "from hashlib import sha256, sha512"),
    ("return sha256(data).hexdigest()", "x = sha256(data).hexdigest()\n    data[0] = 7.0\n    return x"),
])
def test_unproven_buffers_bindings_and_delayed_observations_decline(before, after):
    assert before in SOURCE
    assert payload(SOURCE.replace(before, after)) is None


@pytest.mark.parametrize("modules", ["math, sys", "sys, array", "array, sys, math"])
def test_split_top_level_imports_preserves_existing_admission(modules):
    src = "import " + modules + "\nprint(sum(range(int(sys.argv[1]))))"
    together = api["plan"](src)
    assert together and together == api["plan"](src.replace(", ", "\nimport "))


@pytest.mark.parametrize("names", ["sys, os", "sys as s, math", "array, array", "sys, local_helper"])
def test_grouped_imports_keep_binding_and_origin_checks(names):
    assert api["plan"]("import " + names + "\nprint(sum(range(4)))") is None


def test_worker_terminates_each_digest_and_rechecks_imports(tmp_path):
    import os
    from array import array
    from hashlib import sha256
    from recompyler.engine import NativeEngine

    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable Windows launcher")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
               RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "lib"), RECOMPYLER_CACHE=str(tmp_path / "cache"))
    path = tmp_path / "run.py"
    path.write_text(SOURCE, encoding="utf8")
    expected = sha256(array("d", [0.25, -0.0]) * 10).hexdigest().encode() + b"\r\n"
    with NativeEngine(Path(launcher).resolve(), env=env) as worker:
        for route in ("child", "native", "reused", "reused"):
            result = worker.run(path, cwd=tmp_path, timeout=25)
            assert result.route == route and result.returncode == 0, result.stderr
            assert result.stdout == expected and not result.stderr
        provider = tmp_path / "_hashlib.py"
        provider.write_text("print('override')\nraise RuntimeError('local')", encoding="utf8")
        result = worker.run(path, cwd=tmp_path, timeout=25)
        assert result.route == "child" and result.returncode != 0
        assert result.stdout == b"override\r\n" and result.stderr.count(b"RuntimeError: local") == 1
        provider.unlink()
        result = worker.run(path, cwd=tmp_path, timeout=25)
        assert result.route == "reused" and result.stdout == expected and not result.stderr
