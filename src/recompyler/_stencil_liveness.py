"""Liveness of closed native sequence owners in expanded Python bytecode."""


def share_checked_exit(ops, offsets):
    """Join duplicated return-local tails before inferring a result layout.

    CPython can copy the epilogue to a break before the first textual
    assignment. Keep the checked version and let the flow proof decide
    which incoming paths establish a binding. Preserve instruction indices.
    """
    if (len(ops) < 4 or ops[-1][1] != "RETURN_VALUE" or ops[-2][1] != "LOAD_FAST_CHECK"
            or offsets.get(ops[-2][0]) != len(ops) - 2):
        return ops
    result = ops
    for i, (off, op, _, name) in enumerate(ops[:-2]):
        if (op in ("LOAD_FAST", "LOAD_FAST_CHECK") and name == ops[-2][3]
                and ops[i + 1][1] == "RETURN_VALUE"):
            if result is ops:
                result = list(ops)
            result[i] = (off, "JUMP_FORWARD", 0, ops[-2][0])
    return result


def _propagate(ops, offsets, entry, transfer):
    """Join possible facts by union on normal Python control flow.

    A bit means there is a path to this instruction on which an obligation
    remains. Each transfer can clear bits and add new ones. Revisit a join
    only when it gains a fact, including through a loop backedge.
    """
    incoming = [None] * len(ops)
    incoming[0] = entry
    pending = [0]
    while pending:
        i = pending.pop()
        _, op, _, value = ops[i]
        state = transfer(i, op, value, *incoming[i])
        if state is None:
            return False
        if "JUMP" in op or op == "FOR_ITER":
            target = offsets.get(value)
            if target is None or not 0 <= target < len(ops):
                return False
            successors = (target,) if op in (
                "JUMP_FORWARD", "JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT"
            ) else (target, i + 1)
        elif op in ("RETURN_VALUE", "RAISE_VARARGS", "RERAISE"):
            continue
        else:
            successors = (i + 1,)
        for nxt in successors:
            if nxt >= len(ops):
                return False
            old = incoming[nxt]
            merged = state if old is None else (state[0] | old[0], state[1] | old[1])
            if merged != old:
                incoming[nxt] = merged
                pending.append(nxt)
    return True


def dead_before_reuse(ops, offsets, owners, bindings):
    """Reject any path that reads a previous result after its storage is reset.

    Each possible alias gets one bit. Only its actual binding kills the bit,
    including when a comprehension temporarily saves and shadows a local.
    The pass uses the whole body even for a separately lowered loop region.
    Successful native execution has no Python exception edges. Guards and
    exceptions abandon the private state and restart in Python.
    """
    reads = {}
    kills = {}
    resets = {}
    for store, owner in bindings.items():
        name = ops[store][3]
        bit = 1 << len(kills)
        reads[name] = reads.get(name, 0) | bit
        kills[store] = bit
        # A record may reference multiple allocations. A deferred stream
        # without an exact capture set still depends on every reset.
        if owner is None:
            sites = owners.values()
        elif isinstance(owner, frozenset):
            sites = (owners[key] for key in owner)
        else:
            sites = (owners[owner],)
        for site in sites:
            resets[site] = resets.get(site, 0) | bit

    def transfer(i, op, name, stale, unused):
        stale |= resets.get(i, 0)
        if (op in ("LOAD_FAST", "LOAD_FAST_CHECK", "LOAD_FAST_AND_CLEAR", "LOAD_DEREF")
                and stale & reads.get(name, 0)):
            return None
        return stale & ~kills.get(i, 0), 0

    return _propagate(ops, offsets, (0, 0), transfer)


def _immediate_cells(ops, cells):
    """Recognize straight-line closures consumed before the next store.

    LOAD_FAST at closure creation normally captures the cell object. Reading
    its value instead is safe here because neither the generator nor a
    reference to the cell survives the builtin reduction.
    """
    captured = set()
    for i, (_, op, arg, name) in enumerate(ops):
        if "JUMP" in op or op == "FOR_ITER":
            return
        if op != "MAKE_FUNCTION":
            continue
        if (i < 4 or i + 1 >= len(ops) or ops[i-1][1] != "LOAD_CONST"
                or getattr(ops[i-1][3], "co_name", None) != "<genexpr>"
                or ops[i+1][1:3] != ("SET_FUNCTION_ATTRIBUTE", 8)):
            return
        free = ops[i-1][3].co_freevars
        start = i - len(free) - 3
        if (start < 0 or ops[start][1] != "LOAD_GLOBAL"
                or ops[start][3] not in ("sum", "min", "max", "all", "any")
                or ops[i-2][1:3] != ("BUILD_TUPLE", len(free))
                or any(ops[j][1::2] != ("LOAD_FAST", key)
                       for j, key in enumerate(free, start + 1))):
            return
        j = i + 2
        while j < len(ops) and ops[j][1] in ("LOAD_FAST", "LOAD_CONST", "LOAD_DEREF",
                                              "LOAD_GLOBAL", "BINARY_OP", "CALL"):
            j += 1
        if (j + 2 >= len(ops) or ops[j][1] != "GET_ITER" or ops[j+1][1:3] != ("CALL", 0)
                or ops[j+2][1:3] != ("CALL", 1)):
            return
        captured.update(free)
    if captured != set(cells):
        return
    replace = {"LOAD_FAST": "LOAD_FAST_CHECK", "LOAD_DEREF": "LOAD_FAST_CHECK"}
    return [(off, replace.get(op, op) if type(name) is str and name in captured else op, arg, name)
            for off, op, arg, name in ops]


