"""Check the cold planner on ordinary source and on a relocated release."""
import ast
import importlib.util
import os
from pathlib import Path
import runpy
import subprocess
import sys
import zipfile

import pytest


ROOT = Path(__file__).resolve().parents[1]
SOURCE = """\
import sys
def build(n):
    return [i + 1 for i in range(n) if i % 2]
xs = build(int(sys.argv[1]))
print(sum(xs))
"""


def test_tree_copy_preserves_shared_nodes_and_locations():
    from recompyler._native_tree import clone, walk
    tree = ast.parse(SOURCE)
    tree.body.append(tree.body[-1])
    result = clone(tree)
    assert result.body[-1] is result.body[-2]
    assert list(walk(tree)) == list(ast.walk(tree))
    assert ast.dump(tree, include_attributes=True) == ast.dump(result, include_attributes=True)
    assert not set(walk(tree)).intersection(walk(result))
    result.body[-1].value.func.id = 'other'
    result.body.pop()
    assert tree.body[-1].value.func.id == 'print'
    assert len(tree.body) == len(result.body) + 1


def test_planner_imports_in_clean_interpreter():
    script = f"""
import sys
sys.path[:0] = {[str(ROOT / 'src'), str(ROOT / 'tools')]!r}
before = set(sys.modules)
from _native_run import plan
assert plan({SOURCE!r})
extra = (set(sys.modules) - before) & {{'copy', 'weakref', 'collections'}}
assert not extra, extra
"""
    subprocess.run([sys.executable, "-I", "-S", "-B", "-c", script], check=True)


def test_embedded_ast_covers_planner_and_keeps_runtime_node_types():
    freeze = runpy.run_path(str(ROOT / "tools/freeze_launcher.py"))
    private = {"__name__": freeze["PLANNER_AST"]}
    exec(freeze["planner_ast"](Path(ast.__file__).parent), private)
    assert private["Module"] is ast.Module
    assert private["literal_eval"]("(3, -1)") == (3, -1)
    tree = private["parse"](SOURCE)
    assert ast.dump(tree, include_attributes=True) == ast.dump(ast.parse(SOURCE), include_attributes=True)
    passes = (ROOT / "src/recompyler").glob("_native_*.py")
    for path in [ROOT / "tools/_native_run.py", *passes]:
        for node in ast.walk(ast.parse(path.read_bytes())):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "ast":
                assert node.attr in private, (path.name, node.attr)


def test_frozen_parser_leaves_public_ast_to_fallback(tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires release launcher")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
               RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    script = tmp_path / "application.py"
    script.write_text("""
import _ast, sys
assert ("recompyler._planner_ast" in sys.modules) == (sys.argv[1] == "planned")
assert "ast" not in sys.modules and not hasattr(_ast.Tuple, "dims")
import ast
assert ast.__spec__.origin != "frozen"
assert ast.Tuple.dims.fget.__module__ == "ast"
print(ast.literal_eval("(-2, 3)"))
""")
    for mode in ("planned", "cached", "custom"):
        settings = dict(env, PYTHONPATH=str(tmp_path)) if mode == "custom" else env
        result = subprocess.run([launcher, "run", "--native", script, mode],
                                env=settings, capture_output=True, timeout=20)
        assert not result.returncode and result.stdout.strip() == b"(-2, 3)" and not result.stderr, result


def test_portable_bytecode_survives_relocation():
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires release archive")
    bundle = Path(launcher).resolve().parent
    archive = bundle.parent / (bundle.name + ".zip")
    if not archive.is_file():
        pytest.skip("unarchived build")
    with zipfile.ZipFile(archive) as release:
        names = set(release.namelist())
        checked = set()
        for path in names:
            if not path.endswith(".pyc"):
                continue
            source = Path(importlib.util.source_from_cache(path)).as_posix()
            assert source in names
            header = release.read(path)[:16]
            assert int.from_bytes(header[4:8], 'little') == 3, path
            assert header[8:] == importlib.util.source_hash(release.read(source)), path
            checked.add(Path(source).name)
        assert {"ast.py", "warnings.py", "_native_run.py", "_native_tree.py"} <= checked


@pytest.mark.parametrize("interference,expected,native", [
    ("none", b"16", True),
    ("no-share-delete", b"16", True),
    ("short-write", b"16", True),
    ("replace", b"16", False),
    ("delete", b"16", False),
    ("change-source", b"8", False),
    ("disabled", b"16", False),
])
def test_cold_retry_rechecks_publication(tmp_path, interference, expected, native):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires release launcher")
    # Interpose only inside this child's temporary user site. The launcher
    # must never use a retained handle for a stale path or source.
    user = tmp_path / "user" / "Python314" / "site-packages"
    user.mkdir(parents=True)
    (user / "sitecustomize.py").write_text("""
import _recompyler_fork as adapter
import _winapi
import atexit
import os
import sys
from pathlib import Path

@atexit.register
def record_runner():
    Path("runner").write_text(str("_recompyler_run" in sys.modules))

case = os.environ["TEST_INTERFERENCE"]
if case == "no-share-delete":
    def unavailable(*args):
        raise OSError("unsupported sharing")
    _winapi.CreateFile = unavailable
elif case == "short-write":
    _winapi.WriteFile = lambda handle, blob: (0, 0)
original = adapter.launch_prepared

def retry(handles):
    assert len(handles) == int(case not in {"no-share-delete", "short-write"})
    [plan] = (Path(os.environ["RECOMPYLER_LIBRARY_CACHE"]) / "native-run").iterdir()
    if case == "delete":
        plan.unlink()
    elif case == "replace":
        size = plan.stat().st_size
        plan.rename(plan.with_suffix(".previous"))
        plan.write_bytes(bytes(size))
    elif case == "change-source":
        path = Path("app.py")
        path.write_text(path.read_text().replace("x * x", "x + x"))
    Path("retried").touch()
    result = original(handles)
    assert not handles
    return result

adapter.launch_prepared = retry
""")
    script = tmp_path / "app.py"
    script.write_text("def square(x): return x * x\nprint(square(4))\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "RECOMPYLER_"))}
    env.update(PYTHONUSERBASE=str(tmp_path / "user"), TEST_INTERFERENCE=interference,
               RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    if interference == "disabled":
        env["RECOMPYLER_STENCIL_CACHE"] = "0"
    p = subprocess.run([launcher, "run", "--native", "--stats", script], env=env,
                       cwd=tmp_path, capture_output=True, timeout=20)
    assert not p.returncode and p.stdout.strip() == expected, p
    assert (b"mode=native-cold" in p.stderr) == native, p
    assert (tmp_path / "retried").exists() == (interference != "disabled"), p
    assert (tmp_path / "runner").read_text() == str(not native)
