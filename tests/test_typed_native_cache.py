"""A fresh interpreter can install typed native bodies without running LLVM codegen."""
import os
from pathlib import Path
import subprocess
import sys
import textwrap

import pytest

from recompyler.ir import typed


@pytest.mark.skipif(not typed._on_fork(), reason="requires the Windows fork")
@pytest.mark.parametrize("first", ["list", "range"])
def test_overlapping_loop_entries_preserve_dispatch(first):
    import dis
    from types import ModuleType
    from recompyler import _run_cache_worker as worker
    from recompyler.ir import _fork_entry_native as fork, typed_loader

    module = ModuleType("sequential")
    exec("""
def compute(xs, ys):
    total = 0
    for x in xs:
        total += x
    for y in ys:
        total -= y * 7
    return total
""", vars(module))
    compute = module.compute
    xs = list(range(11)) if first == "list" else range(11)
    ys = [7, -5, 8, 6, 2]
    for _ in range(64):
        assert compute(xs, ys) == -71
    code = compute.__code__
    jumps = [(4, i.offset) for i in dis.get_instructions(code) if i.opname == "JUMP_BACKWARD"]
    assert len(jumps) == 2
    functions = {1: (code, [(code, jumps, code._co_code_adaptive)])}
    packs = []
    assert worker._compile_snapshot(module.__name__, functions, {}, sink=packs.append)
    pack, = packs
    _, index = typed_loader._read_index(pack, typed_loader._runtime()[2], module.__name__, True)
    _, (group,) = index[typed_loader._selector(code)]
    entries = group[2]
    assert [(event, pc) for event, pc, _ in entries] == jumps
    # One image dispatches to the selected header's own iterator state.
    assert entries[0][2] == entries[1][2]
    with typed_loader._install_snapshot(module, pack) as session:
        assert session.stats["registered"] == 1
        before = fork.runtime_stats()
        assert compute(xs, ys) == -71
        assert session.stats["loaded"] == 1
        assert compute(xs[:0], ys) == -126
        assert session.stats["loaded"] == 2
        assert fork.runtime_stats()["completions"] == before["completions"] + 2
        # Republish a different iterator at the second header on a guard
        # miss. An incorrect resume at the first header adds instead.
        assert compute(xs[:0], range(6)) == -105

    with typed_loader._install_snapshot(module, pack):
        before = fork.runtime_stats()
        for _ in range(24):
            assert compute((x for x in (11, 13, 17)), []) == 41
        assert fork.runtime_stats()["retired"] == before["retired"] + 1
        before = fork.runtime_stats()
        assert compute(xs[:0], ys) == -126
        assert fork.runtime_stats()["completions"] == before["completions"] + 1


@pytest.mark.skipif(not typed._on_fork(), reason="requires the Windows fork")
@pytest.mark.parametrize('outer,inner', [
    (list, list), (list, range), (range, range), (range, list),
])
def test_nested_loop_entries_check_depth_before_reading_suffix(outer, inner):
    import dis
    from types import ModuleType
    from recompyler import _run_cache_worker as worker
    from recompyler.ir import _fork_entry_native as fork, typed_loader

    module = ModuleType("nested_iters")
    exec("""
def fold(xs, ys):
    total = 0
    for x in xs:
        total += x
        for y in ys:
            total += x * y - 1
    return total
""", vars(module))
    fold = module.fold
    xs = outer(range(7)) if outer is list else range(7)
    ys = inner(range(6)) if inner is list else range(6)

    def reference(xs, ys):
        return sum(x + sum(x * y - 1 for y in ys) for x in xs)

    for _ in range(64):
        assert fold(xs, ys) == reference(xs, ys)
    code = fold.__code__
    jumps = [(4, i.offset) for i in dis.get_instructions(code) if i.opname == "JUMP_BACKWARD"]
    assert len(jumps) == 2
    functions = {1: (code, [(code, jumps, code._co_code_adaptive)])}
    packs = []
    assert worker._compile_snapshot(module.__name__, functions, {}, sink=packs.append)
    pack, = packs
    _, index = typed_loader._read_index(pack, typed_loader._runtime()[2], module.__name__, True)
    _, (group,) = index[typed_loader._selector(code)]
    entries = group[2]
    assert [(event, pc) for event, pc, _ in entries] == jumps
    assert entries[0][2] == entries[1][2]
    with typed_loader._install_snapshot(module, pack) as session:
        before = fork.runtime_stats()
        assert fold(xs, ys[:0]) == sum(xs)
        assert session.stats['loaded'] == 1
        assert fold(xs, ys) == reference(xs, ys)
        assert session.stats['loaded'] == 2
        assert fork.runtime_stats()['completions'] >= before['completions'] + 2
        # The inner route must retain the outer iterator and exact progress
        # if its second word fails the representation guard.
        changed = range(2, 7) if inner is list else [4, -5, 6, 7]
        assert fold(xs, changed) == reference(xs, changed)
        assert fold((x for x in xs), ys) == reference(xs, ys)
        assert fold(xs, ys) == reference(xs, ys)


@pytest.mark.skipif(not typed._on_fork(), reason="requires the Windows fork")
def test_shared_empty_and_nested_iterator_entries(tmp_path):
    import dis
    from types import ModuleType
    from recompyler import _run_cache_worker as worker
    from recompyler.ir import typed_loader

    module = ModuleType("three_levels")
    exec("""
def collect(n, xs, ys):
    total = 0
    while n > 0:
        n -= 1
        total += 7
        for x in xs:
            total -= x
            for y in ys:
                total += x * y + n
    return total
""", vars(module))
    collect = module.collect
    xs, ys = list(range(6)), range(8)
    for _ in range(64):
        collect(4, xs, ys)
    code = collect.__code__
    jumps = [(4, i.offset) for i in dis.get_instructions(code) if i.opname == "JUMP_BACKWARD"]
    assert len(jumps) == 3
    packs = []
    functions = {1: (code, [(code, jumps, code._co_code_adaptive)])}
    assert worker._compile_snapshot(module.__name__, functions, {}, sink=packs.append)
    pack, = packs
    _, index = typed_loader._read_index(pack, typed_loader._runtime()[2], module.__name__, True)
    _, (group,) = index[typed_loader._selector(code)]
    entries = group[2]
    assert [(event, pc) for event, pc, _ in entries] == jumps
    assert len({record for _, _, record in entries}) == 1
    cases = [(4, [], ys), (4, xs, range(0)), (4, xs, ys),
             (5, xs, [3, 9, 0]), (3, range(4), ys), (2, [2**80, 3], ys)]
    expected = [collect(*args) for args in cases]
    with typed_loader._install_snapshot(module, pack) as session:
        for i, (args, answer) in enumerate(zip(cases, expected)):
            assert collect(*args) == answer
            assert session.stats["loaded"] == min(i + 1, 3)


