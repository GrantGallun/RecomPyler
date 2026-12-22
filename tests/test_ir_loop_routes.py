"""Entry selection must precede every interpretation of a frame stack word."""
import dis
from types import ModuleType

import pytest

from recompyler.ir import typed


pytestmark = pytest.mark.skipif(not typed._on_fork(), reason="requires native frames")


def _pack(source, args, count):
    from recompyler import _run_cache_worker as worker
    from recompyler.ir import typed_loader

    module = ModuleType("mixed_iterators")
    exec(source, vars(module))
    for _ in range(80):
        module.fold(*args)
    code = module.fold.__code__
    jumps = [(4, i.offset) for i in dis.get_instructions(code) if i.opname == 'JUMP_BACKWARD']
    assert len(jumps) == count
    functions = {1: (code, [(code, jumps, code._co_code_adaptive)])}
    packs = []
    assert worker._compile_snapshot(module.__name__, functions, {}, sink=packs.append)
    pack, = packs
    _, index = typed_loader._read_index(pack, typed_loader._runtime()[2], module.__name__, True)
    _, (group,) = index[typed_loader._selector(code)]
    entries = group[2]
    assert [(event, pc) for event, pc, _ in entries] == jumps
    assert len({record for _, _, record in entries}) == 1
    return module, pack


@pytest.mark.parametrize("reverse", [False, True])
def test_mixed_optional_slot_and_empty_loops(reverse):
    from recompyler.ir import typed_loader

    xs, ys = list(range(6)), range(15, -3, -2)
    if reverse:
        xs, ys = ys, xs
    rows = range(2, 12, 2)
    module, pack = _pack("""
def fold(rows, xs, ys):
    total = 0
    for a in rows:
        total += a
        for x in xs:
            total += a * x + 3
        for y in ys:
            total -= a * y - 7
    return total
""", (rows, xs, ys), 3)
    cases = [(rows, xs[:0], ys[:0]), (rows, xs, ys[:0]), (rows, xs[:0], ys),
             (rows, xs, ys), (rows, [5, 4, 3], range(7)), (list(rows), xs, ys),
             (rows, xs[:0], [3, 2**90, 4]), (rows[:0], xs, ys)]
    expected = [module.fold(*args) for args in cases]
    with typed_loader._install_snapshot(module, pack) as session:
        for i, (args, answer) in enumerate(zip(cases, expected)):
            assert module.fold(*args) == answer
            assert session.stats['loaded'] == min(i + 1, 3)


def test_mixed_first_word_exit_preserves_effects_and_error():
    from recompyler.ir import typed_loader

    xs, ys = range(4, 13), [3, 7, 9, 2]
    module, pack = _pack("""
def fold(xs, ys):
    total = 0
    for x in xs:
        total += x
    for y in ys:
        total -= y * 5
    return total
""", (xs, ys), 2)
    seen = []
    def fail():
        for value in ys:
            seen.append(value)
            yield value
        raise LookupError("end of stream")

    with typed_loader._install_snapshot(module, pack):
        with pytest.raises(LookupError, match="end of stream"):
            module.fold(range(0), fail())
        assert seen == ys
        for left, right in [(xs, ys), (range(0), ys), (xs, range(13)), (ys, xs)]:
            assert module.fold(left, right) == sum(left) - 5 * sum(right)
