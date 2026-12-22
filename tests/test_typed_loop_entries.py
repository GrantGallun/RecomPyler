import dis

import pytest


@pytest.mark.parametrize("initial", [0, 0.0])
def test_append_after_numeric_store_survives_list_growth(initial):
    from recompyler.ir import typed

    if not typed._on_fork():
        pytest.skip("requires fork native entries")
    from _recompyler_adapter import adapter

    def grow(items, n, value, step):
        alias = items
        for _ in range(n):
            value += step
            items[0] = value
            alias.append(value)
        return items

    step = type(initial)(1)
    for _ in range(20):
        grow([initial], 100, initial, step)
    jumps = {(4, op.offset) for op in dis.get_instructions(grow) if op.opname == "JUMP_BACKWARD"}
    entries = typed.compile_typed(grow, _observed={id(grow.__code__): jumps})
    assert entries
    try:
        before = adapter.runtime_stats()
        items = [initial]
        assert grow(items, 512, initial, step) is items
        after = adapter.runtime_stats()
        assert items == [initial + 512, *(initial + i for i in range(1, 513))]
        assert all(type(x) is type(initial) for x in items)
        assert after['completions'] > before['completions']
        assert after['deopts'] == before['deopts']
        assert after['retired'] == before['retired']
    finally:
        typed._HANDLES.pop(grow).close()


def test_multiple_backedges_share_one_lowering_and_payload(tmp_path):
    import marshal
    from recompyler.ir import typed, typed_cache

    if not typed._on_fork():
        pytest.skip("requires fork native entries")

    def walk(n):
        total = 0
        for i in range(n):
            if i % 3 == 0:
                continue
            total += i
        return total

    for _ in range(20):
        assert walk(10) == 27
    jumps = {op.offset for op in dis.get_instructions(walk) if op.opname == "JUMP_BACKWARD"}
    assert len(jumps) == 2
    selected = {id(walk.__code__): {(4, pc) for pc in jumps}}
    entries = typed.compile_typed(walk, cache=tmp_path, _observed=selected)
    try:
        assert {pc for event, pc, _ in entries if event == 4} == jumps
        assert walk(100) == sum(i for i in range(100) if i % 3)
        assert len({id(lowered) for _, _, lowered in entries}) == 1
    finally:
        typed._HANDLES.pop(walk).close()

    # Make the test function discoverable by the module publisher.
    from types import ModuleType
    module = ModuleType(walk.__module__)
    module.walk = walk
    assert typed_cache.publish_module(module, tmp_path, entries=selected) == 1
    pack, = tmp_path.glob("*.typed-module")
    data = pack.read_bytes()
    end = 36 + int.from_bytes(data[:4], "little")
    _, _, size, index = marshal.loads(data[36:end], allow_code=False)
    (_, groups), = index.values()
    (_, _, records, _), = groups
    assert {pc for event, pc, _ in records if event == 4} == jumps
    assert records[0][2] == records[1][2]
    assert size == len(data) - end == records[0][2][1]


def test_forced_generic_exit_does_not_install_an_unreachable_backedge():
    from recompyler.ir import typed

    def count_lengths(chunks, repeats, index=-1):
        total = 0
        for _ in range(repeats):
            total += len(chunks[index])
        return total

    for _ in range(40):
        assert count_lengths(['a', 'ab'], 8) == 16

    entries = typed.compile_typed(count_lengths)
    if typed._on_fork():
        backedge = next(instruction.offset for instruction in dis.get_instructions(count_lengths)
                        if instruction.opname == 'JUMP_BACKWARD')
        assert all((event, offset) != (4, backedge) for event, offset, _ in entries)

    assert count_lengths(['a', 'ab'], 8) == 16
    with pytest.raises(IndexError, match='list index out of range'):
        count_lengths([], 1)

    indices = []

    class CustomSequence:
        def __getitem__(self, index):
            indices.append(index)
            return 'abc'

    assert count_lengths(CustomSequence(), 3) == 9
    assert indices == [-1, -1, -1]


