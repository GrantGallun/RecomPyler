import ast
from pathlib import Path
import runpy

import pytest

ROOT = Path(__file__).resolve().parents[1]
plan = runpy.run_path(str(ROOT / "tools/_native_run.py"))["plan"]
EXAMPLES = ROOT / "tools/kernel_lab/opcode_examples"


@pytest.mark.parametrize("name", ["class_scope", "annotation_scope"])
def test_namespace(name):
    assert plan((EXAMPLES / (name + ".py")).read_bytes())


@pytest.mark.parametrize("old,new", [
    ("class Spec:", "class Spec(list):"), ("class Spec:", "@decorate\n    class Spec:"),
    ("class Spec:", "class Spec:\n        def __init__(self): pass"),
    ("class Spec:", "class Spec:\n        __slots__ = ()"),
    ("_flags_ = flags", "flags = flags"),
    ("_flags_ = flags", "_flags_ = log(flags)"),
    ("return Spec.mode", "return Spec"),
    ("return Spec.mode", "Spec.mode = 42\n    return Spec.mode"),
    ("return Spec.mode", "return Spec.__dict__"),
    ("return Spec.mode", "return Spec.unknown"),
])
def test_escape_or_dynamic_lookup_declines(old, new):
    from recompyler._native_class_scope import normalize
    source = (EXAMPLES / "class_scope.py").read_text()
    assert normalize(ast.parse(source.replace(old, new))) is None


@pytest.mark.parametrize("old,new", [
    ("enabled: bool", "enabled: unknown"),
    ("enabled: bool", "enabled: callback()"),
    ("enabled: bool", "enabled: bool\n        bool = 0"),
    ("def width()", "def width(bool)"),
    ("def width()", "bool = int\ndef width()"),
    ("len(Theme.__annotations__)", "Theme.__annotations__"),
    ('["enabled"]', '["missing"]'),
])
def test_unknown_annotation_declines(old, new):
    from recompyler._native_class_scope import normalize
    source = (EXAMPLES / "annotation_scope.py").read_text()
    assert normalize(ast.parse(source.replace(old, new))) is None
