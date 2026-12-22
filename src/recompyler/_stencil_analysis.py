"""Binding-independent facts for Tier-0 function bodies and their lexical children.

Keep live objects, type selection and lowering in the caller. Regional entry
selection can use _stencil_ops alone without importing this analysis.
"""
from ._native_discovery import _may_scan_iterable
from ._stencil_ops import (
    ST_ARG_DICT, ST_ARG_PY_LIST, ST_ARG_PYOBJ, ST_ARG_REF_SEQ_RO, ST_ARG_I64_ROWS,
    ST_ARG_F64_SEQ_RW, ST_ARG_I64_SEQ_RW, ST_ARG_OBJ_F64_LIST,
    STENCIL_MAX_FIELDS, _INT_ONLY_OPS, _TRUEDIV_OPS, _expand_bytecode, _range_inputs, _stack_origin,
)

_SHADOW_INPUTS = (ST_ARG_F64_SEQ_RW, ST_ARG_I64_SEQ_RW, ST_ARG_OBJ_F64_LIST)
_MUTABLE_INPUTS = _SHADOW_INPUTS + (ST_ARG_DICT, ST_ARG_PY_LIST)

CodeType = type(_expand_bytecode.__code__)


def _source_closure(outputs, sources):
    """Walk the supplied value dependencies backwards across joins and cycles.

    Identity analyses supply only object transfers. Representation analyses
    can also follow arithmetic operands without asserting object identity.
    """
    seen = set()
    pending = list(outputs)
    while pending:
        value = pending.pop()
        if value not in seen:
            seen.add(value)
            pending.extend(sources.get(value, ()))
    return seen


_FLOAT_FUNCTIONS = frozenset(("sqrt", "exp", "sin", "cos", "log", "fabs", "floor", "ceil",
                              "trunc", "atan2"))


def _indexed_tables(ops):
    """Find fixed local literals whose only consumers are direct reads."""
    literals = {ops[i+1][3]: i for i, (_, op, size, _) in enumerate(ops[:-1])
                if op in ("BUILD_LIST", "BUILD_TUPLE") and 1 < size <= STENCIL_MAX_FIELDS
                and ops[i+1][1] == "STORE_FAST"}
    reads = set()
    for i, (_, op, _, name) in enumerate(ops):
        if type(name) is not str or name not in literals:
            continue
        site = literals[name]
        if i == site + 1:
            continue
        if (i > site and op in ("LOAD_FAST", "LOAD_FAST_CHECK") and i + 2 < len(ops)
                and ops[i+1][1] in ("LOAD_FAST", "LOAD_FAST_CHECK", "LOAD_CONST")
                and ops[i+2][1:3] == ("BINARY_OP", 26)):
            reads.add(site)
        else:
            del literals[name]
    return reads.intersection(literals.values())