@pytest.mark.skipif(not typed._on_fork(), reason="requires the Windows fork")
def test_background_training_reuses_matching_objects(tmp_path, monkeypatch):
    import marshal
    from recompyler.ir import typed_cache
    from _recompyler_run import file_stamp
    from recompyler import _run_cache_worker as worker

    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setenv("RECOMPYLER_STENCIL_CACHE", "1")
    # The worker produces relocatable objects. None should become live here.
    def unexpected_engine(*args, **kwargs):
        pytest.fail("offline training started an execution engine")

    monkeypatch.setattr(typed.binding, "create_mcjit_compiler", unexpected_engine)
    temporary_file = typed_cache.NamedTemporaryFile
    writes = []

    def record_file(*args, **kwargs):
        writes.append(kwargs["dir"])
        return temporary_file(*args, **kwargs)

    monkeypatch.setattr(typed_cache, "NamedTemporaryFile", record_file)
    original = typed.compile_typed
    lowered = []

    def track(fn, **options):
        lowered.append(fn.__name__)
        entries = original(fn, **options)
        for _, _, entry in entries:
            assert "typed_adopt" not in entry.module.globals
            assert "typed_restore_all" not in entry.module.globals
        return entries

    monkeypatch.setattr(typed, "compile_typed", track)

    def train(app, constant, number=1):
        script = tmp_path / (app + ".py")
        script.write_text("\n" * len(app) + f"""
def affine(a, b):
    return ((a + b) + b) + {constant}
def repeat(a, b):
    return ((a + b) + b) + b
""")
        scope = {}
        exec(compile(script.read_text(), str(script), "exec"), scope)
        functions = {}
        for name in ("affine", "repeat"):
            fn = scope[name]
            for _ in range(100):
                fn(number, number)
            code = fn.__code__
            functions[name] = code, [(code, [(1, None)], code._co_code_adaptive)]
        task = tmp_path / "run" / app / "1" / "feedback"
        task.parent.mkdir(parents=True)
        job = {"__main__": (str(script), file_stamp(str(script)), functions, {})}
        task.write_bytes(marshal.dumps((None, sys.path, job)))
        lowered.clear()
        writes.clear()
        assert worker.compile_module(str(task), "__main__")
        assert writes == [task.parent]  # Only the final module gets a temporary file.
        assert list(task.parent.glob("*.typed-module"))
        return sorted(lowered)

    assert train("a", 3) == ["affine", "repeat"]
    assert train("other", 3) == []
    objects = list((tmp_path / "trained-objects-v2").glob("*.rpo"))
    assert len(objects) == 2
    # Sibling objects can share a protected group. Swap one path with an
    # authentic group from a different profile, preserving the sibling.
    assert train("float", 7, 1.5) == ["affine", "repeat"]
    foreign = next(p for p in objects[0].parent.glob("*.rpo") if p not in objects)
    os.replace(foreign, objects[0])
    assert len(train("repaired", 3)) == 1
    assert train("edited", 7) == ["affine"]
    assert train("again", 7) == []
    monkeypatch.setenv("RECOMPYLER_STENCIL_CACHE", "0")
    assert train("disabled", 7) == ["affine", "repeat"]


@pytest.mark.skipif(not typed._on_fork(), reason="requires the Windows fork")
def test_training_tracks_only_reachable_profiles(tmp_path, monkeypatch):
    import dis
    import marshal
    from types import ModuleType
    from weakref import ref

    from _recompyler_run import _snapshot
    from recompyler import _run_cache_worker as worker
    from recompyler.ir import typed_loader

    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setenv("RECOMPYLER_STENCIL_CACHE", "1")
    original = typed.compile_typed
    lowered = []

    def track(fn, **options):
        lowered.append(fn.__name__)
        return original(fn, **options)

    monkeypatch.setattr(typed, "compile_typed", track)

    def train(app, *, leaf=2, method=12, target="leaf", base=3, float_helper=False,
              package="worker_deps"):
        module = ModuleType(package)
        monkeypatch.setitem(sys.modules, module.__name__, module)
        script = tmp_path / (app + ".py")
        module.__file__ = str(script)
        script.write_text("\n" * len(app) + f"""
BASE = {base}
def leaf(x): return x + x + {leaf}
def middle(x): return leaf(x) + 1
def root(x): return middle(x) + 1
def alt(x): return x * 5
def via(fn, x): return fn(x) + 1
def sibling(x): return x + BASE
class C:
    def transform(self, x): return x + {method}
def apply(c, x): return c.transform(x) + 1
def upper(x): return x.upper()
def control(x): return x + 8
""")
        exec(compile(script.read_text(), str(script), "exec"), vars(module))
        obj = module.C()

        def run():
            return (module.root(3), module.via(vars(module)[target], 2), module.sibling(4),
                    module.apply(obj, 6), module.upper("hi"), module.control(10))

        for _ in range(200):
            expected = run()
        if float_helper:
            for _ in range(300):
                module.leaf(1.5)
        counts = {}
        for name in ("root", "via", "sibling", "apply", "upper", "control"):
            code = vars(module)[name].__code__
            counts[id(code)] = ref(code), {(1, None): 10}
        offset = next(i.offset for i in dis.get_instructions(module.via) if i.opname == "CALL")
        targets = {id(module.via.__code__): {offset: vars(module)[target]}}
        job = _snapshot(counts, 8, str(script), call_targets=targets)
        task = tmp_path / "run" / app / "1" / "feedback"
        task.parent.mkdir(parents=True)
        task.write_bytes(marshal.dumps((None, sys.path, job)))
        lowered.clear()
        assert worker.compile_module(str(task), module.__name__)
        session = typed_loader.install_module(module, task.parent, trained_only=True)
        try:
            assert run() == expected
            assert session.stats["functions_loaded"] == 6
            module.BASE += 4
            module.leaf = module.alt
            module.C.transform = lambda self, x: -3
            assert run() == (17, 11, 8 + base, -2, "HI", 18)
        finally:
            session.close()
        return sorted(lowered)

    assert train("first") == ["apply", "control", "root", "sibling", "upper", "via"]
    assert train("moved", base=100) == []  # The global value is loaded at runtime.
    assert train("changed_leaf", leaf=5) == ["root", "via"]
    assert train("new_target", target="alt") == ["via"]
    assert train("changed_method", method=19) == ["apply"]
    assert train("new_profile", float_helper=True) == ["root", "via"]
    assert train("original") == []

    # Every binding belongs to the new package, including the inline helper
    # and method targets. None of their entry graphs need to be lowered again.
    from recompyler.ir.typed_cache import CACHE_STATS
    before = CACHE_STATS.copy()
    assert train("renamed", package="another_package", base=42) == []
    assert CACHE_STATS["trained_hit"] - before["trained_hit"] == 6
    assert CACHE_STATS["trained_written"] == before["trained_written"]
    assert CACHE_STATS["llvm_emitted"] == before["llvm_emitted"]
    assert train("edited_package", package="pkg.impl", leaf=18) == ["root", "via"]
    assert train("reverted", package="third_package") == []


