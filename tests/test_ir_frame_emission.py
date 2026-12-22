"""Shared ownership operations in offline frame objects."""
import sys
from types import ModuleType, SimpleNamespace

from llvmlite import binding, ir
import pytest

from recompyler.ir import typed


def _body(sites, *, name='body', offline=True, training=True, level=3):
    module = ir.Module()
    ptr = ir.IntType(8).as_pointer()
    sig = ir.FunctionType(ir.VoidType(), [ptr])
    ir.Function(module, sig, name='_Py_Dealloc')
    function = ir.Function(module, sig, name=name)
    cache = SimpleNamespace(object_only=offline, training=object() if training else None)
    root = typed._Root(None, entry=0, cache=cache, opt_level=level)
    root.b = ir.IRBuilder(function.append_basic_block('entry'))
    root.i32 = ir.IntType(32)
    root.word = ir.IntType(64)
    root.call = lambda symbol, kind, args: root.b.call(module.globals[symbol], args)
    for i in range(sites):
        root.incref(function.args[0])
        root.decref(function.args[0])
    root.b.ret_void()
    binding.parse_assembly(str(module)).verify()
    return module, function


@pytest.mark.parametrize('count', [1, 2, 8])
def test_shared_checks_are_ordered_and_private(count):
    module, fn = _body(count)
    targets = [i.callee.name for block in fn.blocks for i in block.instructions
               if isinstance(i, ir.CallInstr)]
    assert targets == ['typed_incref', 'typed_decref'] * count
    for name in set(targets):
        helper = module.globals[name]
        assert helper.linkage == 'internal'
        assert ('noinline' in helper.attributes) == (count > 1)
        assert 'icmp sge i32' in str(helper)
    assert str(module.globals['typed_decref']).count('_Py_Dealloc') == 1


@pytest.mark.parametrize('kwargs', [
    {'offline': False}, {'training': False}, {'level': 1}, {'name': 'typed_reload_frame'},
])
def test_other_emission_paths_stay_inline(kwargs):
    module, fn = _body(2, **kwargs)
    assert 'typed_incref' not in module.globals and 'typed_decref' not in module.globals
    assert str(fn).count('_Py_Dealloc') == 2


@pytest.mark.skipif(not typed._on_fork(), reason="requires the Windows fork")
def test_snapshot_alias_lifetime_and_release_order():
    from recompyler import _run_cache_worker as worker
    from recompyler.ir import _fork_entry_native as fork, typed_loader

    module = ModuleType('alias_replacement')
    exec("""
def keep(items, n):
    a = items[0]
    b = items[1]
    for i in range(n):
        a = items[i & 1]
        b = items[(i + 1) & 1]
    return a, b
""", vars(module))
    fn = module.keep
    x, y = object(), object()
    pair = [x, y]
    for _ in range(80):
        assert fn(pair, 9) == (x, y)
    code = fn.__code__
    packs = []
    records = {1: (code, [(code, [(1, None)], code._co_code_adaptive)])}
    assert worker._compile_snapshot(module.__name__, records, {}, sink=packs.append)
    released = []

    class Token:
        def __init__(self, key):
            self.key = key

        def __del__(self):
            released.append(self.key)

    with typed_loader._install_snapshot(module, packs[0]) as session:
        before = fork.runtime_stats()
        refs = sys.getrefcount(x), sys.getrefcount(y)
        for n in range(1, 50):
            assert fn(pair, n) == ((x, y) if n & 1 else (y, x))
        assert session.stats['loaded'] == 1
        assert fork.runtime_stats()['completions'] > before['completions']
        assert (sys.getrefcount(x), sys.getrefcount(y)) == refs
        a, b = fn([Token(1), Token(2)], 4)
        assert released == []
        del a
        assert released == [2]
        del b
        assert released == [2, 1]
        with pytest.raises(IndexError):
            fn([Token(3)], 2)
        assert released == [2, 1, 3]