class _BodyAnalysis:
    """Facts valid for every representation of one decoded function body.

    Record potentially observable operations here. Whether an object aliases
    another argument or a write can be buffered still depends on live inputs.
    """
    __slots__ = ("ops", "offsets", "ret_pc", "kinds", "attributes", "globals",
                 "reassigned", "unused", "heap_writes", "small_list", "slices",
                 "loop", "usage", "raise_exits", "children", "float_context", "int_ops",
                 "byte_literals", "methods", "arithmetic", "subscripts", "indexed_tables", "_locals", "_resume")

    def __init__(self, code, ops, offsets, ret_pc):
        self.ops, self.offsets, self.ret_pc = ops, offsets, ret_pc
        kinds, attrs, globals_used, reassigned = set(), set(), set(), set()
        unused = set(code.co_varnames[:code.co_argcount])
        unused.difference_update(code.co_cellvars)
        small_list = slices = byte_literals = arithmetic = int_ops = methods = False
        float_math = False
        subscripts = 0
        for _, op, arg, name in ops:
            kinds.add(op)
            if unused and type(name) is str:
                unused.discard(name)
            if op == "LOAD_ATTR":
                attrs.add(name)
                if arg & 1 and name != "append":
                    methods = True
            elif op == "BINARY_OP":
                if arg == 26:
                    subscripts += 1
                else:
                    arithmetic = True
                if arg in _TRUEDIV_OPS or arg == 8:
                    float_math = True
                elif arg in _INT_ONLY_OPS:
                    int_ops = True
            elif op == "LOAD_GLOBAL":
                globals_used.add(name)
            elif op in ("STORE_FAST", "DELETE_FAST", "LOAD_FAST_AND_CLEAR"):
                reassigned.add(name)
            elif op == "BUILD_LIST" and arg in (0, 1):
                small_list = True
            elif op == "LOAD_CONST":
                slices |= type(name) is slice
                byte_literals |= type(name) is bytes
        self.methods, self.arithmetic = methods, arithmetic
        self.int_ops, self.byte_literals = int_ops, byte_literals
        self.float_context = (float_math or "is_integer" in attrs
                              or not _FLOAT_FUNCTIONS.isdisjoint(globals_used)
                              or not _FLOAT_FUNCTIONS.isdisjoint(attrs)
                              or any(type(c) is float for c in code.co_consts))
        self.kinds, self.attributes, self.globals = kinds, attrs, globals_used
        self.reassigned, self.unused = reassigned, unused
        self.heap_writes = "STORE_SUBSCR" in kinds or "STORE_ATTR" in kinds
        self.small_list = small_list
        self.slices = slices or "STORE_SLICE" in kinds
        self.indexed_tables = (_indexed_tables(ops) if subscripts and
                               not kinds.isdisjoint(("BUILD_LIST", "BUILD_TUPLE")) else ())
        self.loop = (not kinds.isdisjoint(("FOR_ITER", "JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT",
                                           "MAKE_FUNCTION"))
                     or bool(self.indexed_tables)
                     or len(ops) > 3 and ops[2][1] == "UNPACK_SEQUENCE" and "BINARY_OP" in kinds
                     or code.co_name in attrs or bool(code.co_name) and code.co_name in globals_used
                     or _may_scan_iterable(code, globals_used))
        self.raise_exits = _raise_exits(ops) if "RAISE_VARARGS" in kinds else ()
        self.subscripts = subscripts
        self.usage = self.children = self._resume = self._locals = None

    def range_parameters(self, code):
        """Only the original scalar arguments can constrain all layouts."""
        if "range" not in self.globals or code.co_cellvars or not code.co_argcount:
            return ()
        params = code.co_varnames[:code.co_argcount]
        return {params.index(name) for i, row in enumerate(self.ops) if row[1] == "CALL"
                for _, op, _, name in _range_inputs(self.ops, i)
                if op == "LOAD_FAST" and name in params and name not in self.reassigned}

    def local_uses(self):
        if self._locals is None:
            self._locals = _LocalUses(self.ops)
        return self._locals

    def caller_writes(self, kinds, names, *, references=False, layouts=0):
        """Return visible write indices, or None for incompatible owners.

        Disjointness of distinct Python arguments is never assumed. Partial
        resume can expose container writes but cannot commit shadow storage.
        """
        if references:
            # Rebinding a last reference can invoke __del__ during a traversal.
            if (self.heap_writes or not self.reassigned.isdisjoint(names)
                    or any(k not in (ST_ARG_REF_SEQ_RO, ST_ARG_PYOBJ) for k in kinds)):
                return None
            return ()
        if layouts > 1 and "STORE_ATTR" in self.kinds:
            return None
        if ST_ARG_I64_ROWS in kinds and any(k in _MUTABLE_INPUTS for k in kinds):
            return None
        if ST_ARG_DICT not in kinds and ST_ARG_PY_LIST not in kinds:
            return ()
        subscript = "STORE_SUBSCR" in self.kinds
        append = "append" in self.attributes
        visible = tuple(i for i, k in enumerate(kinds)
                        if (k == ST_ARG_DICT and subscript)
                        or (k == ST_ARG_PY_LIST and (subscript or append)))
        if visible and any(k in _SHADOW_INPUTS for k in kinds):
            return None
        return visible

    def nested(self, code):
        # Only lexical constants live as long as this body. Rebound helpers
        # and methods must be resolved anew for each compilation.
        if self.children is None:
            codes = []
            _collect_genexpr_codes(code, codes)
            self.children = tuple((c, _BodyAnalysis(c, *_expand_bytecode(
                c, is_genexpr=bool(c.co_flags & 0x20)))) for c in codes)
        return self.children

    def inline(self, code, *, is_genexpr=False):
        if self.children:
            for child, body in self.children:
                if child is code and is_genexpr == bool(code.co_flags & 0x20):
                    return body.ops, body.offsets, body.ret_pc
        return _expand_bytecode(code, is_genexpr=is_genexpr)

    def resume_pc(self, i):
        # Split halves of a paired instruction cannot resume independently.
        if i < 0 or i >= len(self.ops) or (i and self.ops[i][0] == self.ops[i-1][0]):
            return None
        if self._resume is None:
            # Offset insertion order includes EXTENDED_ARG prefixes first.
            self._resume = {}
            for off, index in self.offsets.items():
                self._resume.setdefault(index, off)
        return self._resume.get(i)


