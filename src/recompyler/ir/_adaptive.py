"""Type evidence shared by the worker, publisher and trained emitter.

Keep this module usable in a worker that has not imported LLVM.
"""
from .._instruction_stream import (
    GENERIC_ENTRY_MIN_OPS, _GENERATOR_MIN_STEP, _generator_step,
    ADAPTIVE_ATTR_OPS, generator_entry_eligible, has_adaptive_evidence, has_training_entry,
    instructions, opcode, uses_adaptive_type,
)


def snapshot_feedback(code, adaptive, synth):
    """Apply first-tier observations only where CPython left the operation generic."""
    # CPython 3.14 includes specialized names in opcode.opname. Derive
    # offsets from the original code, never from adaptive cache contents.
    result = {offset: opcode.opname[adaptive[offset]] for offset, _, _, _ in instructions(code)}
    for offset, kind in synth:
        if result.get(offset) in ("BINARY_OP", "COMPARE_OP", "FOR_ITER", "STORE_SUBSCR",
                                  "LOAD_ATTR", "STORE_ATTR"):
            result[offset] = kind
    return result


def has_type_evidence(opnames):
    # Includes LOAD_ATTR_METHOD_NO_DICT for the direct as_integer_ratio leaf.
    return any(map(uses_adaptive_type, opnames))