@pytest.mark.skipif(not typed._on_fork(), reason="requires the Windows fork")
def test_offline_shared_frame_pipeline_preserves_callback_edits(tmp_path, monkeypatch):
    from types import ModuleType
    from recompyler.ir import llvm_semantics, typed_cache, typed_loader

    target = ModuleType("frame_feedback")
    monkeypatch.setitem(sys.modules, target.__name__, target)
    exec("""
def transform(x, y, observe):
    a = x + 7
    b = y * 2.5
    observe()
    a = (a + x) * 3 - (x * 2 - 1)
    b = (b + y) * 0.75 - (y * 2.5 + 1.25)
    observe()
    c = (a + x) * 2 + (a - x) * 3
    d = (b + y) * 0.5 + (b - y) * 1.75
    return c + d, a, b

def scalar(x, y):
    return (x + y) * y + 3
""", vars(target))
    calls = []
    original = llvm_semantics.optimize_module

    def record(module, machine, **options):
        calls.append(('typed_reload_frame' in str(module), options.get('shared_frame', False)))
        return original(module, machine, **options)

    monkeypatch.setattr(llvm_semantics, 'optimize_module', record)

    def run(change):
        seen = []

        def observe():
            data = sys._getframe(1).f_locals
            seen.append((data['a'], data['b']))
            if len(seen) == 1 and change is not None:
                data['a'] = change

        return target.transform(1000, 2.0, observe), seen

    with typed_cache.TrainingRun() as training:
        for _ in range(80):
            run(None)
            target.scalar(2, 3)
    result = training.publish([target.__name__], tmp_path)
    assert result['published'] == 2
    assert sorted(calls) == [(False, False), (True, True)]
    changes = [None, 9000, 1 << 95, -0.5, None]
    expected = [run(change) for change in changes]
    session = typed_loader.install_module(target, tmp_path, trained_only=True)
    try:
        assert target.scalar(6, 2) == 19
        assert [run(change) for change in changes] == expected
        assert session.stats["functions_loaded"] == 2
    finally:
        session.close()


@pytest.mark.skipif(not typed._on_fork(), reason="requires the Windows fork")
def test_offline_list_updates_restore_before_exception(tmp_path, monkeypatch):
    from types import ModuleType
    from recompyler.ir import typed_cache, typed_loader

    target = ModuleType("trained_update")
    monkeypatch.setitem(sys.modules, target.__name__, target)
    exec("""
def update(xs, gain):
    for i in range(3):
        xs[i] = xs[i] * gain + 0.5
""", vars(target))
    with typed_cache.TrainingRun() as training:
        for _ in range(60):
            target.update([1.0, 2.0, 3.0], 0.5)
    result = training.publish([target.__name__], tmp_path)
    assert result["published"] > 0
    session = typed_loader.install_module(target, tmp_path, trained_only=True)
    try:
        values = [1.0, 2.0, 3.0]
        target.update(values, 2.0)
        assert type(values) is list and values == [2.5, 4.5, 6.5]
        assert session.stats["functions_loaded"] == 1
        short = [2.0, 4.0]
        with pytest.raises(IndexError):
            target.update(short, 2.0)
        assert type(short) is list and short == [4.5, 8.5]
    finally:
        session.close()


@pytest.mark.skipif(not typed._on_fork(), reason="requires the Windows fork")
def test_portable_profile_shares_images_and_repairs_damaged_objects(tmp_path, monkeypatch):
    import dis
    import marshal
    from types import ModuleType
    from recompyler.ir import _typed_image, typed_cache, typed_loader

    monkeypatch.setenv("RECOMPYLER_STENCIL_CACHE", "1")
    stats = typed_cache.CACHE_STATS
    original = typed.binding.TargetMachine.emit_object
    emissions = []

    def track(target, module):
        emissions.append(1)
        return original(target, module)

    monkeypatch.setattr(typed.binding.TargetMachine, "emit_object", track)
    prepare = _typed_image.prepare_image
    preparations = []

    def count_image(obj, symbols):
        preparations.append(1)
        return prepare(obj, symbols)

    monkeypatch.setattr(_typed_image, "prepare_image", count_image)

    def publish(name, constant):
        target = ModuleType(name)
        monkeypatch.setitem(sys.modules, name, target)
        exec(f"""
def {name}_first(x, y): return (x + y) * y + {constant}
def {name}_second(x, y): return (x + y) * y + {constant}
""", vars(target))
        functions = getattr(target, name + '_first'), getattr(target, name + '_second')
        with typed_cache.TrainingRun() as training:
            for _ in range(60):
                for fn in functions:
                    fn(2, 3)
        feedback = {
            id(fn.__code__): {op.offset: op.opname for op in dis.get_instructions(fn, adaptive=True)}
            for fn in functions
        }
        emissions.clear()
        preparations.clear()
        before = stats.copy()
        result = training.publish([name], tmp_path, feedback=feedback, shared=tmp_path)
        assert result["published"] == 2
        assert len(preparations) == 1
        # Independent entry state and live bindings share one serialized image.
        path = Path(typed_loader._module_path(tmp_path, name))
        raw = path.read_bytes()
        size = int.from_bytes(raw[:4], "little")
        _, _, _, index = marshal.loads(raw[36:36 + size], allow_code=False)
        locations = [record for _, groups in index.values() for _, _, entries, _ in groups
                     for _, _, record in entries]
        assert len(locations) == 2 and len(set(locations)) == 1
        session = typed_loader.install_module(target, tmp_path, trained_only=True)
        try:
            for fn in functions:
                assert fn(3, 5) == 40 + constant
            assert session.stats['functions_loaded'] == 2
        finally:
            session.close()
        delta = stats - before
        return len(emissions), delta["trained_hit"], delta["llvm_shared_hit"]

    assert publish("alpha", 3) == (1, 1, 0)
    assert publish("beta", 3) == (0, 2, 0)
    profile, = (tmp_path / "trained-objects-v2").glob("*.rpo")
    profile.unlink()
    assert publish("recover_metadata", 3) == (0, 1, 1)
    assert publish("gamma", 4) == (1, 1, 0)
    assert publish("alpha", 3) == (0, 2, 0)
    objects = list((tmp_path / "llvm-objects-v2").glob("*.rpi"))
    assert len(objects) == 2
    first, second = (path.read_bytes() for path in objects)
    objects[0].write_bytes(second)
    objects[1].write_bytes(first)
    assert publish("swapped", 3) == (1, 1, 0)
    for path in objects:
        path.write_bytes(b"truncated")
    assert publish("delta", 3) == (1, 1, 0)
    for path in objects:
        path.unlink()
    assert publish("removed", 3) == (1, 1, 0)