def _slice_assignment(ops, i, *, prefix=False):
    """Defer a private slice through a local target with pure bounds only."""
    if i+2 >= len(ops) or ops[i][1] != "LOAD_FAST":
        return False
    lower = ops[i+1]
    if lower[1] == "LOAD_CONST" and type(lower[3]) is slice and ops[i+2][1] == "STORE_SUBSCR":
        return lower[3].step is None and (not prefix or lower[3].start is None)
    if (i+3 >= len(ops) or lower[1] not in ("LOAD_FAST", "LOAD_CONST")
            or (prefix and (lower[1] != "LOAD_CONST" or lower[3] is not None))
            or ops[i+2][1] not in ("LOAD_FAST", "LOAD_CONST")):
        return False
    return ops[i+3][1] == "STORE_SLICE" or (
        i+5 < len(ops) and ops[i+3][1] in ("LOAD_FAST", "LOAD_CONST")
        and ops[i+4][1:3] in (("BINARY_OP", 0), ("BINARY_OP", 10))
        and ops[i+5][1] == "STORE_SLICE")


class _LocalUses:
    """Classify local storage once for every lowering of this exact body.

    A mapping can stay virtual only when its handle stays private. A copied
    list has a stricter rule: no use may retain the previous allocation.
    Parameter layouts and live Python objects never enter this summary.
    """
    __slots__ = ("ops", "private_maps", "iterated", "rows", "writes", "_uses", "_reusable")

    def __init__(self, ops):
        self.ops = ops
        created, escaped, iterated = set(), set(), set()
        indexed, projections, rows, writes = set(), [], set(), set()
        uses = {}
        n = len(ops)
        for i, (_, op, arg, name) in enumerate(ops):
            if type(name) is str and op != "STORE_FAST":
                uses.setdefault(name, []).append(i)
            if op == "STORE_FAST" and i:
                prev = ops[i-1]
                if (prev[1] == "BUILD_MAP" or
                        (prev[1:3] == ("CALL", 0) and i >= 2 and ops[i-2][1] == "LOAD_GLOBAL"
                         and ops[i-2][3] in ("dict", "set"))):
                    created.add(name)
            elif op == "LOAD_FAST" and i + 1 < n:
                _, nxt, argc, _ = ops[i+1]
                if nxt == "GET_ITER":
                    iterated.add(name)
                elif nxt in ("RETURN_VALUE", "STORE_FAST", "BUILD_TUPLE", "BUILD_LIST"):
                    escaped.add(name)
                elif nxt in ("CALL", "CALL_KW"):
                    if not (argc == 1 and i and ops[i-1][1] == "LOAD_GLOBAL" and ops[i-1][3] == "len"):
                        escaped.add(name)
                elif (nxt == "STORE_SUBSCR" and i >= 2 and ops[i-2][1] == "LOAD_FAST"
                      and ops[i-2][3] != name):
                    escaped.add(name)
            elif i >= 2 and ops[i-2][1] == "LOAD_FAST":
                base = ops[i-2][3]
                if op == "STORE_SUBSCR":
                    writes.add(base)
                elif op == "BINARY_OP" and arg == 26:
                    indexed.add(base)
                    if i+1 < n and ops[i+1][1] == "STORE_FAST":
                        projections.append((base, ops[i+1][3]))
                    if i+2 < n and ops[i+2][1:3] == ("BINARY_OP", 26):
                        rows.add(base)
        rows.update(base for base, row in projections if row in indexed)
        self.rows, self.writes = rows, writes
        self.iterated = iterated
        self.private_maps = created - escaped
        if len(self.private_maps) > 4:
            self.private_maps.clear()
        self._uses, self._reusable = uses, {}

    def repeated_traversals(self, name, store):
        """A private result can be packed for multiple read-only consumers."""
        positions = self._uses.get(name, ())
        if len(positions) < 2:
            return False
        ops = self.ops
        for i in positions:
            if i <= store or ops[i][1] != "LOAD_FAST" or i + 1 == len(ops):
                return False
            if ops[i+1][1] != "GET_ITER" and not (
                    ops[i+1][1:3] == ("CALL", 1) and ops[i-1][1] == "LOAD_GLOBAL"
                    and ops[i-1][3] in ("sum", "min", "max", "len")):
                return False
        return not any(op == "STORE_FAST" and arg == name for _, op, _, arg in ops[store+1:])

    def reusable_copy(self, name):
        if name not in self._reusable:
            self._reusable[name] = all(_copy_use(self.ops, i) for i in self._uses.get(name, ()))
        return self._reusable[name]


