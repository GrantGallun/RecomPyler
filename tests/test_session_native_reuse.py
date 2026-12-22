"""Only symbolic references may cross module and job lifetimes."""
import gc
import sys
from types import ModuleType
import weakref

import pytest

from recompyler import _library_plan as plan


def _resolve(module, cache):
    return list(plan.dependencies(module.__name__, {("run",)}, set(),
                                  lambda fn, *, dependency: dependency, cache))


def test_cached_paths_rebind_new_module_without_pinning_code(monkeypatch):
    cache = {}
    decoded = []
    original = plan.instructions

    def count(code):
        decoded.append(code.co_name)
        return original(code)

    monkeypatch.setattr(plan, "instructions", count)
    name = "_test_session_reuse"
    first = ModuleType(name)
    monkeypatch.setitem(sys.modules, name, first)
    source = "def run(n): return op(n)\ndef op(n): return n + "
    exec(source + "1", vars(first))
    assert _resolve(first, cache) == [first.run, first.op]
    assert decoded == ["run"]
    refs = [weakref.ref(obj) for obj in (first, first.run, first.op, first.run.__code__)]
    second = ModuleType(name)
    sys.modules[name] = second
    del first
    gc.collect()
    assert all(r() is None for r in refs)
    exec(source + "2", vars(second))
    assert _resolve(second, cache) == [second.run, second.op]
    assert decoded == ["run"]
    assert second.run(3) == 5


def test_names_opcodes_and_nested_bodies_are_independent(monkeypatch):
    module = ModuleType("_test_session_references")
    monkeypatch.setitem(sys.modules, module.__name__, module)
    child = module.child = ModuleType("_child")
    exec("def left(x): return x\ndef right(x): return -x", vars(child))
    cache = {}
    # The outer code stays unchanged while a nested function changes names.
    for name in ("left", "right"):
        exec(f"def run():\n    def inner(x): return child.{name}(x)\n    return inner",
             vars(module))
        assert _resolve(module, cache) == [module.run, vars(child)[name]]
    module.left = child.right
    exec("def run(x): return child.left(x)", vars(module))
    assert _resolve(module, cache) == [module.run, child.left]
    names = module.run.__code__.co_names
    exec("def run(x): return child, left(x)", vars(module))
    assert names == module.run.__code__.co_names
    assert _resolve(module, cache) == [module.run, child.right]


def test_symbolic_cache_is_bounded(monkeypatch):
    module = ModuleType("_test_session_limit")
    monkeypatch.setitem(sys.modules, module.__name__, module)
    cache = {}
    for i in range(90):
        exec(f"def run(): return target{i}()", vars(module))
        assert _resolve(module, cache) == [module.run]
    assert len(cache) == 64


def test_nonstandard_name_table_is_never_hashed_or_cached():
    class Names(tuple):
        def __hash__(self):
            pytest.fail("speculative name table hash")

    def run():
        return sys.modules

    code = run.__code__.replace(co_names=Names(run.__code__.co_names))
    if type(code.co_names) is tuple:
        pytest.skip("interpreter normalized the table")
    cache = {}
    assert plan._references(code, cache)[0] == (("sys", "modules"),)
    assert not cache


def test_fresh_function_reusing_code_does_not_inherit_backoff(monkeypatch):
    from recompyler._session_native import start_session

    root = compile("from _session_job import apply\napply(())", "client.py", "exec")
    code = compile("def apply(items):\n    for item in items: item.missing()", "job.py", "exec")
    module = ModuleType("_session_job")
    monkeypatch.setitem(sys.modules, module.__name__, module)
    exec(code, vars(module))
    session = start_session(root)
    if session is None:
        pytest.skip("requires native session support")

    def job():
        session.begin([])
        try:
            exec(root, {})
        finally:
            session.end()
        return session.skipped

    try:
        assert [job() for _ in range(3)] == [0, 0, 1]
        before = weakref.ref(module.apply)
        previous = module.apply.__code__
        exec(code, vars(module))
        gc.collect()
        assert before() is None
        assert module.apply.__code__ is previous
        assert job() == 0
    finally:
        session.close()
