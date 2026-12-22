"""Local value numbering for restartable Tier-0 slot programs."""

from ._stencil_ops import (
    ST_ARR_LOAD, ST_ARR_STORE, ST_FIELD_STORE, ST_FABS, ST_FADD, ST_FIELD_LOAD, ST_FMUL, ST_FNEG, ST_FSUB,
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


def _has_store_consumer(body):
    """Cheap overestimate before loading the storage planner.

    Track copies and raw projections, ignoring overwrites and possible
    aliasing. A swap often stores to two different indices of the same
    array. Only repeated projections need the full versioned analysis.
    """
    cells = set()
    copies = {}
    for op, a, b, dst, imm, _ in body:
        if op == ST_ARR_STORE or op == ST_FIELD_STORE:
            key = (copies.get(a, a), copies.get(b, b), None) if op == ST_ARR_STORE else (copies.get(a, a), None, imm)
            if key in cells:
                return True
            cells.add(key)
        elif cells:
            if op == ST_ARR_LOAD:
                if (copies.get(a, a), copies.get(b, b), None) in cells:
                    return True
            elif op == ST_FIELD_LOAD:
                if (copies.get(a, a), None, imm) in cells:
                    return True
            elif op == ST_MOV:
                copies[dst] = copies.get(a, a)
            elif op not in _PURE_BINARY and op not in _PURE_UNARY:
                cells.clear()
                copies.clear()
    return False


def _forward_stores(body, targets):
    """Keep writes virtual until the next observer or the last same-cell store.

    Only whole-function restart programs reach this pass. Their field and
    indexed stores write raw words into private or shadow storage. Retain
    the final check and store, and never move a check across a possible exit.
    """
    from ._storage import Cell, SlotValues, VirtualHeap

    values = heap = pending = None
    drop = set()
    for pc, (op, a, b, dst, imm, target) in enumerate(body):
        if pc in targets:
            values = heap = pending = None
        if op in (ST_ARR_STORE, ST_FIELD_STORE, ST_ARR_LOAD, ST_FIELD_LOAD):
            store = op in (ST_ARR_STORE, ST_FIELD_STORE)
            if values is None:
                if not store:
                    continue
                values, heap = SlotValues(), VirtualHeap()
            if op in (ST_ARR_STORE, ST_ARR_LOAD):
                cell = Cell("raw", values.read(a), values.read(b), None, values.read(a + 8))
                source = dst
            else:
                cell = Cell("raw", values.read(a), "field", imm)
                source = b
            if store:
                if pending is not None and pending[0] == cell:
                    drop.add(pending[1])
                heap.write(cell, values.read(source))
                pending = cell, pc
                continue
            value = heap.cells.get(cell)
            if value is not None:
                slot = values.materialized(value)
                if slot is not None:
                    body[pc] = [ST_MOV, slot, 0, dst, 0, target]
                    values.bind(dst, value)
                    continue
            # A real read may observe a pending write or fail a bounds check.
            pending = None
            values.bind(dst, ~pc)
        elif values is not None:
            if op == ST_MOV:
                values.bind(dst, values.read(a))
            elif op in _PURE_BINARY or op in _PURE_UNARY:
                if op not in _NONTRAPPING:
                    pending = None
                values.bind(dst, ~pc)
            else:
                values = heap = pending = None
    return drop


def optimize(body, *, budget=0, constants=None):
    """Share control-flow facts across the restartable optimization passes.

    Only loop motion inserts new edges. Fusion and store removal can change
    their positions, so remap targets before the next consumer.
    """
    from . import _stencil_ops as st
    targets, headers = set(), []
    masked = stores = False
    for pc, row in enumerate(body):
        if row[5] >= 0:
            targets.add(row[5])
        op = row[0]
        if op == st.ST_RANGE_NEXT:
            headers.append(pc)
        elif op == ST_IAND:
            masked = True
        elif op == ST_ARR_STORE or op == ST_FIELD_STORE:
            stores = True
    if headers and budget > 0:
        from ._stencil_compile import _hoist_range_invariants
        _hoist_range_invariants(body, budget, targets, headers)
    if masked and constants:
        fused = st._fuse_masked_arithmetic(body, constants, targets)
        if fused is not body:
            body[:] = fused
            targets = {row[5] for row in body if row[5] >= 0}
    if len(body) < 3:
        return
    if stores and _has_store_consumer(body):
        erased = _forward_stores(body, targets)
        if erased:
            _compact(body, targets, erased)
            targets = {row[5] for row in body if row[5] >= 0}
    drop = set()
    if _reuse(body, targets, drop):
        _mark_dead_writes(body, targets, drop)
    if drop:
        _compact(body, targets, drop)


def reuse_reference_reads(body):
    """Forward guarded reads through copies and single-predecessor branches.

    Called only for borrowed, read-only programs. A lookup can raise, so
    only reuse a read already executed along every path reaching this use.
    """
    from . import _stencil_compile as st
    lookups = {st.ST_HELPER_REF_FIELD, st.ST_HELPER_REF_GET,
               st.ST_HELPER_REF_INDIRECT, st.ST_HELPER_REF_ITEM}
    if sum(row[0] == st.ST_CALL_HELPER and row[4] in lookups for row in body) < 2:
        return
    # Carry state over a forward branch only if there is no other entry,
    # including fall-through. Forget everything at loop headers and joins.
    incoming = {}
    for pc, row in enumerate(body):
        target = row[5]
        if target >= 0:
            incoming[target] = pc if target not in incoming and pc < target else None
    states = {}
    values, available = {}, {}
    for pc, (op, a, b, dst, imm, target) in enumerate(body):
        if pc in incoming:
            if pc and body[pc - 1][0] == st.ST_JMP and pc in states:
                values, available = states.pop(pc)
            else:
                values, available = {}, {}
        if op in st._I_CMP.values() or op in st._F_CMP.values() or op == st.ST_JMP:
            if incoming.get(target) == pc and available:
                states[target] = values.copy(), available.copy()
        elif op == ST_MOV:
            values[dst] = values.get(a, a)
        elif op == st.ST_CALL_HELPER and imm in lookups:
            key = imm, values.get(a, a), values.get(b, b)
            prior = available.get(key)
            if prior is not None and values.get(prior[0]) == prior[1]:
                body[pc] = [ST_MOV, prior[0], 0, dst, 0, -1]
                values[dst] = prior[1]
            else:
                values[dst] = ~pc
            available[key] = dst, values[dst]
        else:
            values, available = {}, {}


def batch_reference_projection(body, args, constants):
    """Batch one invariant lookup per element of a complete traversal.

    Require a zero cursor, a fresh result, the sole back edge and a direct
    return. No loop state or intermediate reference can escape the batch.
    """
    from . import _stencil_compile as st
    if len(body) != 10:
        return False
    init, start, seq, move, load, push, poll, back, box, ret = body
    if init[0] == st.ST_MOV:
        start, init = init, start
    if (start[0] != st.ST_MOV or constants.get(start[1]) != 0
            or init[0] != st.ST_INIT_FILL or constants.get(init[2]) != 0
            or seq[0] != st.ST_SEQ_NEXT or seq[2] != start[3] or seq[5] != 8
            or move[0] != st.ST_MOV or move[1] != seq[3]
            or load[0] != st.ST_CALL_HELPER or push[0] != st.ST_CALL_HELPER
            or push[4] != st.ST_HELPER_LOCAL_APPEND or push[2] != load[3]
            or push[1] != init[1] or poll[0] != st.ST_POLL_BREAKER
            or back[0] != st.ST_JMP or back[5] != 2
            or box[0] != st.ST_CALL_HELPER or box[4] != st.ST_HELPER_BOX_REFS
            or box[1] != init[1] or ret[0] != st.ST_RET_PYOBJ or ret[1] != box[3]):
        return False
    if not any(k == st.ST_ARG_REF_SEQ_RO and s * 8 == seq[1] for _, k, s in args):
        return False
    selector = load[2]
    if load[4] == st.ST_HELPER_REF_GET and load[2] == move[3]:
        # The table is only used here. Defer key validation until the
        # runtime knows how many reads would pay for a full key scan.
        selector = load[1]
        for pos, (index, kind, slot) in enumerate(args):
            if kind == st.ST_ARG_REF_INDEX_RO and (slot + 2) * 8 == selector:
                args[pos] = index, st.ST_ARG_PYOBJ, slot + 2
                break
        else:
            return False
        helper = st.ST_HELPER_BATCH_GET
    elif load[1] == move[3] and selector in constants and load[4] == st.ST_HELPER_REF_FIELD:
        helper = st.ST_HELPER_BATCH_FIELD
    elif load[1] == move[3] and selector in constants and load[4] == st.ST_HELPER_REF_ITEM:
        helper = st.ST_HELPER_BATCH_ITEM
    else:
        return False
    body[:] = [init, [st.ST_CALL_HELPER, seq[1], selector, init[1], helper, -1], box, ret]
    return True


def fuse_reference_appends(body):
    """Pass a single-use borrowed lookup directly to the private buffer."""
    from collections import Counter
    from ._stencil_compile import (ST_CALL_HELPER, ST_HELPER_REF_GET,
                                   ST_HELPER_LOCAL_APPEND, ST_HELPER_REF_GATHER)
    targets = {row[5] for row in body if row[5] >= 0}
    # REF_GET allocates a fresh scalar. Count its definition and every
    # mention, even across control-flow joins or other helper calls.
    uses = Counter(slot for row in body for slot in row[1:4])
    drop = set()
    for pc, row in enumerate(body[:-1]):
        if row[0] != ST_CALL_HELPER or row[4] != ST_HELPER_REF_GET:
            continue
        push = body[pc + 1]
        if (pc + 1 not in targets and push[0] == ST_CALL_HELPER
                and push[4] == ST_HELPER_LOCAL_APPEND and push[2] == row[3]
                and uses[row[3]] == 2):
            row[3] = push[1]
            row[4] = ST_HELPER_REF_GATHER
            drop.add(pc + 1)
    if drop:
        _compact(body, targets, drop)


def _compact(body, targets, drop):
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


# Wider scalar histories cost a shift per live word on each iteration.
_MAX_SCALARS = 2
_MAX_HISTORY = 1024
# At 1 MiB, all measured long-distance loops benefited from bounded
# storage. Shorter inputs keep the original unmasked loop.
_CIRCULAR_MIN = 131072


def _numeric_reads(row):
    # Mask fusion packs additional slot offsets into the immediate.
    from . import _stencil_compile as st
    op, a, b, _, imm, _ = row
    if op in (st.ST_IMUL_ADD_MASK, st.ST_IMUL_SUB_MASK):
        return a, b, imm & 0xffffffff, imm >> 32
    if op in (st.ST_IADD_MASK, st.ST_ISUB_MASK, st.ST_IMUL_MASK, st.ST_ILSHIFT_MASK):
        return a, b, imm >> 32
    return reads(row)


def _iteration_accesses(body, header, end, base, constants, negative, independent):
    """Prove the relative index of every scratch access along every path.

    The only allowed backedges lead to the range header. The remainder
    is a DAG in program order. At a join, keep only equal index facts,
    and track separately whether any or all paths have written a[i].
    """
    from . import _stencil_compile as st
    _, cur, stop, index, _, _ = body[header]
    protected = {base, base + 8, cur, stop, index}
    states = {}
    loads, stores, backs = {}, set(), {}
    minimum = 0
    multiple = overlap = needs_seed = False
    facts, may, must = {index: 0}, False, False

    def merge(pc, incoming, some, every):
        old = states.get(pc)
        if old is None:
            states[pc] = incoming.copy(), some, every
        else:
            known, any_old, all_old = old
            known = {s: lag for s, lag in known.items() if incoming.get(s) == lag}
            states[pc] = known, some or any_old, every and all_old

    for pc in range(header + 1, end):
        if pc in states:
            if facts is not None:
                merge(pc, facts, may, must)
            facts, may, must = states.pop(pc)
        if facts is None:
            return None
        op, a, b, dst, imm, target = body[pc]
        if op == st.ST_POLL_BREAKER:
            if pc + 1 >= end or body[pc + 1][0] != st.ST_JMP or body[pc + 1][5] != header:
                return None
            continue
        if op == st.ST_JMP and target == header:
            if body[pc - 1][0] != st.ST_POLL_BREAKER:
                return None
            backs[pc] = may, must
            facts = None
            continue
        if op == st.ST_JMP or st.ST_BR_ILT <= op <= st.ST_BR_FGE:
            if not pc < target < end or (op != st.ST_JMP and
                    (a in (base, base + 8) or b in (base, base + 8))):
                return None
            if body[target][0] == st.ST_JMP and body[target][5] == header:
                return None  # no path may enter between the history shift and the jump
            merge(target, facts, may, must)
            if op == st.ST_JMP:
                facts = None
            continue
        if op == ST_ARR_STORE:
            if a in independent and b not in (base, base + 8) and dst not in (base, base + 8):
                continue
            if a != base or facts.get(b) != 0 or dst in (base, base + 8):
                return None
            stores.add(pc)
            multiple |= may
            may = must = True
            continue
        if dst in protected:
            return None
        lag = None
        if op == ST_ARR_LOAD and a == base:
            distance = facts.get(b)
            if distance is None or not 0 <= distance <= _MAX_HISTORY:
                return None
            loads[pc] = distance
            if distance:
                # When n == distance a negative subscript aliases a[i].
                # A read following a possible write then needs n > distance.
                if distance > 1 or may:
                    minimum = max(minimum, distance + int(may))
                overlap |= may
            else:
                needs_seed |= not must
        else:
            operands = _numeric_reads(body[pc])
            if (operands is None or op == ST_FIELD_LOAD
                    or base in operands or base + 8 in operands):
                return None
            if op == ST_MOV:
                lag = facts.get(a)
            elif op == st.ST_ISUB and a in facts and b in constants:
                lag = facts[a] + constants[b]
            elif op == st.ST_IADD and a in facts and b in negative:
                lag = facts[a] + negative[b]
        if lag is None:
            facts.pop(dst, None)
        else:
            facts[dst] = lag
    if facts is not None or not backs or not stores:
        return None
    return loads, stores, backs, minimum, multiple, overlap, needs_seed


def _circular_scratch(body, fill, header, loads, stores, minimum, depth, overlap,
                      next_slot, budget):
    """Keep a bounded history in the runtime's existing inline array.

    Before the first store, distance == capacity refers to the word being
    replaced. After a store the two must be distinct. Mask each operand
    modulo the power-of-two capacity, including the original exit indices.
    """
    from . import _stencil_compile as st
    capacity = 1 << (depth + int(overlap) - 1).bit_length()
    if (capacity > _MAX_HISTORY or next_slot + 4 > st.STENCIL_MAX_SLOTS
            or body[-1][0] not in (st.ST_RET_I64, st.ST_RET_F64, st.ST_RET_BOOL, st.ST_RET_NONE)):
        return 0
    _, base, size, seed, _, _ = body[fill]
    _, _, _, index, _, end = body[header]
    length, mask, cursor, tmp = (8 * (next_slot + i) for i in range(4))
    result, labels = [], []
    for pc, row in enumerate(body):
        labels.append(len(result))
        if pc == fill:
            guard = len(result) + 1
            result.extend((
                [st.ST_CONST_I64, 0, 0, tmp, max(_CIRCULAR_MIN, minimum), -1],
                [st.ST_BR_ILT, size, tmp, 0, 0, -1],
                [ST_MOV, size, 0, length, 0, -1],
                [st.ST_CALL_HELPER, length, 0, 0, st.ST_HELPER_CHECK_SIZE, -1],
                [st.ST_CONST_I64, 0, 0, tmp, capacity, -1],
                [st.ST_INIT_FILL, base, tmp, seed, 0, -1],
                [st.ST_CONST_I64, 0, 0, mask, capacity - 1, -1],
            ))
        elif pc in loads:
            if pc >= end:
                result.append([st.ST_IADD, length, row[2], tmp, 0, -1])
                result.append([st.ST_IAND, tmp, mask, tmp, 0, -1])
                offset = tmp
            elif loads[pc] in (0, capacity):
                offset = cursor
            else:
                result.append([st.ST_IAND, row[2], mask, tmp, 0, -1])
                offset = tmp
            result.append([ST_ARR_LOAD, base, offset, row[3], 0, -1])
        elif pc in stores:
            result.append([ST_ARR_STORE, base, cursor, row[3], 0, -1])
        else:
            result.append(row.copy())
            if pc == header:
                result.append([st.ST_IAND, index, mask, cursor, 0, -1])
    # Both versions end in a return. Share the prologue and enter the
    # original allocation directly when masking would cost more than fill.
    if len(result) + len(body) - fill > budget:
        return 0
    labels.append(len(result))
    for row in result:
        if row[5] >= 0:
            row[5] = labels[row[5]]
    result[guard][5] = len(result)
    shift = len(result) - fill
    for row in body[fill:]:
        copy = row.copy()
        if copy[5] > 0:
            copy[5] += shift
        result.append(copy)
    body[:] = result
    return 4


def _separate_lifetimes(body, owned, constants, negative, next_slot, budget):
    """Partition nonoverlapping lifetimes at allocation sites.

    Require each descriptor to be used only inside its own interval and
    every edge to stay local. Scalars can cross a boundary unchanged.
    """
    from . import _stencil_compile as st
    starts = [(pc, row[1] // 8) for pc, row in enumerate(body)
              if row[0] == st.ST_INIT_FILL or
              (row[0] == st.ST_CALL_HELPER and row[4] == st.ST_HELPER_LOCAL_FILL)]
    if len(starts) != len(owned) or {s for _, s in starts} != set(owned):
        return 0
    descriptors = {8 * s + i for s in owned for i in (0, 8)}
    starts[0] = (0, starts[0][1])
    regions = []
    for j, (start, slot) in enumerate(starts):
        end = starts[j + 1][0] if j + 1 < len(starts) else len(body)
        forbidden = descriptors - {8 * slot, 8 * slot + 8}
        fragment = []
        for row in body[start:end]:
            op, a, b, dst, imm, target = row
            if op in (st.ST_RANGE_NEXT, st.ST_ARR_STORE, st.ST_INIT_FILL) or (
                    op == st.ST_CALL_HELPER and imm == st.ST_HELPER_LOCAL_FILL):
                operands = (a, b, dst)
            elif op in (st.ST_JMP, st.ST_POLL_BREAKER, st.ST_RET_NONE):
                operands = ()
            elif op in (st.ST_CONST_I64, st.ST_CONST_F64):
                operands = (dst,)
            elif op in (st.ST_RET_I64, st.ST_RET_F64, st.ST_RET_BOOL):
                operands = (a,)
            elif st.ST_BR_ILT <= op <= st.ST_BR_FGE:
                operands = (a, b)
            else:
                inputs = _numeric_reads(row)
                if inputs is None:
                    return 0
                operands = (*inputs, dst)
            if not forbidden.isdisjoint(operands):
                return 0
            if op in (st.ST_JMP, st.ST_RANGE_NEXT) or st.ST_BR_ILT <= op <= st.ST_BR_FGE:
                if not start <= target < end:
                    return 0
                target -= start
            else:
                target = -1
            fragment.append([op, a, b, dst, imm, target])
        regions.append((slot, fragment))

    result, kept = [], []
    # Lifetimes do not overlap, so their scalar scratch slots can overlap.
    extra = 0
    for slot, fragment in regions:
        candidate = [slot]
        extra = max(extra, _project(fragment, candidate, constants, negative, next_slot, budget, ()))
        kept.extend(candidate)
        for row in fragment:
            if row[5] >= 0:
                row[5] += len(result)
        result.extend(fragment)
    if len(result) > budget or len(kept) == len(owned):
        return 0
    body[:] = result
    owned[:] = kept
    return extra


def virtualize_scratch(body, owned, constants, negative, next_slot, budget):
    """Plan each unique private allocation against the other live owners.

    Scalar rewrites go first. Only one circular version is emitted so the
    number of loop versions cannot grow exponentially with the owner count.
    """
    if len(owned) <= 1:
        return _project(body, owned, constants, negative, next_slot, budget, ())
    if any(type(slot) is not int for slot in owned) or len(set(owned)) != len(owned):
        return 0
    from . import _stencil_compile as st
    if sum(row[0] == st.ST_RANGE_NEXT for row in body) > 1:
        return _separate_lifetimes(body, owned, constants, negative, next_slot, budget)
    used = 0
    for slot in tuple(owned):
        candidate = [slot]
        others = {other * 8 for other in owned if other != slot}
        used += _project(body, candidate, constants, negative, next_slot + used, budget, others)
        if not candidate:
            owned.remove(slot)
    return used


def _project(body, owned, constants, negative, next_slot, budget, independent):
    """Choose scalar or circular storage for a private counted traversal.

    Return the number of additional slots. Failure leaves the original
    instructions and ownership table untouched.
    """
    from . import _stencil_compile as st
    if (len(owned) != 1 or type(owned[0]) is not int
            or not any(row[0] == ST_ARR_STORE for row in body)):
        return 0
    from ._storage import SlotValues
    base = owned[0] * 8
    descriptor = {base, base + 8}
    values = SlotValues()
    fill = header = end = None
    tail = {}
    for pc, row in enumerate(body):
        op, a, b, dst, imm, target = row
        if header is not None and pc < end:
            continue
        # The hosted helper path is verified after constant relocation.
        if fill is None and op in (st.ST_CONST_I64, st.ST_CONST_F64):
            continue
        if op == st.ST_CALL_HELPER and imm in (st.ST_HELPER_CHECK_SIZE, st.ST_HELPER_CHECK_WINDOW):
            if a in descriptor:
                return 0
            continue
        if op == st.ST_CALL_HELPER and imm in (st.ST_HELPER_BOX_INTS, st.ST_HELPER_BOX_FLOATS):
            if a not in independent or dst in descriptor:
                return 0
            continue
        if op == st.ST_RET_PYOBJ and pc == len(body) - 1 and a not in descriptor:
            continue
        if op == st.ST_INIT_FILL or (op == st.ST_CALL_HELPER and imm == st.ST_HELPER_LOCAL_FILL):
            if a in independent and b not in descriptor and dst not in descriptor:
                continue
            if fill is not None or header is not None or a != base or b in descriptor or dst in descriptor:
                return 0
            fill = pc
            length = values.read(b)
            continue
        if op == st.ST_RANGE_NEXT:
            if (fill is None or header is not None or len({a, b, dst}) != 3
                    or not descriptor.isdisjoint((a, b, dst))
                    or constants.get(values.read(a)) != 0 or values.read(b) != length
                    or not pc + 3 <= target < len(body)):
                return 0
            header, end = pc, target
            continue
        if op == ST_ARR_LOAD and a == base:
            if header is None or dst in descriptor or not 1 <= negative.get(b, 0) <= _MAX_HISTORY:
                return 0
            tail[pc] = negative[b]
            continue
        if op in (st.ST_RET_I64, st.ST_RET_F64, st.ST_RET_BOOL, st.ST_RET_NONE):
            if pc != len(body) - 1 or a in descriptor or header is None:
                return 0
            continue
        operands = reads(row)
        if (operands is None or op == ST_FIELD_LOAD or dst in descriptor
                or not descriptor.isdisjoint(operands)):
            return 0
        values.bind(dst, values.read(a) if op == ST_MOV else ~pc)
    if header is None:
        return 0
    plan = _iteration_accesses(body, header, end, base, constants, negative, independent)
    if plan is None:
        return 0
    loads, stores, backs, minimum, multiple, overlap, needs_seed = plan
    loop_depth = max(loads.values(), default=0)
    minimum = max(minimum, max(tail.values(), default=0))
    loads.update(tail)
    depth = max(loads.values(), default=0)
    static = body[fill][0] == st.ST_INIT_FILL
    if static and not minimum <= constants.get(length, 1025) <= 1024:
        return 0

    if depth > _MAX_SCALARS:
        # Reusing a cell requires a definite write each iteration and
        # no read of its uninitialized current value after wraparound.
        if independent or static or any(not must for _, must in backs.values()) or needs_seed:
            return 0
        return _circular_scratch(body, fill, header, loads, stores, minimum, depth, overlap,
                                 next_slot, budget)

    # A path with no writes can shift the original fill directly. At a
    # join with mixed writes, initialize the current word on each step.
    mixed = any(may and not must for may, must in backs.values())
    reset = needs_seed or (depth > 0 and mixed)
    seed_needed = reset or (depth > 0 and any(not may for may, must in backs.values()))
    staged = bool(depth and (reset or overlap or (multiple and depth > 1)))
    count = max(depth + int(staged), int(bool(loads))) + int(seed_needed)
    extra = max(0, count - 2)
    if next_slot + extra > st.STENCIL_MAX_SLOTS:
        return 0
    slots = [base, base + 8] + [(next_slot + i) * 8 for i in range(extra)]
    current = slots[depth] if staged else base
    seed = slots[count - 1] if seed_needed else None

    def move(src, dest):
        return [ST_MOV, src, 0, dest, 0, -1]

    def shift(src):
        for i in range(depth - 1, 0, -1):
            result.append(move(slots[i - 1], slots[i]))
        result.append(move(src, base))

    result, labels = [], []
    for pc, row in enumerate(body):
        labels.append(len(result))
        if pc == fill:
            if not static:
                helper = st.ST_HELPER_CHECK_WINDOW if minimum > 1 else st.ST_HELPER_CHECK_SIZE
                result.append([st.ST_CALL_HELPER, row[2], minimum * 8, 0, helper, -1])
            if seed_needed:
                result.append(move(row[3], seed))
            if loop_depth or depth > 1:
                for slot in slots[:depth]:
                    result.append(move(row[3], slot))
        elif pc in loads:
            distance = loads[pc]
            result.append(move(slots[distance - 1] if distance else current, row[3]))
        elif pc in stores:
            if staged:
                result.append(move(row[3], current))
            elif loads:
                shift(row[3])
        else:
            if depth and pc + 1 in backs:
                if not backs[pc + 1][0]:
                    shift(seed)
                elif staged:
                    shift(current)
            result.append(row.copy())
            if reset and pc == header:
                result.append(move(seed, current))
    if len(result) > budget:
        return 0
    labels.append(len(result))
    for row in result:
        if row[5] >= 0:
            row[5] = labels[row[5]]
    owned.clear()
    body[:] = result
    return extra


def fresh_numeric_ops(integer):
    """Arithmetic whose result can be boxed without preserving a borrowed identity."""
    from . import _stencil_compile as st
    return ((st.ST_IADD, st.ST_ISUB, st.ST_IMUL) if integer else
            (st.ST_FADD, st.ST_FSUB, st.ST_FMUL, st.ST_FDIV, st.ST_FNEG))


def boxable_list(body, owned, constants):
    """Require one freshly computed numeric value per returned element.

    Unchanged fill values, repeated references and stores of an argument
    need a Python identity map. Leave those programs with the interpreter.
    """
    from . import _stencil_compile as st
    from ._storage import SlotValues
    if len(body) < 8 or body[-1][0] != st.ST_RET_PYOBJ:
        return False
    op, base, _, out, helper, _ = body[-2]
    if (op != st.ST_CALL_HELPER or out != body[-1][1] or base // 8 not in owned
            or helper not in (st.ST_HELPER_BOX_INTS, st.ST_HELPER_BOX_FLOATS)):
        return False
    numeric = fresh_numeric_ops(helper == st.ST_HELPER_BOX_INTS)
    values = SlotValues()
    length = header = None
    fresh = set()
    stored = False
    for pc, row in enumerate(body[:-2]):
        op, a, b, dst, imm, target = row
        if op == st.ST_INIT_FILL or (op == st.ST_CALL_HELPER and imm == st.ST_HELPER_LOCAL_FILL):
            if header is not None or a // 8 not in owned:
                return False
            if a == base:
                if length is not None:
                    return False
                length = values.read(b)
            continue
        if op == st.ST_RANGE_NEXT:
            if (header is not None or length is None or constants.get(values.read(a)) != 0
                    or values.read(b) != length or target != len(body) - 2):
                return False
            header, cur, stop, index = pc, a, b, dst
            values = SlotValues()
            if helper == st.ST_HELPER_BOX_INTS:
                fresh.add(index)
            continue
        if op == st.ST_ARR_STORE:
            if header is None or a // 8 not in owned:
                return False
            if a == base:
                if stored or values.read(b) != index or values.read(dst) not in fresh:
                    return False
                stored = True
            continue
        if op == st.ST_POLL_BREAKER and pc == len(body) - 4:
            continue
        if op == st.ST_JMP and pc == len(body) - 3:
            return stored and target == header and body[pc - 1][0] == st.ST_POLL_BREAKER
        if _numeric_reads(row) is None or op == st.ST_FIELD_LOAD:
            return False
        if header is not None:
            if dst in (cur, stop, index):
                return False
            if op in numeric:
                fresh.add(~pc)
        values.bind(dst, values.read(a) if op == ST_MOV else ~pc)
    return False


def promote_zero(body, constants, slot, value, *, start=0):
    """Prove the first use of an integer zero is a float reduction.

    The seed has the same bits as +0.0. Remove only the conversion on
    this recurrence edge. The entry guard below preserves an empty loop's
    original integer result. No other read may see the widened binding.
    """
    from . import _stencil_compile as st
    if len(body) < 4:
        return
    op, a, b, dst, _, _ = body[-1]
    conv, source, _, temp, _, _ = body[-2]
    if (op not in (st.ST_FADD, st.ST_FSUB, st.ST_FMUL)
            or dst != value * 8 or conv != st.ST_I64_TO_F64
            or source != slot * 8 or temp != a or b in (source, temp)):
        return
    seed = None
    headers = []
    for pc in range(start, len(body) - 2):
        row = body[pc]
        op, a, b, dst, _, _ = row
        if op in (st.ST_SEQ_NEXT, st.ST_RANGE_NEXT):
            if (seed is None or source in (a, b, dst)
                    or (headers and headers[-1] != pc - 1)):
                return
            headers.append(pc)
            continue
        inputs = _numeric_reads(row)
        if inputs is None or source in inputs:
            return
        if dst == source:
            if (seed is not None or op != st.ST_MOV or
                    (st.ST_CONST_I64, a // 8, 0) not in constants):
                return
            seed = pc
    if headers:
        body[-2][0] = st.ST_MOV
        return tuple(headers)


def guard_nonempty(body, headers):
    """Only the first entry tests the inputs. Zip stops at the shortest."""
    from . import _stencil_compile as st
    header = headers[0]
    guards = []
    for pc in headers:
        op, a, b, _, _, target = body[pc]
        if target != body[header][5]:
            return False  # nested loops have independent exits
        cur, stop = (b, a + 8) if op == st.ST_SEQ_NEXT else (a, b)
        guards.extend([[st.ST_BR_ILT, cur, stop, 0, 0, header + len(guards) + 2],
                       [st.ST_DEOPT, 0, 0, 0, 0, -1]])
    for row in body:
        if row[5] >= header:
            row[5] += len(guards)
    body[header:header] = guards
    return True


def float_only_iteration(body, base):
    """Prove that all data from one column crosses an ordinary float cast.

    Track a column through loads and copies independently of the other
    arguments. Decline integer arithmetic, exact casts, escaping values,
    control flow other than one loop, and reads across the backedge.
    Commit the rewrite only after checking the entire path.
    """
    from . import _stencil_compile as st
    header = back = None
    items = set()
    reads_before = set()
    conversions = []
    for pc, row in enumerate(body):
        op, a, b, dst, _, target = row
        if header is None:
            if op in (st.ST_CONST_F64, st.ST_CONST_I64):
                continue
            # An entry-only empty-iteration test from guard_nonempty.
            if (op == st.ST_BR_ILT and target == pc + 2 and pc + 1 < len(body)
                    and body[pc + 1][0] == st.ST_DEOPT):
                continue
            if op == st.ST_DEOPT and pc and body[pc - 1][0] == st.ST_BR_ILT:
                continue
        if op in (st.ST_SEQ_NEXT, st.ST_RANGE_NEXT):
            if header is None:
                header = pc
            elif (body[pc - 1][0] != st.ST_SEQ_NEXT or op != st.ST_SEQ_NEXT
                  or target != body[header][5]):
                return False
            if op == st.ST_SEQ_NEXT and a == base:
                items.add(dst)
            continue
        if op == st.ST_JMP:
            if target == pc + 1:
                continue
            if header is None or back is not None or target != header or body[header][5] != pc + 1:
                return False
            back = pc
            continue
        if op == st.ST_POLL_BREAKER:
            continue
        if op == st.ST_RET_F64 and pc == len(body) - 1:
            if back is None or a in items or not conversions:
                return False
            for i in conversions:
                body[i][0] = st.ST_MOV
            return True
        if op == st.ST_ARR_LOAD and a == base:
            if header is None or back is not None or b in items or dst in reads_before:
                return False
            items.add(dst)
            reads_before.add(b)
            continue
        inputs = _numeric_reads(row)
        if inputs is None or base in inputs or dst in items:
            return False
        if header is not None and back is None:
            reads_before.update(inputs)
        if items.isdisjoint(inputs):
            continue
        if back is not None:
            return False
        if op == st.ST_MOV and dst not in reads_before:
            items.add(dst)
        elif (op == st.ST_I64_TO_F64 and pc + 1 < len(body)
              and body[pc + 1][0] in (st.ST_FADD, st.ST_FSUB, st.ST_FMUL, st.ST_FDIV)
              and dst in body[pc + 1][1:3]):
            conversions.append(pc)
        else:
            return False
    return False


def bounded_float_reduction(ops, parameters):
    """Prove a zipped expression can use double precision for small integers.

    Guards require a nonempty float first row and exact float or signed
    magnitude < 2**16 thereafter. The first row promotes the zero seed.
    Track the width of every potentially integral subtree, including copies.
    Products add widths, sums and differences add at most one carry bit.
    The result must only feed an ordered floating-point accumulation.
    """
    body = [(op, arg, value) for _, op, arg, value in ops if op != "NOP"]
    n = len(parameters)
    if len(body) < 2*n + 14 or not 2 <= n <= 4:
        return False
    seed, store, fn = body[:3]
    if (seed[0] != "LOAD_CONST" or type(seed[2]) is not int or seed[2] != 0 or
            store[0] != "STORE_FAST" or fn[0] != "LOAD_GLOBAL" or fn[2] != "zip"):
        return False
    total = store[2]
    inputs = body[3:3+n]
    if (total in parameters or any(op != "LOAD_FAST" for op, _, _ in inputs) or
            {name for _, _, name in inputs} != set(parameters)):
        return False
    call, get, loop, unpack = body[3+n:7+n]
    if (call[:2] != ("CALL", n) or get[0] != "GET_ITER" or loop[0] != "FOR_ITER"
            or unpack[:2] != ("UNPACK_SEQUENCE", n)):
        return False
    if [op for op, _, _ in body[-6:]] != [
            "BINARY_OP", "STORE_FAST", "JUMP_BACKWARD", "POP_ITER", "LOAD_FAST", "RETURN_VALUE"]:
        return False
    if body[-6][1] not in (0, 10, 13, 23) or body[-5][2] != total or body[-2][2] != total:
        return False
    widths = {}
    stack = [16] * n
    for op, arg, val in body[7+n:-6]:
        if op == "STORE_FAST" and stack and val != total and val not in parameters:
            width = stack.pop()
            if not width:
                return False
            widths[val] = width
        elif op == "LOAD_FAST" and (val == total or val in widths):
            stack.append(0 if val == total else widths[val])
        elif op == "BINARY_OP" and arg in (0, 5, 10) and len(stack) >= 2:
            a, b = stack.pop(), stack.pop()
            if not a or not b:
                return False
            width = a + b if arg == 5 else max(a, b) + 1
            if width > 53:
                return False
            stack.append(width)
        else:
            return False
    return len(stack) == 2 and not stack[0] and bool(stack[1])