@pytest.mark.skipif(not typed._on_fork(), reason="requires the Windows fork")
def test_object_pool_deduplicates_distinct_inputs_and_checks_references(tmp_path):
    from hashlib import sha256
    from _recompyler_adapter import adapter
    from recompyler._stencil_cache import StencilCache
    from recompyler.ir.typed_cache import _LLVMObjects

    cache = StencilCache(adapter, tmp_path, "test")
    left, right = sha256(b"left").digest(), sha256(b"right").digest()
    obj = b"same emitted bytes"
    first = _LLVMObjects(cache)
    first.save(left, obj)
    first.flush()
    second = _LLVMObjects(cache)
    second.save(right, obj)
    assert not second.store.dirty
    second.flush()
    third = _LLVMObjects(cache)
    assert third.lookup(left) == third.lookup(right) == obj
    path, = third.root.glob("*.rpi")
    digest = sha256(obj).digest()
    assert path.stem == digest.hex()
    # Even authenticated bytes under the right key must match the content hash.
    third.store.stage(path, digest, (b"different",))
    third.flush()
    assert _LLVMObjects(cache).lookup(left) is None


def test_llvm_object_key_includes_target_and_pipeline(monkeypatch):
    from recompyler.ir import typed_cache

    monkeypatch.setattr(typed_cache, "_build_id", lambda: "compiler")
    key = typed_cache._LLVMObjects(None).key
    assert len({
        key("module", "cpu", "-fma", 3),
        key("module", "cpu", "-fma", 2),
        key("module", "cpu", "+fma", 3),
        key("module", "other", "-fma", 3),
        key("changed", "cpu", "-fma", 3),
    }) == 5


def test_portable_profile_preserves_nonlocal_owners_and_aliases():
    from recompyler.ir.typed_cache import _rebase_table

    local = ["qualified", "source", "worker", "function"]
    table = {"rpo": [
        ["constant", ["function-code", local, "digest"], [2, 1]],
        ["name", ["function-code", local, "digest"], 3],
        ["qualified", "external", "source", "function"],
        ["module-dict", "source"],
        ["value", "source"],
    ]}
    relative = _rebase_table(table, "source", None)
    restored = _rebase_table(relative, None, "destination")
    assert restored["rpo"][0][1][1][1] == restored["rpo"][1][1][1][1] == "destination"
    assert restored["rpo"][2:] == [
        table["rpo"][2], ["module-dict", "destination"], table["rpo"][4],
    ]
    assert _rebase_table(relative, None, "source") == table


def test_training_profile_cycles_and_distinct_bindings():
    from types import FunctionType
    from recompyler.ir.typed_cache import _TrainingProfiles

    def describe(*, distinct=False, extra=1):
        scope = {}
        exec("""
def left(x): return right(x) + alias(x)
def right(x): return left(x)
def unrelated(x): return x + 3
""", scope)
        left, right = scope["left"], scope["right"]
        scope["alias"] = FunctionType(right.__code__, scope) if distinct else right
        feedback = {id(left.__code__): {}, id(right.__code__): {},
                    id(scope["unrelated"].__code__): {0: str(extra)}}
        return _TrainingProfiles(feedback).describe(left, left.__code__)

    assert describe() == describe(extra=2)
    assert describe() != describe(distinct=True)


def test_missing_optional_type_guards_have_distinct_bindings(monkeypatch):
    from recompyler.ir._typed_cache_bindings import Bindings
    from recompyler.ir.typed_loader import _RuntimeObjects

    monkeypatch.delitem(sys.modules, "array", raising=False)
    monkeypatch.delitem(sys.modules, "itertools", raising=False)
    runtime = _RuntimeObjects({}, None)
    fn = test_missing_optional_type_guards_have_distinct_bindings
    bindings = Bindings(fn, fn.__code__, (0, 0), runtime)
    addresses, keepalive = bindings.resolve_objects({
        "a": [["runtime", "array.array"]],
        "b": [["runtime", "itertools.count"]],
    }, {})
    assert len(keepalive) == 2
    assert addresses["a"] != addresses["b"]
    assert "array" not in sys.modules and "itertools" not in sys.modules


