"""Prove a counted wrapper can inline one scalar buffer update per element.

The caller still emits both loops and owns the transactional buffer guards.
Reordering them requires a separate proof over the resulting slot program.
"""
from . import _stencil_compile as st


def _counted_loop(code, ops):
    """Split a single range loop with a normal exit and no other effects."""
    rows = [row for row in ops if row[1] != "NOP"]
    head = next((i for i, row in enumerate(rows) if row[1] == "FOR_ITER"), None)
    if head is None:
        return None
    match rows[:head]:
        case [(_, "LOAD_GLOBAL", _, "range"), *bounds, (_, "CALL", argc, _), (_, "GET_ITER", _, _)]:
            if argc not in (1, 2):
                return None
        case _:
            return None
    match rows[head:]:
        case [(pc, "FOR_ITER", _, end), (_, "STORE_FAST", _, index), *body,
              (back, "JUMP_BACKWARD", _, target), (pop, "POP_ITER", _, _),
              (_, "LOAD_CONST", _, None), (_, "RETURN_VALUE", _, _)]:
            if (target == pc and back < end <= pop
                    and index not in code.co_varnames[:code.co_argcount]):
                return bounds, argc, index, body
    return None


def _update_kinds(code, ops):
    """Track argument, induction variable and scalar provenance for one iteration."""
    loop = _counted_loop(code, ops)
    if loop is None:
        return None
    bounds, argc, index, body = loop
    if argc == 2:
        if not bounds or bounds[0][1] != "LOAD_CONST" or type(bounds[0][3]) is not int or bounds[0][3] < 0:
            return None
        bounds = bounds[1:]
    params = code.co_varnames[:code.co_argcount]
    match bounds:
        case [(_, "LOAD_GLOBAL", _, "len"), (_, "LOAD_FAST", _, source), (_, "CALL", 1, _)] if source in params:
            buffers = {source}
        case _:
            return None
    if not body or body[-1][1] != "STORE_SUBSCR":
        return None

    # Only direct buffer parameters may be subscripted. A copied index
    # retains its identity, arithmetic (even i + 0) loses it.
    induction, scalar = object(), object()
    values = {p: p for p in params}
    values[index] = induction
    stack = []
    numeric = set()
    integer_ops = float_ops = False
    for _, op, arg, value in body[:-1]:
        if op == "LOAD_FAST" and value in values:
            stack.append(values[value])
        elif op == "LOAD_CONST" and type(value) in (int, float):
            float_ops |= type(value) is float
            stack.append(scalar)
        elif op == "STORE_FAST" and len(stack) == 1 and value not in params and value != index:
            # No live stack reference to a local may outlast its assignment.
            item = stack.pop()
            numeric.add(item)
            values[value] = induction if item is induction else scalar
        elif op == "COPY" and 1 <= arg <= len(stack):
            stack.append(stack[-arg])
        elif op == "SWAP" and 2 <= arg <= len(stack):
            stack[-1], stack[-arg] = stack[-arg], stack[-1]
        elif op == "UNARY_NEGATIVE" and stack:
            numeric.add(stack.pop())
            stack.append(scalar)
        elif op == "BINARY_OP" and len(stack) >= 2:
            right, left = stack.pop(), stack.pop()
            if arg == 26:
                if right is not induction or left not in params:
                    return None
                buffers.add(left)
            elif arg in st._I_BINOPS or arg in st._F_BINOPS or arg == 8:
                numeric.update((left, right))
                integer_ops |= arg in st._INT_ONLY_OPS
                float_ops |= arg in st._TRUEDIV_OPS or arg == 8
            else:
                return None
            stack.append(scalar)
        else:
            return None
    if len(stack) != 3:
        return None
    result, target, subscript = stack
    if subscript is not induction or target not in params:
        return None
    numeric.add(result)
    buffers.add(target)
    if not buffers.isdisjoint(numeric):
        return None

    # As in static inference, prefer doubles unless integer operations
    # constrain the inputs. The adapter checks every actual type and format.
    if integer_ops and not float_ops:
        number, read, write = st.ST_ARG_I64, st.ST_ARG_I64_SEQ_RO, st.ST_ARG_I64_SEQ_RW
    else:
        number, read, write = st.ST_ARG_F64, st.ST_ARG_F64_SEQ_RO, st.ST_ARG_F64_SEQ_RW
    return [write if p == target else read if p in buffers else number for p in params]


def batch_update(fn, ops):
    """Return caller argument kinds and guarded helper code, or decline."""
    code = fn.__code__
    if not st._supports_reordering():
        return None
    loop = _counted_loop(code, ops)
    if loop is None:
        return None
    bounds, argc, _, body = loop
    if len(bounds) != argc:
        return None
    match body:
        case [(_, "LOAD_GLOBAL", _, name), *actual, (_, "CALL", nargs, _), (_, "POP_TOP", _, _)]:
            helper = fn.__globals__.get(name)
        case _:
            return None
    if (not st._is_inlineable_fn(helper) or helper is fn or helper.__globals__ is not fn.__globals__
            or helper.__builtins__ is not fn.__builtins__ or nargs != len(actual)
            or helper.__code__.co_argcount != nargs):
        return None
    child = helper.__code__
    kinds = _update_kinds(child, st._expand_bytecode(child)[0])
    if kinds is None:
        return None

    args = code.co_varnames[:code.co_argcount]
    bound = {}
    for (_, op, _, value), kind in zip(bounds + actual, [st.ST_ARG_I64] * argc + kinds):
        if op == "LOAD_FAST" and value in args and value not in bound:
            bound[value] = kind
        elif op != "LOAD_CONST" or not (
                (kind == st.ST_ARG_I64 and type(value) is int) or
                (kind == st.ST_ARG_F64 and type(value) is float)):
            return None
    if len(bound) != len(args):
        return None
    return [bound[name] for name in args], child


def can_share_update(fn, helper, ops, actual, kinds):
    """Inline a numeric helper on the caller's private buffer shadows.

    Both bodies keep Python order. The ordinary write guards reject lists
    and overlapping storage. Only guarded range/len calls can occur inside.
    """
    if (not st._supports_reordering() or helper.__builtins__ is not fn.__builtins__
            or helper.__defaults__ or helper.__kwdefaults__
            or any(t not in (st.T_I64, st.T_F64, st.T_BOOL, st.T_I64_ARR_RO,
                             st.T_F64_ARR_RO, st.T_I64_ARR_RW, st.T_F64_ARR_RW)
                   for t, _ in actual)
            or any(k not in (st.ST_ARG_I64, st.ST_ARG_F64, st.ST_ARG_I64_SEQ_RO,
                             st.ST_ARG_F64_SEQ_RO, st.ST_ARG_I64_SEQ_RW,
                             st.ST_ARG_F64_SEQ_RW) for k in kinds)):
        return False
    params = helper.__code__.co_varnames[:len(actual)]
    for i, (_, op, argc, name) in enumerate(ops):
        if op in ("STORE_ATTR", "CALL_KW", "CALL_FUNCTION_EX", "LOAD_ATTR"):
            return False
        if op in ("STORE_FAST", "DELETE_FAST", "LOAD_FAST_AND_CLEAR") and name in params:
            return False
        if op == "CALL" and st._stack_origin(ops, i, argc + 1, global_callee=True) not in ("range", "len"):
            return False
    return True
