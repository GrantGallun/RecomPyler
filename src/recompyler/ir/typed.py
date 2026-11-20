"""Typed tier: unboxed float/int SSA with exact deopt to the interpreter.

The generic lowerer keeps every local in frame memory and boxes every result.
This tier keeps locals in LLVM allocas (promoted to registers), holds floats as
doubles and small ints as i64, and reads CPython's specialized bytecode as type
feedback. It runs only ops that cannot execute arbitrary Python code; anything
else, any failed guard and any pending eval-breaker event deopts: the live
locals and operand stack are boxed into the real frame and the interpreter
continues at the current instruction. Borrowed object values stay valid because
the region never releases a reference except exact floats/ints it replaces.

Entry is the existing frame-entry ABI at RESUME: non-argument locals are NULL
there, so materializing a local never closes a prior value.

Pure Python callees (arithmetic, compares, branches, own locals) are inlined.
A guard failing inside one deopts the caller at the CALL instruction: the callee
has no effects, so the interpreter simply makes the call itself.
"""
import ctypes
import inspect
import types
from llvmlite import ir, binding
from . import bytecode as dis
from .builder import build, build_code, UnsupportedBytecode
from .semantics import contract
from .symbols import CPythonSymbols
from .lower_llvm import provider, _finish
from ._typed_cache_bindings import _ShadowFloatList, _ShadowIntList

# Value kinds. OBJ = borrowed object, OWN = owned object, NUM = int-or-float
# local (flag, i64, f64), VTUP = virtual (index, item) pair from enumerate.
F64, I64, OBJ, OWN, NUM, BOOL, VTUP, NULLK = 'f64', 'i64', 'obj', 'own', 'num', 'bool', 'vtup', 'null'
VSLICE, VSUB, VCOPY = 'vslice', 'vsub', 'vcopy'
MAYBE = 'maybe'      # owned object or NULL (LOAD_FAST_AND_CLEAR of a possibly unbound local)   # VCOPY: list[:] about to be stored to a local   # virtual slice object; virtual list[slice] awaiting its consumer
ARITH = {0: '+', 13: '+', 10: '-', 23: '-', 5: '*', 18: '*', 11: '/', 24: '/',
         8: '**', 21: '**', 2: '//', 15: '//', 6: '%', 19: '%'}
SUBSCR = 26
LIST_METHODS = {'insert': 2, 'pop': 1, 'append': 1}   # name -> positional arity we accept
EXACT53 = 1 << 53
SMALL_INT_STRIDE = id(1) - id(0)
assert all(id(i) == id(0) + i * SMALL_INT_STRIDE for i in range(-5, 257)), 'small ints not contiguous'
FLOAT_VALUE = 16
FUNC_CODE = 48
PURE_OPS = {'resume', 'nop', 'constant', 'small_int', 'copy', 'swap', 'binary', 'compare', 'branch',
            'to_bool', 'jump', 'return', 'unary', 'frame.borrow', 'frame.load', 'frame.load_check',
            'frame.borrow_borrow', 'frame.load_load', 'frame.store', 'frame.store_store'}
LOAD_OPS = ('frame.borrow', 'frame.load', 'frame.load_check', 'frame.borrow_borrow', 'frame.load_load')

_ucrt = ctypes.CDLL('ucrtbase')
_POW_ADDRESS = ctypes.cast(_ucrt.pow, ctypes.c_void_p).value
_KEEP = []
import collections as _collections
DECLINES = _collections.Counter()   # reason -> count, for the decline histogram
_CELL_TYPE = type((lambda: _KEEP).__closure__[0]) if False else type((lambda x: (lambda: x))(0).__closure__[0])
GENERIC_OPS = {'call', 'call_kw', 'load_attr', 'store_attr', 'binary', 'compare', 'to_bool',
               'contains', 'build_tuple', 'build_list', 'store_subscr', 'unary', 'format_simple',
               'format_spec', 'convert', 'build_string', 'call_ex', 'intrinsic_unary', 'for_iter'}
# Typed ops that may consume an owned temporary without taking its reference.
RELEASES_INPUTS = {'binary', 'compare', 'to_bool', 'unary', 'contains', 'is', 'store_subscr'}
_BINARY_API = {0: 'Add', 1: 'And', 2: 'FloorDivide', 3: 'Lshift', 4: 'MatrixMultiply', 5: 'Multiply',
               6: 'Remainder', 7: 'Or', 8: 'Power', 9: 'Rshift', 10: 'Subtract', 11: 'TrueDivide', 12: 'Xor'}
import ctypes as _ct
import math as _math
_NONE_TYPE = type(None)
_SCALARS = (int, float, str, bool, _NONE_TYPE, bytes)
# Builtins that run no Python code when every argument has one of the given exact types.
_SAFE_BUILTINS = {
    len: (1, 1, (str, bytes, list, tuple, dict, set, frozenset)),
    abs: (1, 1, (int, float, bool)),
    min: (2, 4, (int, float, bool)), max: (2, 4, (int, float, bool)),
    int: (1, 1, (int, float, bool, str)), float: (1, 1, (int, float, bool, str)),
    str: (1, 1, (int, float, bool, str, _NONE_TYPE)), bool: (1, 1, (int, float, bool, str, _NONE_TYPE, list, tuple, dict)),
    ord: (1, 1, (str,)), chr: (1, 1, (int,)), round: (1, 2, (int, float)),
    _math.sqrt: (1, 1, (int, float)), _math.floor: (1, 1, (int, float)), _math.fabs: (1, 1, (int, float)),
    _math.exp: (1, 1, (int, float)), _math.log: (1, 2, (int, float)), _math.sin: (1, 1, (int, float)),
    _math.cos: (1, 1, (int, float)), _math.atan2: (2, 2, (int, float)), _math.hypot: (2, 3, (int, float)),
}
# Bound methods of exact builtin receivers that run no Python code and release nothing,
# given exact scalar/list/tuple arguments.
_SAFE_METHODS = {
    str: ('join', 'split', 'rsplit', 'strip', 'lstrip', 'rstrip', 'startswith', 'endswith', 'find', 'rfind',
          'replace', 'lower', 'upper', 'isdigit', 'isalpha', 'isspace', 'isalnum', 'partition', 'rpartition',
          'expandtabs', 'splitlines', 'count', 'center', 'ljust', 'rjust', 'zfill', 'translate'),
    list: ('append', 'copy', 'reverse', 'extend'),
    dict: ('get', 'keys', 'values', 'items', 'copy', 'setdefault', '__contains__'),
    float: ('as_integer_ratio', 'is_integer', 'hex'),
    int: ('as_integer_ratio', 'bit_length', 'bit_count'),
    bytes: ('startswith', 'endswith', 'find', 'rfind', 'count', 'strip', 'split', 'join'),
}


def _method_defs():
    defs = []
    for typ, names in _SAFE_METHODS.items():
        sample = typ()
        for name in names:
            bound = getattr(sample, name)
            if type(bound) is type([].append):
                defs.append(_ct.c_void_p.from_address(id(bound) + 16).value)
    return tuple(sorted(set(defs)))


_SAFE_METHOD_DEFS = _method_defs()
_LIST_DESCRIPTOR_DEFS = {
    name: _ct.c_void_p.from_address(id(getattr(list, name)) + 40).value
    for name in ('append', 'pop')
}
_GENERIC_GETATTR = _ct.cast(_ct.pythonapi.PyObject_GenericGetAttr, _ct.c_void_p).value
LOOP_ENTRIES = True
RELOCATABLE_ADDRESSES = False  # True: object addresses become linker symbols (cacheable code, ~3-7% slower)


def _python_image():
    """[low, high) of the loaded Python DLL image (static objects live there)."""
    import ctypes.wintypes as w
    class _Info(ctypes.Structure):
        _fields_ = [('base', ctypes.c_void_p), ('size', w.DWORD), ('entry', ctypes.c_void_p)]
    try:
        psapi, k32 = ctypes.WinDLL('psapi'), ctypes.WinDLL('kernel32')
        psapi.GetModuleInformation.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, w.DWORD]
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        info = _Info()
        if psapi.GetModuleInformation(k32.GetCurrentProcess(), ctypes.c_void_p(ctypes.pythonapi._handle),
                                      ctypes.byref(info), ctypes.sizeof(info)):
            return info.base, info.base + info.size
    except (OSError, AttributeError):
        pass
    return 0, 0


_PYTHON_IMAGE = _python_image()
# A function-start entry costs a fixed toll per call (dispatch plus entry checks, ~15 ns on
# the fork). A start region without a loop must run at least this many native ops to repay it.
START_MIN_OPS = 0           # off: 12 measured no better on the everyday set
ENTRY_BUDGET = 32          # exits without native progress before an entry stops entering        # native entry at loop back-jumps (fork only)
_DEOPT_TRACE = None          # set by trace_deopts(): a Counter of exit pcs (debugging only)
_DEOPT_TRACE_ADDRESS = 0


_SYNC_TRACE = None           # set by trace_syncs(): per-pc [count, boxed, objects] (debugging only)
_SYNC_TRACE_ADDRESS = 0


def trace_syncs():
    """Debugging aid: functions compiled afterwards count each executed sync point and how
    many locals it wrote back (numbers boxed, object references handed to the frame)."""
    global _SYNC_TRACE, _SYNC_TRACE_ADDRESS
    _SYNC_TRACE = {}

    def record(pc, boxed, objects):
        entry = _SYNC_TRACE.setdefault(pc, [0, 0, 0])
        entry[0] += 1; entry[1] += boxed; entry[2] += objects
    callback = ctypes.CFUNCTYPE(None, ctypes.c_longlong, ctypes.c_longlong, ctypes.c_longlong)(record)
    _KEEP.append(callback)
    _SYNC_TRACE_ADDRESS = ctypes.cast(callback, ctypes.c_void_p).value
    return _SYNC_TRACE


def trace_deopts():
    """Debugging aid: functions compiled afterwards count their deopt exits by pc."""
    global _DEOPT_TRACE, _DEOPT_TRACE_ADDRESS
    from collections import Counter
    _DEOPT_TRACE = Counter()
    callback = ctypes.CFUNCTYPE(None, ctypes.c_longlong)(lambda pc: _DEOPT_TRACE.update([pc]))
    _KEEP.append(callback)
    _DEOPT_TRACE_ADDRESS = ctypes.cast(callback, ctypes.c_void_p).value
    return _DEOPT_TRACE


SHADOW_MAX_LISTS = 32
SHADOW_MAX_ITEMS = 32
SHADOW_ARENA = SHADOW_MAX_LISTS * (SHADOW_MAX_ITEMS + 2)
import weakref
_HANDLES = weakref.WeakKeyDictionary()
_GENERATOR_HANDLES = weakref.WeakKeyDictionary()


def _resolve_global(function, name):
    g = function.__globals__
    if name in g:
        return g[name]
    return function.__builtins__.get(name, None)


class Plan:
    """Kinds for every SSA value, block parameter and local slot."""

    def __init__(self, function, graph=None, *, depth=0, feedback=None):
        self.function = function
        self.graph = graph = graph or build(function)
        self.code = graph.code
        self.depth = depth
        self.generator = bool(self.code.co_flags & inspect.CO_GENERATOR)
        self.resume_offsets = {}
        self.cell_slots = set()
        if self.generator or self.code.co_cellvars:
            instructions = tuple(dis.get_instructions(self.code))
            self.cell_slots = {i.arg for i in instructions if i.opname == 'MAKE_CELL'}
            if self.generator:
                self.resume_offsets = {i.offset: i.arg for i in instructions if i.opname == 'RESUME'}
        self._feedback = feedback
        self.feedback = feedback.get(id(self.code), {}) if feedback is not None else {
            i.offset: i.opname for i in dis.get_instructions(self.code, adaptive=True)
        }
        self.list_method_loads = {
            op.results[0].id: op.attributes['argval']
            for block in self.graph.blocks.values()
            for op in block.operations
            if op.name == 'load_attr' and len(op.results) == 2
            and op.attributes['argval'] in _LIST_DESCRIPTOR_DEFS
            and self.feedback.get(op.offset) == 'LOAD_ATTR_METHOD_NO_DICT'
        }
        self.values, self.alias, self.locals = {}, {}, {}
        self.calls = {}           # call offset -> ('range'|'enumerate'|'inline', detail)
        self.globals = {}         # global.load result id -> resolved object
        self.iter_source = {}     # get_iter result id -> 'range'|'enumerate'|None
        self.return_kinds = set()
        self.unsupported = set()  # op offsets the region leaves to the interpreter (root only)
        self.generic = set()      # op offsets run in place through the C API at a sync point
        self.bad_blocks = set()   # blocks that cannot be entered natively
        self.method_of = {}       # value id -> list method name (bound method objects)
        self.local_method = {}    # slot -> list method name
        self.argcount = self.code.co_argcount
        code = self.code
        # Slots CPython binds before RESUME: positional, keyword-only, *args, **kwargs.
        self.bound_args = (code.co_argcount + code.co_kwonlyargcount
                           + bool(code.co_flags & inspect.CO_VARARGS) + bool(code.co_flags & inspect.CO_VARKEYWORDS))
        self.solve()

    def kind(self, value):
        return self.values.get(self.alias.get(value.id, value.id))

    def solve(self):
        code, graph = self.code, self.graph
        if code.co_flags & (inspect.CO_COROUTINE | inspect.CO_ASYNC_GENERATOR) or (self.depth and self.generator):
            raise UnsupportedBytecode('typed tier: unsupported suspended callee')
        if self.depth and (code.co_flags & (inspect.CO_VARARGS | inspect.CO_VARKEYWORDS)
                           or code.co_kwonlyargcount or graph.exceptions or code.co_cellvars or code.co_freevars):
            # Inlined callees run without a frame: plain positional arithmetic only.
            raise UnsupportedBytecode('typed tier: inlined callee shape')
        # Root functions keep their real frame: CPython binds every argument form,
        # handlers run in the interpreter after a deopt, cells stay in the frame.
        loads = {}
        for block in graph.blocks.values():
            for op in block.operations:
                if op.name in LOAD_OPS:
                    for slot, result in zip(op.attributes.get('slots', (op.attributes.get('oparg'),)), op.results):
                        loads[result.id] = slot
        self.loads = loads
        demand = {}
        for block in graph.blocks.values():
            for op in block.operations:
                fb = self.feedback.get(op.offset, '')
                want = F64 if fb.endswith('_FLOAT') else I64 if fb in (
                    'BINARY_OP_ADD_INT', 'BINARY_OP_SUBTRACT_INT', 'BINARY_OP_MULTIPLY_INT',
                    'COMPARE_OP_INT', 'TO_BOOL_INT') else None
                if want:
                    for arg in op.arguments:
                        if arg.id in loads:
                            demand.setdefault(loads[arg.id], set()).add(want)
        self.demand = demand
        for _ in range(12):
            before = (dict(self.values), dict(self.locals), set(self.return_kinds), set(self.unsupported))
            self._pass()
            if (self.values, self.locals, self.return_kinds, self.unsupported) == before:
                if len(self.return_kinds) > 1 and self.depth:
                    raise UnsupportedBytecode('typed tier: mixed return kinds')
                if not self.depth:
                    self._validate()
                self._mark_float_sites()
                return
        raise UnsupportedBytecode('typed tier: kinds did not converge')

    def _pass(self):
        graph = self.graph
        stores = {}
        self.unsupported = set()
        self.generic = set()
        self.bad_blocks = set()
        for offset, block in graph.blocks.items():
            for index, param in enumerate(block.parameters):
                incoming = [self.kind(edge.arguments[index]) for b in graph.blocks.values()
                            for edge in b.edges if edge.target == offset and edge.kind != 'exception']
                known = {k for k in incoming if k is not None}
                if self.resume_offsets.get(offset):
                    # The frame has real stackrefs, including the newly sent value.
                    known = {k if k in (NULLK, MAYBE) else OWN for k in known}
                if known and known <= {OBJ, OWN, MAYBE} and len(known) > 1:
                    known = {MAYBE} if MAYBE in known else {OWN}   # borrowed arguments are increfed on the edge
                if len(known) > 1:
                    if self.depth:
                        raise UnsupportedBytecode('typed tier: mixed kinds in a stack parameter')
                    self.bad_blocks.add(offset)
                    self.values.pop(param.id, None)
                    continue
                if known:
                    self.values[param.id] = known.pop()
            for op in block.operations:
                if self.depth:
                    self._op(op, stores)
                    continue
                try:
                    self._op(op, stores)
                except UnsupportedBytecode:
                    if self._generic(op):
                        continue        # runs in place through the C API (sync point)
                    # Partial compilation: this op is left to the interpreter; its results
                    # have no kind, so nothing downstream relies on them.
                    self.unsupported.add(op.offset)
                    for result in op.results:
                        self.values.pop(result.id, None)
        if self.generator:
            # These objects and their identities are visible through gi_frame and send().
            # MAKE_CELL already replaced captured arguments with their real cells.
            slots = set(stores).union(range(self.bound_args)).difference(self.cell_slots)
            self.locals.update(dict.fromkeys(sorted(slots), OWN))
            return
        for slot, kinds in stores.items():
            if slot < self.argcount and self.depth:
                raise UnsupportedBytecode('typed tier: argument reassigned')
            kinds = {k for k in kinds if k is not None}
            if not kinds:
                if not self.depth:
                    self.locals[slot] = OWN     # only assigned outside the region: boxed, from the frame
                continue
            if VCOPY in kinds:
                kinds = (kinds - {VCOPY}) | {OWN}
            if MAYBE in kinds:
                kinds = (kinds - {MAYBE}) | {OWN}
            if VTUP in kinds or BOOL in kinds or (OWN in kinds and not kinds <= {OWN, OBJ}):
                if self.depth:
                    raise UnsupportedBytecode('typed tier: unsupported value stored to a local')
                # Mixed values: hold the local boxed (an owned object), numbers boxed on store.
                self.locals[slot] = None if VTUP in kinds else OWN
                continue
            if OWN in kinds:
                if OBJ in kinds and self.depth:
                    raise UnsupportedBytecode('typed tier: local mixes owned objects and other values')
                self.locals[slot] = OWN
                continue
            numeric = kinds & {F64, I64, NUM}
            if len(numeric) > 1 or NUM in numeric:
                self.locals[slot] = NUM
            elif numeric:
                self.locals[slot] = numeric.pop()
            elif self.demand.get(slot) == {F64}:
                self.locals[slot] = F64
            elif self.demand.get(slot) == {I64}:
                self.locals[slot] = I64
            else:
                self.locals[slot] = OBJ
            if self.locals[slot] in (F64, I64) and OBJ in kinds and NUM != self.locals[slot]:
                pass   # stored objects are guard-unboxed at the store
        for slot in range(self.argcount if self.depth else self.bound_args):
            # MAKE_CELL already ran. LOAD_DEREF must still find the cell on the real frame.
            if slot in self.cell_slots or (slot in stores and not self.depth):
                continue
            want = self.demand.get(slot)
            self.locals[slot] = F64 if want == {F64} else I64 if want == {I64} else OBJ

    def _generic(self, op):
        """Kinds for an op run through the C API; False if it has no generic form."""
        name, arg, r = op.name, op.attributes.get('oparg'), op.results
        if name not in GENERIC_OPS:
            return False
        if name == 'binary' and arg not in _BINARY_API and arg - 13 not in _BINARY_API and arg != SUBSCR:
            return False
        if name == 'unary' and op.instruction.opname not in ('UNARY_NEGATIVE', 'UNARY_INVERT'):
            return False
        if name == 'intrinsic_unary' and arg not in (5, 6):      # UNARY_POSITIVE, LIST_TO_TUPLE
            return False
        if name == 'for_iter':
            self.generic.add(op.offset)
            self.values[r[0].id] = OWN
            return True
        self.generic.add(op.offset)
        for result in r:
            self.values[result.id] = OWN
        if name == 'load_attr' and len(r) == 2:
            self.values[r[1].id] = MAYBE      # method form: (descriptor, self) or (bound attribute, NULL)
        if name in ('to_bool', 'contains') or (name == 'compare' and arg & 16):
            self.values[r[0].id] = BOOL
        return True

    def _validate(self):
        """Ops whose inputs have no known kind, or that touch an untracked local, stay in
        the interpreter; so do blocks with unknown stack parameters."""
        for offset, block in self.graph.blocks.items():
            if any(self.values.get(p.id) is None for p in block.parameters):
                self.bad_blocks.add(offset)
            for op in block.operations:
                if op.offset in self.unsupported:
                    continue
                if op.offset in self.generic and any(self.kind(a) in (None, VSLICE, VSUB, VCOPY, VTUP)
                                                      for a in op.arguments):
                    self.generic.discard(op.offset)
                    self.unsupported.add(op.offset)
                    continue
                slots = ()
                if op.name in LOAD_OPS or op.name in ('frame.store', 'frame.store_store'):
                    slots = op.attributes.get('slots', (op.attributes.get('oparg'),))
                if (any(self.kind(a) is None for a in op.arguments)
                        or any(self.locals.get(slot) is None for slot in slots)):
                    self.unsupported.add(op.offset)

    def region(self, start):
        """Blocks natively reachable from start: stop at blocks holding an unsupported op
        (the region exits there) and never enter bad blocks."""
        if start in self.bad_blocks:
            return set()
        seen, pending = set(), [start]
        while pending:
            offset = pending.pop()
            if offset in seen or offset in self.bad_blocks:
                continue
            seen.add(offset)
            block = self.graph.blocks[offset]
            if any(op.offset in self.unsupported for op in block.operations):
                continue
            for edge in block.edges:
                if edge.kind not in ('exception', 'resume') and edge.target in self.graph.blocks:
                    pending.append(edge.target)
        return seen

    def _op(self, op, stores):
        name, arg, r = op.name, op.attributes.get('oparg'), op.results
        v = self.values
        if name == 'exception_state':
            return
        if self.depth and name not in PURE_OPS:
            raise UnsupportedBytecode('typed tier: inlined callee is not pure: ' + name)
        if self.generator and name in ('yield', 'send', 'get_yield_from_iter', 'end_send'):
            v[r[0].id] = OWN
        elif name == 'constant':
            value = op.attributes['argval']
            v[r[0].id] = (OBJ if self.generator else F64 if type(value) is float
                          else I64 if type(value) is int and abs(value) < EXACT53 else OBJ)
        elif name == 'small_int':
            v[r[0].id] = I64
        elif name == 'copy':
            kind = self.kind(op.arguments[0])
            if kind == OWN or (self.generator and kind in (F64, I64, NUM, MAYBE)):
                raise UnsupportedBytecode('typed tier: copy needs a materialized stack word')
            self.alias[r[0].id] = self.alias.get(op.arguments[0].id, op.arguments[0].id)
        elif name == 'cell.get':
            v[r[0].id] = OWN
        elif name in ('cell.set',):
            pass
        elif name in ('cell.copy_free', 'cell.new'):
            if op.offset > min(i.offset for i in dis.get_instructions(self.code) if i.opname == 'RESUME'):
                raise UnsupportedBytecode('typed tier: cell created after RESUME')
        elif name in LOAD_OPS:
            for slot, result in zip(op.attributes.get('slots', (arg,)), r):
                kind = self.locals.get(slot)
                if kind == OWN or (kind == OBJ and not self.depth):
                    # Frame-backed object slots own their references even when inferred as OBJ.
                    kind = OWN if name in ('frame.load', 'frame.load_load', 'frame.load_check') else OBJ
                v[result.id] = kind
                if slot in self.local_method:
                    self.method_of[result.id] = self.local_method[slot]
        elif name == 'frame.take':
            if self.depth:
                raise UnsupportedBytecode('typed tier: take in a callee')
            stores.setdefault(arg, set()).add(MAYBE)          # forces a boxed local
            v[r[0].id] = MAYBE
        elif name == 'frame.store_load':
            stored, loaded = op.attributes['slots']
            stores.setdefault(stored, set()).add(self.kind(op.arguments[0]))
            kind = self.locals.get(loaded)
            v[r[0].id] = OWN if kind in (OBJ, OWN) and not self.depth else kind
        elif name == 'list_append':
            if self.kind(op.arguments[1]) in (VTUP, VSLICE, VSUB, VCOPY, None):
                raise UnsupportedBytecode('typed tier: append of a virtual value')
        elif name == 'frame.store':
            stores.setdefault(arg, set()).add(self.kind(op.arguments[0]))
            if op.arguments[0].id in self.method_of:
                self.local_method[arg] = self.method_of[op.arguments[0].id]
        elif name == 'frame.store_store':
            first, second = op.attributes['slots']
            stores.setdefault(first, set()).add(self.kind(op.arguments[1]))
            stores.setdefault(second, set()).add(self.kind(op.arguments[0]))
        elif name == 'global.load':
            v[r[0].id] = OBJ
            self.globals[r[0].id] = _resolve_global(self.function, op.attributes['argval'])
            if len(r) > 1:
                v[r[1].id] = NULLK
        elif name == 'call':
            self._call(op)
        elif name == 'build_map' and arg == 0 and not self.generator:
            v[r[0].id] = OWN
        elif name == 'get_iter':
            v[r[0].id] = OWN
            source = op.arguments[0]
            self.iter_source[r[0].id] = next((detail[0] for offset, detail in self.calls.items()
                                              if detail[1] == source.id and detail[0] in ('range', 'enumerate')), None)
        elif name == 'for_iter':
            if self.generator:
                raise UnsupportedBytecode('typed tier: generator iterator')
            fb = self.feedback.get(op.offset)
            source = self.iter_source.get(op.arguments[0].id)
            if source is None:
                # Iterator flowing through a block parameter: find its producer.
                source = self._param_source(op.arguments[0])
            if fb == 'FOR_ITER_RANGE' or source == 'range':
                v[r[0].id] = I64
            elif source == 'enumerate':
                v[r[0].id] = VTUP
            elif fb in ('FOR_ITER_LIST', 'FOR_ITER_TUPLE'):
                v[r[0].id] = OBJ
            else:
                raise UnsupportedBytecode('typed tier: unspecialized for loop')
            self.iter_source[op.arguments[0].id] = 'enumerate' if v[r[0].id] == VTUP else 'range' if v[r[0].id] == I64 else 'seq'
        elif name == 'unpack':
            if self.kind(op.arguments[0]) == VTUP:
                if arg != 2:
                    raise UnsupportedBytecode('typed tier: enumerate pair unpack')
                v[r[0].id], v[r[1].id] = OBJ, I64
            else:
                owned = self.kind(op.arguments[0]) == OWN
                for result in r:
                    v[result.id] = OWN if owned else OBJ
        elif name == 'binary':
            self._binary(op)
        elif name == 'compare':
            if not (set(self.kind(a) for a in op.arguments) <= {I64, F64, NUM, None}
                    or self.feedback.get(op.offset, '') in ('COMPARE_OP_INT', 'COMPARE_OP_FLOAT')):
                raise UnsupportedBytecode('typed tier: object comparison')
            v[r[0].id] = BOOL
        elif name == 'is':
            if any(self.kind(a) in (I64, F64, NUM, BOOL) for a in op.arguments):
                raise UnsupportedBytecode('typed tier: identity of numbers')
            v[r[0].id] = BOOL
        elif name == 'to_bool':
            kind = self.kind(op.arguments[0])
            if kind not in (BOOL, I64, F64, None) and self.feedback.get(op.offset) != 'TO_BOOL_INT':
                raise UnsupportedBytecode('typed tier: truth of an object')
            v[r[0].id] = BOOL
        elif name == 'unary':
            if op.instruction.opname == 'UNARY_NOT':
                v[r[0].id] = BOOL
            elif self.kind(op.arguments[0]) in (I64, F64):
                v[r[0].id] = self.kind(op.arguments[0])
            else:
                raise UnsupportedBytecode('typed tier: unary op on an object')
        elif name == 'return':
            kind = self.kind(op.arguments[0])
            if kind is not None:
                self.return_kinds.add(kind)
        elif name == 'null':
            v[r[0].id] = NULLK
        elif name == 'load_attr':
            attribute = op.attributes['argval']
            if arg & 1 or attribute not in LIST_METHODS:
                raise UnsupportedBytecode('typed tier: attribute ' + str(attribute))
            v[r[0].id] = OWN
            self.method_of[r[0].id] = attribute
        elif name == 'build_slice':
            v[r[0].id] = VSLICE
        elif name == 'store_subscr' and not self.depth and self.feedback.get(op.offset) != 'STORE_SUBSCR_LIST_INT':
            raise UnsupportedBytecode('typed tier: store into an unknown container')
        elif name in ('resume', 'nop', 'jump', 'swap', 'store_subscr', 'pop_iter', 'branch', 'pop_top', 'pop',
                      'store_slice'):
            pass
        else:
            raise UnsupportedBytecode('typed tier: op ' + name)

    def _mark_float_sites(self):
        """List element reads whose only consumer wants a double: they may read an
        adopted (unboxed) list directly and produce F64 instead of a boxed object."""
        self.float_sites = set()
        self.int_sites = set()
        if self.depth:
            return
        uses = {}
        for block in self.graph.blocks.values():
            for op in block.operations:
                for index, a in enumerate(op.arguments):
                    uses.setdefault(self.alias.get(a.id, a.id), []).append((op, index))
            for edge in block.edges:
                for a in edge.arguments:
                    uses.setdefault(self.alias.get(a.id, a.id), []).append((None, -1))

        def stores_f64(value_id):
            u = uses.get(value_id, [])
            if len(u) != 1 or u[0][0] is None:
                return False
            consumer, index = u[0]
            if consumer.name == 'frame.store':
                return self.locals.get(consumer.attributes.get('oparg')) == F64
            if consumer.name == 'frame.store_store':
                first, second = consumer.attributes['slots']
                slot = first if index == 1 else second
                return self.locals.get(slot) == F64
            if consumer.name == 'binary' and consumer.attributes.get('oparg') in ARITH:
                return (self.values.get(consumer.results[0].id) == F64
                        and ARITH[consumer.attributes.get('oparg')] in ('+', '-', '*', '/', '**'))
            return False
        def wants_i64(value_id):
            u = uses.get(value_id, [])
            if len(u) != 1 or u[0][0] is None:
                return False
            consumer, index = u[0]
            fb = self.feedback.get(consumer.offset, '')
            if consumer.name == 'frame.store':
                return self.locals.get(consumer.attributes.get('oparg')) == I64
            if consumer.name == 'frame.store_store':
                first, second = consumer.attributes['slots']
                return self.locals.get(first if index == 1 else second) == I64
            if consumer.name == 'compare':
                other = self.kind(consumer.arguments[1 - index])
                return fb == 'COMPARE_OP_INT' or (other == I64 and fb != 'COMPARE_OP_FLOAT')
            if consumer.name == 'to_bool':
                return fb == 'TO_BOOL_INT'
            if consumer.name == 'binary' and consumer.attributes.get('oparg') in ARITH:
                return (self.values.get(consumer.results[0].id) == I64
                        and ARITH[consumer.attributes.get('oparg')] in ('+', '-', '*', '//', '%'))
            return False
        self.int_sites = set()
        for block in self.graph.blocks.values():
            for op in block.operations:
                if (op.name == 'binary' and op.attributes.get('oparg') == SUBSCR
                        and self.values.get(op.results[0].id) == OBJ and wants_i64(op.results[0].id)):
                    self.int_sites.add(op.offset)
                    self.values[op.results[0].id] = I64
        for block in self.graph.blocks.values():
            for op in block.operations:
                if op.name == 'unpack' and self.kind(op.arguments[0]) != VTUP:
                    if all(stores_f64(r.id) for r in op.results):
                        self.float_sites.add(op.offset)
                        for r in op.results:
                            self.values[r.id] = F64
                elif (op.name == 'binary' and op.attributes.get('oparg') == SUBSCR
                      and self.values.get(op.results[0].id) == OBJ and stores_f64(op.results[0].id)):
                    self.float_sites.add(op.offset)
                    self.values[op.results[0].id] = F64

    def _param_source(self, value):
        for block in self.graph.blocks.values():
            for index, param in enumerate(block.parameters):
                if param.id == value.id:
                    for b in self.graph.blocks.values():
                        for edge in b.edges:
                            if edge.target in self.graph.blocks and self.graph.blocks[edge.target] is block:
                                source = self.iter_source.get(edge.arguments[index].id)
                                if source:
                                    return source
        return None

    def _call(self, op):
        arg, r = op.attributes.get('oparg'), op.results
        callee_id = op.arguments[0].id
        callee = self.globals.get(self.alias.get(callee_id, callee_id))
        args = op.arguments[2:]
        if op.attributes.get('argument_count', arg) != len(args):
            raise UnsupportedBytecode('typed tier: call shape')
        if not self.depth and any(self.kind(a) == OWN for a in args):
            raise UnsupportedBytecode('typed tier: owned argument to a typed call')
        method = self.method_of.get(self.alias.get(callee_id, callee_id))
        if method is not None:
            if len(args) != LIST_METHODS[method]:
                raise UnsupportedBytecode('typed tier: list.%s arity' % method)
            self.calls[op.offset] = ('method', r[0].id, method)
            self.values[r[0].id] = OWN
        elif callee is range and 1 <= len(args) <= 3:
            self.calls[op.offset] = ('range', r[0].id)
            self.values[r[0].id] = OWN
        elif callee is enumerate and len(args) == 1:
            self.calls[op.offset] = ('enumerate', r[0].id)
            self.values[r[0].id] = OWN
        elif callee is list and len(args) == 1:
            self.calls[op.offset] = ('list', r[0].id)
            self.values[r[0].id] = OWN
        elif type(callee) is types.FunctionType and not (self.depth or self.generator):
            code = callee.__code__
            if code.co_argcount != len(args) or callee.__defaults__ and code.co_argcount != len(args):
                raise UnsupportedBytecode('typed tier: callee arity')
            existing = self.calls.get(op.offset)
            sub = existing[2] if existing else Plan(callee, depth=self.depth + 1, feedback=self._feedback)
            if len(sub.return_kinds) != 1:
                raise UnsupportedBytecode('typed tier: callee return kind')
            self.calls[op.offset] = ('inline', r[0].id, sub, callee)
            self.values[r[0].id] = next(iter(sub.return_kinds))
        else:
            raise UnsupportedBytecode('typed tier: call to %r' % (callee,))

    def _copy_into_local(self, op):
        """seq[:] with a constant full slice whose result goes straight into STORE_FAST."""
        index = op.arguments[1]
        constant = next((o for blk in self.graph.blocks.values() for o in blk.operations
                         if o.name == 'constant' and o.results and o.results[0].id == index.id), None)
        if constant is None or constant.attributes['argval'] != slice(None, None, None):
            return False
        for block in self.graph.blocks.values():
            ops = block.operations
            if op in ops:
                position = ops.index(op)
                following = ops[position + 1] if position + 1 < len(ops) else None
                return (following is not None and following.name == 'frame.store'
                        and following.arguments[0].id == op.results[0].id)
        return False

    def _fusable(self, op):
        """list[slice] whose only use is a STORE_SLICE later in the same block, with no list
        mutation or call in between: it can stay virtual until that store."""
        result = op.results[0].id
        for block in self.graph.blocks.values():
            if op not in block.operations:
                continue
            seen = False
            for later in block.operations:
                if later is op:
                    seen = True
                    continue
                if not seen:
                    continue
                if later.name == 'store_slice':
                    return later.arguments[0].id == result
                if any(a.id == result for a in later.arguments) or later.name in (
                        'store_subscr', 'call', 'load_attr', 'pop', 'pop_top'):
                    return False
            return False
        return False

    def _binary(self, op):
        arg, r = op.attributes.get('oparg'), op.results
        left, right = (self.kind(a) for a in op.arguments)
        fb = self.feedback.get(op.offset, '')
        v = self.values
        if arg == SUBSCR and self._copy_into_local(op):
            v[r[0].id] = VCOPY
            return
        if arg == SUBSCR and not self.depth and right not in (VSLICE,) and fb not in (
                'BINARY_OP_SUBSCR_LIST_INT', 'BINARY_OP_SUBSCR_TUPLE_INT', 'BINARY_OP_SUBSCR_LIST_SLICE'):
            raise UnsupportedBytecode('typed tier: subscript of an unknown container')
        if arg == SUBSCR:
            sliced = right in (OWN, VSLICE) or fb == 'BINARY_OP_SUBSCR_LIST_SLICE'
            v[r[0].id] = VSUB if sliced and right == VSLICE and self._fusable(op) else OWN if sliced else OBJ
            return
        symbol = ARITH.get(arg)
        if symbol is None:
            raise UnsupportedBytecode('typed tier: binary op %d' % arg)
        if symbol in ('//', '%'):
            if F64 in (left, right) or NUM in (left, right):
                raise UnsupportedBytecode('typed tier: float floor division')
            v[r[0].id] = I64
        elif F64 in (left, right) or fb.endswith('_FLOAT') or symbol in ('/', '**'):
            v[r[0].id] = F64
        elif NUM in (left, right):
            raise UnsupportedBytecode('typed tier: int-or-float arithmetic with an int')
        elif fb.endswith('_INT') or (left == I64 and right == I64):
            v[r[0].id] = I64
        elif fb == 'BINARY_OP_EXTEND' and (left == F64 or right == F64):
            v[r[0].id] = F64
        elif left is None or right is None:
            pass
        else:
            raise UnsupportedBytecode('typed tier: untyped arithmetic at %d' % op.offset)