def _copy_use(ops, i):
    if (ops[i][1] != "LOAD_FAST" or i + 2 >= len(ops)
            or ops[i+1][1] not in ("LOAD_FAST", "LOAD_CONST")):
        return False
    return (ops[i+2][1:3] == ("BINARY_OP", 26) or ops[i+2][1] == "STORE_SUBSCR"
            or (i + 5 < len(ops) and ops[i+2][1] == "LOAD_CONST" and ops[i+2][3] is None
                and ops[i+4][1] == "BUILD_SLICE" and ops[i+5][1:3] == ("BINARY_OP", 26))
            or _slice_assignment(ops, i, prefix=True))


def _raise_exits(ops):
    """Find conditional fall-through blocks ending in an explicit raise."""
    if not any(op == "RAISE_VARARGS" for _, op, _, _ in ops):
        return ()
    exits = set()
    start = None
    for i, (_, op, _, target) in enumerate(ops):
        if (op == "RAISE_VARARGS" and start is not None and i + 1 < len(ops)
                and ops[start - 1][3] == ops[i + 1][0]):
            exits.add(start)
        if op.startswith("POP_JUMP"):
            start = i + 1
        elif "JUMP" in op or op in ("RETURN_VALUE", "FOR_ITER", "RAISE_VARARGS"):
            start = None
    return exits


def _collect_genexpr_codes(code, out, depth=0):
    if depth > 4:
        return
    for c in code.co_consts:
        if type(c) is CodeType and (
            ((c.co_flags & 0x20) and c.co_name == "<genexpr>")
            or (not (c.co_flags & 0x2AC) and c.co_name == "<lambda>")
        ):
            out.append(c)
            _collect_genexpr_codes(c, out, depth + 1)


