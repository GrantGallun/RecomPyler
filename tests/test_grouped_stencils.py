"""Script entries retain exact code keys and ordinary layout checks in a group."""
import marshal
import os
from types import SimpleNamespace

import pytest

import _recompyler_run as runner
from recompyler import _run_training as training, _stencil_cache as cache


def program(n):
    return n + 1


def other(n):
    return n + 2


@pytest.fixture
def adapter():
    events = []

    def record(data, key, writing):
        events.append(writing)
        if writing:
            return key + data
        if data.startswith(key):
            return data[len(key):]

    return SimpleNamespace(COMPILER_DIGEST="test", FRAME_CACHE_ABI=1, events=events,
                           executable_digest=lambda code: marshal.dumps(code),
                           stencil_recipe=record, install_stencil=lambda fn, *spec: spec)


def new(adapter, path):
    return cache.StencilCache(adapter, str(path), "test")


def spec(value):
    extra = ((), (), 0, (), bytearray([1, 1, 0, 0, 0, 0, 0, 0]), (), (), ())
    return (((0, 0, 0),), 1, (), 0, value, extra)


def publish(adapter, path, entries, shared=True):
    store = new(adapter, path) if shared else None
    for fn, value in entries:
        training._publish_stencil(adapter, str(path), fn.__code__, spec(value), None,
                                  cache._publish_recipe, store)
        if store:
            handle = object()
            store.stage(fn, handle, (spec(value),))
            store.finish(handle, 1)
    if store:
        store.flush()


def load(adapter, path, store, fn):
    return runner._load_stencil(adapter, str(path), fn, store, cache._open_recipe, cache._restore_spec)


@pytest.mark.parametrize("copies", [False, True])
def test_group_reuses_one_open_and_keeps_distinct_entries(tmp_path, adapter, monkeypatch, copies):
    if copies:
        def unsupported(*args):
            raise OSError
        monkeypatch.setattr(os, "link", unsupported)
    publish(adapter, tmp_path, [(program, 3), (other, 5)])
    assert adapter.events == [True]
    store = new(adapter, tmp_path)
    assert load(adapter, tmp_path, store, program)[4] == 3
    assert load(adapter, tmp_path, store, other)[4] == 5
    assert store.restore(program)[4] == 3 and store.restore(other)[4] == 5
    assert adapter.events == [True, False]


def test_identical_versions_share_only_serialized_data(tmp_path, adapter):
    publish(adapter, tmp_path, [(program, 3), (other, 3)])
    store = new(adapter, tmp_path)
    path = runner._recipe_path(str(tmp_path), program.__code__)
    group = store.store._group(cache._read_blob(path))
    records = [entry for row in group.values() for entry in row]
    assert len(records) == 4
    assert all(entry is records[0] for entry in records)
    first = load(adapter, tmp_path, store, program)
    first[5][4][0] = 19
    second = store.restore(program)
    assert second[5][4][0] == 0 and second[5][4] is not first[5][4]
    assert load(adapter, tmp_path, store, other)[5][4][0] == 0


@pytest.mark.parametrize("left,right", [(0.0, -0.0), (1, True), (1, 1.0), (3, 4)])
def test_local_and_shared_rows_can_differ(tmp_path, adapter, left, right):
    store = new(adapter, tmp_path)
    training._publish_stencil(adapter, str(tmp_path), program.__code__, spec(left), None,
                              cache._publish_recipe, store)
    handle = object()
    store.stage(program, handle, (spec(right),))
    store.finish(handle, 1)
    store.flush()
    reader = new(adapter, tmp_path)
    local = load(adapter, tmp_path, reader, program)[4]
    shared = reader.restore(program)[4]
    assert marshal.dumps(local, 2) == marshal.dumps(left, 2)
    assert marshal.dumps(shared, 2) == marshal.dumps(right, 2)


def test_original_script_group_is_still_readable(tmp_path, adapter):
    store = new(adapter, tmp_path)
    path = runner._recipe_path(str(tmp_path), program.__code__)
    key = runner._recipe_key(adapter, str(tmp_path), program.__code__)
    row = cache._pack(adapter, program, spec(9))
    group = {("script", key): (marshal.dumps(row),)}
    cache._publish_recipe(adapter, path, store.entropy, marshal.dumps(group, 2))
    assert load(adapter, tmp_path, store, program)[4] == 9


def test_group_keeps_version_order_and_shared_references(tmp_path, adapter):
    store = cache.ProtectedRecords(adapter, b"test")
    a, b = tmp_path / "a", tmp_path / "b"
    records = (b"h" * 128, b"o" * 256)
    store.stage(a, b"a", records)
    store.stage(b, b"b", (bytes(bytearray(records[1])), b"new"))
    assert store.flush() == 2
    left, right = store.read(a, b"a"), store.read(b, b"b")
    assert left == records and right == (records[1], b"new")
    assert left[1] is right[0]


