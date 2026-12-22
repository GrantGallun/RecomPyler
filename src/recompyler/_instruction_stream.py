"""Read the four instruction fields used by the cold compiler.

The fork targets CPython 3.14. Its public co_code is unquickened, so we can
skip inline caches without resolving labels, formatting constants or building
source positions. Keep dis as the reference on other runtimes.
"""
import _imp
from _weakref import ref
import sys

if _imp.is_frozen("_recompyler_opcodes"):
    import _recompyler_opcodes as opcode
else:
    import opcode


_FAST = sys.implementation.name == "cpython" and sys.version_info[:2] == (3, 14)
if _FAST:
    _STEP = tuple(2 + 2 * opcode._inline_cache_entries.get(name, 0)
                  for name in opcode.opname)
    _ARG = frozenset(opcode.hasarg)
    _NAME = frozenset(opcode.hasname)
    _LOCAL = frozenset(opcode.haslocal + opcode.hasfree)
    _JUMP = frozenset(opcode.hasjump + opcode.hasexc)
    _BACK = {"JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT", "END_ASYNC_FOR"}
    _PAIR = {"LOAD_FAST_LOAD_FAST", "LOAD_FAST_BORROW_LOAD_FAST_BORROW",
             "STORE_FAST_LOAD_FAST", "STORE_FAST_STORE_FAST"}


def instructions(code):
    """Yield (byte offset, opname, argument, resolved argument)."""
    if _FAST:
        return _decode(code.co_code, code)
    import dis
    return ((ins.offset, ins.opname, ins.arg, ins.argval) for ins in dis.get_instructions(code))


def _decode(raw, code=None):
    """Resolve jump targets even when only the instruction bytes are available."""
    local = code._varname_from_oparg if code is not None else None
    offset = extension = 0
    while offset < len(raw):
        op = raw[offset]
        name = opcode.opname[op]
        following = offset + _STEP[op]
        arg = extension | raw[offset + 1] if op in _ARG else None
        extension = 0
        value = arg
        if name == "EXTENDED_ARG":
            extension = arg << 8
            if extension >= 1 << 31:
                extension -= 1 << 32
        elif name == "LOAD_CONST" and code is not None:
            value = code.co_consts[arg]
        elif op in _LOCAL and code is not None:
            value = (local(arg >> 4), local(arg & 15)) if name in _PAIR else local(arg)
        elif op in _NAME and code is not None:
            shift = 1 if name in ("LOAD_GLOBAL", "LOAD_ATTR") else 2 if name == "LOAD_SUPER_ATTR" else 0
            value = code.co_names[arg >> shift]
        elif op in _JUMP:
            value = following + (-2 if name in _BACK else 2) * arg
        elif name == "COMPARE_OP":
            value = opcode.cmp_op[arg >> 5]
        elif name == "CONVERT_VALUE":
            value = (None, str, repr, ascii)[arg]
        yield offset, name, arg, value
        offset = following


# Short trained regions must repay the cost of synchronizing the frame.
GENERIC_ENTRY_MIN_OPS = 48


# A native generator pays an entry and an exit on every resume. A step of
# 10 instructions (a generator expression feeding max) measured about 31 ns
# slower per resume than the interpreter, so shorter steps stay interpreted.
_GENERATOR_MIN_STEP = 16


def _generator_step(code):
    """Instructions executed per resume: the innermost loop around each yield."""
    if _FAST:
        ops = _decode(code if type(code) is bytes else code.co_code)
    else:
        ops = instructions(code)
    positions, loops, yields = {}, [], []
    for index, (offset, name, _, target) in enumerate(ops):
        positions[offset] = index
        if name == "YIELD_VALUE":
            yields.append(offset)
        elif name.startswith("JUMP_BACKWARD"):
            loops.append((target, offset))
    # Visit each loop at most once instead of counting the entire body
    # again at every yield. Equal starts prefer the furthest backedge.
    loops.sort(reverse=True)
    active = []
    shortest = None
    for offset in yields:
        while loops and loops[-1][0] <= offset:
            active.append(loops.pop())
        while active and active[-1][1] <= offset:
            active.pop()
        if not active:
            return None
        start, end = active[-1]
        if start in positions:
            size = positions[end] - positions[start] + 1
        else:
            # Preserve the interval rule for a noncanonical jump target.
            size = sum(start <= pos <= end for pos in positions)
        if shortest is None or size < shortest:
            shortest = size
    return shortest


