"""Restore a temporary numeric list only in bodies that can adopt one."""
from llvmlite import binding, ir
import pytest

from recompyler.ir import typed


def _sites(adopt):
    mod = ir.Module()
    fn = ir.Function(mod, ir.FunctionType(ir.VoidType(), []), name='body')
    entry = fn.append_basic_block('entry')
    first = fn.append_basic_block('first')
    later = fn.append_basic_block('later')
    mark = ir.Function(mod, fn.function_type, name='mark')
    root = typed._Root(None, entry=0)
    root.word = ir.IntType(64)
    root.i32 = ir.IntType(32)
    root.shadow_ctx = None
    root.pending_restores = []
    b = root.b = ir.IRBuilder(first)
    root.restore_shadows()
    b.call(mark, [])
    root.restore_shadows()
    b.call(mark, [])
    b.branch(later)
    b.position_at_end(later)
    if adopt:
        # A backedge can reach a restore emitted before adoption was known.
        with b.goto_entry_block():
            ctx = ir.LiteralStructType([root.word] * 3)
            root.shadow_ctx = b.alloca(ctx, name='shadow_ctx')
        signature = ir.FunctionType(ir.VoidType(), [ctx.as_pointer()])
        root.restore_fn = ir.Function(mod, signature, name='restore')
    b.call(mark, [])
    root.restore_shadows()
    b.branch(first)
    b.position_at_end(entry)
    root.finish_shadows()
    b.branch(first)
    binding.parse_assembly(str(mod)).verify()
    return fn


def test_empty_body_omits_context_and_calls():
    fn = _sites(False)
    assert 'alloca' not in str(fn)
    assert 'restore' not in str(fn)
    assert str(fn).count('call void @"mark"') == 3


def test_late_adoption_preserves_call_positions_and_initializes_counts():
    fn = _sites(True)
    entry, first, later = fn.blocks
    def calls(block):
        return [i.callee.name for i in block.instructions if isinstance(i, ir.CallInstr)]
    assert calls(first) == ['restore', 'mark', 'restore', 'mark']
    assert calls(later) == ['mark', 'restore']
    stores = [i for i in entry.instructions if i.opname == 'store']
    assert [i.operands[1].indices[-1].constant for i in stores] == [0, 2]
    assert all(i.operands[0].constant == 0 for i in stores)


@pytest.mark.skipif(not typed._on_fork(), reason='requires the Windows fork')
@pytest.mark.parametrize('kind', [int, float])
def test_live_list_alias_and_failure_after_stores(kind, monkeypatch):
    ns = {}
    exec("""
def update(xs, ys, k, n):
    for i in range(n):
        for j in range(3):
            xs[j] = xs[j] * k + ys[j]
    return xs
""", ns)
    update = ns['update']
    def items():
        return [kind(2), kind(3), kind(4)]
    for _ in range(60):
        update(items(), items(), kind(2), 3)
    finish = typed._Root.finish_shadows
    emitted = []
    def trace(root):
        finish(root)
        if root.shadow_ctx is not None:
            emitted.append(root)
    monkeypatch.setattr(typed._Root, 'finish_shadows', trace)
    typed.compile_typed(update)
    try:
        assert emitted
        for root in emitted:
            assert 'typed_restore_maybe' not in root.module.globals
            assert any(isinstance(i, ir.CallInstr) and i.callee is root.restore_fn
                       for block in root.module.globals['body'].blocks for i in block.instructions)
        shared = items()
        assert update(shared, shared, kind(2), 3) is shared
        assert type(shared) is list and shared == [54, 81, 108]
        values = items()
        with pytest.raises(IndexError):
            update(values, items()[:2], kind(2), 3)
        assert type(values) is list and values == [6, 9, 4]
        assert all(type(item) is kind for item in shared + values)
        values.append(kind(1))
        assert len(values) == 4
    finally:
        typed._HANDLES.pop(update).close()
