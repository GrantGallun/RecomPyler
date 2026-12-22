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
_LIST_MUTATORS = {
    st.ST_LOCAL_APPEND: st.ST_HELPER_LOCAL_APPEND,
    st.ST_LOCAL_POP: st.ST_HELPER_LOCAL_POP,
    st.ST_LOCAL_CLEAR: st.ST_HELPER_LOCAL_CLEAR,
    st.ST_LOCAL_REVERSE: st.ST_HELPER_LOCAL_REVERSE,
    st.ST_LOCAL_INSERT: st.ST_HELPER_LOCAL_INSERT,
    st.ST_LOCAL_COPY: st.ST_HELPER_LOCAL_COPY,
    st.ST_LOCAL_REVERSE_PREFIX: st.ST_HELPER_LOCAL_REVERSE_PREFIX,
}
_RETURNS = {op for op in _SCALAR_OPS if _NAMES[op].startswith('ST_RET_')}
_BRANCHES = {op for op in _SCALAR_OPS if _NAMES[op].startswith('ST_BR_')}
_NO_DESTINATION = _RETURNS | _BRANCHES
_NO_DESTINATION.update((st.ST_POLL_BREAKER, st.ST_JMP, st.ST_DEOPT, st.ST_ARR_STORE,
                        st.ST_LOCAL_APPEND, st.ST_LOCAL_CLEAR, st.ST_LOCAL_REVERSE, st.ST_LOCAL_INSERT,
                        st.ST_LOCAL_COPY, st.ST_LOCAL_REVERSE_PREFIX, *_LIST_INITIALIZERS))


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
        if op == st.ST_LOCAL_COPY and b in missing:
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


def runtime_dependencies(spec, *, linked=(), copy_patch=False, private_maps=False):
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
    for item in extra[3]:
        if not isinstance(item, tuple) or len(item) != 2 or item[1] not in WRITABLE_ARRAYS:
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
                          and not (op == st.ST_CALL_HELPER and imm == st.ST_HELPER_VSET_ADD))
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
            if arrays.get(a) not in WRITABLE_ARRAYS:
                needs.add('unproven writable array')
        elif op in _LIST_MUTATORS:
            if op != st.ST_LOCAL_APPEND and not copy_patch:
                needs.add('private list method')
            if a not in owned:
                needs.add('resize of borrowed array')
            if op == st.ST_LOCAL_COPY and (b not in owned or owned.get(a) != owned.get(b) or a == b):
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
        elif op == st.ST_FSQRT and copy_patch:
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
        elif op in (st.ST_LOCAL_APPEND, st.ST_LOCAL_COPY):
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


def _pack_native_slots(args, rows, arrays, limit):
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
    for op, a, *_ in rows:
        if op == st.ST_RANGE_STEP_NEXT:
            pinned.update((a // 8, a // 8 + 1))
    mapping = {slot: i for i, slot in enumerate(sorted(pinned))}
    count = len(mapping)
    if count > limit:
        return None

    writes = st._PURE_UNARY | st._PURE_BINARY | {st.ST_CONST_I64, st.ST_CONST_F64, st.ST_ARR_LOAD, st.ST_CALL_F64_1}
    branches = _BRANCHES | {st.ST_RANGE_NEXT, st.ST_RANGE_STEP_NEXT, st.ST_SEQ_NEXT}
    terminal = _RETURNS | {st.ST_DEOPT}
    effects = branches | terminal | {st.ST_POLL_BREAKER, st.ST_JMP, st.ST_ARR_STORE}
    uses, kills, edges = [], [], []
    for pc, (op, a, b, d, imm, target) in enumerate(rows):
        # Treat conditional destinations (NEXT) and in-place updates as
        # reads too. Reject any opcode with unmodeled implicit operands.
        read = (1 << (a // 8)) | (1 << (b // 8))
        written = 0
        if op in writes:
            written = 1 << (d // 8)
        elif op in effects or (op == st.ST_CALL_HELPER and imm in (
                st.ST_HELPER_LOCAL_FILL, st.ST_HELPER_LOCAL_APPEND)):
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
    starts, ends = {}, {}
    reserved = sum(1 << slot for slot in pinned)
    for pc, before in enumerate(live):
        active = (before | kills[pc]) & ~reserved
        while active:
            slot = active.bit_length() - 1
            active ^= 1 << slot
            starts.setdefault(slot, pc)
            ends[slot] = pc
    occupied = {}
    for slot, start in starts.items():
        for physical, end in occupied.items():
            if end < start:
                break
        else:
            if count == limit:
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
    if (runtime_dependencies(closed, copy_patch=True, private_maps=standalone)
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