def generator_entry_eligible(code):
    """Whether a hot start or resume could qualify, independent of its count."""
    return _eligible_generator(code.co_flags, code)


def _eligible_generator(flags, body):
    if not flags & 0x20 or flags & 0x280:
        return False
    step = _generator_step(body)
    return step is None or step >= _GENERATOR_MIN_STEP


def pending_generators(job, key, cold_generators=()):
    """Collect observed main-script generators without a hot entry."""
    pending = {}
    for code in cold_generators:
        if type(code) is tuple:
            digest, flags, raw = code
            if (_FAST and type(digest) is bytes and len(digest) == 32
                    and type(flags) is int and type(raw) is bytes and _eligible_generator(flags, raw)):
                pending[digest] = None
        elif generator_entry_eligible(code):
            pending[key(code)] = None
    if "__main__" not in job:
        return tuple(pending)
    source, _, functions, _ = job["__main__"]
    for _, observations in functions.values():
        for item in observations:
            code, locations = item[:2]
            if (locations and code.co_flags & 0x20 and code.co_filename == source
                    and all(event == 4 for event, _ in locations)
                    and generator_entry_eligible(code)):
                pending[key(code)] = None
    return tuple(pending)


ADAPTIVE_ATTR_OPS = frozenset((
    'LOAD_ATTR_INSTANCE_VALUE',
    'STORE_ATTR_INSTANCE_VALUE',
    'LOAD_ATTR_SLOT',
    'STORE_ATTR_SLOT',
    'LOAD_ATTR_CLASS',
    'LOAD_ATTR_MODULE',
    'LOAD_ATTR_NONDESCRIPTOR_WITH_VALUES',
    'LOAD_ATTR_NONDESCRIPTOR_NO_DICT',
    'LOAD_ATTR_METHOD_WITH_VALUES',
    'LOAD_ATTR_METHOD_NO_DICT',
    'LOAD_ATTR_METHOD_LAZY_DICT',
    'LOAD_GLOBAL_MODULE',
    'LOAD_GLOBAL_BUILTIN',
    'CALL_METHOD_DESCRIPTOR_NOARGS',
    'CALL_METHOD_DESCRIPTOR_O',
    'CALL_METHOD_DESCRIPTOR_FAST',
    'CALL_METHOD_DESCRIPTOR_FAST_WITH_KEYWORDS',
))


def uses_adaptive_type(opname):
    return (opname in ('COMPARE_OP_INT', 'COMPARE_OP_FLOAT', 'TO_BOOL_INT',
                       'TO_BOOL_STR', 'TO_BOOL_LIST', 'TO_BOOL_NONE', 'TO_BOOL_BOOL',
                       'BINARY_OP_ADD_UNICODE',
                       'FOR_ITER_RANGE', 'FOR_ITER_LIST', 'FOR_ITER_TUPLE',
                       'STORE_SUBSCR_LIST_INT', 'BINARY_OP_SUBSCR_LIST_SLICE',
                       'BINARY_OP_SUBSCR_STR_INT',
                       'BINARY_OP_SUBSCR_DICT', 'STORE_SUBSCR_DICT', 'CONTAINS_OP_DICT')
            or opname in ADAPTIVE_ATTR_OPS
            or opname.startswith('BINARY_OP_') and opname.endswith(('_INT', '_FLOAT')))


def has_adaptive_evidence(code, adaptive):
    """Read only actual opcodes. Adaptive cache bytes can resemble instructions."""
    raw = code.co_code
    if len(adaptive) != len(raw):
        raise ValueError("incomplete adaptive snapshot")
    if not _FAST:
        return any(uses_adaptive_type(opcode.opname[adaptive[pc]]) for pc, *_ in instructions(code))
    names = opcode.opname
    pc = 0
    while pc < len(raw):
        # None of the 3.14 base opcodes by itself supplies type evidence.
        if adaptive[pc] != raw[pc] and uses_adaptive_type(names[adaptive[pc]]):
            return True
        pc += _STEP[raw[pc]]
    return False