def _on_fork():
    import sys
    return bool(getattr(ctypes.pythonapi, 'PyUnstable_RPCode_SetNative', None)) and not sys._jit.is_enabled()


def _runtime_objects():
    objects = {'shadow-float-list': _ShadowFloatList, 'shadow-int-list': _ShadowIntList}
    objects.update((f'{obj.__module__}.{obj.__qualname__}', obj) for obj in _SAFE_BUILTINS)
    return objects


def _cache_for(directory, function, code, generators):
    if directory is None or not _on_fork() or not _PYTHON_IMAGE[0] or _DEOPT_TRACE is not None or _SYNC_TRACE is not None:
        return None
    from .typed_cache import CACHE_STATS, NativeCache, UNCACHEABLE, UncacheableConstant

    options = (LOOP_ENTRIES, START_MIN_OPS, ENTRY_BUDGET, generators,
               SHADOW_MAX_LISTS, SHADOW_MAX_ITEMS, SHADOW_ARENA)
    externals = {'rc_ir_frame_' + name: address for name, address in provider.addresses().items()}
    externals.update(rpdll_base=_PYTHON_IMAGE[0], rc_typed_pow=_POW_ADDRESS)
    try:
        return NativeCache(directory, function, code, options, _PYTHON_IMAGE, _runtime_objects(), externals)
    except UncacheableConstant as error:
        UNCACHEABLE['code constant: ' + str(error)] += 1
        CACHE_STATS['unavailable'] += 1
        return None
    except (OSError, TypeError, ValueError) as error:
        UNCACHEABLE['cache identity: ' + type(error).__name__] += 1
        CACHE_STATS['unavailable'] += 1
        return None


def compile_typed(function, *, install=True, seed=None, generators=False, cache=None, cache_only=False,
                  _observed=None, _feedback=None):
    """Compile the native entries of a function and (by default) install them.

    Partial compilation: any op the tier cannot run natively is left to the interpreter.
    Entries exist at function start and at every loop back-jump whose whole loop runs
    natively, so a loop resumed by the interpreter re-enters native code at its next
    iteration instead of restarting the function. Returns the list of entries.

    The experimental fork generator tier uses start and resume entries.
    Pass generators=True to install a generator or compile nested generator
    code. Compiling a generator with install=False only emits entries.

    Pass cache to read and populate a trusted local directory on the native fork.
    With cache_only=True a miss declines instead of compiling, so the caller can
    keep running in the interpreter. Cached entries have no retained LLVM IR.
    """
    if type(function) is not types.FunctionType:
        raise UnsupportedBytecode('a Python function is required')
    fork = _on_fork()
    if function.__code__.co_flags & inspect.CO_GENERATOR and install and not generators:
        raise UnsupportedBytecode('typed tier: generator installation is opt-in')
    if cache_only and cache is None:
        raise ValueError('cache_only requires a cache directory')
    code = function.__code__
    nested = (_compile_nested_generators(function, install, cache, cache_only, _observed, _feedback)
              if fork and generators else [])
    selected = None if _observed is None else _observed.get(id(code), ())
    if selected is not None and not selected:
        if nested:
            return nested
        raise UnsupportedBytecode('typed tier: no trained native entry')
    native_cache = _cache_for(cache, function, code, generators)
    cached = native_cache.read() if native_cache is not None and _observed is None else None
    if cached is not None:
        if function.__code__ is not code:
            raise UnsupportedBytecode('typed tier: code changed during cache lookup')
        if install:
            if code.co_flags & inspect.CO_GENERATOR:
                _install_generator(function, code, cached)
            else:
                _install(function, code, cached)
        return cached
    if cache_only:
        if nested:
            return nested
        raise UnsupportedBytecode('typed tier: no cached native region')
    try:
        plan = Plan(function) if _feedback is None else Plan(function, feedback=_feedback)
    except UnsupportedBytecode:
        if nested:
            return nested
        raise
    if native_cache is not None and plan.code is not code:
        raise UnsupportedBytecode('typed tier: code changed before cache compilation')
    if plan.generator:
        if not fork:
            raise UnsupportedBytecode('typed tier: generators require fork native frames')
        entries = _compile_generator_entries(plan, native_cache, selected)
        if native_cache is not None:
            native_cache.write(entries)
        if install:
            if native_cache is not None and function.__code__ is not code:
                raise UnsupportedBytecode('typed tier: code changed before cache installation')
            _install_generator(function, plan.code, entries)
        return entries
    graph = plan.graph
    entries = []
    start_region = plan.region(graph.entry)
    loops = []
    for offset, block in graph.blocks.items():
        for op in block.operations:
            if op.name == 'jump' and op.instruction.opname == 'JUMP_BACKWARD':
                loops.append((op.offset, op.attributes['argval'], offset))
    start_has_loop = any(target in start_region and src in start_region for _, target, src in loops)
    start_whole = not any(op.offset in plan.unsupported for o in start_region for op in graph.blocks[o].operations)
    start_ops = sum(1 for o in start_region for op in graph.blocks[o].operations
                    if op.offset not in plan.unsupported and op.name not in ('resume', 'nop'))
    if start_region and not start_has_loop and start_ops < START_MIN_OPS:
        DECLINES['start entry too small to repay its toll'] += 1
        start_region = None
    if start_region and (selected is None or (1, None) in selected):
        # The thrash guard bounds the cost of rare exits.
        lowered = _emit_with_feedback(plan, graph.entry, 1, cache=native_cache,
                                      trained=selected is not None)
        if lowered is not None:
            entries.append((1, None, lowered))
    if fork and LOOP_ENTRIES:
        def reaches_backedge(target, source):
            return (source in plan.region(target) and
                    all(op.offset not in plan.unsupported for op in graph.blocks[source].operations))

        for jump_pc, target, src in loops:
            if selected is not None and (4, jump_pc) not in selected:
                continue
            if not reaches_backedge(target, src):
                continue
            lowered = _emit_with_feedback(plan, target, 4, cache=native_cache,
                                          trained=selected is not None)
            # Lowering can discover a forced exit and cut the path to the latch.
            if lowered is not None and reaches_backedge(target, src):
                entries.append((4, jump_pc, lowered))
    if not entries:
        if nested:
            return nested
        raise UnsupportedBytecode('typed tier: no native region')
    if native_cache is not None:
        native_cache.write(entries)
    if install:
        if native_cache is not None and function.__code__ is not code:
            raise UnsupportedBytecode('typed tier: code changed before cache installation')
        _install(function, plan.code, entries)
    return entries


def _nested_generator_codes(code):
    for constant in code.co_consts:
        if isinstance(constant, types.CodeType):
            if constant.co_flags & inspect.CO_GENERATOR:
                yield constant
            yield from _nested_generator_codes(constant)


def _compile_nested_generators(function, install, directory, cache_only, observed=None, feedback=None):
    entries = []
    for code in _nested_generator_codes(function.__code__):
        selected = None if observed is None else observed.get(id(code), ())
        if selected is not None and not selected:
            continue
        cached = _GENERATOR_HANDLES.get(function, {}).get(id(code))
        if install and cached is not None and cached[0]() is code and cached[1].active:
            continue
        native_cache = _cache_for(directory, function, code, True)
        lowered = native_cache.read() if native_cache is not None and observed is None else None
        if lowered is None:
            if cache_only:
                continue
            try:
                lowered = _compile_generator_entries(Plan(function, build_code(code), feedback=feedback), native_cache, selected)
            except UnsupportedBytecode as error:
                DECLINES[str(error)] += 1
                continue
            if native_cache is not None:
                native_cache.write(lowered)
        if install:
            try:
                _install_generator(function, code, lowered)
            except ValueError as error:
                if str(error) != 'native entry already installed for code':
                    raise
                continue
        entries.extend(lowered)
    return entries


def _install_generator(function, code, entries):
    from . import _fork_entry_native
    from .. import _source_frames_native as frames

    table = tuple((pc, lowered.execution_owner.body_address, lowered.execution_owner, event)
                  for event, pc, lowered in entries)
    nested = code is not function.__code__
    handle = _fork_entry_native.install(function, code, table, frames.addresses()['observers_active'],
                                        frames, False, True, nested)
    if nested:
        _GENERATOR_HANDLES.setdefault(function, {})[id(code)] = (weakref.ref(code), handle)
    else:
        _HANDLES[function] = handle


def _compile_generator_entries(plan, cache, selected=None):
    entries = []
    for pc, oparg in plan.resume_offsets.items():
        event = 2 if oparg else 1
        if (selected is not None and (event, pc) not in selected) or not plan.region(pc):
            continue
        lowered = _emit_with_feedback(plan, pc, event, cache=cache, trained=selected is not None)
        if lowered is not None:
            entries.append((event, pc, lowered))
    if not entries:
        raise UnsupportedBytecode('typed tier: no native generator entry')
    return entries


def _uses_adaptive_type(opname):
    return (opname in ('COMPARE_OP_INT', 'COMPARE_OP_FLOAT', 'TO_BOOL_INT',
                       'FOR_ITER_RANGE', 'FOR_ITER_LIST', 'FOR_ITER_TUPLE',
                       'STORE_SUBSCR_LIST_INT', 'BINARY_OP_SUBSCR_LIST_SLICE')
            or opname.startswith('BINARY_OP_') and opname.endswith(('_INT', '_FLOAT')))


def _emit_with_feedback(plan, entry, event, attempts=12, *, cache=None, trained=False):
    """Emit one entry. An op the emitter declines becomes an unsupported op in the plan
    (the region exits there) and the entry is regenerated: planner and emitter can't drift."""
    for _ in range(attempts):
        try:
            lowered = _Root(plan, entry, event, cache=cache).emit()
        except UnsupportedBytecode as error:
            pc = getattr(error, 'pc', None)
            if pc is None or pc in plan.unsupported:
                DECLINES[str(error)[12:70]] += 1
                return None
            DECLINES['emit: ' + str(error)[12:60]] += 1
            plan.unsupported.add(pc)
            if not plan.region(entry):
                return None
            continue
        if trained and 'typed_leaf_entry' not in lowered.module.globals:
            for offset in plan.region(entry):
                for op in plan.graph.blocks[offset].operations:
                    if op.offset in plan.unsupported:
                        break
                    if _uses_adaptive_type(plan.feedback.get(op.offset, '')):
                        return lowered
            return None
        return lowered
    return None


def _install(function, code, entries):
    if _on_fork():
        # The interpreter itself dispatches into native bodies at function start and at
        # loop back-jumps; no trampoline, no second frame.
        if len(entries) == 1 and entries[0][0] == 1:
            lowered = entries[0][2]
            address = lowered.engine.get_function_address('typed_leaf_entry')
            if address:
                register = ctypes.pythonapi.PyUnstable_RPFunction_SetNative
                register.argtypes = (ctypes.py_object, ctypes.py_object, ctypes.c_void_p, ctypes.py_object)
                register.restype = ctypes.py_object
                _HANDLES[function] = register(function, code, address, lowered.execution_owner)
                return
        from . import _fork_entry_native
        from .. import _source_frames_native as frames
        table = []
        for event, pc, lowered in entries:
            owner = lowered.execution_owner
            table.append((owner.entry_offset if event == 1 else pc, owner.body_address, owner, event))
        handle = _fork_entry_native.install(function, code, tuple(table),
                                              frames.addresses()['observers_active'], frames, False, True)
        backedges = [pc for event, pc, _ in entries if event == 4]
        restrict = getattr(handle, 'restrict_backedge', None)
        if len(backedges) == 1 and restrict is not None:
            try:
                restrict(backedges[0])
            except Exception:
                handle.close()
                raise
        _HANDLES[function] = handle
        return
    starts = [lowered for event, _, lowered in entries if event == 1]
    if not starts:
        raise UnsupportedBytecode('typed tier: loop entries need the fork')
    from .entry import install_vectorcall_entry
    lowered = starts[0]
    address = lowered.engine.get_function_address('trampoline')
    handle = install_vectorcall_entry(function, address, lowered.execution_owner)
    _HANDLES[function] = handle
    if not getattr(handle, 'active', True):
        raise RuntimeError('typed body did not install (observers active?)')


