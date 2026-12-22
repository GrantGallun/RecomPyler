"""The closed plan can only inline exact, declarative local libraries."""
import _imp
import ast
from _frozen_importlib import BuiltinImporter, FrozenImporter
from _frozen_importlib_external import PathFinder
import sys

import pytest

from recompyler._native_link import link


@pytest.fixture
def app(tmp_path, monkeypatch):
    # Pytest's assertion rewriting finder is intentionally not a stock importer.
    monkeypatch.setattr(sys, "meta_path", [BuiltinImporter, FrozenImporter, PathFinder])
    monkeypatch.setattr(sys, "pycache_prefix", None)
    monkeypatch.delenv("PYTHONCASEOK", raising=False)
    path = tmp_path / "app.py"
    path.write_text("from rp_tools import apply\nprint(apply(4))\n")
    return path


def _linked(app):
    return link(app.read_bytes(), str(app))


def test_linked_comprehension_has_a_private_target(app, capsys):
    (app.parent / "rp_tools.py").write_text(
        "K = 3\ndef apply(n):\n    return [i * K for i in range(n) if i % 2]\n")
    tree, _ = _linked(app)
    exec(compile(tree, "<linked>", "exec"), {})
    assert capsys.readouterr().out == "[3, 9]\n"


@pytest.mark.parametrize("body", [
    "xs = [i for i in range(n)]\n    return i",
    "return [i for i in range(i)]",
    "return [apply for apply in range(n)]",
    "return [range for range in range(n)]",
    "return [K for K in range(n)]",
    "return [i for i in range(n) if missing]",
])
def test_comprehension_cannot_mask_a_linked_or_missing_name(app, body):
    (app.parent / "rp_tools.py").write_text(f"K = 2\ndef apply(n):\n    {body}\n")
    assert _linked(app) is None


@pytest.mark.parametrize("import_, call", [
    ("from rp_units.ops import adjust as changed", "changed"),
    ("import rp_units.ops as ops", "ops.adjust"),
    ("import rp_units.ops", "rp_units.ops.adjust"),
    ("from rp_units import ops", "ops.adjust"),
])
def test_relative_helpers_have_distinct_scopes_and_exact_dependencies(app, import_, call, capsys):
    package = app.parent / "rp_units"
    package.mkdir()
    sources = {"rp_units/__init__.py": b"",
               "rp_units/ops.py": b"from . import base\nSCALE = 5\ndef adjust(x): return base.adjust(x) * SCALE\n",
               "rp_units/base.py": b"from .terms import RATE as OFFSET\ndef adjust(x): return x + OFFSET\n",
               "rp_units/terms.py": b"RATE = 2\n"}
    for name, data in sources.items():
        (app.parent / name).write_bytes(data)
    app.write_text(f"{import_}\ndef adjust(x): return {call}(x) + 7\n"
                   "if __name__ == '__main__':\n    print(adjust(4))\n")
    tree, dependencies = _linked(app)
    assert dependencies == sources
    assert not any(isinstance(n, (ast.ImportFrom, ast.Import)) for n in ast.walk(tree))
    assert not any(k.split(".")[0] == "rp_units" for k in sys.modules)
    # Execute only this in-memory test tree, after linking is complete.
    exec(compile(tree, "<linked>", "exec"), {"__name__": "__main__"})
    assert capsys.readouterr().out.strip() == "37"


@pytest.mark.parametrize("module", [
    "print('observable')\ndef apply(x): return x\n",
    "raise Exception()\ndef apply(x): return x\n",
    "from rp_tools import apply\n",
    "from rp_tools import *\n",
    "from sys import exit\ndef apply(x): return x\n",
    "def apply(x): return caller(x)\n",
    "def apply(x): return __name__\n",
    "def apply(x): return x\ndef apply(x): return 3\n",
    "def apply(x, y=print(2)): return x\n",
    "@print\ndef apply(x): return 5\n",
    "def apply(x, x): return x\n",
    "def apply(x):\n    global k\n    k = x\n    return k\n",
    "def apply(x):\n    import os\n    return os.getpid()\n",
    "def apply(x): return _rp_link_0(x)\n",
    "FACTOR = print('observable')\ndef apply(x): return x\n",
    "# coding: latin-1\ndef apply(x): return x\n",
])
def test_unresolved_effectful_or_invalid_library_never_executes(app, module, capsys):
    (app.parent / "rp_tools.py").write_text(module)
    app.write_text("from rp_tools import apply\ndef caller(x): return 99\nprint(apply(4))\n")
    assert _linked(app) is None
    assert not capsys.readouterr().out


