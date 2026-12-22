"""Runtime requirements of a compiled stencil, independent of the source frontend.

Only a closed set of numeric instructions can be linked without CPython. Keep
unknown instructions, guards and spec extensions on the hosted path.
"""
from . import _stencil_compile as st


_SCALAR_OPS = frozenset(getattr(st, 'ST_' + name) for name in """
    CONST_I64 CONST_F64 MOV I64_TO_F64 I64_TO_F64_EXACT
    IADD ISUB IMUL IFLOORDIV IMOD IAND IOR IXOR ILSHIFT IRSHIFT INEG IABS
    IMUL_ADD_MASK IMUL_SUB_MASK IADD_MASK ISUB_MASK IMUL_MASK ILSHIFT_MASK
    FADD FSUB FMUL FDIV FNEG FABS
    BR_ILT BR_ILE BR_IEQ BR_INE BR_IGT BR_IGE
    BR_FLT BR_FLE BR_FEQ BR_FNE BR_FGT BR_FGE
    JMP POLL_BREAKER RANGE_NEXT RET_I64 RET_F64 RET_BOOL RET_NONE RET_ARG DEOPT
""".split())

_NAMES = {value: name for name, value in vars(st).items()
          if name.startswith('ST_') and isinstance(value, int)
          and not name.startswith(('ST_ARG_', 'ST_GUARD_', 'ST_HELPER_', 'ST_OSR_'))}

READONLY_ARRAYS = frozenset((st.ST_ARG_I64_SEQ_RO, st.ST_ARG_F64_SEQ_RO))
WRITABLE_ARRAYS = frozenset((st.ST_ARG_I64_SEQ_RW, st.ST_ARG_F64_SEQ_RW))
ARRAY_KINDS = READONLY_ARRAYS | WRITABLE_ARRAYS
INITIALIZERS = (st.ST_INIT_FILL, st.ST_INIT_RANGE)
_LIST_INITIALIZERS = (*INITIALIZERS, st.ST_LOCAL_RANGE)
_ARRAY_READS = (st.ST_ARR_LOAD, st.ST_SEQ_NEXT)
_NATIVE_REDUCTIONS = st.ST_NATIVE_SCANS
_NATIVE_SPANS = {**_NATIVE_REDUCTIONS, st.ST_NATIVE_ROTATE: (None, 2)}
# These stencils carry state in a pair of adjacent scalar words at A.
# Only FSUM_FIN has an explicit destination. The others update A in place.
_ACCUMULATORS = frozenset((st.ST_IMIN_ACC, st.ST_IMAX_ACC, st.ST_FMIN_ACC,
                          st.ST_FMAX_ACC, st.ST_FSUM_ACC))
_REDUCTION_PAIRS = _ACCUMULATORS | {st.ST_FSUM_FIN}
_LIST_MUTATORS = {
    st.ST_LOCAL_APPEND: st.ST_HELPER_LOCAL_APPEND,
    st.ST_LOCAL_POP: st.ST_HELPER_LOCAL_POP,
    st.ST_LOCAL_CLEAR: st.ST_HELPER_LOCAL_CLEAR,
    st.ST_LOCAL_REVERSE: st.ST_HELPER_LOCAL_REVERSE,
    st.ST_LOCAL_INSERT: st.ST_HELPER_LOCAL_INSERT,
    st.ST_LOCAL_COPY: st.ST_HELPER_LOCAL_COPY,
    st.ST_LOCAL_REPEAT: st.ST_NATIVE_REPEAT,
    st.ST_LOCAL_REVERSE_PREFIX: st.ST_HELPER_LOCAL_REVERSE_PREFIX,
}
_RETURNS = {op for op in _SCALAR_OPS if _NAMES[op].startswith('ST_RET_')}
_BRANCHES = {op for op in _SCALAR_OPS if _NAMES[op].startswith('ST_BR_')}
_NO_DESTINATION = _RETURNS | _BRANCHES | _ACCUMULATORS
_NO_DESTINATION.update((st.ST_POLL_BREAKER, st.ST_JMP, st.ST_DEOPT, st.ST_ARR_STORE,
                        st.ST_LOCAL_APPEND, st.ST_LOCAL_CLEAR, st.ST_LOCAL_REVERSE, st.ST_LOCAL_INSERT,
                        st.ST_LOCAL_COPY, st.ST_LOCAL_REPEAT, st.ST_LOCAL_REVERSE_PREFIX, *_LIST_INITIALIZERS))
