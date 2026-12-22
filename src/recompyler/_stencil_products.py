"""Fixed heterogeneous containers in closed native programs.

Scalar fields have dedicated slots. References to other containers keep
the original descriptor, so shallow copies and aliases observe mutations.
No Python pointer is stored in an instruction or a persistent recipe.
"""
from . import _stencil_compile as st


SCALARS = (st.T_I64, st.T_F64, st.T_BOOL)
LISTS = st._LOCAL_ARRS + (st.T_EMPTY_LOCAL, st.T_NUMBERS)
REFERENCES = LISTS + st._READONLY_ARRS + (st.T_PRODUCT, st.T_TOKEN, st.T_NONE)
_CASTS = {"int": st.T_I64, "float": st.T_F64, "bool": st.T_BOOL}


def _helper(namespace, name):
    fn = namespace.get(name)
    if st._is_inlineable_fn(fn, st.STENCIL_MAX_CODE) and fn.__globals__ is namespace:
        return fn.__code__


def layout_hints(ops, inputs, namespace, remaining, summaries=None):
    """Find repeated bindings and possible writers in one closed body."""
    stores, rebound, helpers = set(), set(), {}
    mutations = False
    for _, op, _, name in ops:
        if op == "STORE_FAST":
            if name in stores:
                rebound.add(name)
            stores.add(name)
        elif op == "STORE_SUBSCR" or op == "LOAD_ATTR" and name in ("append", "insert"):
            mutations = True
        elif op == "LOAD_GLOBAL" and remaining > 0 and name not in helpers:
            if code := _helper(namespace, name):
                # Don't decode read-only leaves just to choose a layout.
                if (st.opcode.opmap["STORE_SUBSCR"] in code.co_code[::2]
                        or any(n in ("append", "insert") or type(namespace.get(n)) is st.FunctionType
                               for n in code.co_names)):
                    helpers[name] = code
    forwarded = summaries is not None
    if not mutations and not (helpers and (stores or forwarded)):
        return rebound, {}
    if not forwarded:
        summaries = {}

    def summarize(code, kinds):
        # Share each scalar specialization across calls in this analysis.
        # Install an empty result first to stop recursion at a cycle.
        key = code, kinds
        if key not in summaries:
            if len(summaries) >= st.STENCIL_MAX_SLOTS:
                return {}
            summaries[key] = {}
            inner = st._expand_bytecode(code)[0]
            params = dict(zip(code.co_varnames, kinds))
            _, summaries[key] = layout_hints(inner, params, namespace, remaining - 1, summaries)
        return summaries[key]

    # A helper may replace its parameter with a fresh local owner. Writes
    # to that name are not evidence about its caller's list.
    writes = numeric_writes(ops, inputs, rebound, namespace, helpers, summarize)
    if forwarded:
        writes = {p: w for p, w in writes.items() if p in inputs and p not in stores}
    return rebound, writes


def _returned_parameters(code):
    """Only direct loads of unchanged parameters can forward caller identity."""
    body = st._expand_bytecode(code)[0]
    params = code.co_varnames[:code.co_argcount]
    returned, assigned, targets = set(), set(), set()
    for i, (off, op, _, name) in enumerate(body):
        if op in ("STORE_FAST", "DELETE_FAST", "LOAD_FAST_AND_CLEAR"):
            assigned.add(name)
        elif "JUMP" in op:
            targets.add(name)
        elif op == "RETURN_VALUE":
            if off in targets or not i or body[i-1][1] != "LOAD_FAST" or body[i-1][3] not in params:
                return ()
            returned.add(body[i-1][3])
    if not returned.isdisjoint(assigned):
        return ()
    return tuple(j for j, p in enumerate(params) if p in returned)


_KINDS = {int: st.T_I64, bool: st.T_BOOL, float: st.T_F64}
_NUMERIC = SCALARS + (st.T_NUMBER,)
_EMPTY = frozenset()
_UNKNOWN = None, _EMPTY, None