@pytest.mark.skipif(not typed._on_fork(), reason="typed disk cache uses fork native frames")
def test_native_cache_across_processes(tmp_path):
    script = tmp_path / "workload.py"
    script.write_text(textwrap.dedent("""
        import sys
        from recompyler.ir import typed

        def loop(values):
            total = 0
            for i in range(len(values)):
                total += values[i]
            return total

        def literal():
            return ('an exact constant', b'with a private address')

        def attribute(obj):
            return obj.worker_g_private_attribute

        def sub(x):
            return x + 2

        def inline(x):
            return sub(x)

        def sliced(x):
            return x[1:3]

        class Attribute:
            def __getattribute__(self, name):
                assert name is attribute.__code__.co_names[0]
                return 42

        def gen():
            for i in range(3):
                yield i

        def outer():
            return (i for i in range(3))

        def float_ratio(x):
            return x.as_integer_ratio()

        class Values:
            def __init__(self):
                self.indices = []

            def __len__(self):
                return 3

            def __getitem__(self, index):
                self.indices.append(index)
                return index + 10

        warm = sys.argv[1] == 'load'
        if not warm:
            for _ in range(30):
                assert loop([1, 2, 3]) == 6
                assert inline(10) == 12
                assert sliced('abcd') == 'bc'
        else:
            def fail(*args, **kwargs):
                raise AssertionError('warm cache invoked the compiler')
            typed._emit_with_feedback = fail
            typed.Plan = fail
        for function in (loop, literal, gen, outer, float_ratio, attribute, inline, sliced):
            entries = typed.compile_typed(function, cache=sys.argv[2], cache_only=warm,
                                          generators=function in (gen, outer))
            if function is loop:
                assert {entry[0] for entry in entries} == {1, 4}
            assert typed._HANDLES[function].active
        assert loop([1, 2, 3]) == 6
        assert literal() is literal.__code__.co_consts[1]
        assert list(gen()) == [0, 1, 2]
        assert list(outer()) == [0, 1, 2]
        assert float_ratio(0.75) == (3, 4)
        assert attribute(Attribute()) == 42
        assert inline(10) == 12
        assert sliced('abcd') == 'bc'
        try:
            float_ratio(float('inf'))
        except OverflowError:
            pass
        else:
            raise AssertionError('native float guard swallowed OverflowError')

        values = Values()
        assert loop(values) == 33
        assert values.indices == [0, 1, 2]
        events = []
        def trace(frame, event, arg):
            if frame.f_code is loop.__code__:
                events.append((event, arg))
                return trace
        sys.settrace(trace)
        try:
            assert loop([1, 2, 3]) == 6
        finally:
            sys.settrace(None)
        assert events[0][0] == 'call' and events[-1] == ('return', 6)
        assert sum(event == 'line' for event, _ in events) >= 3
        assert loop([1, 2, 3]) == 6

        if warm:
            # Copying the function with the same code and a different globals
            # dict must use the new frame's scope, including rebinding range.
            import marshal
            import types
            twin_code = marshal.loads(marshal.dumps(loop.__code__))
            assert twin_code is not loop.__code__
            twin = types.FunctionType(twin_code, dict(globals(), range=lambda n: [1]))
            typed.compile_typed(twin, cache=sys.argv[2], cache_only=True)
            assert twin([1, 2, 3]) == 2

            def expect_miss(function):
                try:
                    typed.compile_typed(function, cache=sys.argv[2], cache_only=True)
                except typed.UnsupportedBytecode:
                    assert function not in typed._HANDLES
                else:
                    raise AssertionError('unsafe cache record installed')

            typed._HANDLES.pop(inline).close()
            def replacement(x):
                return x + 5
            sub.__code__ = replacement.__code__
            expect_miss(inline)
            assert inline(10) == 15

            # Files with incomplete/corrupted native objects fall back safely.
            from pathlib import Path
            for path in Path(sys.argv[2]).glob('*.native'):
                path.write_bytes(path.read_bytes()[:-1])
            typed._HANDLES.pop(literal).close()
            expect_miss(literal)
            assert literal() is literal.__code__.co_consts[1]
    """), encoding="utf-8")
    env = dict(os.environ, PYTHONPATH=str(Path(typed.__file__).resolve().parents[2]))
    for mode in ("compile", "load"):
        if mode == "load":
            # Another application moved all definitions, including the
            # inlined helper. Every cache-only request must still succeed.
            moved = tmp_path / "other_app.py"
            moved.write_text("# moved\n\n" + script.read_text(encoding="utf-8"), encoding="utf-8")
            script = moved
        process = subprocess.run(
            [sys.executable, "-X", "faulthandler", str(script), mode, str(tmp_path / "cache")],
            env=env, capture_output=True, text=True,
        )
        assert process.returncode == 0, process.stdout + process.stderr


@pytest.mark.skipif(not typed._on_fork(), reason="typed disk cache uses fork native frames")
def test_cache_does_not_publish_a_body_for_replaced_code(tmp_path, monkeypatch):
    def target():
        return "old"

    def replacement():
        return "new"

    original = target.__code__
    plan = typed.Plan

    def replace_during_planning(function):
        function.__code__ = replacement.__code__
        try:
            return plan(function)
        finally:
            function.__code__ = original

    monkeypatch.setattr(typed, "Plan", replace_during_planning)
    with pytest.raises(typed.UnsupportedBytecode):
        typed.compile_typed(target, install=False, cache=tmp_path)
    assert list(tmp_path.iterdir()) == []
    assert target() == "old"


@pytest.mark.skipif(not typed._on_fork(), reason="typed disk cache uses fork native frames")
def test_cache_key_does_not_read_arbitrary_buffers(tmp_path):
    buffer_calls = []

    class Buffer:
        def __buffer__(self, flags):
            buffer_calls.append(flags)
            return memoryview(b"ordinary constant")

    def target():
        return "ordinary constant"

    marker = Buffer()
    constants = tuple(marker if value == "ordinary constant" else value
                      for value in target.__code__.co_consts)
    target.__code__ = target.__code__.replace(co_consts=constants)
    with pytest.raises(typed.UnsupportedBytecode):
        typed.compile_typed(target, cache=tmp_path, cache_only=True)
    assert not buffer_calls
    assert target() is marker


def _snapshot_constant():
    return b'constant owned by an inlined code object'


@pytest.mark.skipif(not typed._on_fork(), reason="typed disk cache uses fork native frames")
def test_cache_resolves_inlined_constants_from_one_code_snapshot(tmp_path, monkeypatch):
    import marshal
    from recompyler.ir import typed_cache

    original = _snapshot_constant.__code__
    replacement = marshal.loads(marshal.dumps(original))
    index = original.co_consts.index(b'constant owned by an inlined code object')
    assert replacement.co_consts[index] is not original.co_consts[index]
    monkeypatch.setattr(typed, "_DEOPT_TRACE", None)
    monkeypatch.setattr(typed, "_SYNC_TRACE", None)
    cache = typed._cache_for(tmp_path, _snapshot_constant, original, False)
    qualified = ("qualified", _snapshot_constant.__module__, _snapshot_constant.__qualname__, "function")
    code = ("function-code", qualified, typed_cache._code_digest(original))
    assert cache._resolve(code)[0] is original

    monkeypatch.setattr(_snapshot_constant, "__code__", replacement)
    assert cache._resolve(("constant", code, (index,)))[0] is original.co_consts[index]