# List descriptors are pinned in pairs. For an edit without a scalar
# result the third operand can be live input, e.g. the repetition count.
_LIST_EFFECTS = {helper for op, helper in _LIST_MUTATORS.items() if op in _NO_DESTINATION}
_LIST_EFFECTS.add(st.ST_HELPER_LOCAL_FILL)
_LIST_EFFECTS.add(st.ST_NATIVE_ROTATE)


def _initialized_on_all_paths(instructions, owned):
    """Propagate potentially uninitialized descriptors through branches and loops."""
    pending = [(0, set(owned))]
    seen = [set() for _ in instructions]
    while pending:
        pc, missing = pending.pop()
        if not 0 <= pc < len(instructions):
            return False
        missing = missing - seen[pc]
        if not missing:
            continue
        seen[pc].update(missing)
        op, a, b, _, imm, target = instructions[pc]
        if op in (st.ST_LOCAL_COPY, st.ST_LOCAL_REPEAT) and b in missing:
            return False
        if op == st.ST_CALL_HELPER:
            if imm in _NATIVE_SPANS and a in missing:
                return False
            if imm in (st.ST_NATIVE_BIND, st.ST_NATIVE_SAME, st.ST_NATIVE_ROW_EDIT) and (a in missing or b in missing):
                return False
        if op in _LIST_INITIALIZERS:
            missing.discard(a)
        elif op in (*_ARRAY_READS, st.ST_ARR_STORE, *_LIST_MUTATORS) and a in missing:
            return False
        elif op == st.ST_MOV and a - 8 in missing:  # len(array)
            return False
        elif op == st.ST_DIRECT_CALL and any(s * 8 in missing for s in imm[1]):
            return False
        if op in _BRANCHES or op in (st.ST_JMP, st.ST_RANGE_NEXT, st.ST_RANGE_STEP_NEXT, st.ST_SEQ_NEXT):
            pending.append((target, missing))
        if op not in _RETURNS and op not in (st.ST_DEOPT, st.ST_JMP):
            pending.append((pc + 1, missing))
    return True


_MAP_NEW = (st.ST_HELPER_VDICT_NEW, st.ST_HELPER_VSET_NEW)
_MAP_HELPERS = frozenset((
    *_MAP_NEW, st.ST_HELPER_VSET_ADD, st.ST_HELPER_VDICT_HAS, st.ST_HELPER_VDICT_LEN,
    st.ST_HELPER_VDICT_GET, st.ST_HELPER_VDICT_SET, st.ST_HELPER_VDICT_GETITEM,
    st.ST_HELPER_VDICT_INC_I64, st.ST_HELPER_VDICT_INC_F64, st.ST_HELPER_VDICT_ITER_INIT,
    st.ST_HELPER_VDICT_NEXT_KEY, st.ST_HELPER_VDICT_NEXT_VAL, st.ST_HELPER_VDICT_NEXT_ITEM,
))