def _join(left, right, memo=None):
    """Merge a single operand without enumerating combinations of arguments."""
    if left is right:
        return left
    a, owners, x = left
    b, others, y = right
    kind = a if a == b else st.T_NUMBER if a in _NUMERIC or b in _NUMERIC else None
    fields = None
    if type(x) is tuple and type(y) is tuple and len(x) == len(y):
        # Merge like-shaped rows column by column. Shared subrows form a
        # DAG, so never recursively compare or hash their full contents.
        if memo is None:
            memo = {}
        key = id(x), id(y)
        if key in memo:
            fields = memo[key]
        elif len(memo) < st.STENCIL_MAX_SLOTS:
            memo[key] = None
            fields = memo[key] = tuple(_join(l, r, memo) for l, r in zip(x, y))
    return kind, owners | others, fields


def numeric_writes(ops, inputs, rebound, namespace=None, helpers=None, summarize=None):
    """Collect layout hints for private owners, never proofs of a value's type.

    Track a suffix of the evaluation stack. Each item has a numeric kind,
    possible allocation names and, for direct calls and indexing, a producer
    instruction or a fixed group of owners. Unknown operations drop the
    suffix. No backedge is followed. Actual stores still check their operands.
    """
    locals_, returns, pending, writes = {}, {}, {}, {}
    stack = []

    def pop():
        return stack.pop() if stack else _UNKNOWN

    def record(owners, kind):
        if kind in _NUMERIC:
            for owner in owners:
                writes.setdefault(owner, set()).add(kind)

    def call(target, args, used):
        _, owners, pos = target
        if type(pos) is not int:
            return _UNKNOWN
        _, op, _, name = ops[pos]
        count = len(args)
        if op == "LOAD_ATTR":
            if (name, count) in (("append", 1), ("insert", 2)):
                record(owners, args[-1][0])
        elif op == "LOAD_GLOBAL":
            if count == 1 and name in _CASTS and (not namespace or name not in namespace):
                return _CASTS[name], _EMPTY, None
            if not namespace or not count:
                return _UNKNOWN
            writer = helpers and helpers.get(name)
            code = writer or (used and _helper(namespace, name))
            if code and code.co_argcount == count:
                if writer and any(item[1] for item in args):
                    effects = summarize(code, tuple(item[0] for item in args))
                    for param, (_, sources, _) in zip(code.co_varnames, args):
                        if kinds := effects.get(param):
                            for source in sources:
                                writes.setdefault(source, set()).update(kinds)
                if not used:
                    return _UNKNOWN
                if code not in returns:
                    returns[code] = _returned_parameters(code)
                if returns[code]:
                    first, *rest = returns[code]
                    result = args[first]
                    for j in rest:
                        result = _join(result, args[j])
                    return result
        return _UNKNOWN

    def merge(target, incoming):
        prior = pending.get(target)
        if prior is None:
            return incoming
        # Only retain the common suffix if a preceding operation lost track
        # of the stack below the current expression.
        size = min(len(prior), len(incoming))
        return [_join(prior[j], incoming[j]) for j in range(-size, 0)]

    for i, (off, op, arg, name) in enumerate(ops):
        if off in pending:
            stack = merge(off, stack) if stack else pending[off]
            del pending[off]
        if op in ("NOP", "PUSH_NULL"):
            continue
        if op in ("POP_JUMP_IF_TRUE", "POP_JUMP_IF_FALSE", "JUMP_FORWARD"):
            if op != "JUMP_FORWARD":
                pop()
            if name > off:
                pending[name] = merge(name, stack.copy())
            if op == "JUMP_FORWARD":
                stack.clear()
            continue
        item = _UNKNOWN
        if op == "LOAD_CONST":
            item = _KINDS.get(type(name)), _EMPTY, i
        elif op == "LOAD_GLOBAL":
            item = None, _EMPTY, i
        elif op in ("LOAD_FAST", "LOAD_FAST_CHECK"):
            item = locals_.get(name)
            if item is None:
                kind = inputs.get(name) if name not in rebound else None
                item = (kind, _EMPTY, None) if kind in _NUMERIC else (None, frozenset((name,)), None)
        elif op == "LOAD_ATTR":
            item = None, pop()[1], i
        elif op == "STORE_FAST":
            kind, sources, group = pop()
            if name not in rebound:
                if not sources and not kind:
                    sources = frozenset((name,))
                locals_[name] = kind, sources, group if type(group) is tuple else None
            # Two simple stores on opposite branches can bind one alias.
            # Don't propagate across an unrelated reassignment.
            elif (4 <= i < len(ops)-1 and ops[i-1][1] == "LOAD_FAST"
                  and ops[i-2][1] == "JUMP_FORWARD" and ops[i-2][3] == ops[i+1][0]
                  and ops[i-3][1] == "STORE_FAST" and ops[i-3][3] == name and ops[i-4][1] == "LOAD_FAST"):
                other = ops[i-4][3]
                owners = locals_[other][1] if other in locals_ else frozenset((other,))
                locals_[name] = None, owners | sources, None
            continue
        elif op == "STORE_SUBSCR":
            pop()
            owners = pop()[1]
            record(owners, pop()[0])
            continue
        elif op in ("BUILD_TUPLE", "BUILD_LIST", "CALL"):
            count = arg + (op == "CALL")
            if count and len(stack) >= count:
                args = stack[-count:]
                del stack[-count:]
                if op == "CALL":
                    item = call(args[0], args[1:], i + 1 < len(ops) and ops[i+1][1] != "POP_TOP")
                elif count <= st.STENCIL_MAX_FIELDS and any(
                        sources or type(group) is tuple for _, sources, group in args):
                    item = None, _EMPTY, tuple(args)
            elif count:
                stack.clear()
        elif op == "UNPACK_SEQUENCE":
            group = pop()[2]
            if type(group) is tuple and len(group) == arg and len(stack) + arg <= st.STENCIL_MAX_SLOTS:
                stack.extend(reversed(group))
            else:
                stack.clear()
            continue
        elif op in ("UNARY_NEGATIVE", "UNARY_NOT", "TO_BOOL"):
            kind = pop()[0]
            item = kind if op == "UNARY_NEGATIVE" else st.T_BOOL, _EMPTY, None
        elif op in ("BINARY_OP", "IS_OP", "COMPARE_OP"):
            right, _, pos = pop()
            left, _, group = pop()
            if op != "BINARY_OP":
                item = st.T_BOOL, _EMPTY, None
            elif arg == 26 and type(group) is tuple:
                index = ops[pos][3] if type(pos) is int and ops[pos][1] == "LOAD_CONST" else None
                if type(index) is int:
                    item = group[index] if -len(group) <= index < len(group) else _UNKNOWN
                else:
                    item = group[0]
                    for field in group[1:]:
                        item = _join(item, field)
            elif arg in st._TRUEDIV_OPS:
                item = st.T_F64, _EMPTY, None
            elif arg in (0, 5, 10) and left in _NUMERIC and right in _NUMERIC:
                kind = st.T_F64 if st.T_F64 in (left, right) else (
                    st.T_NUMBER if st.T_NUMBER in (left, right) else st.T_I64)
                item = kind, _EMPTY, None
        else:
            stack.clear()
            continue
        if len(stack) >= st.STENCIL_MAX_SLOTS:
            stack.clear()
        stack.append(item)
    return writes