class _Body:
    """Emits one function's blocks into the shared LLVM function."""

    def __init__(self, root, plan, *, args, rewind=None, frame_backed=False):
        self.root, self.plan, self.graph, self.code = root, plan, plan.graph, plan.code
        self.args = args               # slot -> (kind, value)
        self.rewind = rewind           # (pc, stack ids, caller body) for inlined callees
        # frame_backed: locals start from the real frame at entry and every object local
        # owns its reference (the frame slot is cleared while the region runs).
        self.frame_backed = frame_backed
        self.vals = {}
        self.slots = {}
        self.dirty = {}
        self.global_cache = {}
        self.list_descriptors = {}
        b = root.b
        with b.goto_entry_block():
            for slot, kind in plan.locals.items():
                if kind is None or (slot < plan.argcount and not frame_backed):
                    continue
                if frame_backed and kind == OBJ:
                    kind = OWN
                flag = b.alloca(ir.IntType(1), name='set_%d' % slot)
                if kind == NUM:
                    storage = (b.alloca(ir.IntType(1)), b.alloca(root.word), b.alloca(root.dbl))
                else:
                    storage = b.alloca(root.ltype(kind), name='local_%d' % slot)
                self.slots[slot] = (kind, storage, flag)
                if frame_backed and kind in (F64, I64, NUM):
                    self.dirty[slot] = b.alloca(ir.IntType(1), name='dirty_%d' % slot)
        if not frame_backed:
            # Inlined callee: locals start unbound where the call happens.
            for kind, storage, flag in self.slots.values():
                b.store(ir.Constant(ir.IntType(1), 0), flag)

    def load_frame(self, on_fail):
        """Read the frame's locals into the region. Every check happens before any change,
        so a failed check simply resumes the interpreter at fail_pc with nothing touched."""
        root, b = self.root, self.root.b
        takes = []
        for slot, (kind, storage, flag) in self.slots.items():
            word = b.load(b.gep(root.locals_pointer, [root.const(slot)]))
            bound = b.icmp_unsigned('!=', word, root.const(root.layout['null_bits']))
            obj = root.raw(word)
            if kind == OWN:
                takes.append((slot, storage, flag, word, bound, obj))
                continue
            origin = b.block
            check = b.append_basic_block('local_check_%d' % slot)
            done = b.append_basic_block('local_done_%d' % slot)
            b.cbranch(bound, check, done)
            b.position_at_end(check)
            if kind == F64:
                ok = root.type_is(obj, float)
                with b.if_then(b.not_(ok), likely=False):
                    on_fail()
                values = [root.load(obj, FLOAT_VALUE, root.dbl)]
            elif kind == I64:
                value, ok = root.unbox_int(obj)
                with b.if_then(b.not_(ok), likely=False):
                    on_fail()
                values = [value]
            else:   # NUM
                is_float = root.type_is(obj, float)
                ival, iok = root.unbox_int(obj)
                with b.if_then(b.not_(b.or_(is_float, iok)), likely=False):
                    on_fail()
                values = [is_float, ival, root.load(obj, FLOAT_VALUE, root.dbl)]
            check_end = b.block
            b.branch(done)
            b.position_at_end(done)
            stores = storage if kind == NUM else (storage,)
            phis = []
            for value in values:
                phi = b.phi(value.type)
                phi.add_incoming(value, check_end)
                phi.add_incoming(ir.Constant(value.type, ir.Undefined), origin)
                phis.append(phi)
            for target, phi in zip(stores, phis):
                b.store(phi, target)
            b.store(bound, flag)
            b.store(ir.Constant(ir.IntType(1), 0), self.dirty[slot])
        # All checks passed: take ownership of object locals (frame slots cleared).
        for slot, storage, flag, word, bound, obj in takes:
            with b.if_then(bound):
                with b.if_then(b.icmp_unsigned('!=', b.and_(word, root.const(1)), root.const(0))):
                    root.incref(obj)               # a deferred/borrowed word: own a reference
                b.store(root.const(root.layout['null_bits']), b.gep(root.locals_pointer, [root.const(slot)]))
            b.store(obj, storage)
            b.store(bound, flag)

    # shorthand
    @property
    def b(self):
        return self.root.b

    def get(self, value_id):
        value_id = self.plan.alias.get(value_id, value_id)
        kind, v = self.vals[value_id]
        if kind == VTUP and not isinstance(v, tuple):
            v = (self.b.extract_value(v, 0), self.b.extract_value(v, 1))
        return kind, v

    def guard(self, ok, pc, stack):
        root, b = self.root, self.root.b
        cont = b.append_basic_block('ok_%d' % pc)
        exit_block = b.append_basic_block('deopt_%d' % pc)
        b.cbranch(ok, cont, exit_block)
        if self.rewind is not None:
            caller_pc, caller_stack, caller = self.rewind
            root.pending.append((exit_block, caller_pc, caller_stack, caller, dict(getattr(caller, 'iter_state', {})), dict(caller.vals)))
        else:
            root.pending.append((exit_block, pc, list(stack), self, dict(getattr(self, 'iter_state', {})), dict(self.vals)))
        b.position_at_end(cont)

    # ---- conversions --------------------------------------------------------
    def as_f64(self, value_id, pc, stack, exact=False, ints=None):
        root, b = self.root, self.root.b
        kind, v = self.get(value_id)
        if kind == F64:
            return v
        if kind == I64:
            if ints is False:
                raise UnsupportedBytecode('typed tier: exact float required')
            if exact:
                self.guard(root.within53(v), pc, stack)
            return b.sitofp(v, root.dbl)
        if kind == NUM:
            isf, i, f = v
            if ints is False:
                self.guard(isf, pc, stack)
                return f
            if exact:
                self.guard(b.or_(isf, root.within53(i)), pc, stack)
            return b.select(isf, f, b.sitofp(i, root.dbl))
        if kind in (OBJ, OWN):
            # Exact float: one load on the hot path. Exact ints convert on a cold branch
            # (kept as a real branch so the float path never pays for int unboxing).
            is_float = root.type_is(v, float)
            hot = b.append_basic_block('f64_float_%d' % pc)
            cold = b.append_basic_block('f64_from_int_%d' % pc)
            done = b.append_basic_block('f64_done_%d' % pc)
            b.cbranch(is_float, hot, cold).set_weights([1000, 1])
            b.position_at_end(hot)
            fval = root.load(v, FLOAT_VALUE, root.dbl)      # only once the type is float
            origin = b.block
            b.branch(done)
            b.position_at_end(cold)
            if ints is False:
                self.guard(ir.Constant(ir.IntType(1), 0), pc, stack)
                converted = ir.Constant(root.dbl, 0.0)
            else:
                ival, int_ok = root.unbox_int(v)
                self.guard(b.and_(int_ok, root.within53(ival)), pc, stack)
                converted = b.sitofp(ival, root.dbl)
            cold_end = b.block
            b.branch(done)
            b.position_at_end(done)
            result = b.phi(root.dbl)
            result.add_incoming(fval, origin)
            result.add_incoming(converted, cold_end)
            return result
        raise UnsupportedBytecode('typed tier: no float for kind %s' % kind)

    def as_i64(self, value_id, pc, stack):
        kind, v = self.get(value_id)
        if kind == I64:
            return v
        if kind in (OBJ, OWN):
            value, ok = self.root.unbox_int(v)
            self.guard(ok, pc, stack)
            return value
        if kind == NUM:
            isf, i, f = v
            self.guard(self.b.not_(isf), pc, stack)
            return i
        raise UnsupportedBytecode('typed tier: no int for kind %s' % kind)

    def as_obj(self, value_id):
        kind, v = self.get(value_id)
        if kind in (OBJ, OWN):
            return v
        raise UnsupportedBytecode('typed tier: object wanted, have %s' % kind)

    def as_bool(self, value_id, pc, stack):
        kind, v = self.get(value_id)
        if kind == BOOL:
            return v
        raise UnsupportedBytecode('typed tier: bool wanted, have %s' % kind)

    # ---- emission -------------------------------------------------------------
    def emit_blocks(self, on_return, entry=None, region=None, entry_values=None, entry_states=None):
        root, b, graph = self.root, self.root.b, self.graph
        self.on_return = on_return
        entry = graph.entry if entry is None else entry
        region = set(graph.blocks) if region is None else region
        self.llvm_blocks = {o: b.append_basic_block('bc%d_%d' % (self.plan.depth, o)) for o in graph.blocks if o in region}
        if not hasattr(self, 'iter_kind'):
            self.classify_iterators()
        self.iter_state = {}
        self.iter_phis = {}
        for offset, block in graph.blocks.items():
            if offset not in region:
                continue
            with b.goto_block(self.llvm_blocks[offset]):
                for param in block.parameters:
                    kind = self.plan.values.get(param.id)
                    self.vals[param.id] = (kind, b.phi(root.ltype(kind), name='s%d' % param.id))
                    if param.id in self.iter_kind:
                        phis = [b.phi(t) for t in self.state_types(self.iter_kind[param.id])]
                        self.iter_phis[param.id] = phis
                        self.iter_state[param.id] = list(phis)
        origin = b.block
        for param in graph.blocks[entry].parameters:
            self.vals[param.id][1].add_incoming(entry_values[param.id], origin)
            for phi, value in zip(self.iter_phis.get(param.id, ()), (entry_states or {}).get(param.id, ())):
                phi.add_incoming(value, origin)
        b.branch(self.llvm_blocks[entry])
        for offset, block in graph.blocks.items():
            if offset not in region:
                continue
            b.position_at_end(self.llvm_blocks[offset])
            stack = [param.id for param in block.parameters]
            for op in block.operations:
                if op.offset in self.plan.unsupported:
                    self.exit_to(op.offset, stack)       # the interpreter runs this op
                    break
                try:
                    stack = self.op(op, stack, block)
                except UnsupportedBytecode as error:
                    if self.rewind is not None:
                        raise                            # the caller blames its call op
                    if getattr(error, 'pc', None) is None:
                        error.pc = op.offset
                    raise
                if stack is None:
                    break

    def exit_to(self, pc, stack_ids):
        """Leave the region: box live state into the frame and continue at pc."""
        root, b = self.root, self.root.b
        exit_block = b.append_basic_block('exit_%d' % pc)
        b.branch(exit_block)
        if self.rewind is not None:
            caller_pc, caller_stack, caller = self.rewind
            root.pending.append((exit_block, caller_pc, caller_stack, caller, dict(getattr(caller, 'iter_state', {})), dict(caller.vals)))
        else:
            root.pending.append((exit_block, pc, [self.plan.alias.get(i, i) for i in stack_ids], self,
                                 dict(self.iter_state), dict(self.vals)))

    def op(self, op, stack, block):
        root, b, plan = self.root, self.root.b, self.plan
        name, arg, pc = op.name, op.attributes.get('oparg'), op.offset
        if name == 'exception_state':
            # Handlers run in the interpreter: every raising path deopts before effects.
            if op is block.operations[-1]:
                self.branch_edges(block)
                return None
            return stack
        before = list(stack)
        args = [a.id for a in op.arguments]
        res = [r.id for r in op.results]
        consumed = contract(op.instruction)[0] if name not in ('copy', 'swap') else 0
        out = []
        last = op is block.operations[-1]
        if pc in plan.generic and name != 'for_iter':
            return self.generic_op(op, stack, block)
        # Owned temporaries consumed by typed ops are released afterwards: only when that
        # provably runs no Python code (checked before the op has any effect).
        owned_inputs = []
        if name in RELEASES_INPUTS and self.rewind is None:
            for value_id in dict.fromkeys(args):
                kind, value = self.get(value_id)
                if kind == OWN:
                    self.guard(root.safe_release(value), pc, before)
                    owned_inputs.append(value)
        if name in ('resume', 'nop', 'copy'):
            pass
        elif name == 'constant':
            value = op.attributes['argval']
            kind = plan.values[res[0]]
            if not root.plan.generator:
                _KEEP.append(value)
            out = [(kind, ir.Constant(root.dbl, value) if kind == F64 else root.const(value) if kind == I64 else root.addr(value))]
        elif name == 'small_int':
            out = [(I64, root.const(op.attributes['argval']))]
        elif name in LOAD_OPS:
            for slot in op.attributes.get('slots', (arg,)):
                if slot in self.args:
                    out.append(self.args[slot])
                    continue
                kind, storage, flag = self.slots[slot]
                self.guard(b.load(flag), pc, before)   # unbound -> interpreter raises
                if kind == NUM:
                    out.append((NUM, tuple(b.load(s) for s in storage)))
                elif kind == OWN and name in ('frame.load', 'frame.load_load', 'frame.load_check'):
                    value = b.load(storage)
                    root.incref(value)                     # LOAD_FAST: a reference of its own
                    out.append((OWN, value))
                elif kind == OWN:
                    out.append((OBJ, b.load(storage)))     # the local keeps ownership
                else:
                    out.append((kind, b.load(storage)))
        elif name in ('frame.store', 'frame.store_store'):
            pairs = [(arg, args[0])] if name == 'frame.store' else list(zip(op.attributes['slots'], reversed(args)))
            for slot, value_id in pairs:
                self.store_local(slot, value_id, pc, before)
        elif name == 'swap':
            stack = list(stack)
            stack[-1], stack[-arg] = stack[-arg], stack[-1]
            if last:
                self.branch_edges(block)
                return None
            return stack
        elif name == 'global.load':
            out = [(OBJ, self.global_load(op, pc, before))]
            if len(res) > 1:
                out.append((NULLK, ir.Constant(root.p, None)))
        elif name == 'call':
            out = [self.call(op, pc, before, args)]
        elif name == 'build_map' and arg == 0:
            value = root.call('PyDict_New', root.p, [])
            with b.if_then(b.icmp_unsigned('==', value, ir.Constant(root.p, None)), likely=False):
                self.sync_out(pc, before)
                self.error_exit(pc, before)
            out = [(OWN, value)]
        elif name == 'get_iter':
            obj = self.as_obj(args[0])
            ok = b.or_(b.or_(root.type_is(obj, range), root.type_is(obj, list)),
                       b.or_(root.type_is(obj, tuple), root.type_is(obj, enumerate)))
            if self.iter_kind.get(res[0]) is None:
                ok = b.or_(ok, root.type_is(obj, type({}.items())))
            self.guard(ok, pc, before)
            if plan.values.get(args[0]) == OWN and plan.iter_source.get(res[0]) == 'enumerate':
                it = obj      # iter(enumerate) is the object itself; ownership moves
            else:
                it = root.call('PyObject_GetIter', root.p, [obj])
                owned = plan.values.get(args[0]) == OWN
                with b.if_then(b.icmp_unsigned('==', it, ir.Constant(root.p, None)), likely=False):
                    prefix = before[:-1]
                    self.sync_out(pc, prefix)
                    if owned:
                        root.decref(obj)
                    self.error_exit(pc, prefix)
                if owned:
                    root.decref(obj)   # a dict item iterator owns the view's dict
            kind = self.iter_kind.get(res[0])
            if kind is not None:
                # The iterator is ours alone (refcount 1, no Python code runs): its position
                # lives in registers and is written back on exits and deopts. An unexpected
                # iterator type resumes the interpreter right after GET_ITER, iterator on the stack.
                if not last:
                    raise UnsupportedBytecode('typed tier: GET_ITER must end its block')
                edge = next(e for e in block.edges if e.kind != 'exception')
                self.vals[res[0]] = (OWN, it)
                self.guard(self.iter_type_ok(kind, it), edge.target, [plan.alias.get(a.id, a.id) for a in edge.arguments])
                self.iter_state[res[0]] = self.load_state(kind, it)
            out = [(OWN, it)]
        elif name == 'for_iter':
            self.for_iter(op, stack, block)
            return None
        elif name == 'unpack':
            kind, obj = self.get(args[0])
            if kind == VTUP:
                index, item = obj
                out = [(OBJ, item), (I64, index)]
            elif pc in plan.float_sites:
                out = self.unpack_floats(obj, arg, pc, before)
            elif kind == OWN:
                # Unpack an owned tuple/list: every item gets its own reference, then the
                # container is released (exact tuple/list whose items are all shared).
                n = arg
                is_tuple = root.type_is(obj, tuple)
                self.guard(b.or_(is_tuple, root.type_is(obj, list)), pc, before)
                self.guard(b.icmp_unsigned('==', root.load(obj, 16), root.const(n)), pc, before)
                items = b.bitcast(b.select(is_tuple, b.gep(obj, [root.const(32)]), root.load(obj, 24, root.p)), root.p.as_pointer())
                out = []
                for i in range(n):
                    item = b.load(b.gep(items, [root.const(n - 1 - i)]))
                    root.incref(item)
                    out.append((OWN, item))
                root.decref(obj)
            else:
                if kind == OWN:
                    raise UnsupportedBytecode('typed tier: unpack of owned value')
                n = arg
                is_tuple = root.type_is(obj, tuple)
                is_list = root.type_is(obj, list)
                self.guard(b.or_(is_tuple, is_list), pc, before)
                self.guard(b.icmp_unsigned('==', root.load(obj, 16), root.const(n)), pc, before)
                items = b.select(is_tuple, b.gep(obj, [root.const(32)]), root.load(obj, 24, root.p))
                items = b.bitcast(items, root.p.as_pointer())
                out = [(OBJ, b.load(b.gep(items, [root.const(n - 1 - i)]))) for i in range(n)]
        elif name == 'binary':
            out = [self.binary(op, before, args)]
        elif name == 'compare':
            out = [(BOOL, self.compare(op, before, args))]
        elif name == 'is':
            left, right = (self.boxed_borrow(i, pc, before)[0] for i in args)
            same = b.icmp_unsigned('==', left, right)
            out = [(BOOL, b.not_(same) if arg else same)]
        elif name == 'to_bool':
            kind, v = self.get(args[0])
            if kind == BOOL:
                out = [(BOOL, v)]
            elif kind == I64:
                out = [(BOOL, b.icmp_signed('!=', v, root.const(0)))]
            elif kind == F64:
                out = [(BOOL, b.fcmp_unordered('!=', v, ir.Constant(root.dbl, 0.0)))]
            elif kind == OBJ and plan.feedback.get(pc) == 'TO_BOOL_INT':
                out = [(BOOL, b.icmp_signed('!=', self.as_i64(args[0], pc, before), root.const(0)))]
            else:
                raise UnsupportedBytecode('typed tier: to_bool of %s' % kind)
        elif name == 'unary':
            opname = op.instruction.opname
            kind, v = self.get(args[0])
            if opname == 'UNARY_NOT':
                out = [(BOOL, b.not_(self.as_bool(args[0], pc, before)))]
            elif opname == 'UNARY_NEGATIVE' and kind == F64:
                out = [(F64, b.fneg(v))]
            elif opname == 'UNARY_NEGATIVE' and kind == I64:
                out = [(I64, b.sub(root.const(0), v))]
            else:
                raise UnsupportedBytecode('typed tier: unary ' + opname)
        elif name == 'branch':
            self.branch(op, before, args, block)
            return None
        elif name == 'store_subscr':
            self.store_subscr(op, before, args)
        elif name == 'null':
            out = [(NULLK, ir.Constant(root.p, None))]
        elif name == 'frame.take':
            kind, storage, flag = self.slots[arg]
            if kind != OWN:
                raise UnsupportedBytecode('typed tier: take of an unboxed local')
            value = b.select(b.load(flag), b.load(storage), ir.Constant(root.p, None))
            b.store(ir.Constant(ir.IntType(1), 0), flag)          # the stack owns it now
            out = [(MAYBE, value)]
        elif name == 'frame.store_load':
            stored, loaded = op.attributes['slots']
            self.store_local(stored, args[0], pc, before)
            kind, storage, flag = self.slots[loaded]
            self.guard(b.load(flag), pc, before)
            if kind == OWN:
                value = b.load(storage)
                root.incref(value)
                out = [(OWN, value)]
            elif kind == NUM:
                out = [(NUM, tuple(b.load(x) for x in storage))]
            else:
                out = [(kind, b.load(storage))]
        elif name == 'list_append':
            container = self.as_obj(args[0])
            self.guard(root.type_is(container, list), pc, before)
            kind, value = self.get(args[1])
            if kind == OWN:
                item, release = value, True
            elif kind == OBJ:
                item, release = value, False
            else:
                item, release = self.boxed_borrow(args[1], pc, before)
            status = root.call('PyList_Append', root.i32, [container, item])   # C only; nothing released
            if release:
                root.decref(item)
            with b.if_then(b.icmp_signed('<', status, ir.Constant(root.i32, 0)), likely=False):
                root.call('Py_FatalError', ir.VoidType(), [root.cstring(b'typed tier: list append failed')])
        elif name in ('cell.copy_free', 'cell.new'):
            pass                                           # prelude before RESUME: already done
        elif name == 'cell.get':
            cell = root.raw(b.load(b.gep(root.locals_pointer, [root.const(arg)])))
            self.guard(root.type_is(cell, type((lambda: cell).__closure__[0]) if False else _CELL_TYPE), pc, before)
            value = root.load(cell, 16, root.p)
            self.guard(b.icmp_unsigned('!=', value, ir.Constant(root.p, None)), pc, before)   # unbound: interpreter raises
            root.incref(value)
            out = [(OWN, value)]
        elif name == 'cell.set':
            cell = root.raw(b.load(b.gep(root.locals_pointer, [root.const(arg)])))
            self.guard(root.type_is(cell, _CELL_TYPE), pc, before)
            old = root.load(cell, 16, root.p)
            has_old = b.icmp_unsigned('!=', old, ir.Constant(root.p, None))
            self.guard(self.release_ok(has_old, old), pc, before)
            kind, value = self.get(args[0])
            if kind == OBJ:
                root.incref(value)
            elif kind != OWN:
                value = self.boxed_borrow(args[0], pc, before)[0] if kind not in (I64, F64, NUM, BOOL) else (
                    b.select(value, root.addr(True), root.addr(False)) if kind == BOOL else root.box(kind, value))
            b.store(value, root.field(cell, 16, root.p))
            with b.if_then(has_old):
                root.decref(old)
        elif name in ('pop_top', 'pop'):
            kind, value = self.get(args[0])
            if kind == OWN:
                self.guard(root.safe_release(value), pc, before)
                root.decref(value)
        elif name == 'load_attr':
            obj = self.as_obj(args[0])
            if plan.values.get(args[0]) == OWN:
                raise UnsupportedBytecode('typed tier: attribute of an owned temporary')
            self.guard(root.type_is(obj, list), pc, before)
            method = root.call('PyObject_GetAttr', root.p, [obj, root.addr(op.attributes['argval'])])
            self.guard(b.icmp_unsigned('!=', method, ir.Constant(root.p, None)), pc, before)
            out = [(OWN, method)]
        elif name == 'build_slice':
            parts = [self.get(value_id) for value_id in args]
            if arg == 2:
                parts.append((OBJ, root.addr(None)))
            for kind, value in parts:
                if kind not in (I64, OBJ):
                    raise UnsupportedBytecode('typed tier: slice part %s' % kind)
                if kind == OBJ:   # only None or exact ints: building the slice runs no Python code
                    self.guard(b.or_(root.type_is(value, int), b.icmp_unsigned('==', value, root.addr(None))), pc, before)
            out = [(VSLICE, tuple(parts))]
        elif name == 'store_slice' and self.get(args[0])[0] == VSUB:
            self.store_reversed_prefix(op, before, args)
        elif name == 'store_slice':
            value_id, container_id, start_id, stop_id = args
            container = self.as_obj(container_id)
            vkind, value = self.get(value_id)
            self.guard(root.type_is(container, list), pc, before)
            self.guard(b.or_(root.type_is(value, list), root.type_is(value, tuple)), pc, before)
            # Replaced items are released: every item must be safe to release.
            self.guard(root.items_safe(container), pc, before)
            start, start_owned = self.boxed_borrow(start_id, pc, before)
            stop, stop_owned = self.boxed_borrow(stop_id, pc, before)
            for bound in (start, stop):
                self.guard(b.or_(root.type_is(bound, int), b.icmp_unsigned('==', bound, root.addr(None))), pc, before)
            piece = root.call('PySlice_New', root.p, [start, stop, root.addr(None)])
            for bound, owned in ((start, start_owned), (stop, stop_owned)):
                if owned:
                    root.decref(bound)
            root.check_alloc(piece)
            status = root.call('PyObject_SetItem', root.i32, [container, piece, value])
            root.decref(piece)
            with b.if_then(b.icmp_signed('<', status, ir.Constant(root.i32, 0)), likely=False):
                root.call('Py_FatalError', ir.VoidType(), [root.cstring(b'typed tier: slice store failed')])
            if vkind == OWN:
                self.guard(root.safe_release(value), pc, before)   # items now also held by container
                root.decref(value)
        elif name == 'pop_iter':
            it_id = plan.alias.get(args[0], args[0])
            kind, it = self.get(it_id)
            if it_id not in self.iter_kind:
                with b.if_then(root.type_is(it, type(iter({}.items())))):
                    self.guard(self.dict_item_iter_safe(it, closing=True), pc, before)
            root.decref(it)
        elif name == 'jump':
            if op.instruction.opname == 'JUMP_BACKWARD' and self.rewind is None:
                b.store(b.add(b.load(root.progress), root.const(1)), root.progress)
                exit_block = b.append_basic_block('events_%d' % pc)
                cont = b.append_basic_block('loop_%d' % pc)
                b.cbranch(root.events_pending(), exit_block, cont)
                root.pending.append((exit_block, pc, list(before), self, dict(self.iter_state), dict(self.vals)))
                b.position_at_end(cont)
            elif op.instruction.opname == 'JUMP_BACKWARD':
                raise UnsupportedBytecode('typed tier: loops in inlined callees')
        elif name == 'return':
            self.on_return(self, args[0], pc, before)
            return None
        else:
            raise UnsupportedBytecode('typed tier: emit ' + name)
        for value in owned_inputs:
            root.decref(value)
        for value_id, value in zip(res, out):
            self.vals[value_id] = value
        stack = list(stack)
        if consumed:
            del stack[-consumed:]
        stack.extend(res)
        if last:
            self.branch_edges(block)
            return None
        return stack

    # ---- generic ops: run in place through the C API at a sync point ---------------
    def generic_op(self, op, stack, block):
        root, b, plan = self.root, self.root.b, self.plan
        name, arg, pc = op.name, op.attributes.get('oparg'), op.offset
        before = list(stack)
        args = [plan.alias.get(a.id, a.id) for a in op.arguments]
        res = [r.id for r in op.results]
        consumed = contract(op.instruction)[0]
        prefix = before[:-consumed] if consumed else before
        last = op is block.operations[-1]
        # Python code may run: values left on the stack must not be borrowed or virtual.
        if self.rewind is not None:
            self.exit_to(pc, before)
            return None
        prefix_kinds = {self.get(i)[0] for i in prefix}
        virtual = prefix_kinds.intersection((VSLICE, VSUB, VCOPY, VTUP))
        if not plan.generator and not virtual and self.guarded_builtin(op, before, args, prefix, prefix_kinds):
            if last:
                self.branch_edges(block)
                return None
            return prefix + res
        if virtual or OBJ in prefix_kinds:
            raise UnsupportedBytecode('typed tier: generic op cannot sync live stack values')
        # Every operand becomes a strong reference for the duration of the op.
        operands = []      # (object pointer, release after?)
        for value_id in args:
            kind, value = self.get(value_id)
            if kind == OWN:
                operands.append((value, True))
            elif kind == OBJ:
                root.incref(value)
                operands.append((value, True))
            elif kind == NULLK:
                operands.append((ir.Constant(root.p, None), False))
            elif kind == MAYBE:
                operands.append((value, 'maybe'))
            elif kind == BOOL:
                operands.append((b.select(value, root.addr(True), root.addr(False)), False))
            else:
                operands.append((root.box(kind, value), True))
        after = prefix + res
        safe = self.sync_free(op, operands, args)
        fast_block = b.append_basic_block('nosync_%d' % pc)
        slow_block = b.append_basic_block('sync_%d' % pc)
        joined = b.append_basic_block('generic_done_%d' % pc)
        if safe is None:
            b.branch(slow_block)
        else:
            b.cbranch(safe, fast_block, slow_block).set_weights([100, 1])
        merges = []
        saved_state = dict(self.iter_state)
        for path in ('fast', 'slow'):
            b.position_at_end(fast_block if path == 'fast' else slow_block)
            if path == 'fast' and safe is None:
                b.unreachable()
                continue
            self.iter_state = dict(saved_state)
            if path == 'slow':
                self.sync_out(pc, prefix)
            result, failed, kind, keep = self.c_api(op, operands)
            for (value, release), kept in zip(operands, keep):
                if release == 'maybe' and not kept:
                    with b.if_then(b.icmp_unsigned('!=', value, ir.Constant(root.p, None))):
                        root.decref(value)
                elif release and not kept:
                    root.decref(value)             # CPython's op consumed its inputs (fast: provably safe)
            failure = b.append_basic_block('generic_error_%s_%d' % (path, pc))
            success = b.append_basic_block('generic_ok_%s_%d' % (path, pc))
            b.cbranch(failed, failure, success)
            b.position_at_end(failure)
            if path == 'fast':
                self.sync_out(pc, prefix)          # no Python ran: our state is current; sync, then raise
            self.error_exit(pc, prefix)
            b.position_at_end(success)
            method_self = None
            if kind is not None:
                self.vals[res[0]] = (kind, result)
                if name == 'load_attr' and len(res) == 2:
                    method_self = self._method_self
                    self.vals[res[1]] = (MAYBE, method_self)
            if path == 'slow':
                self.sync_in(root.next_pc[pc], after)
            merges.append((result if kind is not None else None, b.block, dict(self.iter_state), method_self))
            b.branch(joined)
        b.position_at_end(joined)
        if kind is not None:
            phi = b.phi(root.ltype(kind))
            for value, block_end, _, _ in merges:
                phi.add_incoming(value, block_end)
            self.vals[res[0]] = (kind, phi)
            if name == 'load_attr' and len(res) == 2:
                self_phi = b.phi(root.p)
                for _, block_end, _, method_self in merges:
                    self_phi.add_incoming(method_self, block_end)
                self.vals[res[1]] = (MAYBE, self_phi)
        # Iterator positions may differ per path (the slow path reloads them).
        if len(merges) == 2:
            for value_id in list(self.iter_state):
                first, second = merges[0][2].get(value_id), merges[1][2].get(value_id)
                if first is None or second is None:
                    continue
                if any(x is not y for x, y in zip(first, second)):
                    phis = []
                    for x, y in zip(first, second):
                        phi = b.phi(x.type)
                        phi.add_incoming(x, merges[0][1]); phi.add_incoming(y, merges[1][1])
                        phis.append(phi)
                    self.iter_state[value_id] = phis
                else:
                    self.iter_state[value_id] = list(first)
        else:
            self.iter_state = merges[-1][2]
        if last:
            self.branch_edges(block)
            return None
        return after

    def guarded_builtin(self, op, before, args, prefix, prefix_kinds):
        """Lower callback-free builtin operations, resuming CPython on a guard miss."""
        root, b, plan = self.root, self.b, self.plan
        name, pc = op.name, op.offset
        feedback = plan.feedback.get(pc)
        res = [value.id for value in op.results]
        # Cover negative list indexing in expressions such as len(items[-1]),
        # where the live borrowed callee makes a generic frame sync impossible.
        if name == 'binary' and op.attributes['oparg'] == SUBSCR and OBJ in prefix_kinds:
            container_kind, container = self.get(args[0])
            index_kind, index = self.get(args[1])
            if container_kind != OBJ or index_kind != I64 or not isinstance(index, ir.Constant) or index.constant != -1:
                return False
            self.guard(root.type_is(container, list), pc, before)
            size = root.load(container, 16)
            self.guard(b.icmp_signed('>', size, root.const(0)), pc, before)
            items = b.bitcast(root.load(container, 24, root.p), root.p.as_pointer())
            item = b.load(b.gep(items, [b.sub(size, root.const(1))]))
            root.incref(item)
            self.vals[res[0]] = (OWN, item)
            return True
        if name == 'to_bool' and feedback == 'TO_BOOL_LIST' and self.get(args[0])[0] == OBJ:
            obj = self.get(args[0])[1]
            self.guard(root.type_is(obj, list), pc, before)
            self.vals[res[0]] = (BOOL, b.icmp_signed('!=', root.load(obj, 16), root.const(0)))
            return True
        if name == 'load_attr' and res[0] in plan.list_method_loads and self.get(args[0])[0] == OBJ:
            attribute = plan.list_method_loads[res[0]]
            receiver = self.get(args[0])[1]
            self.guard(root.type_is(receiver, list), pc, before)
            self.vals[res[0]] = (OWN, self.list_descriptor(attribute, pc, before))
            root.incref(receiver)
            self.vals[res[1]] = (MAYBE, receiver)
            return True
        if name != 'call':
            return False
        if (feedback == 'CALL_LEN' and len(args) == 3 and self.get(args[1])[0] == NULLK
                and plan.globals.get(args[0]) is len):
            kind, value = self.get(args[2])
            if kind not in (OBJ, OWN):
                return False
            actual = self.get(args[0])[1]
            self.guard(b.icmp_unsigned('==', actual, root.addr(len)), pc, before)
            scalar = b.or_(root.type_is(value, str), root.type_is(value, bytes))
            sequence = b.or_(root.type_is(value, list), root.type_is(value, tuple))
            if kind == OWN:
                # Releasing the last reference to a container can destroy its items.
                shared = b.icmp_signed('!=', root.load(value, 0, root.i32), ir.Constant(root.i32, 1))
                sequence = b.and_(shared, sequence)
            self.guard(b.or_(scalar, sequence), pc, before)
            result = root.box_int(root.load(value, 16))
            if kind == OWN:
                root.decref(value)
            with b.if_then(b.icmp_unsigned('==', result, ir.Constant(root.p, None)), likely=False):
                self.sync_out(pc, prefix)
                self.error_exit(pc, prefix)
            self.vals[res[0]] = (OWN, result)
            return True
        # A borrowed stack value may refer to an item in the list being mutated.
        if OBJ in prefix_kinds:
            return False
        method = plan.list_method_loads.get(args[0])
        valid = ((method == 'pop' and len(args) == 2 and feedback == 'CALL_METHOD_DESCRIPTOR_FAST')
                 or (method == 'append' and len(args) == 3 and feedback == 'CALL_LIST_APPEND'))
        if not valid or self.get(args[1])[0] != MAYBE or self.get(args[0])[0] != OWN:
            return False
        if method == 'append' and self.get(args[2])[0] not in (OBJ, OWN):
            return False
        callee, receiver = (self.get(arg)[1] for arg in args[:2])
        null = ir.Constant(root.p, None)
        self.guard(b.icmp_unsigned('!=', receiver, null), pc, before)
        self.guard(root.type_is(receiver, list), pc, before)
        self.guard(root.type_is(callee, type(list.append)), pc, before)
        definition = root.static_word(_LIST_DESCRIPTOR_DEFS[method])
        self.guard(b.icmp_unsigned('==', root.load(callee, 40), definition), pc, before)
        self.guard(b.icmp_signed('!=', root.load(receiver, 0, root.i32), ir.Constant(root.i32, 1)), pc, before)
        if method == 'pop':
            size = root.load(receiver, 16)
            allocated = root.load(receiver, 32)
            index = b.sub(size, root.const(1))
            inline = b.and_(b.icmp_signed('>', index, root.const(0)),
                            b.icmp_signed('>=', index, b.ashr(allocated, root.const(1))))
            self.guard(inline, pc, before)
            items = b.bitcast(root.load(receiver, 24, root.p), root.p.as_pointer())
            result = b.load(b.gep(items, [index]))
            b.store(index, root.field(receiver, 16, root.word))
        else:
            kind, value = self.get(args[2])
            status = root.call('PyList_Append', root.i32, [receiver, value])
            with b.if_then(b.icmp_signed('<', status, ir.Constant(root.i32, 0)), likely=False):
                self.sync_out(pc, prefix)
                # The fused bytecode gives up its argument before its receiver.
                if kind == OWN:
                    root.decref(value)
                root.decref(receiver)
                root.decref(callee)
                self.error_exit(pc, prefix)
            if kind == OWN:
                root.decref(value)
            result = root.addr(None)
        root.decref(receiver)
        root.decref(callee)
        self.vals[res[0]] = (OWN, result)
        if method == 'pop':
            # CALL_METHOD_DESCRIPTOR_FAST handles pending events after the pop,
            # before the caller can consume its result or mutate another list.
            with b.if_then(root.events_pending(), likely=False):
                after = prefix + res
                self.sync_out(pc, after)
                words = [self.materialize(value_id) for value_id in after]
                root.publish_stack(words)
                status = root.call('_Py_HandlePending', root.i32, [root.thread])
                with b.if_then(b.icmp_signed('!=', status, ir.Constant(root.i32, 0)), likely=False):
                    root.clear_executor()
                    b.ret(null)
                root.leave(root.next_pc[pc], words)
        return True

    def list_descriptor(self, attribute, pc, before):
        """Return an owned exact-list descriptor, caching its immutable lookup per entry."""
        root, b = self.root, self.b
        cache = self.list_descriptors.get(attribute)
        null = ir.Constant(root.p, None)
        if cache is None:
            cache = root.entry_alloca(root.p)
            root.null_at_entry.append(cache)
            self.list_descriptors[attribute] = cache
        descriptor = b.load(cache)
        cached = b.block
        miss = b.append_basic_block('list_method_lookup')
        done = b.append_basic_block('list_method_known')
        b.cbranch(b.icmp_unsigned('==', descriptor, null), miss, done).set_weights([1, 100])
        b.position_at_end(miss)
        found = root.call('_PyType_Lookup', root.p, [root.addr(list), root.addr(attribute)])
        self.guard(b.icmp_unsigned('!=', found, null), pc, before)
        b.store(found, cache)
        resolved = b.block
        b.branch(done)
        b.position_at_end(done)
        method = b.phi(root.p)
        method.add_incoming(descriptor, cached)
        method.add_incoming(found, resolved)
        root.incref(method)
        return method

    def sync_free(self, op, operands, arg_ids):
        """i1: this op calls no Python code and releases nothing with a finalizer, so it
        can run without syncing the frame. None when it never qualifies."""
        root, b = self.root, self.root.b
        name, arg = op.name, op.attributes.get('oparg')
        objs = [value for value, _ in operands]
        true = ir.Constant(ir.IntType(1), 1)

        def exact(obj, types):
            result = ir.Constant(ir.IntType(1), 0)
            for t in types:
                result = b.or_(result, root.type_is(obj, t))
            return result

        def all_exact(values, types):
            result = true
            for v in values:
                result = b.and_(result, exact(v, types))
            return result
        # owned inputs are released by the op: each must be provably finalizer-free
        owned_ok = true
        for index, (value_id, (value, release)) in enumerate(zip(arg_ids, operands)):
            if self.get(value_id)[0] == MAYBE:
                null = ir.Constant(root.p, None)
                is_null = b.icmp_unsigned('==', value, null)
                owned_ok = b.and_(owned_ok, b.or_(is_null, root.safe_release(b.select(is_null, root.addr(None), value))))
                continue
            if self.get(value_id)[0] != OWN or (name == 'call' and index == 0):
                continue
            owned_ok = b.and_(owned_ok, root.safe_release(value))   # finalizer-free release only
        if name in ('build_tuple', 'build_list'):
            return true
        if name in ('binary', 'compare'):
            if name == 'binary' and arg == SUBSCR:
                key_ok = exact(objs[1], (int, str, float, bool))
                container = b.or_(exact(objs[0], (dict,)), b.and_(exact(objs[0], (str, tuple, bytes, list)), exact(objs[1], (int,))))
                # a defaultdict runs its factory only for a missing key
                dd = b.and_(root.type_is(objs[0], _collections.defaultdict), key_ok)
                check = b.append_basic_block('dd_key_check')
                done = b.append_basic_block('dd_key_done')
                origin = b.block
                b.cbranch(dd, check, done)
                b.position_at_end(check)
                found = root.call('PyDict_GetItemWithError', root.p, [objs[0], objs[1]])
                present = b.icmp_unsigned('!=', found, ir.Constant(root.p, None))
                check_end = b.block
                b.branch(done)
                b.position_at_end(done)
                dd_ok = b.phi(ir.IntType(1))
                dd_ok.add_incoming(ir.Constant(ir.IntType(1), 0), origin); dd_ok.add_incoming(present, check_end)
                return b.and_(owned_ok, b.or_(b.and_(container, key_ok), dd_ok))
            return b.and_(owned_ok, all_exact(objs[:2], (int, float, str, bool, bytes)))
        if name == 'to_bool':
            return b.and_(owned_ok, exact(objs[0], _SCALARS + (list, tuple, dict)))
        if name == 'contains':
            item_ok = exact(objs[0], (int, str, float, bool))
            container = b.or_(exact(objs[1], (dict, set, frozenset)), b.and_(exact(objs[1], (str,)), exact(objs[0], (str,))))
            return b.and_(owned_ok, b.and_(item_ok, container))
        if name in ('format_simple', 'convert'):
            return b.and_(owned_ok, exact(objs[0], (int, float, str, bool)))
        if name == 'build_string':
            return b.and_(owned_ok, all_exact(objs, (str,)))
        if name == 'load_attr':
            attribute = op.attributes['argval']
            if attribute.startswith('__'):
                return None
            receiver = objs[0]
            module_ok = root.type_is(receiver, types.ModuleType)
            builtin_ok = exact(receiver, tuple(_SAFE_METHODS))
            ok = b.or_(module_ok, builtin_ok)
            if attribute not in {n for names in _SAFE_METHODS.values() for n in names}:
                ok = module_ok
            # a module attribute must already be in the module dict (no __getattr__ hook runs)
            mod_block = b.append_basic_block('mod_attr_check')
            done = b.append_basic_block('mod_attr_done')
            origin = b.block
            b.cbranch(module_ok, mod_block, done)
            b.position_at_end(mod_block)
            module_dict = root.load(receiver, 16, root.p)        # PyModuleObject.md_dict
            found = root.call('PyDict_GetItemWithError', root.p, [module_dict, root.addr(attribute)])
            present = b.icmp_unsigned('!=', found, ir.Constant(root.p, None))
            mod_end = b.block
            b.branch(done)
            b.position_at_end(done)
            in_dict = b.phi(ir.IntType(1))
            in_dict.add_incoming(true, origin); in_dict.add_incoming(present, mod_end)
            return b.and_(owned_ok, b.and_(ok, in_dict))
        if name == 'store_subscr':
            value, container, key = objs
            ok = b.and_(exact(container, (dict, _collections.defaultdict)), exact(key, (int, str, float, bool)))
            check = b.append_basic_block('dict_key_check')
            lookup = b.append_basic_block('dict_old_check')
            done = b.append_basic_block('dict_old_done')
            origin = b.block
            b.cbranch(ok, check, done)
            b.position_at_end(check)
            safe_lookup = root.dict_lookup_safe(container)
            checked = b.block
            b.cbranch(safe_lookup, lookup, done)
            b.position_at_end(lookup)
            old = root.call('PyDict_GetItemWithError', root.p, [container, key])
            fresh = b.icmp_unsigned('==', old, ir.Constant(root.p, None))
            replace_ok = b.or_(fresh, exact(b.select(fresh, root.addr(0), old), _SCALARS))
            check_end = b.block
            b.branch(done)
            b.position_at_end(done)
            result = b.phi(ir.IntType(1))
            result.add_incoming(ir.Constant(ir.IntType(1), 0), origin)
            result.add_incoming(ir.Constant(ir.IntType(1), 0), checked)
            result.add_incoming(replace_ok, check_end)
            return b.and_(owned_ok, result)
        if name == 'call':
            callee, self_or_null = objs[0], objs[1]
            rest = objs[2:]

            def method_args_ok(receiver):
                result = all_exact(rest, _SCALARS + (list, tuple))
                if not rest:
                    return result
                # Hashing the argument and comparing resident keys must both be callback-free.
                is_dict = root.type_is(receiver, dict)
                check = b.append_basic_block('dict_method_keys')
                done = b.append_basic_block('dict_method_args')
                origin = b.block
                b.cbranch(b.and_(result, is_dict), check, done)
                b.position_at_end(check)
                safe_key = exact(rest[0], _SCALARS)
                safe_lookup = b.and_(safe_key, root.dict_lookup_safe(receiver))
                checked = b.block
                b.branch(done)
                b.position_at_end(done)
                ok = b.phi(ir.IntType(1))
                ok.add_incoming(result, origin)
                ok.add_incoming(safe_lookup, checked)
                return ok
            # Dispatch on the callee's type, then a switch on its identity: a few compares per call.
            i1 = ir.IntType(1)
            false = ir.Constant(i1, 0)
            done = b.append_basic_block('call_safe_done')
            incoming = []
            no_self = b.icmp_unsigned('==', self_or_null, ir.Constant(root.p, None))
            bm_block = b.append_basic_block('call_builtin')
            descr_block = b.append_basic_block('call_descr')
            other = b.block
            kind_switch = b.switch(root.switch_address(root.load(callee, 8)), done)
            incoming.append((false, other))
            kind_switch.add_case(root.switch_offset(id(type(len))), bm_block)
            kind_switch.add_case(root.switch_offset(id(type(str.join))), descr_block)
            # builtin function or bound C method (both builtin_function_or_method)
            b.position_at_end(bm_block)
            method_block = b.append_basic_block('call_bound_method')
            groups = {}
            for function, (low, high, accepted) in _SAFE_BUILTINS.items():
                if low <= len(rest) <= high:
                    groups.setdefault(accepted, []).append(function)
            targets = [(b.append_basic_block('call_builtin_args'), accepted, functions)
                       for accepted, functions in groups.items()]
            # Builtin callable objects (unlike builtin type objects) also live
            # on the heap. Only the in-image cases may enter an LLVM switch.
            fixed = []
            low, high = _PYTHON_IMAGE
            for block, _, functions in targets:
                heap = []
                for function in functions:
                    if root.relocatable and not low <= id(function) < high:
                        heap.append(b.icmp_unsigned('==', callee, root.addr(function)))
                    else:
                        fixed.append((id(function), block))
                if heap:
                    match, *others = heap
                    for other in others:
                        match = b.or_(match, other)
                    following = b.append_basic_block('call_builtin_next')
                    b.cbranch(match, block, following)
                    b.position_at_end(following)
            fn_switch = b.switch(root.switch_address(b.ptrtoint(callee, root.word)), method_block)
            for address, block in fixed:
                fn_switch.add_case(root.switch_offset(address), block)
            for block, accepted, _ in targets:
                b.position_at_end(block)
                incoming.append((b.and_(no_self, all_exact(rest, accepted)), b.block))
                b.branch(done)
            b.position_at_end(method_block)
            known_block = b.append_basic_block('call_bound_known')
            ml_switch = b.switch(root.switch_address(root.load(callee, 16)), done)
            incoming.append((false, b.block))
            for address in _SAFE_METHOD_DEFS:
                ml_switch.add_case(root.switch_offset(address), known_block)
            b.position_at_end(known_block)
            receiver = root.load(callee, 24, root.p)
            known = b.and_(no_self, exact(receiver, tuple(_SAFE_METHODS)))
            if self.get(arg_ids[0])[0] == OWN:
                # releasing the bound method releases its receiver: keep that finalizer-free too
                shared = b.icmp_signed('!=', root.load(receiver, 0, root.i32), ir.Constant(root.i32, 1))
                known = b.and_(known, b.or_(shared, root.type_is(receiver, str)))
            incoming.append((b.and_(known, method_args_ok(receiver)), b.block))
            b.branch(done)
            # LOAD_ATTR method form: a C method descriptor with an exact-builtin receiver
            b.position_at_end(descr_block)
            dknown_block = b.append_basic_block('call_descr_known')
            dl_switch = b.switch(root.switch_address(root.load(callee, 40)), done)          # PyMethodDescrObject.d_method
            incoming.append((false, b.block))
            for address in _SAFE_METHOD_DEFS:
                dl_switch.add_case(root.switch_offset(address), dknown_block)
            b.position_at_end(dknown_block)
            # Calling an unbound descriptor explicitly leaves the self slot NULL.
            receiver = b.select(no_self, root.addr(None), self_or_null)
            dknown = b.and_(b.not_(no_self), exact(receiver, tuple(_SAFE_METHODS)))
            incoming.append((b.and_(dknown, method_args_ok(receiver)), b.block))
            b.branch(done)
            b.position_at_end(done)
            safe = b.phi(i1)
            for value, block in incoming:
                safe.add_incoming(value, block)
            return b.and_(owned_ok, safe)
        return None

    def c_api(self, op, operands):
        """Emit the op through the C API. Returns (result, failed i1, result kind,
        per-operand 'reference moved into the result' flags)."""
        root, b = self.root, self.root.b
        name, arg = op.name, op.attributes.get('oparg')
        objs = [value for value, _ in operands]
        null = ir.Constant(root.p, None)
        keep = [False] * len(objs)

        def is_null(x):
            return b.icmp_unsigned('==', x, null)
        if name in ('call', 'call_kw'):
            callee, self_or_null = objs[0], objs[1]
            rest = objs[2:]
            kwnames = null
            if name == 'call_kw':
                kwnames, rest = rest[-1], rest[:-1]
                keyword_count = len(op.instruction.argval) if isinstance(op.instruction.argval, tuple) else None
            argv = root.entry_alloca(ir.ArrayType(root.p, len(rest) + 1))
            b.store(self_or_null, b.gep(argv, [root.const(0), root.const(0)]))
            for n, value in enumerate(rest):
                b.store(value, b.gep(argv, [root.const(0), root.const(n + 1)]))
            has_self = b.icmp_unsigned('!=', self_or_null, null)
            first = b.select(has_self, b.gep(argv, [root.const(0), root.const(0)]), b.gep(argv, [root.const(0), root.const(1)]))
            total = b.add(root.const(len(rest)), b.zext(has_self, root.word))
            if name == 'call_kw':
                # nargsf counts positional values only; keyword values follow them.
                total = b.sub(total, root.load(kwnames, 16))
            result = root.call('PyObject_Vectorcall', root.p, [callee, first, total, kwnames])
            return result, is_null(result), OWN, keep
        if name == 'load_attr':
            attribute = root.addr(op.attributes['argval'])
            if len(op.results) != 2:
                result = root.call('PyObject_GetAttr', root.p, [objs[0], attribute])
                return result, is_null(result), OWN, keep
            # Generic getattr on a type without instance dict that finds a method descriptor:
            # CPython leaves (descriptor, self) and calls it unbound. Otherwise the bound attribute.
            obj = objs[0]
            typ = root.load(obj, 8, root.p)
            generic = b.icmp_unsigned('==', root.load(typ, 144), root.static_word(_GENERIC_GETATTR))
            no_dict = b.icmp_signed('==', root.load(typ, 288), root.const(0))
            look = b.append_basic_block('method_lookup')
            fast = b.append_basic_block('method_unbound')
            slow = b.append_basic_block('method_bound')
            done = b.append_basic_block('method_done')
            b.cbranch(b.and_(generic, no_dict), look, slow)
            b.position_at_end(look)
            descr = root.call('_PyType_Lookup', root.p, [typ, attribute])       # borrowed; no Python code
            found = b.icmp_unsigned('!=', descr, null)
            safe_descr = b.select(found, descr, root.addr(None))
            flags = root.load(root.load(safe_descr, 8, root.p), 168, root.i32)
            is_method = b.and_(found, b.icmp_unsigned('!=', b.and_(flags, ir.Constant(root.i32, 1 << 17)),
                                                      ir.Constant(root.i32, 0)))
            b.cbranch(is_method, fast, slow)
            b.position_at_end(fast)
            root.incref(descr)
            root.incref(obj)
            fast_end = b.block
            b.branch(done)
            b.position_at_end(slow)
            bound = root.call('PyObject_GetAttr', root.p, [obj, attribute])
            slow_end = b.block
            b.branch(done)
            b.position_at_end(done)
            result = b.phi(root.p)
            result.add_incoming(descr, fast_end)
            result.add_incoming(bound, slow_end)
            self._method_self = b.phi(root.p)
            self._method_self.add_incoming(obj, fast_end)
            self._method_self.add_incoming(null, slow_end)
            return result, is_null(result), OWN, keep
        if name == 'store_attr':
            status = root.call('PyObject_SetAttr', root.i32, [objs[1], root.addr(op.attributes['argval']), objs[0]])
            return None, b.icmp_signed('<', status, ir.Constant(root.i32, 0)), None, keep
        if name == 'store_subscr':
            status = root.call('PyObject_SetItem', root.i32, [objs[1], objs[2], objs[0]])
            return None, b.icmp_signed('<', status, ir.Constant(root.i32, 0)), None, keep
        if name == 'binary':
            if arg == SUBSCR:
                result = root.call('PyObject_GetItem', root.p, [objs[0], objs[1]])
            else:
                base = _BINARY_API.get(arg) or _BINARY_API[arg - 13]
                api = ('PyNumber_InPlace' if arg >= 13 else 'PyNumber_') + base
                extra = [root.addr(None)] if base == 'Power' else []
                result = root.call(api, root.p, [objs[0], objs[1]] + extra)
            return result, is_null(result), OWN, keep
        if name == 'unary':
            api = 'PyNumber_Negative' if op.instruction.opname == 'UNARY_NEGATIVE' else 'PyNumber_Invert'
            result = root.call(api, root.p, [objs[0]])
            return result, is_null(result), OWN, keep
        if name == 'compare':
            result = root.call('PyObject_RichCompare', root.p, [objs[0], objs[1], ir.Constant(root.i32, arg >> 5)])
            if not arg & 16:
                return result, is_null(result), OWN, keep
            origin = b.block
            truth_block = b.append_basic_block('compare_truth'); done = b.append_basic_block('compare_done')
            b.cbranch(is_null(result), done, truth_block)
            b.position_at_end(truth_block)
            truth = root.call('PyObject_IsTrue', root.i32, [result])
            root.decref(result)
            truth_end = b.block
            b.branch(done)
            b.position_at_end(done)
            status = b.phi(root.i32)
            status.add_incoming(ir.Constant(root.i32, -1), origin); status.add_incoming(truth, truth_end)
            return b.icmp_signed('>', status, ir.Constant(root.i32, 0)), b.icmp_signed('<', status, ir.Constant(root.i32, 0)), BOOL, keep
        if name == 'to_bool':
            status = root.call('PyObject_IsTrue', root.i32, [objs[0]])
            return b.icmp_signed('>', status, ir.Constant(root.i32, 0)), b.icmp_signed('<', status, ir.Constant(root.i32, 0)), BOOL, keep
        if name == 'contains':
            status = root.call('PySequence_Contains', root.i32, [objs[1], objs[0]])
            hit = b.icmp_signed('>', status, ir.Constant(root.i32, 0))
            return (b.not_(hit) if arg else hit), b.icmp_signed('<', status, ir.Constant(root.i32, 0)), BOOL, keep
        if name == 'build_tuple' and objs:
            # CPython's own constructor: the tuple is GC-tracked only when an item's
            # type is a GC type (BUILD_TUPLE does the same), so atomic tuples like
            # (h, s, v) of floats add no collector pressure. It copies references;
            # ours are released by the caller (keep stays False).
            array = root.entry_alloca(ir.ArrayType(root.p, len(objs)))
            for n, value in enumerate(objs):
                b.store(value, b.gep(array, [root.const(0), root.const(n)]))
            first = b.bitcast(array, root.p.as_pointer())
            result = root.call('_PyTuple_FromArray', root.p, [first, root.const(len(objs))])
            return result, is_null(result), OWN, keep
        if name in ('build_tuple', 'build_list'):
            make = 'PyTuple_New' if name == 'build_tuple' else 'PyList_New'
            result = root.call(make, root.p, [root.const(len(objs))])
            ok = b.append_basic_block('build_fill'); done = b.append_basic_block('build_done')
            origin = b.block
            b.cbranch(is_null(result), done, ok)
            b.position_at_end(ok)
            items = b.gep(result, [root.const(32 if name == 'build_tuple' else 0)])
            if name == 'build_list':
                items = root.load(result, 24, root.p)
            items = b.bitcast(items, root.p.as_pointer())
            for n, (value, release) in enumerate(operands):
                if not release:
                    root.incref(value)
                b.store(value, b.gep(items, [root.const(n)]))
            ok_end = b.block
            b.branch(done)
            b.position_at_end(done)
            # Failure leaves the inputs with us; success moved them into the container.
            keep = [True] * len(objs)
            failed = is_null(result)
            with b.if_then(failed, likely=False):
                for value, release in operands:
                    if release:
                        root.decref(value)
            return result, failed, OWN, keep
        if name == 'format_simple':
            result = root.call('PyObject_Format', root.p, [objs[0], ir.Constant(root.p, None)])
            return result, is_null(result), OWN, keep
        if name == 'format_spec':
            result = root.call('PyObject_Format', root.p, [objs[0], objs[1]])
            return result, is_null(result), OWN, keep
        if name == 'convert':
            api = {1: 'PyObject_Str', 2: 'PyObject_Repr', 3: 'PyObject_ASCII'}[arg]
            result = root.call(api, root.p, [objs[0]])
            return result, is_null(result), OWN, keep
        if name == 'build_string':
            parts = root.call('PyList_New', root.p, [root.const(len(objs))])
            ok_block = b.append_basic_block('string_parts'); done = b.append_basic_block('string_done')
            origin = b.block
            b.cbranch(is_null(parts), done, ok_block)
            b.position_at_end(ok_block)
            items = b.bitcast(root.load(parts, 24, root.p), root.p.as_pointer())
            for n, value in enumerate(objs):
                root.incref(value)
                b.store(value, b.gep(items, [root.const(n)]))
            joined = root.call('PyUnicode_Join', root.p, [root.addr(''), parts])
            root.decref(parts)
            ok_end = b.block
            b.branch(done)
            b.position_at_end(done)
            result = b.phi(root.p)
            result.add_incoming(ir.Constant(root.p, None), origin); result.add_incoming(joined, ok_end)
            return result, is_null(result), OWN, keep
        if name == 'call_ex':
            kwargs = objs[3] if len(objs) > 3 else null
            result = root.call('PyObject_Call', root.p, [objs[0], objs[2], kwargs])
            return result, is_null(result), OWN, keep
        if name == 'intrinsic_unary':
            api = 'PyNumber_Positive' if arg == 5 else 'PyList_AsTuple'
            result = root.call(api, root.p, [objs[0]])
            return result, is_null(result), OWN, keep
        raise UnsupportedBytecode('typed tier: no C API form for ' + name)

    def sync_out(self, pc, live):
        """Make the real frame exact before Python code can run: adopted lists restored,
        live iterators written back, locals in the frame, PC at the op."""
        root, b = self.root, self.root.b
        if _SYNC_TRACE is not None:
            boxed = root.const(0); objects = root.const(0)
            for slot, (kind, storage, flag) in self.slots.items():
                if kind == OWN:
                    objects = b.add(objects, b.zext(b.load(flag), root.word))
                elif slot in self.dirty:
                    boxed = b.add(boxed, b.zext(b.load(self.dirty[slot]), root.word))
            fnty = ir.FunctionType(ir.VoidType(), [root.word] * 3)
            root.trace_callback('sync', _SYNC_TRACE_ADDRESS, fnty, [root.const(pc), boxed, objects])
        root.restore_shadows()
        for value_id in live:
            if value_id in self.iter_state and self.get(value_id)[0] == OWN:
                self.write_state(self.iter_kind[value_id], self.get(value_id)[1], self.iter_state[value_id])
        self.materialize_locals()
        for slot, (kind, storage, flag) in self.slots.items():
            if kind == OWN:
                b.store(ir.Constant(ir.IntType(1), 0), flag)        # the frame owns it now
            elif slot in self.dirty:
                b.store(ir.Constant(ir.IntType(1), 0), self.dirty[slot])
        b.store(root.stack_base, b.bitcast(b.gep(root.frame, [root.const(root.layout['stackpointer_offset'])]),
                                           root.word.as_pointer().as_pointer()))
        b.store(b.gep(root.addr(self.code), [root.const(root.layout['code_data_offset'] + pc)]),
                root.field(root.frame, root.layout['instrptr_offset'], root.p))

    def sync_in(self, next_pc, after):
        """Python code may have changed anything: observers, locals (via f_locals), globals,
        iterator positions. Re-check and reload; anything unexpected leaves at next_pc."""
        root, b = self.root, self.root.b
        with b.if_then(b.not_(root.quiet()), likely=False):
            self.exit_to(next_pc, after)
        self.load_frame(lambda: self._exit_and_seal(next_pc, after))
        for value_id in after:
            if value_id in self.iter_state and self.get(value_id)[0] == OWN:
                self.iter_state[value_id] = self.load_state(self.iter_kind[value_id], self.get(value_id)[1])
        for cache in self.global_cache.values():
            b.store(ir.Constant(root.p, None), cache)

    def _exit_and_seal(self, pc, stack_ids):
        self.exit_to(pc, stack_ids)

    def error_exit(self, pc, prefix):
        """The op raised: publish the stack below its inputs and let the interpreter unwind."""
        root, b = self.root, self.root.b
        words = [self.materialize(i) for i in prefix]
        for n, w in enumerate(words):
            b.store(w, b.gep(root.stack_base, [root.const(n)]))
        b.store(b.gep(root.stack_base, [root.const(len(words))]),
                b.bitcast(b.gep(root.frame, [root.const(root.layout['stackpointer_offset'])]), root.word.as_pointer().as_pointer()))
        b.store(b.gep(root.addr(self.code), [root.const(root.layout['code_data_offset'] + pc)]),
                root.field(root.frame, root.layout['instrptr_offset'], root.p))
        root.clear_executor()
        b.ret(ir.Constant(root.p, None))

    def store_local(self, slot, value_id, pc, before):
        root, b = self.root, self.root.b
        kind, storage, flag = self.slots[slot]
        if kind == NUM:
            vkind, v = self.get(value_id)
            isf, ival, fval = storage
            if slot in self.dirty:
                b.store(ir.Constant(ir.IntType(1), 1), self.dirty[slot])
            if vkind == F64:
                b.store(ir.Constant(ir.IntType(1), 1), isf); b.store(v, fval)
            elif vkind == I64:
                b.store(ir.Constant(ir.IntType(1), 0), isf); b.store(v, ival)
            elif vkind == NUM:
                for s, x in zip(storage, v):
                    b.store(x, s)
            else:
                raise UnsupportedBytecode('typed tier: object stored to a number local')
        elif kind == OWN and self.frame_backed and self.get(value_id)[0] in (OBJ, NULLK, F64, I64, NUM, BOOL):
            vkind, value = self.get(value_id)
            old = b.load(storage)
            was_set = b.load(flag)
            self.guard(self.release_ok(was_set, old), pc, before)
            if vkind == OBJ:
                root.incref(value)
                new = value
            elif vkind == NULLK:
                new = root.addr(None)
            elif vkind == BOOL:
                new = b.select(value, root.addr(True), root.addr(False))   # immortal
            else:
                new = root.box(vkind, value)
            b.store(new, storage)
            with b.if_then(was_set):
                root.decref(old)
        elif kind == OWN and self.get(value_id)[0] == MAYBE:
            value = self.get(value_id)[1]
            old = b.load(storage)
            was_set = b.load(flag)
            self.guard(self.release_ok(was_set, old), pc, before)
            present = b.icmp_unsigned('!=', value, ir.Constant(root.p, None))
            b.store(value, storage)
            with b.if_then(was_set):
                root.decref(old)
            b.store(present, flag)
            return
        elif kind == OWN and self.get(value_id)[0] == VCOPY:
            self.store_copy(slot, storage, flag, self.get(value_id)[1], pc, before)
            b.store(ir.Constant(ir.IntType(1), 1), flag)
            return
        elif kind == OWN:
            vkind, value = self.get(value_id)
            if vkind != OWN:
                raise UnsupportedBytecode('typed tier: owned local needs an owned value')
            # STORE_FAST releases the old value: only when that cannot run Python code.
            old = b.load(storage)
            was_set = b.load(flag)
            safe = self.release_ok(was_set, old)
            self.guard(safe, pc, before)
            b.store(value, storage)
            with b.if_then(was_set):
                root.decref(old)
        else:
            source_kind, source = self.get(value_id)
            if source_kind == OWN:
                self.guard(root.safe_release(source), pc, before)
            value = (self.as_f64(value_id, pc, before, ints=False) if kind == F64 else
                     self.as_i64(value_id, pc, before) if kind == I64 else self.as_obj(value_id))
            b.store(value, storage)
            if source_kind == OWN:
                root.decref(source)
        b.store(ir.Constant(ir.IntType(1), 1), flag)
        if slot in self.dirty:
            b.store(ir.Constant(ir.IntType(1), 1), self.dirty[slot])

    def release_ok(self, was_set, old):
        """i1: the local is unbound, or dropping its old value runs no Python code.
        The old value is only inspected when the local is bound."""
        root, b = self.root, self.root.b
        origin = b.block
        check = b.append_basic_block('release_check')
        done = b.append_basic_block('release_known')
        b.cbranch(was_set, check, done)
        b.position_at_end(check)
        ok = root.safe_release(old, allow_small_int_dict=True)
        check_end = b.block
        b.branch(done)
        b.position_at_end(done)
        result = b.phi(ir.IntType(1))
        result.add_incoming(ir.Constant(ir.IntType(1), 1), origin)
        result.add_incoming(ok, check_end)
        return result

    def global_load(self, op, pc, before):
        """Lookup once per native invocation: nothing in a region can change a dict."""
        root, b = self.root, self.root.b
        key = op.attributes['argval']
        cache = self.global_cache.get(key)
        if cache is None:
            with b.goto_entry_block():
                cache = b.alloca(root.p, name='global_' + key)
            root.null_at_entry.append(cache)
            self.global_cache[key] = cache
        cached = b.load(cache)
        origin = b.block
        miss = b.append_basic_block('global_miss_%d' % pc)
        done = b.append_basic_block('global_done_%d' % pc)
        b.cbranch(b.icmp_unsigned('==', cached, ir.Constant(root.p, None)), miss, done)
        b.position_at_end(miss)
        g = root.addr(self.plan.function.__globals__)
        bi = root.addr(self.plan.function.__builtins__)
        k = root.addr(key)
        found = root.call('PyDict_GetItemWithError', root.p, [g, k])
        in_globals = b.block
        lookup_builtins = b.append_basic_block('global_builtins_%d' % pc)
        joined = b.append_basic_block('global_found_%d' % pc)
        b.cbranch(b.icmp_unsigned('==', found, ir.Constant(root.p, None)), lookup_builtins, joined)
        b.position_at_end(lookup_builtins)
        found_builtin = root.call('PyDict_GetItemWithError', root.p, [bi, k])
        self.guard(b.icmp_unsigned('!=', found_builtin, ir.Constant(root.p, None)), pc, before)
        after_builtins = b.block
        b.branch(joined)
        b.position_at_end(joined)
        value = b.phi(root.p)
        value.add_incoming(found, in_globals)
        value.add_incoming(found_builtin, after_builtins)
        b.store(value, cache)
        miss_end = b.block
        b.branch(done)
        b.position_at_end(done)
        result = b.phi(root.p)
        result.add_incoming(cached, origin)
        result.add_incoming(value, miss_end)
        return result

    def call(self, op, pc, before, args):
        root, b, plan = self.root, self.root.b, self.plan
        detail = plan.calls[pc]
        callee = self.as_obj(args[0])
        if detail[0] == 'method':
            method = detail[2]
            # Bound list method created by load_attr: same C method def, exact list receiver.
            sample = getattr([], method)
            ml = ctypes.c_void_p.from_address(id(sample) + 16).value
            self.guard(root.type_is(callee, type(sample)), pc, before)
            self.guard(b.icmp_unsigned('==', root.load(callee, 16), root.static_word(ml)), pc, before)
            receiver = root.load(callee, 24, root.p)
            is_shadow = root.type_is(receiver, _ShadowIntList)
            shadow_block = b.append_basic_block('method_shadow_%d' % pc)
            plain_block = b.append_basic_block('method_plain_%d' % pc)
            b.cbranch(is_shadow, shadow_block, plain_block)
            b.position_at_end(shadow_block)
            shadow_result = self.shadow_list_method(method, receiver, args[2:], pc, before)
            shadow_end = b.block
            after = b.append_basic_block('method_after_%d' % pc)
            b.branch(after)
            b.position_at_end(plain_block)
            self.guard(root.type_is(receiver, list), pc, before)
            parts = [self.boxed_borrow(value_id, pc, before) for value_id in args[2:]]
            if method in ('insert', 'pop'):
                self.guard(root.type_is(parts[0][0], int), pc, before)
            if method == 'pop':
                size = root.load(receiver, 16)
                index, ok = root.unbox_int(parts[0][0])
                index = b.select(b.icmp_signed('<', index, root.const(0)), b.add(index, size), index)
                self.guard(b.and_(ok, b.icmp_unsigned('<', index, size)), pc, before)   # IndexError -> interpreter
            native_value = self.native_list_method(method, receiver, args[2:], pc, before)
            argv = root.entry_alloca(ir.ArrayType(root.p, 2))
            for n, (value, _) in enumerate(parts):
                b.store(value, b.gep(argv, [root.const(0), root.const(n)]))
            native_ok, native_result, native_block = native_value
            slow = b.block
            called = root.call('PyObject_Vectorcall', root.p, [callee, b.bitcast(argv, root.p.as_pointer()),
                                                               root.const(len(parts)), ir.Constant(root.p, None)])
            slow_end = b.block
            joined = b.append_basic_block('method_done_%d' % pc)
            b.branch(joined)
            b.position_at_end(native_block)
            b.branch(joined)
            b.position_at_end(joined)
            plain_result = b.phi(root.p)
            plain_result.add_incoming(native_result, native_block)
            plain_result.add_incoming(called, slow_end)
            for value, owned in parts:
                if owned:
                    root.decref(value)
            plain_end = b.block
            b.branch(after)
            b.position_at_end(after)
            result = b.phi(root.p)
            result.add_incoming(shadow_result, shadow_end)
            result.add_incoming(plain_result, plain_end)
            for value_id in args[2:]:
                kind, value = self.get(value_id)
                if kind == OWN:
                    self.guard(root.safe_release(value), pc, before)
                    root.decref(value)
            root.check_alloc(result)
            return (OWN, result)
        if detail[0] == 'list':
            self.guard(b.icmp_unsigned('==', callee, root.addr(list)), pc, before)
            source_kind, source = self.get(args[2])
            ok = b.or_(b.or_(root.type_is(source, range), root.type_is(source, list)), root.type_is(source, tuple))
            self.guard(ok, pc, before)
            result = root.call('PySequence_List', root.p, [source])
            self.guard(b.icmp_unsigned('!=', result, ir.Constant(root.p, None)), pc, before)
            if source_kind == OWN:
                root.decref(source)
            return (OWN, result)
        if detail[0] == 'range' and len(args) > 3:
            self.guard(b.icmp_unsigned('==', callee, root.addr(range)), pc, before)
            parts = [self.boxed_borrow(value_id, pc, before) for value_id in args[2:]]
            for value, _ in parts:
                self.guard(root.type_is(value, int), pc, before)
            argv = root.entry_alloca(ir.ArrayType(root.p, 3))
            for n, (value, _) in enumerate(parts):
                b.store(value, b.gep(argv, [root.const(0), root.const(n)]))
            result = root.call('PyObject_Vectorcall', root.p, [root.addr(range), b.bitcast(argv, root.p.as_pointer()),
                                                               root.const(len(parts)), ir.Constant(root.p, None)])
            for value, owned in parts:
                if owned:
                    root.decref(value)
            self.guard(b.icmp_unsigned('!=', result, ir.Constant(root.p, None)), pc, before)
            return (OWN, result)
        if detail[0] in ('range', 'enumerate'):
            target = range if detail[0] == 'range' else enumerate
            self.guard(b.icmp_unsigned('==', callee, root.addr(target)), pc, before)
            akind, a = self.get(args[2])
            owned = False
            if akind == I64:
                a = root.call('PyLong_FromLongLong', root.p, [a]); owned = True
                self.guard(b.icmp_unsigned('!=', a, ir.Constant(root.p, None)), pc, before)
            elif akind == OBJ:
                if target is range:
                    self.guard(root.type_is(a, int), pc, before)        # no __index__ call
                else:
                    self.guard(b.or_(root.type_is(a, list), root.type_is(a, tuple)), pc, before)
            else:
                raise UnsupportedBytecode('typed tier: %s argument kind' % detail[0])
            argv = root.entry_alloca(root.p)
            b.store(a, argv)
            result = root.call('PyObject_Vectorcall', root.p, [root.addr(target), argv, root.const(1), ir.Constant(root.p, None)])
            if owned:
                root.decref(a)
            self.guard(b.icmp_unsigned('!=', result, ir.Constant(root.p, None)), pc, before)
            return (OWN, result)
        _, _, sub, function = detail
        # Inline a pure callee: same function object and code as at compile time.
        same = b.icmp_unsigned('==', callee, root.addr(function))
        self.guard(same, pc, before)
        code_ok = b.icmp_unsigned('==', root.load(callee, FUNC_CODE, root.p), root.addr(sub.code))
        self.guard(code_ok, pc, before)
        _KEEP.append(function)
        callee_args = {}
        for slot, value_id in enumerate(args[2:]):
            kind = sub.locals.get(slot, OBJ)
            if kind == F64:
                callee_args[slot] = (F64, self.as_f64(value_id, pc, before, ints=False))
            elif kind == I64:
                callee_args[slot] = (I64, self.as_i64(value_id, pc, before))
            else:
                arg_kind, arg_value = self.get(value_id)
                if arg_kind in (I64, F64, NUM):
                    callee_args[slot] = (arg_kind, arg_value)    # pure callee: its arithmetic takes numbers
                else:
                    callee_args[slot] = (OBJ, self.as_obj(value_id))
        body = _Body(root, sub, args=callee_args, rewind=(pc, list(before), self))
        try:
            pass
        finally:
            pass
        result_kind = next(iter(sub.return_kinds))
        cont = b.append_basic_block('return_%d' % pc)
        incoming = []

        def on_return(callee_body, value_id, ret_pc, ret_stack):
            kind, value = callee_body.get(value_id)
            if kind != result_kind:
                raise UnsupportedBytecode('typed tier: callee return kind mismatch')
            incoming.append((value, callee_body.b.block))
            callee_body.b.branch(cont)
        try:
            body.emit_blocks(on_return)
        except UnsupportedBytecode as error:
            error.pc = pc                                # the whole inlined call stays in the interpreter
            raise
        b.position_at_end(cont)
        phi = b.phi(root.ltype(result_kind))
        for value, block in incoming:
            phi.add_incoming(value, block)
        return (result_kind, phi)

    def binary(self, op, before, args):
        root, b, pc, arg = self.root, self.root.b, op.offset, op.attributes.get('oparg')
        kind = self.plan.values[op.results[0].id]
        if arg == SUBSCR and kind == VCOPY:
            container = self.as_obj(args[0])
            self.guard(b.or_(root.type_is(container, list), root.type_is(container, _ShadowIntList)), pc, before)
            return (VCOPY, container)
        if arg == SUBSCR and kind in (OWN, VSUB):
            container = self.as_obj(args[0])
            ikind, piece = self.get(args[1])
            if kind == VSUB:
                # Any list form: the fused store checks shapes; a deopt restores lists before
                # the real slice is built.
                any_list = b.or_(root.type_is(container, list), root.type_is(container, _ShadowIntList))
                self.guard(any_list, pc, before)
                return (VSUB, (container, piece))
            self.guard(root.type_is(container, list), pc, before)
            if ikind == VSLICE:
                piece_obj = root.slice_object(piece)
            else:
                self.guard(root.type_is(piece, slice), pc, before)
                piece_obj = piece
            result = root.call('PyObject_GetItem', root.p, [container, piece_obj])
            if ikind == VSLICE:
                root.decref(piece_obj)
            self.guard(b.icmp_unsigned('!=', result, ir.Constant(root.p, None)), pc, before)
            if ikind == OWN:
                root.decref(piece)
            return (OWN, result)
        if arg == SUBSCR and kind == I64:
            return (I64, self.read_int_item(self.as_obj(args[0]), self.as_i64(args[1], pc, before), pc, before))
        if arg == SUBSCR and kind == F64:
            return (F64, self.read_float_item(self.as_obj(args[0]), self.as_i64(args[1], pc, before), pc, before))
        if arg == SUBSCR:
            container = self.as_obj(args[0])
            index = self.as_i64(args[1], pc, before)
            is_list = root.type_is(container, list)
            is_tuple = root.type_is(container, tuple)
            self.guard(b.or_(is_list, is_tuple), pc, before)
            size = root.load(container, 16)
            index = b.select(b.icmp_signed('<', index, root.const(0)), b.add(index, size), index)
            self.guard(b.icmp_unsigned('<', index, size), pc, before)
            items = b.select(is_tuple, b.gep(container, [root.const(32)]), root.load(container, 24, root.p))
            items = b.bitcast(items, root.p.as_pointer())
            return (OBJ, b.load(b.gep(items, [index])))
        symbol = ARITH[arg]
        if kind == F64:
            operands = tuple(self.get(value_id) for value_id in args)
            if symbol != '/' and all(operand_kind != F64 for operand_kind, _ in operands):
                # Integer-only arithmetic must retain Python's integer result.
                at_least_one_float = ir.Constant(ir.IntType(1), 0)
                for operand_kind, value in operands:
                    if operand_kind in (OBJ, OWN):
                        at_least_one_float = b.or_(at_least_one_float, root.type_is(value, float))
                    elif operand_kind == NUM:
                        at_least_one_float = b.or_(at_least_one_float, value[0])
                self.guard(at_least_one_float, pc, before)
            if symbol == '/' and {self.plan.kind(op.arguments[0]), self.plan.kind(op.arguments[1])} <= {I64}:
                # int / int: correctly rounded quotient; exact operands make IEEE division identical.
                x = self.as_f64(args[0], pc, before, exact=True)
                y = self.as_f64(args[1], pc, before, exact=True)
            else:
                x = self.as_f64(args[0], pc, before)
                y = self.as_f64(args[1], pc, before)
            if symbol == '+': return (F64, b.fadd(x, y))
            if symbol == '-': return (F64, b.fsub(x, y))
            if symbol == '*': return (F64, b.fmul(x, y))
            if symbol == '/':
                self.guard(b.fcmp_unordered('!=', y, ir.Constant(root.dbl, 0.0)), pc, before)
                return (F64, b.fdiv(x, y))
            if symbol == '**':
                # x ** y for 0 < x < inf, finite y: the C library pow, as float_pow does.
                finite = lambda v: b.fcmp_ordered('<', root.fabs(v), ir.Constant(root.dbl, float('inf')))
                ok = b.and_(b.fcmp_ordered('>', x, ir.Constant(root.dbl, 0.0)), b.and_(finite(x), finite(y)))
                self.guard(ok, pc, before)
                result = root.call('rc_typed_pow', root.dbl, [x, y])
                b.module.globals['rc_typed_pow'].attributes.add('readnone')
                b.module.globals['rc_typed_pow'].attributes.add('nounwind')
                self.guard(finite(result), pc, before)
                return (F64, result)
            raise UnsupportedBytecode('typed tier: float op ' + symbol)
        if kind == I64:
            x = self.as_i64(args[0], pc, before)
            y = self.as_i64(args[1], pc, before)
            if symbol in ('//', '%'):
                self.guard(b.icmp_signed('!=', y, root.const(0)), pc, before)
                # Python floors: adjust C's truncation when signs differ.
                self.guard(b.icmp_signed('!=', x, root.const(-(1 << 63))), pc, before)
                q = b.sdiv(x, y)
                rem = b.srem(x, y)
                adjust = b.and_(b.icmp_signed('!=', rem, root.const(0)),
                                b.icmp_signed('<', b.xor(rem, y), root.const(0)))
                if symbol == '//':
                    return (I64, b.select(adjust, b.sub(q, root.const(1)), q))
                return (I64, b.select(adjust, b.add(rem, y), rem))
            intrinsic = {'+': 'sadd', '-': 'ssub', '*': 'smul'}.get(symbol)
            if intrinsic is None:
                raise UnsupportedBytecode('typed tier: int op ' + symbol)
            pair = b.call(root.overflow_intrinsic(intrinsic), [x, y])
            self.guard(b.not_(b.extract_value(pair, 1)), pc, before)
            return (I64, b.extract_value(pair, 0))
        raise UnsupportedBytecode('typed tier: binary kind %s' % kind)

    def compare(self, op, before, args):
        root, b, pc = self.root, self.root.b, op.offset
        which = op.attributes.get('oparg') >> 5
        kinds = [self.plan.kind(a) for a in op.arguments]
        fb = self.plan.feedback.get(pc, '')
        ints = ('<', '<=', '==', '!=', '>', '>=')[which]
        if F64 in kinds or NUM in kinds or fb == 'COMPARE_OP_FLOAT':
            x = self.as_f64(args[0], pc, before, exact=True)
            y = self.as_f64(args[1], pc, before, exact=True)
            if ints == '!=':
                return b.fcmp_unordered('!=', x, y)
            return b.fcmp_ordered(ints, x, y)
        x = self.as_i64(args[0], pc, before)
        y = self.as_i64(args[1], pc, before)
        return b.icmp_signed(ints, x, y)

    def branch(self, op, before, args, block):
        root, b, pc = self.root, self.root.b, op.offset
        opname = op.instruction.opname
        edges = {edge.kind: edge for edge in block.edges if edge.kind != 'exception'}
        taken, fall = edges['taken'], edges['fallthrough']
        if opname in ('POP_JUMP_IF_TRUE', 'POP_JUMP_IF_FALSE'):
            condition = self.as_bool(args[0], pc, before)
            if opname == 'POP_JUMP_IF_FALSE':
                condition = b.not_(condition)
        else:
            kind, obj = self.get(args[0])
            if kind in (I64, F64, NUM, BOOL):
                obj = root.addr(0)            # a number is never None (any non-None pointer will do)
                kind = OBJ
            if kind == OWN:
                self.guard(root.safe_release(obj), pc, before)
            condition = b.icmp_unsigned('==', obj, root.addr(None))
            if kind == OWN:
                root.decref(obj)
            if opname == 'POP_JUMP_IF_NOT_NONE':
                condition = b.not_(condition)
        yes = b.append_basic_block('taken_%d' % pc)
        no = b.append_basic_block('fall_%d' % pc)
        b.cbranch(condition, yes, no)
        b.position_at_end(yes)
        self.jump(taken)
        b.position_at_end(no)
        self.jump(fall)

    def store_subscr(self, op, before, args):
        root, b, pc = self.root, self.root.b, op.offset
        value_id, container_id, index_id = args
        container = self.as_obj(container_id)
        index = self.as_i64(index_id, pc, before)
        if self.get(value_id)[0] in (F64, I64) and self.rewind is None:
            # Adopted (or adoptable) number list: store the raw value, nothing else to check.
            is_int = self.get(value_id)[0] == I64
            shadow = root.shadow_of(container, adopt=True, kind='int' if is_int else 'float')
            hit = b.append_basic_block('shadow_store_%d' % pc)
            plain = b.append_basic_block('plain_store_%d' % pc)
            joined = b.append_basic_block('stored_shadow_%d' % pc)
            b.cbranch(b.icmp_unsigned('!=', shadow, ir.Constant(shadow.type, None)), hit, plain)
            b.position_at_end(hit)
            size = root.load(container, 16)
            at = b.select(b.icmp_signed('<', index, root.const(0)), b.add(index, size), index)
            self.guard(b.icmp_unsigned('<', at, size), pc, before)
            b.store(self.get(value_id)[1], b.gep(shadow, [at]))
            b.branch(joined)
            b.position_at_end(plain)
            self._store_subscr_plain(op, before, args, container, index)
            b.branch(joined)
            b.position_at_end(joined)
            return
        self._store_subscr_plain(op, before, args, container, index)

    def _store_subscr_plain(self, op, before, args, container, index):
        root, b, pc = self.root, self.root.b, op.offset
        value_id, container_id, index_id = args
        self.guard(root.type_is(container, list), pc, before)
        size = root.load(container, 16)
        index = b.select(b.icmp_signed('<', index, root.const(0)), b.add(index, size), index)
        self.guard(b.icmp_unsigned('<', index, size), pc, before)
        items = b.bitcast(root.load(container, 24, root.p), root.p.as_pointer())
        slot = b.gep(items, [index])
        old = b.load(slot)
        # The replaced element must be an exact float or int: its release runs no Python code.
        self.guard(b.or_(root.type_is(old, float), root.type_is(old, int)), pc, before)
        kind, v = self.get(value_id)
        if kind == F64:
            # Sole owner of an exact float: reuse it in place (number identity is exempt;
            # with refcount 1 nobody else can observe the object).
            reuse = b.and_(root.type_is(old, float),
                           b.icmp_signed('==', root.load(old, 0, root.i32), ir.Constant(root.i32, 1)))
            in_place = b.append_basic_block('reuse_%d' % pc)
            boxed = b.append_basic_block('box_%d' % pc)
            joined = b.append_basic_block('stored_%d' % pc)
            b.cbranch(reuse, in_place, boxed)
            b.position_at_end(in_place)
            b.store(v, root.field(old, FLOAT_VALUE, root.dbl))
            b.branch(joined)
            b.position_at_end(boxed)
            new = root.call('PyFloat_FromDouble', root.p, [v])
            self.guard(b.icmp_unsigned('!=', new, ir.Constant(root.p, None)), pc, before)
            b.store(new, slot)
            root.decref(old)
            b.branch(joined)
            b.position_at_end(joined)
            return
        if kind == I64:
            new = root.box_int(v)
        elif kind == OBJ:
            # Only exact numbers move between lists: no ownership surprises.
            self.guard(b.or_(root.type_is(v, float), root.type_is(v, int)), pc, before)
            root.incref(v)
            new = v
        else:
            raise UnsupportedBytecode('typed tier: storing %s into a list' % kind)
        self.guard(b.icmp_unsigned('!=', new, ir.Constant(root.p, None)), pc, before)
        b.store(new, slot)
        root.decref(old)

    def classify_iterators(self):
        """Iterator values (get_iter results and the block parameters carrying them) with
        the kind their FOR_ITER needs: 'range', 'seq' (list/tuple) or 'enum'."""
        plan, graph = self.plan, self.graph
        parent = {}

        def find(x):
            while parent.get(x, x) != x:
                x = parent[x]
            return x
        made = set(getattr(self, 'entry_iterators', ()))
        for block in graph.blocks.values():
            for op in block.operations:
                if op.name == 'get_iter':
                    made.add(op.results[0].id)
        params = set()
        for block in graph.blocks.values():
            for edge in block.edges:
                if edge.kind == 'exception':
                    continue
                for param, argument in zip(graph.blocks[edge.target].parameters, edge.arguments):
                    if plan.values.get(param.id) == OWN:
                        a = plan.alias.get(argument.id, argument.id)
                        parent[find(param.id)] = find(a)
                        params.add(param.id)
        kinds = {}
        for block in graph.blocks.values():
            for op in block.operations:
                if op.name == 'for_iter' and op.offset not in plan.generic:
                    k = plan.values.get(op.results[0].id)
                    kinds[find(op.arguments[0].id)] = 'range' if k == I64 else 'enum' if k == VTUP else 'seq'
        members = {}
        for x in made | params:
            members.setdefault(find(x), set()).add(x)
        self.iter_kind = {}
        for rootid, group in members.items():
            kind = kinds.get(rootid)
            if kind is None or not (group & made):
                continue
            for x in group:
                self.iter_kind[x] = kind

    def state_types(self, kind):
        root = self.root
        lt = ir.IntType(ctypes.sizeof(ctypes.c_long) * 8)
        if kind == 'range':
            return [lt, lt, lt]                         # start, len, step
        if kind == 'seq':
            return [root.word, root.p, ir.IntType(1)]   # index, sequence, is_list
        return [root.word, root.word, root.p, root.p]   # en_index, inner index, inner iterator, list

    def iter_type_ok(self, kind, it):
        root, b = self.root, self.root.b
        if kind == 'range':
            return root.type_is(it, type(iter(range(0))))
        if kind == 'seq':
            return b.or_(root.type_is(it, type(iter([]))), root.type_is(it, type(iter(()))))
        ok = root.type_is(it, enumerate)
        origin = b.block
        more = b.append_basic_block('enum_check'); done = b.append_basic_block('enum_checked')
        b.cbranch(ok, more, done)
        b.position_at_end(more)
        inner = root.load(it, 24, root.p)
        inner_ok = b.and_(root.type_is(inner, type(iter([]))),
                          b.icmp_unsigned('==', root.load(it, 40, root.p), ir.Constant(root.p, None)))
        inner_ok = b.and_(inner_ok, b.icmp_unsigned('!=', root.load(inner, 24, root.p), ir.Constant(root.p, None)))
        more_end = b.block
        b.branch(done)
        b.position_at_end(done)
        result = b.phi(ir.IntType(1))
        result.add_incoming(ok, origin); result.add_incoming(inner_ok, more_end)
        return result

    def range_offsets(self):
        lt = ir.IntType(ctypes.sizeof(ctypes.c_long) * 8)
        return lt, {'start': 16, 'step': 16 + lt.width // 8, 'len': 16 + 2 * lt.width // 8}

    def load_state(self, kind, it):
        root, b = self.root, self.root.b
        if kind == 'range':
            lt, off = self.range_offsets()
            return [root.load(it, off['start'], lt), root.load(it, off['len'], lt), root.load(it, off['step'], lt)]
        if kind == 'seq':
            return [root.load(it, 16), root.load(it, 24, root.p), root.type_is(it, type(iter([])))]
        inner = root.load(it, 24, root.p)
        return [root.load(it, 16), root.load(inner, 16), inner, root.load(inner, 24, root.p)]

    def write_state(self, kind, it, state):
        root, b = self.root, self.root.b
        if kind == 'range':
            lt, off = self.range_offsets()
            b.store(state[0], root.field(it, off['start'], lt))
            b.store(state[1], root.field(it, off['len'], lt))
        elif kind == 'seq':
            b.store(state[0], root.field(it, 16, root.word))
        else:
            b.store(state[0], root.field(it, 16, root.word))
            b.store(state[1], root.field(state[2], 16, root.word))

    def dict_item_iter_safe(self, it, *, closing=False):
        # Exhaustion can drop di_dict. Reusing di_result (or destroying the
        # iterator) can drop both of the cached tuple's items.
        root, b = self.root, self.root.b
        null = ir.Constant(root.p, None)
        mapping = root.load(it, 16, root.p)
        exhausted = b.icmp_unsigned('==', mapping, null)
        live_mapping = b.select(exhausted, root.addr(None), mapping)
        one = ir.Constant(root.i32, 1)
        dict_shared = b.icmp_signed('!=', root.load(live_mapping, 0, root.i32), one)
        cached = root.load(it, 40, root.p)
        tuple_shared = b.icmp_signed('!=', root.load(cached, 0, root.i32), one)
        key = root.load(cached, 32, root.p)
        value = root.load(cached, 40, root.p)
        key_refs = root.load(key, 0, root.i32)
        value_refs = root.load(value, 0, root.i32)
        same = b.icmp_unsigned('==', key, value)
        last_key = b.or_(b.icmp_signed('==', key_refs, one),
                         b.and_(same, b.icmp_signed('==', key_refs, ir.Constant(root.i32, 2))))
        last_value = b.icmp_signed('==', value_refs, one)
        last_item = b.or_(last_key, last_value)
        if closing:
            # A cached item may itself own the dict. Decline simultaneous
            # retirement of the dict and its aliases in the tuple.
            contains_dict = b.or_(b.icmp_unsigned('==', key, mapping),
                                  b.icmp_unsigned('==', value, mapping))
            last_item = b.or_(last_item, contains_dict)
        return b.and_(dict_shared, b.or_(tuple_shared, b.not_(last_item)))

    def generic_for_iter(self, op, stack, block):
        """FOR_ITER over any iterator: PyIter_Next at a sync point (generators may run)."""
        root, b, pc = self.root, self.root.b, op.offset
        before = list(stack)
        if any(self.get(i)[0] in (OBJ, VSLICE, VSUB, VCOPY, VTUP) for i in before) or self.rewind is not None:
            self.exit_to(pc, before)
            return
        it = self.get(op.arguments[0].id)[1]
        edges = {edge.kind: edge for edge in block.edges}
        exhausted, nxt = edges['exhausted'], edges['next']
        check = b.append_basic_block('dict_iter_check_%d' % pc)
        fast = b.append_basic_block('dict_iter_next_%d' % pc)
        slow = b.append_basic_block('generic_iter_next_%d' % pc)
        b.cbranch(root.type_is(it, type(iter({}.items()))), check, slow)
        b.position_at_end(check)
        b.cbranch(self.dict_item_iter_safe(it), fast, slow).set_weights([100, 1])

        b.position_at_end(fast)
        item = root.call('PyIter_Next', root.p, [it])
        got_item = b.append_basic_block('dict_iter_item_%d' % pc)
        no_item = b.append_basic_block('dict_iter_none_%d' % pc)
        b.cbranch(b.icmp_unsigned('!=', item, ir.Constant(root.p, None)), got_item, no_item)
        b.position_at_end(no_item)
        error = root.call('PyErr_Occurred', root.p, [])
        with b.if_then(b.icmp_unsigned('!=', error, ir.Constant(root.p, None)), likely=False):
            self.sync_out(pc, before)
            self.error_exit(pc, before)
        self.jump(exhausted)
        b.position_at_end(got_item)
        self.vals[op.results[0].id] = (OWN, item)
        self.jump(nxt)

        b.position_at_end(slow)
        self.sync_out(pc, before)
        item = root.call('PyIter_Next', root.p, [it])
        got = b.append_basic_block('iter_item_%d' % pc)
        none = b.append_basic_block('iter_none_%d' % pc)
        b.cbranch(b.icmp_unsigned('!=', item, ir.Constant(root.p, None)), got, none)
        b.position_at_end(none)
        failed = b.icmp_unsigned('!=', root.call('PyErr_Occurred', root.p, []), ir.Constant(root.p, None))
        error = b.append_basic_block('iter_error_%d' % pc)
        done = b.append_basic_block('iter_done_%d' % pc)
        b.cbranch(failed, error, done)
        b.position_at_end(error)
        self.error_exit(pc, before)
        b.position_at_end(done)
        saved_state = dict(self.iter_state)
        self.sync_in(exhausted.target, [a.id for a in exhausted.arguments])
        self.jump(exhausted)
        self.iter_state = saved_state          # the other edge must not see this path's reloads
        b.position_at_end(got)
        self.vals[op.results[0].id] = (OWN, item)
        self.sync_in(nxt.target, [a.id for a in nxt.arguments])
        self.jump(nxt)

    def for_iter(self, op, stack, block):
        root, b, pc = self.root, self.root.b, op.offset
        it_id = self.plan.alias.get(op.arguments[0].id, op.arguments[0].id)
        it_kind, it = self.get(it_id)
        kind = self.iter_kind.get(it_id)
        if pc in self.plan.generic:
            return self.generic_for_iter(op, stack, block)
        if kind is None:
            raise UnsupportedBytecode('typed tier: loop iterator not created in this function')
        state = self.iter_state[it_id]
        edges = {edge.kind: edge for edge in block.edges}
        exhausted, nxt = edges['exhausted'], edges['next']
        if kind == 'range':
            start, length, step = state
            lt = start.type
            go = b.append_basic_block('range_next_%d' % pc)
            stop = b.append_basic_block('range_stop_%d' % pc)
            b.cbranch(b.icmp_signed('>', length, ir.Constant(lt, 0)), go, stop)
            b.position_at_end(stop)
            self.write_state(kind, it, state)
            self.jump(exhausted)
            b.position_at_end(go)
            self.iter_state[it_id] = [b.add(start, step), b.sub(length, ir.Constant(lt, 1)), step]
            self.vals[op.results[0].id] = (I64, b.sext(start, root.word))
            self.jump(nxt)
            return
        if kind == 'seq':
            index, seq, is_list = state
            item, done_state, next_index = self.seq_step(it, index, seq, is_list, pc, list(stack), exhausted, it_id, kind, state,
                                                         lambda i: [i, seq, is_list])
            self.iter_state[it_id] = [next_index, seq, is_list]
            self.vals[op.results[0].id] = (OBJ, item)
            self.jump(nxt)
            return
        en_index, inner_index, inner, seq = state
        item, done_state, next_index = self.seq_step(inner, inner_index, seq, ir.Constant(ir.IntType(1), 1), pc,
                                                     list(stack), exhausted, it_id, kind, state,
                                                     lambda i: [en_index, i, inner, seq])
        self.guard(b.icmp_signed('<', en_index, root.const(1 << 62)), pc, list(stack))
        self.iter_state[it_id] = [b.add(en_index, root.const(1)), next_index, inner, seq]
        self.vals[op.results[0].id] = (VTUP, (en_index, item))
        self.jump(nxt)

    def seq_step(self, it, index, seq, is_list, pc, before, exhausted, it_id, kind, state, with_index):
        """One list/tuple iterator step on register state; exhaustion writes the object back
        exactly like _ITER_JUMP_LIST (index -1, sequence released) and leaves the loop."""
        root, b = self.root, self.root.b
        go = b.append_basic_block('seq_check_%d' % pc)
        stop = b.append_basic_block('seq_stop_%d' % pc)
        check_block = b.block
        b.cbranch(b.icmp_unsigned('!=', seq, ir.Constant(root.p, None)), go, stop)
        b.position_at_end(go)
        # An adopted list's items are doubles: leave the loop to the interpreter first.
        self.guard(b.or_(root.type_is(seq, list), root.type_is(seq, tuple)), pc, before)
        size = root.load(seq, 16)
        take = b.append_basic_block('seq_take_%d' % pc)
        finish = b.append_basic_block('seq_finish_%d' % pc)
        b.cbranch(b.icmp_unsigned('<', index, size), take, finish)
        b.position_at_end(finish)
        # Releasing the sequence must not free it (that could run finalizers).
        rc = root.load(seq, 0, root.i32)
        self.guard(b.icmp_signed('!=', rc, ir.Constant(root.i32, 1)), pc, before)
        done_state = with_index(root.const(-1))
        self.write_state(kind, self.get(it_id)[1], done_state)
        b.store(ir.Constant(root.p, None), root.field(it, 24, root.p))
        root.decref(seq)
        finish_end = b.block
        b.branch(stop)
        b.position_at_end(stop)
        # Already exhausted (sequence NULL) keeps its state; just exhausted carries done_state.
        exhausted_state = []
        for before_value, after_value in zip(state, done_state):
            phi = b.phi(before_value.type)
            phi.add_incoming(before_value, check_block)
            phi.add_incoming(after_value, finish_end)
            exhausted_state.append(phi)
        self.iter_state[it_id] = exhausted_state
        self.jump(exhausted)
        self.iter_state[it_id] = state          # the continuing path has not stepped yet
        b.position_at_end(take)
        items = b.select(is_list, root.load(seq, 24, root.p), b.gep(seq, [root.const(32)]))
        items = b.bitcast(items, root.p.as_pointer())
        item = b.load(b.gep(items, [index]))
        return item, done_state, b.add(index, root.const(1))

    def jump(self, edge):
        b = self.b
        if edge.target not in self.llvm_blocks:
            self.exit_to(edge.target, [a.id for a in edge.arguments])   # outside the region
            return
        params = self.graph.blocks[edge.target].parameters
        # First every conversion (increfs may open blocks), then all phi incomings from
        # the one block that actually branches to the target.
        incoming = []
        for param, argument in zip(params, edge.arguments):
            kind, phi = self.vals[param.id]
            akind, value = self.get(argument.id)
            if akind == VTUP:
                pair = ir.Constant(self.root.ltype(VTUP), ir.Undefined)
                value = b.insert_value(b.insert_value(pair, value[0], 0), value[1], 1)
            if akind == OBJ and kind in (OWN, MAYBE):
                self.root.incref(value)
                akind = kind
            elif akind == OWN and kind == MAYBE:
                akind = kind
            if akind != kind:
                raise UnsupportedBytecode('typed tier: edge kind mismatch %s->%s' % (akind, kind))
            incoming.append((param, argument, phi, value))
        for param, argument, phi, value in incoming:
            phi.add_incoming(value, b.block)
            if param.id in self.iter_phis:
                source = self.iter_state[self.plan.alias.get(argument.id, argument.id)]
                for target_phi, state_value in zip(self.iter_phis[param.id], source):
                    target_phi.add_incoming(state_value, b.block)
        b.branch(self.llvm_blocks[edge.target])

    def branch_edges(self, block):
        normal = [e for e in block.edges if e.kind != 'exception']
        if not normal:
            return
        if len(normal) != 1:
            raise UnsupportedBytecode('typed tier: unexpected two-way block end')
        self.jump(normal[0])

    def store_copy(self, slot, storage, flag, source, pc, before):
        """x = source[:]. If x's old list is dead (refcount 1), exact, the same capacity and
        holds only safe items, copy into it: no allocation and no free. Otherwise copy normally."""
        root, b = self.root, self.root.b
        size = root.load(source, 16)
        old = b.load(storage)
        was_set = b.load(flag)
        src_shadow = root.type_is(source, _ShadowIntList)
        # Both int-adopted, old list dead and the same shape: copy raw values.
        both = b.append_basic_block('copy_raw_check_%d' % pc)
        raw = b.append_basic_block('copy_raw_%d' % pc)
        boxed = b.append_basic_block('copy_boxed_%d' % pc)
        b.cbranch(b.and_(was_set, src_shadow), both, boxed)
        b.position_at_end(both)
        both_fields = b.append_basic_block('copy_raw_fields_%d' % pc)
        b.cbranch(root.type_is(old, _ShadowIntList), both_fields, boxed)
        b.position_at_end(both_fields)
        same = b.icmp_signed('==', root.load(old, 0, root.i32), ir.Constant(root.i32, 1))
        same = b.and_(same, b.and_(b.icmp_signed('==', root.load(old, 32), size), b.icmp_unsigned('!=', old, source)))
        same = b.and_(same, b.icmp_signed('==', root.load(old, 16), size))
        b.cbranch(same, raw, boxed)
        b.position_at_end(raw)
        rsrc = b.bitcast(root.load(source, 24, root.p), root.word.as_pointer())
        rdst = b.bitcast(root.load(old, 24, root.p), root.word.as_pointer())
        raw_start = b.block
        raw_head = b.append_basic_block('copy_raw_head_%d' % pc)
        raw_body = b.append_basic_block('copy_raw_body_%d' % pc)
        b.branch(raw_head)
        b.position_at_end(raw_head)
        j = b.phi(root.word); j.add_incoming(root.const(0), raw_start)
        raw_done = b.append_basic_block('copy_raw_done_%d' % pc)
        b.cbranch(b.icmp_signed('<', j, size), raw_body, raw_done)
        b.position_at_end(raw_body)
        b.store(b.load(b.gep(rsrc, [j])), b.gep(rdst, [j]))
        j.add_incoming(b.add(j, root.const(1)), raw_body)
        b.branch(raw_head)
        b.position_at_end(boxed)
        origin = b.block
        check = b.append_basic_block('copy_check_%d' % pc)
        reuse = b.append_basic_block('copy_reuse_%d' % pc)
        fresh = b.append_basic_block('copy_fresh_%d' % pc)
        done = b.append_basic_block('copy_done_%d' % pc)
        b.cbranch(was_set, check, fresh)
        b.position_at_end(check)
        check_fields = b.append_basic_block('copy_fields_%d' % pc)
        b.cbranch(root.type_is(old, list), check_fields, fresh)
        b.position_at_end(check_fields)
        ok = b.icmp_signed('==', root.load(old, 0, root.i32), ir.Constant(root.i32, 1))
        ok = b.and_(ok, b.and_(b.icmp_signed('==', root.load(old, 32), size), b.icmp_unsigned('!=', old, source)))
        ok = b.and_(ok, b.icmp_signed('==', root.load(old, 16), size))
        check_items = b.append_basic_block('copy_items_%d' % pc)
        b.cbranch(ok, check_items, fresh)
        b.position_at_end(check_items)
        safe = root.items_safe(old)
        b.cbranch(safe, reuse, fresh)
        b.position_at_end(reuse)
        src = b.bitcast(root.load(source, 24, root.p), root.p.as_pointer())
        dst = b.bitcast(root.load(old, 24, root.p), root.p.as_pointer())
        start = b.block
        head = b.append_basic_block('copy_head_%d' % pc)
        body = b.append_basic_block('copy_body_%d' % pc)
        b.branch(head)
        b.position_at_end(head)
        i = b.phi(root.word); i.add_incoming(root.const(0), start)
        b.cbranch(b.icmp_signed('<', i, size), body, done)
        b.position_at_end(body)
        raw_item = b.load(b.gep(src, [i]))
        before_box = b.block
        box_block = b.append_basic_block('copy_box_%d' % pc)
        ref_block = b.append_basic_block('copy_ref_%d' % pc)
        got = b.append_basic_block('copy_item_%d' % pc)
        b.cbranch(src_shadow, box_block, ref_block)
        b.position_at_end(box_block)
        boxed_item = root.box(I64, b.ptrtoint(raw_item, root.word))
        box_end = b.block
        b.branch(got)
        b.position_at_end(ref_block)
        root.incref(raw_item)
        ref_end = b.block
        b.branch(got)
        b.position_at_end(got)
        item = b.phi(root.p)
        item.add_incoming(boxed_item, box_end); item.add_incoming(raw_item, ref_end)
        previous = b.load(b.gep(dst, [i]))
        b.store(item, b.gep(dst, [i]))
        root.decref(previous)
        i.add_incoming(b.add(i, root.const(1)), b.block)
        b.branch(head)
        b.position_at_end(fresh)
        new = self.fresh_copy(source, size, src_shadow, pc, before)
        self.guard(b.icmp_unsigned('!=', new, ir.Constant(root.p, None)), pc, before)
        safe_old = self.release_ok(was_set, old)
        self.guard(safe_old, pc, before)
        b.store(new, storage)
        with b.if_then(was_set):
            root.decref(old)
        b.branch(done)
        b.position_at_end(raw_done)
        b.branch(done)
        b.position_at_end(done)

    def fresh_copy(self, source, size, src_shadow, pc, before):
        """New list equal to source[:]; an int-adopted source is boxed value by value."""
        root, b = self.root, self.root.b
        plain = b.append_basic_block('fresh_plain_%d' % pc)
        built = b.append_basic_block('fresh_built_%d' % pc)
        joined = b.append_basic_block('fresh_done_%d' % pc)
        b.cbranch(src_shadow, built, plain)
        b.position_at_end(plain)
        self.guard(root.type_is(source, list), pc, before)
        sliced = root.call('PyList_GetSlice', root.p, [source, root.const(0), size])
        plain_end = b.block
        b.branch(joined)
        b.position_at_end(built)
        made = root.call('PyList_New', root.p, [size])
        root.check_alloc(made)
        values = b.bitcast(root.load(source, 24, root.p), root.word.as_pointer())
        slots = b.bitcast(root.load(made, 24, root.p), root.p.as_pointer())
        start = b.block
        head = b.append_basic_block('fresh_head_%d' % pc); body = b.append_basic_block('fresh_body_%d' % pc)
        filled = b.append_basic_block('fresh_filled_%d' % pc)
        b.branch(head)
        b.position_at_end(head)
        i = b.phi(root.word); i.add_incoming(root.const(0), start)
        b.cbranch(b.icmp_signed('<', i, size), body, filled)
        b.position_at_end(body)
        b.store(root.box(I64, b.load(b.gep(values, [i]))), b.gep(slots, [i]))
        i.add_incoming(b.add(i, root.const(1)), b.block)
        b.branch(head)
        b.position_at_end(filled)
        b.branch(joined)
        b.position_at_end(joined)
        result = b.phi(root.p)
        result.add_incoming(sliced, plain_end); result.add_incoming(made, filled)
        return result

    def store_reversed_prefix(self, op, before, args):
        """seq[:k+1] = seq[k::-1] on one exact list: reverse items 0..k in place.

        Every item moves once, so reference counts end where CPython leaves them; the
        temporary list and both slices are never observable. Any other shape builds the
        real objects and assigns through CPython."""
        root, b, pc = self.root, self.root.b, op.offset
        value_id, container_id, start_id, stop_id = args
        (source, parts) = self.get(value_id)[1]
        container = self.as_obj(container_id)
        start_kind, start = self.get(start_id)
        stop_kind, stop = self.get(stop_id)
        (k_kind, k), (end_kind, end), (step_kind, step) = parts
        shape = (start_kind == OBJ and k_kind == I64 and stop_kind == I64 and end_kind == OBJ and step_kind == I64)
        if not shape:
            raise UnsupportedBytecode('typed tier: slice store shape')
        size = root.load(container, 16)
        any_list = b.or_(root.type_is(container, list), b.or_(root.type_is(container, _ShadowIntList),
                                                              root.type_is(container, _ShadowFloatList)))
        fused = b.and_(b.icmp_unsigned('==', source, container), any_list)   # 8-byte slots either way
        fused = b.and_(fused, b.and_(b.icmp_unsigned('==', start, root.addr(None)), b.icmp_unsigned('==', end, root.addr(None))))
        fused = b.and_(fused, b.icmp_signed('==', step, root.const(-1)))
        fused = b.and_(fused, b.and_(b.icmp_signed('>=', k, root.const(0)), b.icmp_signed('<', k, size)))
        fused = b.and_(fused, b.icmp_signed('==', stop, b.add(k, root.const(1))))
        self.guard(fused, pc, before)     # other shapes: the interpreter performs the assignment
        items = b.bitcast(root.load(container, 24, root.p), root.p.as_pointer())
        origin = b.block
        head = b.append_basic_block('rev_head_%d' % pc)
        body = b.append_basic_block('rev_body_%d' % pc)
        done = b.append_basic_block('rev_done_%d' % pc)
        b.branch(head)
        b.position_at_end(head)
        lo = b.phi(root.word); hi = b.phi(root.word)
        lo.add_incoming(root.const(0), origin); hi.add_incoming(k, origin)
        b.cbranch(b.icmp_signed('<', lo, hi), body, done)
        b.position_at_end(body)
        left, right = b.gep(items, [lo]), b.gep(items, [hi])
        a, c = b.load(left), b.load(right)
        b.store(c, left); b.store(a, right)
        lo.add_incoming(b.add(lo, root.const(1)), body); hi.add_incoming(b.sub(hi, root.const(1)), body)
        b.branch(head)
        b.position_at_end(done)

    def native_list_method(self, method, receiver, arg_ids, pc, before):
        """Emit list.pop/insert/append inline when CPython would not resize the storage.

        Leaves the builder in the slow (real call) block and returns
        (condition, result, native end block); the caller joins both paths."""
        root, b = self.root, self.root.b
        size = root.load(receiver, 16)
        allocated = root.load(receiver, 32)
        items = b.bitcast(root.load(receiver, 24, root.p), root.p.as_pointer())
        if method == 'pop':
            index = self.as_i64(arg_ids[0], pc, before)
            index = b.select(b.icmp_signed('<', index, root.const(0)), b.add(index, size), index)
            newsize = b.sub(size, root.const(1))
            fits = b.icmp_signed('>=', newsize, b.ashr(allocated, root.const(1)))
        else:
            fits = b.icmp_signed('>', allocated, size)
            if method == 'insert':
                where = self.as_i64(arg_ids[0], pc, before)
                where = b.select(b.icmp_signed('<', where, root.const(0)), b.add(where, size), where)
                where = b.select(b.icmp_signed('<', where, root.const(0)), root.const(0), where)
                where = b.select(b.icmp_signed('>', where, size), size, where)
        native = b.append_basic_block('method_native_%d' % pc)
        slow = b.append_basic_block('method_slow_%d' % pc)
        b.cbranch(fits, native, slow)
        b.position_at_end(native)
        if method == 'pop':
            result = b.load(b.gep(items, [index]))      # ownership moves to the caller
            self.shift(items, index, newsize, +1)
            b.store(newsize, root.field(receiver, 16, root.word))
        else:
            kind, value = self.get(arg_ids[-1])
            value = self.boxed_borrow(arg_ids[-1], pc, before)[0] if kind not in (OBJ, OWN) else value
            if kind not in (OBJ, OWN):
                raise UnsupportedBytecode('typed tier: native list store of %s' % kind)
            root.incref(value)
            position = size if method == 'append' else where
            if method == 'insert':
                self.shift(items, position, size, -1)
            b.store(value, b.gep(items, [position]))
            b.store(b.add(size, root.const(1)), root.field(receiver, 16, root.word))
            result = root.addr(None)
        native_end = b.block
        b.position_at_end(slow)
        return fits, result, native_end

    def shadow_list_method(self, method, receiver, arg_ids, pc, before):
        """pop/insert/append on an int-adopted list; anything CPython would resize deopts."""
        root, b = self.root, self.root.b
        size = root.load(receiver, 16)
        allocated = root.load(receiver, 32)
        values = b.bitcast(root.load(receiver, 24, root.p), root.word.as_pointer())
        if method == 'pop':
            index = self.as_i64(arg_ids[0], pc, before)
            index = b.select(b.icmp_signed('<', index, root.const(0)), b.add(index, size), index)
            newsize = b.sub(size, root.const(1))
            self.guard(b.and_(b.icmp_unsigned('<', index, size),
                              b.icmp_signed('>=', newsize, b.ashr(allocated, root.const(1)))), pc, before)
            value = b.load(b.gep(values, [index]))
            self.shift(values, index, newsize, +1)
            b.store(newsize, root.field(receiver, 16, root.word))
            return root.box_int(value)
        self.guard(b.icmp_signed('>', allocated, size), pc, before)
        number = self.as_i64(arg_ids[-1], pc, before)
        if method == 'insert':
            where = self.as_i64(arg_ids[0], pc, before)
            where = b.select(b.icmp_signed('<', where, root.const(0)), b.add(where, size), where)
            where = b.select(b.icmp_signed('<', where, root.const(0)), root.const(0), where)
            where = b.select(b.icmp_signed('>', where, size), size, where)
            self.shift(values, where, size, -1)
        else:
            where = size
        b.store(number, b.gep(values, [where]))
        b.store(b.add(size, root.const(1)), root.field(receiver, 16, root.word))
        return root.addr(None)

    def shift(self, items, start, end, direction):
        """direction +1: items[i] = items[i+1] for i in [start, end) (close a gap);
        direction -1: items[i] = items[i-1] for i from end down to start+1 (open a gap)."""
        root, b = self.root, self.root.b
        origin = b.block
        head = b.append_basic_block('shift_head'); body = b.append_basic_block('shift_body'); done = b.append_basic_block('shift_done')
        b.branch(head)
        b.position_at_end(head)
        i = b.phi(root.word)
        if direction > 0:
            i.add_incoming(start, origin)
            b.cbranch(b.icmp_signed('<', i, end), body, done)
            b.position_at_end(body)
            b.store(b.load(b.gep(items, [b.add(i, root.const(1))])), b.gep(items, [i]))
            i.add_incoming(b.add(i, root.const(1)), b.block)
        else:
            i.add_incoming(end, origin)
            b.cbranch(b.icmp_signed('>', i, start), body, done)
            b.position_at_end(body)
            b.store(b.load(b.gep(items, [b.sub(i, root.const(1))])), b.gep(items, [i]))
            i.add_incoming(b.sub(i, root.const(1)), b.block)
        b.branch(head)
        b.position_at_end(done)

    def read_float_item(self, container, index, pc, before):
        """container[index] as a double: adopted list -> one load; else boxed exact float."""
        root, b = self.root, self.root.b
        shadow = root.shadow_of(container, adopt=True)
        hit = b.append_basic_block('shadow_read_%d' % pc)
        plain = b.append_basic_block('plain_read_%d' % pc)
        joined = b.append_basic_block('read_done_%d' % pc)
        b.cbranch(b.icmp_unsigned('!=', shadow, ir.Constant(root.dbl.as_pointer(), None)), hit, plain)
        b.position_at_end(hit)
        size = root.load(container, 16)
        at = b.select(b.icmp_signed('<', index, root.const(0)), b.add(index, size), index)
        self.guard(b.icmp_unsigned('<', at, size), pc, before)
        fast = b.load(b.gep(shadow, [at]))
        hit_end = b.block
        b.branch(joined)
        b.position_at_end(plain)
        is_list = root.type_is(container, list)
        is_tuple = root.type_is(container, tuple)
        self.guard(b.or_(is_list, is_tuple), pc, before)
        size = root.load(container, 16)
        at = b.select(b.icmp_signed('<', index, root.const(0)), b.add(index, size), index)
        self.guard(b.icmp_unsigned('<', at, size), pc, before)
        items = b.bitcast(b.select(is_tuple, b.gep(container, [root.const(32)]), root.load(container, 24, root.p)), root.p.as_pointer())
        item = b.load(b.gep(items, [at]))
        self.vals['__item_%d' % pc] = (OBJ, item)
        slow = self.as_f64('__item_%d' % pc, pc, before, ints=False)
        plain_end = b.block
        b.branch(joined)
        b.position_at_end(joined)
        value = b.phi(root.dbl)
        value.add_incoming(fast, hit_end); value.add_incoming(slow, plain_end)
        return value

    def read_int_item(self, container, index, pc, before):
        """container[index] as an int64: int-adopted list -> one load; else exact compact int."""
        root, b = self.root, self.root.b
        shadow = root.shadow_of(container, adopt=True, kind='int')
        hit = b.append_basic_block('ishadow_read_%d' % pc)
        plain = b.append_basic_block('iplain_read_%d' % pc)
        joined = b.append_basic_block('iread_done_%d' % pc)
        b.cbranch(b.icmp_unsigned('!=', shadow, ir.Constant(root.word.as_pointer(), None)), hit, plain)
        b.position_at_end(hit)
        size = root.load(container, 16)
        at = b.select(b.icmp_signed('<', index, root.const(0)), b.add(index, size), index)
        self.guard(b.icmp_unsigned('<', at, size), pc, before)
        fast = b.load(b.gep(shadow, [at]))
        hit_end = b.block
        b.branch(joined)
        b.position_at_end(plain)
        is_list = root.type_is(container, list)
        is_tuple = root.type_is(container, tuple)
        self.guard(b.or_(is_list, is_tuple), pc, before)
        size = root.load(container, 16)
        at = b.select(b.icmp_signed('<', index, root.const(0)), b.add(index, size), index)
        self.guard(b.icmp_unsigned('<', at, size), pc, before)
        items = b.bitcast(b.select(is_tuple, b.gep(container, [root.const(32)]), root.load(container, 24, root.p)), root.p.as_pointer())
        value, ok = root.unbox_int(b.load(b.gep(items, [at])))
        self.guard(ok, pc, before)
        plain_end = b.block
        b.branch(joined)
        b.position_at_end(joined)
        result = b.phi(root.word)
        result.add_incoming(fast, hit_end); result.add_incoming(value, plain_end)
        return result

    def unpack_floats(self, obj, n, pc, before):
        """UNPACK_SEQUENCE straight into float locals: adopted list -> n loads."""
        root, b = self.root, self.root.b
        shadow = root.shadow_of(obj, adopt=True)
        hit = b.append_basic_block('shadow_unpack_%d' % pc)
        plain = b.append_basic_block('plain_unpack_%d' % pc)
        joined = b.append_basic_block('unpacked_%d' % pc)
        b.cbranch(b.icmp_unsigned('!=', shadow, ir.Constant(root.dbl.as_pointer(), None)), hit, plain)
        b.position_at_end(hit)
        self.guard(b.icmp_unsigned('==', root.load(obj, 16), root.const(n)), pc, before)
        fast = [b.load(b.gep(shadow, [root.const(n - 1 - i)])) for i in range(n)]
        hit_end = b.block
        b.branch(joined)
        b.position_at_end(plain)
        is_tuple = root.type_is(obj, tuple)
        is_list = root.type_is(obj, list)
        self.guard(b.or_(is_tuple, is_list), pc, before)
        self.guard(b.icmp_unsigned('==', root.load(obj, 16), root.const(n)), pc, before)
        items = b.bitcast(b.select(is_tuple, b.gep(obj, [root.const(32)]), root.load(obj, 24, root.p)), root.p.as_pointer())
        slow = []
        for i in range(n):
            self.vals['__unpack_%d_%d' % (pc, i)] = (OBJ, b.load(b.gep(items, [root.const(n - 1 - i)])))
            slow.append(self.as_f64('__unpack_%d_%d' % (pc, i), pc, before, ints=False))
        plain_end = b.block
        b.branch(joined)
        b.position_at_end(joined)
        out = []
        for f, sl in zip(fast, slow):
            phi = b.phi(root.dbl)
            phi.add_incoming(f, hit_end); phi.add_incoming(sl, plain_end)
            out.append((F64, phi))
        return out

    def boxed_borrow(self, value_id, pc, before):
        """(object pointer, owned?) for passing a value to C code."""
        kind, v = self.get(value_id)
        if kind in (OBJ, OWN):
            return v, False
        if kind == NULLK:
            return self.root.addr(None), False
        if kind in (I64, F64, NUM):
            return self.root.box(kind, v), True
        raise UnsupportedBytecode('typed tier: cannot pass %s to C' % kind)

    # ---- deopt -----------------------------------------------------------------
    def materialize(self, value_id):
        """Owned stack word for a value (cold path)."""
        root, b = self.root, self.root.b
        kind, v = self.get(value_id)
        resolved = self.plan.alias.get(value_id, value_id)
        if kind == OWN and resolved in getattr(self, 'iter_state', {}):
            self.write_state(self.iter_kind[resolved], v, self.iter_state[resolved])
        if kind == OWN:
            return root.stack_ref(v)
        if kind == MAYBE:
            missing = b.icmp_unsigned('==', v, ir.Constant(root.p, None))
            word = root.stack_ref(b.select(missing, root.addr(None), v))
            return b.select(missing, root.const(root.layout['null_bits']), word)
        if kind == NULLK:
            return root.const(root.layout['null_bits'])
        if kind == OBJ:
            root.incref(v)
            return root.stack_ref(v)
        if kind == BOOL:
            return b.or_(b.ptrtoint(b.select(v, root.addr(True), root.addr(False)), root.word), root.const(root.layout['tag_refcnt']))
        if kind == VSLICE:
            return root.stack_ref(root.slice_object(v))
        if kind == VCOPY:
            copied = root.call('PyList_GetSlice', root.p, [v, root.const(0), root.load(v, 16)])
            root.check_alloc(copied)
            return root.stack_ref(copied)
        if kind == VSUB:
            container, parts = v
            piece = root.slice_object(parts)
            result = root.call('PyObject_GetItem', root.p, [container, piece])
            root.decref(piece)
            root.check_alloc(result)
            return root.stack_ref(result)
        if kind == VTUP:
            index, item = v
            boxed = root.box(I64, index)
            pair = root.call('PyTuple_Pack', root.p, [root.const(2), boxed, item])
            root.check_alloc(pair)
            root.decref(boxed)
            return root.stack_ref(pair)
        return root.stack_ref(root.box(kind, v))

    def materialize_locals(self):
        root, b = self.root, self.root.b
        if self.frame_backed:
            for slot, (kind, storage, flag) in self.slots.items():
                place = b.gep(root.locals_pointer, [root.const(slot)])
                if kind == OWN:
                    with b.if_then(b.load(flag)):
                        b.store(root.stack_ref(b.load(storage)), place)   # slot was cleared at entry
                    continue
                with b.if_then(b.load(self.dirty[slot])):
                    value = tuple(b.load(x) for x in storage) if kind == NUM else b.load(storage)
                    new = root.box(kind, value)
                    old = b.load(place)
                    b.store(root.stack_ref(new), place)
                    with b.if_then(b.icmp_unsigned('!=', old, root.const(root.layout['null_bits']))):
                        root.decref(root.raw(old))         # the entry check proved an exact number
            return
        for slot, (kind, storage, flag) in self.slots.items():
            with b.if_then(b.load(flag)):
                if kind == NUM:
                    obj = root.box(NUM, tuple(b.load(s) for s in storage))
                elif kind == OBJ:
                    obj = b.load(storage)
                    root.incref(obj)
                elif kind == OWN:
                    obj = b.load(storage)               # ownership moves to the frame
                else:
                    obj = root.box(kind, b.load(storage))
                b.store(root.stack_ref(obj), b.gep(root.locals_pointer, [root.const(slot)]))

    def hand_owned_locals_to_frame(self):
        """At RETURN_VALUE: CPython clears frame locals in order, so it releases them exactly."""
        root, b = self.root, self.root.b
        for slot, (kind, storage, flag) in self.slots.items():
            if kind == OWN:
                with b.if_then(b.load(flag)):
                    b.store(root.stack_ref(b.load(storage)), b.gep(root.locals_pointer, [root.const(slot)]))
            # Unboxed locals: the frame still holds their entry objects; RETURN_VALUE
            # releases those (exact numbers) and the new values are unobservable.


class _GeneratorBody(_Body):
    def op(self, op, stack, block):
        if op.name == 'yield':
            self.suspend(op.offset, stack)
            return None
        if op.name in ('get_yield_from_iter', 'send', 'end_send'):
            self.delegate(op, stack, block)
            return None
        if op.name == 'for_iter':
            feedback = self.plan.feedback.get(op.offset)
            if feedback in ('FOR_ITER_LIST', 'FOR_ITER_TUPLE'):
                self.sequence_next(op, stack, block, feedback == 'FOR_ITER_LIST')
                return None
        if op.name == 'pop_iter':
            self.guard(self.root.safe_release(self.get(stack[-1])[1]), op.offset, stack)
        return super().op(op, stack, block)

    def sequence_next(self, op, stack, block, is_list):
        # Publish the iterator index immediately: it can also be held by the caller.
        root, b, pc = self.root, self.b, op.offset
        it = self.get(stack[-1])[1]
        seq_type = list if is_list else tuple
        self.guard(root.type_is(it, type(iter(seq_type()))), pc, stack)
        index = root.load(it, 16)
        seq = root.load(it, 24, root.p)
        self.guard(b.icmp_unsigned('!=', seq, ir.Constant(root.p, None)), pc, stack)
        # Keep an adopted list's alternate layout and exhaustion cleanup in Tier 1.
        self.guard(root.type_is(seq, seq_type), pc, stack)
        self.guard(b.icmp_unsigned('<', index, root.load(seq, 16)), pc, stack)
        items = root.load(seq, 24, root.p) if is_list else b.gep(seq, [root.const(32)])
        item = b.load(b.gep(b.bitcast(items, root.p.as_pointer()), [index]))
        b.store(b.add(index, root.const(1)), root.field(it, 16, root.word))
        root.incref(item)
        self.vals[op.results[0].id] = (OWN, item)
        self.jump(next(edge for edge in block.edges if edge.kind == 'next'))

    def suspend(self, pc, stack):
        # The fork adapter takes the top word as the yielded result and advances
        # instr_ptr to the original RESUME. The remaining words stay in the frame.
        root = self.root
        root.restore_shadows()
        words = [self.materialize(i) for i in stack]
        self.materialize_locals()
        root.leave(pc, words)

    def delegate(self, op, stack, block):
        root, b, pc = self.root, self.b, op.offset
        name = op.name
        prefix, value_id = stack[:-1], stack[-1]
        kind, value = self.get(value_id)
        edges = {edge.kind: edge for edge in block.edges if edge.kind != 'exception'}
        if name == 'end_send':
            receiver_kind, receiver = self.get(prefix[-1])
            if receiver_kind != OWN or kind != OWN:
                self.exit_to(pc, stack)
                return
            self.guard(root.safe_release(receiver), pc, stack)
            root.decref(receiver)
            self.vals[op.results[0].id] = (OWN, value)
            self.jump(next(iter(edges.values())))
            return
        if kind not in (OBJ, OWN):
            self.exit_to(pc, stack)
            return
        if name == 'get_yield_from_iter':
            # Arbitrary __iter__ and coroutine admission stay in Tier 1.
            exact_generator = root.type_is(value, types.GeneratorType)
            exact_sequence = b.or_(root.type_is(value, tuple), root.type_is(value, range))
            exact_sequence = b.or_(exact_sequence, root.type_is(value, list))
            self.guard(b.or_(exact_generator, exact_sequence), pc, stack)
            if kind == OWN:
                self.guard(root.safe_release(value), pc, stack)
            result = root.call('PyObject_GetIter', root.p, [value])
            with b.if_then(b.icmp_unsigned('==', result, ir.Constant(root.p, None)), likely=False):
                self.sync_out(pc, stack)
                self.error_exit(pc, stack)
            if kind == OWN:
                root.decref(value)
            self.vals[op.results[0].id] = (OWN, result)
            self.jump(next(iter(edges.values())))
            return

        receiver_kind, receiver = self.get(prefix[-1])
        # Exhausting an iterator can release its source and run finalizers.
        if receiver_kind != OWN or any(self.get(i)[0] in (OBJ, VSLICE, VSUB, VCOPY, VTUP) for i in prefix):
            self.exit_to(pc, stack)
            return
        # PyIter_Send can use extension am_send slots that SEND would bypass.
        # Limit it to known iterator implementations and None sends.
        supported = b.or_(root.type_is(receiver, type(iter(()))), root.type_is(receiver, type(iter([]))))
        supported = b.or_(supported, root.type_is(receiver, type(iter(range(0)))))
        self.guard(b.and_(supported, b.icmp_unsigned('==', value, root.addr(None))), pc, stack)
        with b.goto_entry_block():
            result_slot = b.alloca(root.p, name='send_result')
        self.sync_out(pc, prefix)
        status = root.call('PyIter_Send', root.i32, [receiver, value, result_slot])
        if kind == OWN:
            root.decref(value)
        with b.if_then(b.icmp_signed('<', status, ir.Constant(root.i32, 0)), likely=False):
            self.error_exit(pc, prefix)
        self.vals[op.results[0].id] = (OWN, b.load(result_slot))
        yielded = b.icmp_signed('>', status, ir.Constant(root.i32, 0))
        more = b.append_basic_block('send_yield')
        done = b.append_basic_block('send_return')
        b.cbranch(yielded, more, done)
        for branch, edge in ((more, edges['send_yield']), (done, edges['send_return'])):
            b.position_at_end(branch)
            self.sync_in(edge.target, [a.id for a in edge.arguments])
            self.jump(edge)


class _Root:
    def __init__(self, plan, entry=None, event=1, *, cache=None):
        self.plan = plan
        self.cache = cache
        self.relocatable = RELOCATABLE_ADDRESSES or cache is not None
        self.relocations = None
        self.entry = plan.graph.entry if entry is None else entry
        self.event = event          # 1: function start (RESUME), 4: loop back-jump
        self.pending = []
        self.null_at_entry = []

    # ---- small LLVM helpers -------------------------------------------------
    def const(self, value, kind=None):
        return ir.Constant(kind or self.word, value)

    def _extern_address(self, name):
        symbol = self.module.globals.get(name)
        if symbol is None:
            symbol = ir.GlobalVariable(self.module, ir.IntType(8), name)
            symbol.storage_class = 'dso_local'
        return symbol

    def _dll_base(self):
        if 'rpdll_base' not in self.module.globals:
            self.symbols.register_external('rpdll_base', _PYTHON_IMAGE[0], None)
        return self._extern_address('rpdll_base')

    def switch_offset(self, address):
        if not self.relocatable:
            return self.const(address)
        low, high = _PYTHON_IMAGE
        assert low <= address < high
        return self.const(address - low)

    def switch_address(self, word):
        if not self.relocatable:
            return word
        return self.b.sub(word, self._dll_base().ptrtoint(self.word))

    def static_word(self, address):
        if not self.relocatable:
            return self.const(address)
        return self._dll_base().gep([self.switch_offset(address)]).ptrtoint(self.word)

    def trace_callback(self, kind, address, signature, args):
        if self.relocations is not None:
            self.relocations.uncacheable.add('debug callback')
        name = 'rp_typed_trace_%s_%x' % (kind, address)
        self.symbols.register_external(name, address, None)
        return self.call(name, signature.return_type, args)

    def addr(self, obj):
        address = id(obj)
        if self.plan.generator or self.relocations is not None:
            if address not in self.frame_addresses:
                self.address_owners[address] = obj
        else:
            _KEEP.append(obj)
        if not self.relocatable:
            return self.const(address).inttoptr(self.p)
        low, high = _PYTHON_IMAGE
        if low <= address < high:
            if self.relocations is not None:
                self.relocations.static_anchor(obj, address - low)
            return self._dll_base().gep([self.switch_offset(address)])
        return self._extern_address(self.relocations.symbol(obj))

    def field(self, base, offset, kind):
        b = self.b
        return b.bitcast(b.gep(base, [self.const(offset)]), kind.as_pointer())

    def load(self, base, offset, kind=None):
        return self.b.load(self.field(base, offset, kind or self.word))

    def call(self, name, result, operands):
        return self.symbols.call(self.b, name, result, operands)

    def entry_alloca(self, kind):
        with self.b.goto_entry_block():
            return self.b.alloca(kind)

    def type_is(self, obj, typ):
        return self.b.icmp_unsigned('==', self.load(obj, 8, self.p), self.addr(typ))

    def raw(self, word_value):
        return self.b.inttoptr(self.b.and_(word_value, self.const((1 << 64) - 2)), self.p)

    def stack_ref(self, obj):
        # CPython compares the complete stack word for True, False and None.
        # Publish a new owned reference with the interpreter's immortal tag.
        b = self.b
        immortal = b.icmp_signed('<', self.load(obj, 0, self.i32), ir.Constant(self.i32, 0))
        tag = b.select(immortal, self.const(self.layout['tag_refcnt']), self.const(0))
        return b.or_(b.ptrtoint(obj, self.word), tag)

    def within53(self, v):
        b = self.b
        return b.icmp_unsigned('<=', b.add(v, self.const(EXACT53)), self.const(2 * EXACT53))

    def fabs(self, v):
        return self.b.call(self.b.module.declare_intrinsic('llvm.fabs', [self.dbl]), [v])

    def overflow_intrinsic(self, name):
        module = self.b.module
        full = 'llvm.%s.with.overflow.i64' % name
        if full in module.globals:
            return module.globals[full]
        kind = ir.FunctionType(ir.LiteralStructType([self.word, ir.IntType(1)]), [self.word, self.word])
        return ir.Function(module, kind, name=full)

    def ltype(self, kind):
        if kind == F64: return self.dbl
        if kind == I64: return self.word
        if kind == BOOL: return ir.IntType(1)
        if kind == VTUP: return ir.LiteralStructType([self.word, self.p])
        if kind == MAYBE: return self.p
        if kind in (VSLICE, VSUB, VCOPY): raise UnsupportedBytecode('typed tier: virtual slice across blocks')
        return self.p

    def cstring(self, data):
        data += b'\0'
        module = self.b.module
        g = ir.GlobalVariable(module, ir.ArrayType(ir.IntType(8), len(data)), 'str_%d' % len(module.globals))
        g.global_constant = True
        g.initializer = ir.Constant(g.type.pointee, bytearray(data))
        return self.b.bitcast(g, self.p)

    def unbox_int(self, obj):
        """Exact compact int -> (i64 value, ok)."""
        b = self.b
        is_int = self.type_is(obj, int)
        origin = b.block
        then = b.append_basic_block('int_tag'); done = b.append_basic_block('int_done')
        b.cbranch(is_int, then, done)
        b.position_at_end(then)
        tag = self.load(obj, 16)
        compact = b.icmp_unsigned('<', tag, self.const(2 << 3))
        sign = b.sub(self.const(1), b.and_(tag, self.const(3)))
        digit = b.zext(self.load(obj, 24, self.i32), self.word)
        value_then = b.mul(sign, digit)
        then_end = b.block
        b.branch(done)
        b.position_at_end(done)
        value = b.phi(self.word); value.add_incoming(self.const(0), origin); value.add_incoming(value_then, then_end)
        ok = b.phi(ir.IntType(1)); ok.add_incoming(ir.Constant(ir.IntType(1), 0), origin); ok.add_incoming(compact, then_end)
        return value, ok

    def incref(self, obj):
        b = self.b
        rc_ptr = self.field(obj, 0, self.i32)
        rc = b.load(rc_ptr)
        with b.if_then(b.icmp_signed('>=', rc, ir.Constant(self.i32, 0))):
            b.store(b.add(rc, ir.Constant(self.i32, 1)), rc_ptr)

    def decref(self, obj):
        b = self.b
        rc_ptr = self.field(obj, 0, self.i32)
        rc = b.load(rc_ptr)
        with b.if_then(b.icmp_signed('>=', rc, ir.Constant(self.i32, 0))):
            new = b.sub(rc, ir.Constant(self.i32, 1))
            b.store(new, rc_ptr)
            with b.if_then(b.icmp_signed('==', new, ir.Constant(self.i32, 0)), likely=False):
                self.call('_Py_Dealloc', ir.VoidType(), [obj])

    def slice_object(self, parts):
        """Owned PySlice for virtual parts (ints boxed, objects borrowed)."""
        values, owned = [], []
        for kind, value in parts:
            if kind == I64:
                value = self.box(I64, value); owned.append(value)
            values.append(value)
        piece = self.call('PySlice_New', self.p, values)
        for value in owned:
            self.decref(value)
        self.check_alloc(piece)
        return piece

    def shadow_of(self, obj, adopt, kind='float'):
        """Raw item pointer (double* or i64*) if obj is, or now becomes, an adopted list of
        that kind; NULL otherwise."""
        b = self.b
        dptr = self.dbl.as_pointer() if kind == 'float' else self.word.as_pointer()
        marker = _ShadowFloatList if kind == 'float' else _ShadowIntList
        adopt_fn = self.adopt_fn if kind == 'float' else self.adopt_int_fn
        adopted = b.icmp_unsigned('==', self.load(obj, 8, self.p), self.addr(marker))
        hit = b.append_basic_block('shadow_hit')
        try_adopt = b.append_basic_block('try_adopt')
        done = b.append_basic_block('shadow_known')
        b.cbranch(adopted, hit, try_adopt).set_weights([1000, 1])
        b.position_at_end(hit)
        items = b.bitcast(self.load(obj, 24, self.p), dptr)
        hit_end = b.block
        b.branch(done)
        b.position_at_end(try_adopt)
        if adopt:
            self.shadows_used = True
        made = b.call(adopt_fn, [obj, self.shadow_ctx]) if adopt else ir.Constant(dptr, None)
        adopt_end = b.block
        b.branch(done)
        b.position_at_end(done)
        result = b.phi(dptr)
        result.add_incoming(items, hit_end)
        result.add_incoming(made, adopt_end)
        return result

    def emit_shadow_support(self, module):
        """Context (stack arena) plus the adopt / restore_all helper functions."""
        p, word, dbl = self.p, self.word, self.dbl
        dptr = dbl.as_pointer()
        self.ctx_type = ir.LiteralStructType([word, ir.ArrayType(p, SHADOW_MAX_LISTS), word,
                                              ir.ArrayType(word, SHADOW_ARENA)])
        ctx_ptr = self.ctx_type.as_pointer()
        self.adopt_fn = ir.Function(module, ir.FunctionType(dptr, [p, ctx_ptr]), name='typed_adopt')
        self.restore_fn = ir.Function(module, ir.FunctionType(ir.VoidType(), [ctx_ptr]), name='typed_restore_all')
        iptr = word.as_pointer()
        self.adopt_int_fn = ir.Function(module, ir.FunctionType(iptr, [p, ctx_ptr]), name='typed_adopt_int')
        # Exits call the thunk; its body (restore_all, or nothing) is emitted at the end, so a
        # function that never adopts a list keeps no arena alive and pays no stack probe.
        self.restore_thunk = ir.Function(module, ir.FunctionType(ir.VoidType(), [ctx_ptr]), name='typed_restore_maybe')
        self.shadows_used = False
        for fn in (self.adopt_fn, self.restore_fn, self.adopt_int_fn, self.restore_thunk):
            fn.linkage = 'internal'
        saved = getattr(self, 'b', None)
        # ---- adopt(list, ctx): exact list of 1..32 exact floats, room left -> double*
        fn = self.adopt_fn
        L, ctx = fn.args
        b = self.b = ir.IRBuilder(fn.append_basic_block('entry'))
        fail = fn.append_basic_block('fail')
        null = ir.Constant(dptr, None)
        count_ptr = b.gep(ctx, [self.const(0, ir.IntType(32)), self.const(0, ir.IntType(32))])
        used_ptr = b.gep(ctx, [self.const(0, ir.IntType(32)), self.const(2, ir.IntType(32))])
        count, used = b.load(count_ptr), b.load(used_ptr)
        n = self.load(L, 16)
        ok = b.and_(self.type_is(L, list), b.and_(b.icmp_signed('>', n, self.const(0)),
                                                   b.icmp_signed('<=', n, self.const(SHADOW_MAX_ITEMS))))
        ok = b.and_(ok, b.icmp_signed('<', count, self.const(SHADOW_MAX_LISTS)))
        ok = b.and_(ok, b.icmp_signed('<=', b.add(used, b.add(n, self.const(2))), self.const(SHADOW_ARENA)))
        scan = fn.append_basic_block('scan')
        b.cbranch(ok, scan, fail)
        b.position_at_end(scan)
        items = b.bitcast(self.load(L, 24, self.p), p.as_pointer())
        base = b.gep(ctx, [self.const(0, ir.IntType(32)), self.const(3, ir.IntType(32)), used])
        shadow = b.bitcast(b.gep(base, [self.const(2)]), dptr)
        head = fn.append_basic_block('head'); body = fn.append_basic_block('body'); commit = fn.append_basic_block('commit')
        b.branch(head)
        b.position_at_end(head)
        i = b.phi(word); i.add_incoming(self.const(0), scan)
        b.cbranch(b.icmp_signed('<', i, n), body, commit)
        b.position_at_end(body)
        item = b.load(b.gep(items, [i]))
        is_float = self.type_is(item, float)
        copy = fn.append_basic_block('copy')
        b.cbranch(is_float, copy, fail)
        b.position_at_end(copy)
        b.store(self.load(item, FLOAT_VALUE, dbl), b.gep(shadow, [i]))
        i.add_incoming(b.add(i, self.const(1)), copy)
        b.branch(head)
        b.position_at_end(commit)
        b.store(b.ptrtoint(items, word), base)                      # original item array
        b.store(b.ptrtoint(L, word), b.gep(base, [self.const(1)]))  # owner (sanity)
        b.store(b.bitcast(shadow, p), self.field(L, 24, p))
        b.store(self.addr(_ShadowFloatList), self.field(L, 8, p))
        lists = b.gep(ctx, [self.const(0, ir.IntType(32)), self.const(1, ir.IntType(32)), count])
        b.store(L, lists)
        b.store(b.add(count, self.const(1)), count_ptr)
        b.store(b.add(used, b.add(n, self.const(2))), used_ptr)
        b.ret(shadow)
        b.position_at_end(fail)
        b.ret(null)
        # ---- adopt_int(list, ctx): exact list of exact compact ints, capacity <= 32 -> int64*
        fn = self.adopt_int_fn
        L, ctx = fn.args
        b = self.b = ir.IRBuilder(fn.append_basic_block('entry'))
        fail = fn.append_basic_block('fail')
        count_ptr = b.gep(ctx, [self.const(0, ir.IntType(32)), self.const(0, ir.IntType(32))])
        used_ptr = b.gep(ctx, [self.const(0, ir.IntType(32)), self.const(2, ir.IntType(32))])
        count, used = b.load(count_ptr), b.load(used_ptr)
        n = self.load(L, 16)
        cap = self.load(L, 32)
        ok = b.and_(self.type_is(L, list), b.and_(b.icmp_signed('>', n, self.const(0)),
                                                   b.icmp_signed('<=', cap, self.const(SHADOW_MAX_ITEMS))))
        ok = b.and_(ok, b.icmp_signed('<', count, self.const(SHADOW_MAX_LISTS)))
        ok = b.and_(ok, b.icmp_signed('<=', b.add(used, b.add(cap, self.const(2))), self.const(SHADOW_ARENA)))
        scan = fn.append_basic_block('scan')
        b.cbranch(ok, scan, fail)
        b.position_at_end(scan)
        items = b.bitcast(self.load(L, 24, self.p), p.as_pointer())
        base = b.gep(ctx, [self.const(0, ir.IntType(32)), self.const(3, ir.IntType(32)), used])
        values = b.gep(base, [self.const(2)])
        head = fn.append_basic_block('head'); body = fn.append_basic_block('body'); commit = fn.append_basic_block('commit')
        b.branch(head)
        b.position_at_end(head)
        i = b.phi(word); i.add_incoming(self.const(0), scan)
        b.cbranch(b.icmp_signed('<', i, n), body, commit)
        b.position_at_end(body)
        value, is_int = self.unbox_int(b.load(b.gep(items, [i])))
        copy = fn.append_basic_block('copy')
        b.cbranch(is_int, copy, fail)
        b.position_at_end(copy)
        b.store(value, b.gep(values, [i]))
        i.add_incoming(b.add(i, self.const(1)), copy)
        b.branch(head)
        b.position_at_end(commit)
        b.store(b.ptrtoint(items, word), base)                 # original item array
        b.store(n, b.gep(base, [self.const(1)]))               # original size
        b.store(b.bitcast(values, p), self.field(L, 24, p))
        b.store(self.addr(_ShadowIntList), self.field(L, 8, p))
        b.store(L, b.gep(ctx, [self.const(0, ir.IntType(32)), self.const(1, ir.IntType(32)), count]))
        b.store(b.add(count, self.const(1)), count_ptr)
        b.store(b.add(used, b.add(cap, self.const(2))), used_ptr)
        b.ret(values)
        b.position_at_end(fail)
        b.ret(ir.Constant(iptr, None))
        # ---- restore_all(ctx): doubles back into float objects, lists back to normal
        fn = self.restore_fn
        ctx = fn.args[0]
        b = self.b = ir.IRBuilder(fn.append_basic_block('entry'))
        count_ptr = b.gep(ctx, [self.const(0, ir.IntType(32)), self.const(0, ir.IntType(32))])
        used_ptr = b.gep(ctx, [self.const(0, ir.IntType(32)), self.const(2, ir.IntType(32))])
        count = b.load(count_ptr)
        outer = fn.append_basic_block('outer'); one = fn.append_basic_block('one'); finished = fn.append_basic_block('finished')
        entry = b.block
        b.branch(outer)
        b.position_at_end(outer)
        k = b.phi(word); k.add_incoming(self.const(0), entry)
        b.cbranch(b.icmp_signed('<', k, count), one, finished)
        b.position_at_end(one)
        L = b.load(b.gep(ctx, [self.const(0, ir.IntType(32)), self.const(1, ir.IntType(32)), k]))
        int_list = self.type_is(L, _ShadowIntList)
        int_block = fn.append_basic_block('restore_int'); float_block = fn.append_basic_block('restore_float')
        b.cbranch(int_list, int_block, float_block)
        b.position_at_end(int_block)
        self.emit_int_restore(fn, L)
        int_end = b.block
        b.position_at_end(float_block)
        shadow = b.bitcast(self.load(L, 24, p), dptr)
        base = b.bitcast(b.gep(b.bitcast(shadow, word.as_pointer()), [self.const(-2)]), word.as_pointer())
        items = b.inttoptr(b.load(base), p.as_pointer())
        n = self.load(L, 16)
        inner = fn.append_basic_block('inner'); ibody = fn.append_basic_block('ibody'); idone = fn.append_basic_block('idone')
        start = b.block
        b.branch(inner)
        b.position_at_end(inner)
        i = b.phi(word); i.add_incoming(self.const(0), start)
        b.cbranch(b.icmp_signed('<', i, n), ibody, idone)
        b.position_at_end(ibody)
        slot = b.gep(items, [i])
        obj = b.load(slot)
        value = b.load(b.gep(shadow, [i]))
        same = b.icmp_unsigned('==', b.bitcast(self.load(obj, FLOAT_VALUE, dbl), word), b.bitcast(value, word))
        changed = fn.append_basic_block('changed'); next_item = fn.append_basic_block('next_item')
        b.cbranch(same, next_item, changed)
        b.position_at_end(changed)
        sole = b.icmp_signed('==', self.load(obj, 0, self.i32), ir.Constant(self.i32, 1))
        with b.if_else(sole) as (reuse, fresh):
            with reuse:
                b.store(value, self.field(obj, FLOAT_VALUE, dbl))   # number identity is exempt
            with fresh:
                new = self.call('PyFloat_FromDouble', p, [value])
                self.check_alloc(new)
                b.store(new, slot)
                self.decref(obj)                                   # exact float: no Python code
        b.branch(next_item)
        b.position_at_end(next_item)
        i.add_incoming(b.add(i, self.const(1)), next_item)
        b.branch(inner)
        b.position_at_end(idone)
        b.store(b.bitcast(items, p), self.field(L, 24, p))
        b.store(self.addr(list), self.field(L, 8, p))
        k.add_incoming(b.add(k, self.const(1)), idone)
        b.branch(outer)
        b.position_at_end(int_end)
        k.add_incoming(b.add(k, self.const(1)), int_end)
        b.branch(outer)
        b.position_at_end(finished)
        b.store(self.const(0), count_ptr)
        b.store(self.const(0), used_ptr)
        b.ret_void()
        self.b = saved

    def emit_int_restore(self, fn, L):
        """Rebuild an int-adopted list's items from its raw values. Slots whose original
        object still holds the same value keep it; others get int(value). Exact ints only,
        so every release runs no Python code."""
        b, word, p = self.b, self.word, self.p
        values = b.bitcast(self.load(L, 24, p), word.as_pointer())
        base = b.gep(values, [self.const(-2)])
        items = b.inttoptr(b.load(base), p.as_pointer())
        old_size = b.load(b.gep(base, [self.const(1)]))
        size = self.load(L, 16)
        top = b.select(b.icmp_signed('>', size, old_size), size, old_size)
        start = b.block
        head = fn.append_basic_block('irestore_head'); body = fn.append_basic_block('irestore_body')
        done = fn.append_basic_block('irestore_done')
        b.branch(head)
        b.position_at_end(head)
        i = b.phi(word); i.add_incoming(self.const(0), start)
        b.cbranch(b.icmp_signed('<', i, top), body, done)
        b.position_at_end(body)
        slot = b.gep(items, [i])
        had_old = b.icmp_signed('<', i, old_size)
        has_new = b.icmp_signed('<', i, size)
        with b.if_else(had_old) as (with_old, without_old):
            with with_old:
                old = b.load(slot)
                old_value, old_ok = self.unbox_int(old)
                value = b.load(b.gep(values, [i]))
                keep = b.and_(has_new, b.and_(old_ok, b.icmp_signed('==', old_value, value)))
                with b.if_then(b.not_(keep)):
                    with b.if_then(has_new):
                        b.store(self.box(I64, value), slot)
                    self.decref(old)
            with without_old:
                b.store(self.box(I64, b.load(b.gep(values, [i]))), slot)
        i.add_incoming(b.add(i, self.const(1)), b.block)
        b.branch(head)
        b.position_at_end(done)
        b.store(b.bitcast(items, p), self.field(L, 24, p))
        b.store(self.addr(list), self.field(L, 8, p))

    def restore_shadows(self):
        self.b.call(self.restore_thunk, [self.shadow_ctx])

    def safe_release(self, obj, *, allow_small_int_dict=False):
        """i1: dropping one reference to obj cannot run Python code."""
        b = self.b
        rc = self.load(obj, 0, self.i32)
        shared = b.icmp_signed('!=', rc, ir.Constant(self.i32, 1))        # >1, or immortal (negative)
        number = b.or_(self.type_is(obj, int), self.type_is(obj, float))
        number = b.or_(number, b.or_(self.type_is(obj, str), self.type_is(obj, bytes)))   # no finalizer, no contents
        trivial = b.or_(b.icmp_unsigned('==', obj, self.addr(None)),
                        b.or_(self.type_is(obj, slice), self.type_is(obj, range)))
        origin = b.block
        check_method = b.append_basic_block('release_method')
        check_list = b.append_basic_block('release_list')
        done = b.append_basic_block('release_done')
        b.cbranch(b.or_(shared, b.or_(number, trivial)), done, check_method)
        b.position_at_end(check_method)
        method = self.type_is(obj, types.BuiltinMethodType)
        method_fields = b.append_basic_block('release_method_fields')
        receiver_block = b.append_basic_block('release_receiver')
        b.cbranch(method, method_fields, check_list)
        b.position_at_end(method_fields)
        null = ir.Constant(self.p, None)
        receiver = self.load(obj, 24, self.p)                # PyCFunctionObject.m_self
        no_module = b.icmp_unsigned('==', self.load(obj, 32, self.p), null)
        no_weakrefs = b.icmp_unsigned('==', self.load(obj, 40, self.p), null)
        has_receiver = b.icmp_unsigned('!=', receiver, null)
        b.cbranch(b.and_(has_receiver, b.and_(no_module, no_weakrefs)), receiver_block, check_list)
        b.position_at_end(receiver_block)
        method_shared = b.icmp_signed('!=', self.load(receiver, 0, self.i32), ir.Constant(self.i32, 1))
        method_end = b.block
        if allow_small_int_dict:
            candidate = b.append_basic_block('release_dict_candidate')
            scan_dict = b.append_basic_block('release_dict_scan')
            b.cbranch(method_shared, done, candidate)
            b.position_at_end(candidate)
            b.cbranch(self.type_is(receiver, dict), scan_dict, check_list)
            b.position_at_end(scan_dict)
            dict_ok = self.small_int_dict_safe(receiver)
            dict_end = b.block
            b.branch(done)
        else:
            b.cbranch(method_shared, done, check_list)
        b.position_at_end(check_list)
        scan = b.append_basic_block('release_scan')
        not_list = b.block
        b.cbranch(self.type_is(obj, list), scan, done)       # items are read only for a real list
        b.position_at_end(scan)
        list_ok = self.items_safe(obj)
        list_end = b.block
        b.branch(done)
        b.position_at_end(done)
        result = b.phi(ir.IntType(1))
        result.add_incoming(ir.Constant(ir.IntType(1), 1), origin)
        result.add_incoming(ir.Constant(ir.IntType(1), 1), method_end)
        if allow_small_int_dict:
            result.add_incoming(dict_ok, dict_end)
        result.add_incoming(ir.Constant(ir.IntType(1), 0), not_list)
        result.add_incoming(list_ok, list_end)
        return result

    def dict_lookup_safe(self, obj):
        # Dict comparisons can invoke a resident key's __eq__. Unicode tables
        # contain exact str keys. Other tables need an explicit key proof.
        b = self.b
        keys = self.load(obj, 32, self.p)                    # PyDictObject.ma_keys
        kind = self.load(keys, 10, ir.IntType(8))             # PyDictKeysObject.dk_kind
        unicode_keys = b.icmp_unsigned('!=', kind, ir.Constant(kind.type, 0))
        origin = b.block
        scan = b.append_basic_block('dict_lookup_scan')
        done = b.append_basic_block('dict_lookup_done')
        b.cbranch(unicode_keys, done, scan)
        b.position_at_end(scan)
        int_keys = self.small_int_dict_safe(obj, check_values=False)
        scanned = b.block
        b.branch(done)
        b.position_at_end(done)
        pure_keys = b.phi(ir.IntType(1))
        pure_keys.add_incoming(ir.Constant(ir.IntType(1), 1), origin)
        pure_keys.add_incoming(int_keys, scanned)
        unwatched = b.icmp_unsigned('==', self.load(obj, 24), self.const(0))
        return b.and_(unwatched, pure_keys)

    def small_int_dict_safe(self, obj, *, check_values=True):
        # Dropping an exact dict can call a dictionary watcher, or release arbitrary
        # keys and values. For lookup, only the keys matter.
        b = self.b
        checked = b.block
        head = b.append_basic_block('dict_release_next')
        item = b.append_basic_block('dict_release_item')
        done = b.append_basic_block('dict_release_done')
        pos = self.entry_alloca(self.word)
        key = self.entry_alloca(self.p)
        value = self.entry_alloca(self.p) if check_values else ir.Constant(self.p.as_pointer(), None)
        b.store(self.const(0), pos)
        keys = self.load(obj, 32, self.p)
        entries = self.load(keys, 24)                       # dk_nentries includes tombstones
        small = b.icmp_unsigned('<=', entries, self.const(8))
        if check_values:
            unwatched = b.icmp_unsigned('==', self.load(obj, 24), self.const(0))
            small = b.and_(unwatched, small)
        b.cbranch(small, head, done)
        b.position_at_end(head)
        present = self.call('PyDict_Next', self.i32, [obj, pos, key, value])
        b.cbranch(b.icmp_unsigned('!=', present, ir.Constant(self.i32, 0)), item, done)
        b.position_at_end(item)
        exact_ints = self.type_is(b.load(key), int)
        if check_values:
            exact_ints = b.and_(exact_ints, self.type_is(b.load(value), int))
        b.cbranch(exact_ints, head, done)
        b.position_at_end(done)
        result = b.phi(ir.IntType(1))
        result.add_incoming(ir.Constant(ir.IntType(1), 0), checked)
        result.add_incoming(ir.Constant(ir.IntType(1), 1), head)
        result.add_incoming(ir.Constant(ir.IntType(1), 0), item)
        return result

    def items_safe(self, container):
        """i1: every item of an exact list is shared or an exact number (releasing it runs nothing)."""
        b = self.b
        size = self.load(container, 16)
        items = b.bitcast(self.load(container, 24, self.p), self.p.as_pointer())
        origin = b.block
        head = b.append_basic_block('items_head')
        body = b.append_basic_block('items_body')
        exit_ = b.append_basic_block('items_exit')
        b.branch(head)
        b.position_at_end(head)
        i = b.phi(self.word)
        i.add_incoming(self.const(0), origin)
        b.cbranch(b.icmp_signed('<', i, size), body, exit_)
        b.position_at_end(body)
        item = b.load(b.gep(items, [i]))
        rc = self.load(item, 0, self.i32)
        ok = b.or_(b.icmp_signed('!=', rc, ir.Constant(self.i32, 1)),
                   b.or_(self.type_is(item, int), self.type_is(item, float)))
        body_end = b.block
        i.add_incoming(b.add(i, self.const(1)), body_end)
        b.cbranch(ok, head, exit_)
        b.position_at_end(exit_)
        result = b.phi(ir.IntType(1))
        result.add_incoming(ir.Constant(ir.IntType(1), 1), head)
        result.add_incoming(ir.Constant(ir.IntType(1), 0), body_end)
        return result

    def box_int(self, v):
        """New reference to int(v): -5..256 are CPython's immortal cached ints (no call)."""
        b = self.b
        small = b.icmp_unsigned('<=', b.add(v, self.const(5)), self.const(261))
        origin = b.block
        big = b.append_basic_block('box_big'); done = b.append_basic_block('box_int_done')
        cached = b.inttoptr(b.add(self.addr(0).ptrtoint(self.word), b.mul(v, self.const(SMALL_INT_STRIDE))), self.p)
        b.cbranch(small, done, big)
        b.position_at_end(big)
        made = self.call('PyLong_FromLongLong', self.p, [v])
        big_end = b.block
        b.branch(done)
        b.position_at_end(done)
        obj = b.phi(self.p)
        obj.add_incoming(cached, origin); obj.add_incoming(made, big_end)
        return obj

    def check_alloc(self, obj):
        b = self.b
        with b.if_then(b.icmp_unsigned('==', obj, ir.Constant(self.p, None)), likely=False):
            self.call('Py_FatalError', ir.VoidType(), [self.cstring(b'typed tier: out of memory in deopt')])

    def box(self, kind, v):
        b = self.b
        if kind == F64:
            obj = self.call('PyFloat_FromDouble', self.p, [v])
        elif kind == I64:
            obj = self.box_int(v)
        elif kind == NUM:
            isf, i, f = v
            as_float = b.append_basic_block('box_f'); as_int = b.append_basic_block('box_i'); done = b.append_basic_block('box_done')
            b.cbranch(isf, as_float, as_int)
            b.position_at_end(as_float); fo = self.call('PyFloat_FromDouble', self.p, [f]); fb = b.block; b.branch(done)
            b.position_at_end(as_int); io = self.box_int(i); ib = b.block; b.branch(done)
            b.position_at_end(done)
            obj = b.phi(self.p); obj.add_incoming(fo, fb); obj.add_incoming(io, ib)
        else:
            raise UnsupportedBytecode('typed tier: cannot box %s' % kind)
        self.check_alloc(obj)
        return obj

    def clear_executor(self):
        self.b.store(ir.Constant(self.p, None), self.field(self.thread, self.layout['thread_executor_offset'], self.p))

    def quiet(self):
        b, layout = self.b, self.layout
        breaker = b.load_atomic(self.field(self.thread, layout['thread_eval_breaker_offset'], self.word), 'monotonic', 8)
        code = self.addr(self.plan.code)
        code_version = b.load_atomic(self.field(code, layout['code_instrumentation_version_offset'], self.word), 'monotonic', 8)
        monitoring = self.load(code, layout['code_monitoring_offset'])
        interp = self.load(self.thread, layout['thread_interp_offset'], self.p)
        hook = self.load(interp, layout['interp_eval_frame_offset'])
        zero = self.const(0)
        quiet = b.and_(b.icmp_unsigned('==', breaker, code_version),
                       b.and_(b.icmp_unsigned('==', monitoring, zero), b.icmp_unsigned('==', hook, zero)))
        fast = b.block
        with b.if_then(b.not_(quiet), likely=False):
            quiet_slow = b.call(self.quiet_slow(), [self.frame, self.thread])
            slow = b.block
        result = b.phi(ir.IntType(1))
        result.add_incoming(ir.Constant(ir.IntType(1), 1), fast)
        result.add_incoming(quiet_slow, slow)
        return result

    def quiet_slow(self):
        module = self.b.module
        name = 'typed_quiet_slow'
        if name in module.globals:
            return module.globals[name]

        flag = ir.IntType(1)
        check = ir.Function(module, ir.FunctionType(flag, [self.p, self.p]), name=name)
        check.linkage = 'internal'
        # Keep the observer call's register saves on the cold path.
        check.calling_convention = 'preserve_allcc'
        check.attributes.add('cold')
        check.attributes.add('noinline')
        frame, thread = check.args
        b = ir.IRBuilder(check.append_basic_block('entry'))
        layout = self.layout
        breaker_ptr = b.bitcast(b.gep(thread, [self.const(layout['thread_eval_breaker_offset'])]),
                                self.word.as_pointer())
        breaker = b.load_atomic(breaker_ptr, 'monotonic', 8)
        pending = b.and_(breaker, self.const(layout['eval_events_mask']))
        with b.if_then(b.icmp_unsigned('!=', pending, self.const(0))):
            b.ret(self.const(0, flag))

        # A stale version or retained monitoring data can outlive the last
        # observer. The provider reads the current thread and live event masks.
        observed = self.symbols.call(b, 'rc_ir_frame_observers_active', ir.IntType(32), [frame])
        b.ret(b.icmp_unsigned('==', observed, self.const(0, observed.type)))
        return check

    def events_pending(self):
        b, layout = self.b, self.layout
        breaker = b.load_atomic(self.field(self.thread, layout['thread_eval_breaker_offset'], self.word), 'monotonic', 8)
        return b.icmp_unsigned('!=', b.and_(breaker, self.const(layout['eval_events_mask'])), self.const(0))

    def publish_stack(self, words):
        b, layout = self.b, self.layout
        for n, w in enumerate(words):
            b.store(w, b.gep(self.stack_base, [self.const(n)]))
        b.store(b.gep(self.stack_base, [self.const(len(words))]),
                b.bitcast(b.gep(self.frame, [self.const(layout['stackpointer_offset'])]), self.word.as_pointer().as_pointer()))

    def resume_pc(self, pc):
        """The offset the interpreter resumes at for an exit to pc: the first EXTENDED_ARG
        of the instruction, so a resumed jump still reads its complete argument."""
        starts = self.__dict__.get('_resume_starts')
        if starts is None:
            starts = self._resume_starts = {i.offset: i.start_offset for i in dis.get_instructions(self.plan.code)}
        return starts.get(pc, pc)

    def leave(self, pc, words):
        """Publish owned stack words, set the PC and return to the interpreter."""
        self.publish_stack(words)
        b, layout = self.b, self.layout
        destination = b.gep(self.addr(self.plan.code), [self.const(layout['code_data_offset'] + self.resume_pc(pc))])
        b.store(destination, self.field(self.frame, layout['instrptr_offset'], self.p))
        self.clear_executor()
        b.ret(destination)

    def emit_leaf_entry(self, module):
        """Return a bound local or constant without changing any frame-owned reference."""
        code = self.plan.code
        if not getattr(ctypes.pythonapi, 'PyUnstable_RPFunction_SetNative', None):
            return
        instructions = tuple(dis.get_instructions(code))
        if not instructions or instructions[0].opname != 'RESUME' or instructions[0].arg != 0:
            return
        if code.co_exceptiontable or len(instructions) != 3:
            self.emit_float_ratio_entry(module, instructions)
            return
        start, load, done = instructions
        if start.opname != 'RESUME' or start.arg != 0 or done.opname != 'RETURN_VALUE':
            return
        from_local = load.opname in ('LOAD_FAST', 'LOAD_FAST_BORROW', 'LOAD_FAST_CHECK')
        if from_local:
            if not 0 <= load.arg < code.co_argcount + code.co_kwonlyargcount:
                return
        elif load.opname != 'LOAD_CONST':
            return

        # The fork has already bound arguments, checked observers and pinned
        # this executable. Between entry and return there is no reentrant work.
        p = self.p
        signature = ir.FunctionType(self.i32, [p, p, self.i32, p, p.as_pointer()])
        entry = ir.Function(module, signature, name='typed_leaf_entry')
        _, frame, _, _, result = entry.args
        b = self.b = ir.IRBuilder(entry.append_basic_block('entry'))
        if from_local:
            offset = self.layout['locals_offset'] + load.arg * (self.word.width // 8)
            value = self.raw(self.load(frame, offset))
        else:
            value = self.addr(load.argval)  # Owned by the frame's code.
        self.incref(value)
        b.store(value, result)
        # A pending callback before entry may already have saved this frame.
        return_offset = self.layout['code_data_offset'] + done.offset
        return_pc = self.addr(code).gep([self.const(return_offset)])
        b.store(return_pc, self.field(frame, self.layout['instrptr_offset'], p))
        b.ret(self.const(2, self.i32))  # Py_RP_RETURN: CPython clears and pops the frame.

    def emit_float_ratio_entry(self, module, instructions):
        """Lower a direct return of an exact float's ratio when both integers fit."""
        if not getattr(ctypes.pythonapi, '_PyRP_FaultNextInstruction', None):
            return
        hot = [ins for ins in instructions[1:] if ins.opname != 'NOP'][:4]
        if len(hot) != 4:
            return
        load, attr, call, done = hot
        code = self.plan.code
        if (load.opname not in ('LOAD_FAST', 'LOAD_FAST_BORROW', 'LOAD_FAST_CHECK')
                or load.arg >= code.co_argcount + code.co_kwonlyargcount
                or attr.opname != 'LOAD_ATTR' or not attr.arg & 1
                or attr.argval != 'as_integer_ratio'
                or call.opname != 'CALL' or call.arg != 0 or done.opname != 'RETURN_VALUE'):
            return
        # CALL must begin the return expression with an empty operand stack,
        # including when the interpreter looks up errors in its inline caches.
        call_end = instructions[instructions.index(call) + 1].start_offset
        if any(handler.start < call_end and handler.end > call.offset
               and (handler.depth or handler.start > call.offset or handler.end < call_end)
               for handler in dis.Bytecode(code).exception_entries):
            return

        p, word, i32 = self.p, self.word, self.i32
        signature = ir.FunctionType(i32, [p, p, i32, p, p.as_pointer()])
        entry = ir.Function(module, signature, name='typed_leaf_entry')
        thread, frame, _, _, result = entry.args
        b = self.b = ir.IRBuilder(entry.append_basic_block('entry'))
        layout = self.layout
        instrptr = self.field(frame, layout['instrptr_offset'], p)
        code_address = self.addr(code)

        def publish_pc(offset):
            b.store(code_address.gep([self.const(layout['code_data_offset'] + offset)]), instrptr)

        def decline_unless(condition):
            with b.if_then(b.not_(condition), likely=False):
                b.ret(self.const(0, i32))  # Py_RP_DECLINE: frame and stack untouched.

        def is_null(obj):
            return b.icmp_unsigned('==', obj, ir.Constant(p, None))

        # The real frame owns the argument. A subclass may override the method.
        offset = layout['locals_offset'] + load.arg * (word.width // 8)
        value = self.raw(self.load(frame, offset))
        decline_unless(b.not_(is_null(value)))
        decline_unless(self.type_is(value, type(0.0)))

        # A normal binary64 value is (+/-) significand * 2**(exponent - 1075).
        # Remove factors of two before checking that the denominator fits.
        bits = self.load(value, FLOAT_VALUE)
        exponent = b.and_(b.lshr(bits, self.const(52)), self.const(0x7ff))
        decline_unless(b.icmp_unsigned('<', b.sub(exponent, self.const(1)), self.const(0x7fe)))
        significand = b.or_(b.and_(bits, self.const((1 << 52) - 1)), self.const(1 << 52))
        cttz = ir.Function(module, ir.FunctionType(word, [word, ir.IntType(1)]),
                           name='llvm.cttz.i64')
        zeros = b.call(cttz, [significand, ir.Constant(ir.IntType(1), 1)])
        shift = b.sub(self.const(1075), b.add(exponent, zeros))
        decline_unless(b.icmp_unsigned('<', shift, self.const(64)))
        magnitude = b.lshr(significand, zeros)
        negative = b.icmp_signed('<', bits, self.const(0))
        numerator_value = b.select(negative, b.neg(magnitude), magnitude)

        # CPython owns the recursion decision near the C stack limit. A
        # reference tracer can also observe how the ratio is constructed.
        near_limit = self.call('_Py_ReachedRecursionLimitWithMargin', i32,
                               [thread, self.const(1, i32)])
        decline_unless(b.icmp_signed('==', near_limit, self.const(0, i32)))
        allocator = self.call('_PyMem_GetCurrentAllocatorName', p, [])
        decline_unless(b.not_(is_null(allocator)))
        # The allocator query takes a mutex. Recheck observers in case another
        # thread enabled them while this thread waited.
        observed = self.call('rc_ir_frame_observers_active', i32, [frame])
        decline_unless(b.icmp_signed('==', observed, self.const(0, i32)))
        tracer = self.call('PyRefTracer_GetTracer', p, [ir.Constant(p.as_pointer(), None)])
        decline_unless(is_null(tracer))
        publish_pc(call.offset)
        # Keep CPython's constructors and shift allocation sizes. The reduced
        # signed significand is exactly representable as a double.
        numerator = self.call('PyLong_FromDouble', p, [b.sitofp(numerator_value, self.dbl)])
        with b.if_then(is_null(numerator), likely=False):
            b.ret(self.const(-1, i32))  # Py_RP_ERROR
        # CPython caches 1 and every allowed shift (0 through 63).
        exponent_arg = self.call('PyLong_FromLong', p, [b.trunc(shift, i32)])
        denominator = self.call('PyNumber_Lshift', p, [self.addr(1), exponent_arg])
        with b.if_then(is_null(denominator), likely=False):
            self.decref(numerator)
            b.ret(self.const(-1, i32))
        pair = self.call('PyTuple_Pack', p, [self.const(2), numerator, denominator])
        self.decref(numerator)
        self.decref(denominator)
        with b.if_then(is_null(pair), likely=False):
            b.ret(self.const(-1, i32))

        # A tuple allocation can schedule GC. Expose the completed CALL's
        # stack and let CPython run the periodic check exactly once.
        breaker = b.load_atomic(self.field(thread, layout['thread_eval_breaker_offset'], word),
                                'monotonic', 8)
        pending = b.and_(breaker, self.const(layout['eval_events_mask']))
        with b.if_then(b.icmp_unsigned('!=', pending, self.const(0)), likely=False):
            stack_pointer = self.field(frame, layout['stackpointer_offset'], word.as_pointer())
            stack = b.load(stack_pointer)
            b.store(b.ptrtoint(pair, word), stack)
            b.store(b.gep(stack, [self.const(1)]), stack_pointer)
            status = self.call('_Py_HandlePending', i32, [thread])
            with b.if_then(b.icmp_signed('!=', status, self.const(0, i32)), likely=False):
                b.ret(self.const(-1, i32))
            publish_pc(call_end)
            b.ret(self.const(1, i32))  # Py_RP_CONTINUE: observers may have changed.
        publish_pc(done.offset)
        b.store(pair, result)
        b.ret(self.const(2, i32))  # Py_RP_RETURN

    def emit_trampoline(self, module, body, resume_offset):
        """Vectorcall entry: bind a real frame, run the body, let CPython finish the frame."""
        self.emit_leaf_entry(module)
        p, word, code = self.p, self.word, self.plan.code
        kind = ir.FunctionType(p, [p, p.as_pointer(), word, p, p])
        tramp = ir.Function(module, kind, name='trampoline')
        original, args, nargsf, kwnames, saved = tramp.args
        b = self.b = ir.IRBuilder(tramp.append_basic_block('entry'))
        count = b.and_(nargsf, self.const((1 << 63) - 1))
        # Positional calls only; CPython's frame initializer binds defaults (or raises).
        fits = b.and_(b.icmp_unsigned('<=', count, self.const(code.co_argcount)),
                      b.icmp_unsigned('==', kwnames, ir.Constant(p, None)))
        with b.if_then(b.not_(fits), likely=False):
            target = b.bitcast(saved, kind.as_pointer() if False else ir.FunctionType(p, [p, p.as_pointer(), word, p]).as_pointer())
            b.ret(b.call(target, [original, args, nargsf, kwnames]))
        inner_kind = ir.FunctionType(p, [p, p.as_pointer(), word, p])
        inner = ir.Function(module, inner_kind, name='typed_inner')
        b.ret(self.call('rc_ir_frame_run_vectorcall', p, [b.bitcast(inner, p), original, args, nargsf, kwnames]))
        original, args, nargsf, kwnames = inner.args
        b = self.b = ir.IRBuilder(inner.append_basic_block('entry'))
        count = b.and_(nargsf, self.const((1 << 63) - 1))
        frame = self.call('rc_ir_frame_enter_keywords', p, [original, self.addr(code), args, count, self.addr(()),
                                                             self.const(resume_offset)])
        with b.if_then(b.icmp_unsigned('==', frame, ir.Constant(p, None)), likely=False):
            b.ret(ir.Constant(p, None))
        thread = self.call('PyThreadState_Get', p, [])
        nlocals = provider.localsplus_count(code)
        stack_base = b.gep(b.bitcast(b.gep(frame, [self.const(self.layout['locals_offset'])]), word.as_pointer()),
                           [self.const(nlocals)])
        next_pc = b.call(body, [frame, stack_base, thread])
        with b.if_then(b.icmp_unsigned('==', next_pc, ir.Constant(p, None)), likely=False):
            self.call('rc_ir_frame_leave_raw', ir.IntType(32), [frame, ir.Constant(ir.IntType(32), 0), self.const(resume_offset)])
            b.ret(ir.Constant(p, None))
        b.ret(self.call('rc_ir_frame_resume_python', p, [frame]))

    # ---- emission -----------------------------------------------------------
    def emit(self):
        binding.initialize_native_target(); binding.initialize_native_asmprinter()
        plan, code = self.plan, self.plan.code
        self.address_owners = {}
        if self.relocatable:
            from .typed_cache import Relocations

            objects = self.cache.runtime_objects if self.cache is not None else _runtime_objects()
            self.relocations = Relocations(plan, objects)
        if plan.generator or self.relocations is not None:
            # Dispatch verifies the original code and scope. Those objects are
            # kept alive by the executing frame, so the handle can stay weak.
            self.frame_addresses = {id(obj) for obj in (
                code, *code.co_consts, plan.function.__globals__, plan.function.__builtins__)}
        self.symbols = CPythonSymbols()
        for name, address in provider.addresses().items():
            self.symbols.register_external('rc_ir_frame_' + name, address, provider)
        self.symbols.register_external('rc_typed_pow', _POW_ADDRESS, _ucrt)
        self.layout = layout = provider.layout()
        module = ir.Module(name='typed_tier')
        self.module = module
        module.triple = binding.get_process_triple()
        self.p = p = ir.IntType(8).as_pointer()
        self.word = word = ir.IntType(64)
        self.dbl = ir.DoubleType()
        self.i32 = ir.IntType(32)
        body = ir.Function(module, ir.FunctionType(p, [p, word.as_pointer(), p]), name='body')
        frame, incoming_stack, thread = body.args
        self.frame, self.thread = frame, thread
        entry = body.append_basic_block('entry')
        start = body.append_basic_block('start')
        self.emit_shadow_support(module)
        b = self.b = ir.IRBuilder(start)
        with b.goto_block(entry):
            self.shadow_ctx = b.alloca(self.ctx_type, name='shadow_ctx')
        nlocals = provider.localsplus_count(code)
        self.locals_pointer = b.bitcast(b.gep(frame, [self.const(layout['locals_offset'])]), word.as_pointer())
        self.stack_base = b.gep(self.locals_pointer, [self.const(nlocals)])
        b.store(incoming_stack, b.bitcast(b.gep(frame, [self.const(layout['stackpointer_offset'])]), word.as_pointer().as_pointer()))
        resume = next(i for i in dis.get_instructions(code) if i.opname == 'RESUME')
        ordered = [i.offset for i in dis.get_instructions(code)]
        self.next_pc = dict(zip(ordered, ordered[1:]))
        entry_block = plan.graph.blocks[self.entry]
        nparams = len(entry_block.parameters)
        executable = self.load(frame, layout['frame_executable_offset'])
        active = self.load(thread, layout['thread_frame_offset'], p)
        valid = b.and_(b.icmp_unsigned('==', self.raw(executable), self.addr(code)), b.icmp_unsigned('==', active, frame))
        valid = b.and_(valid, b.icmp_unsigned('==', incoming_stack, b.gep(self.stack_base, [self.const(nparams)])))
        with b.if_then(b.not_(valid), likely=False):
            self.call('PyErr_SetString', ir.VoidType(), [self.addr(SystemError), self.cstring(b'invalid typed frame')])
            self.clear_executor(); b.ret(ir.Constant(p, None))
        # A failed entry check continues in the interpreter with nothing changed: after
        # RESUME for a function start, at the loop header for a back-jump entry.
        fail_pc = self.next_pc[resume.offset] if self.event == 1 else self.entry
        if self.event == 2:
            fail_pc = self.next_pc[self.entry]
        stack_words = [b.load(b.gep(self.stack_base, [self.const(i)])) for i in range(nparams)]
        with b.if_then(b.not_(self.quiet()), likely=False):
            self.leave(fail_pc, stack_words)
        # Thrash guard: entries whose runs keep exiting without completing a native loop
        # iteration spend a small budget; at zero the entry declines at once and the
        # interpreter keeps running (no restart, no repeated boxing round trips).
        self.budget = ir.GlobalVariable(module, word, name='entry_budget')
        self.budget.initializer = self.const(ENTRY_BUDGET)
        with b.if_then(b.icmp_signed('<=', b.load(self.budget), self.const(0)), likely=False):
            self.leave(fail_pc, stack_words)
        with b.goto_entry_block():
            self.progress = b.alloca(word, name='progress')
        b.store(self.const(0), self.progress)
        body_type = _GeneratorBody if plan.generator else _Body
        main = body_type(self, plan, args={}, frame_backed=True)
        region = plan.region(self.entry)
        if not region:
            raise UnsupportedBytecode('typed tier: empty region')
        # Loop-header stack values: only iterators, owned by the frame stack.
        main.entry_iterators = [param.id for param in entry_block.parameters]
        main.classify_iterators()
        entry_values, entry_states = {}, {}
        deferred_owned = []
        for param, slot_word in zip(entry_block.parameters, stack_words):
            kind = main.iter_kind.get(param.id)
            pkind = plan.values.get(param.id)
            if plan.generator and pkind == NULLK:
                # An interpreted LOAD_ATTR may leave a method receiver here.
                null = b.icmp_unsigned('==', slot_word, self.const(layout['null_bits']))
                with b.if_then(b.not_(null), likely=False):
                    self.leave(fail_pc, stack_words)
                entry_values[param.id] = ir.Constant(p, None)
                continue
            if kind is None and pkind in (OWN, MAYBE):
                # e.g. the list a comprehension is building: owned by the stack word.
                obj = self.raw(slot_word)
                null = b.icmp_unsigned('==', slot_word, self.const(layout['null_bits']))
                if pkind == OWN:
                    with b.if_then(null, likely=False):
                        self.leave(fail_pc, stack_words)
                tagged = b.icmp_unsigned('!=', b.and_(slot_word, self.const(1)), self.const(0))
                deferred_owned.append((b.and_(tagged, b.not_(null)), obj))
                entry_values[param.id] = b.select(null, ir.Constant(p, None), obj)
                continue
            if pkind != OWN or kind is None:
                raise UnsupportedBytecode('typed tier: loop entry carries a non-iterator stack value')
            obj = self.raw(slot_word)
            owned = b.icmp_unsigned('==', b.and_(slot_word, self.const(1)), self.const(0))
            with b.if_then(b.not_(b.and_(owned, main.iter_type_ok(kind, obj))), likely=False):
                self.leave(fail_pc, stack_words)
            entry_values[param.id] = obj
            entry_states[param.id] = main.load_state(kind, obj)
        main.load_frame(lambda: self.leave(fail_pc, stack_words))
        for borrowed, obj in deferred_owned:
            with b.if_then(borrowed):
                self.incref(obj)              # a borrowed stack word: take a reference
        # The region now owns the loop's stack values; exits publish them again.
        b.store(self.stack_base, b.bitcast(b.gep(frame, [self.const(layout['stackpointer_offset'])]), word.as_pointer().as_pointer()))

        def on_return(body_, value_id, pc, stack):
            # RETURN_VALUE owns frame cleanup; unboxed locals simply vanish.
            self.restore_shadows()
            words = [body_.materialize(i) for i in stack]
            body_.hand_owned_locals_to_frame()
            self.leave(pc, words)
        main.emit_blocks(on_return, entry=self.entry, region=region,
                         entry_values=entry_values, entry_states=entry_states)
        # Every exit writes its own stack values, then shares one tail that writes the
        # locals back once (keeps code size linear in exits + locals).
        tail = body.append_basic_block('exit_tail')
        with b.goto_block(tail):
            destination = b.phi(p, name='exit_pc')
            depth = b.phi(word, name='exit_depth')
        for exit_block, pc, stack_ids, owner, iterators, values in self.pending:
            owner.iter_state = iterators          # positions as they were at this guard
            owner.vals = values                   # values as they were at this guard (paths may rejoin later)
            b.position_at_end(exit_block)
            if _DEOPT_TRACE is not None:          # debugging only: record the exit pc
                fnty = ir.FunctionType(ir.VoidType(), [self.word])
                self.trace_callback('deopt', _DEOPT_TRACE_ADDRESS, fnty, [self.const(pc)])
            self.restore_shadows()                # adopted lists become ordinary lists again
            words = [owner.materialize(i) for i in stack_ids]
            for n, w in enumerate(words):
                b.store(w, b.gep(self.stack_base, [self.const(n)]))
            destination.add_incoming(b.gep(self.addr(code), [self.const(layout['code_data_offset'] + self.resume_pc(pc))]), b.block)
            depth.add_incoming(self.const(len(words)), b.block)
            b.branch(tail)
        b.position_at_end(tail)
        if self.pending:
            progressed = b.icmp_signed('>', b.load(self.progress), self.const(0))
            b.store(b.select(progressed, self.const(ENTRY_BUDGET), b.sub(b.load(self.budget), self.const(1))), self.budget)
            main.materialize_locals()
            b.store(b.gep(self.stack_base, [depth]),
                    b.bitcast(b.gep(frame, [self.const(layout['stackpointer_offset'])]), word.as_pointer().as_pointer()))
            b.store(destination, self.field(frame, layout['instrptr_offset'], p))
            self.clear_executor()
            b.ret(destination)
        else:
            b.unreachable()
        b.position_at_end(entry)
        for cache in self.null_at_entry:
            b.store(ir.Constant(p, None), cache)
        thunk = ir.IRBuilder(self.restore_thunk.append_basic_block('entry'))
        if self.shadows_used:
            thunk.call(self.restore_fn, [self.restore_thunk.args[0]])
        thunk.ret_void()
        zero32 = ir.Constant(ir.IntType(32), 0)
        b.store(self.const(0), b.gep(self.shadow_ctx, [zero32, zero32]))
        b.store(self.const(0), b.gep(self.shadow_ctx, [zero32, ir.Constant(ir.IntType(32), 2)]))
        b.branch(start)
        if self.event == 1 and not plan.generator:
            self.emit_trampoline(module, body, resume.offset)
        objects = []
        lowered = _finish(plan.graph, module, None, self.symbols, frame_entry=True,
                          entry_offset=resume.offset if self.event == 1 else self.entry,
                          abi='frame', execution_owners=tuple(self.address_owners.values()),
                          compile_options=(('typed_tier', 2),),
                          _object_callback=objects.append if self.cache is not None else None,
                          _symbol_mappings=self.relocations.addresses if self.relocations is not None else None)
        if self.cache is not None:
            self.cache.capture(lowered, self.relocations, module, objects[0] if objects else b'')
        return lowered