def runtime_dependencies(spec, *, linked=(), copy_patch=False, private_maps=False, standalone=False):
    """Return blockers for a numeric executable using fixed builtins and checked exits.

    A DEOPT becomes a nonzero process exit. A poll of the Python eval breaker
    disappears in an executable with OS signal handling. This examines the
    compiler's own spec, never a serialized or untrusted instruction stream.
    """
    args, count, instructions, flags, _, extra = spec
    needs = set()
    arrays = {slot * 8: kind for _, kind, slot in args if kind in ARRAY_KINDS}
    occupied = {s for _, _, s in args} | {base // 8 + 1 for base in arrays}
    owned = {}
    # Hosted scratch buffers have untyped integer metadata and cannot be
    # freed by the linker. Accept only typed, nonoverlapping owned pairs.
    # Only closed programs can carry a runtime-tagged descriptor. It may
    # borrow either word layout but never flow back into a fixed-type slot.
    writable = WRITABLE_ARRAYS
    if standalone and copy_patch:
        writable = (*writable, st.T_NUMBERS)
    for item in extra[3]:
        if not isinstance(item, tuple) or len(item) != 2 or item[1] not in writable:
            needs.add('local arrays')
            continue
        slot, kind = item
        if slot in occupied or slot + 1 in occupied:
            needs.add('overlapping array layout')
        occupied.update((slot, slot + 1))
        owned[slot * 8] = kind
    arrays.update(owned)
    reserved = set(arrays) | {base + 8 for base in arrays}
    if any(base < 0 or base + 8 >= 8 * count for base in arrays):
        needs.add('invalid array layout')
    if any(kind not in (st.ST_ARG_I64, st.ST_ARG_F64) and kind not in ARRAY_KINDS
           for _, kind, _ in args):
        needs.add('object or buffer arguments')
    builtins = st.ST_GUARD_RANGE | st.ST_GUARD_ABS | st.ST_GUARD_LEN
    if owned and any(row[0] in (st.ST_INIT_RANGE, st.ST_LOCAL_RANGE) for row in instructions):
        builtins |= st.ST_GUARD_LIST
    if private_maps:
        builtins |= st.ST_GUARD_DICT | st.ST_GUARD_SET
    if standalone and copy_patch:
        # The standalone planner rejects shadowed builtin names.
        builtins |= (st.ST_GUARD_SUM | st.ST_GUARD_MIN | st.ST_GUARD_MAX |
                     st.ST_GUARD_ANY | st.ST_GUARD_ALL)
    if flags & ~builtins:
        needs.add('runtime guards')
    if len(extra) != 8:
        needs.add('extended runtime metadata')
    for label, value in zip(('global bindings', 'field layout', 'field writes',
                             None, None, 'callable bindings',
                             'method bindings', 'Python frame resumption'), extra):
        if label and value:
            needs.add(label)
    initialized = set()
    map_slots = set()
    for op, a, b, dst, imm, _ in instructions:
        # No scalar operation may replace a borrowed pointer or length.
        # Range and sequence iteration also modify their cursors in place.
        if reserved and ((op not in _NO_DESTINATION and dst in reserved
                          and not (op == st.ST_CALL_HELPER and imm in (st.ST_HELPER_VSET_ADD, st.ST_NATIVE_BIND)))
                         or (op in (st.ST_RANGE_NEXT, st.ST_RANGE_STEP_NEXT) and a in reserved)
                         or (op == st.ST_SEQ_NEXT and b in reserved)):
            needs.add('modified array descriptor')
        if op == st.ST_DIRECT_CALL:
            if imm[0] not in linked:
                needs.add(f'unresolved call to {imm[0]}')
        elif op == st.ST_RANGE_STEP_NEXT and copy_patch:
            if a + 8 >= count * 8 or a + 8 in reserved:
                needs.add('invalid stepped range')
        elif op in _ARRAY_READS:
            if a not in arrays:
                needs.add('unproven array source')
        elif op == st.ST_ARR_STORE:
            if arrays.get(a) not in writable:
                needs.add('unproven writable array')
        elif op in _LIST_MUTATORS:
            if op != st.ST_LOCAL_APPEND and not copy_patch:
                needs.add('private list method')
            if a not in owned:
                needs.add('resize of borrowed array')
            if op == st.ST_LOCAL_REPEAT and (not standalone or dst in reserved):
                needs.add('invalid private repetition')
            if op in (st.ST_LOCAL_COPY, st.ST_LOCAL_REPEAT) and (
                    b not in owned or owned.get(a) != owned.get(b) or a == b):
                needs.add('invalid private copy')
        elif op in _LIST_INITIALIZERS:
            if op == st.ST_LOCAL_RANGE and not copy_patch:
                needs.add('dynamic range initializer')
            if (a not in owned or a in initialized
                    or (op != st.ST_INIT_FILL and owned[a] != st.ST_ARG_I64_SEQ_RW)):
                needs.add('unproven allocation target')
            initialized.add(a)
        elif (op == st.ST_CALL_HELPER and private_maps and copy_patch
              and st.ST_NATIVE_CALL <= imm < st.ST_NATIVE_CALL + 8):
            arity = 1 + (imm - st.ST_NATIVE_CALL) % 4
            if any(s >= count * 8 or s in reserved for base in (a, b)
                   for s in range(base, base + arity * 8, 8)):
                needs.add("invalid native call arguments")
        elif op == st.ST_CALL_HELPER and private_maps and imm in _MAP_HELPERS:
            if imm in _MAP_NEW:
                if dst in map_slots or len(map_slots) >= 4:
                    needs.add('invalid map allocation')
                map_slots.add(dst)
            elif imm == st.ST_HELPER_VDICT_ITER_INIT:
                if any(dst + i * 8 in reserved for i in range(4)):
                    needs.add('modified array descriptor')
            elif imm == st.ST_HELPER_VDICT_NEXT_ITEM and b in reserved:
                needs.add('modified array descriptor')
        elif (op == st.ST_CALL_F64_1 and copy_patch
              and imm in {value[0] for value in st._MATH_1_IDS.values()}):
            continue
        elif (standalone and copy_patch and op == st.ST_CALL_HELPER
              and imm in st.ST_NATIVE_SCALAR_HELPERS):
            if any(slot in reserved or slot % 8 or not 0 <= slot < count * 8 for slot in (a, b, dst)):
                needs.add('invalid scalar helper operand')
        elif standalone and copy_patch and op == st.ST_CALL_HELPER and imm in (st.ST_NATIVE_BIND, st.ST_NATIVE_SAME):
            if (a not in owned or b not in owned or
                    (imm == st.ST_NATIVE_BIND and (owned[a] not in (owned[b], st.T_NUMBERS) or dst != 0)) or
                    (imm == st.ST_NATIVE_SAME and (dst in reserved or not 0 <= dst < count * 8 or dst % 8))):
                needs.add('invalid sequence alias')
        elif standalone and copy_patch and op == st.ST_CALL_HELPER and imm == st.ST_NATIVE_ROW_EDIT:
            if (a == b or owned.get(a) != st.ST_ARG_I64_SEQ_RW or b not in owned
                    or dst < 0 or dst % 8 or dst + 32 > count * 8
                    or any(dst + i * 8 in reserved for i in range(4))):
                needs.add('invalid row edit')
        elif standalone and copy_patch and op == st.ST_CALL_HELPER and imm in _NATIVE_SPANS:
            kind, width = _NATIVE_SPANS[imm]
            if (a not in owned or (kind is not None and owned[a] != kind)
                    or b < 0 or b % 8 or b + width * 8 > count * 8
                    or dst < 0 or dst % 8 or dst >= count * 8 or dst in reserved
                    or any(b + i * 8 in reserved for i in range(width))):
                needs.add('invalid slice exchange' if imm == st.ST_NATIVE_ROTATE else 'invalid numeric reduction')
        elif standalone and copy_patch and op in _REDUCTION_PAIRS:
            # A+8 holds the low part of the sum or the nonempty flag.
            scalar = dst if op == st.ST_FSUM_FIN else b
            if (a < 0 or a % 8 or a + 8 >= count * 8 or a in reserved or a + 8 in reserved
                    or scalar < 0 or scalar % 8 or scalar >= count * 8 or scalar in reserved):
                needs.add('invalid reduction accumulator')
        elif op in (st.ST_FSQRT, st.ST_ISQRT) and copy_patch:
            # The native stencil checks the domain before taking the root.
            # The separate static linker still needs its own lowering.
            continue
        elif op not in _SCALAR_OPS:
            needs.add(_NAMES.get(op, f'unknown operation {op}'))
    if initialized != owned.keys() or (owned and not _initialized_on_all_paths(instructions, owned)):
        needs.add('incomplete local array initialization')
    return tuple(sorted(needs))


def _may_rebox_original(args, instructions):
    """Conservatively follow identity through copies, lists and backedges.

    A direct RET_ARG preserves the input object. An ordinary numeric return
    would manufacture another object for a forwarded argument or constant.
    """
    origins = {slot * 8 for _, _, slot in args}
    edges = {}
    returns = set()
    for op, a, b, dst, imm, _ in instructions:
        if op in (st.ST_RET_I64, st.ST_RET_F64):
            returns.add(a)
        elif op == st.ST_CONST_F64 or (op == st.ST_CONST_I64 and imm > 256):
            origins.add(dst)
        elif op in (st.ST_MOV, st.ST_ARR_LOAD, st.ST_SEQ_NEXT, st.ST_LOCAL_POP, st.ST_IABS):
            # abs(nonnegative_int) can return its operand unchanged.
            edges.setdefault(a, set()).add(dst)
        elif op in (st.ST_INIT_FILL, st.ST_ARR_STORE, st.ST_LOCAL_INSERT):
            edges.setdefault(dst, set()).add(a)
        elif op in (st.ST_LOCAL_APPEND, st.ST_LOCAL_COPY, st.ST_LOCAL_REPEAT):
            edges.setdefault(b, set()).add(a)
    pending = list(origins)
    while pending:
        slot = pending.pop()
        if slot in returns:
            return True
        for dest in edges.get(slot, ()):
            if dest not in origins:
                origins.add(dest)
                pending.append(dest)
    return False


def _delay_constants(rows, uses, kills, reserved, branches):
    """Shorten scalar lifetimes inside straight-line blocks without moving edges."""
    targets = {row[5] for row in rows if row[0] in branches or row[0] == st.ST_JMP}
    pending = {}
    waiting = 0
    result = []
    for pc, row in enumerate(rows):
        op = row[0]
        # Flush before a transfer and before entering its target. No opcode
        # changes block and every target retains its original instruction index.
        if pc in targets or op in branches or op == st.ST_JMP or op in _RETURNS or op == st.ST_DEOPT:
            result.extend(pending.values())
            pending.clear()
            waiting = 0
        # A later write also ends the delay. Implicit operands, descriptors
        # and incoming arguments are pinned by the same proof as allocation.
        touched = (uses[pc] | kills[pc]) & waiting
        waiting ^= touched
        while touched:
            bit = touched & -touched
            result.append(pending.pop(bit))
            touched ^= bit
        if op in (st.ST_CONST_I64, st.ST_CONST_F64) and not kills[pc] & reserved:
            pending[kills[pc]] = row
            waiting |= kills[pc]
        else:
            result.append(row)
    result.extend(pending.values())
    return result


def _slot_intervals(live, kills, reserved):
    """Visit each unpinned slot once in each direction, including dead writes."""
    def endpoints(indices):
        seen = reserved
        result = {}
        for pc in indices:
            new = (live[pc] | kills[pc]) & ~seen
            seen |= new
            while new:
                slot = new.bit_length() - 1
                new ^= 1 << slot
                result[slot] = pc
        return result

    order = range(len(live))
    return endpoints(order), endpoints(reversed(order))


def _pack_native_slots(args, rows, arrays, limit, *, retry=True):
    """Reuse scalar slots only after their last possible use, including loop edges."""
    # Arguments are initialized before entry. Descriptors must stay in adjacent
    # pairs and remain valid until cleanup, even on a failed native execution.
    pinned = {0}  # also the unused operand in the instruction encoding
    for _, kind, slot in args:
        pinned.add(slot)
        if kind in ARRAY_KINDS:
            pinned.add(slot + 1)
    for base in arrays:
        pinned.update((base, base + 1))
    for op, a, b, d, imm, _ in rows:
        if op == st.ST_CALL_HELPER and imm == st.ST_NATIVE_ROW_EDIT:
            pinned.update(d // 8 + i for i in range(4))
        elif op == st.ST_RANGE_STEP_NEXT or op in _REDUCTION_PAIRS:
            pinned.update((a // 8, a // 8 + 1))
        elif op == st.ST_CALL_HELPER and imm in _NATIVE_SPANS:
            pinned.update(b // 8 + i for i in range(_NATIVE_SPANS[imm][1]))
    mapping = {slot: i for i, slot in enumerate(sorted(pinned))}
    count = len(mapping)
    if count > limit:
        return None

    writes = st._PURE_UNARY | st._PURE_BINARY | {st.ST_CONST_I64, st.ST_CONST_F64, st.ST_ARR_LOAD, st.ST_CALL_F64_1}
    branches = _BRANCHES | {st.ST_RANGE_NEXT, st.ST_RANGE_STEP_NEXT, st.ST_SEQ_NEXT}
    terminal = _RETURNS | {st.ST_DEOPT}
    effects = branches | terminal | _ACCUMULATORS | {st.ST_POLL_BREAKER, st.ST_JMP, st.ST_ARR_STORE}
    uses, kills, edges = [], [], []
    for pc, (op, a, b, d, imm, target) in enumerate(rows):
        # Treat conditional destinations (NEXT) and in-place updates as
        # reads too. Reject any opcode with unmodeled implicit operands.
        read = (1 << (a // 8)) | (1 << (b // 8))
        written = 0
        if (op in writes or op == st.ST_FSUM_FIN
                or (op == st.ST_CALL_HELPER and (imm in _NATIVE_REDUCTIONS
                                                 or imm in st.ST_NATIVE_SCALAR_HELPERS
                                                 or imm in (st.ST_NATIVE_SAME, st.ST_HELPER_LOCAL_POP)))):
            written = 1 << (d // 8)
        elif op == st.ST_CALL_HELPER and imm in (st.ST_NATIVE_BIND, st.ST_NATIVE_ROW_EDIT):
            pass  # Both descriptors and any request words are pinned.
        elif op in effects or (op == st.ST_CALL_HELPER and imm in _LIST_EFFECTS):
            read |= 1 << (d // 8)
        else:
            return None
        if op == st.ST_RET_NONE and imm:
            for part in imm:
                if isinstance(part, tuple):
                    read |= 1 << part[1]
        uses.append(read)
        kills.append(written)
        successors = [] if op in terminal or op == st.ST_JMP else [pc + 1]
        if op in branches or op == st.ST_JMP:
            successors.append(target)
        if any(not 0 <= dest < len(rows) for dest in successors):
            return None
        edges.append(successors)

    live = uses.copy()
    changed = True
    while changed:
        changed = False
        for pc in reversed(range(len(rows))):
            after = 0
            for dest in edges[pc]:
                after |= live[dest]
            before = uses[pc] | (after & ~kills[pc])
            if before != live[pc]:
                live[pc] = before
                changed = True

    # Include each write in its interval. Even dead results need a destination
    # that cannot clobber a live value or alias an input on that instruction.
    reserved = sum(1 << slot for slot in pinned)
    starts, ends = _slot_intervals(live, kills, reserved)
    occupied = {}
    for slot, start in starts.items():
        for physical, end in occupied.items():
            if end < start:
                break
        else:
            if count == limit:
                # Keep every existing successful assignment. Only a failed
                # packing pays for rescheduling and a second liveness proof.
                if retry:
                    delayed = _delay_constants(rows, uses, kills, reserved, branches)
                    if delayed != rows:
                        return _pack_native_slots(args, delayed, arrays, limit, retry=False)
                return None
            physical = count
            count += 1
        occupied[physical] = ends[slot]
        mapping[slot] = physical

    packed = []
    for op, a, b, d, imm, target in rows:
        if op == st.ST_RET_NONE and imm:
            imm = tuple((p[0], mapping[p[1]], p[2]) if isinstance(p, tuple) else p for p in imm)
        packed.append((op, mapping[a // 8] * 8, mapping[b // 8] * 8, mapping[d // 8] * 8, imm, target))
    return (tuple((i, kind, mapping[s]) for i, kind, s in args), count,
            tuple(packed), tuple(mapping[s] for s in arrays))


def hosted_list_spec(spec, code, inline_codes, *, standalone=False):
    """Lower closed numeric bodies to the shared copy-and-patch ABI."""
    if not standalone:
        adapter = st._native_planner_adapter()
        if adapter is not None and not hasattr(adapter, "STENCIL_PRIVATE_LISTS"):
            return None
    args, count, instructions, flags, pc, extra = spec
    guards = extra[0]
    if (not standalone and adapter is not None and not hasattr(adapter, "STENCIL_LIST_SLICES")
            and (not inline_codes or any(row[0] in (st.ST_LOCAL_INSERT, st.ST_LOCAL_COPY,
                                                     st.ST_LOCAL_REVERSE_PREFIX) for row in instructions))):
        return None
    if ((not standalone and not extra[3])
            or not extra[4][1] or len(guards) != len(inline_codes)
            or any(name not in inline_codes or type(fn) is not st.FunctionType
                   or inline_codes[name] is not fn.__code__ for name, fn in guards)):
        return None
    # Only the inlined functions may depend on the live Python environment.
    # Every other instruction must be safe for the standalone backend too.
    closed = (*spec[:5], ((), *extra[1:]))
    if (runtime_dependencies(closed, copy_patch=True, private_maps=standalone, standalone=standalone)
            or (not standalone and _may_rebox_original(args, instructions))):
        return None
    rows = []
    for op, a, b, dst, imm, target in instructions:
        if standalone and op == st.ST_RET_ARG:
            # Print consumes the scalar value rather than the argument object.
            op = st.ST_RET_F64 if args[imm][1] == st.ST_ARG_F64 else st.ST_RET_I64
            imm = 0
        elif op in _LIST_MUTATORS:
            op, imm = st.ST_CALL_HELPER, _LIST_MUTATORS[op]
        elif op == st.ST_LOCAL_RANGE:
            op, imm = st.ST_CALL_HELPER, st.ST_HELPER_LOCAL_RANGE
        elif op == st.ST_INIT_FILL:
            op, imm = st.ST_CALL_HELPER, st.ST_HELPER_LOCAL_FILL
        rows.append((op, a, b, dst, imm, target))
    slots = tuple(slot for slot, _ in extra[3])
    if standalone:
        # The only observer is print. No Python identities or references
        # are carried into a launcher recipe.
        if count > st.STENCIL_MAX_SLOTS:
            return _pack_native_slots(args, rows, slots, st.STENCIL_MAX_SLOTS)
        return args, count, tuple(rows), slots
    # Prove ownership, guards and object identity on the original program
    # first. Now the helper and its caller share one numeric slot graph.
    if slots and not extra[7] and any(r[0] == st.ST_ARR_STORE for r in rows):
        from ._stencil_graph import virtualize_scratch
        constants, negative = {}, {}
        for op, _, _, dst, imm, _ in rows:
            if op == st.ST_CONST_I64:
                if imm < 1 << 63:
                    constants[dst] = imm
                else:
                    negative[dst] = (1 << 64) - imm
        owned = list(slots)
        body = list(map(list, rows))
        count += virtualize_scratch(body, owned, constants, negative, count, st.STENCIL_MAX_INSTS)
        if len(owned) != len(slots) or count != spec[1]:
            slots = tuple(owned)
            rows = [(*row[:5], max(0, row[5])) for row in body]
    codes = (code, *(inline_codes[name] for name, _ in guards))
    metadata = (*extra[:3], slots, *extra[4:], (), 0, codes)
    return args, count, tuple(rows), flags | st.ST_GUARD_PRIVATE_LISTS, pc, metadata