@pytest.mark.parametrize("body", [
    "from rp_tools import apply\napply = 3\nprint(apply(4))",
    "from rp_tools import apply\ndef f(apply): return apply(1)\nprint(f(42))",
    "import rp_tools\nrp_tools.apply = 3\nprint(rp_tools.apply(4))",
    "from rp_tools import apply as len\nprint(len(4))",
    "from rp_tools import apply\nprint(apply)",
    "from rp_tools import apply\nprint(tuple(apply for apply in range(5)))",
    "import rp_tools\nprint([rp_tools.apply(1) for rp_tools in range(2)])",
    "from rp_tools import apply\ndef _rp_link_0(n):return 1\nprint(apply(4))",
    "from rp_tools import apply\nimport sys as _rp_link_0\nprint(apply(4))",
    "from rp_tools import apply as sys\nprint(sys(4))",
    "from rp_tools import apply\ndef abs(x): return -9\nprint(apply(4))",
    "from rp_tools import apply\nabs = 1\nprint(apply(4))",
    "import rp_tools\nprint(rp_tools.missing(4))",
    "import rp_tools\nprint(rp_tools.__dict__)",
    "from rp_tools import *\nprint(apply(4))",
    "from .rp_tools import apply\nprint(apply(4))",
    "from rp_tools import apply\ndef g(n,n):return n\nprint(apply(4))",
])
def test_decline_invalid_or_shadowed_entry(app, body):
    (app.parent / "rp_tools.py").write_text("def apply(x):return x*3")
    app.write_text(body)
    assert _linked(app) is None


@pytest.mark.parametrize("reason", ["meta_path", "loaded", "pycache", "extension", "directory",
                                    "safe_path", "case", "pycache_prefix", "stdlib", "path_hooks", "finder"])
def test_alternate_import_resolution_declines(app, monkeypatch, reason):
    helper = app.parent / "rp_tools.py"
    helper.write_text("def apply(x): return x")
    assert _linked(app) is not None
    if reason == "meta_path":
        monkeypatch.setattr(sys, "meta_path", [object(), *sys.meta_path])
    elif reason == "path_hooks":
        monkeypatch.setattr(sys, "path_hooks", [object(), *sys.path_hooks])
    elif reason == "finder":
        monkeypatch.setitem(sys.path_importer_cache, str(app.parent), object())
    elif reason == "loaded":
        monkeypatch.setitem(sys.modules, "rp_tools", None)
    elif reason == "pycache":
        folder = app.parent / "__pycache__"
        folder.mkdir()
        (folder / f"rp_tools.{sys.implementation.cache_tag}.pyc").write_bytes(b"cache")
    elif reason == "extension":
        helper.with_suffix(_imp.extension_suffixes()[0]).touch()
    elif reason == "directory":
        (app.parent / "rp_tools").mkdir()
    elif reason == "safe_path":
        from types import SimpleNamespace
        monkeypatch.setattr(sys, "flags", SimpleNamespace(safe_path=True))
    elif reason == "case":
        monkeypatch.setenv("PYTHONCASEOK", "1")
    elif reason == "pycache_prefix":
        monkeypatch.setattr(sys, "pycache_prefix", str(app.parent))
    else:
        helper.rename(app.parent / "statistics.py")
        app.write_text("from statistics import apply\nprint(apply(3))")
    assert _linked(app) is None


def test_initializer_and_cycle_decline(app, capsys):
    folder = app.parent / "pkg_local"
    folder.mkdir()
    init = folder / "__init__.py"
    init.write_text("print(42)")
    (folder / "first.py").write_text("def apply(x): return x")
    app.write_text("from pkg_local.first import apply\nprint(apply(3))")
    assert _linked(app) is None
    assert not capsys.readouterr().out
    init.write_text("'plain package'")
    assert _linked(app) is not None
    (folder / "first.py").write_text("from .second import adjust\ndef apply(x):return adjust(x)")
    (folder / "second.py").write_text("from .first import apply\ndef adjust(x):return apply(x)")
    assert _linked(app) is None


@pytest.mark.parametrize("args", ["x=2, y=3", "2, z=3", "2, y=3, y=4", "2, **{'y': 3}",
                                  "2, b=4, y=3", "2, y=3", "*[2], y=3, b=4"])
def test_no_rebinding_or_reordering_linked_arguments(app, args):
    (app.parent / "rp_tools.py").write_text("def apply(x, /, y, b): return x + y * b\n")
    app.write_text(f"from rp_tools import apply\nprint(apply({args}))\n")
    assert _linked(app) is None