def stable_cells(ops, cells, parameters):
    """Use normal local storage for closed, single-binding lexical cells.

    CPython loads the cell itself with LOAD_FAST when building the closure.
    Require the binding even there. A conditional miss can restart Python
    before any output, including when the generator would have been empty.
    """
    bound = set(parameters)
    loop_limits = {}
    isolated = set()
    rows = list(ops)
    for i, (off, op, arg, name) in enumerate(ops):
        if type(name) is not str or name not in cells:
            continue
        if op == "LOAD_FAST_AND_CLEAR" and name not in bound and name not in isolated:
            # PEP 709 saves the outer binding before installing a private
            # cell for a comprehension. No outer use of this cell is allowed.
            isolated.add(name)
        elif op == "STORE_FAST" and name in isolated and off >= loop_limits.get(name, off + 1):
            continue  # restore, including the exceptional cleanup path
        elif op == "STORE_DEREF":
            if name in bound:
                return _immediate_cells(ops, cells)
            if any(o.startswith("JUMP_BACKWARD") and target <= off for _, o, _, target in ops[i:]):
                # A FOR_ITER target is assigned before every body entry.
                # Only allow reads inside that body. Stored generators in
                # loops are independently rejected by stream lifetime checks.
                if not i or ops[i - 1][1] != "FOR_ITER":
                    return None
                loop_limits[name] = ops[i - 1][3]
            if name in isolated and name not in loop_limits:
                return None
            bound.add(name)
            # Preserve the actual cell store for native dispatch.
        elif op in ("LOAD_DEREF", "LOAD_FAST"):
            if name not in bound or name in loop_limits and off >= loop_limits[name]:
                return None
            proven = name in parameters or name in loop_limits
            rows[i] = off, "LOAD_FAST" if proven else "LOAD_FAST_CHECK", arg, name
        elif op == "DELETE_DEREF":
            return _immediate_cells(ops, cells)
        elif op in ("LOAD_FAST_AND_CLEAR", "STORE_FAST", "DELETE_FAST"):
            return None
    return rows


def assignment_guards(ops, offsets, initial, private=()):
    """Map checked reads needing a runtime binding test to their local names.

    Propagate *possible absence* from function entry. Union at a join
    includes zero trips, early exits and backedges. A successful checked
    read proves a binding on its outgoing edge, just like a store.

    Track the outer binding through PEP 709 save/restore. After a clear,
    the bytecode alone cannot distinguish a restoring STORE_FAST from an
    assignment. Keep that path uncertain until a check succeeds. Lowering
    has the saved stack entries and can set flags on real assignments only.
    A checked read in an active shadow scope must be declined by lowering.
    """
    bits = {}
    for _, op, _, name in ops:
        if (op in ("LOAD_FAST_CHECK", "DELETE_FAST", "DELETE_DEREF", "DELETE_NAME", "DELETE_GLOBAL")
                or op in ("LOAD_NAME", "LOAD_GLOBAL") and name in private):
            bits.setdefault(name, 1 << len(bits))
    if not bits:
        return {}

    guards = {}

    def transfer(i, op, value, absent, saved):
        if op == "LOAD_FAST_AND_CLEAR":
            saved |= absent & bits.get(value, 0)
        elif op in ("STORE_FAST", "STORE_DEREF", "STORE_NAME", "STORE_GLOBAL"):
            bit = bits.get(value, 0)
            if not saved & bit:
                absent &= ~bit
        elif op == "LOAD_FAST_CHECK" or op in ("LOAD_NAME", "LOAD_GLOBAL") and value in private:
            bit = bits[value]
            if absent & bit:
                guards[i] = value
                absent &= ~bit
                saved &= ~bit
        elif op in ("DELETE_FAST", "DELETE_DEREF", "DELETE_NAME", "DELETE_GLOBAL"):
            bit = bits[value]
            if saved & bit:
                return None
            if absent & bit:
                guards[i] = value
            absent |= bit

        return absent, saved

    missing = sum(bit for name, bit in bits.items() if name not in initial)
    return guards if _propagate(ops, offsets, (missing, 0), transfer) else None