class Product:
    """Each construction has distinct identity even if its fields agree."""
    __slots__ = ("mutable", "fields")

    def __init__(self, mutable, fields):
        self.mutable = mutable
        self.fields = fields


def snapshot(fields, copy_scalar):
    """Freeze evaluated numbers without copying the referenced containers."""
    result = []
    for kind, value in fields:
        if kind in SCALARS:
            value = copy_scalar(value)
            if value is None:
                return None
        elif kind == st.T_NUMBER:
            value = tuple(copy_scalar(word) for word in value)
            if None in value:
                return None
        elif kind == st.T_VTUP:
            if not all(t in SCALARS for t, _ in value):
                return None
            saved = snapshot(value, copy_scalar)
            if saved is None:
                return None
            kind, value = st.T_PRODUCT, Product(False, saved)
        elif kind not in REFERENCES:
            return None
        result.append((kind, value))
    return tuple(result)


def identity(lt, left, rt, right):
    """Prove identity only for singletons and known allocation sites."""
    if lt not in SCALARS + REFERENCES or rt not in SCALARS + REFERENCES:
        return None
    if st.T_BOOL in (lt, rt) and lt != rt:
        return False
    if st.T_NONE in (lt, rt):
        return lt == rt
    if st.T_TOKEN in (lt, rt):
        return lt == rt and left is right
    if lt in LISTS or rt in LISTS:
        return lt in LISTS and rt in LISTS and left == right
    if (lt == st.T_PRODUCT and left.mutable) or (rt == st.T_PRODUCT and right.mutable):
        return lt == rt and left is right
    # Numeric interning, folded tuple constants and shared empty tuples
    # cannot be inferred from equal bits or separate descriptor slots.
    return None