@pytest.mark.skipif(not typed._on_fork(), reason="typed disk cache uses fork native frames")
def test_lazy_module_cache_across_processes(tmp_path):
    from hashlib import sha256
    import marshal

    script = tmp_path / "lazy_workload.py"
    script.write_text(textwrap.dedent("""
        import sys

        def called():
            return b'a source-owned constant for worker H'

        def unused():
            return 'never entered'

        def stale():
            return 'original'

        def generator():
            yield 6
            yield 7

        def outer():
            return (x for x in range(2))

        def ratio(x):
            return x.as_integer_ratio()

        module = sys.modules[__name__]
        directory = sys.argv[2]
        if sys.argv[1] == 'prepare':
            from recompyler.ir.typed import compile_typed
            from recompyler.ir.typed_cache import publish_module
            for function in (called, unused, stale, generator, outer, ratio):
                compile_typed(function, install=False, cache=directory,
                              generators=function in (generator, outer))
            assert publish_module(module, directory, generators=True) >= 5
        else:
            from recompyler.ir.typed_loader import install_module
            assert 'recompyler.ir.typed' not in sys.modules
            assert 'llvmlite' not in sys.modules
            with install_module(module, directory) as session:
                if sys.argv[1] == 'stale_build':
                    assert session.stats['registered'] == 0
                else:
                    assert session.stats['registered'] >= 6
                assert session.stats['loaded'] == 0
                if sys.argv[1] in ('damaged', 'stale_build'):
                    assert called() is called.__code__.co_consts[0]
                    assert called() is called.__code__.co_consts[0]
                    assert session.stats['loaded'] == 0
                    assert session.stats['rejected'] == (sys.argv[1] == 'damaged')
                elif sys.argv[1] == 'replace':
                    from pathlib import Path
                    pack, = Path(directory).glob('*.typed-module')
                    replacement = pack.with_suffix('.incoming')
                    replacement.write_bytes(pack.read_bytes())
                    replacement.replace(pack)
                    assert called() is called.__code__.co_consts[0]
                    assert session.stats['loaded'] == 1
                elif sys.argv[1] == 'deep':
                    def control():
                        return b'a source-owned constant for worker H'

                    def nested(depth, function):
                        if depth:
                            return nested(depth - 1, function)
                        return function()

                    sys.setrecursionlimit(90)
                    for depth in range(90):
                        try:
                            nested(depth, control)
                        except RecursionError:
                            break
                    assert nested(depth - 1, called) == control()
                    assert called() == control()
                    assert session.stats['loaded'] == 1
                elif sys.argv[1] == 'builtins':
                    import builtins
                    previous = builtins.len
                    effects = []

                    def observe_length(value):
                        effects.append(value)
                        return previous(value)

                    builtins.len = observe_length
                    try:
                        assert called() == b'a source-owned constant for worker H'
                    finally:
                        builtins.len = previous
                    assert effects == []
                    assert session.stats['loaded'] == 0
                    assert called() is called.__code__.co_consts[0]
                    assert session.stats['loaded'] == 1
                elif sys.argv[1] == 'signal':
                    import signal
                    from recompyler.ir import typed_loader
                    link = typed_loader._ModuleImage.link

                    def interrupt(signum, frame):
                        raise TimeoutError('application signal')

                    def interrupt_during_load(image, entry, function, code):
                        signal.raise_signal(signal.SIGINT)
                        return link(image, entry, function, code)

                    signal.signal(signal.SIGINT, interrupt)
                    typed_loader._ModuleImage.link = interrupt_during_load
                    try:
                        called()
                    except TimeoutError as error:
                        assert str(error) == 'application signal'
                    else:
                        raise AssertionError('the loader swallowed the application signal')
                elif sys.argv[1] == 'audit':
                    events = []
                    sys.addaudithook(lambda event, _: events.append(event))
                    assert called() == b'a source-owned constant for worker H'
                    assert events == []
                    assert session.stats['loaded'] == 0
                else:
                    events = []
                    def trace(frame, event, arg):
                        if frame.f_code is called.__code__:
                            events.append(event)
                            return trace
                    sys.settrace(trace)
                    try:
                        assert called() is called.__code__.co_consts[0]
                    finally:
                        sys.settrace(None)
                    assert events == ['call', 'line', 'return']
                    assert session.stats['loaded'] == 0

                    assert called() is called.__code__.co_consts[0]
                    assert called() is called.__code__.co_consts[0]
                    assert session.stats['loaded'] == 1
                    assert session.stats['functions_loaded'] == 1

                    # Keep the indexed name and source line while changing code.
                    # A fresh registration must still reject it before native work.
                    session.close()
                    stale.__code__ = stale.__code__.replace(co_consts=('changed',))
                    with install_module(module, directory) as second:
                        assert stale() == 'changed'
                        assert stale() == 'changed'
                        assert second.stats['loaded'] == 0
                        assert second.stats['rejected'] == 1
                        assert list(generator()) == [6, 7]
                        assert list(outer()) == [0, 1]
                        assert ratio(0.75) == (3, 4)
                        try:
                            ratio(float('inf'))
                        except OverflowError:
                            pass
                        else:
                            raise AssertionError('cached leaf swallowed OverflowError')
                        assert second.stats['loaded'] > 0
            assert 'recompyler.ir.typed' not in sys.modules
            assert 'llvmlite' not in sys.modules
    """), encoding="utf-8")
    env = dict(os.environ, PYTHONPATH=str(Path(typed.__file__).resolve().parents[2]))
    directory = tmp_path / "cache"
    for mode in ("prepare", "warm", "replace", "deep", "builtins", "signal", "audit", "damaged", "stale_build"):
        if mode == "damaged":
            pack, = directory.glob("*.typed-module")
            data = pack.read_bytes()
            end = 36 + int.from_bytes(data[:4], "little")
            signature, name, size, index = marshal.loads(data[36:end], allow_code=False)
            _, groups = next(record for (qualname, _), record in index.items() if qualname == "called")
            offset, _, _ = groups[0][2][0][2]
            start = end + offset
            pack.write_bytes(data[:start] + bytes([data[start] ^ 1]) + data[start + 1:])
        elif mode == "stale_build":
            signature = (signature[0], b"wrong fork build", *signature[2:])
            header = marshal.dumps((signature, name, size, index))
            pack.write_bytes(len(header).to_bytes(4, "little") + sha256(header).digest()
                             + header + data[end:])
        process = subprocess.run(
            [sys.executable, "-X", "faulthandler", str(script), mode, str(directory)],
            env=env, capture_output=True, text=True,
        )
        assert process.returncode == 0, process.stdout + process.stderr


@pytest.mark.skipif(not typed._on_fork() or sys.platform != "win32",
                    reason="requires the Windows typed cache adapter")
def test_module_payload_checksum():
    from hashlib import sha256
    from recompyler import _source_frames_native as frames
    from recompyler.ir import _fork_entry_native as native

    assert frames.FRAME_CACHE_ABI == native.FRAME_CACHE_ABI
    cache_payload_digest = native.cache_payload_digest

    data = b"123456789"
    checksum = cache_payload_digest(data)
    assert checksum in (bytes.fromhex("839206e3"), sha256(data).digest())
    assert cache_payload_digest(b"123456788") != checksum


