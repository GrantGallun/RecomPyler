import dis

import pytest


def test_forced_generic_exit_does_not_install_an_unreachable_backedge():
    from recompyler.ir import typed

    def count_lengths(chunks, repeats):
        total = 0
        for _ in range(repeats):
            total += len(chunks[-1])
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
