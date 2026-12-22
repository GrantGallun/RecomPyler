"""Shared dependency and data flow invariants, independent of the native ABI."""
from recompyler import _stencil_compile as st
from recompyler._stencil_graph import reads
from recompyler._stencil_ir import element_graph, vector_plan


def row(op, a, b, d):
    return op, a, b, d, 0, -1


def test_effect_boundaries_and_implicit_dependencies():
    assert reads(row(st.ST_ARR_LOAD, 8, 24, 32)) == (8, 16, 24)
    assert reads(row(st.ST_MOV, 0, 0, 8)) == (0,)
    assert reads(row(st.ST_FADD, 0, 8, 16)) == (0, 8)
    for op in (st.ST_ARR_STORE, st.ST_FIELD_STORE, st.ST_CALL_HELPER, st.ST_JMP, -1):
        assert reads(row(op, 8, 24, 32)) is None


def test_pure_planning_skips_unloaded_fork_on_stock_python(monkeypatch):
    import sys
    monkeypatch.delitem(sys.modules, "_recompyler_fork", raising=False)
    monkeypatch.setattr(sys, "builtin_module_names", ())
    assert st._native_planner_adapter() is None
    assert not st._supports_reordering()


def graph(rows):
    return element_graph(rows, {0, 16}, {32: 32, 40: 32}, 48, 16, 56, set(range(0, 56, 8)))


def test_overwrites_keep_the_original_value_and_operand_order():
    rows = [row(st.ST_ARR_LOAD, 0, 48, 56), row(st.ST_FMUL, 40, 56, 56),
            row(st.ST_MOV, 56, 0, 64), row(st.ST_ARR_LOAD, 16, 48, 56),
            row(st.ST_FSUB, 56, 64, 56)]
    assert graph(rows) == ((0, 16), [(st.ST_FMUL, 32, 0, False),
                                    (st.ST_FSUB, 16, ~0, True)], ~1)
    for bad in (row(st.ST_MOV, 80, 0, 56), row(st.ST_MOV, 32, 0, 48),
                row(st.ST_ARR_STORE, 16, 48, 56), row(st.ST_ARR_LOAD, 0, 32, 56),
                row(st.ST_ARR_LOAD, 24, 48, 56), row(st.ST_IADD, 32, 32, 56)):
        assert graph(rows + [bad]) is None


def test_vector_order_and_unproven_loops():
    def update(y, factor, x):
        for i in range(len(y)):
            y[i] = (y[i] - x[i]) * factor

    def shifted(y, factor, x):
        for i in range(len(y)):
            y[i] = (y[i] - x[i - 1]) * factor

    kinds = (st.ST_ARG_F64_SEQ_RW, st.ST_ARG_F64, st.ST_ARG_F64_SEQ_RO)
    spec = st.compile_stencil(update, arg_kinds=kinds)
    assert vector_plan(spec) == ((("subtract", (0, 2), 3), ("multiply", (3, 1), 0)), (0, 1, 2))
    assert vector_plan(st.compile_stencil(shifted, arg_kinds=kinds)) is None
    assert vector_plan((*spec[:3], 0, *spec[4:])) is None
    assert vector_plan(None) is None