def has_training_entry(code, locations):
    """Can an observed location be used by the trained emitter?

    Screen entry points only. Keep the entire snapshot for inlining and
    nested functions whenever any entry qualifies.
    """
    # CPython CO_COROUTINE | CO_ASYNC_GENERATOR and CO_GENERATOR. Avoid
    # importing inspect in the lightweight scheduler.
    if not locations or code.co_flags & 0x280:
        return False
    if code.co_flags & 0x20:
        # Only generator starts and resumes can be installed. An observed
        # loop jump alone says nothing about a later resume.
        if not any(event in (1, 2) for event, _ in locations):
            return False
        return generator_entry_eligible(code)

    # A short straight-line prefix ending at MAKE_FUNCTION always hands
    # execution back to Python. The typed tier cannot lower the creation.
    # Preserve independent loop entries and any possible path around it.
    if (len(code.co_code) < 2 * GENERIC_ENTRY_MIN_OPS and not code.co_exceptiontable
            and all(event == 1 for event, _ in locations)):
        if opcode.opmap["MAKE_FUNCTION"] in code.co_code[::2]:
            for _, name, _, _ in instructions(code):
                if opcode.opmap[name] in opcode.hasjump or name == "RETURN_VALUE":
                    break
                if name == "MAKE_FUNCTION":
                    return False
    return True


def _expand_bytecode(code, *, is_genexpr=False):
    """Return (ops, offset_to_idx, ret_pc) with paired loads/stores expanded."""
    ops = []
    offset_to_idx = {}
    ret_pc = None
    skip_next_pop = False
    for off, op, arg, argval in instructions(code):
        if op == "CACHE":
            continue
        if is_genexpr and op in ("PUSH_EXC_INFO", "CHECK_EXC_MATCH", "YIELD_FROM", "SEND"):
            return [], {}, None
        offset_to_idx[off] = len(ops)
        if op == "EXTENDED_ARG":
            continue
        if is_genexpr and op == "RETURN_GENERATOR":
            ops.append((off, "NOP", 0, None))
            skip_next_pop = True
            continue
        if skip_next_pop and op == "POP_TOP":
            ops.append((off, "NOP", 0, None))
            skip_next_pop = False
            continue
        skip_next_pop = False
        # A branch consumes truth directly. Elsewhere TO_BOOL is an
        # observable conversion, including the folded expression "not not x".
        if op in ("POP_JUMP_IF_TRUE", "POP_JUMP_IF_FALSE") and ops and ops[-1][1] == "TO_BOOL":
            ops[-1] = (ops[-1][0], "NOP", 0, None)
        if op in ("LOAD_FAST_LOAD_FAST", "LOAD_FAST_BORROW_LOAD_FAST_BORROW"):
            n1, n2 = argval
            ops.append((off, "LOAD_FAST", 0, n1))
            ops.append((off, "LOAD_FAST", 0, n2))
        elif op == "STORE_FAST_LOAD_FAST":
            s, l = argval
            ops.append((off, "STORE_FAST", 0, s))
            ops.append((off, "LOAD_FAST", 0, l))
        elif op == "STORE_FAST_STORE_FAST":
            s1, s2 = argval
            ops.append((off, "STORE_FAST", 0, s1))
            ops.append((off, "STORE_FAST", 0, s2))
        # LOAD_FAST_CHECK can raise on a path that skipped the assignment.
        # Keep it distinct until native slots carry a definite-initialization proof.
        elif op in ("LOAD_FAST", "LOAD_FAST_BORROW"):
            ops.append((off, "LOAD_FAST", 0, argval))
        elif op == "LOAD_SMALL_INT":
            ops.append((off, "LOAD_CONST", 0, argval))
        elif op in ("RESUME", "NOP", "NOT_TAKEN", "END_FOR", "MAKE_CELL", "COPY_FREE_VARS"):
            ops.append((off, "NOP", 0, None))
        else:
            if op == "RETURN_VALUE" and ret_pc is None:
                ret_pc = off
            ops.append((off, op, arg or 0, argval))
            if is_genexpr and op == "RETURN_VALUE":
                # Stop before PEP 479 trailing CALL_INTRINSIC_1 / RERAISE block.
                break
    return ops, offset_to_idx, ret_pc


def _range_inputs(ops, call):
    """Direct range operands with no intervening expression or nested call."""
    _, op, _, argc = ops[call]
    if op != "CALL" or argc not in (1, 2, 3) or call <= argc:
        return ()
    _, load, flags, name = ops[call - argc - 1]
    if load != "LOAD_GLOBAL" or name != "range" or not flags & 1:
        return ()
    args = ops[call - argc:call]
    return args if all(arg[1] in ("LOAD_FAST", "LOAD_CONST") for arg in args) else ()