@pytest.mark.skipif(not typed._on_fork(), reason="typed disk cache uses fork native frames")
def test_training_run_publishes_only_hot_entries_and_guards_types(tmp_path):
    from hashlib import sha256
    import json
    import marshal
    import shutil

    module = tmp_path / "trained_target.py"
    module.write_text(textwrap.dedent("""\
        def hot(a, b):
            c = a + b
            c = c + b
            c = c + b
            return c

        def never(a, b):
            return a + b

        def untyped():
            return 'no adaptive input'

        def add_items(values):
            return values[0] + values[1]

        x, y = 0.5, 0.75

        def add_globals():
            return x + y

        def wrapper(a, b):
            return hot(a, b)

        def contains(item, choices):
            return item in choices

        def loop(n):
            total = 0
            for i in range(n):
                total += i
            return total

        def outer(x):
            def unused_gen():
                yield 6
            # Enough work per resume that training keeps the generator native.
            return (x + n + (n * n - n * n) * (n + 1) * (n + 2) for n in range(2))

        def cold_branch(a, n):
            total = a
            if n:
                for i in range(n):
                    total += i
            return total + a
    """), encoding="utf-8")
    script = tmp_path / "training_driver.py"
    script.write_text(textwrap.dedent("""\
        import os
        from decimal import Decimal
        import trained_target as target

        inputs = os.environ['TRAINING_INPUTS']
        if inputs == 'unused':
            pass
        elif inputs in ('single', 'replace'):
            if inputs == 'replace':
                from pathlib import Path
                pack, = Path('trained').glob('*.typed-module')
                replacement = pack.with_suffix('.incoming')
                replacement.write_bytes(pack.read_bytes())
                replacement.replace(pack)
            assert target.hot(0.5, 0.75) == 2.75
        elif inputs == '1':
            for _ in range(100):
                assert target.hot(0.5, 0.75) == 2.75
                assert target.untyped() == 'no adaptive input'
                assert target.contains(1, {1, 2})
                assert target.add_items([0.5, 0.75]) == 1.25
                assert target.add_globals() == 1.25
                assert target.wrapper(0.5, 0.75) == 2.75
                assert target.cold_branch(1, 0) == 2
                assert list(target.outer(0.75)) == [0.75, 1.75]
            assert target.loop(200) == 19900
        else:
            assert target.hot(0.5, 0.75) == 2.75
            assert target.hot(Decimal('0.5'), Decimal('0.75')) == Decimal('2.75')
            assert type(target.hot(Decimal('0.5'), Decimal('0.75'))) is Decimal
            assert target.hot('x', 'y') == 'xyyy'
            assert target.add_items([0.5, 0.75]) == 1.25
            assert target.add_globals() == 1.25
            target.x, target.y = 1, 2
            for result in (target.add_items([1, 2]), target.add_globals(), target.wrapper(0, 1)):
                assert type(result) is int and result == 3, repr(result)
            assert target.add_items([1, 0.75]) == 1.75
            assert target.add_items((1, 2)) == 3
            assert target.loop(90) == 4005
            assert list(target.outer(1.5)) == [1.5, 2.5]
            assert target.never(3, 4) == 7
            assert target.cold_branch(1, 10) == 47
            try:
                target.hot(1.0, 'bad')
            except TypeError as error:
                assert str(error) == "unsupported operand type(s) for +: 'float' and 'str'"
            else:
                raise AssertionError('the cached arithmetic accepted incompatible inputs')
        if os.environ['NATIVE_WARM'] == '1':
            import sys
            assert '_recompyler_fork' in sys.modules
            assert 'recompyler' not in sys.modules
            assert 'recompyler.ir' not in sys.modules
            assert 'recompyler._source_frames_native' not in sys.modules
            assert 'recompyler.ir.typed_loader' not in sys.modules
            assert 'recompyler.ir._typed_cache_bindings' not in sys.modules
            assert 'llvmlite' not in sys.modules
        os.chdir('after')
        print('exact')
    """), encoding="utf-8")
    (tmp_path / 'after').mkdir()
    source = Path(typed.__file__).resolve().parents[2]
    launcher = source.parent / "tools" / "launch_typed_cache.py"
    checkout = tmp_path / "src"
    shutil.copytree(source, checkout, ignore=shutil.ignore_patterns("__pycache__"))
    directory = tmp_path / "trained"
    env = dict(os.environ, PYTHONPATH=str(checkout), PYTHON_JIT="0")

    def run(mode, training_inputs, *, missing=False, pythonpath=None):
        targets = module.stem + (',worker_j_missing_target' if missing else '')
        result = subprocess.run(
            [sys.executable, str(launcher), mode, str(script), targets, directory.name],
            cwd=tmp_path,
            env=dict(env, PYTHONPATH=pythonpath or str(checkout), TRAINING_INPUTS=training_inputs,
                     NATIVE_WARM="1" if mode == "warm" else "0"),
            capture_output=True, text=True, timeout=90,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stdout == ("" if mode == "prepare" else "exact\n")
        return json.loads(next(line[8:] for line in result.stderr.splitlines()
                               if line.startswith("ACCOUNT ")))

    assert run("prepare", "0")["published"] > 0
    assert run("warm", "0")["registered"] == 0

    trained = run("train", "1")
    assert trained["published"] >= 2
    pack, = directory.glob("*.typed-module")
    data = pack.read_bytes()
    end = 36 + int.from_bytes(data[:4], "little")
    signature, module_name, payload_size, index = marshal.loads(data[36:end], allow_code=False)
    records = {qualname: groups for (qualname, _), (_, groups) in index.items()}
    assert {"hot", "add_globals"} <= records.keys()
    assert "never" not in records
    assert "untyped" not in records
    assert "contains" not in records
    assert {entry[0] for group in records["loop"] for entry in group[2]} == {4}
    nested, = (group for group in records["outer"] if group[0])
    assert {entry[0] for entry in nested[2]} == {1, 2}
    if "cold_branch" in records:
        assert {entry[0] for group in records["cold_branch"] for entry in group[2]} == {1}

    warm = run("warm", "0", missing=True)
    assert warm["functions_loaded"] >= 2
    assert warm["rejected"] == 0

    unused = run("warm", "unused")
    assert unused["registered"] == warm["registered"]
    assert unused["loaded"] == unused["rejected"] == 0
    assert run("warm", "replace")["loaded"] == 1

    shadow = tmp_path / "shadow/recompyler"
    shadow.mkdir(parents=True)
    (shadow / "__init__.py").write_text("", encoding="utf-8")
    search = os.pathsep.join((str(shadow.parent), str(checkout)))
    assert run("warm", "single", pythonpath=search)["registered"] == 0

    original_source = module.read_text(encoding="utf-8")
    module.write_text(original_source.replace("c = a + b", "c = b + a", 1), encoding="utf-8")
    stale_code = run("warm", "single")
    assert stale_code["registered"] == warm["registered"]
    assert stale_code["loaded"] == 0 and stale_code["rejected"] == 1
    module.write_text(original_source, encoding="utf-8")

    offset, _, _ = records["hot"][0][2][0][2]
    start = end + offset
    pack.write_bytes(data[:start] + bytes([data[start] ^ 1]) + data[start + 1:])
    damaged = run("warm", "single")
    assert damaged["registered"] == warm["registered"]
    assert damaged["loaded"] == 0 and damaged["rejected"] == 1

    pack.write_bytes(data[:4] + bytes([data[4] ^ 1]) + data[5:])
    assert run("warm", "single")["registered"] == 0
    # Format, loaded DLL build, compiler digest, adapter build and file stamps.
    for field in (0, 1, 3, 4, 5):
        stale = (*signature[:field], b"wrong fingerprint", *signature[field + 1:])
        header = marshal.dumps((stale, module_name, payload_size, index))
        pack.write_bytes(len(header).to_bytes(4, "little") + sha256(header).digest() + header + data[end:])
        assert run("warm", "single")["registered"] == 0

    # An edit after building and training must invalidate an existing pack,
    # including a same-size edit for which the last-write time was restored.
    pack.write_bytes(data)
    compiler = checkout / "recompyler" / "ir" / "typed.py"
    original = compiler.read_bytes()
    stamp = compiler.stat()
    changed = original.replace(b"CPython", b"CPYTHON", 1)
    assert changed != original
    compiler.write_bytes(changed)
    os.utime(compiler, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert run("warm", "single")["registered"] == 0
    assert run("train", "1")["published"] == 0
    assert pack.read_bytes() == data
    compiler.write_bytes(original)

    assert run("train", "1")["published"] == trained["published"]
    assert run("warm", "single")["loaded"] == 1
    provider, = (checkout / "recompyler").glob("_source_frames_native*.pyd")
    provider_data = provider.read_bytes()
    provider.write_bytes(provider_data + b"changed provider")
    assert run("warm", "single")["registered"] == 0
    provider.write_bytes(provider_data)

    # Reuse the destination with a workload that has no repeated entries.
    script.write_text("import trained_target\nprint('exact')\n", encoding="utf-8")
    assert run("train", "1")["published"] == 0
    assert run("warm", "0")["registered"] == 0


@pytest.mark.skipif(not typed._on_fork(), reason="typed lowering uses fork native frames")
def test_float_training_does_not_convert_integer_container_elements():
    def add_items(values):
        return values[0] + values[1]

    for _ in range(100):
        assert add_items([0.5, 0.75]) == 1.25
    typed.compile_typed(add_items)
    result = add_items([1, 2])
    assert type(result) is int and result == 3
    result = add_items((1, 2))
    assert type(result) is int and result == 3
    assert add_items([1, 0.75]) == 1.75


def test_compiler_digest_ignores_line_endings(tmp_path):
    from recompyler.ir import _fork_entry_build as build

    source = Path(build.__file__).resolve().parent
    lf, crlf = tmp_path / 'lf' / 'ir', tmp_path / 'crlf' / 'ir'
    lf.mkdir(parents=True)
    crlf.mkdir(parents=True)
    for name in build._COMPILER_FILES:
        text = (source / name).read_bytes().replace(b'\r\n', b'\n')
        (lf / name).write_bytes(text)
        (crlf / name).write_bytes(text.replace(b'\n', b'\r\n'))
    provider = tmp_path / 'provider.pyd'
    provider.write_bytes(b'provider\r\nbytes')
    assert build.compiler_digest(lf, provider) == build.compiler_digest(crlf, provider)
    for module in ('_stencil_compile.py', '_element_graph.py'):
        planner = crlf.parent / module
        original = planner.read_bytes()
        planner.write_bytes(original + b'\r\n# edit\r\n')
        assert build.compiler_digest(lf, provider) != build.compiler_digest(crlf, provider)
        planner.write_bytes(original)
    (crlf / 'typed.py').write_bytes((crlf / 'typed.py').read_bytes() + b'\r\n# edit\r\n')
    assert build.compiler_digest(lf, provider) != build.compiler_digest(crlf, provider)


@pytest.mark.skipif(sys.platform != "win32" or '_recompyler_fork' not in sys.builtin_module_names,
                    reason="needs a console with the built-in warm adapter")
def test_adapter_prefers_checkout_build_unless_builtin_matches(tmp_path):
    import _imp

    source = Path(typed.__file__).resolve().parents[2]
    name = '_recompyler_fork' + _imp.extension_suffixes()[0]
    root = tmp_path / 'src'
    (root / 'recompyler').mkdir(parents=True)
    for filename in ('_recompyler_adapter.py', name):
        (root / filename).write_bytes((source / filename).read_bytes())
    probe = textwrap.dedent("""
        import sys, _imp
        if sys.argv[1] == 'stamp':
            class Spec:
                name, origin = '_recompyler_fork', 'built-in'
            builtin = _imp.create_builtin(Spec())  # before the adapter loads the file
            import _recompyler_adapter as a
            print(a._builtin_stamp(builtin, a._root()))
        else:
            import runpy
            launcher = runpy.run_path(sys.argv[2], run_name='launcher')
            chosen = launcher['warm_adapter']()  # the warm path's inlined choice
            import _recompyler_adapter as a
            assert sys.modules['_recompyler_fork'] is a.adapter is chosen
            print(getattr(a.adapter, '__file__', 'built-in'))
    """)
    launcher = source.parent / 'tools' / 'launch_typed_cache.py'
    env = dict(os.environ, PYTHONPATH=str(root), PYTHON_JIT='0')

    def run(mode):
        result = subprocess.run([sys.executable, '-c', probe, mode, str(launcher)], env=env, cwd=tmp_path,
                                capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout.strip()

    stamp = root / (name + '.stamp')
    assert run('which') == str(root / name)  # no stamp: the checkout's build
    stamp.write_text('0' * 64 + ' stale\n', encoding='ascii')
    assert run('which') == str(root / name)  # built from other sources
    stamp.write_text(run('stamp') + '\n', encoding='ascii')
    assert run('which') == 'built-in'  # same sources: no DLL load


def test_training_leaves_short_generator_steps_interpreted():
    from recompyler.ir.typed_cache import _GENERATOR_MIN_STEP, _generator_step

    def best(table, hm, bm):
        return max(table[h | b] for h in hm for b in bm)

    def heavy(xs):
        for x in xs:
            y = x * 2 + 1
            z = y * y - x
            w = (z ^ y) & 255
            yield w + z + y + x

    genexpr = next(c for c in best.__code__.co_consts if hasattr(c, 'co_code'))
    assert _generator_step(genexpr) < _GENERATOR_MIN_STEP
    assert _generator_step(heavy.__code__) >= _GENERATOR_MIN_STEP
    assert _generator_step(best.__code__) is None


def test_warm_signature_tracks_every_compiler_input(tmp_path):
    """A new header must neither disable the cache nor escape validation."""
    import ctypes
    if sys.platform != "win32" or not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"):
        pytest.skip("requires the Windows native frame fork")
    from recompyler.ir import _fork_entry_build as build, _fork_entry_native as native
    from recompyler import _source_frames_native as frames
    package = tmp_path / "recompyler"
    ir = package / "ir"
    ir.mkdir(parents=True)
    files = [package / Path(frames.__file__).name, *(ir / name for name in build._COMPILER_FILES)]
    for path in files:
        path.write_bytes(b"test")
    signature = native.cache_signature(str(tmp_path))
    assert signature is not None
    for path in files:
        path.unlink()
        assert native.cache_signature(str(tmp_path)) is None, path.name
        path.write_bytes(b"replacement")
        current = native.cache_signature(str(tmp_path))
        assert current is not None and current != signature, path.name
        signature = current