def _analyze_usage(code, body, *, trace_stores=False):
    """Statically analyze parameter usage: subscripted, mutated, iterated, object fields, scalar hints."""
    ops = body.ops
    nargs = code.co_argcount
    arg_names = set(code.co_varnames[:nargs])
    subscr_read = set()
    subscr_write = set()
    iterated = set()
    int_args = set()
    float_hint_args = set()
    set_args = set()
    callable_args = set()
    pyobj_list_args = set()
    str_args = set()
    type_args = set()
    dict_args = set()
    py_list_args = set()
    pyobj_elem_candidates = set()
    keyed_reads = []
    numeric_vars = set()
    int_seq_args = set()
    obj_vars = {}   # local_name -> source_arg_name
    obj_fields = {} # source_arg_name -> set of field names

    children = body.nested(code)
    has_float_context = body.float_context
    has_int_elem_ops = body.int_ops
    uses_ord = "ord" in body.globals
    for _, child in children:
        has_float_context |= child.float_context
        has_int_elem_ops |= child.int_ops
        uses_ord |= "ord" in child.globals

    # Map <genexpr> code objects to their outer iterated argument when visible.
    gen_iter_arg = {}
    n = len(ops)
    for i, (_, op, arg, argval) in enumerate(ops):
        if op == "GET_ITER" and i > 0 and ops[i - 1][1] == "LOAD_FAST" and ops[i - 1][3] in arg_names:
            src_arg = ops[i - 1][3]
            iterated.add(src_arg)
            # Direct `for v in seq:`
            if i + 2 < n and ops[i + 1][1] == "FOR_ITER" and ops[i + 2][1] == "STORE_FAST":
                obj_vars[ops[i + 2][3]] = src_arg
            # Generator expression: LOAD_CONST <gen>; MAKE_FUNCTION; [SET_FUNC_ATTR]; LOAD_FAST a; GET_ITER; CALL 0
            for back in (2, 3):
                if i - back >= 1 and ops[i - back][1] == "MAKE_FUNCTION" and ops[i - back - 1][1] == "LOAD_CONST":
                    gc = ops[i - back - 1][3]
                    if type(gc) is CodeType:
                        gen_iter_arg[gc] = src_arg
        elif op == "BINARY_SLICE" and i >= 3 and ops[i - 3][1] == "LOAD_FAST" and ops[i - 3][3] in arg_names:
            subscr_read.add(ops[i - 3][3])
        elif (op == "BINARY_OP" and arg == 26 and i >= 2
              and ops[i - 2][1] == "LOAD_FAST" and ops[i - 2][3] in arg_names
              and ops[i - 1][1] == "LOAD_CONST" and type(ops[i - 1][3]) is slice):
            subscr_read.add(ops[i - 2][3])

        elif op == "LOAD_ATTR" and argval in ("keys", "values", "items"):
            if i > 0 and ops[i - 1][1] == "LOAD_FAST" and ops[i - 1][3] in arg_names:
                dict_args.add(ops[i - 1][3])
        elif op == "LOAD_ATTR" and argval in ("strip", "lstrip", "rstrip", "lower", "upper",
                                              "startswith", "endswith", "find", "count", "split"):
            if i > 0 and ops[i - 1][1] == "LOAD_FAST":
                prev_nm = ops[i - 1][3]
                if prev_nm in obj_vars:
                    pyobj_list_args.add(obj_vars[prev_nm])
                elif prev_nm in arg_names:
                    str_args.add(prev_nm)
        elif op in ("POP_JUMP_IF_FALSE", "POP_JUMP_IF_TRUE") and i >= 2:
            if ops[i - 1][1] == "NOP" and ops[i - 2][1] == "LOAD_FAST" and ops[i - 2][3] in obj_vars:
                pyobj_list_args.add(obj_vars[ops[i - 2][3]])
        elif op == "CONTAINS_OP":
            if i >= 2 and ops[i - 2][1] == "LOAD_FAST" and ops[i - 2][3] in obj_vars:
                pyobj_elem_candidates.add(ops[i - 2][3])
                if ops[i - 1][1] == "LOAD_FAST" and ops[i - 1][3] in arg_names:
                    dict_args.add(ops[i - 1][3])
            elif i > 0 and ops[i - 1][1] == "LOAD_FAST" and ops[i - 1][3] in arg_names:
                set_args.add(ops[i - 1][3])

        elif op == "PUSH_NULL":
            if i > 0 and ops[i - 1][1] == "LOAD_FAST" and ops[i - 1][3] in arg_names:
                callable_args.add(ops[i - 1][3])

        elif op == "CALL" and argval in (1, 2, 3):
            if i >= argval + 1 and ops[i - argval - 1][1] == "LOAD_ATTR" and ops[i - argval - 1][3] in ("get", "append", "add"):
                _m_attr = ops[i - argval - 1][3]
                for k in range(1, argval + 1):
                    if ops[i - k][1] == "LOAD_FAST" and ops[i - k][3] in obj_vars:
                        _anm = ops[i - k][3]
                        pyobj_elem_candidates.add(_anm)
                        if (_m_attr == "get" and k == argval) or _m_attr == "add":
                            int_seq_args.add(obj_vars[_anm])
            if i >= argval + 1 and ops[i - argval - 1][1] == "LOAD_GLOBAL":
                gname = ops[i - argval - 1][3]
                if gname == "range":
                    for k in range(1, argval + 1):
                        if ops[i - k][1] == "LOAD_FAST" and ops[i - k][3] in arg_names:
                            int_args.add(ops[i - k][3])
                elif gname == "isinstance" and argval == 2:
                    if ops[i - 2][1] == "LOAD_FAST":
                        src_arg = obj_vars.get(ops[i - 2][3])
                        if src_arg is not None:
                            pyobj_list_args.add(src_arg)
                    if ops[i - 1][1] == "LOAD_FAST" and ops[i - 1][3] in arg_names:
                        type_args.add(ops[i - 1][3])
                elif gname in ("sqrt", "exp", "sin", "cos", "log") and argval == 1:
                    if ops[i - 1][1] == "LOAD_FAST" and ops[i - 1][3] in arg_names:
                        float_hint_args.add(ops[i - 1][3])
                elif gname in ("min", "max") and argval > 1:
                    # Positional extrema compare individual operands. A
                    # floating literal suggests a guarded scalar signature.
                    operands = ops[i - argval:i]
                    if any(op == "LOAD_CONST" and type(value) is float for _, op, _, value in operands):
                        float_hint_args.update(value for _, op, _, value in operands
                                               if op == "LOAD_FAST" and value in arg_names)
                elif gname in ("sum", "max", "min", "any", "all"):
                    if ops[i - argval][1] == "LOAD_FAST" and ops[i - argval][3] in arg_names:
                        iterated.add(ops[i - argval][3])
                elif gname == "zip":
                    for k in range(1, argval + 1):
                        if ops[i - k][1] == "LOAD_FAST" and ops[i - k][3] in arg_names:
                            iterated.add(ops[i - k][3])
                elif gname == "enumerate":
                    if ops[i - argval][1] == "LOAD_FAST" and ops[i - argval][3] in arg_names:
                        iterated.add(ops[i - argval][3])
                    if argval == 2 and ops[i - 1][1] == "LOAD_FAST" and ops[i - 1][3] in arg_names:
                        int_args.add(ops[i - 1][3])
                elif gname in ("map", "filter") and argval == 2:
                    if ops[i - 1][1] == "LOAD_FAST" and ops[i - 1][3] in arg_names:
                        iterated.add(ops[i - 1][3])
            elif i >= 1 and ops[i - 1][1] == "LOAD_FAST" and ops[i - 1][3] in arg_names:
                # e.g. map(lambda ..., a) / filter(lambda ..., a) where lambda spans multiple ops before arg
                for back in range(2, min(i + 1, 10)):
                    if ops[i - back][1] == "LOAD_GLOBAL" and ops[i - back][3] in ("map", "filter"):
                        iterated.add(ops[i - 1][3])
                        break

        elif op == "BINARY_OP" and arg == 26:  # []
            seq_nm = None
            if i and ops[i-1][1] == "LOAD_FAST" and ops[i-1][3] in arg_names:
                int_args.add(ops[i-1][3])
            if i >= 2 and ops[i - 2][1] == "LOAD_FAST" and ops[i - 2][3] in arg_names:
                seq_nm = ops[i - 2][3]
            elif i >= 4 and ops[i - 4][1] == "LOAD_FAST" and ops[i - 4][3] in arg_names and ops[i - 1][1] == "BINARY_OP":
                seq_nm = ops[i - 4][3]
            if seq_nm is not None:
                subscr_read.add(seq_nm)
                if ops[i-1][1] == "LOAD_FAST" and ops[i-1][3] in obj_vars:
                    keyed_reads.append((seq_nm, ops[i-1][3]))
                if i + 1 < n and ops[i + 1][1] == "STORE_FAST":
                    obj_vars[ops[i + 1][3]] = seq_nm

        elif op == "STORE_SUBSCR":
            if trace_stores:
                owner = _stack_origin(ops, i, 2)
                if owner in arg_names:
                    subscr_write.add(owner)
                    index = _stack_origin(ops, i, 1)
                    if index in arg_names:
                        int_args.add(index)
            if i >= 2 and ops[i - 2][1] == "LOAD_FAST":
                target_nm = ops[i - 2][3]
                idx_is_obj = (ops[i - 1][1] == "LOAD_FAST" and ops[i - 1][3] in obj_vars)
                if idx_is_obj:
                    pyobj_elem_candidates.add(ops[i - 1][3])
                    if target_nm in arg_names:
                        dict_args.add(target_nm)
                elif target_nm in arg_names:
                    subscr_write.add(target_nm)

        elif op in ("LOAD_ATTR", "STORE_ATTR") and i > 0 and ops[i - 1][1] == "LOAD_FAST":
            v = ops[i - 1][3]
            if op == "LOAD_ATTR" and v in arg_names:
                if argval == "append":
                    py_list_args.add(v)
                elif argval == "get":
                    dict_args.add(v)
            src_arg = obj_vars.get(v)
            if src_arg is not None:
                obj_fields.setdefault(src_arg, set()).add(argval)

        elif op in ("BINARY_OP", "COMPARE_OP"):
            # For an immediately preceding subscript, the previous LOAD_FAST
            # supplied its key, not an arithmetic operand.
            operands = (1,) if i and ops[i-1][1:3] == ("BINARY_OP", 26) else (1, 2)
            if op == "BINARY_OP" and arg != 26:
                for k in operands:
                    if i >= k and ops[i - k][1] == "LOAD_FAST":
                        numeric_vars.add(ops[i - k][3])
                if arg in _INT_ONLY_OPS:
                    for k in (1, 2):
                        if i >= k and ops[i - k][1] == "LOAD_FAST" and ops[i - k][3] in arg_names:
                            int_args.add(ops[i - k][3])
            elif op == "COMPARE_OP":
                for k in operands:
                    if i >= k and ops[i - k][1] == "LOAD_FAST":
                        numeric_vars.add(ops[i - k][3])

    for v in pyobj_elem_candidates:
        if v not in numeric_vars:
            src_arg = obj_vars.get(v)
            if src_arg is not None and src_arg not in obj_fields:
                pyobj_list_args.add(src_arg)

    # A key already used in a membership test or mapping write may
    # index other mappings too. Leave ordinary integer gathers alone.
    for mapping, key in keyed_reads:
        if key in pyobj_elem_candidates and obj_vars.get(key) in pyobj_list_args:
            dict_args.add(mapping)

    # Inspect child <genexpr> code objects for captured arg usage (nested loops, int ops, obj attrs).
    for gc, child in children:
        cops = child.ops
        g_obj_vars = {}
        gn = len(cops)
        src_dot0 = gen_iter_arg.get(gc)
        for i, (_, op, arg, argval) in enumerate(cops):
            if op == "GET_ITER" and i > 0 and cops[i - 1][1] == "LOAD_DEREF" and cops[i - 1][3] in arg_names:
                src_arg = cops[i - 1][3]
                iterated.add(src_arg)
                if i + 2 < gn and cops[i + 1][1] == "FOR_ITER" and cops[i + 2][1] == "STORE_FAST":
                    g_obj_vars[cops[i + 2][3]] = src_arg
            elif op == "FOR_ITER" and i > 0 and cops[i - 1][1] == "LOAD_FAST" and cops[i - 1][3] == ".0":
                if src_dot0 is not None and i + 1 < gn and cops[i + 1][1] == "STORE_FAST":
                    g_obj_vars[cops[i + 1][3]] = src_dot0
            elif op in ("LOAD_ATTR", "STORE_ATTR") and i > 0 and cops[i - 1][1] == "LOAD_FAST":
                src_arg = g_obj_vars.get(cops[i - 1][3])
                if src_arg is not None:
                    obj_fields.setdefault(src_arg, set()).add(argval)
            elif op == "BINARY_OP" and arg in _INT_ONLY_OPS:
                for k in (1, 2):
                    if i >= k and cops[i - k][1] == "LOAD_DEREF" and cops[i - k][3] in arg_names:
                        int_args.add(cops[i - k][3])
            elif op == "CALL" and argval in (1, 2) and i >= argval + 1 and cops[i - argval - 1][1] == "LOAD_GLOBAL":
                gname = cops[i - argval - 1][3]
                if gname == "range":
                    for k in range(1, argval + 1):
                        if cops[i - k][1] == "LOAD_DEREF" and cops[i - k][3] in arg_names:
                            int_args.add(cops[i - k][3])

    # Identify scalar args used with sequences/attrs/callables in float context.
    seq_args = subscr_read | subscr_write | (set() if uses_ord else iterated)
    seq_is_float = has_float_context or (bool(seq_args - pyobj_list_args - py_list_args - dict_args) and not has_int_elem_ops)
    # A locally constructed table gives the same numeric evidence as a
    # sequence argument. Keep its indices integer and guard every input.
    if (seq_args or obj_fields or callable_args or body.indexed_tables) and seq_is_float:
        for nm in arg_names:
            if (nm not in seq_args and nm not in iterated and nm not in int_args
                    and nm not in set_args and nm not in callable_args and nm not in type_args
                    and nm not in dict_args and nm not in py_list_args):
                float_hint_args.add(nm)

    return (subscr_read, subscr_write, iterated, int_args, float_hint_args, obj_fields,
            seq_is_float, uses_ord, set_args, callable_args, pyobj_list_args, type_args,
            dict_args, py_list_args, str_args, int_seq_args)