class _RangePlan:
    """Code-only analysis for first-call screening and later compilation."""
    __slots__ = ("code_ref", "raw", "decoded", "body", "_bounds")
    LIMIT = 16

    def __init__(self, code, raw=None):
        self.code_ref = ref(code)
        self.raw = raw if raw is not None else code.co_code[::2]
        self.decoded = self.body = self._bounds = None

    def short_range(self, code, arg, limit):
        if self._bounds is None:
            self._bounds = self._range_bounds(code)
        from ._native_discovery import _short_traversal
        return _short_traversal(self._bounds, arg, arg, limit)

    def long_range(self, fn, arg, limit, builtin_range=range):
        """A failed short probe may also mean unknown bounds or a zero step."""
        if (type(arg) is not int or arg.bit_length() > 63 or fn.__code__ is not self.code_ref()
                or self.short_range(fn.__code__, arg, limit) or not self._bounds):
            return False
        step = self._bounds[2]
        if not (arg if step is None else step):
            return False
        scope, builtins = fn.__globals__, fn.__builtins__
        return (type(scope) is dict and type(builtins) is dict
                and all(type(k) is str for k in scope) and all(type(k) is str for k in builtins)
                and "range" not in scope and builtins.get("range") is builtin_range)

    def _range_bounds(self, code):
        """A single direct traversal. None in the bounds denotes argument zero."""
        if (type(code.co_names) is not tuple or code.co_names != ("range",) or code.co_flags & 0x2ac
                or self.raw.count(70) != 1 or self.raw.count(52) != 1):
            return False
        ops, _, _ = self.decode(code)
        if not ops:
            return False
        header = next((off for off, op, _, _ in ops if op == "FOR_ITER"), None)
        if header is None:
            return False
        bounds = []
        for i, (off, op, _, value) in enumerate(ops):
            if op == "CALL":
                if off >= header or i + 1 == len(ops) or ops[i + 1][1] != "GET_ITER":
                    return False
                for _, load, _, name in _range_inputs(ops, i):
                    if load == "LOAD_FAST":
                        if (not code.co_argcount or name != code.co_varnames[0]
                                or any(row[1] in ("STORE_FAST", "DELETE_FAST", "LOAD_FAST_AND_CLEAR")
                                       and row[3] == name for row in ops[:i])):
                            return False
                        name = None
                    elif type(name) is not int or name.bit_length() > 63:
                        return False
                    bounds.append(name)
            elif "JUMP" in op:
                if off < header or (value <= off and value != header):
                    return False
            elif op in ("CALL_KW", "CALL_FUNCTION_EX", "MAKE_FUNCTION"):
                return False
        if not bounds:
            return False
        start, stop = (0, bounds[0]) if len(bounds) == 1 else bounds[:2]
        step = bounds[2] if len(bounds) == 3 else 1
        return start, stop, step

    def remember(self, pending):
        code = self.code_ref()
        if code is None or self.decoded is None:
            return
        if len(pending) >= self.LIMIT:
            del pending[next(iter(pending))]
        pending[id(code)] = self

    def decode(self, code, expand=_expand_bytecode):
        if self.decoded is None:
            self.decoded = expand(code)
        return self.decoded


def has_defaults(function):
    """Check stored arguments without invoking truth or length overrides."""
    defaults = function.__defaults__
    if defaults is not None and tuple.__len__(defaults):
        return True
    keywords = function.__kwdefaults__
    return keywords is not None and dict.__len__(keywords) != 0


def bind_arguments(names, positional, posonly, defaults, args, keywords, *, varargs, varkw, convert_default=None):
    """Bind ordered arguments without evaluating caller expressions.

    Names are in frame order, positional parameters then keyword-only ones.
    The result preserves caller order for the tree rewrite. Frames can read
    the same values in declaration order after evaluation has finished.
    Only omitted values need conversion to stencil slots. A converter
    returning None declines the call.
    """
    if len(args) > positional and not varargs:
        return None
    values = dict(zip(names[:positional], args))
    named = names[posonly:]
    extra = {}
    for key, value in keywords:
        if type(key) is not str:
            return None
        if key in named:
            if key in values:
                return None
            values[key] = value
        else:
            # A positional-only name may independently occur in **kwargs.
            if not varkw or key in extra:
                return None
            extra[key] = value
    for name in names:
        if name not in values:
            if name not in defaults:
                return None
            value = defaults[name]
            if convert_default is not None:
                value = convert_default(value)
                if value is None:
                    return None
            values[name] = value
    return values, args[positional:], extra