@pytest.mark.parametrize('observer', ['settrace', 'local', 'global'])
def test_typed_entries_recover_after_observers_are_removed(observer, monkeypatch):
    import sys
    from recompyler.ir import typed

    if not typed._on_fork():
        pytest.skip('requires fork native entries')

    from recompyler.ir import _fork_entry_native, fork_entry

    def ordinary(mapping):
        return mapping.get(3)

    def generator(value):
        yield value
        yield value + 1

    def loop(n):
        total = 0
        for i in range(n):
            total += i
        return total

    def run():
        return ordinary({3: 4}), list(generator(5)), loop(8)

    expected = (4, [5, 6], 28)
    for _ in range(20):
        assert run() == expected

    install = _fork_entry_native.install

    def count_entries(function, code, entries, observed, provider, count, *options):
        if function is loop:
            # Let CPython execute the start and reach the registered backedge.
            entries = tuple(entry for entry in entries if entry[3] == 4)
        return install(function, code, entries, observed, provider, True, *options)

    monkeypatch.setattr(_fork_entry_native, 'install', count_entries)
    functions = (ordinary, generator, loop)
    codes = {function.__code__ for function in functions}

    def run_observed():
        events = []
        if observer == 'settrace':
            def trace(frame, event, arg):
                if frame.f_code in codes:
                    events.append((frame.f_code, event, frame.f_lineno, arg))
                    return trace

            previous = sys.gettrace()
            sys.settrace(trace)
            try:
                assert run() == expected
            finally:
                sys.settrace(previous)
        else:
            monitoring = sys.monitoring
            tool = next(i for i in range(6) if monitoring.get_tool(i) is None)
            returned = monitoring.events.PY_RETURN
            yielded = monitoring.events.PY_YIELD
            monitoring.use_tool_id(tool, 'typed entry recovery')
            try:
                monitoring.register_callback(
                    tool, returned, lambda *args: events.append(('return', *args)) if args[0] in codes else None)
                monitoring.register_callback(
                    tool, yielded, lambda *args: events.append(('yield', *args)) if args[0] in codes else None)
                if observer == 'local':
                    for code in codes:
                        monitoring.set_local_events(tool, code, returned | yielded)
                else:
                    monitoring.set_events(tool, returned | yielded)
                assert run() == expected
            finally:
                if observer == 'local':
                    for code in codes:
                        monitoring.set_local_events(tool, code, 0)
                else:
                    monitoring.set_events(tool, 0)
                monitoring.free_tool_id(tool)
        return events

    handles = []
    try:
        for function in functions:
            typed.compile_typed(function, generators=function is generator)
            handles.append(typed._HANDLES.pop(function))

        def counters():
            start, suspended, backedge = map(fork_entry.stats, handles)
            return start['return'], suspended['yield'], backedge['backedge'], backedge['return']

        assert run() == expected
        before = counters()
        assert before == (1, 2, 1, 1)

        observed = run_observed()
        assert counters() == before

        assert run() == expected
        assert counters() == (2, 4, 2, 2)
    finally:
        for handle in handles:
            handle.close()

    reference = run_observed()
    assert reference
    assert observed == reference


def test_typed_sync_yields_to_monitor_enabled_by_python_callback(monkeypatch):
    import sys
    from recompyler.ir import typed

    if not typed._on_fork():
        pytest.skip('requires fork native entries')

    def lookup(mapping):
        value = mapping.get(3)
        return value + 1

    monitoring = sys.monitoring
    tool = next(i for i in range(6) if monitoring.get_tool(i) is None)
    line = monitoring.events.LINE
    lines = []

    class ObservedMapping:
        def get(self, key):
            monitoring.set_local_events(tool, lookup.__code__, line)
            return 4

    def run():
        lines.clear()
        try:
            assert lookup(ObservedMapping()) == 5
        finally:
            monitoring.set_local_events(tool, lookup.__code__, 0)
        return lines[:]

    for _ in range(20):
        assert lookup({3: 4}) == 5
    monkeypatch.setattr(typed, '_SYNC_TRACE', None)
    monkeypatch.setattr(typed, '_SYNC_TRACE_ADDRESS', 0)
    syncs = typed.trace_syncs()

    monitoring.use_tool_id(tool, 'typed sync observer')
    try:
        monitoring.register_callback(tool, line, lambda code, lineno: lines.append(lineno))
        typed.compile_typed(lookup)
        try:
            observed = run()
        finally:
            typed._HANDLES.pop(lookup).close()

        call = next(i.offset for i in dis.get_instructions(lookup) if i.opname == 'CALL')
        assert syncs[call][0] == 1
        reference = run()
        assert reference
        assert observed == reference
    finally:
        monitoring.free_tool_id(tool)


def test_exit_resumes_at_extended_argument_prefix():
    # Resuming at FOR_ITER itself would drop EXTENDED_ARG; an exhausted
    # iterator would then jump into the loop body instead of past END_FOR.
    from types import SimpleNamespace
    from recompyler.ir import bytecode
    from recompyler.ir.typed import _Root

    padding = "\n".join("            part = low.partition('-')[0]" for _ in range(40))
    source = f"def scan(names):\n    for low in names:\n        if low:\n{padding}\n    return 0\n"
    namespace = {}
    exec(source, namespace)
    code = namespace["scan"].__code__
    ops = list(bytecode.get_instructions(code))
    loop = next(op for op in ops if op.opname == "FOR_ITER")
    assert loop.start_offset < loop.offset          # an EXTENDED_ARG precedes it
    root = SimpleNamespace(plan=SimpleNamespace(code=code))
    assert _Root.resume_pc(root, loop.offset) == loop.start_offset
    plain = next(op for op in ops if op.opname == "RETURN_VALUE")
    assert _Root.resume_pc(root, plain.offset) == plain.offset