def output(kind, value, arrays, array_objects, empty_types):
    """Flatten the final observation only, after all mutations have run."""
    parts = []

    def visit(t, v, depth):
        # Bound expansion of shared subgraphs, including all-None values.
        if depth > 16 or len(parts) >= 128:
            return False
        if t in SCALARS:
            parts.append((t, v, 0))
        elif t == st.T_NUMBER:
            raw, tag = v
            parts.extend(((t, raw, 0), (st.T_I64, tag, 0)))
        elif t == st.T_NONE:
            parts.append("None")
        elif t in LISTS + st._READONLY_ARRS:
            if t == st.T_EMPTY_LOCAL:
                t = empty_types.get(v, st.T_I64_ARR_LOCAL)
            if t == st.T_NUMBERS:
                if (v, st.ST_ARG_I64_SEQ_RW) not in arrays:
                    return False
                parts.append((t, v, 0))
                return True
            layout = st.ST_ARG_F64_SEQ_RW if t in st._F64_ARRS else st.ST_ARG_I64_SEQ_RW
            if t not in st._ALL_ARRS or v in array_objects or (v, layout) not in arrays:
                return False
            parts.append((t, v, 0))
        elif t == st.T_PRODUCT:
            parts.append("[" if v.mutable else "(")
            for i, field in enumerate(v.fields):
                if i:
                    parts.append(", ")
                if not visit(*field, depth + 1):
                    return False
            parts.append("]" if v.mutable else ",)" if len(v.fields) == 1 else ")")
        else:
            return False
        return True

    return tuple(parts) if visit(kind, value, 0) else None


def capture(args, save, truth, arrays, array_objects, empty_types):
    """Freeze a print after all arguments, including mutating calls, ran."""
    if not args or args[0][0] != st.T_CONST_VSTR:
        return None
    parts = []
    for i, (kind, value) in enumerate(args[1:]):
        if i:
            parts.append(args[0][1])
        if kind == st.T_PRINT_PARTS:
            parts.extend(value)
            continue
        if kind == st.T_CONST_VSTR:
            parts.append(value)
            continue
        if kind == st.T_CMP:
            kind, value = truth(kind, value)
            if value is None:
                return None
        if kind == st.T_HEX_VALUE:
            saved = save(st.T_F64, value)
            if saved is None:
                return None
            parts.append((st.T_F64, saved, st._PRINT_FLOAT_HEX))
            continue
        if kind == st.T_VTUP:
            kind, value = st.T_PRODUCT, Product(False, value)
        fields = output(kind, value, arrays, array_objects, empty_types)
        if not fields:
            return None
        for item in fields:
            if isinstance(item, str):
                parts.append(item)
                continue
            typ, src, precision = item
            saved = save(st.T_I64 if typ == st.T_NUMBER else typ, src)
            if saved is None:
                return None
            parts.append((typ, saved, precision))
    return tuple(parts)
