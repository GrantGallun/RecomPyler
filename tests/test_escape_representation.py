"""Representation decisions on the checked heap ABI."""
import ast
from unittest.mock import patch

import pytest

from recompyler.escape import EscapeAnalysis, FunctionIR


def function(name, body, params=(), records=(), **flags):
    source = f"def {name}({','.join(params)}):\n" + ''.join(
        f"    {line}\n" for line in body.splitlines())
    return FunctionIR(name, source, params, dict(records), **flags)


def test_fields_and_readonly_require_different_effects():
    analysis = EscapeAnalysis([
        function("read", "return F[p]", ("p",)),
        function("write", "F[p] = 4", ("p",)),
        function("publish", "external(p)", ("p",)),
        function("keyword", "external(obj=p)", ("p",)),
        function("method", "p.publish()", ("p",)),
        function("observe", "return p == q", ("p", "q")),
    ])
    assert analysis.readonly_inputs("read")
    assert analysis.can_pass_fields("write", 0)
    assert not analysis.readonly_inputs("write")
    for name in ("observe", "publish", "keyword", "method"):
        assert not analysis.can_pass_fields(name, 0)
        assert not analysis.readonly_inputs(name)
    assert not analysis.readonly_inputs("missing")


@pytest.mark.parametrize("expr, expected", [
    ("a", "Cell"), ("a if flag else b", None),
    ("a if flag else p", None), ("a if flag else external()", None),
])
def test_single_fresh_layout(expr, expected):
    analysis = EscapeAnalysis([function(
        "make", f"a=alloc(1)\nb=alloc(1)\nresult={expr}\nreturn result",
        ("p",), (("a", "Cell"), ("b", "Other")), object_return=True)])
    assert analysis.fresh_record("make") == expected


@pytest.mark.parametrize("body, safe", [
    ("forward(a)", True),
    ("forward(alias(a))", True),
    ("forward(a if flag else b)", True),
    ("forward(a)\nforward(p)", False),
    ("forward(a)\nforward(unknown())", False),
    ("q=a if flag else unknown()\nforward(q)", False),
    ("forward(a)\nforward(I[p])", False),
    ("forward(a)\nforward()", False),
    ("return 0", False),  # unseeded recursive cycle
])
def test_receiver_proof_follows_forwarding_cycles_and_all_callers(body, safe):
    analysis = EscapeAnalysis([
        function("entry", "a=alloc(1)\nb=alloc(1)\n" + body, ("p",),
                 (("a", "Cell"), ("b", "Cell"))),
        function("alias", "return x", ("x",), object_return=True),
        function("forward", "if flag:\n    forward(x)\nctor(x)", ("x",)),
        function("ctor", "F[x]=1.0", ("x",), constructor=True),
    ])
    with patch.object(ast, "walk", side_effect=AssertionError("repeated AST walk")):
        assert analysis.fresh_receivers("entry", receiver_index=0) is safe


def test_local_records_honor_escape_and_selection():
    analysis = EscapeAnalysis([
        function("entry", "a=alloc(1)\nb=alloc(1)\nc=alloc(1)\nread(b)\nexternal(c)",
                 records=(("a", "Cell"), ("b", "Cell"), ("c", "Cell"))),
        function("read", "return F[x]", ("x",)),
    ])
    assert [t for t, _, _ in analysis.local_records("entry", "abcde")] == ["entry:a", "entry:b"]
    assert [t for t, _, _ in analysis.local_records("entry", "b")] == ["entry:b"]
