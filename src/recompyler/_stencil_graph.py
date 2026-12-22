"""Local value numbering for restartable Tier-0 slot programs."""

from ._stencil_compile import (
    ST_ARR_LOAD, ST_FABS, ST_FADD, ST_FIELD_LOAD, ST_FMUL, ST_FNEG, ST_FSUB,
    ST_I64_TO_F64, ST_IAND, ST_IOR, ST_IXOR, ST_MOV, _PURE_BINARY, _PURE_UNARY,
)


def reads(row):
    """Input byte offsets for single-destination rows, or None at a barrier.

    Read-only does not imply non-trapping. A load also checks its length.
    """
    op, a, b, _, _, _ = row
    if op in _PURE_UNARY or op == ST_FIELD_LOAD:
        return (a,)
    if op in _PURE_BINARY:
        return a, b
    if op == ST_ARR_LOAD:
        return a, a + 8, b
    return None


# Other pure operations may still exit on overflow, conversion, bounds, etc.
_NONTRAPPING = frozenset((ST_MOV, ST_IAND, ST_IOR, ST_IXOR, ST_I64_TO_F64,
                          ST_FADD, ST_FSUB, ST_FMUL, ST_FNEG, ST_FABS))


def reuse_expressions(body):
    """Forward available results within one straight-line, effect-free block.

    An input value number is its nonnegative byte offset. An expression node
    is identified by the complement of its first instruction index, with
    ordered dependency edges to the value numbers of its operands. Copies
    alias nodes, never slots. Keep a materialized result in every original
    destination, including temporaries that may be live at an exit.
    """
    _reuse(body, {row[5] for row in body if row[5] >= 0}, None)


def _reuse(body, targets, redundant):
    values = {}       # slot -> current node
    nodes = {}        # expression -> node
    available = {}    # node -> most recent materialization (may be overwritten)
    overwrites = False
    for pc, (op, a, b, dst, imm, target) in enumerate(body):
        if pc in targets:
            values.clear()
            nodes.clear()
            available.clear()
        if op == ST_MOV:
            node = values.get(a, a)
            if redundant is not None and values.get(dst, dst) == node:
                redundant.add(pc)
                continue
            if dst in values:
                overwrites = True
            values[dst] = node
            if node < 0:
                available[node] = dst, pc
            continue
        if op == ST_ARR_LOAD:
            # The implicit length slot participates in the bounds guard.
            key = op, values.get(a, a), values.get(a + 8, a + 8), values.get(b, b)
        elif op in _PURE_BINARY:
            key = op, values.get(a, a), values.get(b, b)
        elif op in _PURE_UNARY or op == ST_FIELD_LOAD:
            key = op, values.get(a, a), imm
        else:
            # Stores through aliases, polls, calls, joins, packed operands
            # and all unknown effects invalidate the whole block.
            values.clear()
            nodes.clear()
            available.clear()
            continue
        node = nodes.get(key)
        if node is None:
            node = nodes[key] = ~pc
        else:
            src, last = available[node]
            # A distant extra read can evict the loop accumulator from the
            # four-register bank. A self-copy still extends liveness. Only
            # costly loads justify that trade beyond one intervening op.
            if values[src] == node and (pc - last <= 2 or
                                        (src == dst and op in (ST_ARR_LOAD, ST_FIELD_LOAD))):
                # The original operation already succeeded on this path.
                # Keep instruction positions stable for all jump targets.
                if redundant is not None and values.get(dst) == node:
                    redundant.add(pc)
                    continue
                body[pc] = [ST_MOV, src, 0, dst, 0, target]
                op = ST_MOV
        if dst in values and op in _NONTRAPPING:
            overwrites = True
        values[dst] = node
        available[node] = dst, pc
    return overwrites


def _mark_dead_writes(body, targets, drop):
    # At each block exit every slot is observable. Walking backwards, only
    # a guaranteed overwrite before the next read makes a slot dead. Ignore
    # removed uses so entire chains of overwritten temporaries can disappear.
    dead = set()
    for pc in range(len(body) - 1, -1, -1):
        row = body[pc]
        if pc not in drop:
            if row[0] not in _NONTRAPPING:
                dead.clear()
            elif row[3] in dead:
                drop.add(pc)
            else:
                dead.add(row[3])
                dead.difference_update(reads(row))
        if pc in targets:
            dead.clear()


def optimize(body):
    """Reuse expressions and remove redundant writes in place before relocation."""
    targets = {row[5] for row in body if row[5] >= 0}
    drop = set()
    if _reuse(body, targets, drop):
        _mark_dead_writes(body, targets, drop)
    if not drop:
        return
    if not targets:
        body[:] = [row for pc, row in enumerate(body) if pc not in drop]
        return

    # A jump to a removed instruction lands on its first surviving successor.
    # The one-past-end label can also be a legal target before finalization.
    kept = []
    labels = {}
    for pc, row in enumerate(body):
        if pc in targets:
            labels[pc] = len(kept)
        if pc not in drop:
            kept.append(row)
    labels[len(body)] = len(kept)
    for row in kept:
        if row[5] >= 0:
            row[5] = labels[row[5]]
    body[:] = kept
