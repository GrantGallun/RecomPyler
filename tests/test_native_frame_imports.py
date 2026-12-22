"""Closed frame planning uses the instruction ABI without importing the scalar compiler."""
import builtins
from pathlib import Path
import runpy

import pytest

from recompyler import _stencil_ops as ops


planner = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))
CLOSED = "d = {2: 3}\nfor key in d:\n    print(d[key])"
DIRECT = """from __future__ import annotations
def width():
    class Pair:
        x: int
        y: int
    return len(Pair.__annotations__)
print(width())
"""


@pytest.fixture
def no_backend(monkeypatch):
    original = builtins.__import__
    def check(name, globals=None, locals=None, fromlist=(), level=0):
        if name.endswith("_stencil_compile") or "_stencil_compile" in (fromlist or ()):
            pytest.fail("closed frames requested the scalar compiler")
        return original(name, globals, locals, fromlist, level)
    monkeypatch.setattr(builtins, "__import__", check)


def test_closed_success_and_decline(no_backend):
    assert planner["plan"](CLOSED)
    assert not planner["_closed_script"](planner["_parse"](CLOSED.replace("d[key]", "locals()")))


def test_direct_success_and_decline(no_backend):
    assert planner["_direct_frames"](planner["_parse"](DIRECT))
    assert not planner["_direct_frames"](planner["_parse"]("print(1,2)"))


def test_audit_only_after_encoding(monkeypatch):
    from recompyler import _stencil_compile as compiler
    seen = []
    monkeypatch.setattr(compiler, "_direct_site", seen.append)
    assert planner["plan"](CLOSED)
    assert seen
    seen.clear()
    assert planner["_direct_frames"](planner["_parse"](DIRECT))
    assert seen
    seen.clear()
    result = (((), 1, (), tuple(range(ops.STENCIL_MAX_LOCAL_ARRS + 1))), ("unused",))
    assert planner["_encode_frames"](result) is None
    assert not seen


@pytest.mark.parametrize("tag,expected", [
    ("I64", 128), ("BOOL", 129), ("F64", 130), ("WIDE_INTEGER", 163),
    ("SHA256_HEX", 164), ("REPEAT_LIST", 165), ("SORTED_COUNTS", 166),
    ("I64_ARR_LOCAL", 150), ("F64_ARR_LOCAL", 151), ("I64_ARR_RO", 152),
    ("F64_ARR_RO", 153), ("BOOL_ARR_LOCAL", 154), ("BOOL_ARR_RO", 155),
    ("ROWS", 156), ("SEQ_SLICE", 158), ("NUMBERS", 160), ("NUMBER", 161),
])
def test_output_abi(no_backend, tag, expected):
    part = (getattr(ops, "T_" + tag), 3, 0)
    assert planner["_output"]([part]) == bytes((expected, 3))


def test_closed_literal_policy(no_backend):
    result = (((), 1, ((ops.ST_RET_NONE, 0, 0, 0, ("ok",), 0),), ()), ())
    assert planner["_encode_frames"](result) is None
    assert planner["_encode_frames"](result, literal=True).endswith(b"\x02ok")