def test_repeated_data_still_counts_towards_group_limit(tmp_path, adapter):
    store = cache.ProtectedRecords(adapter, b"test")
    for i in range(3):
        store.stage(tmp_path / str(i), bytes([i]), (bytes(180 * 1024),))
    assert store.flush() == 3 and adapter.events == [True, True]
    assert (tmp_path / "0").stat().st_size < 181 * 1024
    assert store.read(tmp_path / "2", b"\2") == (bytes(180 * 1024),)


def test_mutable_record_does_not_disable_other_entries(tmp_path, adapter):
    store = cache.ProtectedRecords(adapter, b"test")
    store.stage(tmp_path / "a", b"a", (bytearray(b"value"),))
    store.stage(tmp_path / "b", b"b", (b"value",))
    assert store.flush() == 2
    assert store.read(tmp_path / "a", b"a") == (b"value",)
    assert store.read(tmp_path / "b", b"b") == (b"value",)


def test_replacement_only_changes_its_own_path(tmp_path, adapter):
    publish(adapter, tmp_path, [(program, 3), (other, 5)])
    store = new(adapter, tmp_path)
    assert load(adapter, tmp_path, store, program)[4] == 3
    publish(adapter, tmp_path, [(other, 7)])
    assert load(adapter, tmp_path, store, other)[4] == 7
    assert load(adapter, tmp_path, store, program)[4] == 3


@pytest.mark.parametrize("damage", ["wrong-directory", "new-code", "broken"])
def test_wrong_script_key_or_damage_declines(tmp_path, adapter, damage):
    publish(adapter, tmp_path, [(program, 3)])
    store = new(adapter, tmp_path)
    assert load(adapter, tmp_path, store, program)[4] == 3
    path = runner._recipe_path(str(tmp_path), program.__code__)
    fn = program
    if damage == "new-code":
        code = other.__code__.replace(co_firstlineno=program.__code__.co_firstlineno,
                                      co_qualname=program.__qualname__)
        fn = type(program)(code, globals())
    elif damage == "wrong-directory":
        tmp_path = tmp_path / "different"
        dest = runner._recipe_path(str(tmp_path), program.__code__)
        os.makedirs(os.path.dirname(dest))
        os.replace(path, dest)
    else:
        with open(path, "wb") as stream:
            stream.write(b"short")
    assert load(adapter, tmp_path, store, fn) is None


def test_standalone_record_stays_readable(tmp_path, adapter):
    publish(adapter, tmp_path, [(program, 3)], shared=False)
    assert load(adapter, tmp_path, None, program)[4] == 3
    assert load(adapter, tmp_path, new(adapter, tmp_path), program)[4] == 3


def test_unwritable_script_directory_preserves_shared_publication(tmp_path, adapter):
    (tmp_path / "stencils").write_text("occupied")
    publish(adapter, tmp_path, [(program, 3), (other, 5)])
    assert adapter.events == [True]
    store = new(adapter, tmp_path)
    assert store.restore(program)[4] == 3
    assert store.restore(other)[4] == 5
    assert (tmp_path / "stencils").read_text() == "occupied"


def test_larger_script_records_keep_individual_publisher(tmp_path, adapter):
    store = new(adapter, tmp_path)
    assert not store.stage_script(str(tmp_path / "entry"), b"key", bytes(240 * 1024 + 1))
    assert not store.store.dirty


@pytest.mark.parametrize("failure", ["short", "exception"])
@pytest.mark.parametrize("copies", [False, True])
def test_partial_write_never_replaces_a_record(tmp_path, adapter, monkeypatch, failure, copies):
    original = open

    class Partial:
        def __init__(self, path, mode):
            self.file = original(path, mode)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.file.close()

        def write(self, data):
            self.file.write(data[:1])
            if failure == "exception":
                raise OSError
            return 1

    def partial(path, mode):
        if mode == "xb" and os.path.basename(os.path.dirname(path)) == "stencils":
            return Partial(path, mode)
        return original(path, mode)

    monkeypatch.setattr(cache, "open", partial, raising=False)
    if copies:
        def unsupported(*args):
            raise OSError
        monkeypatch.setattr(os, "link", unsupported)
        path = tmp_path / "record"
        target = tmp_path / "stencils" / "copy"
        target.parent.mkdir()
        target.write_bytes(b"previous")
        assert cache._publish_recipe(adapter, path, b"key", b"value", (target,)) == 1
        assert list(target.parent.iterdir()) == [target]
        assert target.read_bytes() == b"previous"
        assert path.is_file()
        return
    publish(adapter, tmp_path, [(program, 3)])
    assert not list((tmp_path / "stencils").iterdir())
    assert new(adapter, tmp_path).restore(program)[4] == 3


def test_group_capacity_includes_both_kinds(tmp_path, adapter):
    functions = [type(program)(program.__code__.replace(co_qualname=f"fn{i}", co_firstlineno=i + 1),
                               globals()) for i in range(9)]
    publish(adapter, tmp_path, list(zip(functions, range(9))))
    assert adapter.events == [True, True]
    store = new(adapter, tmp_path)
    for i, fn in enumerate(functions):
        assert load(adapter, tmp_path, store, fn)[4] == i
        assert store.restore(fn)[4] == i
    assert adapter.events.count(False) == 2
