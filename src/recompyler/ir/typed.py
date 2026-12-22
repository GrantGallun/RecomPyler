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
from ._adaptive import GENERIC_ENTRY_MIN_OPS, uses_adaptive_type as _uses_adaptive_type
from .builder import build, build_code, UnsupportedBytecode
from .semantics import contract
from .symbols import CPythonSymbols
from .lower_llvm import provider, _finish
from ._typed_cache_bindings import _ShadowFloatList, _ShadowIntList
from ._typed_config import (
    LOOP_ENTRIES, START_MIN_OPS, ENTRY_BUDGET, SHADOW_MAX_LISTS, SHADOW_MAX_ITEMS,
    SHADOW_ARENA, _ARRAY_TYPE, _COUNT_TYPE, _DEFAULTDICT_TYPE, _EMPTY_RANGE,
    _BYTES_ITER_TYPE, _BYTEARRAY_ITER_TYPE, _STR_ASCII_ITER_TYPE, _NONE_TYPE,
    _SAFE_BUILTINS, _on_fork, _runtime_objects,
)

# Value kinds. OBJ = borrowed object, OWN = owned object, NUM = int-or-float
# local (flag, i64, f64), VTUP = virtual (index, item) pair from enumerate.
F64, I64, OBJ, OWN, NUM, BOOL, VTUP, NULLK = 'f64', 'i64', 'obj', 'own', 'num', 'bool', 'vtup', 'null'
VSLICE, VSUB, VCOPY = 'vslice', 'vsub', 'vcopy'
VRANGE, VRANGE_ITER = 'vrange', 'vrange_iter'
VSEQ_SLICE, VSEQ_SLICE_ITER = 'vseq_slice', 'vseq_slice_iter'
VCHAR = 'vchar'      # unboxed compact-ASCII 1-char str codepoint (i64 0..127; boxed via PyUnicode_FromOrdinal)
VSTR = 'vstr'        # virtual compact-ASCII str view: (ptr: i8*, len: i64, case_mode: i8)
VCOMPLEX = 'vcomplex'  # unboxed complex number: (real: f64, imag: f64)
VNTUP = 'vntup'        # generalized virtual N-tuple: tuple of (elem_kind, elem_val)
VOBJ = 'vobj'          # virtual slotted object: (cls, tuple of (field_kind, field_val))
MAYBE = 'maybe'      # owned object or NULL (LOAD_FAST_AND_CLEAR of a possibly unbound local)   # VCOPY: list[:] about to be stored to a local   # virtual slice object; virtual list[slice] awaiting its consumer
ARITH = {0: '+', 13: '+', 10: '-', 23: '-', 5: '*', 18: '*', 11: '/', 24: '/',
         8: '**', 21: '**', 2: '//', 15: '//', 6: '%', 19: '%',
         1: '&', 14: '&', 7: '|', 20: '|', 12: '^', 25: '^',
         3: '<<', 16: '<<', 9: '>>', 22: '>>'}
BITWISE_SYMBOLS = {'&', '|', '^', '<<', '>>'}
_LONG_SLOTS = {'+': 'long_add', '-': 'long_subtract', '*': 'long_multiply',
               '//': 'long_floor_divide', '%': 'long_remainder'}
_DIVISION_SLOTS = ('//', '%')
SUBSCR = 26
LIST_METHODS = {'insert': 2, 'pop': 1, 'append': 1}   # name -> positional arity we accept
EXACT53 = 1 << 53
SMALL_INT_STRIDE = id(1) - id(0)
assert all(id(i) == id(0) + i * SMALL_INT_STRIDE for i in range(-5, 257)), 'small ints not contiguous'
FLOAT_VALUE = provider.layout().get('float_value_offset', 16)
FUNC_GLOBALS = 16
FUNC_CODE = 48
FUNC_DEFAULTS = 56
FUNC_CLOSURE = 72
PURE_OPS = {'resume', 'nop', 'constant', 'small_int', 'copy', 'swap', 'binary', 'compare', 'branch',
            'to_bool', 'jump', 'return', 'unary', 'call', 'global.load', 'null', 'load_attr', 'store_attr',
            'build_tuple', 'unpack',
            'frame.borrow', 'frame.load', 'frame.load_check',
            'frame.borrow_borrow', 'frame.load_load', 'frame.store', 'frame.store_store'}
LOAD_OPS = ('frame.borrow', 'frame.load', 'frame.load_check', 'frame.borrow_borrow', 'frame.load_load')

_ucrt = ctypes.CDLL('ucrtbase')
_ntdll = ctypes.WinDLL('ntdll')
_CHKSTK_ADDRESS = ctypes.cast(_ntdll.__chkstk, ctypes.c_void_p).value
_POW_ADDRESS = ctypes.cast(_ucrt.pow, ctypes.c_void_p).value
_FMOD_ADDRESS = ctypes.cast(_ucrt.fmod, ctypes.c_void_p).value
_SIN_ADDRESS = ctypes.cast(_ucrt.sin, ctypes.c_void_p).value
_COS_ADDRESS = ctypes.cast(_ucrt.cos, ctypes.c_void_p).value
_EXP_ADDRESS = ctypes.cast(_ucrt.exp, ctypes.c_void_p).value
_LOG_ADDRESS = ctypes.cast(_ucrt.log, ctypes.c_void_p).value
_ATAN2_ADDRESS = ctypes.cast(_ucrt.atan2, ctypes.c_void_p).value
_MATH_C_ADDRS = {
    '__chkstk': _CHKSTK_ADDRESS,
    'rc_typed_pow': _POW_ADDRESS, 'rc_typed_fmod': _FMOD_ADDRESS,
    'rc_typed_sin': _SIN_ADDRESS, 'rc_typed_cos': _COS_ADDRESS,
    'rc_typed_exp': _EXP_ADDRESS, 'rc_typed_log': _LOG_ADDRESS,
    'rc_typed_atan2': _ATAN2_ADDRESS,
}
_KEEP = []
import collections as _collections
DECLINES = _collections.Counter()   # reason -> count, for the decline histogram
_CELL_TYPE = type((lambda: _KEEP).__closure__[0]) if False else type((lambda x: (lambda: x))(0).__closure__[0])
GENERIC_OPS = {'call', 'call_kw', 'load_attr', 'store_attr', 'binary', 'compare', 'to_bool',
               'contains', 'build_tuple', 'build_list', 'store_subscr', 'unary', 'format_simple',
               'format_spec', 'convert', 'build_string', 'call_ex', 'intrinsic_unary', 'for_iter'}
# Typed ops that may consume an owned temporary without taking its reference.
RELEASES_INPUTS = {'binary', 'compare', 'to_bool', 'unary', 'contains', 'is', 'store_subscr', 'build_tuple', 'build_list'}
_BINARY_API = {0: 'Add', 1: 'And', 2: 'FloorDivide', 3: 'Lshift', 4: 'MatrixMultiply', 5: 'Multiply',
               6: 'Remainder', 7: 'Or', 8: 'Power', 9: 'Rshift', 10: 'Subtract', 11: 'TrueDivide', 12: 'Xor'}
import ctypes as _ct
import math as _math
import opcode as _opcode
from . import attr_ic as _attr_ic
from . import vstr as _vstr
from . import vcomplex as _vcomplex
_OP_LOAD_ATTR_INSTANCE_VALUE = _attr_ic.OP_LOAD_ATTR_INSTANCE_VALUE
_OP_STORE_ATTR_INSTANCE_VALUE = _attr_ic.OP_STORE_ATTR_INSTANCE_VALUE
_OP_LOAD_ATTR_METHOD_WITH_VALUES = _attr_ic.OP_LOAD_ATTR_METHOD_WITH_VALUES
_OP_LOAD_ATTR_METHOD_NO_DICT = _attr_ic.OP_LOAD_ATTR_METHOD_NO_DICT
_HT_CACHED_KEYS_OFFSET = _attr_ic.HT_CACHED_KEYS_OFFSET
_SCALARS = (int, float, str, bool, _NONE_TYPE, bytes)
_MATH_ATTRS = frozenset((
    'sqrt', 'floor', 'ceil', 'trunc', 'fabs', 'exp', 'log', 'sin', 'cos', 'atan2', 'hypot', 'isqrt',
))
# Exact containers may still hold arbitrary objects. Searches that compare
# their elements, set lookups and bytes operations that request buffers from
# tuple or list elements must expose the frame before the call.
_SAFE_METHODS = {
    str: ('join', 'split', 'rsplit', 'strip', 'lstrip', 'rstrip', 'startswith', 'endswith', 'find', 'rfind',
          'replace', 'lower', 'upper', 'isdigit', 'isalpha', 'isspace', 'isalnum', 'partition', 'rpartition',
          'expandtabs', 'splitlines', 'count', 'center', 'ljust', 'rjust', 'zfill', 'translate'),
    list: ('append', 'copy', 'reverse', 'extend', 'insert'),
    dict: ('get', 'keys', 'values', 'items', 'copy', 'setdefault', '__contains__'),
    set: ('copy',),
    frozenset: ('copy',),
    float: ('as_integer_ratio', 'is_integer', 'hex'),
    int: ('as_integer_ratio', 'bit_length', 'bit_count'),
    bytes: ('find', 'rfind', 'count', 'strip', 'split'),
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
    for name in ('append', 'pop', 'extend')
}
_DICT_GET_DEF = _ct.c_void_p.from_address(id(dict.get) + 40).value
_GENERIC_GETATTR = _ct.cast(_ct.pythonapi.PyObject_GenericGetAttr, _ct.c_void_p).value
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


import weakref
_HANDLES = weakref.WeakKeyDictionary()
_GENERATOR_HANDLES = weakref.WeakKeyDictionary()


def _resolve_global(function, name):
    g = function.__globals__
    if name in g:
        return g[name]
    return function.__builtins__.get(name, None)


def _inspect_vobj_class(cls, nargs):
    """Return positional slot names if `cls` is a pure slotted class with simple __init__."""
    if not isinstance(cls, type) or not (1 <= nargs <= 4):
        return None
    if (cls.__new__ is not object.__new__
            or '__new__' in cls.__dict__
            or cls.__getattribute__ is not object.__getattribute__
            or hasattr(cls, '__del__')
            or getattr(cls, '__dictoffset__', 1) != 0
            or getattr(cls, '__weakrefoffset__', 1) != 0):
        return None
    init = cls.__dict__.get('__init__')
    if type(init) is not types.FunctionType:
        return None
    code = init.__code__
    if (code.co_argcount != 1 + nargs
            or (code.co_flags & (inspect.CO_VARARGS | inspect.CO_VARKEYWORDS))
            or code.co_kwonlyargcount or code.co_cellvars or code.co_freevars):
        return None
    ins = [i for i in dis.get_instructions(init) if i.opname != 'RESUME']
    pos_to_attr = {}
    idx = 0
    n = len(ins)
    while idx < n:
        op = ins[idx]
        if op.opname == 'RETURN_CONST' and op.argval is None and idx == n - 1:
            break
        if (op.opname == 'LOAD_CONST' and op.argval is None
                and idx + 1 == n - 1 and ins[idx + 1].opname == 'RETURN_VALUE'):
            break
        if op.opname in ('LOAD_FAST_BORROW_LOAD_FAST_BORROW', 'LOAD_FAST_LOAD_FAST'):
            val_slot, self_slot = op.arg >> 4, op.arg & 0xF
            if self_slot != 0 or not (1 <= val_slot <= nargs):
                return None
            if idx + 1 >= n or ins[idx + 1].opname != 'STORE_ATTR':
                return None
            attr = ins[idx + 1].argval
            idx += 2
        elif op.opname in ('LOAD_FAST', 'LOAD_FAST_BORROW'):
            val_slot = op.arg
            if not (1 <= val_slot <= nargs):
                return None
            if (idx + 2 >= n or ins[idx + 1].opname not in ('LOAD_FAST', 'LOAD_FAST_BORROW')
                    or ins[idx + 1].arg != 0 or ins[idx + 2].opname != 'STORE_ATTR'):
                return None
            attr = ins[idx + 2].argval
            idx += 3
        else:
            return None
        if val_slot in pos_to_attr or attr in pos_to_attr.values():
            return None
        if type(getattr(cls, attr, None)).__name__ != 'member_descriptor':
            return None
        pos_to_attr[val_slot] = attr
    if len(pos_to_attr) != nargs:
        return None
    return tuple(pos_to_attr[k] for k in range(1, nargs + 1))


class Plan:
    """Kinds for every SSA value, block parameter and local slot."""

    def __init__(self, function, graph=None, *, depth=0, feedback=None, _call_chain=(), _graphs=None):
        self.function = function
        # The builder verifies a function's original bytecode. Type evidence,
        # call chains and forced exits belong to each individual solve.
        self._graphs = {} if _graphs is None else _graphs
        if graph is None:
            graph = self._graphs.get(function)
            if graph is None or graph.code is not function.__code__:
                graph = self._graphs[function] = build(function)
        self.graph = graph
        self.code = graph.code
        self.depth = depth
        self._call_chain = frozenset(_call_chain) | {function}
        self.is_pure_self_rec = False
        self.self_rec_globals = set()
        self.generator = bool(self.code.co_flags & inspect.CO_GENERATOR)
        self.resume_offsets = {}
        self.cell_slots = set()
        if self.generator or self.code.co_cellvars:
            instructions = tuple(dis.get_instructions(self.code))
            self.cell_slots = {i.arg for i in instructions if i.opname == 'MAKE_CELL'}
            if self.generator:
                self.resume_offsets = {i.offset: i.arg for i in instructions if i.opname == 'RESUME'}
        self._feedback = feedback
        self.feedback = (feedback[id(self.code)] if (feedback is not None and id(self.code) in feedback) else {
            i.offset: i.opname for i in dis.get_instructions(self.code, adaptive=True)
        })
        self.list_method_loads = {
            op.results[0].id: op.attributes['argval']
            for block in self.graph.blocks.values()
            for op in block.operations
            if op.name == 'load_attr' and len(op.results) == 2
            and op.attributes['argval'] in _LIST_DESCRIPTOR_DEFS
            and self.feedback.get(op.offset) == 'LOAD_ATTR_METHOD_NO_DICT'
        }
        self.dict_get_loads = ({
            op.results[0].id
            for block in self.graph.blocks.values()
            for op in block.operations
            if op.name == 'load_attr' and len(op.results) == 2
            and op.attributes['argval'] == 'get'
            and self.feedback.get(op.offset) == 'LOAD_ATTR_METHOD_NO_DICT'
        } if _SYNC_TRACE is None else set())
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
        self.inst_attr_loads = set()   # load_attr offsets backed by an inline-cache AttrLoadSpec
        self.attr_ic_loads = {}        # load_attr offset -> attr_ic.AttrLoadSpec
        self.attr_ic_stores = {}       # store_attr offset -> specialized store opname
        self.py_method_loads = {}      # result id -> (load_pc, fb, FunctionType) for inlineable methods
        self.c_method_loads = {}       # result id -> (load_pc, descr_obj, d_type, ml_flags) for C methods
        self.math_attr_loads = {}      # load_attr offset -> (attr_name, math_fn) for `math.<fn>`
        self.float_is_int_loads = set()  # load_attr result ids for `float.is_integer`
        self.bigint_lists = set()      # local list slots fed by unbounded additive/multiplicative recurrence
        self.bigint_slots = set()      # local scalar slots participating in unbounded bigint recurrence
        self.bigint_vals = set()       # SSA value ids carrying potential bigints
        self.wide_sources = set()      # observed width closure, before speculative widening
        self.vntup_shapes = {}         # value id -> tuple of element kinds for VNTUP
        self.vntup_slot_shapes = {}    # local slot -> tuple of element kinds for VNTUP locals
        self.vntup_subscr_idx = {}     # binary SUBSCR offset -> normalized constant index for VNTUP
        self.vntup_return_shape = None # common VNTUP return shape across return ops
        self.vstr_const_slices = {}    # binary SUBSCR offset -> (start, stop) for constant slice on VSTR
        self.seq_const_slices = {}     # binary SUBSCR offset -> (start, stop) for constant slice on list/tuple
        self.vobj_shapes = {}          # value id -> (cls, field_names, elem_kinds) for VOBJ
        self.vobj_slot_shapes = {}     # local slot -> (cls, field_names, elem_kinds) for VOBJ locals
        self.vobj_attr_idx = {}        # load_attr offset -> field index for VOBJ
        self.vobj_return_shape = None  # common VOBJ return shape across return ops
        self.vobj_classes = {}         # cls -> cls.__init__ for VOBJ entry guard
        self._const_ints = {}
        for _blk in self.graph.blocks.values():
            for _op in _blk.operations:
                if _op.name == 'small_int' and _op.results:
                    self._const_ints[_op.results[0].id] = _op.attributes['argval']
                elif _op.name == 'constant' and _op.results and type(_op.attributes['argval']) is int:
                    self._const_ints[_op.results[0].id] = _op.attributes['argval']
        self.argcount = self.code.co_argcount
        code = self.code
        # Slots CPython binds before RESUME: positional, keyword-only, *args, **kwargs.
        self.bound_args = (code.co_argcount + code.co_kwonlyargcount
                           + bool(code.co_flags & inspect.CO_VARARGS) + bool(code.co_flags & inspect.CO_VARKEYWORDS))
        self.solve()

    def _callee(self, function):
        return Plan(function, depth=self.depth + 1, feedback=self._feedback,
                    _call_chain=self._call_chain, _graphs=self._graphs)

    def kind(self, value):
        return self.values.get(self.alias.get(value.id, value.id))

    def _value_sources(self, *, arithmetic=False):
        """Frame transfers shared by identity and integer width analysis."""
        # SSA IDs are nonnegative. Use their own namespace for frame slots.
        sources = {vid: [~slot] for vid, slot in self.loads.items()}
        outputs = []
        for block in self.graph.blocks.values():
            for edge in block.edges:
                if edge.kind != 'exception':
                    for param, arg in zip(self.graph.blocks[edge.target].parameters, edge.arguments):
                        sources.setdefault(param.id, []).append(arg.id)
            for op in block.operations:
                args = op.arguments
                # Floor division and remainder have no specialized integer
                # opcode. Follow them only from an observed wide result.
                symbol = ARITH.get(op.attributes['oparg']) if arithmetic and op.name == 'binary' else None
                if op.name == 'return':
                    outputs.append(args[0].id)
                elif (op.name == 'copy'
                      or (not arithmetic and op.name in ('build_tuple', 'build_list'))
                      or (symbol in _LONG_SLOTS and (symbol in _DIVISION_SLOTS
                          or self.feedback.get(op.offset, '').endswith('_INT')))):
                    sources[op.results[0].id] = [arg.id for arg in args]
                elif op.name == 'frame.store':
                    sources.setdefault(~op.attributes['oparg'], []).append(args[0].id)
                elif op.name == 'frame.store_load':
                    stored, loaded = op.attributes['slots']
                    sources.setdefault(~stored, []).append(args[0].id)
                    sources[op.results[0].id] = [~loaded]
                elif op.name == 'frame.store_store':
                    for slot, arg in zip(op.attributes['slots'], reversed(args)):
                        sources.setdefault(~slot, []).append(arg.id)
        return outputs, sources

    def _selection_slots(self, selections):
        """Keep the objects feeding returned selections despite numeric feedback."""
        from .._stencil_analysis import _source_closure

        outputs, sources = self._value_sources()
        returned = _source_closure(outputs, sources)
        if returned.isdisjoint(selections):
            return ()
        sources.update(selections)
        inputs = _source_closure(returned.intersection(selections), sources)
        return {~vid for vid in inputs if vid < 0}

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
        const_int_ids = set()
        const_ascii_chars = {}
        global_res = {}
        obj_only = set()
        copy_edges = []
        for block in graph.blocks.values():
            for op in block.operations:
                if op.name in LOAD_OPS:
                    for slot, result in zip(op.attributes.get('slots', (op.attributes.get('oparg'),)), op.results):
                        loads[result.id] = slot
                elif op.name == 'small_int':
                    const_int_ids.add(op.results[0].id)
                elif op.name == 'constant':
                    val = op.attributes['argval']
                    if type(val) is int and abs(val) < EXACT53:
                        const_int_ids.add(op.results[0].id)
                    elif type(val) is str and len(val) == 1 and ord(val) < 128:
                        const_ascii_chars[op.results[0].id] = ord(val)
                elif op.name == 'global.load':
                    global_res[op.results[0].id] = _resolve_global(self.function, op.attributes['argval'])
                elif op.name == 'load_attr' and global_res.get(op.arguments[0].id) is _math:
                    aname = op.attributes['argval']
                    if aname in _MATH_ATTRS:
                        global_res[op.results[0].id] = getattr(_math, aname)
        self.loads = loads
        self.const_ascii_chars = const_ascii_chars
        self.global_res = global_res
        _float_math = (_math.sqrt, _math.fabs, _math.sin, _math.cos, _math.exp, _math.log,
                       _math.atan2, _math.floor, _math.ceil, _math.trunc)
        demand = {}
        selections = {}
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
                elif op.name == 'call' and op.arguments:
                    gfn = global_res.get(op.arguments[0].id)
                    if gfn is None and self._feedback is not None:
                        gfn = self._feedback.get(('call', id(self.code), op.offset))
                    if (gfn is min or gfn is max) and len(op.arguments) >= 4:
                        selections[op.results[0].id] = [a.id for a in op.arguments[2:]]
                    elif gfn in _float_math:
                        for arg in op.arguments[2:]:
                            if arg.id in loads:
                                demand.setdefault(loads[arg.id], set()).add(F64)
                    elif gfn is _math.isqrt:
                        for arg in op.arguments[2:]:
                            if arg.id in loads:
                                demand.setdefault(loads[arg.id], set()).add(I64)
                elif op.name == 'binary':
                    sym = ARITH.get(op.attributes.get('oparg'))
                    if sym in BITWISE_SYMBOLS and any(a.id in const_int_ids for a in op.arguments):
                        for arg in op.arguments:
                            if arg.id in loads:
                                demand.setdefault(loads[arg.id], set()).add(I64)
                    elif op.attributes.get('oparg') == SUBSCR and op.arguments[0].id in loads:
                        obj_only.add(loads[op.arguments[0].id])
                elif op.name == 'store_subscr' and op.arguments[1].id in loads:
                    obj_only.add(loads[op.arguments[1].id])
                elif op.name in ('is', 'load_attr', 'get_iter', 'unpack'):
                    if op.name == 'load_attr' and op.attributes.get('argval') == 'is_integer':
                        continue
                    for arg in op.arguments:
                        if arg.id in loads:
                            obj_only.add(loads[arg.id])
                elif op.name == 'frame.store' and op.arguments[0].id in loads:
                    copy_edges.append((loads[op.arguments[0].id], op.attributes.get('oparg')))
                elif op.name == 'frame.store_load' and op.arguments[0].id in loads:
                    copy_edges.append((loads[op.arguments[0].id], op.attributes['slots'][0]))
                elif op.name == 'frame.store_store':
                    first, second = op.attributes['slots']
                    if op.arguments[1].id in loads:
                        copy_edges.append((loads[op.arguments[1].id], first))
                    if op.arguments[0].id in loads:
                        copy_edges.append((loads[op.arguments[0].id], second))
        if selections:
            obj_only.update(self._selection_slots(selections))
        for _ in range(4):
            changed = False
            for src, dst in copy_edges:
                if src in obj_only or dst in obj_only:
                    continue
                dst_want = demand.get(dst)
                if dst_want and len(dst_want) == 1:
                    cur = demand.setdefault(src, set())
                    if not dst_want <= cur:
                        cur |= dst_want
                        changed = True
            if not changed:
                break
        for slot in obj_only:
            demand.pop(slot, None)
        self.obj_only = obj_only
        self.demand = demand
        self._detect_bigint_recurrence(loads)
        for slot in self.bigint_slots:
            self.demand.pop(slot, None)
        if self.depth:
            for slot in range(self.argcount):
                want = self.demand.get(slot)
                self.locals[slot] = F64 if want == {F64} else I64 if want == {I64} else OBJ
        for _ in range(12):
            before = (dict(self.values), dict(self.locals), set(self.return_kinds), set(self.unsupported))
            self._pass()
            if (self.values, self.locals, self.return_kinds, self.unsupported) == before:
                if len(self.return_kinds) > 1 and self.depth:
                    raise UnsupportedBytecode('typed tier: mixed return kinds')
                if not self.depth:
                    self._check_pure_self_rec()
                    self._validate()
                self._mark_float_sites()
                self._compute_nonneg()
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
            if VTUP in kinds or BOOL in kinds or (VCHAR in kinds and kinds != {VCHAR}) or (OWN in kinds and not kinds <= {OWN, OBJ}):
                if self.depth:
                    raise UnsupportedBytecode('typed tier: unsupported value stored to a local')
                # Mixed values: hold the local boxed (an owned object), numbers boxed on store.
                self.locals[slot] = None if VTUP in kinds else OWN
                continue
            if kinds == {VCHAR}:
                self.locals[slot] = VCHAR
                continue
            if OWN in kinds:
                if OBJ in kinds and self.depth:
                    raise UnsupportedBytecode('typed tier: local mixes owned objects and other values')
                self.locals[slot] = OWN
                continue
            if kinds == {VSTR} and not self.generator and not self.depth:
                self.locals[slot] = VSTR
                continue
            if kinds == {VCOMPLEX} and not self.generator and not self.depth:
                self.locals[slot] = VCOMPLEX
                continue
            if kinds == {VNTUP} and not self.generator and not self.depth:
                shapes = set()
                for _blk in self.graph.blocks.values():
                    for _op in _blk.operations:
                        if _op.name == 'frame.store' and _op.attributes.get('oparg') == slot:
                            _s = self.vntup_shapes.get(self.alias.get(_op.arguments[0].id, _op.arguments[0].id))
                            if _s is not None:
                                shapes.add(_s)
                        elif _op.name == 'frame.store_store':
                            _s1, _s2 = _op.attributes['slots']
                            if _s1 == slot:
                                _s = self.vntup_shapes.get(self.alias.get(_op.arguments[1].id, _op.arguments[1].id))
                                if _s is not None: shapes.add(_s)
                            if _s2 == slot:
                                _s = self.vntup_shapes.get(self.alias.get(_op.arguments[0].id, _op.arguments[0].id))
                                if _s is not None: shapes.add(_s)
                if len(shapes) == 1:
                    _sh = next(iter(shapes))
                    if all(k in (I64, F64, BOOL, VCHAR) for k in _sh):
                        self.locals[slot] = VNTUP
                        self.vntup_slot_shapes[slot] = _sh
                        continue
            if kinds == {VOBJ} and not self.generator and not self.depth:
                shapes = set()
                for _blk in self.graph.blocks.values():
                    for _op in _blk.operations:
                        if _op.name == 'frame.store' and _op.attributes.get('oparg') == slot:
                            _s = self.vobj_shapes.get(self.alias.get(_op.arguments[0].id, _op.arguments[0].id))
                            if _s is not None:
                                shapes.add(_s)
                        elif _op.name == 'frame.store_store':
                            _s1, _s2 = _op.attributes['slots']
                            if _s1 == slot:
                                _s = self.vobj_shapes.get(self.alias.get(_op.arguments[1].id, _op.arguments[1].id))
                                if _s is not None: shapes.add(_s)
                            if _s2 == slot:
                                _s = self.vobj_shapes.get(self.alias.get(_op.arguments[0].id, _op.arguments[0].id))
                                if _s is not None: shapes.add(_s)
                if len(shapes) == 1:
                    _sh = next(iter(shapes))
                    if all(k in (I64, F64, BOOL, VCHAR) for k in _sh[2]):
                        self.locals[slot] = VOBJ
                        self.vobj_slot_shapes[slot] = _sh
                        continue
            if VSTR in kinds or VCOMPLEX in kinds or VNTUP in kinds or VOBJ in kinds:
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

    def _check_pure_self_rec(self):
        """Enable unboxed direct self-recursion only when the whole function is pure and numeric-returning."""
        rec_offsets = [off for off, det in self.calls.items() if det[0] == 'self_rec']
        if not rec_offsets:
            return
        code = self.code
        pure_ok = (
            not self.generator and not self.generic and not self.unsupported
            and not (code.co_flags & (inspect.CO_VARARGS | inspect.CO_VARKEYWORDS))
            and not code.co_kwonlyargcount and not code.co_cellvars and not code.co_freevars
            and not self.graph.exceptions
            and len(self.return_kinds) == 1
            and next(iter(self.return_kinds)) in (I64, F64)
            and all(self.locals.get(s) in (I64, F64, OBJ) for s in range(code.co_argcount))
            and all(
                op.name not in ('store_subscr', 'store_attr', 'store_slice', 'list_append', 'build_map', 'build_tuple', 'build_list')
                and not (op.name == 'call' and self.calls.get(op.offset, (None,))[0] in ('method', 'list'))
                for blk in self.graph.blocks.values() for op in blk.operations
            )
        )
        if pure_ok:
            self.is_pure_self_rec = True
            return
        # Fall back to generic C API for impure/side-effecting recursive functions.
        for off in rec_offsets:
            self.calls.pop(off, None)
            self.generic.add(off)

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

    def region(self, start, *, stop_at=None, iterating=()):
        """Blocks natively reachable from start: stop at blocks holding an unsupported op
        (the region exits there) and never enter bad blocks. For cost estimates,
        iterating headers follow the next item instead of exhaustion."""
        if start in self.bad_blocks:
            return set()
        seen, pending = set(), [start]
        while pending:
            offset = pending.pop()
            if offset in seen or offset in self.bad_blocks:
                continue
            seen.add(offset)
            block = self.graph.blocks[offset]
            if any(op.offset in self.unsupported or (stop_at and stop_at(op)) for op in block.operations):
                continue
            for edge in block.edges:
                if edge.kind == 'exhausted' and offset in iterating:
                    continue
                if edge.kind not in ('exception', 'resume') and edge.target in self.graph.blocks:
                    pending.append(edge.target)
        return seen

    def _generic_call(self, op):
        return op.offset in self.generic and op.name in ('call', 'call_kw', 'call_ex')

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
                          else VCOMPLEX if type(value) is complex and not self.depth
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
                if kind == VNTUP and slot in self.vntup_slot_shapes:
                    self.vntup_shapes[result.id] = self.vntup_slot_shapes[slot]
                if kind == VOBJ and slot in self.vobj_slot_shapes:
                    self.vobj_shapes[result.id] = self.vobj_slot_shapes[slot]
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
        elif name == 'build_tuple' and not self.generator:
            ekinds = tuple(self.kind(a) for a in op.arguments)
            if (1 <= len(ekinds) <= 4
                    and all(k in (I64, F64, BOOL, VCHAR, OBJ) for k in ekinds)
                    and self._vntup_uses_ok(r[0].id, len(ekinds), ekinds)):
                v[r[0].id] = VNTUP
                self.vntup_shapes[r[0].id] = ekinds
            elif self.depth:
                raise UnsupportedBytecode('typed tier: inlined build_tuple must be virtual')
            else:
                if not all(k in (F64, I64, BOOL, VCHAR, OBJ, OWN) for k in ekinds):
                    raise UnsupportedBytecode('typed tier: %s element kind' % name)
                v[r[0].id] = OWN
        elif name == 'build_list' and not self.generator:
            if not all(self.kind(a) in (F64, I64, BOOL, VCHAR, OBJ, OWN) for a in op.arguments):
                raise UnsupportedBytecode('typed tier: %s element kind' % name)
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
            elif fb == 'FOR_ITER' and not self.depth and (source == 'bytes' or self._wants_bytes_iter(op)):
                v[r[0].id] = I64
                self.iter_source[op.arguments[0].id] = 'bytes'
                return
            elif fb == 'FOR_ITER' and not self.depth and (source == 'str' or self._wants_str_iter(op)):
                v[r[0].id] = VCHAR
                self.iter_source[op.arguments[0].id] = 'str'
                return
            else:
                raise UnsupportedBytecode('typed tier: unspecialized for loop')
            self.iter_source[op.arguments[0].id] = 'enumerate' if v[r[0].id] == VTUP else 'range' if v[r[0].id] == I64 else 'seq'
        elif name == 'unpack':
            if self.kind(op.arguments[0]) == VTUP:
                if arg != 2:
                    raise UnsupportedBytecode('typed tier: enumerate pair unpack')
                v[r[0].id], v[r[1].id] = OBJ, I64
            elif self.kind(op.arguments[0]) == VNTUP:
                shape = self.vntup_shapes.get(self.alias.get(op.arguments[0].id, op.arguments[0].id))
                if shape is None or arg != len(shape):
                    raise UnsupportedBytecode('typed tier: vntup unpack arity')
                for i, result in enumerate(r):
                    v[result.id] = shape[len(shape) - 1 - i]
            else:
                owned = self.kind(op.arguments[0]) == OWN
                for result in r:
                    v[result.id] = OWN if owned else OBJ
        elif name == 'binary':
            self._binary(op)
        elif name == 'compare':
            if any(a.id in self.bigint_vals or self.loads.get(a.id) in self.bigint_slots for a in op.arguments):
                raise UnsupportedBytecode('typed tier: bigint comparison')
            ak = [self.kind(a) for a in op.arguments]
            vchar_cmp = (VCHAR in ak and all(
                k == VCHAR or self.alias.get(a.id, a.id) in self.const_ascii_chars
                for a, k in zip(op.arguments, ak)))
            vstr_cmp = (VSTR in ak and set(ak) <= {VSTR, OBJ} and op.attributes.get('oparg', 0) >> 5 in (2, 3))
            vcmp_cmp = (VCOMPLEX in ak and set(ak) <= {VCOMPLEX, F64, I64, OBJ} and op.attributes.get('oparg', 0) >> 5 in (2, 3))
            if not (vchar_cmp or vstr_cmp or vcmp_cmp or set(ak) <= {I64, F64, NUM, None}
                    or self.feedback.get(op.offset, '') in ('COMPARE_OP_INT', 'COMPARE_OP_FLOAT')):
                raise UnsupportedBytecode('typed tier: object comparison')
            v[r[0].id] = BOOL
        elif name == 'is':
            if any(self.kind(a) in (I64, F64, NUM, BOOL) for a in op.arguments):
                raise UnsupportedBytecode('typed tier: identity of numbers')
            v[r[0].id] = BOOL
        elif name == 'contains' and not self.depth and self.kind(op.arguments[1]) == VSTR:
            if self.kind(op.arguments[0]) not in (OBJ, VSTR):
                raise UnsupportedBytecode('typed tier: non-str contains on vstr')
            v[r[0].id] = BOOL
        elif name == 'contains' and not self.depth and self.feedback.get(op.offset) in ('CONTAINS_OP_DICT', 'CONTAINS_OP_SET'):
            if self.kind(op.arguments[1]) not in (OBJ, OWN) or self.kind(op.arguments[0]) in (None, VSLICE, VSUB, VCOPY, VTUP):
                raise UnsupportedBytecode('typed tier: untyped container contains')
            v[r[0].id] = BOOL
        elif name == 'to_bool':
            kind = self.kind(op.arguments[0])
            if kind not in (BOOL, I64, F64, OBJ, OWN, VCHAR, VSTR, VCOMPLEX, None):
                raise UnsupportedBytecode('typed tier: truth of %s' % kind)
            v[r[0].id] = BOOL
        elif name == 'unary':
            if op.instruction.opname == 'UNARY_NOT':
                v[r[0].id] = BOOL
            elif op.instruction.opname == 'UNARY_INVERT' and self.kind(op.arguments[0]) == I64:
                v[r[0].id] = I64
            elif op.instruction.opname == 'UNARY_NEGATIVE' and self.kind(op.arguments[0]) in (I64, F64, VCOMPLEX):
                v[r[0].id] = self.kind(op.arguments[0])
            else:
                raise UnsupportedBytecode('typed tier: unary op on an object')
        elif name == 'return':
            kind = self.kind(op.arguments[0])
            if kind is not None:
                self.return_kinds.add(kind)
                if kind == VNTUP:
                    shape = self.vntup_shapes.get(self.alias.get(op.arguments[0].id, op.arguments[0].id))
                    if shape is None:
                        raise UnsupportedBytecode('typed tier: vntup return without shape')
                    if self.vntup_return_shape is None:
                        self.vntup_return_shape = shape
                    elif self.vntup_return_shape != shape:
                        raise UnsupportedBytecode('typed tier: mixed vntup return shape')
                elif kind == VOBJ:
                    shape = self.vobj_shapes.get(self.alias.get(op.arguments[0].id, op.arguments[0].id))
                    if shape is None:
                        raise UnsupportedBytecode('typed tier: vobj return without shape')
                    if self.vobj_return_shape is None:
                        self.vobj_return_shape = shape
                    elif self.vobj_return_shape != shape:
                        raise UnsupportedBytecode('typed tier: mixed vobj return shape')
        elif name == 'null':
            v[r[0].id] = NULLK
        elif name == 'load_attr':
            attribute = op.attributes['argval']
            fb = self.feedback.get(op.offset)
            if (self.globals.get(self.alias.get(op.arguments[0].id, op.arguments[0].id)) is _math
                    and attribute in _MATH_ATTRS):
                target = getattr(_math, attribute)
                self.globals[r[0].id] = target
                self.math_attr_loads[op.offset] = (attribute, target)
                v[r[0].id] = OBJ
                if len(r) == 2:
                    v[r[1].id] = NULLK
                return
            if ((arg & 1) and len(r) == 2 and attribute == 'is_integer'
                    and self.kind(op.arguments[0]) == F64):
                self.float_is_int_loads.add(r[0].id)
                v[r[0].id] = OBJ
                v[r[1].id] = F64
                return
            if not (arg & 1) and len(r) == 1 and attribute in ('real', 'imag') and self.kind(op.arguments[0]) == VCOMPLEX:
                v[r[0].id] = F64
                return
            if not (arg & 1) and len(r) == 1 and self.kind(op.arguments[0]) == VOBJ:
                shape = self.vobj_shapes.get(self.alias.get(op.arguments[0].id, op.arguments[0].id))
                if shape is not None and attribute in shape[1]:
                    idx = shape[1].index(attribute)
                    self.vobj_attr_idx[op.offset] = idx
                    v[r[0].id] = shape[2][idx]
                    return
                raise UnsupportedBytecode('typed tier: vobj attribute ' + str(attribute))
            owner_global = self.globals.get(self.alias.get(op.arguments[0].id, op.arguments[0].id))
            cdo = provider.layout()['code_data_offset'] if self._feedback is None else 0
            ic_spec, resolved_target = _attr_ic.classify_load_attr(
                fb, arg, len(r), owner_global, attribute, self.code, cdo, op.offset
            )
            if ic_spec is not None:
                self.attr_ic_loads[op.offset] = ic_spec
                if not ic_spec.push_null:
                    self.inst_attr_loads.add(op.offset)
                if resolved_target is not None:
                    self.globals[r[0].id] = resolved_target
                    v[r[0].id] = OBJ
                else:
                    v[r[0].id] = OWN
                if ic_spec.push_null:
                    v[r[1].id] = NULLK
                return
            if ((arg & 1) and len(r) == 2 and self.depth < 3 and not self.generator
                    and fb in _attr_ic.METHOD_IC_OPS and _attr_ic.METHOD_IC_OPS[fb]
                    and (fb != 'LOAD_ATTR_METHOD_WITH_VALUES' or _HT_CACHED_KEYS_OFFSET)):
                descr_obj = None
                if self._feedback is not None:
                    descr_obj = self._feedback.get(('method', id(self.code), op.offset))
                else:
                    descr_obj = _attr_ic.read_method_descr(self.code, cdo, op.offset, fb)
                if type(descr_obj) is types.FunctionType and self._method_load_inlineable(op, descr_obj):
                    self.py_method_loads[r[0].id] = (op.offset, fb, descr_obj)
                    v[r[0].id] = OBJ
                    v[r[1].id] = self.kind(op.arguments[0]) or OBJ
                    return
                if fb == 'LOAD_ATTR_METHOD_NO_DICT' and descr_obj is not None:
                    cm = _attr_ic.inspect_c_method_descr(descr_obj, attribute)
                    if cm is not None:
                        d_type, ml_flags = cm
                        self.c_method_loads[r[0].id] = (op.offset, descr_obj, d_type, ml_flags)
                        v[r[0].id] = OBJ
                        v[r[1].id] = self.kind(op.arguments[0]) or OBJ
                        return
            if self.depth or arg & 1 or attribute not in LIST_METHODS:
                raise UnsupportedBytecode('typed tier: attribute ' + str(attribute))
            v[r[0].id] = OWN
            self.method_of[r[0].id] = attribute
        elif name == 'store_attr':
            fb = self.feedback.get(op.offset)
            if (fb in _attr_ic.STORE_IC_OPS and _attr_ic.STORE_IC_OPS[fb]
                    and self.kind(op.arguments[0]) in (F64, I64, OBJ, OWN, BOOL, VCHAR, None)
                    and self.kind(op.arguments[1]) in (OBJ, OWN, None)):
                self.attr_ic_stores[op.offset] = fb
                return
            raise UnsupportedBytecode('typed tier: store_attr')
        elif name == 'build_slice':
            v[r[0].id] = VSLICE
        elif name == 'binary_slice':
            if (not self.depth
                    and self.kind(op.arguments[0]) == VSTR
                    and self.kind(op.arguments[1]) in (I64, OBJ, OWN)
                    and self.kind(op.arguments[2]) in (I64, OBJ, OWN)):
                v[r[0].id] = VSTR
            elif (not self.depth
                    and self.kind(op.arguments[0]) in (OBJ, OWN)
                    and self.kind(op.arguments[1]) in (I64, OBJ, OWN)
                    and self.kind(op.arguments[2]) in (I64, OBJ, OWN)):
                v[r[0].id] = OWN
            else:
                raise UnsupportedBytecode('typed tier: binary_slice')
        elif name == 'store_subscr' and not self.depth and self.feedback.get(op.offset) not in (
                'STORE_SUBSCR_LIST_INT', 'STORE_SUBSCR', 'STORE_SUBSCR_DICT'):
            raise UnsupportedBytecode('typed tier: store into an unknown container')
        elif (name == 'store_subscr' and not self.depth and self.feedback.get(op.offset) == 'STORE_SUBSCR_DICT'
              and self.kind(op.arguments[0]) not in (F64, I64, OBJ, OWN, BOOL, VCHAR)):
            raise UnsupportedBytecode('typed tier: unsupported dict store_subscr value')
        elif (name == 'store_subscr' and not self.depth and self.feedback.get(op.offset) == 'STORE_SUBSCR'
              and not (self.kind(op.arguments[2]) == I64 and self.kind(op.arguments[0]) in (F64, I64))):
            raise UnsupportedBytecode('typed tier: untyped store_subscr')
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
        self.remainder_reads = set()
        if self.depth and not self.inst_attr_loads:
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
            if consumer.name == 'call' and index >= 2:
                detail = self.calls.get(consumer.offset)
                if detail and detail[0] in ('sqrt', 'math1', 'math2', 'math_i64', 'float'):
                    return True
                if detail and detail[0] == 'inline' and detail[2].locals.get(index - 2) == F64:
                    return True
                if detail and detail[0] == 'inline_method' and detail[2].locals.get(index - 1) == F64:
                    return True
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
                        and ARITH[consumer.attributes.get('oparg')] in ('+', '-', '*', '//', '%', '&', '|', '^', '<<', '>>'))
            if consumer.name == 'call':
                detail = self.calls.get(consumer.offset)
                if (detail and detail[0] == 'method' and detail[2] in ('insert', 'append')
                        and index == len(consumer.arguments) - 1):
                    return True
                if detail and detail[0] == 'inline' and index >= 2 and detail[2].locals.get(index - 2) == I64:
                    return True
                if detail and detail[0] == 'inline_method' and index >= 2 and detail[2].locals.get(index - 1) == I64:
                    return True
            return False
        for block in self.graph.blocks.values():
            for position, op in enumerate(block.operations):
                if (op.name == 'binary' and op.attributes.get('oparg') == SUBSCR
                        and self.values.get(op.results[0].id) in (OBJ, OWN)
                        and (self.values.get(op.results[0].id) == OBJ or self.feedback.get(op.offset) == 'BINARY_OP_SUBSCR_DICT')
                        and wants_i64(op.results[0].id)):
                    self.int_sites.add(op.offset)
                    self.values[op.results[0].id] = I64
                    consumer, index = uses[op.results[0].id][0]
                    if (index == 0 and consumer.name == 'binary'
                            and ARITH.get(consumer.attributes.get('oparg')) == '%'
                            and self._can_borrow_dividend(block, position, consumer)):
                        self.remainder_reads.add(op.results[0].id)
                elif (op.name == 'call' and op.offset in self.calls
                      and ((self.calls[op.offset][0] == 'method' and self.calls[op.offset][2] == 'pop')
                           or self.calls[op.offset][0] == 'c_method')
                      and self.values.get(op.results[0].id) == OWN and wants_i64(op.results[0].id)):
                    self.int_sites.add(op.offset)
                    self.values[op.results[0].id] = I64
                elif (op.name == 'load_attr' and op.offset in self.inst_attr_loads
                      and self.values.get(op.results[0].id) == OWN and wants_i64(op.results[0].id)):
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
                      and self.values.get(op.results[0].id) in (OBJ, OWN)
                      and (self.values.get(op.results[0].id) == OBJ or self.feedback.get(op.offset) == 'BINARY_OP_SUBSCR_DICT')
                      and stores_f64(op.results[0].id)):
                    self.float_sites.add(op.offset)
                    self.values[op.results[0].id] = F64
                elif (op.name == 'load_attr' and op.offset in self.inst_attr_loads
                      and self.values.get(op.results[0].id) == OWN and stores_f64(op.results[0].id)):
                    self.float_sites.add(op.offset)
                    self.values[op.results[0].id] = F64
        if not self.depth:
            # Propagate homogeneous list element types across copies/swaps (e.g. t = a[i]; a[i] = a[j]; a[j] = t; a[i] = b[i]).
            subscr_by_res = {}
            int_seq_slots, float_seq_slots = set(), set()
            for block in self.graph.blocks.values():
                for op in block.operations:
                    if (op.name == 'binary' and op.attributes.get('oparg') == SUBSCR
                            and op.offset not in self.unsupported
                            and self.feedback.get(op.offset) != 'BINARY_OP_SUBSCR_DICT'):
                        rk = self.values.get(op.results[0].id)
                        if rk in (OBJ, I64, F64):
                            subscr_by_res[op.results[0].id] = op
                            cslot = self.loads.get(self.alias.get(op.arguments[0].id, op.arguments[0].id))
                            if cslot is not None:
                                if rk == I64:
                                    int_seq_slots.add(cslot)
                                elif rk == F64:
                                    float_seq_slots.add(cslot)
                    elif op.name == 'store_subscr' and op.offset not in self.unsupported:
                        cslot = self.loads.get(self.alias.get(op.arguments[1].id, op.arguments[1].id))
                        if cslot is not None:
                            vk = self.kind(op.arguments[0])
                            if vk == I64:
                                int_seq_slots.add(cslot)
                            elif vk == F64:
                                float_seq_slots.add(cslot)
            ambig = int_seq_slots & float_seq_slots
            int_seq_slots -= ambig
            float_seq_slots -= ambig
            if int_seq_slots or float_seq_slots:
                for _ in range(4):
                    changed = False
                    for op in subscr_by_res.values():
                        if self.values.get(op.results[0].id) != OBJ:
                            continue
                        cslot = self.loads.get(self.alias.get(op.arguments[0].id, op.arguments[0].id))
                        if cslot in int_seq_slots:
                            self.int_sites.add(op.offset)
                            self.values[op.results[0].id] = I64
                            changed = True
                        elif cslot in float_seq_slots:
                            self.float_sites.add(op.offset)
                            self.values[op.results[0].id] = F64
                            changed = True
                    for block in self.graph.blocks.values():
                        for op in block.operations:
                            if op.name != 'store_subscr' or op.offset in self.unsupported:
                                continue
                            cslot = self.loads.get(self.alias.get(op.arguments[1].id, op.arguments[1].id))
                            vid = self.alias.get(op.arguments[0].id, op.arguments[0].id)
                            src_op = subscr_by_res.get(vid)
                            if src_op is None or self.values.get(src_op.results[0].id) != OBJ:
                                continue
                            src_slot = self.loads.get(self.alias.get(src_op.arguments[0].id, src_op.arguments[0].id))
                            if cslot in int_seq_slots and src_slot not in float_seq_slots:
                                self.int_sites.add(src_op.offset)
                                self.values[src_op.results[0].id] = I64
                                if src_slot is not None:
                                    int_seq_slots.add(src_slot)
                                changed = True
                            elif cslot in float_seq_slots and src_slot not in int_seq_slots:
                                self.float_sites.add(src_op.offset)
                                self.values[src_op.results[0].id] = F64
                                if src_slot is not None:
                                    float_seq_slots.add(src_slot)
                                changed = True
                    if not changed:
                        break
                # Promote temp locals (e.g. t = perm[i]; perm[j] = t) whose only stores are newly
                # typed I64/F64 and whose only uses are store_subscr values into matching seqs.
                slot_stores, slot_loads = {}, {}
                for block in self.graph.blocks.values():
                    for op in block.operations:
                        if op.name == 'frame.store':
                            s = op.attributes.get('oparg')
                            slot_stores.setdefault(s, []).append(self.kind(op.arguments[0]))
                        elif op.name == 'frame.store_load':
                            s = op.attributes['slots'][0]
                            slot_stores.setdefault(s, []).append(self.kind(op.arguments[0]))
                        elif op.name == 'frame.store_store':
                            s1, s2 = op.attributes['slots']
                            slot_stores.setdefault(s1, []).append(self.kind(op.arguments[1]))
                            slot_stores.setdefault(s2, []).append(self.kind(op.arguments[0]))
                        if op.name in LOAD_OPS:
                            for s, r in zip(op.attributes.get('slots', (op.attributes.get('oparg'),)), op.results):
                                slot_loads.setdefault(s, []).append(r.id)
                for s, skinds in slot_stores.items():
                    if (self.locals.get(s) != OBJ or s < self.bound_args
                            or s in self.cell_slots or s in self.obj_only or not skinds):
                        continue
                    uniq = set(skinds)
                    if uniq not in ({I64}, {F64}):
                        continue
                    target_k = next(iter(uniq))
                    target_seqs = int_seq_slots if target_k == I64 else float_seq_slots
                    lids = slot_loads.get(s, ())
                    if lids and all(
                        all(u_op is not None and u_op.name == 'store_subscr' and u_idx == 0
                            and self.loads.get(self.alias.get(u_op.arguments[1].id, u_op.arguments[1].id)) in target_seqs
                            for u_op, u_idx in uses.get(lid, ()))
                        for lid in lids
                    ):
                        self.locals[s] = target_k
                        for lid in lids:
                            self.values[lid] = target_k
        if self.depth and self.inst_attr_loads:
            # Propagate inferred float/int attribute kind to `return self.x` in inlined methods.
            f_attrs, i_attrs = set(), set()
            for block in self.graph.blocks.values():
                for op in block.operations:
                    if op.name == 'load_attr' and op.offset in self.inst_attr_loads:
                        k = self.values.get(op.results[0].id)
                        if k == F64: f_attrs.add(op.attributes['argval'])
                        elif k == I64: i_attrs.add(op.attributes['argval'])
                    elif op.name == 'store_attr':
                        k = self.kind(op.arguments[0])
                        if k == F64: f_attrs.add(op.attributes['argval'])
                        elif k == I64: i_attrs.add(op.attributes['argval'])
            for block in self.graph.blocks.values():
                for op in block.operations:
                    if op.name == 'load_attr' and op.offset in self.inst_attr_loads and self.values.get(op.results[0].id) == OWN:
                        u = uses.get(op.results[0].id, [])
                        if len(u) == 1 and u[0][0] is not None:
                            consumer, cidx = u[0]
                            aname = op.attributes['argval']
                            if consumer.name == 'return':
                                if aname in f_attrs and aname not in i_attrs:
                                    self.float_sites.add(op.offset)
                                    self.values[op.results[0].id] = F64
                                elif aname in i_attrs and aname not in f_attrs:
                                    self.int_sites.add(op.offset)
                                    self.values[op.results[0].id] = I64
                            elif consumer.name == 'store_attr' and cidx == 0:
                                dst_attr = consumer.attributes['argval']
                                if aname in f_attrs and dst_attr in f_attrs and aname not in i_attrs:
                                    self.float_sites.add(op.offset)
                                    self.values[op.results[0].id] = F64
            self.return_kinds = {self.kind(op.arguments[0]) for blk in self.graph.blocks.values()
                                 for op in blk.operations if op.name == 'return' and self.kind(op.arguments[0]) is not None}

    def _can_borrow_dividend(self, block, position, consumer):
        """Keep a single-use exact sequence read live until its remainder."""
        if self.depth or self.generator or consumer.offset in self.generic:
            return False
        # No intervening call, store, edge or owned temporary can invalidate
        # the borrowed item. Allow another checked read for the divisor.
        for op in block.operations[position:]:
            if op is consumer:
                return True
            if op.offset in self.generic or op.offset in self.unsupported:
                return False
            if op.name in LOAD_OPS or op.name in ('small_int', 'constant'):
                continue
            if (op.name != 'binary' or op.attributes.get('oparg') != SUBSCR
                    or op.arguments[0].id not in self.loads
                    or self.feedback.get(op.offset) not in (
                        'BINARY_OP_SUBSCR_LIST_INT', 'BINARY_OP_SUBSCR_TUPLE_INT')):
                return False
        return False

    def _compute_nonneg(self):
        """Sound analysis of SSA values and range iterators guaranteed to be int >= 0.

        Used to omit negative-index wraparound (index < 0 ? index + size : index) while
        always preserving the unsigned bounds check (index <_u size) for memory safety.
        """
        self.nonneg = set()
        self.nonneg_range_iters = set()
        self.always_nonneg_slots = set()
        if self.depth or self.generator:
            return
        graph = self.graph
        const_ints = {}
        nonneg = set()
        nonneg_ranges = set()      # call('range') result ids that only yield >= 0
        nonneg_iters = set()       # get_iter / block-param ids whose for_iter yields >= 0

        # Track whether any op in the graph can sync_in (and reload arbitrary locals).
        has_sync = bool(self.generic or self.unsupported)
        slot_stores = {}           # slot -> list of stored value ids (or None if unknown/unsupported)
        for block in graph.blocks.values():
            for op in block.operations:
                if op.offset in self.unsupported:
                    continue
                if op.name == 'small_int':
                    val = op.attributes['argval']
                    const_ints[op.results[0].id] = val
                    if val >= 0:
                        nonneg.add(op.results[0].id)
                elif op.name == 'constant':
                    val = op.attributes['argval']
                    if type(val) is int:
                        const_ints[op.results[0].id] = val
                        if val >= 0:
                            nonneg.add(op.results[0].id)
                elif op.name == 'unpack' and self.kind(op.arguments[0]) == VTUP:
                    nonneg.add(op.results[1].id)
                elif op.name == 'frame.store':
                    slot_stores.setdefault(op.attributes.get('oparg'), []).append(
                        self.alias.get(op.arguments[0].id, op.arguments[0].id))
                elif op.name == 'frame.store_store':
                    first, second = op.attributes['slots']
                    slot_stores.setdefault(first, []).append(
                        self.alias.get(op.arguments[1].id, op.arguments[1].id))
                    slot_stores.setdefault(second, []).append(
                        self.alias.get(op.arguments[0].id, op.arguments[0].id))
                elif op.name == 'frame.store_load':
                    stored, _ = op.attributes['slots']
                    slot_stores.setdefault(stored, []).append(
                        self.alias.get(op.arguments[0].id, op.arguments[0].id))
                elif op.name == 'frame.take':
                    slot_stores.setdefault(op.attributes.get('oparg'), []).append(None)

        def is_nn(vid):
            return self.alias.get(vid, vid) in nonneg

        def is_nn_range(vid):
            return self.alias.get(vid, vid) in nonneg_ranges

        all_params = {p.id for blk in graph.blocks.values() for p in blk.parameters}
        incoming_map = {}
        for offset, block in graph.blocks.items():
            for idx, param in enumerate(block.parameters):
                incoming_map[param.id] = [
                    self.alias.get(edge.arguments[idx].id, edge.arguments[idx].id)
                    for b in graph.blocks.values()
                    for edge in b.edges
                    if edge.target == offset and edge.kind != 'exception'
                ]

        def propagate_params(seeds):
            good = set(all_params) - seeds
            while True:
                drop = {pid for pid in good
                        if not incoming_map[pid] or any(a not in seeds and a not in good for a in incoming_map[pid])}
                if not drop:
                    break
                good -= drop
            reached = set(seeds)
            while True:
                added = {pid for pid in good if pid not in reached and any(a in reached for a in incoming_map[pid])}
                if not added:
                    break
                reached |= added
            return reached - seeds

        always_nn_slots = set()
        always_nn_range_slots = set()
        for _ in range(12):
            before = (len(nonneg), len(nonneg_ranges), len(nonneg_iters),
                      len(always_nn_slots), len(always_nn_range_slots))
            if not has_sync:
                for slot, vals in slot_stores.items():
                    if slot < self.bound_args or slot in self.cell_slots or not vals:
                        continue
                    if all(v is not None and v in nonneg for v in vals):
                        always_nn_slots.add(slot)
                    if all(v is not None and v in nonneg_ranges for v in vals):
                        always_nn_range_slots.add(slot)
            for block in graph.blocks.values():
                for op in block.operations:
                    if op.offset in self.unsupported or op.offset in self.generic:
                        continue
                    name = op.name
                    if name in LOAD_OPS:
                        for slot, res in zip(op.attributes.get('slots', (op.attributes.get('oparg'),)), op.results):
                            if slot in always_nn_slots:
                                nonneg.add(res.id)
                            if slot in always_nn_range_slots:
                                nonneg_ranges.add(res.id)
                    elif name == 'frame.store_load':
                        _, loaded = op.attributes['slots']
                        if loaded in always_nn_slots:
                            nonneg.add(op.results[0].id)
                        if loaded in always_nn_range_slots:
                            nonneg_ranges.add(op.results[0].id)
                    elif name == 'call' and op.offset in self.calls and self.calls[op.offset][0] in ('len', 'ord'):
                        nonneg.add(op.results[0].id)
                    elif name == 'call' and op.offset in self.calls and self.calls[op.offset][0] == 'abs' and self.calls[op.offset][2] == I64:
                        nonneg.add(op.results[0].id)
                    elif name == 'call' and op.offset in self.calls and self.calls[op.offset][0] == 'range':
                        rargs = op.arguments[2:]
                        if len(rargs) == 1:
                            nonneg_ranges.add(op.results[0].id)
                        elif len(rargs) == 2 and is_nn(rargs[0].id):
                            nonneg_ranges.add(op.results[0].id)
                        elif len(rargs) == 3 and is_nn(rargs[0].id):
                            step_id = self.alias.get(rargs[2].id, rargs[2].id)
                            if const_ints.get(step_id, 0) > 0:
                                nonneg_ranges.add(op.results[0].id)
                    elif name == 'get_iter' and is_nn_range(op.arguments[0].id):
                        nonneg_iters.add(op.results[0].id)
                    elif name == 'for_iter' and (self.alias.get(op.arguments[0].id, op.arguments[0].id) in nonneg_iters
                                                 or self.iter_source.get(op.arguments[0].id) == 'bytes'):
                        nonneg.add(op.results[0].id)
                    elif name == 'binary':
                        symbol = ARITH.get(op.attributes.get('oparg'))
                        if self.values.get(op.results[0].id) == I64:
                            if (symbol in ('+', '*', '//', '%', '|', '^')
                                    and is_nn(op.arguments[0].id) and is_nn(op.arguments[1].id)):
                                nonneg.add(op.results[0].id)
                            elif symbol == '&' and (is_nn(op.arguments[0].id) or is_nn(op.arguments[1].id)):
                                nonneg.add(op.results[0].id)
                            elif symbol in ('>>', '<<') and is_nn(op.arguments[0].id):
                                nonneg.add(op.results[0].id)
            nonneg |= propagate_params(nonneg)
            nonneg_iters |= propagate_params(nonneg_iters)
            if (len(nonneg), len(nonneg_ranges), len(nonneg_iters),
                    len(always_nn_slots), len(always_nn_range_slots)) == before:
                break
        self.nonneg = nonneg
        self.nonneg_range_iters = nonneg_iters
        self.always_nonneg_slots = always_nn_slots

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

    def _wants_bytes_iter(self, for_op):
        """True if an unspecialized FOR_ITER yields elements consumed purely as I64 (e.g. bytes/bytearray)."""
        # Reject iterators created by calls (e.g. itertools.count(), zip(), map(), generators)
        # unless the call is explicitly bytes() or bytearray().
        it_val = for_op.arguments[0]
        it_ids = {self.alias.get(it_val.id, it_val.id)}
        for blk in self.graph.blocks.values():
            for idx, param in enumerate(blk.parameters):
                if param.id in it_ids:
                    for b2 in self.graph.blocks.values():
                        for edge in b2.edges:
                            if edge.target in self.graph.blocks and self.graph.blocks[edge.target] is blk:
                                it_ids.add(self.alias.get(edge.arguments[idx].id, edge.arguments[idx].id))
        iter_arg_ids = set()
        for blk in self.graph.blocks.values():
            for o in blk.operations:
                if o.name == 'get_iter' and o.results[0].id in it_ids:
                    iter_arg_ids.add(self.alias.get(o.arguments[0].id, o.arguments[0].id))
        if iter_arg_ids:
            for blk in self.graph.blocks.values():
                for o in blk.operations:
                    if any(res.id in iter_arg_ids for res in o.results):
                        if o.name == 'call':
                            callee = self.global_res.get(o.arguments[0].id) if o.arguments else None
                            if callee not in (bytes, bytearray):
                                return False
                        elif o.name not in LOAD_OPS and o.name not in ('constant', 'frame.store_load'):
                            return False
        rid = for_op.results[0].id
        tracked = {rid}
        for blk in self.graph.blocks.values():
            if for_op in blk.operations:
                for e in blk.edges:
                    if e.kind == 'next' and e.target in self.graph.blocks:
                        for p, a in zip(self.graph.blocks[e.target].parameters, e.arguments):
                            if self.alias.get(a.id, a.id) == rid:
                                tracked.add(p.id)
                break
        stored_slots = set()
        for blk in self.graph.blocks.values():
            for o in blk.operations:
                for a in o.arguments:
                    if self.alias.get(a.id, a.id) in tracked:
                        if o.name == 'frame.store':
                            stored_slots.add(o.attributes.get('oparg'))
                        else:
                            return False
        if not stored_slots or (stored_slots & self.obj_only):
            return False
        for slot in stored_slots:
            if self.demand.get(slot) == {I64}:
                return True
        for blk in self.graph.blocks.values():
            for o in blk.operations:
                if o.name == 'binary' and ARITH.get(o.attributes.get('oparg')) in (BITWISE_SYMBOLS | {'+', '-', '*', '//', '%'}):
                    a0, a1 = o.arguments
                    s0, s1 = self.loads.get(a0.id), self.loads.get(a1.id)
                    if s0 in stored_slots and (self.kind(a1) == I64 or self.locals.get(s1) == I64):
                        return True
                    if s1 in stored_slots and (self.kind(a0) == I64 or self.locals.get(s0) == I64):
                        return True
        return False

    def _wants_str_iter(self, for_op):
        """True if an unspecialized FOR_ITER yields 1-char strings consumed only by ord() or ASCII compares."""
        rid = for_op.results[0].id
        tracked = {rid}
        for blk in self.graph.blocks.values():
            if for_op in blk.operations:
                for e in blk.edges:
                    if e.kind == 'next' and e.target in self.graph.blocks:
                        for p, a in zip(self.graph.blocks[e.target].parameters, e.arguments):
                            if self.alias.get(a.id, a.id) == rid:
                                tracked.add(p.id)
                break
        stored_slots = set()
        for blk in self.graph.blocks.values():
            for o in blk.operations:
                for a in o.arguments:
                    if self.alias.get(a.id, a.id) in tracked:
                        if o.name == 'frame.store':
                            stored_slots.add(o.attributes.get('oparg'))
                        else:
                            return False
        if not stored_slots or (stored_slots & self.obj_only):
            return False
        # Require at least one ord(c) or ASCII-char comparison use, and no incompatible uses.
        saw_char_use = False
        for blk in self.graph.blocks.values():
            for o in blk.operations:
                if o.name == 'call' and len(o.arguments) == 3 and self.global_res.get(o.arguments[0].id) is ord:
                    if self.loads.get(o.arguments[2].id) in stored_slots:
                        saw_char_use = True
                        continue
                if o.name == 'compare':
                    a0, a1 = o.arguments
                    s0, s1 = self.loads.get(a0.id), self.loads.get(a1.id)
                    if s0 in stored_slots and (s1 in stored_slots or self.alias.get(a1.id, a1.id) in self.const_ascii_chars):
                        saw_char_use = True
                        continue
                    if s1 in stored_slots and (s0 in stored_slots or self.alias.get(a0.id, a0.id) in self.const_ascii_chars):
                        saw_char_use = True
                        continue
                for a in o.arguments:
                    if self.loads.get(a.id) in stored_slots and o.name not in ('copy', 'swap'):
                        return False
        return saw_char_use

    def _method_load_inlineable(self, load_op, func_obj):
        """True if LOAD_ATTR_METHOD_* feeds a matching CALL in the same block and func_obj is safe to inline."""
        if func_obj in self._call_chain:
            return False
        m_id, self_id = load_op.results[0].id, load_op.results[1].id
        call_op = None
        for blk in self.graph.blocks.values():
            if load_op in blk.operations:
                pos = blk.operations.index(load_op)
                for later in blk.operations[pos + 1:]:
                    if later.name == 'call' and len(later.arguments) >= 2 and later.arguments[0].id == m_id:
                        if later.arguments[1].id != self_id:
                            return False
                        call_op = later
                        break
                break
        if call_op is None:
            return False
        # Ensure m_id has no other uses.
        use_count = sum(1 for blk in self.graph.blocks.values() for o in blk.operations
                        for a in o.arguments if self.alias.get(a.id, a.id) == m_id)
        if use_count != 1:
            return False
        code = func_obj.__code__
        nargs = 1 + len(call_op.arguments[2:])
        if code.co_argcount != nargs:
            return False
        try:
            sub = self._callee(func_obj)
        except UnsupportedBytecode:
            return False
        if len(sub.return_kinds) != 1:
            return False
        # Allow 0 store_attrs (pure read-only method) or 1..8 store_attrs in a single exit block
        # followed only by safe return/re-read/store_attr ops on self (pre-validated atomically).
        sattrs = [(blk, idx, o) for blk in sub.graph.blocks.values()
                  for idx, o in enumerate(blk.operations) if o.name == 'store_attr']
        if self.depth > 0 and sattrs:
            return False
        if len(sattrs) > 8:
            return False
        if len(sattrs) == 1:
            sblk, sidx, sop = sattrs[0]
            if any(e.kind != 'exception' for e in sblk.edges):
                return False
            attr_name = sop.attributes['argval']
            for tail_op in sblk.operations[sidx + 1:]:
                if tail_op.name in ('nop', 'constant', 'small_int', 'return') or tail_op.name in LOAD_OPS:
                    continue
                if tail_op.name == 'load_attr' and tail_op.attributes['argval'] == attr_name:
                    continue
                return False
        elif len(sattrs) > 1:
            sblk, sidx, _ = sattrs[0]
            if any(blk is not sblk for blk, _, _ in sattrs):
                return False
            if any(e.kind != 'exception' for e in sblk.edges):
                return False
            written_kinds = {}
            for tail_op in sblk.operations[sidx:]:
                if tail_op.name in ('nop', 'constant', 'small_int', 'return') or tail_op.name in LOAD_OPS:
                    continue
                if (tail_op.name == 'binary' and ARITH.get(tail_op.attributes.get('oparg')) in ('+', '-', '*')
                        and sub.kind(tail_op.arguments[0]) == F64 and sub.kind(tail_op.arguments[1]) == F64):
                    continue
                if tail_op.name == 'store_attr':
                    owner_slot = sub.loads.get(sub.alias.get(tail_op.arguments[1].id, tail_op.arguments[1].id))
                    vkind = sub.kind(tail_op.arguments[0])
                    if owner_slot != 0 or vkind not in (F64, I64, OWN):
                        return False
                    written_kinds[tail_op.attributes['argval']] = vkind
                    continue
                if tail_op.name == 'load_attr' and tail_op.offset in sub.inst_attr_loads:
                    owner_slot = sub.loads.get(sub.alias.get(tail_op.arguments[0].id, tail_op.arguments[0].id))
                    aname = tail_op.attributes['argval']
                    lk = sub.values.get(tail_op.results[0].id)
                    if owner_slot != 0 or lk not in (F64, I64, OWN):
                        return False
                    if aname in written_kinds and not (written_kinds[aname] == F64 and lk == F64):
                        return False
                    continue
                return False
        return True

    def _call(self, op):
        arg, r = op.attributes.get('oparg'), op.results
        callee_id = op.arguments[0].id
        callee = self.globals.get(self.alias.get(callee_id, callee_id))
        if callee is None and self._feedback is not None and self.kind(op.arguments[1]) == NULLK:
            callee = self._feedback.get(('call', id(self.code), op.offset))
        args = op.arguments[2:]
        if op.attributes.get('argument_count', arg) != len(args):
            raise UnsupportedBytecode('typed tier: call shape')
        py_method = self.py_method_loads.get(self.alias.get(callee_id, callee_id))
        if py_method is not None:
            load_pc, load_fb, func_obj = py_method
            existing = self.calls.get(op.offset)
            sub = existing[2] if existing else self._callee(func_obj)
            if len(sub.return_kinds) != 1:
                raise UnsupportedBytecode('typed tier: method return kind')
            self.calls[op.offset] = ('inline_method', r[0].id, sub, func_obj, load_pc, load_fb)
            rk = next(iter(sub.return_kinds))
            self.values[r[0].id] = rk
            if rk == VNTUP:
                self.vntup_shapes[r[0].id] = sub.vntup_return_shape
            elif rk == VOBJ:
                self.vobj_shapes[r[0].id] = sub.vobj_return_shape
            self.vobj_classes.update(sub.vobj_classes)
            return
        c_method = self.c_method_loads.get(self.alias.get(callee_id, callee_id))
        if c_method is not None:
            load_pc, descr_obj, d_type, ml_flags = c_method
            mname = descr_obj.__name__
            recv_kind = self.kind(op.arguments[1])
            if (d_type in (str, bytes) and not self.generator and not self.depth
                    and recv_kind in (OBJ, VSTR)):
                is_bytes = (d_type is bytes)
                if mname in _vstr.VSTR_PRODUCERS and len(args) == 0:
                    self.calls[op.offset] = ('vstr_op', r[0].id, mname, descr_obj, is_bytes)
                    self.values[r[0].id] = VSTR
                    return
                if mname in _vstr.VSTR_PREDICATES and len(args) == 1 and self.kind(args[0]) in (OBJ, VSTR):
                    self.calls[op.offset] = ('vstr_pred', r[0].id, mname, descr_obj, is_bytes)
                    self.values[r[0].id] = BOOL
                    return
                if mname in _vstr.VSTR_SCANS and len(args) == 1 and self.kind(args[0]) in (OBJ, VSTR):
                    self.calls[op.offset] = ('vstr_scan', r[0].id, mname, descr_obj, is_bytes)
                    self.values[r[0].id] = I64
                    return
            if recv_kind == VSTR:
                raise UnsupportedBytecode('typed tier: non-vstr method on vstr')
            if (ml_flags == _attr_ic.METH_NOARGS and len(args) != 0) or (
                    ml_flags == _attr_ic.METH_O and len(args) != 1):
                raise UnsupportedBytecode('typed tier: c_method arity')
            self.calls[op.offset] = ('c_method', r[0].id, descr_obj, d_type, ml_flags)
            self.values[r[0].id] = OWN
            return
        if self.alias.get(callee_id, callee_id) in self.float_is_int_loads:
            if len(args) != 0:
                raise UnsupportedBytecode('typed tier: float.is_integer arity')
            self.calls[op.offset] = ('float_is_integer', r[0].id)
            self.values[r[0].id] = BOOL
            return
        method = self.method_of.get(self.alias.get(callee_id, callee_id))
        if method is not None:
            if self.depth or len(args) != LIST_METHODS[method]:
                raise UnsupportedBytecode('typed tier: list.%s arity' % method)
            self.calls[op.offset] = ('method', r[0].id, method)
            self.values[r[0].id] = OWN
        elif callee is list and len(args) == 1 and not self.depth:
            self.calls[op.offset] = ('list', r[0].id)
            self.values[r[0].id] = OWN
        elif callee is range and 1 <= len(args) <= 3 and not self.depth:
            self.calls[op.offset] = ('range', r[0].id)
            self.values[r[0].id] = OWN
        elif callee is enumerate and len(args) == 1 and not self.depth:
            self.calls[op.offset] = ('enumerate', r[0].id)
            self.values[r[0].id] = OWN
        elif callee is len and len(args) == 1 and self.kind(args[0]) in (OBJ, OWN, VSTR):
            self.calls[op.offset] = ('len', r[0].id)
            self.values[r[0].id] = I64
        elif callee is ord and len(args) == 1 and self.kind(args[0]) in (OBJ, OWN, VCHAR):
            self.calls[op.offset] = ('ord', r[0].id)
            self.values[r[0].id] = I64
        elif callee is _math.sqrt and len(args) == 1 and self.kind(args[0]) in (F64, I64, OBJ):
            self.calls[op.offset] = ('sqrt', r[0].id)
            self.values[r[0].id] = F64
        elif callee is _math.isqrt and len(args) == 1 and self.kind(args[0]) in (I64, OBJ):
            self.calls[op.offset] = ('isqrt', r[0].id)
            self.values[r[0].id] = I64
        elif callee is _math.fabs and len(args) == 1 and self.kind(args[0]) in (F64, I64, OBJ):
            self.calls[op.offset] = ('math1', r[0].id, _math.fabs, 'fabs')
            self.values[r[0].id] = F64
        elif callee in (_math.floor, _math.ceil, _math.trunc) and len(args) == 1 and self.kind(args[0]) in (F64, I64, OBJ):
            self.calls[op.offset] = ('math_i64', r[0].id, callee)
            self.values[r[0].id] = I64
        elif callee in (_math.sin, _math.cos, _math.exp, _math.log) and len(args) == 1 and self.kind(args[0]) in (F64, I64, OBJ):
            self.calls[op.offset] = ('math1', r[0].id, callee, callee.__name__)
            self.values[r[0].id] = F64
        elif callee is _math.atan2 and len(args) == 2 and all(self.kind(a) in (F64, I64, OBJ) for a in args):
            self.calls[op.offset] = ('math2', r[0].id, _math.atan2, 'atan2')
            self.values[r[0].id] = F64
        elif callee is float and len(args) == 1 and self.kind(args[0]) in (F64, I64):
            self.calls[op.offset] = ('float', r[0].id)
            self.values[r[0].id] = F64
        elif (callee is complex and 0 <= len(args) <= 2 and not self.generator and not self.depth
              and all(self.kind(a) in (F64, I64) for a in args)):
            self.calls[op.offset] = ('complex', r[0].id)
            self.values[r[0].id] = VCOMPLEX
        elif callee is int and len(args) == 1 and self.kind(args[0]) in (F64, I64):
            self.calls[op.offset] = ('int', r[0].id)
            self.values[r[0].id] = I64
        elif callee is abs and len(args) == 1 and self.kind(args[0]) in (F64, I64):
            kind = self.kind(args[0])
            self.calls[op.offset] = ('abs', r[0].id, kind)
            self.values[r[0].id] = kind
        elif callee in (min, max) and len(args) >= 2 and all(self.kind(a) == F64 for a in args):
            self.calls[op.offset] = ('minmax', r[0].id, callee, F64)
            self.values[r[0].id] = F64
        elif callee in (min, max) and len(args) >= 2 and all(self.kind(a) == I64 for a in args):
            self.calls[op.offset] = ('minmax', r[0].id, callee, I64)
            self.values[r[0].id] = I64
        elif callee is type and len(args) == 1 and self.kind(args[0]) in (F64, I64, BOOL, VCHAR, OBJ, OWN):
            self.calls[op.offset] = ('type1', r[0].id)
            self.values[r[0].id] = OWN
        elif (callee is isinstance and len(args) == 2
              and self.kind(args[0]) in (F64, I64, BOOL, VCHAR, OBJ, OWN)
              and self.kind(args[1]) in (OBJ, OWN)):
            self.calls[op.offset] = ('isinstance', r[0].id)
            self.values[r[0].id] = BOOL
        elif (callee in _SAFE_BUILTINS
              and _SAFE_BUILTINS[callee][0] <= len(args) <= _SAFE_BUILTINS[callee][1]
              and all(self.kind(a) in (F64, I64, BOOL, VCHAR, OBJ, OWN) for a in args)):
            self.calls[op.offset] = ('safe_builtin', r[0].id, callee, _SAFE_BUILTINS[callee][2])
            self.values[r[0].id] = BOOL if callee is bool else OWN
        elif (isinstance(callee, type) and not self.generator and 1 <= len(args) <= 4
              and all(self.kind(a) in (I64, F64, BOOL, VCHAR, OBJ) for a in args)):
            vobj_fields = _inspect_vobj_class(callee, len(args))
            ekinds = tuple(self.kind(a) for a in args)
            if vobj_fields is not None and self._vobj_uses_ok(r[0].id, vobj_fields, ekinds):
                self.calls[op.offset] = ('vobj_new', r[0].id, callee, vobj_fields, ekinds)
                self.values[r[0].id] = VOBJ
                self.vobj_shapes[r[0].id] = (callee, vobj_fields, ekinds)
                self.vobj_classes[callee] = callee.__init__
            else:
                raise UnsupportedBytecode('typed tier: call to %r' % (callee,))
        elif not self.depth and any(self.kind(a) == OWN for a in args):
            raise UnsupportedBytecode('typed tier: owned argument to a typed call')
        elif (callee is self.function and self.depth == 0 and not self.generator
              and self.code.co_argcount == len(args)
              and not (self.code.co_flags & (inspect.CO_VARARGS | inspect.CO_VARKEYWORDS))
              and not self.code.co_kwonlyargcount and not self.code.co_cellvars and not self.code.co_freevars
              and not self.graph.exceptions):
            # Record global name used for the self-call so entry can verify binding once.
            gname = next((o.attributes['argval'] for blk in self.graph.blocks.values() for o in blk.operations
                          if o.name == 'global.load' and o.results and o.results[0].id == self.alias.get(callee_id, callee_id)), None)
            if gname is None:
                raise UnsupportedBytecode('typed tier: non-global self recursion')
            self.self_rec_globals.add(gname)
            self.calls[op.offset] = ('self_rec', r[0].id, callee)
            if len(self.return_kinds) == 1:
                rk = next(iter(self.return_kinds))
                if rk in (I64, F64):
                    self.values[r[0].id] = rk
                else:
                    raise UnsupportedBytecode('typed tier: non-numeric self recursion return')
            elif len(self.return_kinds) > 1:
                raise UnsupportedBytecode('typed tier: mixed self recursion return')
        elif (type(callee) is types.FunctionType and self.depth < 3 and not self.generator
              and callee not in self._call_chain):
            code = callee.__code__
            if code.co_argcount != len(args):
                raise UnsupportedBytecode('typed tier: callee arity')
            existing = self.calls.get(op.offset)
            sub = existing[2] if existing else self._callee(callee)
            if len(sub.return_kinds) != 1:
                raise UnsupportedBytecode('typed tier: callee return kind')
            self.calls[op.offset] = ('inline', r[0].id, sub, callee)
            rk = next(iter(sub.return_kinds))
            self.values[r[0].id] = rk
            if rk == VNTUP:
                self.vntup_shapes[r[0].id] = sub.vntup_return_shape
            elif rk == VOBJ:
                self.vobj_shapes[r[0].id] = sub.vobj_return_shape
            self.vobj_classes.update(sub.vobj_classes)
        else:
            raise UnsupportedBytecode('typed tier: call to %r' % (callee,))

    def _vntup_uses_ok(self, rid, arity, elem_kinds):
        """True iff every use of a build_tuple result can stay unboxed as VNTUP."""
        for blk in self.graph.blocks.values():
            for edge in blk.edges:
                if any(self.alias.get(a.id, a.id) == rid for a in edge.arguments):
                    return False
        used = False
        for blk in self.graph.blocks.values():
            for op in blk.operations:
                if not any(self.alias.get(a.id, a.id) == rid for a in op.arguments):
                    continue
                used = True
                if op.name == 'return':
                    if not self.depth:
                        return False
                elif op.name == 'unpack':
                    if op.attributes.get('oparg') != arity:
                        return False
                elif op.name == 'binary' and op.attributes.get('oparg') == SUBSCR:
                    if self.alias.get(op.arguments[0].id, op.arguments[0].id) != rid:
                        return False
                    cidx = self._const_ints.get(self.alias.get(op.arguments[1].id, op.arguments[1].id))
                    if cidx is None or not (-arity <= cidx < arity):
                        return False
                elif op.name == 'frame.store' and not self.generator and not self.depth:
                    slot = op.attributes.get('oparg')
                    if slot < self.bound_args or not all(k in (I64, F64, BOOL, VCHAR) for k in elem_kinds):
                        return False
                    if not self._vntup_slot_uses_ok(slot, arity):
                        return False
                else:
                    return False
        return used

    def _vntup_slot_uses_ok(self, slot, arity):
        """True iff every load of local `slot` is only unpacked, const-indexed, or returned."""
        load_ids = set()
        for blk in self.graph.blocks.values():
            for op in blk.operations:
                if op.name == 'frame.take' and op.attributes.get('oparg') == slot:
                    return False
                if op.name in LOAD_OPS:
                    for s, res in zip(op.attributes.get('slots', (op.attributes.get('oparg'),)), op.results):
                        if s == slot:
                            load_ids.add(res.id)
                elif op.name == 'frame.store_load' and op.attributes['slots'][1] == slot:
                    return False
        for blk in self.graph.blocks.values():
            for edge in blk.edges:
                if any(self.alias.get(a.id, a.id) in load_ids for a in edge.arguments):
                    return False
            for op in blk.operations:
                if not any(self.alias.get(a.id, a.id) in load_ids for a in op.arguments):
                    continue
                if op.name == 'return':
                    continue
                if op.name == 'unpack' and op.attributes.get('oparg') == arity:
                    continue
                if op.name == 'binary' and op.attributes.get('oparg') == SUBSCR:
                    if self.alias.get(op.arguments[0].id, op.arguments[0].id) in load_ids:
                        cidx = self._const_ints.get(self.alias.get(op.arguments[1].id, op.arguments[1].id))
                        if cidx is not None and -arity <= cidx < arity:
                            continue
                return False
        return True

    def _vobj_uses_ok(self, rid, fields, elem_kinds):
        """True iff every use of a slotted-class construction can stay unboxed as VOBJ."""
        for blk in self.graph.blocks.values():
            for edge in blk.edges:
                if any(self.alias.get(a.id, a.id) == rid for a in edge.arguments):
                    return False
        used = False
        for blk in self.graph.blocks.values():
            for op in blk.operations:
                if not any(self.alias.get(a.id, a.id) == rid for a in op.arguments):
                    continue
                used = True
                if op.name == 'return':
                    continue
                elif op.name == 'load_attr':
                    if (op.attributes.get('oparg', 0) & 1) or len(op.results) != 1:
                        return False
                    if op.attributes.get('argval') not in fields:
                        return False
                elif op.name == 'frame.store' and not self.generator and not self.depth:
                    slot = op.attributes.get('oparg')
                    if slot < self.bound_args or not all(k in (I64, F64, BOOL, VCHAR) for k in elem_kinds):
                        return False
                    if not self._vobj_slot_uses_ok(slot, fields):
                        return False
                else:
                    return False
        return used

    def _vobj_slot_uses_ok(self, slot, fields, _visited=None):
        """True iff every load of local `slot` only reads slotted fields, copies to a vobj local, or returns."""
        visited = set() if _visited is None else set(_visited)
        visited.add(slot)
        load_ids = set()
        for blk in self.graph.blocks.values():
            for op in blk.operations:
                if op.name == 'frame.take' and op.attributes.get('oparg') == slot:
                    return False
                if op.name in LOAD_OPS:
                    for s, res in zip(op.attributes.get('slots', (op.attributes.get('oparg'),)), op.results):
                        if s == slot:
                            load_ids.add(res.id)
                elif op.name == 'frame.store_load' and op.attributes['slots'][1] == slot:
                    return False
        for blk in self.graph.blocks.values():
            for edge in blk.edges:
                if any(self.alias.get(a.id, a.id) in load_ids for a in edge.arguments):
                    return False
            for op in blk.operations:
                if not any(self.alias.get(a.id, a.id) in load_ids for a in op.arguments):
                    continue
                if op.name == 'return':
                    continue
                if op.name == 'frame.store':
                    dst = op.attributes.get('oparg')
                    if dst >= self.bound_args and (dst in visited or self._vobj_slot_uses_ok(dst, fields, visited)):
                        continue
                if op.name == 'load_attr':
                    if (not (op.attributes.get('oparg', 0) & 1) and len(op.results) == 1
                            and op.attributes.get('argval') in fields):
                        continue
                return False
        return True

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

    def _detect_bigint_recurrence(self, loads):
        """Identify unbounded self-feeding integer list recurrences (e.g., Euler partitions,
        Fibonacci/Catalan DP: `p = [1]; ... s += sign * p[m - g]; p.append(s)`) where values
        grow exponentially beyond 64-bit int64, so `s` stays OWN (sync-free exact PyLong)
        while loop indices/counters stay unboxed I64."""
        if self.depth or self.generator:
            return
        # A specialized integer opcode does not bound the operands. Follow
        # the inputs of wide stores, then reuse the existing PyLong lowering
        # for downstream arithmetic. Never propagate through indexing.
        wide = [slot for slot in self.feedback if slot < 0 and self.feedback[slot] == 'WIDE_INT']
        if wide:
            from .._stencil_analysis import _source_closure

            _, sources = self._value_sources(arithmetic=True)
            # A wide result involving a range index need not widen the
            # index's other uses. Range iteration already checks its integer
            # representation. Follow single-source transfers, never arithmetic
            # or ambiguous joins. Direct observations take precedence.
            indices = {op.results[0].id for block in self.graph.blocks.values()
                       for op in block.operations if op.name == 'for_iter'
                       and self.feedback.get(op.offset) == 'FOR_ITER_RANGE'}
            if indices:
                while True:
                    before = len(indices)
                    indices.update(key for key, values in sources.items()
                                   if len(values) == 1 and values[0] in indices and key not in wide)
                    if len(indices) == before:
                        break
            self.wide_sources = _source_closure(wide, sources) - indices
            for value in self.wide_sources:
                if value < 0:
                    self.bigint_slots.add(~value)
                else:
                    self.bigint_vals.add(value)
            self.wide_sources.update(vid for vid, slot in loads.items() if slot in self.bigint_slots)
        # Find local slots holding lists constructed via build_list.
        list_slots = set()
        val_prod = {}
        for blk in self.graph.blocks.values():
            for op in blk.operations:
                for res in op.results:
                    val_prod[res.id] = op
                if op.name == 'frame.store' and op.arguments:
                    p = val_prod.get(op.arguments[0].id)
                    if p is not None and p.name == 'build_list':
                        list_slots.add(op.attributes.get('oparg'))
        if list_slots:
            # Find local slots appended back into a list_slot (via `p.append(s)`), not bounded by % or &.
            appended_to = {}  # scalar_slot -> set of list_slots
            for blk in self.graph.blocks.values():
                for op in blk.operations:
                    if op.name == 'call' and len(op.arguments) == 3:
                        a0, a1, a2 = op.arguments
                        if a0.id in self.list_method_loads and self.list_method_loads[a0.id] == 'append':
                            recv_op = val_prod.get(a1.id)
                            recv_slot = loads.get(a1.id)
                            if recv_slot is None and recv_op is not None and recv_op.name == 'load_attr':
                                recv_slot = loads.get(recv_op.arguments[0].id)
                            arg_slot = loads.get(a2.id)
                            if recv_slot in list_slots and arg_slot is not None and arg_slot != recv_slot:
                                appended_to.setdefault(arg_slot, set()).add(recv_slot)
            # Check whether an appended scalar slot accumulates via + / - / * from elements of that same list
            # without being reduced by modulo (%) or bitwise (&).
            for s_slot, target_lists in appended_to.items():
                reads_from_list = False
                bounded_by_mod = False
                tainted = set()
                for blk in self.graph.blocks.values():
                    for op in blk.operations:
                        if op.name == 'binary' and op.attributes.get('oparg') == SUBSCR:
                            if loads.get(op.arguments[0].id) in target_lists:
                                tainted.add(op.results[0].id)
                changed = True
                while changed:
                    changed = False
                    for blk in self.graph.blocks.values():
                        for op in blk.operations:
                            if op.name == 'binary':
                                sym = ARITH.get(op.attributes.get('oparg'))
                                a0, a1 = op.arguments[0].id, op.arguments[1].id
                                if sym in ('+', '-', '*') and (
                                        a0 in tainted or a1 in tainted
                                        or loads.get(a0) == s_slot or loads.get(a1) == s_slot):
                                    if op.results[0].id not in tainted:
                                        tainted.add(op.results[0].id)
                                        changed = True
                            elif op.name == 'frame.store' and op.attributes.get('oparg') == s_slot:
                                src_id = op.arguments[0].id
                                src_op = val_prod.get(src_id)
                                if src_op is not None and src_op.name == 'binary':
                                    sym = ARITH.get(src_op.attributes.get('oparg'))
                                    if sym in ('%', '&'):
                                        bounded_by_mod = True
                                if src_id in tainted:
                                    reads_from_list = True
                if reads_from_list and not bounded_by_mod:
                    self.bigint_slots.add(s_slot)
                    self.bigint_lists |= target_lists

        # Scalar exponential bigint recurrences (e.g. Fibonacci `a, b = b, a + b`,
        # Tribonacci, repeated doubling/squaring `x = x + x`, `x = x * x`) where values
        # grow exponentially beyond int64 without modulo/shift reduction or float ops.
        float_slots = {s for s, wants in self.demand.items() if F64 in wants}
        mod_slots = set()
        copy_graph = {}   # src_slot -> set(dst_slot)
        comb_stores = []  # (dst_slot, set(src_slots)) for +/* combining >=2 slot occurrences
        def _expr_add_mul_slots(vid, seen=None):
            if seen is None:
                seen = set()
            if vid in seen:
                return []
            seen.add(vid)
            if vid in loads:
                return [loads[vid]]
            p = val_prod.get(vid)
            if p is None:
                return []
            if p.name == 'binary':
                sym = ARITH.get(p.attributes.get('oparg'))
                fb = self.feedback.get(p.offset, '')
                if fb.endswith('_FLOAT') or sym in ('/', '**'):
                    return None
                if sym in ('+', '*'):
                    l = _expr_add_mul_slots(p.arguments[0].id, seen)
                    r = _expr_add_mul_slots(p.arguments[1].id, seen)
                    if l is None or r is None:
                        return None
                    return l + r
            return []
        def _record_store(dst, src_id):
            p = val_prod.get(src_id)
            if p is not None and p.name == 'constant' and type(p.attributes['argval']) is float:
                float_slots.add(dst)
                return
            if p is not None and p.name == 'binary':
                sym = ARITH.get(p.attributes.get('oparg'))
                fb = self.feedback.get(p.offset, '')
                if fb.endswith('_FLOAT') or sym == '/':
                    float_slots.add(dst)
                    return
                if sym in ('%', '&', '//', '>>'):
                    mod_slots.add(dst)
                    return
            if src_id in loads:
                copy_graph.setdefault(loads[src_id], set()).add(dst)
            else:
                used = _expr_add_mul_slots(src_id)
                if used is None:
                    float_slots.add(dst)
                elif len(used) >= 2:
                    comb_stores.append((dst, used))
                    for s in used:
                        copy_graph.setdefault(s, set()).add(dst)
        for blk in self.graph.blocks.values():
            for op in blk.operations:
                if op.name == 'frame.store':
                    _record_store(op.attributes.get('oparg'), op.arguments[0].id)
                elif op.name == 'frame.store_load':
                    _record_store(op.attributes['slots'][0], op.arguments[0].id)
                elif op.name == 'frame.store_store':
                    s1, s2 = op.attributes['slots']
                    _record_store(s1, op.arguments[1].id)
                    _record_store(s2, op.arguments[0].id)
        if comb_stores:
            def _reachable(start):
                vis, stk = {start}, [start]
                while stk:
                    cur = stk.pop()
                    for nxt in copy_graph.get(cur, ()):
                        if nxt not in vis:
                            vis.add(nxt)
                            stk.append(nxt)
                return vis
            for dst, used in comb_stores:
                if dst in float_slots or dst in mod_slots or dst in self.obj_only:
                    continue
                if any(s in float_slots or s in mod_slots or s in self.obj_only for s in used):
                    continue
                reach = _reachable(dst)
                if all(s in reach for s in used):
                    self.bigint_slots.add(dst)
                    for s in used:
                        self.bigint_slots.add(s)

    def _binary(self, op):
        arg, r = op.attributes.get('oparg'), op.results
        left, right = (self.kind(a) for a in op.arguments)
        fb = self.feedback.get(op.offset, '')
        v = self.values
        if arg == SUBSCR and left == VSTR:
            sl_id = self.alias.get(op.arguments[1].id, op.arguments[1].id)
            const_sl = next((o.attributes['argval'] for blk in self.graph.blocks.values()
                             for o in blk.operations
                             if o.name == 'constant' and o.results and o.results[0].id == sl_id
                             and type(o.attributes['argval']) is slice
                             and o.attributes['argval'].step is None
                             and (o.attributes['argval'].start is None or type(o.attributes['argval'].start) is int)
                             and (o.attributes['argval'].stop is None or type(o.attributes['argval'].stop) is int)), None)
            if const_sl is not None:
                self.vstr_const_slices[op.offset] = (const_sl.start, const_sl.stop)
                v[r[0].id] = VSTR
                return
        if arg == SUBSCR and left == VNTUP:
            shape = self.vntup_shapes.get(self.alias.get(op.arguments[0].id, op.arguments[0].id))
            cidx = self._const_ints.get(self.alias.get(op.arguments[1].id, op.arguments[1].id))
            if shape is None or cidx is None or not (-len(shape) <= cidx < len(shape)):
                raise UnsupportedBytecode('typed tier: vntup subscript')
            norm = cidx + len(shape) if cidx < 0 else cidx
            self.vntup_subscr_idx[op.offset] = norm
            v[r[0].id] = shape[norm]
            return
        if arg == SUBSCR and self._copy_into_local(op):
            v[r[0].id] = VCOPY
            return
        if arg == SUBSCR and not self.depth and left in (OBJ, OWN):
            sl_id = self.alias.get(op.arguments[1].id, op.arguments[1].id)
            const_sl = next((o.attributes['argval'] for blk in self.graph.blocks.values()
                             for o in blk.operations
                             if o.name == 'constant' and o.results and o.results[0].id == sl_id
                             and type(o.attributes['argval']) is slice
                             and o.attributes['argval'].step is None
                             and (o.attributes['argval'].start is None or type(o.attributes['argval'].start) is int)
                             and (o.attributes['argval'].stop is None or type(o.attributes['argval'].stop) is int)), None)
            if const_sl is not None:
                self.seq_const_slices[op.offset] = (const_sl.start, const_sl.stop)
                v[r[0].id] = OWN
                return
        if arg == SUBSCR and not self.depth and right not in (VSLICE,) and fb not in (
                'BINARY_OP_SUBSCR_LIST_INT', 'BINARY_OP_SUBSCR_TUPLE_INT', 'BINARY_OP_SUBSCR_LIST_SLICE',
                'BINARY_OP_SUBSCR_DICT', 'BINARY_OP_SUBSCR_STR_INT'):
            if not (fb == 'BINARY_OP' and right == I64):
                raise UnsupportedBytecode('typed tier: subscript of an unknown container')
        if arg == SUBSCR:
            if fb == 'BINARY_OP_SUBSCR_DICT':
                v[r[0].id] = OWN
                return
            if fb == 'BINARY_OP_SUBSCR_STR_INT':
                v[r[0].id] = VCHAR
                return
            sliced = right in (OWN, VSLICE) or fb == 'BINARY_OP_SUBSCR_LIST_SLICE'
            if not sliced and self.loads.get(op.arguments[0].id) in self.bigint_lists:
                self.bigint_vals.add(r[0].id)
            v[r[0].id] = VSUB if sliced and right == VSLICE and self._fusable(op) else OWN if sliced else OBJ
            return
        symbol = ARITH.get(arg)
        if symbol is None:
            raise UnsupportedBytecode('typed tier: binary op %d' % arg)
        # A speculative wide intermediate (for example an integer power)
        # can feed a bounded reduction. Keep that reduction unboxed unless
        # actual width feedback reaches this operation.
        if (symbol in _LONG_SLOTS and (self.bigint_slots or self.bigint_vals)
                and (symbol not in _DIVISION_SLOTS or r[0].id in self.wide_sources
                     or any(a.id in self.wide_sources for a in op.arguments))
                and (r[0].id in self.bigint_vals
                     or op.arguments[0].id in self.bigint_vals or op.arguments[1].id in self.bigint_vals
                     or self.loads.get(op.arguments[0].id) in self.bigint_slots
                     or self.loads.get(op.arguments[1].id) in self.bigint_slots)):
            self.bigint_vals.add(r[0].id)
            raise UnsupportedBytecode('typed tier: bigint arithmetic')
        if (VCOMPLEX in (left, right) and symbol in ('+', '-', '*')
                and left in (VCOMPLEX, F64, I64, OBJ) and right in (VCOMPLEX, F64, I64, OBJ)):
            v[r[0].id] = VCOMPLEX
            return
        if symbol in BITWISE_SYMBOLS:
            if F64 in (left, right) or NUM in (left, right):
                raise UnsupportedBytecode('typed tier: bitwise op on non-int')
            if left == I64 or right == I64 or fb.endswith('_INT'):
                v[r[0].id] = I64
            elif left is None or right is None:
                pass
            else:
                raise UnsupportedBytecode('typed tier: untyped bitwise op at %d' % op.offset)
            return
        if symbol == '//':
            if F64 in (left, right) or NUM in (left, right):
                raise UnsupportedBytecode('typed tier: float floor division')
            v[r[0].id] = I64
        elif symbol == '%':
            if F64 in (left, right) or fb.endswith('_FLOAT'):
                v[r[0].id] = F64
            elif NUM in (left, right):
                raise UnsupportedBytecode('typed tier: float modulo on mixed number')
            else:
                v[r[0].id] = I64
        elif symbol == '**':
            if F64 in (left, right) or fb.endswith('_FLOAT'):
                v[r[0].id] = F64
            elif left is None or right is None:
                pass
            else:
                self.bigint_vals.add(r[0].id)
                raise UnsupportedBytecode('typed tier: int power')
        elif F64 in (left, right) or fb.endswith('_FLOAT') or symbol == '/':
            v[r[0].id] = F64
        elif NUM in (left, right):
            raise UnsupportedBytecode('typed tier: int-or-float arithmetic with an int')
        elif fb.endswith('_INT') or (left == I64 and right == I64):
            v[r[0].id] = I64
        elif fb == 'BINARY_OP_EXTEND' and (left == F64 or right == F64):
            v[r[0].id] = F64
        elif symbol == '+' and fb == 'BINARY_OP_ADD_UNICODE' and left in (OBJ, OWN, VCHAR) and right in (OBJ, OWN, VCHAR):
            v[r[0].id] = OWN
        elif left is None or right is None:
            pass
        else:
            raise UnsupportedBytecode('typed tier: untyped arithmetic at %d' % op.offset)


def _cache_for(directory, function, code, generators):
    if directory is None or not _on_fork() or not _PYTHON_IMAGE[0] or _DEOPT_TRACE is not None or _SYNC_TRACE is not None:
        return None
    from .typed_cache import _native_cache

    externals = {'rc_ir_frame_' + name: address for name, address in provider.addresses().items()}
    externals.update(rpdll_base=_PYTHON_IMAGE[0], **_MATH_C_ADDRS)
    return _native_cache(directory, function, code, generators, globals(), _PYTHON_IMAGE, externals)


def compile_typed(function, *, install=True, seed=None, generators=False, cache=None, cache_only=False,
                  opt_level=3, _observed=None, _feedback=None, _objects_only=False):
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
    if _objects_only and (install or cache is None or _observed is None or cache_only):
        raise ValueError('object emission requires offline training')
    code = function.__code__
    nested = (_compile_nested_codes(function, install, cache, cache_only, _observed, _feedback,
                                    include_generators=generators, opt_level=opt_level,
                                    objects_only=_objects_only)
              if fork else [])
    selected = None if _observed is None else _observed.get(id(code), ())
    if selected is not None and not selected:
        if nested:
            return nested
        raise UnsupportedBytecode('typed tier: no trained native entry')
    native_cache = _cache_for(cache, function, code, generators)
    if _objects_only:
        if native_cache is None:
            if nested:
                return nested
            raise UnsupportedBytecode('typed tier: cannot publish native object')
        native_cache.object_only = True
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
        graphs = native_cache.training.graphs if _objects_only and native_cache.training else None
        if graphs is None and _feedback is None:
            plan = Plan(function)
        else:
            plan = Plan(function, feedback=_feedback, _graphs=graphs)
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
    entries = _compile_ordinary_entries(plan, native_cache, selected, fork, opt_level=opt_level)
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


def _short_call_paths(plan, region):
    """Prove every path returns after a generic call below the entry floor."""
    graph = plan.graph
    if graph.exceptions:
        return False
    # Keep separate maxima before and after the first Python call. At a
    # join a shorter prefix may have already paid for frame synchronization.
    # A negative length means no path of that kind reaches the block.
    longest = {graph.entry: (0, -1)}
    for pc in sorted(region):
        if pc not in longest:
            return False
        block = graph.blocks[pc]
        before, after = longest[pc]
        for op in block.operations:
            if op.offset in plan.unsupported:
                return False
            if op.name in ('resume', 'nop'):
                continue
            # Local writes in the prefix can require materialization for
            # the callback. Don't credit them as saved work. A fused load
            # still counts, as does work following the callback.
            if before >= 0 and op.name not in ('frame.store', 'frame.store_store'):
                before += 1
            if after >= 0:
                after += 1
            if before >= GENERIC_ENTRY_MIN_OPS or after >= GENERIC_ENTRY_MIN_OPS:
                return False
            if plan._generic_call(op):
                before, after = -1, max(before, after)
        if not block.edges:
            if before >= 0 or not block.operations or block.operations[-1].name != 'return':
                return False
        for edge in block.edges:
            target = edge.target
            if edge.kind in ('exception', 'resume') or target not in region or target <= pc:
                return False
            prev_before, prev_after = longest.get(target, (-1, -1))
            longest[target] = max(prev_before, before), max(prev_after, after)
    return graph.entry in region


def _native_arithmetic(plan, op):
    return (op.name == 'binary' and op.attributes.get('oparg') != SUBSCR
            and op.offset not in plan.generic and op.offset not in plan.unsupported
            and plan.values.get(op.results[0].id) in (I64, F64))


def _short_loop_prefix(plan, entry, hot_loops, event):
    """Estimate work before a trained loop first has to leave native code."""
    if not hot_loops or not (plan.generic or plan.unsupported):
        return False
    region = plan.region(entry)
    if event == 4:
        # A single loop has its own body test. Only extend it to include
        # inner iterations inside the range of this observed backedge.
        end = hot_loops[entry]
        headers = {h for h in hot_loops if entry <= h <= end and h in region}
        if len(headers) < 2:
            return False
    else:
        headers = region.intersection(hot_loops)
    if not headers:
        return False
    blocks = plan.graph.blocks
    # Preserve independently useful scalar work, including after a callback.
    if any(_native_arithmetic(plan, op) for pc in region for op in blocks[pc].operations):
        return False
    # An empty inner iterator is a possible shortcut to the outer latch,
    # but does not demonstrate a native trip through the observed inner loop.
    prefix = plan.region(entry, iterating=headers, stop_at=lambda op: op.offset in plan.generic)
    steps = 0
    stopped = False
    for pc in prefix:
        for op in blocks[pc].operations:
            if op.offset in plan.generic or op.offset in plan.unsupported:
                stopped = True
                break
            if op.name == 'jump' and op.instruction.opname == 'JUMP_BACKWARD':
                return False
            if op.name not in ('resume', 'nop', 'exception_state'):
                steps += 1
                if steps >= GENERIC_ENTRY_MIN_OPS:
                    return False
    return stopped


def _compile_ordinary_entries(plan, native_cache, selected, fork, *, opt_level=3):
    graph = plan.graph
    entries = []
    # The interpreter's specialized field copies already run inside the
    # constructor frame. A separate native entry adds dispatch and guards
    # without eliminating any arithmetic or loop work. Explicit compilation
    # and constructors with computed fields still use the normal lowering.
    if (selected is not None and plan.code.co_name == '__init__' and plan.attr_ic_stores
            and all(kind == 'STORE_ATTR_INSTANCE_VALUE' for kind in plan.attr_ic_stores.values())
            and all(op.name in ('resume', 'nop', 'frame.borrow', 'frame.borrow_borrow',
                                'frame.load', 'store_attr', 'constant', 'return')
                    for block in graph.blocks.values() for op in block.operations)):
        DECLINES['constructor only copies fields'] += 1
        return entries
    start_region = plan.region(graph.entry)
    loops = []
    for offset, block in graph.blocks.items():
        for op in block.operations:
            if op.name == 'jump' and op.instruction.opname == 'JUMP_BACKWARD':
                loops.append((op.offset, op.attributes['argval'], offset))
    start_has_loop = any(target in start_region and src in start_region for _, target, src in loops)
    start_has_generic = bool(start_region) and any(
        op.offset in plan.generic for o in start_region for op in graph.blocks[o].operations
    )
    start_ops = sum(1 for o in start_region for op in graph.blocks[o].operations
                    if op.offset not in plan.unsupported and op.name not in ('resume', 'nop'))

    # Explicit compilation and diagnostic probes can still force a loop.
    auto_cache = selected is not None and native_cache is not None
    hot_loops = {}
    if auto_cache:
        for pc, target, _ in loops:
            if (4, pc) in selected:
                hot_loops[target] = max(pc, hot_loops.get(target, pc))

    # Shared bodies and individual entries must make the same decision.
    # Feedback only adds forced exits, so recheck after each new one.
    prefix_costs = {}

    def short_prefix(current, entry, event):
        key = current, entry, event, len(current.unsupported)
        if key not in prefix_costs:
            prefix_costs[key] = _short_loop_prefix(current, entry, hot_loops, event)
        return prefix_costs[key]

    def has_local_path(target, src, boundary=plan._generic_call):
        # Include the latch itself: region() contains a stopping block, but
        # none of its successors. An optional callback can still be bypassed.
        return (src in plan.region(target, stop_at=boundary)
                and not any(boundary(op) or op.offset in plan.unsupported
                            for op in graph.blocks[src].operations))

    small_generic_start = selected is not None and start_has_generic and start_ops < GENERIC_ENTRY_MIN_OPS
    if auto_cache and start_has_generic and not start_has_loop and not small_generic_start:
        # Mutually exclusive arms cannot jointly repay a frame boundary.
        small_generic_start = _short_call_paths(plan, start_region)
    if small_generic_start and start_has_loop:
        # A loop can repay entry overhead by continuing natively. A generic
        # call on every trip pays the frame boundary inside the loop too and
        # should not exempt a short start from the generic entry size check.
        small_generic_start = not any(
            target in start_region and has_local_path(target, src)
            for _, target, src in loops
        )
    def _region_sync_heavy(region):
        if selected is None or not region:
            return False
        gen_ops = sum(1 for o in region for op in graph.blocks[o].operations
                      if op.offset in plan.generic and op.offset not in plan.unsupported)
        if not gen_ops:
            return False
        eff_ops = sum(1 for o in region for op in graph.blocks[o].operations
                      if op.offset not in plan.unsupported and op.name not in ('resume', 'nop'))
        return gen_ops * 3 > eff_ops

    def short_loop_with_boundary(target, src, jump_pc):
        # Measure work on the way back to this header. The region also
        # includes the epilogue and later loops, which cannot repay a
        # boundary crossed on every trip through the current loop.
        body = [op for o in plan.region(target) if target <= o <= src
                for op in graph.blocks[o].operations
                if op.name not in ('exception_state', 'nop') and op.offset <= jump_pc]
        if len(body) >= GENERIC_ENTRY_MIN_OPS:
            return False
        if not has_local_path(target, src):
            return True
        # A generic next() synchronizes the frame. A projection-only list
        # comprehension still has to allocate and append each Python object.
        # Retain either when the loop does unboxed arithmetic.
        if any(_native_arithmetic(plan, op) for op in body):
            return False
        if any(op.name == 'list_append' or
               (op.name == 'for_iter' and op.offset in plan.generic) for op in body):
            return True
        # A short object loop may reach its latch without a CALL yet still
        # require a generic operation on every path (e.g. a descriptor).
        return any(op.offset in plan.generic for op in body) and not has_local_path(
            target, src, lambda op: op.offset in plan.generic)

    if auto_cache and start_region and not start_has_loop and start_ops < GENERIC_ENTRY_MIN_OPS:
        # A tiny prefix that cannot reach a return always hands the
        # function straight back to Python.
        if not any(op.name == 'return' and op.offset not in plan.unsupported
                   for o in start_region for op in graph.blocks[o].operations):
            DECLINES['short start has no complete path'] += 1
            start_region = None
    if start_region and (_region_sync_heavy(start_region)
                         or small_generic_start
                         or (not start_has_loop and start_ops < START_MIN_OPS)):
        DECLINES['start entry too small or generic to repay its toll'] += 1
        start_region = None
    def emit_start(initial, *, dispatch_budget=False):
        return _emit_with_feedback(initial, initial.graph.entry, 1, cache=native_cache,
                                   trained=selected is not None, opt_level=opt_level,
                                   dispatch_budget=dispatch_budget,
                                   short_prefix=short_prefix if hot_loops else None)

    want_start = start_region and (selected is None or (1, None) in selected)
    defer_start = (want_start and auto_cache and start_has_loop
                   and 'WIDE_INT' in plan.feedback.values())
    if want_start and not defer_start:
        lowered = emit_start(plan)
        if lowered is not None:
            entries.append((1, None, lowered))
    if fork and LOOP_ENTRIES:
        def reaches_backedge(target, source):
            return (source in plan.region(target) and
                    all(op.offset not in plan.unsupported for op in graph.blocks[source].operations))

        def admitted(jump_pc, target, src, *, count=True):
            if selected is not None and (4, jump_pc) not in selected:
                return False
            if not reaches_backedge(target, src):
                return False
            if auto_cache and short_loop_with_boundary(target, src, jump_pc):
                if count:
                    DECLINES['short loop dominated by Python operations'] += 1
                return False
            if _region_sync_heavy(plan.region(target)):
                if count:
                    DECLINES['loop entry generic sync ratio too high'] += 1
                return False
            return True

        # A lazy entry gets its own mapping and budget even when its bytes
        # are shared. Only combine headers already in the first region.
        loop_bodies = {}
        nested = len(hot_loops) > 1
        share = nested and native_cache.object_only and native_cache.training is not None
        for jump_pc, target, src in loops:
            if not admitted(jump_pc, target, src):
                continue
            key = target, len(plan.unsupported)
            if share and key not in loop_bodies:
                region = plan.region(target)
                candidates = {pc: t for pc, t, s in loops if t in region
                              and (t, key[1]) not in loop_bodies and admitted(pc, t, s, count=False)
                              and not short_prefix(plan, t, 4)}
                if target in candidates.values():
                    for header, body in _shared_loop_entries(plan, target, candidates, native_cache,
                                                            opt_level).items():
                        loop_bodies[header, key[1]] = body
            if key not in loop_bodies:
                lowered = _emit_with_feedback(plan, target, 4, cache=native_cache,
                                              trained=selected is not None, opt_level=opt_level,
                                              short_prefix=short_prefix if nested else None)
                # Feedback only adds unsupported operations. A newly forced
                # exit invalidates earlier lowerings for subsequent jumps.
                key = target, len(plan.unsupported)
                loop_bodies[key] = lowered
            lowered = loop_bodies[key]
            # Lowering can discover a forced exit and cut the path to the latch.
            if lowered is not None and reaches_backedge(target, src):
                entries.append((4, jump_pc, lowered))
    if defer_start:
        # A later launch can have much smaller inputs. Keep a checked narrow
        # start if every loop reachable from it has a trained wide re-entry.
        # On overflow Python continues at the failing op, never at the start.
        # Several latches can reach one header. A cold continue path may
        # never have been observed, even in a frequently executed loop.
        headers = {target for _, target, src in loops
                   if target in start_region and src in start_region}
        emitted = {pc for _, pc, _ in entries}
        lowered = None
        if headers <= {target for pc, target, _ in loops if pc in emitted}:
            feedback = plan._feedback.copy()
            feedback[id(plan.code)] = {pc: kind for pc, kind in plan.feedback.items()
                                       if kind != 'WIDE_INT'}
            try:
                initial = Plan(plan.function, feedback=feedback, _graphs=plan._graphs)
            except UnsupportedBytecode:
                pass
            else:
                if (plan.generic.difference(initial.generic)
                        and start_region <= initial.region(initial.graph.entry)):
                    # A recoverable warm start is governed by the fork's
                    # retirement window. A second lifetime budget would
                    # exhaust after two wide phases, even across successes.
                    lowered = emit_start(initial, dispatch_budget=native_cache.object_only)
        if lowered is None:
            lowered = emit_start(plan)
        if lowered is not None:
            entries.insert(0, (1, None, lowered))
    return entries


def _nested_codes(code):
    for constant in code.co_consts:
        if isinstance(constant, types.CodeType):
            if not (constant.co_flags & (inspect.CO_COROUTINE | inspect.CO_ASYNC_GENERATOR)):
                yield constant
            yield from _nested_codes(constant)


def _compile_nested_codes(function, install, directory, cache_only, observed=None, feedback=None,
                          *, include_generators=False, opt_level=3, objects_only=False):
    entries = []
    for code in _nested_codes(function.__code__):
        is_gen = bool(code.co_flags & inspect.CO_GENERATOR)
        if is_gen and not include_generators:
            continue
        selected = None if observed is None else observed.get(id(code), ())
        if selected is not None and not selected:
            continue
        cached = _GENERATOR_HANDLES.get(function, {}).get(id(code))
        if install and cached is not None and cached[0]() is code and cached[1].active:
            continue
        native_cache = _cache_for(directory, function, code, is_gen)
        if objects_only:
            if native_cache is None:
                continue
            native_cache.object_only = True
        lowered = native_cache.read() if native_cache is not None and observed is None else None
        if lowered is None:
            if cache_only:
                continue
            try:
                graphs = native_cache.training.graphs if objects_only and native_cache.training else None
                plan = Plan(function, build_code(code), feedback=feedback, _graphs=graphs)
                if is_gen:
                    lowered = _compile_generator_entries(plan, native_cache, selected)
                else:
                    lowered = _compile_ordinary_entries(plan, native_cache, selected, True, opt_level=opt_level)
                    if not lowered:
                        continue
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

    table = tuple(((lowered.execution_owner.entry_offset if event == 1 and pc is None else pc),
                   lowered.execution_owner.body_address, lowered.execution_owner, event)
                  for event, pc, lowered in entries)
    nested = code is not function.__code__
    handle = _fork_entry_native.install(function, code, table, frames.addresses()['observers_active'],
                                        frames, False, True, nested)
    backedges = [pc for event, pc, _ in entries if event == 4]
    restrict = getattr(handle, 'restrict_backedge', None)
    if len(backedges) == 1 and restrict is not None:
        try:
            restrict(backedges[0])
        except Exception:
            handle.close()
            raise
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


def _has_region_feedback(plan, entry):
    for offset in plan.region(entry):
        for op in plan.graph.blocks[offset].operations:
            if op.offset in plan.unsupported:
                break
            if _uses_adaptive_type(plan.feedback.get(op.offset, '')):
                return True
    return False


def _shared_loop_entries(plan, entry, jumps, cache, opt_level):
    """Compile overlapping loop regions once, preserving each entry contract."""
    headers = set(jumps.values())
    if len(headers) < 2 or not _has_region_feedback(plan, entry):
        return {}
    params = plan.graph.blocks
    kinds = _Body.iterator_kinds(plan, (p.id for h in headers for p in params[h].parameters))

    def signature(h):
        return tuple((plan.values.get(p.id), kinds.get(p.id)) for p in params[h].parameters)

    signatures = {h: signature(h) for h in dict.fromkeys(jumps.values())
                  if _has_region_feedback(plan, h)}
    # Iterator state is loaded according to the selected header. Other
    # stack words still require identical ownership and shape throughout.
    def iterators(sig):
        return all(value == OWN and kind is not None for value, kind in sig)

    shape = signatures[entry]
    headers = {h for h, sig in signatures.items()
               if sig == shape or (iterators(shape) and iterators(sig))}
    if len(headers) < 2:
        return {}
    routes = {pc: h for pc, h in jumps.items() if h in headers}
    try:
        body = _Root(plan, entry, 4, cache=cache, opt_level=opt_level, routes=routes).emit()
    except UnsupportedBytecode:
        # Grouping must never introduce a forced exit into the original plan.
        # Let individual emission rediscover any real unsupported operation.
        return {}
    return {h: cache.loop_entry(body, h) for h in headers}


def _emit_with_feedback(plan, entry, event, attempts=12, *, cache=None, trained=False,
                        opt_level=3, dispatch_budget=False, short_prefix=None):
    """Emit one entry. An op the emitter declines becomes an unsupported op in the plan
    (the region exits there) and the entry is regenerated: planner and emitter can't drift."""
    for _ in range(attempts):
        # Lowering can discover a forced exit that cuts off a hot latch.
        if short_prefix and short_prefix(plan, entry, event):
            DECLINES['short prefix before loop boundary'] += 1
            return None
        try:
            lowered = _Root(plan, entry, event, cache=cache, opt_level=opt_level,
                            dispatch_budget=dispatch_budget).emit()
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
        if trained and 'typed_leaf_entry' not in lowered.module.globals and not _has_region_feedback(plan, entry):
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

    def __init__(self, root, plan, *, args, rewind=None, frame_backed=False, self_rec=None):
        self.root, self.plan, self.graph, self.code = root, plan, plan.graph, plan.code
        self.args = args               # slot -> (kind, value)
        self.rewind = rewind           # (pc, stack ids, caller body) for inlined callees
        self.self_rec = self_rec       # (rec_fn, depth_rem, out_val, bail_blk) for unboxed self-recursion
        # frame_backed: locals start from the real frame at entry and every object local
        # owns its reference (the frame slot is cleared while the region runs).
        self.frame_backed = frame_backed
        self.vals = {}
        self.slots = {}
        self.fast_borrows = set()
        self.dirty = {}
        self.global_cache = {}
        self.list_descriptors = {}
        b = root.b
        with b.goto_entry_block():
            self.bound_mask = b.alloca(root.word, name='bound_mask')
            self.dirty_mask = b.alloca(root.word, name='dirty_mask')
            for slot, kind in plan.locals.items():
                if kind is None or (slot < plan.argcount and not frame_backed):
                    continue
                if frame_backed and kind == OBJ:
                    kind = OWN
                flag = None if slot < 64 else b.alloca(ir.IntType(1), name='set_%d' % slot)
                if kind == NUM:
                    storage = (b.alloca(ir.IntType(1)), b.alloca(root.word), b.alloca(root.dbl))
                elif kind == VSTR:
                    storage = (b.alloca(root.p), b.alloca(root.word), b.alloca(ir.IntType(8)))
                elif kind == VCOMPLEX:
                    storage = (b.alloca(root.dbl), b.alloca(root.dbl))
                elif kind == VNTUP:
                    storage = tuple(b.alloca(root.ltype(ek)) for ek in plan.vntup_slot_shapes[slot])
                elif kind == VOBJ:
                    storage = tuple(b.alloca(root.ltype(ek)) for ek in plan.vobj_slot_shapes[slot][2])
                else:
                    storage = b.alloca(root.ltype(kind), name='local_%d' % slot)
                self.slots[slot] = (kind, storage, flag)
                if frame_backed and kind in (F64, I64, NUM, VCHAR, VSTR, VCOMPLEX, VNTUP, VOBJ):
                    self.dirty[slot] = None if slot < 64 else b.alloca(ir.IntType(1), name='dirty_%d' % slot)
        if not frame_backed:
            # Inlined callee: locals start unbound where the call happens.
            b.store(root.const(0), self.bound_mask)
            b.store(root.const(0), self.dirty_mask)
            for kind, storage, flag in self.slots.values():
                if flag is not None:
                    b.store(ir.Constant(ir.IntType(1), 0), flag)

    def is_bound(self, slot):
        root, b = self.root, self.root.b
        _, _, flag = self.slots[slot]
        if flag is not None:
            return b.load(flag)
        return b.icmp_unsigned('!=', b.and_(b.load(self.bound_mask), root.const(1 << slot)), root.const(0))

    def set_bound(self, slot, value):
        root, b = self.root, self.root.b
        _, _, flag = self.slots[slot]
        if flag is not None:
            v = ir.Constant(ir.IntType(1), int(value)) if isinstance(value, bool) else value
            b.store(v, flag)
            return
        cur = b.load(self.bound_mask)
        bit = 1 << slot
        mask_off = ((1 << 64) - 1) ^ bit
        if value is True:
            b.store(b.or_(cur, root.const(bit)), self.bound_mask)
        elif value is False:
            b.store(b.and_(cur, root.const(mask_off)), self.bound_mask)
        else:
            b.store(b.select(value, b.or_(cur, root.const(bit)), b.and_(cur, root.const(mask_off))), self.bound_mask)

    def is_dirty(self, slot):
        root, b = self.root, self.root.b
        d = self.dirty[slot]
        if d is not None:
            return b.load(d)
        return b.icmp_unsigned('!=', b.and_(b.load(self.dirty_mask), root.const(1 << slot)), root.const(0))

    def set_dirty(self, slot, value):
        root, b = self.root, self.root.b
        d = self.dirty[slot]
        if d is not None:
            b.store(ir.Constant(ir.IntType(1), int(value)), d)
            return
        cur = b.load(self.dirty_mask)
        bit = 1 << slot
        if value:
            b.store(b.or_(cur, root.const(bit)), self.dirty_mask)
        else:
            b.store(b.and_(cur, root.const(((1 << 64) - 1) ^ bit)), self.dirty_mask)

    def load_frame(self, on_fail, *, reload=False, locals_pointer=None):
        """Read the frame's locals into the region. Every check happens before any change,
        so a failed check simply resumes the interpreter at fail_pc with nothing touched."""
        root, b = self.root, self.root.b
        if locals_pointer is None:
            locals_pointer = root.locals_pointer
        for cls, init_fn in self.plan.vobj_classes.items():
            tp_dict = root.load(root.addr(cls), 264, root.p)
            cur_init = root.call('PyDict_GetItemWithError', root.p, [tp_dict, root.addr('__init__')])
            cur_new = root.call('PyDict_GetItemWithError', root.p, [tp_dict, root.addr('__new__')])
            ok_cls = b.and_(b.icmp_unsigned('==', cur_init, root.addr(init_fn)),
                            b.icmp_unsigned('==', cur_new, ir.Constant(root.p, None)))
            with b.if_then(b.not_(ok_cls), likely=False):
                on_fail()
        b.store(root.const(0), self.bound_mask)
        b.store(root.const(0), self.dirty_mask)
        # Repeated callbacks each reload the same kinds. Keep the initial
        # entry inline, and share the checks at subsequent sync points.
        unbox_int = root.reload_int if reload else root.unbox_int
        takes = []
        for slot, (kind, storage, flag) in self.slots.items():
            word = b.load(b.gep(locals_pointer, [root.const(slot)]))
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
                value, ok = unbox_int(obj)
                with b.if_then(b.not_(ok), likely=False):
                    on_fail()
                values = [value]
            elif kind == VCHAR:
                ok = b.and_(root.type_is(obj, str),
                            b.and_(b.icmp_unsigned('==', root.load(obj, 16), root.const(1)),
                                   b.icmp_unsigned('==', b.and_(root.load(obj, 32, root.i32), ir.Constant(root.i32, 0x60)),
                                                   ir.Constant(root.i32, 0x60))))
                with b.if_then(b.not_(ok), likely=False):
                    on_fail()
                values = [b.zext(root.load(obj, 40, ir.IntType(8)), root.word)]
            elif kind == VSTR:
                is_bytes = root.type_is(obj, bytes)
                is_str = root.type_is(obj, str)
                state = root.load(obj, _vstr.ASCII_STATE_OFFSET, root.i32)
                is_ca = b.and_(is_str, b.icmp_unsigned('==', b.and_(state, ir.Constant(root.i32, _vstr.ASCII_COMPACT_MASK)),
                                                       ir.Constant(root.i32, _vstr.ASCII_COMPACT_MASK)))
                with b.if_then(b.not_(b.or_(is_ca, is_bytes)), likely=False):
                    on_fail()
                data_off = b.select(is_bytes, root.const(_vstr.BYTES_DATA_OFFSET), root.const(_vstr.ASCII_DATA_OFFSET))
                flags = b.select(is_bytes, ir.Constant(ir.IntType(8), _vstr.FLAG_BYTES_BIT), ir.Constant(ir.IntType(8), 0))
                values = [b.gep(obj, [data_off]), root.load(obj, _vstr.ASCII_LENGTH_OFFSET), flags]
            elif kind == VCOMPLEX:
                with b.if_then(b.not_(root.type_is(obj, complex)), likely=False):
                    on_fail()
                values = [root.load(obj, _vcomplex.COMPLEX_REAL_OFFSET, root.dbl),
                          root.load(obj, _vcomplex.COMPLEX_IMAG_OFFSET, root.dbl)]
            elif kind == VNTUP:
                shape = self.plan.vntup_slot_shapes[slot]
                with b.if_then(b.not_(b.and_(root.type_is(obj, tuple),
                                             b.icmp_unsigned('==', root.load(obj, 16), root.const(len(shape))))), likely=False):
                    on_fail()
                items = b.bitcast(b.gep(obj, [root.const(32)]), root.p.as_pointer())
                values = []
                for idx_e, ek in enumerate(shape):
                    eobj = b.load(b.gep(items, [root.const(idx_e)]))
                    if ek == I64:
                        ev, eok = unbox_int(eobj)
                        with b.if_then(b.not_(eok), likely=False):
                            on_fail()
                        values.append(ev)
                    elif ek == F64:
                        with b.if_then(b.not_(root.type_is(eobj, float)), likely=False):
                            on_fail()
                        values.append(root.load(eobj, FLOAT_VALUE, root.dbl))
                    elif ek == BOOL:
                        with b.if_then(b.not_(root.type_is(eobj, bool)), likely=False):
                            on_fail()
                        values.append(b.icmp_unsigned('==', eobj, root.addr(True)))
                    elif ek == VCHAR:
                        is_s = root.type_is(eobj, str)
                        st = root.load(eobj, _vstr.ASCII_STATE_OFFSET, root.i32)
                        ok_c = b.and_(is_s, b.and_(
                            b.icmp_unsigned('==', root.load(eobj, _vstr.ASCII_LENGTH_OFFSET), root.const(1)),
                            b.icmp_unsigned('==', b.and_(st, ir.Constant(root.i32, _vstr.ASCII_COMPACT_MASK)),
                                            ir.Constant(root.i32, _vstr.ASCII_COMPACT_MASK))))
                        with b.if_then(b.not_(ok_c), likely=False):
                            on_fail()
                        values.append(b.zext(root.load(eobj, _vstr.ASCII_DATA_OFFSET, ir.IntType(8)), root.word))
            elif kind == VOBJ:
                cls, fields, ekinds = self.plan.vobj_slot_shapes[slot]
                with b.if_then(b.not_(root.type_is(obj, cls)), likely=False):
                    on_fail()
                values = []
                for fname, ek in zip(fields, ekinds):
                    eobj = root.call('PyObject_GetAttr', root.p, [obj, root.addr(fname)])
                    with b.if_then(b.icmp_unsigned('==', eobj, ir.Constant(root.p, None)), likely=False):
                        root.call('PyErr_Clear', ir.VoidType(), [])
                        on_fail()
                    if ek == I64:
                        ev, eok = unbox_int(eobj)
                        root.decref(eobj)
                        with b.if_then(b.not_(eok), likely=False):
                            on_fail()
                        values.append(ev)
                    elif ek == F64:
                        eok = root.type_is(eobj, float)
                        ev = root.load(eobj, FLOAT_VALUE, root.dbl)
                        root.decref(eobj)
                        with b.if_then(b.not_(eok), likely=False):
                            on_fail()
                        values.append(ev)
                    elif ek == BOOL:
                        eok = root.type_is(eobj, bool)
                        ev = b.icmp_unsigned('==', eobj, root.addr(True))
                        root.decref(eobj)
                        with b.if_then(b.not_(eok), likely=False):
                            on_fail()
                        values.append(ev)
                    elif ek == VCHAR:
                        is_s = root.type_is(eobj, str)
                        st = root.load(eobj, _vstr.ASCII_STATE_OFFSET, root.i32)
                        ok_c = b.and_(is_s, b.and_(
                            b.icmp_unsigned('==', root.load(eobj, _vstr.ASCII_LENGTH_OFFSET), root.const(1)),
                            b.icmp_unsigned('==', b.and_(st, ir.Constant(root.i32, _vstr.ASCII_COMPACT_MASK)),
                                            ir.Constant(root.i32, _vstr.ASCII_COMPACT_MASK))))
                        ev = b.zext(root.load(eobj, _vstr.ASCII_DATA_OFFSET, ir.IntType(8)), root.word)
                        root.decref(eobj)
                        with b.if_then(b.not_(ok_c), likely=False):
                            on_fail()
                        values.append(ev)
            else:   # NUM
                is_float = root.type_is(obj, float)
                ival, iok = unbox_int(obj)
                with b.if_then(b.not_(b.or_(is_float, iok)), likely=False):
                    on_fail()
                values = [is_float, ival, root.load(obj, FLOAT_VALUE, root.dbl)]
            check_end = b.block
            b.branch(done)
            b.position_at_end(done)
            stores = storage if kind in (NUM, VSTR, VCOMPLEX, VNTUP, VOBJ) else (storage,)
            phis = []
            for value in values:
                phi = b.phi(value.type)
                phi.add_incoming(value, check_end)
                phi.add_incoming(ir.Constant(value.type, ir.Undefined), origin)
                phis.append(phi)
            for target, phi in zip(stores, phis):
                b.store(phi, target)
            self.set_bound(slot, bound)
            if self.dirty[slot] is not None:
                b.store(ir.Constant(ir.IntType(1), 0), self.dirty[slot])
        # All checks passed: take ownership of object locals (frame slots cleared).
        for slot, storage, flag, word, bound, obj in takes:
            root.take_local(b.gep(locals_pointer, [root.const(slot)]), word, shared=reload)
            b.store(obj, storage)
            self.set_bound(slot, bound)

    def _frame_fields(self):
        """One order for the caller and the helper's private local slots."""
        yield self.bound_mask
        yield self.dirty_mask
        for _, storage, _ in self.slots.values():
            if isinstance(storage, tuple):
                yield from storage
            else:
                yield storage

    def _shared_frame_fields(self):
        # Keep a bounded private calling convention. Wide frames with
        # separate flags outside the two masks retain their inline code.
        if (self.frame_backed and self.plan is self.root.plan and self.slots
                and max(self.slots) < 64):
            fields = tuple(self._frame_fields())
            if len(fields) <= 64:
                return fields
        return ()

    def reload_frame(self, failed):
        """Recheck and take ownership only after the callback returned."""
        root, b = self.root, self.b
        fields = self._shared_frame_fields()
        if not fields:
            with b.if_then(b.not_(root.quiet(root.frame, root.thread)), likely=False):
                b.branch(failed)
            self.load_frame(lambda: b.branch(failed), reload=True)
            return
        ok = ir.IntType(1)
        result_type = ir.LiteralStructType([ok, *(p.type.pointee for p in fields)])

        def emit(builder, args):
            temp = _Body(root, self.plan, args={}, frame_backed=True)
            reject = builder.append_basic_block('reject')
            # Test the current observer state on every callback return,
            # before inspecting or taking ownership of any frame local.
            frame, thread = args
            with builder.if_then(builder.not_(root.quiet(frame, thread)), likely=False):
                builder.branch(reject)
            temp.load_frame(lambda: builder.branch(reject), reload=True, locals_pointer=root.frame_locals(frame))
            result = builder.insert_value(ir.Constant(result_type, ir.Undefined), ir.Constant(ok, 1), 0)
            for index, field in enumerate(temp._frame_fields(), 1):
                result = builder.insert_value(result, builder.load(field), index)
            builder.ret(result)
            builder.position_at_end(reject)
            builder.ret(ir.Constant(result_type, None))

        # sync_out cleared the caller's ownership and dirty flags. Keep
        # them clear on rejection so the exit cannot overwrite frame edits.
        result = root._frame_helper('typed_reload_frame', result_type,
                                    (root.frame, root.thread), emit, inline_once=True)
        with b.if_then(b.not_(b.extract_value(result, 0)), likely=False):
            b.branch(failed)
        for index, field in enumerate(fields, 1):
            b.store(b.extract_value(result, index), field)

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
        if self.self_rec is not None:
            b.cbranch(ok, cont, self.self_rec[3]).set_weights([10000, 1])
            b.position_at_end(cont)
            return
        if self.rewind is not None:
            caller_pc, caller_stack, caller = self.rewind
            eff_owner, eff_pc, eff_stack = caller, caller_pc, caller_stack
        else:
            eff_owner, eff_pc, eff_stack = self, pc, list(stack)
        op_exits = getattr(self, '_op_exits', None)
        exit_block = None
        if op_exits is not None:
            # Share one deopt block across guards of the same op with identical stack/iter state.
            it_state = getattr(eff_owner, 'iter_state', {})
            key = (id(eff_owner), eff_pc, tuple(eff_stack),
                   tuple(sorted((k, tuple(v)) for k, v in it_state.items())),
                   tuple((i, eff_owner.vals.get(eff_owner.plan.alias.get(i, i))) for i in eff_stack))
            exit_block = op_exits.get(key)
        if exit_block is None:
            exit_block = b.append_basic_block('deopt_%d' % eff_pc)
            root.pending.append((exit_block, eff_pc, eff_stack, eff_owner,
                                 dict(getattr(eff_owner, 'iter_state', {})), dict(eff_owner.vals)))
            if op_exits is not None:
                op_exits[key] = exit_block
        b.cbranch(ok, cont, exit_block).set_weights([10000, 1])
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
            if ints is False:
                self.guard(is_float, pc, stack)
                return root.load(v, FLOAT_VALUE, root.dbl)
            hot = b.append_basic_block('f64_float_%d' % pc)
            cold = b.append_basic_block('f64_from_int_%d' % pc)
            done = b.append_basic_block('f64_done_%d' % pc)
            b.cbranch(is_float, hot, cold).set_weights([1000, 1])
            b.position_at_end(hot)
            fval = root.load(v, FLOAT_VALUE, root.dbl)      # only once the type is float
            origin = b.block
            b.branch(done)
            b.position_at_end(cold)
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
            return self.unbox_int_guarded(v, pc, stack)
        if kind == NUM:
            isf, i, f = v
            self.guard(self.b.not_(isf), pc, stack)
            return i
        raise UnsupportedBytecode('typed tier: no int for kind %s' % kind)

    def unbox_int_guarded(self, obj, pc, stack):
        """Exact compact 0/1/2-digit int (|x| < 2**60) -> i64, branchless sign, zero imul."""
        root, b = self.root, self.root.b
        self.guard(root.type_is(obj, int), pc, stack)
        tag = root.load(obj, 16)
        self.guard(b.icmp_unsigned('<', tag, root.const(3 << 3)), pc, stack)
        return self.compact_int(obj, tag, pc)

    def compact_int(self, obj, tag, pc):
        """Unpack an already checked exact integer of at most two digits."""
        root, b = self.root, self.root.b
        d0 = b.zext(root.load(obj, 24, root.i32), root.word)
        one_digit = b.icmp_unsigned('<', tag, root.const(2 << 3))
        origin = b.block
        two_blk = b.append_basic_block('int_2d_%d' % pc)
        done = b.append_basic_block('int_val_%d' % pc)
        b.cbranch(one_digit, done, two_blk).set_weights([1000, 1])
        b.position_at_end(two_blk)
        d1 = b.zext(root.load(obj, 28, root.i32), root.word)
        mag2 = b.or_(d0, b.shl(d1, root.const(30)))
        two_end = b.block
        b.branch(done)
        b.position_at_end(done)
        mag = b.phi(root.word)
        mag.add_incoming(d0, origin); mag.add_incoming(mag2, two_end)
        neg = b.icmp_unsigned('!=', b.and_(tag, root.const(2)), root.const(0))
        return b.select(neg, b.sub(root.const(0), mag), mag)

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
    def is_nonneg(self, value_id):
        resolved = self.plan.alias.get(value_id, value_id)
        return resolved in getattr(self, 'nonneg_vals', ())

    def emit_blocks(self, on_return, entry=None, region=None, entry_values=None, entry_states=None,
                    dispatch=None):
        root, b, graph = self.root, self.root.b, self.graph
        self.on_return = on_return
        entry = graph.entry if entry is None else entry
        headers = tuple(dict.fromkeys(root.routes.values())) if dispatch is not None else (entry,)
        region = set(graph.blocks) if region is None else region
        plan = self.plan
        # The fork's LOAD_FAST_BORROW proof covers the consuming instruction.
        # Writes through f_locals retain the old fast local on the frame.
        # Do not extend that guarantee to inlined, suspended or cell storage.
        self.borrow_locals = (self.frame_backed and not plan.generator
                              and plan.code.co_flags & inspect.CO_OPTIMIZED
                              and not plan.code.co_cellvars and _on_fork())
        self.use_float_shadows = (
            self.rewind is None and any(
                op.name == 'store_subscr'
                and op.offset not in plan.unsupported
                and op.offset not in plan.generic
                and plan.feedback.get(op.offset) == 'STORE_SUBSCR_LIST_INT'
                and plan.kind(op.arguments[0]) == F64
                for o in region
                for op in graph.blocks[o].operations
            )
        )
        self.use_int_shadows = (
            self.rewind is None and any(
                op.offset not in plan.unsupported and op.offset not in plan.generic and (
                    (op.name == 'store_subscr'
                     and plan.feedback.get(op.offset) == 'STORE_SUBSCR_LIST_INT'
                     and plan.kind(op.arguments[0]) == I64)
                    or (op.name == 'call' and plan.calls.get(op.offset, (None,))[0] == 'method')
                    or (op.name == 'binary' and op.attributes.get('oparg') == SUBSCR
                        and plan.values.get(op.results[0].id) == VCOPY)
                    or op.name == 'store_slice'
                )
                for o in region
                for op in graph.blocks[o].operations
            )
        )
        self.nonneg_vals = set(plan.nonneg)
        self.llvm_blocks = {o: b.append_basic_block('bc%d_%d' % (self.plan.depth, o)) for o in graph.blocks if o in region}
        if not hasattr(self, 'iter_kind'):
            self.classify_iterators()
        self.virtual_range_calls = set()
        self.virtual_range_iters = set()
        self.virtual_slice_calls = set()
        self.virtual_slice_iters = set()
        self.region_mutates_list = False
        if self.rewind is None and not plan.generator and not plan.generic:
            _mutating_ops = {'store_subscr', 'store_slice', 'delete_subscr'}
            _pure_calls = {'range', 'len', 'abs', 'min', 'max', 'int', 'float', 'bool',
                           'ord', 'chr', 'complex', 'type', 'isinstance'}
            self.region_mutates_list = any(
                (op.offset in plan.generic
                 or op.name in _mutating_ops
                 or (op.name in ('call', 'call_kw', 'call_ex')
                     and plan.calls.get(op.offset, (None,))[0] not in _pure_calls))
                for o_off in region
                for op in graph.blocks[o_off].operations
            )
            uses = {}
            for blk in graph.blocks.values():
                for o in blk.operations:
                    for a in o.arguments:
                        uses.setdefault(plan.alias.get(a.id, a.id), []).append(o)
                for e in blk.edges:
                    for a in e.arguments:
                        uses.setdefault(plan.alias.get(a.id, a.id), []).append(None)
            entry_params = {p.id for h in headers for p in graph.blocks[h].parameters}
            param_edges = {}
            for o_off in region:
                blk = graph.blocks[o_off]
                for e in blk.edges:
                    if e.kind != 'exception' and e.target in region:
                        for p, a in zip(graph.blocks[e.target].parameters, e.arguments):
                            param_edges.setdefault(p.id, set()).add(plan.alias.get(a.id, a.id))
            for o_off in region:
                ops = graph.blocks[o_off].operations
                for idx, o in enumerate(ops[:-1]):
                    if o.name == 'call' and plan.calls.get(o.offset, (None,))[0] == 'range':
                        rid = o.results[0].id
                        nxt_op = ops[idx + 1]
                        if (nxt_op.name == 'get_iter' and len(uses.get(rid, ())) == 1
                                and plan.alias.get(nxt_op.arguments[0].id, nxt_op.arguments[0].id) == rid):
                            it_id = nxt_op.results[0].id
                            if self.iter_kind.get(it_id) != 'range':
                                continue
                            group = {it_id}
                            while True:
                                added = {pid for pid, srcs in param_edges.items()
                                         if pid not in group and (srcs & group)}
                                if not added:
                                    break
                                group |= added
                            if group & entry_params:
                                continue
                            if any(not (param_edges[pid] <= group) for pid in group if pid in param_edges):
                                continue
                            self.virtual_range_calls.add(o.offset)
                            self.virtual_range_iters |= group
                    elif (((o.name == 'binary_slice' and plan.values.get(o.arguments[0].id) != VSTR)
                           or (o.name == 'binary' and o.attributes.get('oparg') == SUBSCR
                               and o.offset in plan.seq_const_slices))
                          and idx + 1 == len(ops) - 1):
                        rid = o.results[0].id
                        nxt_op = ops[idx + 1]
                        if (nxt_op.name == 'get_iter' and len(uses.get(rid, ())) == 1
                                and plan.alias.get(nxt_op.arguments[0].id, nxt_op.arguments[0].id) == rid):
                            it_id = nxt_op.results[0].id
                            if self.iter_kind.get(it_id) != 'seq':
                                continue
                            group = {it_id}
                            while True:
                                added = {pid for pid, srcs in param_edges.items()
                                         if pid not in group and (srcs & group)}
                                if not added:
                                    break
                                group |= added
                            if group & entry_params:
                                continue
                            if any(not (param_edges[pid] <= group) for pid in group if pid in param_edges):
                                continue
                            self.virtual_slice_calls.add(o.offset)
                            self.virtual_slice_iters |= group
                            for pid in group:
                                self.iter_kind[pid] = 'vseq_slice'
        self.iter_state = {}
        self.iter_phis = {}
        for offset, block in graph.blocks.items():
            if offset not in region:
                continue
            with b.goto_block(self.llvm_blocks[offset]):
                for param in block.parameters:
                    kind = (VRANGE_ITER if param.id in self.virtual_range_iters
                            else VSEQ_SLICE_ITER if param.id in self.virtual_slice_iters
                            else self.plan.values.get(param.id))
                    self.vals[param.id] = (kind, b.phi(root.ltype(kind), name='s%d' % param.id))
                    if param.id in self.iter_kind:
                        phis = [b.phi(t) for t in self.state_types(self.iter_kind[param.id])]
                        self.iter_phis[param.id] = phis
                        self.iter_state[param.id] = list(phis)
        origin = b.block
        for h in headers:
            for param in graph.blocks[h].parameters:
                self.vals[param.id][1].add_incoming(entry_values[param.id], origin)
                for phi, value in zip(self.iter_phis.get(param.id, ()), (entry_states or {}).get(param.id, ()), strict=True):
                    phi.add_incoming(value, origin)
        if dispatch is None:
            b.branch(self.llvm_blocks[entry])
        else:
            switch = b.switch(dispatch, self.llvm_blocks[entry])
            for h in headers:
                if h != entry:
                    switch.add_case(root.const(h), self.llvm_blocks[h])
        for offset, block in graph.blocks.items():
            if offset not in region:
                continue
            b.position_at_end(self.llvm_blocks[offset])
            self._block_nonneg_slots = set(plan.always_nonneg_slots)
            self._block_val_slot = {}
            self._block_shadows = {}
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
        if self.self_rec is not None:
            b.branch(self.self_rec[3])
            return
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
        self._op_exits = {}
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
            out = [(kind,
                    ir.Constant(root.dbl, value) if kind == F64
                    else (ir.Constant(root.dbl, value.real), ir.Constant(root.dbl, value.imag)) if kind == VCOMPLEX
                    else root.const(value) if kind == I64
                    else root.addr(value))]
        elif name == 'small_int':
            out = [(I64, root.const(op.attributes['argval']))]
        elif name in LOAD_OPS:
            for slot, res_id in zip(op.attributes.get('slots', (arg,)), res):
                self._block_val_slot[res_id] = slot
                if slot in self._block_nonneg_slots:
                    self.nonneg_vals.add(res_id)
                if slot in self.args:
                    out.append(self.args[slot])
                    continue
                kind, storage, flag = self.slots[slot]
                self.guard(self.is_bound(slot), pc, before)   # unbound -> interpreter raises
                if kind in (NUM, VSTR, VCOMPLEX):
                    out.append((kind, tuple(b.load(s) for s in storage)))
                elif kind == VNTUP:
                    shape = self.plan.vntup_slot_shapes[slot]
                    out.append((VNTUP, tuple((ek, b.load(s)) for ek, s in zip(shape, storage))))
                elif kind == VOBJ:
                    cls, _flds, ekinds = self.plan.vobj_slot_shapes[slot]
                    out.append((VOBJ, (cls, tuple((ek, b.load(s)) for ek, s in zip(ekinds, storage)))))
                elif kind == OWN and name in ('frame.load', 'frame.load_load', 'frame.load_check'):
                    value = b.load(storage)
                    root.incref(value)                     # LOAD_FAST: a reference of its own
                    out.append((OWN, value))
                elif kind == OWN:
                    if self.borrow_locals and name in ('frame.borrow', 'frame.borrow_borrow'):
                        self.fast_borrows.add(res_id)
                    out.append((OBJ, b.load(storage)))     # the local keeps ownership
                else:
                    out.append((kind, b.load(storage)))
        elif name in ('frame.store', 'frame.store_store'):
            pairs = [(arg, args[0])] if name == 'frame.store' else list(zip(op.attributes['slots'], reversed(args)))
            for slot, value_id in pairs:
                self.store_local(slot, value_id, pc, before)
                self._block_shadows.pop((slot, 'float'), None)
                self._block_shadows.pop((slot, 'int'), None)
                if self.is_nonneg(value_id):
                    self._block_nonneg_slots.add(slot)
                else:
                    self._block_nonneg_slots.discard(slot)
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
        elif name == 'build_tuple' and plan.values.get(res[0]) == VNTUP:
            out = [(VNTUP, tuple(self.get(a) for a in args))]
        elif name in ('build_tuple', 'build_list'):
            out = [_attr_ic.emit_build_tuple_or_list(
                self, name == 'build_tuple', args, pc, before,
                {'OWN': OWN, 'OBJ': OBJ, 'F64': F64, 'I64': I64, 'BOOL': BOOL, 'VCHAR': VCHAR, 'NUM': NUM},
            )]
        elif name == 'get_iter':
            if self.get(args[0])[0] == VRANGE:
                if not last:
                    raise UnsupportedBytecode('typed tier: GET_ITER must end its block')
                rstate = list(self.get(args[0])[1])
                rstate = self._try_emit_simd_vrange(block, res[0], rstate)
                self.iter_state[res[0]] = rstate
                out = [(VRANGE_ITER, ir.Constant(root.p, None))]
            elif self.get(args[0])[0] == VSEQ_SLICE:
                if not last:
                    raise UnsupportedBytecode('typed tier: GET_ITER must end its block')
                container, lo, hi, is_list, c_owned = self.get(args[0])[1]
                if not self.region_mutates_list:
                    if not c_owned:
                        root.incref(container)
                    self.iter_state[res[0]] = [lo, hi, container, is_list]
                else:
                    tup_bb = b.append_basic_block('vsl_tup_%d' % pc)
                    lst_bb = b.append_basic_block('vsl_lst_%d' % pc)
                    dn_bb = b.append_basic_block('vsl_dn_%d' % pc)
                    b.cbranch(is_list, lst_bb, tup_bb)
                    b.position_at_end(tup_bb)
                    if not c_owned:
                        root.incref(container)
                    tup_end = b.block
                    b.branch(dn_bb)
                    b.position_at_end(lst_bb)
                    snap = root.call('PyList_GetSlice', root.p, [container, lo, hi])
                    root.check_alloc(snap)
                    if c_owned:
                        root.decref(container)
                    snap_len = b.sub(hi, lo)
                    lst_end = b.block
                    b.branch(dn_bb)
                    b.position_at_end(dn_bb)
                    idx_phi = b.phi(root.word)
                    idx_phi.add_incoming(lo, tup_end)
                    idx_phi.add_incoming(root.const(0), lst_end)
                    stop_phi = b.phi(root.word)
                    stop_phi.add_incoming(hi, tup_end)
                    stop_phi.add_incoming(snap_len, lst_end)
                    seq_phi = b.phi(root.p)
                    seq_phi.add_incoming(container, tup_end)
                    seq_phi.add_incoming(snap, lst_end)
                    self.iter_state[res[0]] = [idx_phi, stop_phi, seq_phi, is_list]
                out = [(VSEQ_SLICE_ITER, ir.Constant(root.p, None))]
            else:
                obj = self.as_obj(args[0])
                ok = b.or_(b.or_(root.type_is(obj, range), root.type_is(obj, list)),
                           b.or_(root.type_is(obj, tuple), root.type_is(obj, enumerate)))
                if self.iter_kind.get(res[0]) == 'bytes':
                    ok = b.or_(ok, b.or_(root.type_is(obj, bytes), root.type_is(obj, bytearray)))
                elif self.iter_kind.get(res[0]) == 'str':
                    ok = b.or_(ok, root.type_is(obj, str))
                elif self.iter_kind.get(res[0]) is None:
                    ok = b.or_(ok, b.or_(root.type_is(obj, type({}.items())), root.type_is(obj, _COUNT_TYPE)))
                if self.iter_kind.get(res[0]) == 'seq':
                    self.guard_sequence(obj, ok, pc, before, iteration=True)
                else:
                    self.guard(ok, pc, before)
                if plan.values.get(args[0]) == OWN and plan.iter_source.get(res[0]) == 'enumerate':
                    it = obj      # iter(enumerate) is the object itself; ownership moves
                elif plan.values.get(args[0]) == OWN and self.iter_kind.get(res[0]) is None:
                    is_cnt = root.type_is(obj, _COUNT_TYPE)
                    cnt_bb = b.append_basic_block('gi_cnt_%d' % pc)
                    oth_bb = b.append_basic_block('gi_oth_%d' % pc)
                    dn_bb = b.append_basic_block('gi_dn_%d' % pc)
                    b.cbranch(is_cnt, cnt_bb, oth_bb)
                    b.position_at_end(cnt_bb)
                    b.branch(dn_bb)
                    b.position_at_end(oth_bb)
                    it_oth = root.call('PyObject_GetIter', root.p, [obj])
                    with b.if_then(b.icmp_unsigned('==', it_oth, ir.Constant(root.p, None)), likely=False):
                        prefix = before[:-1]
                        self.sync_out(pc, prefix)
                        root.decref(obj)
                        self.error_exit(pc, prefix)
                    root.decref(obj)
                    oth_end = b.block
                    b.branch(dn_bb)
                    b.position_at_end(dn_bb)
                    it = b.phi(root.p)
                    it.add_incoming(obj, cnt_bb)
                    it.add_incoming(it_oth, oth_end)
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
            elif kind == VNTUP:
                n = len(obj)
                out = [obj[n - 1 - i] for i in range(n)]
            elif pc in plan.float_sites:
                out = self.unpack_floats(args[0], obj, arg, pc, before)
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
            res_pair = self.binary(op, before, args)
            out = [res_pair]
            if res_pair[0] == I64:
                sym = ARITH.get(op.attributes.get('oparg'))
                if ((sym in ('+', '*', '//', '%', '|', '^') and self.is_nonneg(args[0]) and self.is_nonneg(args[1]))
                        or (sym == '&' and (self.is_nonneg(args[0]) or self.is_nonneg(args[1])))
                        or (sym in ('>>', '<<') and self.is_nonneg(args[0]))):
                    self.nonneg_vals.add(res[0])
        elif name == 'compare':
            out = [(BOOL, self.compare(op, before, args))]
        elif name == 'is':
            left, right = (self.boxed_borrow(i, pc, before)[0] for i in args)
            same = b.icmp_unsigned('==', left, right)
            out = [(BOOL, b.not_(same) if arg else same)]
        elif name == 'contains':
            if self.get(args[1])[0] == VSTR:
                idx = _vstr.emit_vstr_find(self, self.get(args[1])[1], args[0], pc, before, VSTR)
                found = b.icmp_signed('>=', idx, root.const(0))
            elif plan.feedback.get(pc) == 'CONTAINS_OP_SET':
                found = self.set_contains(args[1], args[0], pc, before)
            else:
                found = self.dict_contains(args[1], args[0], pc, before)
            out = [(BOOL, b.not_(found) if arg else found)]
        elif name == 'to_bool':
            kind, v = self.get(args[0])
            if kind == BOOL:
                out = [(BOOL, v)]
            elif kind == I64:
                out = [(BOOL, b.icmp_signed('!=', v, root.const(0)))]
            elif kind == F64:
                out = [(BOOL, b.fcmp_unordered('!=', v, ir.Constant(root.dbl, 0.0)))]
            elif kind == VCHAR:
                out = [(BOOL, ir.Constant(ir.IntType(1), 1))]
            elif kind == VSTR:
                out = [(BOOL, b.icmp_signed('!=', v[1], root.const(0)))]
            elif kind == VCOMPLEX:
                out = [(BOOL, _vcomplex.emit_complex_to_bool(root, v))]
            elif kind == OBJ and plan.feedback.get(pc) == 'TO_BOOL_INT':
                out = [(BOOL, b.icmp_signed('!=', self.as_i64(args[0], pc, before), root.const(0)))]
            elif kind in (OBJ, OWN):
                out = [(BOOL, _attr_ic.emit_to_bool_obj(self, kind, v, pc, before, {'OWN': OWN}))]
            else:
                raise UnsupportedBytecode('typed tier: to_bool of %s' % kind)
        elif name == 'unary':
            opname = op.instruction.opname
            kind, v = self.get(args[0])
            if opname == 'UNARY_NOT':
                out = [(BOOL, b.not_(self.as_bool(args[0], pc, before)))]
            elif opname == 'UNARY_INVERT' and kind == I64:
                out = [(I64, b.xor(v, root.const(-1)))]
            elif opname == 'UNARY_NEGATIVE' and kind == F64:
                out = [(F64, b.fneg(v))]
            elif opname == 'UNARY_NEGATIVE' and kind == VCOMPLEX:
                out = [(VCOMPLEX, (b.fneg(v[0]), b.fneg(v[1])))]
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
            value = b.select(self.is_bound(arg), b.load(storage), ir.Constant(root.p, None))
            self.set_bound(arg, False)          # the stack owns it now
            self._block_nonneg_slots.discard(arg)
            self._block_shadows.pop((arg, 'float'), None)
            self._block_shadows.pop((arg, 'int'), None)
            out = [(MAYBE, value)]
        elif name == 'frame.store_load':
            stored, loaded = op.attributes['slots']
            self.store_local(stored, args[0], pc, before)
            self._block_shadows.pop((stored, 'float'), None)
            self._block_shadows.pop((stored, 'int'), None)
            if self.is_nonneg(args[0]):
                self._block_nonneg_slots.add(stored)
            else:
                self._block_nonneg_slots.discard(stored)
            self._block_val_slot[res[0]] = loaded
            if loaded in self._block_nonneg_slots:
                self.nonneg_vals.add(res[0])
            kind, storage, flag = self.slots[loaded]
            self.guard(self.is_bound(loaded), pc, before)
            if kind == OWN:
                value = b.load(storage)
                root.incref(value)
                out = [(OWN, value)]
            elif kind in (NUM, VSTR, VCOMPLEX):
                out = [(kind, tuple(b.load(x) for x in storage))]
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
        elif name == 'load_attr' and self.get(args[0])[0] == VCOMPLEX and op.attributes['argval'] in ('real', 'imag'):
            zv = self.get(args[0])[1]
            out = [(F64, zv[0] if op.attributes['argval'] == 'real' else zv[1])]
        elif name == 'load_attr' and self.get(args[0])[0] == VOBJ and pc in plan.vobj_attr_idx:
            out = [self.get(args[0])[1][1][plan.vobj_attr_idx[pc]]]
        elif name == 'load_attr' and pc in plan.math_attr_loads:
            attr_name, target_fn = plan.math_attr_loads[pc]
            owner = self.as_obj(args[0])
            self.guard(root.type_is(owner, types.ModuleType), pc, before)
            mdict = root.call('PyModule_GetDict', root.p, [owner])
            self.guard(b.icmp_unsigned('!=', mdict, ir.Constant(root.p, None)), pc, before)
            val = root.call('PyDict_GetItemWithError', root.p, [mdict, root.addr(attr_name)])
            self.guard(b.icmp_unsigned('==', val, root.addr(target_fn)), pc, before)
            out = [(OBJ, val), (NULLK, ir.Constant(root.p, None))] if len(res) == 2 else [(OBJ, val)]
        elif name == 'load_attr' and len(res) == 2 and res[0] in plan.float_is_int_loads:
            out = [(OBJ, root.addr(None)), (F64, self.as_f64(args[0], pc, before))]
        elif name == 'load_attr' and len(res) == 2 and res[0] in plan.py_method_loads:
            load_pc, load_fb, func_obj = plan.py_method_loads[res[0]]
            out = _attr_ic.emit_method_load_ic(
                self, pc, before, args, load_fb, func_obj,
                {'OBJ': OBJ}, _KEEP,
            )
        elif name == 'load_attr' and len(res) == 2 and res[0] in plan.c_method_loads:
            _, descr_obj, d_type, _ = plan.c_method_loads[res[0]]
            out = _attr_ic.emit_c_method_load_ic(
                self, pc, before, args, descr_obj, d_type, {'OBJ': OBJ, 'VSTR': VSTR}, _KEEP,
            )
        elif name == 'load_attr' and pc in plan.attr_ic_loads:
            out = _attr_ic.emit_load_attr_ic(
                self, op, pc, before, args, res, plan.attr_ic_loads[pc],
                {'OBJ': OBJ, 'OWN': OWN, 'F64': F64, 'I64': I64, 'NULLK': NULLK}, _KEEP,
            )
        elif name == 'store_attr':
            store_fb = plan.attr_ic_stores.get(pc, 'STORE_ATTR_INSTANCE_VALUE')
            _attr_ic.emit_store_attr_ic(
                self, block, op, pc, before, args, store_fb,
                {'OBJ': OBJ, 'OWN': OWN, 'F64': F64, 'I64': I64, 'BOOL': BOOL, 'VCHAR': VCHAR, 'NUM': NUM},
                FLOAT_VALUE,
            )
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
        elif name == 'binary_slice' and self.get(args[0])[0] == VSTR:
            container_id, start_id, stop_id = args
            out = [(VSTR, _vstr.emit_vstr_slice(self, self.get(container_id)[1], start_id, stop_id, pc, before,
                                                {'I64': I64, 'OBJ': OBJ, 'OWN': OWN}))]
        elif name == 'binary_slice':
            container_id, start_id, stop_id = args
            ckind, container = self.get(container_id)
            skind, sraw = self.get(start_id)
            ekind, eraw = self.get(stop_id)
            if ckind not in (OBJ, OWN):
                raise UnsupportedBytecode('typed tier: binary_slice container')
            is_list = root.type_is(container, list)
            is_tuple = root.type_is(container, tuple)
            is_str = root.type_is(container, str)
            self.guard(b.or_(is_list, b.or_(is_tuple, is_str)), pc, before)
            if ckind == OWN:
                # Releasing an owned container must not run arbitrary item destructors.
                shared = b.icmp_signed('!=', root.load(container, 0, root.i32), ir.Constant(root.i32, 1))
                self.guard(b.or_(is_str, shared), pc, before)
            size = root.load(container, 16)
            zero = root.const(0)

            def _slice_bound(bkind, bval, default_val, tag):
                if bkind == I64:
                    v = b.select(b.icmp_signed('<', bval, zero), b.add(bval, size), bval)
                elif bkind in (OBJ, OWN):
                    is_none = b.icmp_unsigned('==', bval, root.addr(None))
                    none_bb = b.append_basic_block('sl_%s_none_%d' % (tag, pc))
                    int_bb = b.append_basic_block('sl_%s_int_%d' % (tag, pc))
                    done_bb = b.append_basic_block('sl_%s_done_%d' % (tag, pc))
                    b.cbranch(is_none, none_bb, int_bb)
                    b.position_at_end(none_bb)
                    b.branch(done_bb)
                    b.position_at_end(int_bb)
                    iv = self.unbox_int_guarded(bval, pc, before)
                    adj = b.select(b.icmp_signed('<', iv, zero), b.add(iv, size), iv)
                    int_end = b.block
                    b.branch(done_bb)
                    b.position_at_end(done_bb)
                    v = b.phi(root.word)
                    v.add_incoming(default_val, none_bb)
                    v.add_incoming(adj, int_end)
                else:
                    raise UnsupportedBytecode('typed tier: binary_slice bound %s' % bkind)
                v = b.select(b.icmp_signed('<', v, zero), zero, v)
                v = b.select(b.icmp_signed('>', v, size), size, v)
                return v

            lo = _slice_bound(skind, sraw, zero, 'lo')
            hi = _slice_bound(ekind, eraw, size, 'hi')
            hi = b.select(b.icmp_signed('<', hi, lo), lo, hi)
            if pc in self.virtual_slice_calls:
                self.guard(b.or_(is_list, is_tuple), pc, before)
                if skind == OWN:
                    self.guard(root.safe_release(sraw), pc, before)
                if ekind == OWN:
                    self.guard(root.safe_release(eraw), pc, before)
                if skind == OWN:
                    root.decref(sraw)
                if ekind == OWN:
                    root.decref(eraw)
                out = [(VSEQ_SLICE, (container, lo, hi, is_list, ckind == OWN))]
            else:
                list_bb = b.append_basic_block('bsl_list_%d' % pc)
                other_bb = b.append_basic_block('bsl_other_%d' % pc)
                tup_bb = b.append_basic_block('bsl_tup_%d' % pc)
                str_bb = b.append_basic_block('bsl_str_%d' % pc)
                join_bb = b.append_basic_block('bsl_join_%d' % pc)
                b.cbranch(is_list, list_bb, other_bb).set_weights([100, 1])
                b.position_at_end(list_bb)
                r_list = root.call('PyList_GetSlice', root.p, [container, lo, hi])
                list_end = b.block
                b.branch(join_bb)
                b.position_at_end(other_bb)
                b.cbranch(is_tuple, tup_bb, str_bb)
                b.position_at_end(tup_bb)
                r_tup = root.call('PyTuple_GetSlice', root.p, [container, lo, hi])
                tup_end = b.block
                b.branch(join_bb)
                b.position_at_end(str_bb)
                r_str = root.call('PyUnicode_Substring', root.p, [container, lo, hi])
                str_end = b.block
                b.branch(join_bb)
                b.position_at_end(join_bb)
                sliced = b.phi(root.p)
                sliced.add_incoming(r_list, list_end)
                sliced.add_incoming(r_tup, tup_end)
                sliced.add_incoming(r_str, str_end)
                self.guard(b.icmp_unsigned('!=', sliced, ir.Constant(root.p, None)), pc, before)
                if ckind == OWN:
                    root.decref(container)
                if skind == OWN:
                    root.decref(sraw)
                if ekind == OWN:
                    root.decref(eraw)
                out = [(OWN, sliced)]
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
            if kind == VSEQ_SLICE_ITER:
                seq = self.iter_state[it_id][2]
                self.guard(root.safe_release(seq), pc, before)
                root.decref(seq)
            elif kind != VRANGE_ITER:
                if it_id not in self.iter_kind:
                    with b.if_then(root.type_is(it, type(iter({}.items())))):
                        self.guard(self.dict_item_iter_safe(it, closing=True), pc, before)
                root.decref(it)
        elif name == 'jump':
            if op.instruction.opname == 'JUMP_BACKWARD' and self.rewind is None:
                if root.progress is not None:
                    b.store(root.const(1), root.progress)
                exit_block = b.append_basic_block('events_%d' % pc)
                cont = b.append_basic_block('loop_%d' % pc)
                b.cbranch(root.events_pending(), exit_block, cont).set_weights([1, 10000])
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
        # Only frame-backed fast borrows have a lifetime across Python calls.
        if self.rewind is not None:
            self.exit_to(pc, before)
            return None
        if name == 'call_ex':
            # PyObject_Call requires a tuple. CPython's CALL_FUNCTION_EX
            # converts every other iterable, including tuple subclasses.
            # Exit before consuming any operands or invoking user code.
            kind, positional = self.get(args[2])
            if kind not in (OBJ, OWN):
                self.exit_to(pc, before)
                return None
            self.guard(root.type_is(positional, tuple), pc, before)
        prefix_kinds = {self.get(i)[0] for i in prefix}
        virtual = prefix_kinds.intersection((VSLICE, VSUB, VCOPY, VTUP, VNTUP, VOBJ))
        if not plan.generator and not virtual and self.guarded_builtin(op, before, args, prefix, prefix_kinds):
            if last:
                self.branch_edges(block)
                return None
            return prefix + res
        if virtual or (OBJ in prefix_kinds and any(
                self.get(i)[0] == OBJ and plan.alias.get(i, i) not in self.fast_borrows
                for i in prefix)):
            raise UnsupportedBytecode('typed tier: generic op cannot sync live stack values')
        self._block_nonneg_slots.clear()
        self._block_shadows.clear()
        # The frame keeps fast borrows alive. Other borrows need a new owner.
        operands = []      # (object pointer, release after?)
        for value_id in args:
            kind, value = self.get(value_id)
            if kind == OWN:
                operands.append((value, True))
            elif kind == OBJ and value_id in self.fast_borrows:
                operands.append((value, False))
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
        # The guard decides when Python needs the frame. Both paths own
        # exactly the same operands and perform exactly one C API operation.
        if safe is None:
            self.sync_out(pc, prefix)
        else:
            with b.if_then(b.not_(safe), likely=False):
                self.sync_out(pc, prefix)

        result, failed, kind, keep = self.c_api(op, operands)
        for (value, release), kept in zip(operands, keep):
            if release == 'maybe' and not kept:
                with b.if_then(b.icmp_unsigned('!=', value, ir.Constant(root.p, None))):
                    root.decref(value)
            elif release and not kept:
                root.decref(value)
        with b.if_then(failed, likely=False):
            if safe is not None:
                with b.if_then(safe):
                    # The fast path has not published its locals yet.
                    self.sync_out(pc, prefix)
            self.error_exit(pc, prefix)

        if kind is not None:
            self.vals[res[0]] = (kind, result)
            if name == 'load_attr' and len(res) == 2:
                self.vals[res[1]] = (MAYBE, self._method_self)
        if safe is None:
            self.sync_in(root.next_pc[pc], after)
        else:
            # Only the synchronized path can have changed iterator positions.
            fast_end = b.block
            saved = dict(self.iter_state)
            with b.if_then(b.not_(safe), likely=False):
                self.sync_in(root.next_pc[pc], after)
                slow_end = b.block
            for value_id, first in saved.items():
                second = self.iter_state[value_id]
                if first is second:
                    continue
                merged = []
                for x, y in zip(first, second):
                    if x is y:
                        merged.append(x)
                    else:
                        phi = b.phi(x.type)
                        phi.add_incoming(x, fast_end)
                        phi.add_incoming(y, slow_end)
                        merged.append(phi)
                self.iter_state[value_id] = merged
        if last:
            self.branch_edges(block)
            return None
        return after

    def guard_sequence(self, obj, exact, pc, before, *, iteration=False):
        """A length slot proves no facts about iteration, indexing or methods."""
        root, b = self.root, self.root.b
        with b.if_then(b.not_(exact), likely=False):
            inherited = root.call('rc_ir_frame_inherited_sequence_slot', root.i32,
                                  [obj, ir.Constant(root.i32, int(iteration))])
            self.guard(b.icmp_signed('!=', inherited, ir.Constant(root.i32, 0)), pc, before)

    def sequence_size(self, obj, kind, pc, before):
        """Checked len for both boxed and unboxed callers. Caller owns the release."""
        root, b = self.root, self.root.b
        if kind == OWN:
            self.guard(root.safe_release(obj), pc, before)
        is_set = b.or_(root.type_is(obj, set), root.type_is(obj, frozenset))
        exact = root.exact_type_in(obj, (list, tuple, str, bytes, bytearray, _ARRAY_TYPE, dict))
        if self.use_float_shadows:
            exact = b.or_(exact, root.type_is(obj, _ShadowFloatList))
        if self.use_int_shadows:
            exact = b.or_(exact, root.type_is(obj, _ShadowIntList))
        self.guard_sequence(obj, b.or_(exact, is_set), pc, before)
        offset = b.select(is_set, root.const(24), root.const(16))
        return b.load(b.bitcast(b.gep(obj, [offset]), root.word.as_pointer()))

    def guarded_builtin(self, op, before, args, prefix, prefix_kinds):
        """Lower callback-free builtin operations, resuming CPython on a guard miss."""
        root, b, plan = self.root, self.b, self.plan
        name, pc = op.name, op.offset
        feedback = plan.feedback.get(pc)
        res = [value.id for value in op.results]
        symbol = ARITH.get(op.attributes['oparg']) if name == 'binary' else None
        if symbol in _LONG_SLOTS and (symbol not in _DIVISION_SLOTS or res[0] in plan.bigint_vals):
            # Arbitrary precision, including augmented assignments. Exact
            # integers have no separate in-place behavior. Let the runtime
            # choose the result object even for multiplication by one.
            k0, v0 = self.get(args[0])
            k1, v1 = self.get(args[1])
            if k0 in (I64, OBJ, OWN) and k1 in (I64, OBJ, OWN):
                if k0 != I64:
                    self.guard(root.type_is(v0, int), pc, before)
                if k1 != I64:
                    self.guard(root.type_is(v1, int), pc, before)
                if symbol in _DIVISION_SLOTS:
                    # A nonzero single digit takes the callback-free path.
                    # Multi-digit division may check signals or call _pylong.
                    # Miss before boxing so the original operator can resume.
                    if k1 == I64:
                        self.digit_divisor(v1, pc, before)
                    else:
                        digits = b.lshr(root.load(v1, 16), root.const(3))
                        self.guard(b.icmp_unsigned('==', digits, root.const(1)), pc, before)

                def check_result(value, release=None):
                    with b.if_then(b.icmp_unsigned('==', value, ir.Constant(root.p, None)), likely=False):
                        if release is not None:
                            root.decref(release)
                        self.sync_out(pc, prefix)
                        self.error_exit(pc, prefix)

                o0 = root.box_int(v0) if k0 == I64 else v0
                if k0 == I64:
                    check_result(o0, v1 if k1 == OWN else None)
                o1 = root.box_int(v1) if k1 == I64 else v1
                if k1 == I64:
                    check_result(o1, o0 if k0 != OBJ else None)
                result = root.call('rc_ir_frame_' + _LONG_SLOTS[symbol], root.p, [o0, o1])
                if k0 != OBJ:
                    root.decref(o0)
                if k1 != OBJ:
                    root.decref(o1)
                check_result(result)
                self.vals[res[0]] = (OWN, result)
                return True
        if name == 'compare':
            # Exact integers support all six comparisons. Two object
            # operands can also inherit equality without invoking Python.
            oparg = op.attributes['oparg']
            which = oparg >> 5
            k0, v0 = self.get(args[0])
            k1, v1 = self.get(args[1])
            if 0 <= which <= 5 and k0 in (I64, OBJ, OWN) and k1 in (I64, OBJ, OWN):
                if which in (2, 3) and k0 != I64 and k1 != I64:
                    owned = int(k0 == OWN) + 2 * int(k1 == OWN)
                    ok = root.call('rc_ir_frame_simple_equality', root.i32,
                                   [v0, v1, ir.Constant(root.i32, owned)])
                    self.guard(b.icmp_signed('!=', ok, ir.Constant(root.i32, 0)), pc, before)
                else:
                    if k0 in (OBJ, OWN):
                        self.guard(root.type_is(v0, int), pc, before)
                    if k1 in (OBJ, OWN):
                        self.guard(root.type_is(v1, int), pc, before)
                o0 = root.box_int(v0) if k0 == I64 else v0
                o1 = root.box_int(v1) if k1 == I64 else v1
                if k0 == I64:
                    root.check_alloc(o0)
                if k1 == I64:
                    root.check_alloc(o1)
                cmp = root.call('PyObject_RichCompareBool', root.i32, [o0, o1, ir.Constant(root.i32, which)])
                if k0 in (I64, OWN):
                    root.decref(o0)
                if k1 in (I64, OWN):
                    root.decref(o1)
                # Even callback-free comparisons can fail the recursion check.
                with b.if_then(b.icmp_signed('<', cmp, ir.Constant(root.i32, 0)), likely=False):
                    self.sync_out(pc, prefix)
                    self.error_exit(pc, prefix)
                is_true = b.icmp_signed('>', cmp, ir.Constant(root.i32, 0))
                if oparg & 16:
                    self.vals[res[0]] = (BOOL, is_true)
                else:
                    bobj = b.select(is_true, root.addr(True), root.addr(False))
                    root.incref(bobj)
                    self.vals[res[0]] = (OWN, bobj)
                return True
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
        if name == 'load_attr' and res[0] in plan.list_method_loads and self.get(args[0])[0] in (OBJ, OWN):
            rkind, receiver = self.get(args[0])
            attribute = plan.list_method_loads[res[0]]
            # An earlier numeric store, even through an alias, may have
            # adopted the receiver. Its temporary buffer cannot be resized.
            # Restore before looking up the descriptor and drop all cached
            # buffer pointers since restoration applies to the entire arena.
            if attribute == 'append' and (self.use_int_shadows or self.use_float_shadows):
                adopted = b.or_(root.type_is(receiver, _ShadowIntList),
                                root.type_is(receiver, _ShadowFloatList))
                with b.if_then(adopted, likely=False):
                    root.restore_shadows()
                self._block_shadows.clear()
            self.guard(root.type_is(receiver, list), pc, before)
            self.vals[res[0]] = (OWN, self.type_descriptor(list, attribute, pc, before))
            if rkind == OBJ:
                root.incref(receiver)
            self.vals[res[1]] = (MAYBE, receiver)
            return True
        if name == 'load_attr' and res[0] in plan.dict_get_loads and self.get(args[0])[0] in (OBJ, OWN):
            rkind, receiver = self.get(args[0])
            self.guard(root.type_is(receiver, dict), pc, before)
            self.vals[res[0]] = (OWN, self.type_descriptor(dict, 'get', pc, before))
            if rkind == OBJ:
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
            size_val = self.sequence_size(value, kind, pc, before)
            result = root.box_int(size_val)
            if kind == OWN:
                root.decref(value)
            with b.if_then(b.icmp_unsigned('==', result, ir.Constant(root.p, None)), likely=False):
                self.sync_out(pc, prefix)
                self.error_exit(pc, prefix)
            self.vals[res[0]] = (OWN, result)
            return True
        if (len(args) == 4 and self.get(args[1])[0] == NULLK
                and plan.globals.get(args[0]) is isinstance
                and self.get(args[3])[0] in (OBJ, OWN)):
            ck, callee_obj = self.get(args[0])
            xk, xval = self.get(args[2])
            tk, cls_obj = self.get(args[3])
            if xk in (I64, F64, BOOL, VCHAR, OBJ, OWN):
                self.guard(b.icmp_unsigned('==', callee_obj, root.addr(isinstance)), pc, before)
                self.guard(root.type_is(cls_obj, type), pc, before)
                if tk == OWN:
                    self.guard(root.safe_release(cls_obj), pc, before)
                if xk == OWN:
                    self.guard(root.safe_release(xval), pc, before)
                if xk == I64:
                    x_tp = root.addr(int)
                elif xk == F64:
                    x_tp = root.addr(float)
                elif xk == BOOL:
                    x_tp = root.addr(bool)
                elif xk == VCHAR:
                    x_tp = root.addr(str)
                else:
                    x_tp = root.load(xval, 8, root.p)
                exact_hit = b.icmp_unsigned('==', x_tp, cls_obj)
                hit_bb = b.append_basic_block('isinst_hit_%d' % pc)
                sub_bb = b.append_basic_block('isinst_sub_%d' % pc)
                done_bb = b.append_basic_block('isinst_done_%d' % pc)
                b.cbranch(exact_hit, hit_bb, sub_bb).set_weights([10, 1])
                b.position_at_end(hit_bb)
                b.branch(done_bb)
                b.position_at_end(sub_bb)
                is_sub = b.icmp_signed('!=', root.call('PyType_IsSubtype', root.i32, [x_tp, cls_obj]),
                                       ir.Constant(root.i32, 0))
                sub_end = b.block
                b.branch(done_bb)
                b.position_at_end(done_bb)
                matched = b.phi(ir.IntType(1))
                matched.add_incoming(ir.Constant(ir.IntType(1), 1), hit_bb)
                matched.add_incoming(is_sub, sub_end)
                if xk == OWN:
                    root.decref(xval)
                if tk == OWN:
                    root.decref(cls_obj)
                if ck == OWN:
                    root.decref(callee_obj)
                bobj = b.select(matched, root.addr(True), root.addr(False))
                root.incref(bobj)
                self.vals[res[0]] = (OWN, bobj)
                return True
        if (args[0] in plan.dict_get_loads and len(args) in (3, 4)
                and feedback in ('CALL_METHOD_DESCRIPTOR_FAST', 'CALL_METHOD_DESCRIPTOR_O')
                and self.get(args[1])[0] == MAYBE and self.get(args[0])[0] == OWN):
            kk, kval = self.get(args[2])
            if kk in (I64, F64, BOOL, OBJ, OWN):
                dk, dval = self.get(args[3]) if len(args) == 4 else (None, None)
                if dk in (None, I64, F64, BOOL, OBJ, OWN):
                    callee, receiver = (self.get(a)[1] for a in args[:2])
                    null = ir.Constant(root.p, None)
                    self.guard(b.icmp_unsigned('!=', receiver, null), pc, before)
                    self.guard(root.type_is(receiver, dict), pc, before)
                    self.guard(root.type_is(callee, type(dict.get)), pc, before)
                    self.guard(b.icmp_unsigned('==', root.load(callee, 40), root.static_word(_DICT_GET_DEF)), pc, before)
                    self.guard(b.icmp_signed('!=', root.load(receiver, 0, root.i32), ir.Constant(root.i32, 1)), pc, before)
                    if kk == OWN:
                        self.guard(root.safe_release(kval), pc, before)
                    if dk == OWN:
                        self.guard(root.safe_release(dval), pc, before)
                    found = self._dict_lookup_ptr(receiver, args[2], pc, before)
                    hit_bb = b.append_basic_block('dget_hit_%d' % pc)
                    miss_bb = b.append_basic_block('dget_miss_%d' % pc)
                    done_bb = b.append_basic_block('dget_done_%d' % pc)
                    b.cbranch(b.icmp_unsigned('!=', found, null), hit_bb, miss_bb)
                    b.position_at_end(hit_bb)
                    root.incref(found)
                    if dk == OWN:
                        root.decref(dval)
                    hit_end = b.block
                    b.branch(done_bb)
                    b.position_at_end(miss_bb)
                    if dk is None:
                        miss_val = root.addr(None)
                        root.incref(miss_val)
                    elif dk == OWN:
                        miss_val = dval
                    elif dk == OBJ:
                        root.incref(dval)
                        miss_val = dval
                    elif dk == BOOL:
                        miss_val = b.select(dval, root.addr(True), root.addr(False))
                        root.incref(miss_val)
                    else:
                        miss_val = root.box(dk, dval)
                        root.check_alloc(miss_val)
                    miss_end = b.block
                    b.branch(done_bb)
                    b.position_at_end(done_bb)
                    out_obj = b.phi(root.p)
                    out_obj.add_incoming(found, hit_end)
                    out_obj.add_incoming(miss_val, miss_end)
                    if kk == OWN:
                        root.decref(kval)
                    root.decref(receiver)
                    root.decref(callee)
                    self.vals[res[0]] = (OWN, out_obj)
                    return True
        # A borrowed stack value may refer to an item in the list being mutated.
        if OBJ in prefix_kinds:
            return False
        method = plan.list_method_loads.get(args[0])
        valid = ((method == 'pop' and len(args) == 2 and feedback == 'CALL_METHOD_DESCRIPTOR_FAST')
                 or (method == 'append' and len(args) == 3 and feedback == 'CALL_LIST_APPEND')
                 or (method == 'extend' and len(args) == 3 and feedback == 'CALL_METHOD_DESCRIPTOR_O'))
        if not valid or self.get(args[1])[0] != MAYBE or self.get(args[0])[0] != OWN:
            return False
        if method == 'extend' and self.get(args[2])[0] not in (OBJ, OWN):
            return False
        if method == 'append' and self.get(args[2])[0] not in (OBJ, OWN, I64, F64):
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
        elif method == 'extend':
            kind, value = self.get(args[2])
            self.guard(root.type_is(value, list), pc, before)
            rsize = root.load(receiver, 16)
            status = root.call('PyList_SetSlice', root.i32, [receiver, rsize, rsize, value])
            with b.if_then(b.icmp_signed('<', status, ir.Constant(root.i32, 0)), likely=False):
                self.sync_out(pc, prefix)
                if kind == OWN:
                    root.decref(value)
                root.decref(receiver)
                root.decref(callee)
                self.error_exit(pc, prefix)
            if kind == OWN:
                # PyList_SetSlice incref'd every item into receiver, so freeing value runs no item __del__.
                root.decref(value)
            result = root.addr(None)
        else:
            kind, value = self.get(args[2])
            # Box only after all guards. The fast store steals this reference,
            # while PyList_Append takes its own on the resize path.
            if kind in (I64, F64):
                value = (root.box_int(value) if kind == I64
                         else root.call('PyFloat_FromDouble', root.p, [value]))
                with b.if_then(b.icmp_unsigned('==', value, null), likely=False):
                    self.sync_out(pc, prefix)
                    root.decref(receiver)
                    root.decref(callee)
                    self.error_exit(pc, prefix)
                kind = OWN
            size = root.load(receiver, 16)
            allocated = root.load(receiver, 32)
            fast_app = b.append_basic_block('app_fast_%d' % pc)
            slow_app = b.append_basic_block('app_slow_%d' % pc)
            done_app = b.append_basic_block('app_done_%d' % pc)
            b.cbranch(b.icmp_signed('<', size, allocated), fast_app, slow_app).set_weights([20, 1])
            b.position_at_end(fast_app)
            items = b.bitcast(root.load(receiver, 24, root.p), root.p.as_pointer())
            b.store(value, b.gep(items, [size]))
            b.store(b.add(size, root.const(1)), root.field(receiver, 16, root.word))
            if kind == OBJ:
                root.incref(value)
            b.branch(done_app)
            b.position_at_end(slow_app)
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
            b.branch(done_app)
            b.position_at_end(done_app)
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

    def type_descriptor(self, cls, attribute, pc, before):
        """Return an owned exact-builtin method descriptor, caching its immutable lookup per entry."""
        root, b = self.root, self.b
        key = (cls, attribute)
        cache = self.list_descriptors.get(key)
        null = ir.Constant(root.p, None)
        if cache is None:
            cache = root.entry_alloca(root.p)
            root.null_at_entry.append(cache)
            self.list_descriptors[key] = cache
        descriptor = b.load(cache)
        cached = b.block
        miss = b.append_basic_block('type_method_lookup')
        done = b.append_basic_block('type_method_known')
        b.cbranch(b.icmp_unsigned('==', descriptor, null), miss, done).set_weights([1, 100])
        b.position_at_end(miss)
        found = root.call('_PyType_Lookup', root.p, [root.addr(cls), root.addr(attribute)])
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

    def list_descriptor(self, attribute, pc, before):
        return self.type_descriptor(list, attribute, pc, before)

    def sync_free(self, op, operands, arg_ids):
        """i1: this op calls no Python code and releases nothing with a finalizer, so it
        can run without syncing the frame. None when it never qualifies."""
        root, b = self.root, self.root.b
        name, arg = op.name, op.attributes.get('oparg')
        objs = [value for value, _ in operands]
        true = ir.Constant(ir.IntType(1), 1)

        exact, all_exact = root.exact_type_in, root.all_exact
        # Include the callable. Even if its receiver survives, dropping the
        # last bound method reference can invoke a weakref callback.
        owned_ok = true
        for value_id, (value, _) in zip(arg_ids, operands):
            if self.get(value_id)[0] == MAYBE:
                null = ir.Constant(root.p, None)
                is_null = b.icmp_unsigned('==', value, null)
                owned_ok = b.and_(owned_ok, b.or_(is_null, root.safe_release(b.select(is_null, root.addr(None), value))))
                continue
            if self.get(value_id)[0] != OWN:
                continue
            owned_ok = b.and_(owned_ok, root.safe_release(value))   # finalizer-free release only
        def scalar_or_pair(obj):
            is_sc = exact(obj, (int, str, float, bool))
            chk_tup = b.append_basic_block('sf_pair_chk')
            done_sp = b.append_basic_block('sf_pair_done')
            origin = b.block
            b.cbranch(is_sc, done_sp, chk_tup)
            b.position_at_end(chk_tup)
            is_pair = b.and_(root.type_is(obj, tuple),
                             b.icmp_unsigned('==', root.load(obj, 16), root.const(2)))
            chk_items = b.append_basic_block('sf_pair_items')
            b.cbranch(is_pair, chk_items, done_sp)
            b.position_at_end(chk_items)
            i0 = root.load(obj, 32, root.p)
            i1 = root.load(obj, 40, root.p)
            items_ok = b.and_(exact(i0, (int, str, float, bool)), exact(i1, (int, str, float, bool)))
            items_end = b.block
            b.branch(done_sp)
            b.position_at_end(done_sp)
            sp = b.phi(ir.IntType(1))
            sp.add_incoming(true, origin)
            sp.add_incoming(ir.Constant(ir.IntType(1), 0), chk_tup)
            sp.add_incoming(items_ok, items_end)
            return sp

        if name in ('build_tuple', 'build_list'):
            return true
        if name in ('binary', 'compare'):
            if name == 'binary' and arg == SUBSCR:
                # Never probe a defaultdict to decide whether its factory
                # can run. Even a successful probe can call a key's __eq__.
                sequence = b.and_(exact(objs[0], (str, tuple, bytes, list)), root.type_is(objs[1], int))
                safe = root.generic_lookup_safe(objs[0], scalar_or_pair(objs[1]), sequence)
                return b.and_(owned_ok, safe)
            return b.and_(owned_ok, all_exact(objs[:2], (int, float, str, bool, bytes)))
        if name == 'to_bool':
            return b.and_(owned_ok, exact(objs[0], _SCALARS + (list, tuple, dict, set, frozenset)))
        if name == 'contains':
            # Generic set lookup may compare arbitrary resident objects.
            text = b.and_(root.type_is(objs[1], str), root.type_is(objs[0], str))
            safe = root.generic_lookup_safe(objs[1], scalar_or_pair(objs[0]), text)
            return b.and_(owned_ok, safe)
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
            dict_type = b.or_(root.type_is(container, dict), root.is_defaultdict(container))
            ok = b.and_(dict_type, exact(key, (int, str, float, bool)))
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
        if name != 'call':
            return None

        # All arguments are strong references here. Only the arity affects
        # this helper's signature. Keep site-specific release proofs above.
        def emit(b, objs):
            callee, self_or_null = objs[0], objs[1]
            rest = objs[2:]

            def method_args_ok(receiver):
                result = all_exact(rest, _SCALARS + (list, tuple))
                if not rest:
                    return result
                key_ok = b.and_(result, exact(rest[0], _SCALARS))
                return root.generic_lookup_safe(receiver, key_ok, result)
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
            # Decode the two object layouts separately. Only calls with a
            # real receiver may enter the common method and argument checks.
            check_method = b.append_basic_block('call_method')
            b.position_at_end(method_block)
            bound_def = root.load(callee, 16, root.p)
            bound_self = root.load(callee, 24, root.p)
            present = b.icmp_unsigned('!=', bound_self, ir.Constant(root.p, None))
            b.cbranch(b.and_(no_self, present), check_method, done)
            incoming.append((false, method_block))
            b.position_at_end(descr_block)
            descr_def = root.load(callee, 40, root.p)
            b.cbranch(no_self, done, check_method)
            incoming.append((false, descr_block))
            b.position_at_end(check_method)
            receiver = b.phi(root.p)
            receiver.add_incoming(bound_self, method_block)
            receiver.add_incoming(self_or_null, descr_block)
            definition = b.phi(root.p)
            definition.add_incoming(bound_def, method_block)
            definition.add_incoming(descr_def, descr_block)
            known_block = b.append_basic_block('call_method_known')
            dispatch = b.switch(root.switch_address(b.ptrtoint(definition, root.word)), done)
            incoming.append((false, check_method))
            for address in _SAFE_METHOD_DEFS:
                dispatch.add_case(root.switch_offset(address), known_block)
            b.position_at_end(known_block)
            known = exact(receiver, tuple(_SAFE_METHODS))
            incoming.append((b.and_(known, method_args_ok(receiver)), b.block))
            b.branch(done)
            b.position_at_end(done)
            safe = b.phi(i1)
            for value, block in incoming:
                safe.add_incoming(value, block)
            b.ret(safe)

        safe = root._frame_helper('typed_callable_%d' % (len(objs) - 2),
                                  ir.IntType(1), objs, emit, inline_once=True)
        return b.and_(owned_ok, safe)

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
                    objects = b.add(objects, b.zext(self.is_bound(slot), root.word))
                elif slot in self.dirty:
                    boxed = b.add(boxed, b.zext(self.is_dirty(slot), root.word))
            fnty = ir.FunctionType(ir.VoidType(), [root.word] * 3)
            root.trace_callback('sync', _SYNC_TRACE_ADDRESS, fnty, [root.const(pc), boxed, objects])
        root.restore_shadows()
        for value_id in live:
            if value_id in self.iter_state and self.get(value_id)[0] == OWN:
                self.write_state(self.iter_kind[value_id], self.get(value_id)[1], self.iter_state[value_id])
        self.publish_frame()
        own_mask = 0
        for slot, (kind, storage, flag) in self.slots.items():
            if kind == OWN:
                if flag is not None:
                    b.store(ir.Constant(ir.IntType(1), 0), flag)        # the frame owns it now
                else:
                    own_mask |= 1 << slot
            elif slot in self.dirty and self.dirty[slot] is not None:
                b.store(ir.Constant(ir.IntType(1), 0), self.dirty[slot])
        if own_mask:
            b.store(b.and_(b.load(self.bound_mask), root.const(((1 << 64) - 1) ^ own_mask)), self.bound_mask)
        b.store(root.const(0), self.dirty_mask)
        b.store(root.stack_base, b.bitcast(b.gep(root.frame, [root.const(root.layout['stackpointer_offset'])]),
                                           root.word.as_pointer().as_pointer()))
        b.store(b.gep(root.addr(self.code), [root.const(root.layout['code_data_offset'] + pc)]),
                root.field(root.frame, root.layout['instrptr_offset'], root.p))

    def sync_in(self, next_pc, after):
        """Python code may have changed anything: observers, locals (via f_locals), globals,
        iterator positions. Re-check and reload; anything unexpected leaves at next_pc."""
        root, b = self.root, self.root.b
        # Until load_frame finishes its checks the frame owns the locals.
        # All failures resume at the same PC with the same operand stack.
        failed = b.append_basic_block('reload_exit_%d' % next_pc)
        self.reload_frame(failed)
        with b.goto_block(failed):
            self.exit_to(next_pc, after)
        for value_id in after:
            if value_id in self.iter_state and self.get(value_id)[0] == OWN:
                self.iter_state[value_id] = self.load_state(self.iter_kind[value_id], self.get(value_id)[1])
        for cache in self.global_cache.values():
            b.store(ir.Constant(root.p, None), cache)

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
                self.set_dirty(slot, True)
            if vkind == F64:
                b.store(ir.Constant(ir.IntType(1), 1), isf); b.store(v, fval)
            elif vkind == I64:
                b.store(ir.Constant(ir.IntType(1), 0), isf); b.store(v, ival)
            elif vkind == NUM:
                for s, x in zip(storage, v):
                    b.store(x, s)
            else:
                raise UnsupportedBytecode('typed tier: object stored to a number local')
        elif kind == VSTR:
            vkind, v = self.get(value_id)
            if vkind != VSTR:
                raise UnsupportedBytecode('typed tier: non-vstr stored to vstr local')
            if slot in self.dirty:
                self.set_dirty(slot, True)
            for s, x in zip(storage, v):
                b.store(x, s)
        elif kind == VCOMPLEX:
            vkind, v = self.get(value_id)
            if vkind != VCOMPLEX:
                raise UnsupportedBytecode('typed tier: non-vcomplex stored to vcomplex local')
            if slot in self.dirty:
                self.set_dirty(slot, True)
            for s, x in zip(storage, v):
                b.store(x, s)
        elif kind == VNTUP:
            vkind, v = self.get(value_id)
            if vkind != VNTUP:
                raise UnsupportedBytecode('typed tier: non-vntup stored to vntup local')
            if slot in self.dirty:
                self.set_dirty(slot, True)
            for s, (_ek, ex) in zip(storage, v):
                b.store(ex, s)
        elif kind == VOBJ:
            vkind, v = self.get(value_id)
            if vkind != VOBJ:
                raise UnsupportedBytecode('typed tier: non-vobj stored to vobj local')
            if slot in self.dirty:
                self.set_dirty(slot, True)
            for s, (_ek, ex) in zip(storage, v[1]):
                b.store(ex, s)
        elif kind == OWN and self.frame_backed and self.get(value_id)[0] in (OBJ, NULLK, F64, I64, NUM, BOOL, VCHAR, VSTR, VCOMPLEX, VNTUP, VOBJ):
            vkind, value = self.get(value_id)
            old = b.load(storage)
            was_set = self.is_bound(slot)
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
            was_set = self.is_bound(slot)
            self.guard(self.release_ok(was_set, old), pc, before)
            present = b.icmp_unsigned('!=', value, ir.Constant(root.p, None))
            b.store(value, storage)
            with b.if_then(was_set):
                root.decref(old)
            self.set_bound(slot, present)
            return
        elif kind == OWN and self.get(value_id)[0] == VCOPY:
            self.store_copy(slot, storage, self.is_bound(slot), self.get(value_id)[1], pc, before)
            self.set_bound(slot, True)
            return
        elif kind == OWN:
            vkind, value = self.get(value_id)
            if vkind != OWN:
                raise UnsupportedBytecode('typed tier: owned local needs an owned value')
            # STORE_FAST releases the old value: only when that cannot run Python code.
            old = b.load(storage)
            was_set = self.is_bound(slot)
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
                     self.as_i64(value_id, pc, before) if kind == I64 else
                     source if kind == VCHAR and source_kind == VCHAR else self.as_obj(value_id))
            b.store(value, storage)
            if source_kind == OWN:
                root.decref(source)
        self.set_bound(slot, True)
        if slot in self.dirty:
            self.set_dirty(slot, True)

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
        if self.self_rec is not None and key in self.plan.self_rec_globals:
            return root.addr(self.plan.function)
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
        fb = self.plan.feedback.get(pc, '')
        slow_miss = b.append_basic_block('global_slow_%d' % pc)
        ic_res = _attr_ic.emit_global_load_ic(self, pc, fb, g, bi, slow_miss)
        if ic_res is not None:
            ic_val, ic_hit_bb = ic_res
            b.store(ic_val, cache)
            b.branch(done)
        else:
            b.branch(slow_miss)
        b.position_at_end(slow_miss)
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
        if ic_res is not None:
            result.add_incoming(ic_val, ic_hit_bb)
        result.add_incoming(value, miss_end)
        return result

    def call(self, op, pc, before, args):
        root, b, plan = self.root, self.root.b, self.plan
        detail = plan.calls[pc]
        if detail[0] == 'complex':
            callee = self.as_obj(args[0])
            self.guard(b.icmp_unsigned('==', callee, root.addr(complex)), pc, before)
            z0 = ir.Constant(root.dbl, 0.0)
            re = self.as_f64(args[2], pc, before) if len(args) >= 3 else z0
            im = self.as_f64(args[3], pc, before) if len(args) >= 4 else z0
            return (VCOMPLEX, (re, im))
        if detail[0] == 'vstr_op':
            _, _, mname, descr_obj, is_bytes = detail
            callee = self.as_obj(args[0])
            self.guard(b.icmp_unsigned('==', callee, root.addr(descr_obj)), pc, before)
            _KEEP.append(descr_obj)
            vv = _vstr.as_vstr(self, args[1], pc, before, VSTR, expect_bytes=is_bytes)
            if mname in ('lower', 'upper'):
                return (VSTR, _vstr.emit_vstr_case(self, vv, mname))
            return (VSTR, _vstr.emit_vstr_strip(self, vv, mname, pc))
        if detail[0] == 'vstr_pred':
            _, _, mname, descr_obj, is_bytes = detail
            callee = self.as_obj(args[0])
            self.guard(b.icmp_unsigned('==', callee, root.addr(descr_obj)), pc, before)
            _KEEP.append(descr_obj)
            vv = _vstr.as_vstr(self, args[1], pc, before, VSTR, expect_bytes=is_bytes)
            return (BOOL, _vstr.emit_vstr_starts_ends(self, vv, args[2], mname == 'endswith', pc, before, VSTR))
        if detail[0] == 'vstr_scan':
            _, _, mname, descr_obj, is_bytes = detail
            callee = self.as_obj(args[0])
            self.guard(b.icmp_unsigned('==', callee, root.addr(descr_obj)), pc, before)
            _KEEP.append(descr_obj)
            vv = _vstr.as_vstr(self, args[1], pc, before, VSTR, expect_bytes=is_bytes)
            if mname == 'find':
                return (I64, _vstr.emit_vstr_find(self, vv, args[2], pc, before, VSTR))
            return (I64, _vstr.emit_vstr_count(self, vv, args[2], pc, before, VSTR))
        if detail[0] == 'c_method':
            _, res_id, descr_obj, d_type, ml_flags = detail
            return _attr_ic.emit_c_method_call(
                self, pc, before, args, descr_obj, d_type, ml_flags,
                plan.values[res_id],
                {'OBJ': OBJ, 'OWN': OWN, 'F64': F64, 'I64': I64, 'BOOL': BOOL, 'VCHAR': VCHAR, 'NUM': NUM},
                _KEEP,
            )
        if detail[0] == 'type1':
            return _attr_ic.emit_type1_call(
                self, pc, before, args,
                {'OWN': OWN, 'F64': F64, 'I64': I64, 'BOOL': BOOL, 'VCHAR': VCHAR},
            )
        if detail[0] == 'isinstance':
            return _attr_ic.emit_isinstance_call(
                self, pc, before, args,
                {'OWN': OWN, 'F64': F64, 'I64': I64, 'BOOL': BOOL, 'VCHAR': VCHAR},
            )
        if detail[0] == 'safe_builtin':
            _, res_id, fn_obj, accepted = detail
            return _attr_ic.emit_safe_builtin_call(
                self, pc, before, args, fn_obj, accepted, plan.values[res_id],
                {'OWN': OWN, 'F64': F64, 'I64': I64, 'BOOL': BOOL, 'VCHAR': VCHAR, 'NUM': NUM},
                _KEEP,
            )
        callee = self.as_obj(args[0])
        if detail[0] == 'method':
            method = detail[2]
            unboxed_i64 = (method == 'pop' and pc in plan.int_sites)
            # Bound list method created by load_attr: same C method def, exact list receiver.
            sample = getattr([], method)
            ml = ctypes.c_void_p.from_address(id(sample) + 16).value
            self.guard(root.type_is(callee, type(sample)), pc, before)
            self.guard(b.icmp_unsigned('==', root.load(callee, 16), root.static_word(ml)), pc, before)
            for value_id in args[2:]:
                kind, value = self.get(value_id)
                if kind == OWN:
                    self.guard(root.safe_release(value), pc, before)
            receiver = root.load(callee, 24, root.p)
            is_shadow = root.type_is(receiver, _ShadowIntList)
            shadow_block = b.append_basic_block('method_shadow_%d' % pc)
            plain_block = b.append_basic_block('method_plain_%d' % pc)
            b.cbranch(is_shadow, shadow_block, plain_block).set_weights([1000, 1])
            b.position_at_end(shadow_block)
            shadow_result = self.shadow_list_method(method, receiver, args[2:], pc, before, unboxed=unboxed_i64)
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
                if not self.is_nonneg(args[2]):
                    index = b.select(b.icmp_signed('<', index, root.const(0)), b.add(index, size), index)
                self.guard(b.and_(ok, b.icmp_unsigned('<', index, size)), pc, before)   # IndexError -> interpreter
                if unboxed_i64:
                    # Validate compact int BEFORE mutating receiver so a deopt never pops twice.
                    items = b.bitcast(root.load(receiver, 24, root.p), root.p.as_pointer())
                    peek_val, peek_ok = root.unbox_int(b.load(b.gep(items, [index])))
                    self.guard(peek_ok, pc, before)
            native_value = self.native_list_method(method, receiver, args[2:], pc, before,
                                                   boxed_value=parts[-1][0] if parts else None)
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
            if unboxed_i64:
                root.check_alloc(plain_result)
                root.decref(plain_result)
                plain_out = peek_val
            else:
                plain_out = plain_result
            plain_end = b.block
            b.branch(after)
            b.position_at_end(after)
            result = b.phi(root.word if unboxed_i64 else root.p)
            result.add_incoming(shadow_result, shadow_end)
            result.add_incoming(plain_out, plain_end)
            for value_id in args[2:]:
                kind, value = self.get(value_id)
                if kind == OWN:
                    root.decref(value)
            if unboxed_i64:
                return (I64, result)
            root.check_alloc(result)
            return (OWN, result)
        if detail[0] == 'len':
            self.guard(b.icmp_unsigned('==', callee, root.addr(len)), pc, before)
            akind, obj = self.get(args[2])
            if akind == VSTR:
                return (I64, obj[1])
            size = self.sequence_size(obj, akind, pc, before)
            if akind == OWN:
                root.decref(obj)
            return (I64, size)
        if detail[0] == 'ord':
            self.guard(b.icmp_unsigned('==', callee, root.addr(ord)), pc, before)
            akind, obj = self.get(args[2])
            if akind == VCHAR:
                return (I64, obj)
            self.guard(root.type_is(obj, str), pc, before)
            self.guard(b.icmp_unsigned('==', root.load(obj, 16), root.const(1)), pc, before)
            # Compact ASCII string: state bits 5 (compact) & 6 (ascii) both set -> byte at offset 40.
            state = root.load(obj, 32, root.i32)
            self.guard(b.icmp_unsigned('==', b.and_(state, ir.Constant(root.i32, 0x60)), ir.Constant(root.i32, 0x60)), pc, before)
            codepoint = b.zext(root.load(obj, 40, ir.IntType(8)), root.word)
            if akind == OWN:
                root.decref(obj)
            return (I64, codepoint)
        if detail[0] == 'float_is_integer':
            x = self.as_f64(args[1], pc, before)
            finite = b.fcmp_ordered('<', root.fabs(x), ir.Constant(root.dbl, float('inf')))
            trunc_fn = b.module.declare_intrinsic('llvm.trunc', [root.dbl])
            return (BOOL, b.and_(finite, b.fcmp_ordered('==', b.call(trunc_fn, [x]), x)))
        if detail[0] == 'sqrt':
            self.guard(b.icmp_unsigned('==', callee, root.addr(_math.sqrt)), pc, before)
            x = self.as_f64(args[2], pc, before)
            # Negative values raise ValueError in CPython; >= 0.0, -0.0, +inf, NaN match IEEE sqrtsd.
            self.guard(b.fcmp_unordered('>=', x, ir.Constant(root.dbl, 0.0)), pc, before)
            sqrt_fn = b.module.declare_intrinsic('llvm.sqrt', [root.dbl])
            return (F64, b.call(sqrt_fn, [x]))
        if detail[0] == 'isqrt':
            self.guard(b.icmp_unsigned('==', callee, root.addr(_math.isqrt)), pc, before)
            n = self.as_i64(args[2], pc, before)
            self.guard(b.icmp_unsigned('<', n, root.const(1 << 52)), pc, before)
            sqrt_fn = b.module.declare_intrinsic('llvm.sqrt', [root.dbl])
            r = b.fptosi(b.call(sqrt_fn, [b.sitofp(n, root.dbl)]), root.word)
            r = b.select(b.icmp_signed('>', b.mul(r, r), n), b.sub(r, root.const(1)), r)
            rp1 = b.add(r, root.const(1))
            r = b.select(b.icmp_signed('<=', b.mul(rp1, rp1), n), rp1, r)
            return (I64, r)
        if detail[0] == 'math1':
            target, mname = detail[2], detail[3]
            self.guard(b.icmp_unsigned('==', callee, root.addr(target)), pc, before)
            x = self.as_f64(args[2], pc, before)
            if mname == 'fabs':
                return (F64, root.fabs(x))
            finite = lambda v: b.fcmp_ordered('<', root.fabs(v), ir.Constant(root.dbl, float('inf')))
            if mname == 'log':
                xbits = b.bitcast(x, root.word)
                self.guard(b.icmp_unsigned('<', b.sub(xbits, root.const(1)), root.const(0x7fefffffffffffff)), pc, before)
            else:
                self.guard(finite(x), pc, before)
            cname = 'rc_typed_' + mname
            result = root.call(cname, root.dbl, [x])
            b.module.globals[cname].attributes.add('readnone')
            b.module.globals[cname].attributes.add('nounwind')
            if mname == 'exp':
                self.guard(finite(result), pc, before)
            return (F64, result)
        if detail[0] == 'math2':
            target, mname = detail[2], detail[3]
            self.guard(b.icmp_unsigned('==', callee, root.addr(target)), pc, before)
            y = self.as_f64(args[2], pc, before)
            x = self.as_f64(args[3], pc, before)
            finite = lambda v: b.fcmp_ordered('<', root.fabs(v), ir.Constant(root.dbl, float('inf')))
            self.guard(b.and_(finite(y), finite(x)), pc, before)
            cname = 'rc_typed_' + mname
            result = root.call(cname, root.dbl, [y, x])
            b.module.globals[cname].attributes.add('readnone')
            b.module.globals[cname].attributes.add('nounwind')
            return (F64, result)
        if detail[0] == 'math_i64':
            target = detail[2]
            self.guard(b.icmp_unsigned('==', callee, root.addr(target)), pc, before)
            akind, aval = self.get(args[2])
            if akind == I64:
                return (I64, aval)
            x = self.as_f64(args[2], pc, before)
            if target is _math.floor:
                x = b.call(b.module.declare_intrinsic('llvm.floor', [root.dbl]), [x])
            elif target is _math.ceil:
                x = b.call(b.module.declare_intrinsic('llvm.ceil', [root.dbl]), [x])
            lo = b.fcmp_ordered('>=', x, ir.Constant(root.dbl, -9223372036854775808.0))
            hi = b.fcmp_ordered('<', x, ir.Constant(root.dbl, 9223372036854775808.0))
            self.guard(b.and_(lo, hi), pc, before)
            return (I64, b.fptosi(x, root.word))
        if detail[0] == 'float':
            self.guard(b.icmp_unsigned('==', callee, root.addr(float)), pc, before)
            return (F64, self.as_f64(args[2], pc, before))
        if detail[0] == 'vobj_new':
            cls = detail[2]
            self.guard(b.icmp_unsigned('==', callee, root.addr(cls)), pc, before)
            return (VOBJ, (cls, tuple(self.get(a) for a in args[2:])))
        if detail[0] == 'int':
            self.guard(b.icmp_unsigned('==', callee, root.addr(int)), pc, before)
            akind, aval = self.get(args[2])
            if akind == I64:
                return (I64, aval)
            x = self.as_f64(args[2], pc, before)
            lo = b.fcmp_ordered('>=', x, ir.Constant(root.dbl, -9223372036854775808.0))
            hi = b.fcmp_ordered('<', x, ir.Constant(root.dbl, 9223372036854775808.0))
            self.guard(b.and_(lo, hi), pc, before)
            return (I64, b.fptosi(x, root.word))
        if detail[0] == 'abs':
            self.guard(b.icmp_unsigned('==', callee, root.addr(abs)), pc, before)
            kind = detail[2]
            if kind == F64:
                return (F64, root.fabs(self.as_f64(args[2], pc, before)))
            x = self.as_i64(args[2], pc, before)
            self.guard(b.icmp_signed('!=', x, root.const(-(1 << 63))), pc, before)
            return (I64, b.select(b.icmp_signed('<', x, root.const(0)), b.sub(root.const(0), x), x))
        if detail[0] == 'minmax':
            target, kind = detail[2], detail[3]
            self.guard(b.icmp_unsigned('==', callee, root.addr(target)), pc, before)
            pred = '<' if target is min else '>'
            if kind == F64:
                vals = [self.as_f64(v, pc, before) for v in args[2:]]
                best = vals[0]
                for v in vals[1:]:
                    best = b.select(b.fcmp_ordered(pred, v, best), v, best)
                return (F64, best)
            vals = [self.as_i64(v, pc, before) for v in args[2:]]
            best = vals[0]
            for v in vals[1:]:
                best = b.select(b.icmp_signed(pred, v, best), v, best)
            return (I64, best)
        if detail[0] == 'list':
            self.guard(b.icmp_unsigned('==', callee, root.addr(list)), pc, before)
            source_kind, source = self.get(args[2])
            ok = b.or_(b.or_(root.type_is(source, range), root.type_is(source, list)), root.type_is(source, tuple))
            self.guard(ok, pc, before)
            if source_kind == OWN:
                self.guard(root.safe_release(source), pc, before)
            result = root.call('PySequence_List', root.p, [source])
            self.guard(b.icmp_unsigned('!=', result, ir.Constant(root.p, None)), pc, before)
            if source_kind == OWN:
                root.decref(source)
            return (OWN, result)
        if detail[0] == 'range' and pc in getattr(self, 'virtual_range_calls', ()):
            self.guard(b.icmp_unsigned('==', callee, root.addr(range)), pc, before)
            lt, _ = self.range_offsets()
            lo_long = root.const(-(1 << (lt.width - 1)))
            hi_long = root.const((1 << (lt.width - 1)) - 1)
            rvals = []
            for vid in args[2:]:
                v = self.as_i64(vid, pc, before)
                self.guard(b.and_(b.icmp_signed('>=', v, lo_long), b.icmp_signed('<=', v, hi_long)), pc, before)
                rvals.append(v)
            if len(rvals) == 1:
                start = root.const(0)
                stop = rvals[0]
                step = root.const(1)
                length = stop if self.is_nonneg(args[2]) else b.select(b.icmp_signed('>', stop, root.const(0)), stop, root.const(0))
            elif len(rvals) == 2:
                start, stop = rvals
                step = root.const(1)
                diff = b.sub(stop, start)
                length = b.select(b.icmp_signed('>', diff, root.const(0)), diff, root.const(0))
                self.guard(b.icmp_signed('<=', length, hi_long), pc, before)
            else:
                start, stop, step = rvals
                self.guard(b.icmp_signed('!=', step, root.const(0)), pc, before)
                pos = b.icmp_signed('>', step, root.const(0))
                diff = b.select(pos, b.sub(stop, start), b.sub(start, stop))
                abs_step = b.select(pos, step, b.sub(root.const(0), step))
                has = b.icmp_signed('>', diff, root.const(0))
                numer = b.select(has, b.sub(diff, root.const(1)), root.const(0))
                length = b.select(has, b.add(b.udiv(numer, abs_step), root.const(1)), root.const(0))
                self.guard(b.icmp_signed('<=', length, hi_long), pc, before)
            for vid in args[2:]:
                kind, value = self.get(vid)
                if kind == OWN:
                    root.decref(value)
            return (VRANGE, (start, length, step))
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
            for value_id in args[2:]:
                kind, value = self.get(value_id)
                if kind == OWN:
                    root.decref(value)
            return (OWN, result)
        if detail[0] in ('range', 'enumerate'):
            target = range if detail[0] == 'range' else enumerate
            self.guard(b.icmp_unsigned('==', callee, root.addr(target)), pc, before)
            akind, a = self.get(args[2])
            owned = False
            if akind == I64:
                a = root.call('PyLong_FromLongLong', root.p, [a]); owned = True
                self.guard(b.icmp_unsigned('!=', a, ir.Constant(root.p, None)), pc, before)
            elif akind in (OBJ, OWN):
                if target is range:
                    self.guard(root.type_is(a, int), pc, before)        # no __index__ call; exact int is safe to decref
                else:
                    self.guard(b.or_(root.type_is(a, list), root.type_is(a, tuple)), pc, before)
                    if akind == OWN:
                        self.guard(root.safe_release(a), pc, before)
            else:
                raise UnsupportedBytecode('typed tier: %s argument kind' % detail[0])
            argv = root.entry_alloca(root.p)
            b.store(a, argv)
            result = root.call('PyObject_Vectorcall', root.p, [root.addr(target), argv, root.const(1), ir.Constant(root.p, None)])
            if owned:
                root.decref(a)
            self.guard(b.icmp_unsigned('!=', result, ir.Constant(root.p, None)), pc, before)
            if akind == OWN:
                root.decref(a)
            return (OWN, result)
        if detail[0] == 'inline_method':
            _, _, sub, function, _, _ = detail
            same = b.icmp_unsigned('==', callee, root.addr(function))
            self.guard(same, pc, before)
            code_ok = b.icmp_unsigned('==', root.load(callee, FUNC_CODE, root.p), root.addr(sub.code))
            self.guard(code_ok, pc, before)
            _KEEP.append(function)
            self_kind, self_val = self.get(args[1])
            if self_kind == OWN:
                self.guard(root.safe_release(self_val), pc, before)
            callee_args = {0: (OBJ, self_val)}
            for idx, value_id in enumerate(args[2:], start=1):
                kind = sub.locals.get(idx, OBJ)
                if kind == F64:
                    callee_args[idx] = (F64, self.as_f64(value_id, pc, before, ints=False))
                elif kind == I64:
                    callee_args[idx] = (I64, self.as_i64(value_id, pc, before))
                else:
                    arg_kind, arg_value = self.get(value_id)
                    if arg_kind in (I64, F64, NUM):
                        callee_args[idx] = (arg_kind, arg_value)
                    else:
                        callee_args[idx] = (OBJ, self.as_obj(value_id))
            body = _Body(root, sub, args=callee_args,
                         rewind=self.rewind if self.rewind is not None else (pc, list(before), self),
                         self_rec=self.self_rec)
            result_kind = next(iter(sub.return_kinds))
            cont = b.append_basic_block('mreturn_%d' % pc)
            incoming = []
            def on_mreturn(callee_body, value_id, ret_pc, ret_stack):
                k, v = callee_body.get(value_id)
                if k != result_kind:
                    raise UnsupportedBytecode('typed tier: method return kind mismatch')
                incoming.append((v, callee_body.b.block))
                callee_body.b.branch(cont)
            try:
                body.emit_blocks(on_mreturn)
            except UnsupportedBytecode as error:
                error.pc = pc
                raise
            b.position_at_end(cont)
            if result_kind == VNTUP:
                shape = sub.vntup_return_shape
                out_elems = []
                for idx_e, ek in enumerate(shape):
                    ephi = b.phi(root.ltype(ek))
                    for value, blk in incoming:
                        ephi.add_incoming(value[idx_e][1], blk)
                    out_elems.append((ek, ephi))
                if self_kind == OWN:
                    root.decref(self_val)
                return (VNTUP, tuple(out_elems))
            if result_kind == VOBJ:
                cls, _flds, ekinds = sub.vobj_return_shape
                out_elems = []
                for idx_e, ek in enumerate(ekinds):
                    ephi = b.phi(root.ltype(ek))
                    for value, blk in incoming:
                        ephi.add_incoming(value[1][idx_e][1], blk)
                    out_elems.append((ek, ephi))
                if self_kind == OWN:
                    root.decref(self_val)
                return (VOBJ, (cls, tuple(out_elems)))
            phi = b.phi(root.ltype(result_kind))
            for value, block in incoming:
                phi.add_incoming(value, block)
            if self_kind == OWN:
                root.decref(self_val)
            return (result_kind, phi)
        if detail[0] == 'self_rec':
            if self.self_rec is None:
                raise UnsupportedBytecode('typed tier: self_rec outside recursive helper')
            rec_fn, depth_rem, _, _ = self.self_rec
            ret_kind = next(iter(plan.return_kinds))
            call_args = []
            for slot, value_id in enumerate(args[2:]):
                ak = plan.locals.get(slot, OBJ)
                if ak == F64:
                    call_args.append(self.as_f64(value_id, pc, before, ints=False))
                elif ak == I64:
                    call_args.append(self.as_i64(value_id, pc, before))
                else:
                    call_args.append(self.as_obj(value_id))
            tmp_out = root.entry_alloca(root.ltype(ret_kind))
            ok = b.call(rec_fn, call_args + [b.sub(depth_rem, root.const(1)), root.thread, tmp_out])
            self.guard(ok, pc, before)
            return (ret_kind, b.load(tmp_out))
        _, _, sub, function = detail
        callee_kind = self.get(args[0])[0]
        is_anon = ('<locals>' in function.__qualname__ or '<lambda>' in function.__qualname__)
        if is_anon and not root.relocatable and not function.__closure__ and function.__defaults__ is None:
            # Anonymous lambda/local pure helper: match by code/globals identity so repeated
            # freshly-instantiated closures of the same lambda all hit natively.
            self.guard(root.type_is(callee, types.FunctionType), pc, before)
            self.guard(b.icmp_unsigned('==', root.load(callee, FUNC_CODE, root.p), root.addr(sub.code)), pc, before)
            self.guard(b.icmp_unsigned('==', root.load(callee, FUNC_GLOBALS, root.p), root.addr(function.__globals__)), pc, before)
            self.guard(b.icmp_unsigned('==', root.load(callee, FUNC_CLOSURE, root.p), ir.Constant(root.p, None)), pc, before)
            self.guard(b.icmp_unsigned('==', root.load(callee, FUNC_DEFAULTS, root.p), ir.Constant(root.p, None)), pc, before)
            if callee_kind == OWN:
                self.guard(root.safe_release(callee), pc, before)
        else:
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
        body = _Body(root, sub, args=callee_args,
                     rewind=self.rewind if self.rewind is not None else (pc, list(before), self),
                     self_rec=self.self_rec)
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
        if result_kind == VNTUP:
            shape = sub.vntup_return_shape
            out_elems = []
            for idx_e, ek in enumerate(shape):
                ephi = b.phi(root.ltype(ek))
                for value, blk in incoming:
                    ephi.add_incoming(value[idx_e][1], blk)
                out_elems.append((ek, ephi))
            if callee_kind == OWN:
                root.decref(callee)
            return (VNTUP, tuple(out_elems))
        if result_kind == VOBJ:
            cls, _flds, ekinds = sub.vobj_return_shape
            out_elems = []
            for idx_e, ek in enumerate(ekinds):
                ephi = b.phi(root.ltype(ek))
                for value, blk in incoming:
                    ephi.add_incoming(value[1][idx_e][1], blk)
                out_elems.append((ek, ephi))
            if callee_kind == OWN:
                root.decref(callee)
            return (VOBJ, (cls, tuple(out_elems)))
        phi = b.phi(root.ltype(result_kind))
        for value, block in incoming:
            phi.add_incoming(value, block)
        if callee_kind == OWN:
            root.decref(callee)
        return (result_kind, phi)

    def binary(self, op, before, args):
        root, b, pc, arg = self.root, self.root.b, op.offset, op.attributes.get('oparg')
        if arg == SUBSCR and self.get(args[0])[0] == VSTR and pc in self.plan.vstr_const_slices:
            c_start, c_stop = self.plan.vstr_const_slices[pc]
            s_key = '__vsl_s_%d' % pc
            e_key = '__vsl_e_%d' % pc
            self.vals[s_key] = (OBJ, root.addr(None)) if c_start is None else (I64, root.const(c_start))
            self.vals[e_key] = (OBJ, root.addr(None)) if c_stop is None else (I64, root.const(c_stop))
            return (VSTR, _vstr.emit_vstr_slice(self, self.get(args[0])[1], s_key, e_key, pc, before,
                                                {'I64': I64, 'OBJ': OBJ, 'OWN': OWN}))
        if arg == SUBSCR and self.get(args[0])[0] == VNTUP:
            return self.get(args[0])[1][self.plan.vntup_subscr_idx[pc]]
        kind = self.plan.values[op.results[0].id]
        if kind == VCOMPLEX and ARITH.get(arg) in ('+', '-', '*'):
            return (VCOMPLEX, _vcomplex.emit_complex_binary(
                self, ARITH[arg], args[0], args[1], pc, before,
                {'VCOMPLEX': VCOMPLEX, 'F64': F64, 'I64': I64},
            ))
        if arg == SUBSCR and self.plan.feedback.get(pc) == 'BINARY_OP_SUBSCR_DICT':
            return self.read_dict_item(args[0], args[1], kind, pc, before)
        if ARITH.get(arg) == '+' and self.plan.feedback.get(pc) == 'BINARY_OP_ADD_UNICODE' and kind == OWN:
            return _attr_ic.emit_str_concat(self, args[0], args[1], pc, before, {'OWN': OWN, 'VCHAR': VCHAR})
        if arg == SUBSCR and kind == VCOPY:
            container = self.as_obj(args[0])
            self.guard(b.or_(root.type_is(container, list), root.type_is(container, _ShadowIntList)), pc, before)
            return (VCOPY, container)
        if arg == SUBSCR and pc in self.plan.seq_const_slices and pc in self.virtual_slice_calls:
            ckind, container = self.get(args[0])
            is_list = root.type_is(container, list)
            is_tuple = root.type_is(container, tuple)
            self.guard(b.or_(is_list, is_tuple), pc, before)
            size = root.load(container, 16)
            zero = root.const(0)
            c_start, c_stop = self.plan.seq_const_slices[pc]
            def _const_bound(val, default):
                if val is None:
                    return default
                if val < 0:
                    v = b.add(root.const(val), size)
                    v = b.select(b.icmp_signed('<', v, zero), zero, v)
                else:
                    v = root.const(val)
                return b.select(b.icmp_signed('>', v, size), size, v)
            lo = _const_bound(c_start, zero)
            hi = _const_bound(c_stop, size)
            hi = b.select(b.icmp_signed('<', hi, lo), lo, hi)
            if ckind == OWN:
                root.incref(container)
            return (VSEQ_SLICE, (container, lo, hi, is_list, ckind == OWN))
        if arg == SUBSCR and kind in (OWN, VSUB):
            container = self.as_obj(args[0])
            ikind, piece = self.get(args[1])
            if kind == VSUB:
                # Any list form: the fused store checks shapes; a deopt restores lists before
                # the real slice is built.
                any_list = b.or_(root.type_is(container, list), root.type_is(container, _ShadowIntList))
                self.guard(any_list, pc, before)
                return (VSUB, (container, piece))
            self.guard(b.or_(root.type_is(container, list), root.type_is(container, tuple)), pc, before)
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
        if arg == SUBSCR and kind == VCHAR:
            container = self.as_obj(args[0])
            index = self.as_i64(args[1], pc, before)
            self.guard(root.type_is(container, str), pc, before)
            state = root.load(container, 32, root.i32)
            self.guard(b.icmp_unsigned('==', b.and_(state, ir.Constant(root.i32, 0x60)), ir.Constant(root.i32, 0x60)), pc, before)
            size = root.load(container, 16)
            at = index if self.is_nonneg(args[1]) else b.select(b.icmp_signed('<', index, root.const(0)), b.add(index, size), index)
            self.guard(b.icmp_unsigned('<', at, size), pc, before)
            return (VCHAR, b.zext(b.load(b.gep(container, [b.add(at, root.const(40))])), root.word))
        if arg == SUBSCR and kind == I64:
            # Leave checked starts and adopted lists on the ordinary fast
            # path. A loop entry can retain the exact item for its sole use.
            if (root.event == 4 and op.results[0].id in self.plan.remainder_reads
                    and not self.use_int_shadows and not self.use_float_shadows
                    and self.get(args[0])[0] == OBJ):
                index = self.as_i64(args[1], pc, before)
                return (OBJ, self._plain_seq_item(self.as_obj(args[0]), index, args[1], pc, before))
            return (I64, self.read_int_item(args[0], self.as_obj(args[0]), self.as_i64(args[1], pc, before), args[1], pc, before))
        if arg == SUBSCR and kind == F64:
            return (F64, self.read_float_item(args[0], self.as_obj(args[0]), self.as_i64(args[1], pc, before), args[1], pc, before))
        if arg == SUBSCR:
            container = self.as_obj(args[0])
            index = self.as_i64(args[1], pc, before)
            return (OBJ, self._plain_seq_item(container, index, args[1], pc, before))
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
            if symbol == '%':
                # Finite x, finite non-zero y: IEEE fmod + CPython float_rem sign adjustment.
                finite = lambda v: b.fcmp_ordered('<', root.fabs(v), ir.Constant(root.dbl, float('inf')))
                ok = b.and_(finite(x), b.and_(finite(y), b.fcmp_unordered('!=', y, ir.Constant(root.dbl, 0.0))))
                self.guard(ok, pc, before)
                mod = root.call('rc_typed_fmod', root.dbl, [x, y])
                b.module.globals['rc_typed_fmod'].attributes.add('readnone')
                b.module.globals['rc_typed_fmod'].attributes.add('nounwind')
                mod_is_zero = b.fcmp_ordered('==', mod, ir.Constant(root.dbl, 0.0))
                y_sign = b.and_(b.bitcast(y, root.word), root.const(1 << 63))
                zero_res = b.bitcast(y_sign, root.dbl)
                mod_sign = b.and_(b.bitcast(mod, root.word), root.const(1 << 63))
                diff_sign = b.icmp_unsigned('!=', y_sign, mod_sign)
                nz_res = b.select(diff_sign, b.fadd(mod, y), mod)
                return (F64, b.select(mod_is_zero, zero_res, nz_res))
            if symbol == '**':
                finite = lambda v: b.fcmp_ordered('<', root.fabs(v), ir.Constant(root.dbl, float('inf')))
                if isinstance(y, ir.Constant) and y.constant == 0.5:
                    # Finite x >= 0.0: x ** 0.5 == sqrt(x), canonicalizing (-0.0) ** 0.5 -> +0.0.
                    ok = b.and_(b.fcmp_ordered('>=', x, ir.Constant(root.dbl, 0.0)), finite(x))
                    self.guard(ok, pc, before)
                    sqrt_fn = b.module.declare_intrinsic('llvm.sqrt', [root.dbl])
                    return (F64, b.fadd(b.call(sqrt_fn, [x]), ir.Constant(root.dbl, 0.0)))
                if isinstance(y, ir.Constant) and y.constant == 2.0:
                    self.guard(finite(x), pc, before)
                    result = b.fmul(x, x)
                    self.guard(finite(result), pc, before)
                    return (F64, result)
                # x ** y for 0 < x < inf, finite y: the C library pow, as float_pow does.
                # For IEEE 754 binary64, 0.0 < x < +inf iff 1 <= bitcast(x) <= 0x7fefffffffffffff.
                xbits = b.bitcast(x, root.word)
                pos_finite_x = b.icmp_unsigned('<', b.sub(xbits, root.const(1)), root.const(0x7fefffffffffffff))
                ok = b.and_(pos_finite_x, finite(y))
                self.guard(ok, pc, before)
                result = root.call('rc_typed_pow', root.dbl, [x, y])
                b.module.globals['rc_typed_pow'].attributes.add('readnone')
                b.module.globals['rc_typed_pow'].attributes.add('nounwind')
                self.guard(finite(result), pc, before)
                return (F64, result)
            raise UnsupportedBytecode('typed tier: float op ' + symbol)
        if kind == I64:
            if (symbol == '%' and args[0] in self.plan.remainder_reads
                    and self.get(args[0])[0] == OBJ):
                obj = self.as_obj(args[0])
                self.guard(root.type_is(obj, int), pc, before)
                y = self.as_i64(args[1], pc, before)
                rem = self.indexed_remainder(obj, y, pc, before)
                return (I64, self.floor_adjust(rem, y))
            x = self.as_i64(args[0], pc, before)
            y = self.as_i64(args[1], pc, before)
            if symbol == '&':
                return (I64, b.and_(x, y))
            if symbol == '|':
                return (I64, b.or_(x, y))
            if symbol == '^':
                return (I64, b.xor(x, y))
            if symbol == '>>':
                if not (isinstance(y, ir.Constant) and y.constant >= 0):
                    self.guard(b.icmp_signed('>=', y, root.const(0)), pc, before)
                clamped = b.select(b.icmp_signed('>=', y, root.const(63)), root.const(63), y)
                return (I64, b.ashr(x, clamped))
            if symbol == '<<':
                if not (isinstance(y, ir.Constant) and 0 <= y.constant < 63):
                    self.guard(b.icmp_unsigned('<', y, root.const(63)), pc, before)
                shifted = b.shl(x, y)
                self.guard(b.icmp_signed('==', b.ashr(shifted, y), x), pc, before)
                return (I64, shifted)
            if symbol in ('//', '%'):
                if isinstance(y, ir.Constant) and y.constant > 0 and (y.constant & (y.constant - 1)) == 0:
                    # Exact Python floor division / modulo by a positive power of 2 for all i64.
                    if symbol == '//':
                        shift = y.constant.bit_length() - 1
                        return (I64, b.ashr(x, root.const(shift)) if shift else x)
                    return (I64, b.and_(x, root.const(y.constant - 1)))
                if not (isinstance(y, ir.Constant) and y.constant != 0):
                    self.guard(b.icmp_signed('!=', y, root.const(0)), pc, before)
                # Python floors: adjust C's truncation when signs differ.
                if not (isinstance(y, ir.Constant) and y.constant != -1):
                    self.guard(b.icmp_signed('!=', x, root.const(-(1 << 63))), pc, before)
                rem = b.srem(x, y)
                q = b.sdiv(x, y) if symbol == '//' else None
                return (I64, self.floor_adjust(rem, y, q))
            intrinsic = {'+': 'sadd', '-': 'ssub', '*': 'smul'}.get(symbol)
            if intrinsic is None:
                raise UnsupportedBytecode('typed tier: int op ' + symbol)
            pair = b.call(root.overflow_intrinsic(intrinsic), [x, y])
            self.guard(b.not_(b.extract_value(pair, 1)), pc, before)
            return (I64, b.extract_value(pair, 0))
        raise UnsupportedBytecode('typed tier: binary kind %s' % kind)

    def floor_adjust(self, rem, divisor, quotient=None):
        """Convert truncating remainder or quotient to Python floor semantics."""
        b, zero = self.b, self.root.const(0)
        adjust = b.and_(b.icmp_signed('!=', rem, zero),
                        b.icmp_signed('<', b.xor(rem, divisor), zero))
        if quotient is not None:
            return b.select(adjust, b.sub(quotient, self.root.const(1)), quotient)
        return b.select(adjust, b.add(rem, divisor), rem)

    def digit_divisor(self, y, pc, before):
        """Guard the callback-free single-digit case and return its magnitude."""
        b, c = self.b, self.root.const
        magnitude = b.select(b.icmp_signed('<', y, c(0)), b.sub(c(0), y), y)
        # Unsigned subtraction also rejects zero and a wrapped INT64_MIN.
        self.guard(b.icmp_unsigned('<', b.sub(magnitude, c(1)), c((1 << 30) - 1)), pc, before)
        return magnitude

    def indexed_remainder(self, obj, y, pc, before):
        """Truncating remainder of an exact integer, including wide inputs."""
        root, b = self.root, self.b
        c = root.const
        tag = root.load(obj, 16)
        if (isinstance(y, ir.Constant) and 0 < abs(y.constant) < 1 << 30
                and not abs(y.constant) & (abs(y.constant) - 1)):
            # For a power of two only the low digit affects the remainder.
            low = b.zext(root.load(obj, 24, root.i32), root.word)
            rem = b.and_(low, c(abs(y.constant) - 1))
            negative = b.icmp_unsigned('!=', b.and_(tag, c(2)), c(0))
            return b.select(negative, b.sub(c(0), rem), rem)
        compact = b.append_basic_block('compact_dividend')
        wide = b.append_basic_block('wide_dividend')
        step = b.append_basic_block('remainder_digit')
        done = b.append_basic_block('remainder_done')
        b.cbranch(b.icmp_unsigned('<', tag, c(3 << 3)), compact, wide).set_weights([100, 1])
        b.position_at_end(compact)
        self.guard(b.icmp_signed('!=', y, c(0)), pc, before)
        small = b.srem(self.compact_int(obj, tag, pc), y)
        small_end = b.block
        b.branch(done)

        b.position_at_end(wide)
        magnitude = self.digit_divisor(y, pc, before)
        digits = b.lshr(tag, c(3))
        data = root.field(obj, 24, root.i32)
        start = b.block
        b.branch(step)
        b.position_at_end(step)
        left, rem = b.phi(root.word), b.phi(root.word)
        left.add_incoming(digits, start)
        rem.add_incoming(c(0), start)
        i = b.sub(left, c(1))
        digit = b.zext(b.load(b.gep(data, [i])), root.word)
        # rem < magnitude < 2**30, so the next dividend fits in 60 bits.
        value = b.urem(b.or_(b.shl(rem, c(30)), digit), magnitude)
        left.add_incoming(i, step)
        rem.add_incoming(value, step)
        negative = b.icmp_unsigned('!=', b.and_(tag, c(2)), c(0))
        signed = b.select(negative, b.sub(c(0), value), value)
        b.cbranch(b.icmp_unsigned('==', i, c(0)), done, step)
        b.position_at_end(done)
        result = b.phi(root.word)
        result.add_incoming(small, small_end)
        result.add_incoming(signed, step)
        return result

    def compare(self, op, before, args):
        root, b, pc = self.root, self.root.b, op.offset
        which = op.attributes.get('oparg') >> 5
        kinds = [self.plan.kind(a) for a in op.arguments]
        fb = self.plan.feedback.get(pc, '')
        ints = ('<', '<=', '==', '!=', '>', '>=')[which]
        if VSTR in kinds and which in (2, 3):
            eq = _vstr.emit_vstr_eq(self, args[0], args[1], pc, before, VSTR)
            return b.not_(eq) if which == 3 else eq
        if VCOMPLEX in kinds and which in (2, 3):
            return _vcomplex.emit_complex_eq(
                self, args[0], args[1], which == 3, pc, before,
                {'VCOMPLEX': VCOMPLEX, 'F64': F64, 'I64': I64},
            )
        if VCHAR in kinds:
            vals = []
            for aid in args:
                ak, av = self.get(aid)
                if ak == VCHAR:
                    vals.append(av)
                else:
                    vals.append(root.const(self.plan.const_ascii_chars[self.plan.alias.get(aid, aid)]))
            return b.icmp_signed(ints, vals[0], vals[1])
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
        fb = self.plan.feedback.get(pc, '')
        vkind, vval = self.get(value_id)
        if fb == 'STORE_SUBSCR_DICT' and vkind in (F64, I64, OBJ, OWN, BOOL, VCHAR) and self.rewind is None:
            self.store_dict_item(container, index_id, vkind, vval, pc, before)
            return
        index = self.as_i64(index_id, pc, before)
        if fb == 'STORE_SUBSCR' and vkind == F64 and self.rewind is None:
            self.guard(root.type_is(container, _ARRAY_TYPE), pc, before)
            descr = root.load(container, 40, root.p)
            tc = root.load(descr, 0, root.i32)
            is_d = b.icmp_unsigned('==', tc, ir.Constant(root.i32, ord('d')))
            is_f = b.icmp_unsigned('==', tc, ir.Constant(root.i32, ord('f')))
            self.guard(b.or_(is_d, is_f), pc, before)
            size = root.load(container, 16)
            at = index if self.is_nonneg(index_id) else b.select(b.icmp_signed('<', index, root.const(0)), b.add(index, size), index)
            self.guard(b.icmp_unsigned('<', at, size), pc, before)
            raw = root.load(container, 24, root.p)
            d_blk = b.append_basic_block('arr_dstore_%d' % pc)
            f_blk = b.append_basic_block('arr_fstore_%d' % pc)
            done = b.append_basic_block('arr_fdone_%d' % pc)
            b.cbranch(is_d, d_blk, f_blk).set_weights([1000, 1])
            b.position_at_end(d_blk)
            b.store(vval, b.gep(b.bitcast(raw, root.dbl.as_pointer()), [at]))
            b.branch(done)
            b.position_at_end(f_blk)
            b.store(b.fptrunc(vval, ir.FloatType()), b.gep(b.bitcast(raw, ir.FloatType().as_pointer()), [at]))
            b.branch(done)
            b.position_at_end(done)
            return
        if fb == 'STORE_SUBSCR' and vkind == I64 and self.rewind is None:
            is_ba = root.type_is(container, bytearray)
            is_arr = root.type_is(container, _ARRAY_TYPE)
            self.guard(b.or_(is_ba, is_arr), pc, before)
            size = root.load(container, 16)
            at = index if self.is_nonneg(index_id) else b.select(b.icmp_signed('<', index, root.const(0)), b.add(index, size), index)
            self.guard(b.icmp_unsigned('<', at, size), pc, before)
            ba_blk = b.append_basic_block('ba_istore_%d' % pc)
            arr_blk = b.append_basic_block('arr_istore_%d' % pc)
            arr_q = b.append_basic_block('arr_qstore_%d' % pc)
            arr_i = b.append_basic_block('arr_i32store_%d' % pc)
            arr_b = b.append_basic_block('arr_u8store_%d' % pc)
            arr_bad = b.append_basic_block('arr_badstore_%d' % pc)
            done = b.append_basic_block('done_istore_%d' % pc)
            b.cbranch(is_ba, ba_blk, arr_blk)
            b.position_at_end(ba_blk)
            self.guard(b.icmp_unsigned('<=', vval, root.const(255)), pc, before)
            b.store(b.trunc(vval, ir.IntType(8)), b.gep(root.load(container, 40, root.p), [at]))
            b.branch(done)
            b.position_at_end(arr_blk)
            tc = root.load(root.load(container, 40, root.p), 0, root.i32)
            raw = root.load(container, 24, root.p)
            sw = b.switch(tc, arr_bad)
            sw.add_case(ir.Constant(root.i32, ord('q')), arr_q)
            sw.add_case(ir.Constant(root.i32, ord('i')), arr_i)
            sw.add_case(ir.Constant(root.i32, ord('l')), arr_i if ctypes.sizeof(ctypes.c_long) == 4 else arr_q)
            sw.add_case(ir.Constant(root.i32, ord('B')), arr_b)
            b.position_at_end(arr_q)
            b.store(vval, b.gep(b.bitcast(raw, root.word.as_pointer()), [at]))
            b.branch(done)
            b.position_at_end(arr_i)
            i32_ok = b.and_(b.icmp_signed('>=', vval, root.const(-(1 << 31))),
                            b.icmp_signed('<', vval, root.const(1 << 31)))
            self.guard(i32_ok, pc, before)
            b.store(b.trunc(vval, root.i32), b.gep(b.bitcast(raw, root.i32.as_pointer()), [at]))
            b.branch(done)
            b.position_at_end(arr_b)
            self.guard(b.icmp_unsigned('<=', vval, root.const(255)), pc, before)
            b.store(b.trunc(vval, ir.IntType(8)), b.gep(raw, [at]))
            b.branch(done)
            b.position_at_end(arr_bad)
            self.exit_to(pc, before)
            b.position_at_end(done)
            return
        if vkind in (F64, I64) and self.rewind is None and (
                (vkind == F64 and self.use_float_shadows) or (vkind == I64 and self.use_int_shadows)):
            # Adopted (or adoptable) number list: store the raw value, nothing else to check.
            is_int = vkind == I64
            shadow = self._get_shadow(container_id, container, kind='int' if is_int else 'float')
            hit = b.append_basic_block('shadow_store_%d' % pc)
            plain = b.append_basic_block('plain_store_%d' % pc)
            joined = b.append_basic_block('stored_shadow_%d' % pc)
            b.cbranch(b.icmp_unsigned('!=', shadow, ir.Constant(shadow.type, None)), hit, plain).set_weights([1000, 1])
            b.position_at_end(hit)
            size = root.load(container, 16)
            at = index if self.is_nonneg(index_id) else b.select(b.icmp_signed('<', index, root.const(0)), b.add(index, size), index)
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
        if not self.is_nonneg(index_id):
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
        self.iter_kind = self.iterator_kinds(self.plan, getattr(self, 'entry_iterators', ()))

    @staticmethod
    def iterator_kinds(plan, entry_iterators):
        """Iterator values (get_iter results and the block parameters carrying them) with
        the kind their FOR_ITER needs: 'range', 'seq' (list/tuple) or 'enum'."""
        graph = plan.graph
        parent = {}

        def find(x):
            while parent.get(x, x) != x:
                x = parent[x]
            return x
        made = set(entry_iterators)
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
                    src = plan.iter_source.get(op.arguments[0].id)
                    kinds[find(op.arguments[0].id)] = (
                        'str' if src == 'str' else 'bytes' if src == 'bytes'
                        else 'range' if k == I64 else 'enum' if k == VTUP else 'seq'
                    )
        members = {}
        for x in made | params:
            members.setdefault(find(x), set()).add(x)
        result = {}
        for rootid, group in members.items():
            kind = kinds.get(rootid)
            if kind is None or not (group & made):
                continue
            for x in group:
                result[x] = kind
        return result

    def state_types(self, kind):
        root = self.root
        if kind == 'range':
            return [root.word, root.word, root.word]    # start, len, step (promoted to 64-bit)
        if kind == 'vseq_slice':
            return [root.word, root.word, root.p, ir.IntType(1)]  # index, stop, seq (owned), is_list
        if kind in ('seq', 'bytes'):
            return [root.word, root.p, ir.IntType(1)]   # index, sequence, is_list / is_bytes
        if kind == 'str':
            return [root.word, root.p]                  # index, compact-ascii str
        return [root.word, root.word, root.p, root.p]   # en_index, inner index, inner iterator, list

    def iter_type_ok(self, kind, it):
        root, b = self.root, self.root.b
        if kind == 'range':
            return root.type_is(it, type(iter(range(0))))
        if kind == 'bytes':
            return b.or_(root.type_is(it, _BYTES_ITER_TYPE), root.type_is(it, _BYTEARRAY_ITER_TYPE))
        if kind == 'str':
            return root.type_is(it, _STR_ASCII_ITER_TYPE)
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
            vals = [root.load(it, off['start'], lt), root.load(it, off['len'], lt), root.load(it, off['step'], lt)]
            if lt.width < root.word.width:
                vals = [b.sext(v, root.word) for v in vals]
            return vals
        if kind == 'bytes':
            return [root.load(it, 16), root.load(it, 24, root.p), root.type_is(it, _BYTES_ITER_TYPE)]
        if kind == 'str':
            return [root.load(it, 16), root.load(it, 24, root.p)]
        if kind == 'seq':
            return [root.load(it, 16), root.load(it, 24, root.p), root.type_is(it, type(iter([])))]
        inner = root.load(it, 24, root.p)
        return [root.load(it, 16), root.load(inner, 16), inner, root.load(inner, 24, root.p)]

    def write_state(self, kind, it, state, *, include_step=False):
        root, b = self.root, self.root.b
        if kind == 'range':
            lt, off = self.range_offsets()
            s0 = b.trunc(state[0], lt) if lt.width < root.word.width else state[0]
            s1 = b.trunc(state[1], lt) if lt.width < root.word.width else state[1]
            b.store(s0, root.field(it, off['start'], lt))
            b.store(s1, root.field(it, off['len'], lt))
            if include_step:
                s2 = b.trunc(state[2], lt) if lt.width < root.word.width else state[2]
                b.store(s2, root.field(it, off['step'], lt))
        elif kind in ('seq', 'bytes', 'str'):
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
        if any(self.get(i)[0] in (OBJ, VSLICE, VSUB, VCOPY, VTUP, VNTUP, VOBJ) for i in before) or self.rewind is not None:
            self.exit_to(pc, before)
            return
        it = self.get(op.arguments[0].id)[1]
        edges = {edge.kind: edge for edge in block.edges}
        exhausted, nxt = edges['exhausted'], edges['next']
        count_chk = b.append_basic_block('count_iter_check_%d' % pc)
        count_fast = b.append_basic_block('count_iter_next_%d' % pc)
        dict_chk_entry = b.append_basic_block('dict_iter_entry_%d' % pc)
        check = b.append_basic_block('dict_iter_check_%d' % pc)
        fast = b.append_basic_block('dict_iter_next_%d' % pc)
        slow = b.append_basic_block('generic_iter_next_%d' % pc)
        # Fast zero-sync path for itertools.count (fast_mode: cnt != PY_SSIZE_T_MAX)
        b.cbranch(root.type_is(it, _COUNT_TYPE), count_chk, dict_chk_entry)
        b.position_at_end(count_chk)
        cnt_val = root.load(it, 16)
        b.cbranch(b.icmp_signed('!=', cnt_val, root.const((1 << 63) - 1)), count_fast, slow).set_weights([1000, 1])
        b.position_at_end(count_fast)
        b.store(b.add(cnt_val, root.const(1)), root.field(it, 16, root.word))
        cnt_obj = root.box_int(cnt_val)
        with b.if_then(b.icmp_unsigned('==', cnt_obj, ir.Constant(root.p, None)), likely=False):
            b.store(cnt_val, root.field(it, 16, root.word))
            self.sync_out(pc, before)
            self.error_exit(pc, before)
        self.vals[op.results[0].id] = (OWN, cnt_obj)
        self.jump(nxt)

        b.position_at_end(dict_chk_entry)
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
        if kind == 'vseq_slice':
            index, stop_idx, seq, is_list = state
            go = b.append_basic_block('vslice_next_%d' % pc)
            done = b.append_basic_block('vslice_stop_%d' % pc)
            b.cbranch(b.icmp_signed('<', index, stop_idx), go, done).set_weights([100, 1])
            b.position_at_end(done)
            self.jump(exhausted)
            b.position_at_end(go)
            items = b.select(is_list, root.load(seq, 24, root.p), b.gep(seq, [root.const(32)]))
            items = b.bitcast(items, root.p.as_pointer())
            item = b.load(b.gep(items, [index]))
            self.iter_state[it_id] = [b.add(index, root.const(1)), stop_idx, seq, is_list]
            self.vals[op.results[0].id] = (OBJ, item)
            self.jump(nxt)
            return
        if kind == 'range':
            start, length, step = state
            go = b.append_basic_block('range_next_%d' % pc)
            stop = b.append_basic_block('range_stop_%d' % pc)
            b.cbranch(b.icmp_signed('>', length, root.const(0)), go, stop).set_weights([100, 1])
            b.position_at_end(stop)
            if it_kind != VRANGE_ITER:
                self.write_state(kind, it, state)
            self.jump(exhausted)
            b.position_at_end(go)
            self.iter_state[it_id] = [b.add(start, step), b.sub(length, root.const(1)), step]
            self.vals[op.results[0].id] = (I64, start)
            self.jump(nxt)
            return
        if kind == 'bytes':
            index, seq, is_bytes = state
            go = b.append_basic_block('bytes_check_%d' % pc)
            stop = b.append_basic_block('bytes_stop_%d' % pc)
            check_block = b.block
            b.cbranch(b.icmp_unsigned('!=', seq, ir.Constant(root.p, None)), go, stop).set_weights([100, 1])
            b.position_at_end(go)
            size = root.load(seq, 16)
            take = b.append_basic_block('bytes_take_%d' % pc)
            finish = b.append_basic_block('bytes_finish_%d' % pc)
            b.cbranch(b.icmp_unsigned('<', index, size), take, finish).set_weights([100, 1])
            b.position_at_end(finish)
            rc = root.load(seq, 0, root.i32)
            self.guard(b.icmp_signed('!=', rc, ir.Constant(root.i32, 1)), pc, list(stack))
            done_state = [root.const(-1), seq, is_bytes]
            self.write_state(kind, it, done_state)
            b.store(ir.Constant(root.p, None), root.field(it, 24, root.p))
            root.decref(seq)
            finish_end = b.block
            b.branch(stop)
            b.position_at_end(stop)
            exhausted_state = []
            for before_value, after_value in zip(state, done_state):
                phi = b.phi(before_value.type)
                phi.add_incoming(before_value, check_block)
                phi.add_incoming(after_value, finish_end)
                exhausted_state.append(phi)
            self.iter_state[it_id] = exhausted_state
            self.jump(exhausted)
            self.iter_state[it_id] = state
            b.position_at_end(take)
            b_blk = b.append_basic_block('bytes_ld_%d' % pc)
            ba_blk = b.append_basic_block('ba_ld_%d' % pc)
            got_b = b.append_basic_block('bytes_got_%d' % pc)
            b.cbranch(is_bytes, b_blk, ba_blk)
            b.position_at_end(b_blk)
            vb = b.zext(b.load(b.gep(seq, [b.add(index, root.const(32))])), root.word)
            b_end = b.block
            b.branch(got_b)
            b.position_at_end(ba_blk)
            vba = b.zext(b.load(b.gep(root.load(seq, 40, root.p), [index])), root.word)
            ba_end = b.block
            b.branch(got_b)
            b.position_at_end(got_b)
            item = b.phi(root.word)
            item.add_incoming(vb, b_end); item.add_incoming(vba, ba_end)
            self.iter_state[it_id] = [b.add(index, root.const(1)), seq, is_bytes]
            self.vals[op.results[0].id] = (I64, item)
            self.nonneg_vals.add(op.results[0].id)
            self.jump(nxt)
            return
        if kind == 'str':
            index, seq = state
            go = b.append_basic_block('str_check_%d' % pc)
            stop = b.append_basic_block('str_stop_%d' % pc)
            check_block = b.block
            b.cbranch(b.icmp_unsigned('!=', seq, ir.Constant(root.p, None)), go, stop).set_weights([100, 1])
            b.position_at_end(go)
            size = root.load(seq, 16)
            take = b.append_basic_block('str_take_%d' % pc)
            finish = b.append_basic_block('str_finish_%d' % pc)
            b.cbranch(b.icmp_unsigned('<', index, size), take, finish).set_weights([100, 1])
            b.position_at_end(finish)
            done_state = [root.const(-1), seq]
            self.write_state(kind, it, done_state)
            b.store(ir.Constant(root.p, None), root.field(it, 24, root.p))
            root.decref(seq)
            finish_end = b.block
            b.branch(stop)
            b.position_at_end(stop)
            exhausted_state = []
            for before_value, after_value in zip(state, done_state):
                phi = b.phi(before_value.type)
                phi.add_incoming(before_value, check_block)
                phi.add_incoming(after_value, finish_end)
                exhausted_state.append(phi)
            self.iter_state[it_id] = exhausted_state
            self.jump(exhausted)
            self.iter_state[it_id] = state
            b.position_at_end(take)
            ch = b.zext(b.load(b.gep(seq, [b.add(index, root.const(40))])), root.word)
            self.iter_state[it_id] = [b.add(index, root.const(1)), seq]
            self.vals[op.results[0].id] = (VCHAR, ch)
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
        b.cbranch(b.icmp_unsigned('!=', seq, ir.Constant(root.p, None)), go, stop).set_weights([100, 1])
        b.position_at_end(go)
        # An adopted list's items are raw numbers: leave the loop to the interpreter first.
        if self.use_float_shadows or self.use_int_shadows:
            self.guard(b.or_(root.type_is(seq, list), root.type_is(seq, tuple)), pc, before)
        size = root.load(seq, 16)
        take = b.append_basic_block('seq_take_%d' % pc)
        finish = b.append_basic_block('seq_finish_%d' % pc)
        b.cbranch(b.icmp_unsigned('<', index, size), take, finish).set_weights([100, 1])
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

    def _try_emit_simd_vrange(self, get_iter_block, it_id, rstate):
        """Emit a chunked SIMD/strip-mined fast path before a simple VRANGE loop when sound.

        Handles:
          1. Contiguous int sum: s += buf[i] (array 'q'/'i'/'l'/'B', bytes, bytearray) with exact
             per-chunk overflow proof (|s| < 2^61 and |x| < 2^53 over 256-elem chunks).
          2. Contiguous float64 dot: s += a[i] * b[i] (array 'd'), strict left-to-right IEEE 754.
          3. General contiguous float64 elementwise map: y[i] = expr(x_k[i], scalars) over +,-,*
             on array('d'), with noalias 256-elem chunk helper so LLVM auto-vectorizes cleanly.
        Always preserves exact post-loop induction variable i = done - 1 and hands any remaining
        elements [done, length - done, 1] seamlessly to the scalar loop.
        """
        root, b, plan, graph = self.root, self.root.b, self.plan, self.graph
        start, length, step = rstate
        if not (isinstance(start, ir.Constant) and start.constant == 0
                and isinstance(step, ir.Constant) and step.constant == 1):
            return rstate
        # Find header (for_iter) and single-block body looping directly back to header.
        normal_edges = [e for e in get_iter_block.edges if e.kind != 'exception']
        if len(normal_edges) != 1 or normal_edges[0].target not in self.llvm_blocks:
            return rstate
        hdr_off = normal_edges[0].target
        hdr = graph.blocks[hdr_off]
        if len(hdr.operations) != 1 or hdr.operations[0].name != 'for_iter':
            return rstate
        hdr_edges = {e.kind: e for e in hdr.edges if e.kind != 'exception'}
        if 'next' not in hdr_edges or hdr_edges['next'].target not in self.llvm_blocks:
            return rstate
        body_off = hdr_edges['next'].target
        body = graph.blocks[body_off]
        body_edges = [e for e in body.edges if e.kind != 'exception']
        if len(body_edges) != 1 or body_edges[0].target != hdr_off:
            return rstate
        ops = body.operations
        if len(ops) < 4 or ops[0].name != 'frame.store' or ops[-1].name != 'jump':
            return rstate
        if ops[-1].instruction.opname != 'JUMP_BACKWARD':
            return rstate
        if len(body.parameters) < 2 or plan.alias.get(ops[0].arguments[0].id, ops[0].arguments[0].id) != body.parameters[-1].id:
            return rstate
        i_slot = ops[0].attributes.get('oparg')
        if i_slot not in self.slots or self.slots[i_slot][0] != I64:
            return rstate
        # Parse body ops into pure symbolic AST over locals, constants, and array[i_slot] reads.
        mid = ops[1:-1]
        env = {}           # vid -> ('local', slot) | ('const_f', float) | ('read', buf_slot, kind) | ('bin', sym, lhs, rhs)
        stores = []        # ('local', slot, expr) | ('subscr', buf_slot, expr)
        for o in mid:
            if o.offset in plan.unsupported or o.offset in plan.generic:
                return rstate
            if o.name in LOAD_OPS:
                for slot, r in zip(o.attributes.get('slots', (o.attributes.get('oparg'),)), o.results):
                    env[r.id] = ('local', slot)
            elif o.name == 'constant' and type(o.attributes['argval']) is float:
                env[o.results[0].id] = ('const_f', o.attributes['argval'])
            elif o.name == 'binary':
                arg = o.attributes.get('oparg')
                a0 = env.get(plan.alias.get(o.arguments[0].id, o.arguments[0].id))
                a1 = env.get(plan.alias.get(o.arguments[1].id, o.arguments[1].id))
                if a0 is None or a1 is None:
                    return rstate
                if arg == SUBSCR:
                    if (plan.feedback.get(o.offset) != 'BINARY_OP'
                            or a0[0] != 'local' or a1 != ('local', i_slot)):
                        return rstate
                    rk = plan.values.get(o.results[0].id)
                    if rk not in (I64, F64):
                        return rstate
                    env[o.results[0].id] = ('read', a0[1], rk)
                else:
                    sym = ARITH.get(arg)
                    if sym not in ('+', '-', '*'):
                        return rstate
                    env[o.results[0].id] = ('bin', sym, a0, a1)
            elif o.name == 'frame.store':
                val_e = env.get(plan.alias.get(o.arguments[0].id, o.arguments[0].id))
                if val_e is None:
                    return rstate
                stores.append(('local', o.attributes.get('oparg'), val_e))
            elif o.name == 'store_subscr':
                if plan.feedback.get(o.offset) != 'STORE_SUBSCR':
                    return rstate
                ve = env.get(plan.alias.get(o.arguments[0].id, o.arguments[0].id))
                ce = env.get(plan.alias.get(o.arguments[1].id, o.arguments[1].id))
                ie = env.get(plan.alias.get(o.arguments[2].id, o.arguments[2].id))
                if ve is None or ce is None or ce[0] != 'local' or ie != ('local', i_slot):
                    return rstate
                if plan.kind(o.arguments[0]) != F64:
                    return rstate
                stores.append(('subscr', ce[1], ve))
            else:
                return rstate
        if len(stores) != 1:
            return rstate
        st = stores[0]

        def finish_done(done_val):
            with b.if_then(b.icmp_signed('>', done_val, root.const(0))):
                b.store(b.sub(done_val, root.const(1)), self.slots[i_slot][1])
                self.set_bound(i_slot, True)
                if i_slot in self.dirty:
                    self.set_dirty(i_slot, True)
                if root.progress is not None:
                    b.store(root.const(1), root.progress)
            return [done_val, b.sub(length, done_val), step]

        # ---- Pattern 1: s += buf[i] (I64 contiguous buffer sum) ----
        if (st[0] == 'local' and self.slots.get(st[1], (None,))[0] == I64
                and st[2][0] == 'bin' and st[2][1] == '+'):
            s_slot = st[1]
            _, _, lhs, rhs = st[2]
            if lhs == ('local', s_slot) and rhs[0] == 'read' and rhs[2] == I64:
                buf_slot = rhs[1]
            elif rhs == ('local', s_slot) and lhs[0] == 'read' and lhs[2] == I64:
                buf_slot = lhs[1]
            else:
                buf_slot = None
            if buf_slot is not None and buf_slot != s_slot and buf_slot != i_slot and buf_slot in self.slots:
                return self._emit_simd_int_sum(buf_slot, s_slot, length, finish_done)

        # ---- Pattern 2: s += a[i] * b[i] (F64 array('d') dot product, strict IEEE 754) ----
        if (st[0] == 'local' and self.slots.get(st[1], (None,))[0] == F64
                and st[2][0] == 'bin' and st[2][1] == '+'):
            s_slot = st[1]
            _, _, lhs, rhs = st[2]
            prod = rhs if lhs == ('local', s_slot) else lhs if rhs == ('local', s_slot) else None
            if (prod is not None and prod[0] == 'bin' and prod[1] == '*'
                    and prod[2][0] == 'read' and prod[2][2] == F64
                    and prod[3][0] == 'read' and prod[3][2] == F64):
                a_slot, b_slot = prod[2][1], prod[3][1]
                if a_slot in self.slots and b_slot in self.slots:
                    return self._emit_chunked_dot_f64(a_slot, b_slot, s_slot, length, finish_done)

        # ---- Pattern 3: y[i] = expr(x_k[i], scalars) (general F64 array('d') elementwise map) ----
        if st[0] == 'subscr' and st[1] in self.slots:
            y_slot, expr = st[1], st[2]
            read_slots, scalar_slots = [], []
            def collect(e):
                if e[0] == 'read':
                    if e[2] != F64 or e[1] not in self.slots:
                        return False
                    if e[1] not in read_slots:
                        read_slots.append(e[1])
                    return True
                if e[0] == 'local':
                    if e[1] == i_slot or self.slots.get(e[1], (None,))[0] != F64:
                        return False
                    if e[1] not in scalar_slots:
                        scalar_slots.append(e[1])
                    return True
                if e[0] == 'const_f':
                    return True
                if e[0] == 'bin':
                    return collect(e[2]) and collect(e[3])
                return False
            if collect(expr) and len(read_slots) <= 4 and len(scalar_slots) <= 4:
                return self._emit_simd_f64_map(y_slot, read_slots, scalar_slots, expr, length, finish_done)
        return rstate

    def _emit_simd_int_sum(self, buf_slot, s_slot, length, finish_done):
        root, b = self.root, self.root.b
        origin = b.block
        chk = b.append_basic_block('simd_isum_chk')
        done_blk = b.append_basic_block('simd_isum_done')
        cond = b.and_(b.and_(self.is_bound(buf_slot), self.is_bound(s_slot)),
                      b.icmp_signed('>=', length, root.const(16)))
        b.cbranch(cond, chk, done_blk)
        b.position_at_end(chk)
        buf = b.load(self.slots[buf_slot][1])
        is_arr = root.type_is(buf, _ARRAY_TYPE)
        is_bytes = root.type_is(buf, bytes)
        is_ba = root.type_is(buf, bytearray)
        buf_ok = b.or_(is_arr, b.or_(is_bytes, is_ba))
        fits_blk = b.append_basic_block('simd_isum_fits')
        b.cbranch(buf_ok, fits_blk, done_blk)
        b.position_at_end(fits_blk)
        size = root.load(buf, 16)
        go_blk = b.append_basic_block('simd_isum_go')
        b.cbranch(b.icmp_unsigned('<=', length, size), go_blk, done_blk)
        b.position_at_end(go_blk)
        out_s = root.entry_alloca(root.word)
        s_in = b.load(self.slots[s_slot][1])
        arr_blk = b.append_basic_block('simd_isum_arr')
        u8_blk = b.append_basic_block('simd_isum_u8')
        arr_q = b.append_basic_block('simd_isum_q')
        arr_i = b.append_basic_block('simd_isum_i32')
        arr_b = b.append_basic_block('simd_isum_u8a')
        chk_i = b.append_basic_block('simd_isum_chki')
        chk_b = b.append_basic_block('simd_isum_chkb')
        commit = b.append_basic_block('simd_isum_commit')
        b.cbranch(is_arr, arr_blk, u8_blk)
        b.position_at_end(u8_blk)
        u8_ptr = b.select(is_bytes, b.gep(buf, [root.const(32)]), root.load(buf, 40, root.p))
        d_u8 = b.call(root._simd_sum_fn('u8'), [u8_ptr, length, s_in, root.thread, out_s])
        u8_end = b.block
        b.branch(commit)
        b.position_at_end(arr_blk)
        tc = root.load(root.load(buf, 40, root.p), 0, root.i32)
        raw = root.load(buf, 24, root.p)
        is_q = b.icmp_unsigned('==', tc, ir.Constant(root.i32, ord('q')))
        if ctypes.sizeof(ctypes.c_long) == 8:
            is_q = b.or_(is_q, b.icmp_unsigned('==', tc, ir.Constant(root.i32, ord('l'))))
        b.cbranch(is_q, arr_q, chk_i)
        b.position_at_end(arr_q)
        d_q = b.call(root._simd_sum_fn('i64'), [b.bitcast(raw, root.word.as_pointer()), length, s_in, root.thread, out_s])
        q_end = b.block
        b.branch(commit)
        b.position_at_end(chk_i)
        is_i32 = b.icmp_unsigned('==', tc, ir.Constant(root.i32, ord('i')))
        if ctypes.sizeof(ctypes.c_long) == 4:
            is_i32 = b.or_(is_i32, b.icmp_unsigned('==', tc, ir.Constant(root.i32, ord('l'))))
        b.cbranch(is_i32, arr_i, chk_b)
        b.position_at_end(arr_i)
        d_i = b.call(root._simd_sum_fn('i32'), [b.bitcast(raw, root.i32.as_pointer()), length, s_in, root.thread, out_s])
        i_end = b.block
        b.branch(commit)
        b.position_at_end(chk_b)
        b.cbranch(b.icmp_unsigned('==', tc, ir.Constant(root.i32, ord('B'))), arr_b, done_blk)
        b.position_at_end(arr_b)
        d_b = b.call(root._simd_sum_fn('u8'), [raw, length, s_in, root.thread, out_s])
        b_end = b.block
        b.branch(commit)
        b.position_at_end(commit)
        done_c = b.phi(root.word)
        for dv, blk in ((d_u8, u8_end), (d_q, q_end), (d_i, i_end), (d_b, b_end)):
            done_c.add_incoming(dv, blk)
        b.store(b.load(out_s), self.slots[s_slot][1])
        if s_slot in self.dirty:
            self.set_dirty(s_slot, True)
        commit_end = b.block
        b.branch(done_blk)
        b.position_at_end(done_blk)
        done_val = b.phi(root.word)
        for blk in (origin, chk, fits_blk, chk_b):
            done_val.add_incoming(root.const(0), blk)
        done_val.add_incoming(done_c, commit_end)
        return finish_done(done_val)

    def _emit_chunked_dot_f64(self, a_slot, b_slot, s_slot, length, finish_done):
        root, b = self.root, self.root.b
        origin = b.block
        chk = b.append_basic_block('simd_dot_chk')
        go = b.append_basic_block('simd_dot_go')
        done_blk = b.append_basic_block('simd_dot_done')
        cond = b.and_(b.and_(self.is_bound(a_slot), self.is_bound(b_slot)),
                      b.and_(self.is_bound(s_slot), b.icmp_signed('>=', length, root.const(16))))
        b.cbranch(cond, chk, done_blk)
        b.position_at_end(chk)
        ao = b.load(self.slots[a_slot][1])
        bo = b.load(self.slots[b_slot][1])
        is_arr = b.and_(root.type_is(ao, _ARRAY_TYPE), root.type_is(bo, _ARRAY_TYPE))
        chk2 = b.append_basic_block('simd_dot_chk2')
        b.cbranch(is_arr, chk2, done_blk)
        b.position_at_end(chk2)
        tc_a = root.load(root.load(ao, 40, root.p), 0, root.i32)
        tc_b = root.load(root.load(bo, 40, root.p), 0, root.i32)
        ok = b.and_(b.and_(b.icmp_unsigned('==', tc_a, ir.Constant(root.i32, ord('d'))),
                           b.icmp_unsigned('==', tc_b, ir.Constant(root.i32, ord('d')))),
                    b.and_(b.icmp_unsigned('<=', length, root.load(ao, 16)),
                           b.icmp_unsigned('<=', length, root.load(bo, 16))))
        b.cbranch(ok, go, done_blk)
        b.position_at_end(go)
        out_s = root.entry_alloca(root.dbl)
        pa = b.bitcast(root.load(ao, 24, root.p), root.dbl.as_pointer())
        pb = b.bitcast(root.load(bo, 24, root.p), root.dbl.as_pointer())
        done_c = b.call(root._chunked_dot_f64_fn(), [pa, pb, length, b.load(self.slots[s_slot][1]), root.thread, out_s])
        b.store(b.load(out_s), self.slots[s_slot][1])
        if s_slot in self.dirty:
            self.set_dirty(s_slot, True)
        go_end = b.block
        b.branch(done_blk)
        b.position_at_end(done_blk)
        done_val = b.phi(root.word)
        for blk in (origin, chk, chk2):
            done_val.add_incoming(root.const(0), blk)
        done_val.add_incoming(done_c, go_end)
        return finish_done(done_val)

    def _emit_simd_f64_map(self, y_slot, read_slots, scalar_slots, expr, length, finish_done):
        root, b = self.root, self.root.b
        origin = b.block
        all_bufs = [y_slot] + [s for s in read_slots if s != y_slot]
        chk = b.append_basic_block('simd_map_chk')
        chk2 = b.append_basic_block('simd_map_chk2')
        go = b.append_basic_block('simd_map_go')
        done_blk = b.append_basic_block('simd_map_done')
        cond = b.icmp_signed('>=', length, root.const(16))
        for sl in all_bufs + scalar_slots:
            cond = b.and_(cond, self.is_bound(sl))
        b.cbranch(cond, chk, done_blk)
        b.position_at_end(chk)
        objs = {sl: b.load(self.slots[sl][1]) for sl in all_bufs}
        all_arr = ir.Constant(ir.IntType(1), 1)
        for obj in objs.values():
            all_arr = b.and_(all_arr, root.type_is(obj, _ARRAY_TYPE))
        b.cbranch(all_arr, chk2, done_blk)
        b.position_at_end(chk2)
        ok = ir.Constant(ir.IntType(1), 1)
        for obj in objs.values():
            tc = root.load(root.load(obj, 40, root.p), 0, root.i32)
            ok = b.and_(ok, b.icmp_unsigned('==', tc, ir.Constant(root.i32, ord('d'))))
            ok = b.and_(ok, b.icmp_unsigned('<=', length, root.load(obj, 16)))
        # Ensure all distinct array slots have disjoint pointers (or same pointer for in-place y[i]=f(y[i])).
        ptrs = {sl: b.bitcast(root.load(objs[sl], 24, root.p), root.dbl.as_pointer()) for sl in all_bufs}
        for sl in all_bufs[1:]:
            ok = b.and_(ok, b.icmp_unsigned('!=', ptrs[sl], ptrs[y_slot]))
        b.cbranch(ok, go, done_blk)
        b.position_at_end(go)
        fn = root._build_simd_f64_map_fn(y_slot, all_bufs, scalar_slots, expr)
        call_args = [ptrs[sl] for sl in all_bufs] + [b.load(self.slots[sl][1]) for sl in scalar_slots] + [length, root.thread]
        done_c = b.call(fn, call_args)
        go_end = b.block
        b.branch(done_blk)
        b.position_at_end(done_blk)
        done_val = b.phi(root.word)
        for blk in (origin, chk, chk2):
            done_val.add_incoming(root.const(0), blk)
        done_val.add_incoming(done_c, go_end)
        return finish_done(done_val)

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

    def store_copy(self, slot, storage, was_set, source, pc, before):
        """x = source[:]. If x's old list is dead (refcount 1), exact, the same capacity and
        holds only safe items, copy into it: no allocation and no free. Otherwise copy normally."""
        root, b = self.root, self.root.b
        size = root.load(source, 16)
        old = b.load(storage)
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
        # VSUB already guarded source is list|_ShadowIntList with no intervening mutation,
        # so source == container implies container has 8-byte slots of that exact kind.
        fused = b.icmp_unsigned('==', source, container)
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

    def native_list_method(self, method, receiver, arg_ids, pc, before, *, boxed_value=None):
        """Emit list.pop/insert/append inline when CPython would not resize the storage.

        Leaves the builder in the slow (real call) block and returns
        (condition, result, native end block); the caller joins both paths."""
        root, b = self.root, self.root.b
        size = root.load(receiver, 16)
        allocated = root.load(receiver, 32)
        items = b.bitcast(root.load(receiver, 24, root.p), root.p.as_pointer())
        if method == 'pop':
            index = self.as_i64(arg_ids[0], pc, before)
            if not self.is_nonneg(arg_ids[0]):
                index = b.select(b.icmp_signed('<', index, root.const(0)), b.add(index, size), index)
            newsize = b.sub(size, root.const(1))
            fits = b.icmp_signed('>=', newsize, b.ashr(allocated, root.const(1)))
        else:
            fits = b.icmp_signed('>', allocated, size)
            if method == 'insert':
                where = self.as_i64(arg_ids[0], pc, before)
                if not self.is_nonneg(arg_ids[0]):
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
            if boxed_value is not None:
                value = boxed_value
            elif kind not in (OBJ, OWN):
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

    def shadow_list_method(self, method, receiver, arg_ids, pc, before, *, unboxed=False):
        """pop/insert/append on an int-adopted list; anything CPython would resize deopts."""
        root, b = self.root, self.root.b
        size = root.load(receiver, 16)
        allocated = root.load(receiver, 32)
        values = b.bitcast(root.load(receiver, 24, root.p), root.word.as_pointer())
        if method == 'pop':
            index = self.as_i64(arg_ids[0], pc, before)
            if not self.is_nonneg(arg_ids[0]):
                index = b.select(b.icmp_signed('<', index, root.const(0)), b.add(index, size), index)
            newsize = b.sub(size, root.const(1))
            self.guard(b.and_(b.icmp_unsigned('<', index, size),
                              b.icmp_signed('>=', newsize, b.ashr(allocated, root.const(1)))), pc, before)
            value = b.load(b.gep(values, [index]))
            self.shift(values, index, newsize, +1)
            b.store(newsize, root.field(receiver, 16, root.word))
            return value if unboxed else root.box_int(value)
        self.guard(b.icmp_signed('>', allocated, size), pc, before)
        number = self.as_i64(arg_ids[-1], pc, before)
        if method == 'insert':
            where = self.as_i64(arg_ids[0], pc, before)
            if not self.is_nonneg(arg_ids[0]):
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
        if direction > 0:
            # 2x-unrolled forward shift keeps small shadow/list shifts inline in registers
            # instead of LLVM LoopIdiomRecognize emitting an indirect callq *memmove.
            end1 = b.sub(end, root.const(1))
            head = b.append_basic_block('shift_head')
            body = b.append_basic_block('shift_body')
            tail = b.append_basic_block('shift_tail')
            tail_body = b.append_basic_block('shift_tail_body')
            done = b.append_basic_block('shift_done')
            b.branch(head)
            b.position_at_end(head)
            i = b.phi(root.word)
            i.add_incoming(start, origin)
            b.cbranch(b.icmp_signed('<', i, end1), body, tail)
            b.position_at_end(body)
            v0 = b.load(b.gep(items, [b.add(i, root.const(1))]))
            v1 = b.load(b.gep(items, [b.add(i, root.const(2))]))
            b.store(v0, b.gep(items, [i]))
            b.store(v1, b.gep(items, [b.add(i, root.const(1))]))
            i.add_incoming(b.add(i, root.const(2)), b.block)
            b.branch(head)
            b.position_at_end(tail)
            b.cbranch(b.icmp_signed('<', i, end), tail_body, done)
            b.position_at_end(tail_body)
            b.store(b.load(b.gep(items, [b.add(i, root.const(1))])), b.gep(items, [i]))
            b.branch(done)
            b.position_at_end(done)
            return
        head = b.append_basic_block('shift_head'); body = b.append_basic_block('shift_body'); done = b.append_basic_block('shift_done')
        b.branch(head)
        b.position_at_end(head)
        i = b.phi(root.word)
        i.add_incoming(end, origin)
        b.cbranch(b.icmp_signed('>', i, start), body, done)
        b.position_at_end(body)
        b.store(b.load(b.gep(items, [b.sub(i, root.const(1))])), b.gep(items, [i]))
        i.add_incoming(b.sub(i, root.const(1)), b.block)
        b.branch(head)
        b.position_at_end(done)

    def _plain_seq_item(self, container, index, index_id, pc, before):
        """Bounds-checked item load from an exact list or tuple, specialized by feedback."""
        root, b = self.root, self.root.b
        fb = self.plan.feedback.get(pc, '')
        nonneg = self.is_nonneg(index_id)
        if fb == 'BINARY_OP_SUBSCR_LIST_INT':
            self.guard(root.type_is(container, list), pc, before)
            size = root.load(container, 16)
            at = index if nonneg else b.select(b.icmp_signed('<', index, root.const(0)), b.add(index, size), index)
            self.guard(b.icmp_unsigned('<', at, size), pc, before)
            items = b.bitcast(root.load(container, 24, root.p), root.p.as_pointer())
        elif fb == 'BINARY_OP_SUBSCR_TUPLE_INT':
            self.guard(root.type_is(container, tuple), pc, before)
            size = root.load(container, 16)
            at = index if nonneg else b.select(b.icmp_signed('<', index, root.const(0)), b.add(index, size), index)
            self.guard(b.icmp_unsigned('<', at, size), pc, before)
            items = b.bitcast(b.gep(container, [root.const(32)]), root.p.as_pointer())
        else:
            is_list = root.type_is(container, list)
            is_tuple = root.type_is(container, tuple)
            self.guard(b.or_(is_list, is_tuple), pc, before)
            size = root.load(container, 16)
            at = index if nonneg else b.select(b.icmp_signed('<', index, root.const(0)), b.add(index, size), index)
            self.guard(b.icmp_unsigned('<', at, size), pc, before)
            items = b.bitcast(b.select(is_tuple, b.gep(container, [root.const(32)]), root.load(container, 24, root.p)), root.p.as_pointer())
        return b.load(b.gep(items, [at]))

    def _get_shadow(self, container_id, container, kind='float'):
        """Reuse an adopted shadow lookup for the same local within a basic block."""
        resolved = self.plan.alias.get(container_id, container_id)
        slot = self._block_val_slot.get(resolved)
        if slot is not None:
            cached = self._block_shadows.get((slot, kind))
            if cached is not None:
                return cached
        shadow = self.root.shadow_of(container, adopt=True, kind=kind)
        if slot is not None:
            self._block_shadows[(slot, kind)] = shadow
        return shadow

    def _dict_lookup_ptr(self, container, key_id, pc, before):
        """Return (val_ptr or NULL, kobj, kowned) for a safe dict lookup using inline unicode probe."""
        root, b = self.root, self.root.b
        self.guard(root.type_is(container, dict), pc, before)
        kkind, kval = self.get(key_id)
        null = ir.Constant(root.p, None)
        miss_sentinel = root.const((1 << 64) - 1).inttoptr(root.p)
        if kkind in (OBJ, OWN):
            kobj = kval
            is_str = root.type_is(kobj, str)
            fast_blk = b.append_basic_block('dict_ustr_%d' % pc)
            slow_blk = b.append_basic_block('dict_gen_%d' % pc)
            done = b.append_basic_block('dict_lkp_done_%d' % pc)
            b.cbranch(is_str, fast_blk, slow_blk).set_weights([1000, 1])
            b.position_at_end(fast_blk)
            slot = root.dict_find_unicode_slot(container, kobj)
            is_hit = b.and_(b.icmp_unsigned('!=', slot, null), b.icmp_unsigned('!=', slot, miss_sentinel))
            is_miss = b.icmp_unsigned('==', slot, miss_sentinel)
            hit_blk = b.append_basic_block('dict_uhit_%d' % pc)
            miss_or_fb = b.append_basic_block('dict_ufb_%d' % pc)
            b.cbranch(is_hit, hit_blk, miss_or_fb).set_weights([1000, 1])
            b.position_at_end(hit_blk)
            fast_val = b.load(b.bitcast(slot, root.p.as_pointer()))
            hit_end = b.block
            b.branch(done)
            b.position_at_end(miss_or_fb)
            umiss_blk = b.append_basic_block('dict_umiss_%d' % pc)
            b.cbranch(is_miss, umiss_blk, slow_blk).set_weights([100, 1])
            b.position_at_end(umiss_blk)
            umiss_end = b.block
            b.branch(done)
            b.position_at_end(slow_blk)
            self.guard(root.dict_lookup_safe(container), pc, before)
            key_ok = b.or_(b.or_(is_str, root.type_is(kobj, int)),
                           b.or_(root.type_is(kobj, float), root.type_is(kobj, bool)))
            self.guard(key_ok, pc, before)
            slow_val = root.call('PyDict_GetItemWithError', root.p, [container, kobj])
            slow_end = b.block
            b.branch(done)
            b.position_at_end(done)
            val = b.phi(root.p)
            val.add_incoming(fast_val, hit_end)
            val.add_incoming(null, umiss_end)
            val.add_incoming(slow_val, slow_end)
            return val
        if kkind == I64:
            slot = root.dict_find_int_slot(container, kval)
            is_hit = b.and_(b.icmp_unsigned('!=', slot, null), b.icmp_unsigned('!=', slot, miss_sentinel))
            is_miss = b.icmp_unsigned('==', slot, miss_sentinel)
            hit_blk = b.append_basic_block('dict_ihit_%d' % pc)
            miss_or_fb = b.append_basic_block('dict_ifb_%d' % pc)
            imiss_blk = b.append_basic_block('dict_imiss_%d' % pc)
            slow_blk = b.append_basic_block('dict_islow_%d' % pc)
            done = b.append_basic_block('dict_idone_%d' % pc)
            b.cbranch(is_hit, hit_blk, miss_or_fb).set_weights([100, 100])
            b.position_at_end(hit_blk)
            fast_val = b.load(b.bitcast(slot, root.p.as_pointer()))
            hit_end = b.block
            b.branch(done)
            b.position_at_end(miss_or_fb)
            b.cbranch(is_miss, imiss_blk, slow_blk).set_weights([1000, 1])
            b.position_at_end(imiss_blk)
            imiss_end = b.block
            b.branch(done)
            b.position_at_end(slow_blk)
            self.guard(root.dict_lookup_safe(container), pc, before)
            kobj = root.box(I64, kval)
            self.guard(b.icmp_unsigned('!=', kobj, null), pc, before)
            slow_val = root.call('PyDict_GetItemWithError', root.p, [container, kobj])
            root.decref(kobj)
            slow_end = b.block
            b.branch(done)
            b.position_at_end(done)
            val = b.phi(root.p)
            val.add_incoming(fast_val, hit_end)
            val.add_incoming(null, imiss_end)
            val.add_incoming(slow_val, slow_end)
            return val
        self.guard(root.dict_lookup_safe(container), pc, before)
        if kkind == F64:
            kobj = root.box(kkind, kval)
            self.guard(b.icmp_unsigned('!=', kobj, null), pc, before)
            val = root.call('PyDict_GetItemWithError', root.p, [container, kobj])
            root.decref(kobj)
            return val
        if kkind == BOOL:
            kobj = b.select(kval, root.addr(True), root.addr(False))
            return root.call('PyDict_GetItemWithError', root.p, [container, kobj])
        raise UnsupportedBytecode('typed tier: dict key kind %s' % kkind)

    def dict_contains(self, container_id, key_id, pc, before):
        root, b = self.root, self.root.b
        container = self.as_obj(container_id)
        val = self._dict_lookup_ptr(container, key_id, pc, before)
        return b.icmp_unsigned('!=', val, ir.Constant(root.p, None))

    def set_contains(self, container_id, key_id, pc, before):
        """x in s on an exact set/frozenset: inline open-addressing probe matching CPython set_lookkey."""
        root, b = self.root, self.root.b
        null = ir.Constant(root.p, None)
        container = self.as_obj(container_id)
        self.guard(b.or_(root.type_is(container, set), root.type_is(container, frozenset)), pc, before)
        mask = root.load(container, 32)
        table = root.load(container, 40, root.p)
        kkind, kval = self.get(key_id)
        if kkind == I64:
            self.guard(b.icmp_unsigned('<', kval, root.const(1 << 60)), pc, before)
            h = kval
            is_str_flag = ir.Constant(ir.IntType(1), 0)
            iv_val = kval
            kobj = null
        elif kkind in (OBJ, OWN):
            is_str = root.type_is(kval, str)
            str_h_bb = b.append_basic_block('scon_sh_%d' % pc)
            int_h_bb = b.append_basic_block('scon_ih_%d' % pc)
            h_done_bb = b.append_basic_block('scon_hd_%d' % pc)
            b.cbranch(is_str, str_h_bb, int_h_bb)
            b.position_at_end(str_h_bb)
            sh = root.load(kval, 24)
            self.guard(b.icmp_signed('!=', sh, root.const(-1)), pc, before)
            str_h_end = b.block
            b.branch(h_done_bb)
            b.position_at_end(int_h_bb)
            self.guard(root.type_is(kval, int), pc, before)
            ih, iok = root.unbox_int(kval)
            self.guard(b.and_(iok, b.icmp_unsigned('<', ih, root.const(1 << 60))), pc, before)
            int_h_end = b.block
            b.branch(h_done_bb)
            b.position_at_end(h_done_bb)
            h = b.phi(root.word)
            h.add_incoming(sh, str_h_end)
            h.add_incoming(ih, int_h_end)
            iv_val = h
            is_str_flag = is_str
            kobj = kval
        else:
            raise UnsupportedBytecode('typed tier: set_contains key kind %s' % kkind)
        idx = b.and_(h, mask)
        i_alloca = root.entry_alloca(root.word)
        rem_alloca = root.entry_alloca(root.word)
        b.store(idx, i_alloca)
        can_lin = b.icmp_unsigned('<=', b.add(idx, root.const(9)), mask)
        b.store(b.select(can_lin, root.const(10), root.const(1)), rem_alloca)
        loop_bb = b.append_basic_block('set_probe_%d' % pc)
        check_h_bb = b.append_basic_block('set_chk_h_%d' % pc)
        cmp_bb = b.append_basic_block('set_cmp_%d' % pc)
        next_bb = b.append_basic_block('set_next_%d' % pc)
        hit_bb = b.append_basic_block('set_hit_%d' % pc)
        miss_bb = b.append_basic_block('set_miss_%d' % pc)
        done_bb = b.append_basic_block('set_done_%d' % pc)
        b.branch(loop_bb)
        b.position_at_end(loop_bb)
        cur_i = b.load(i_alloca)
        entry_p = b.gep(table, [b.shl(cur_i, root.const(4))])
        ekey = root.load(entry_p, 0, root.p)
        b.cbranch(b.icmp_unsigned('==', ekey, null), miss_bb, check_h_bb)
        b.position_at_end(check_h_bb)
        ehash = root.load(entry_p, 8)
        b.cbranch(b.icmp_unsigned('==', ehash, h), cmp_bb, next_bb)
        b.position_at_end(cmp_bb)
        if kkind == I64:
            self.guard(root.type_is(ekey, int), pc, before)
            ev, eok = root.unbox_int(ekey)
            self.guard(eok, pc, before)
            b.cbranch(b.icmp_signed('==', ev, iv_val), hit_bb, next_bb)
        else:
            same_ptr = b.icmp_unsigned('==', ekey, kobj)
            notsame_bb = b.append_basic_block('set_nsame_%d' % pc)
            b.cbranch(same_ptr, hit_bb, notsame_bb)
            b.position_at_end(notsame_bb)
            scmp_bb = b.append_basic_block('set_scmp_%d' % pc)
            icmp_bb = b.append_basic_block('set_icmp_%d' % pc)
            b.cbranch(is_str_flag, scmp_bb, icmp_bb)
            b.position_at_end(scmp_bb)
            self.guard(root.type_is(ekey, str), pc, before)
            eq_s = b.icmp_signed('==', root.call('PyUnicode_Compare', root.i32, [ekey, kobj]), ir.Constant(root.i32, 0))
            b.cbranch(eq_s, hit_bb, next_bb)
            b.position_at_end(icmp_bb)
            self.guard(root.type_is(ekey, int), pc, before)
            ev, eok = root.unbox_int(ekey)
            self.guard(eok, pc, before)
            b.cbranch(b.icmp_signed('==', ev, iv_val), hit_bb, next_bb)
        b.position_at_end(next_bb)
        rem = b.sub(b.load(rem_alloca), root.const(1))
        self.guard(b.icmp_signed('>', rem, root.const(0)), pc, before)
        b.store(rem, rem_alloca)
        b.store(b.add(cur_i, root.const(1)), i_alloca)
        b.branch(loop_bb)
        b.position_at_end(hit_bb)
        b.branch(done_bb)
        b.position_at_end(miss_bb)
        b.branch(done_bb)
        b.position_at_end(done_bb)
        res = b.phi(ir.IntType(1))
        res.add_incoming(ir.Constant(ir.IntType(1), 1), hit_bb)
        res.add_incoming(ir.Constant(ir.IntType(1), 0), miss_bb)
        return res

    def read_dict_item(self, container_id, key_id, kind, pc, before):
        """d[k] on an exact safe dict: inline unicode probe + unboxed numeric return."""
        root, b = self.root, self.root.b
        container = self.as_obj(container_id)
        val = self._dict_lookup_ptr(container, key_id, pc, before)
        self.guard(b.icmp_unsigned('!=', val, ir.Constant(root.p, None)), pc, before)
        if kind == F64:
            self.vals['__ditem_%d' % pc] = (OBJ, val)
            return (F64, self.as_f64('__ditem_%d' % pc, pc, before, ints=False))
        if kind == I64:
            return (I64, self.unbox_int_guarded(val, pc, before))
        root.incref(val)
        return (OWN, val)

    def store_dict_item(self, container, key_id, vkind, vval, pc, before):
        """d[k] = val on an exact unwatched safe dict: inline unicode/int slot update or PyDict_SetItem."""
        root, b = self.root, self.root.b
        null = ir.Constant(root.p, None)
        miss_sentinel = root.const((1 << 64) - 1).inttoptr(root.p)
        self.guard(root.type_is(container, dict), pc, before)
        self.guard(b.icmp_unsigned('==', root.load(container, 24), root.const(0)), pc, before)   # unwatched
        kkind, kval = self.get(key_id)

        def _store_into_slot(slot_p, old, done_bb):
            if vkind == F64:
                reuse = b.and_(root.type_is(old, float),
                               b.icmp_signed('==', root.load(old, 0, root.i32), ir.Constant(root.i32, 1)))
                in_place = b.append_basic_block('dstore_reuse_%d' % pc)
                boxed = b.append_basic_block('dstore_box_%d' % pc)
                b.cbranch(reuse, in_place, boxed)
                b.position_at_end(in_place)
                b.store(vval, root.field(old, FLOAT_VALUE, root.dbl))
                b.branch(done_bb)
                b.position_at_end(boxed)
                new = root.call('PyFloat_FromDouble', root.p, [vval])
                self.guard(b.icmp_unsigned('!=', new, null), pc, before)
                b.store(new, slot_p)
                root.decref(old)
                b.branch(done_bb)
                return
            if vkind == I64:
                new = root.box_int(vval)
                self.guard(b.icmp_unsigned('!=', new, null), pc, before)
            elif vkind == VCHAR:
                new = root.box(VCHAR, vval)
            elif vkind == BOOL:
                new = b.select(vval, root.addr(True), root.addr(False))
                root.incref(new)
            else:  # OBJ or OWN: store_subscr is in RELEASES_INPUTS, so always incref for the dict slot
                root.incref(vval)
                new = vval
            b.store(new, slot_p)
            root.decref(old)
            b.branch(done_bb)

        def _set_item_call(kobj):
            if vkind in (F64, I64, VCHAR):
                new_s = root.box(vkind, vval)
                status = root.call('PyDict_SetItem', root.i32, [container, kobj, new_s])
                root.decref(new_s)
            elif vkind == BOOL:
                new_s = b.select(vval, root.addr(True), root.addr(False))
                status = root.call('PyDict_SetItem', root.i32, [container, kobj, new_s])
            else:  # OBJ or OWN: PyDict_SetItem borrows vval; RELEASES_INPUTS releases OWN inputs
                status = root.call('PyDict_SetItem', root.i32, [container, kobj, vval])
            return status

        if kkind in (OBJ, OWN):
            kobj = kval
            is_str = root.type_is(kobj, str)
            fast_blk = b.append_basic_block('dstore_ustr_%d' % pc)
            hit_blk = b.append_basic_block('dstore_hit_%d' % pc)
            slow_blk = b.append_basic_block('dstore_slow_%d' % pc)
            done = b.append_basic_block('dstore_done_%d' % pc)
            b.cbranch(is_str, fast_blk, slow_blk).set_weights([1000, 1])
            b.position_at_end(fast_blk)
            slot = root.dict_find_unicode_slot(container, kobj)
            is_hit = b.and_(b.icmp_unsigned('!=', slot, null), b.icmp_unsigned('!=', slot, miss_sentinel))
            b.cbranch(is_hit, hit_blk, slow_blk).set_weights([1000, 1])
            b.position_at_end(hit_blk)
            slot_p = b.bitcast(slot, root.p.as_pointer())
            old = b.load(slot_p)
            self.guard(root.safe_release(old), pc, before)
            _store_into_slot(slot_p, old, done)
            b.position_at_end(slow_blk)
            key_ok = b.or_(b.or_(is_str, root.type_is(kobj, int)),
                           b.or_(root.type_is(kobj, float), root.type_is(kobj, bool)))
            self.guard(key_ok, pc, before)
            self.guard(root.dict_lookup_safe(container), pc, before)
            old_s = root.call('PyDict_GetItemWithError', root.p, [container, kobj])
            has_old = b.icmp_unsigned('!=', old_s, null)
            self.guard(self.release_ok(has_old, old_s), pc, before)
            status = _set_item_call(kobj)
            with b.if_then(b.icmp_signed('<', status, ir.Constant(root.i32, 0)), likely=False):
                root.call('Py_FatalError', ir.VoidType(), [root.cstring(b'typed tier: dict set failed')])
            b.branch(done)
            b.position_at_end(done)
            return
        if kkind == I64:
            slot = root.dict_find_int_slot(container, kval)
            is_hit = b.and_(b.icmp_unsigned('!=', slot, null), b.icmp_unsigned('!=', slot, miss_sentinel))
            is_miss = b.icmp_unsigned('==', slot, miss_sentinel)
            hit_blk = b.append_basic_block('distore_hit_%d' % pc)
            miss_or_fb = b.append_basic_block('distore_mfb_%d' % pc)
            ins_blk = b.append_basic_block('distore_ins_%d' % pc)
            fb_blk = b.append_basic_block('distore_fb_%d' % pc)
            done = b.append_basic_block('distore_done_%d' % pc)
            b.cbranch(is_hit, hit_blk, miss_or_fb).set_weights([100, 100])
            b.position_at_end(hit_blk)
            slot_p = b.bitcast(slot, root.p.as_pointer())
            old = b.load(slot_p)
            self.guard(root.safe_release(old), pc, before)
            _store_into_slot(slot_p, old, done)
            b.position_at_end(miss_or_fb)
            b.cbranch(is_miss, ins_blk, fb_blk).set_weights([1000, 1])
            b.position_at_end(ins_blk)
            # Definite miss on combined general table: no existing value to release,
            # no key __eq__ on probe chain. Insert directly via PyDict_SetItem.
            kobj_i = root.box_int(kval)
            self.guard(b.icmp_unsigned('!=', kobj_i, null), pc, before)
            status_i = _set_item_call(kobj_i)
            root.decref(kobj_i)
            with b.if_then(b.icmp_signed('<', status_i, ir.Constant(root.i32, 0)), likely=False):
                root.call('Py_FatalError', ir.VoidType(), [root.cstring(b'typed tier: dict set failed')])
            b.branch(done)
            b.position_at_end(fb_blk)
            self.exit_to(pc, before)
            b.position_at_end(done)
            return
        self.guard(root.dict_lookup_safe(container), pc, before)
        kowned = False
        if kkind == F64:
            kobj = root.box(kkind, kval)
            self.guard(b.icmp_unsigned('!=', kobj, null), pc, before)
            kowned = True
        elif kkind == BOOL:
            kobj = b.select(kval, root.addr(True), root.addr(False))
        else:
            raise UnsupportedBytecode('typed tier: dict store key kind %s' % kkind)
        old_s = root.call('PyDict_GetItemWithError', root.p, [container, kobj])
        has_old = b.icmp_unsigned('!=', old_s, null)
        ok_rel = self.release_ok(has_old, old_s)
        if kowned:
            # Release kobj before guarding so a deopt never leaks the boxed key.
            with b.if_then(b.not_(ok_rel), likely=False):
                root.decref(kobj)
                self.exit_to(pc, before)
        else:
            self.guard(ok_rel, pc, before)
        status = _set_item_call(kobj)
        if kowned:
            root.decref(kobj)
        with b.if_then(b.icmp_signed('<', status, ir.Constant(root.i32, 0)), likely=False):
            root.call('Py_FatalError', ir.VoidType(), [root.cstring(b'typed tier: dict set failed')])

    def read_float_item(self, container_id, container, index, index_id, pc, before):
        """container[index] as a double: adopted list or array('d') -> one load; else boxed exact float."""
        root, b = self.root, self.root.b
        fb = self.plan.feedback.get(pc, '')
        if fb == 'BINARY_OP':
            # Contiguous array('d') / array('f') guard so LLVM LICM hoists ob_type, ob_descr, ob_size, ob_item.
            self.guard(root.type_is(container, _ARRAY_TYPE), pc, before)
            descr = root.load(container, 40, root.p)
            tc = root.load(descr, 0, root.i32)
            is_d = b.icmp_unsigned('==', tc, ir.Constant(root.i32, ord('d')))
            is_f = b.icmp_unsigned('==', tc, ir.Constant(root.i32, ord('f')))
            self.guard(b.or_(is_d, is_f), pc, before)
            size = root.load(container, 16)
            at = index if self.is_nonneg(index_id) else b.select(b.icmp_signed('<', index, root.const(0)), b.add(index, size), index)
            self.guard(b.icmp_unsigned('<', at, size), pc, before)
            raw = root.load(container, 24, root.p)
            d_blk = b.append_basic_block('arr_dread_%d' % pc)
            f_blk = b.append_basic_block('arr_fread_%d' % pc)
            done = b.append_basic_block('arr_frdone_%d' % pc)
            b.cbranch(is_d, d_blk, f_blk).set_weights([1000, 1])
            b.position_at_end(d_blk)
            vd = b.load(b.gep(b.bitcast(raw, root.dbl.as_pointer()), [at]))
            b.branch(done)
            b.position_at_end(f_blk)
            vf = b.fpext(b.load(b.gep(b.bitcast(raw, ir.FloatType().as_pointer()), [at])), root.dbl)
            b.branch(done)
            b.position_at_end(done)
            res = b.phi(root.dbl)
            res.add_incoming(vd, d_blk); res.add_incoming(vf, f_blk)
            return res
        if not self.use_float_shadows:
            item = self._plain_seq_item(container, index, index_id, pc, before)
            self.vals['__item_%d' % pc] = (OBJ, item)
            return self.as_f64('__item_%d' % pc, pc, before, ints=False)
        shadow = self._get_shadow(container_id, container, kind='float')
        hit = b.append_basic_block('shadow_read_%d' % pc)
        plain = b.append_basic_block('plain_read_%d' % pc)
        joined = b.append_basic_block('read_done_%d' % pc)
        b.cbranch(b.icmp_unsigned('!=', shadow, ir.Constant(root.dbl.as_pointer(), None)), hit, plain).set_weights([1000, 1])
        b.position_at_end(hit)
        size = root.load(container, 16)
        at = index if self.is_nonneg(index_id) else b.select(b.icmp_signed('<', index, root.const(0)), b.add(index, size), index)
        self.guard(b.icmp_unsigned('<', at, size), pc, before)
        fast = b.load(b.gep(shadow, [at]))
        hit_end = b.block
        b.branch(joined)
        b.position_at_end(plain)
        item = self._plain_seq_item(container, index, index_id, pc, before)
        self.vals['__item_%d' % pc] = (OBJ, item)
        slow = self.as_f64('__item_%d' % pc, pc, before, ints=False)
        plain_end = b.block
        b.branch(joined)
        b.position_at_end(joined)
        value = b.phi(root.dbl)
        value.add_incoming(fast, hit_end); value.add_incoming(slow, plain_end)
        return value

    def read_int_item(self, container_id, container, index, index_id, pc, before):
        """container[index] as an int64: int-adopted list or bytes/bytearray/array('q'/'l'/'i'/'B') -> one load."""
        root, b = self.root, self.root.b
        fb = self.plan.feedback.get(pc, '')
        if fb == 'BINARY_OP':
            nonneg = self.is_nonneg(index_id)
            is_bytes = root.type_is(container, bytes)
            bytes_blk = b.append_basic_block('bytes_iread_%d' % pc)
            chk_arr = b.append_basic_block('chk_arr_iread_%d' % pc)
            arr_blk = b.append_basic_block('arr_iread_%d' % pc)
            arr_q = b.append_basic_block('arr_qread_%d' % pc)
            chk_i = b.append_basic_block('chk_arri_%d' % pc)
            arr_i = b.append_basic_block('arr_i32read_%d' % pc)
            chk_b = b.append_basic_block('chk_arrb_%d' % pc)
            arr_b = b.append_basic_block('arr_u8read_%d' % pc)
            ba_blk = b.append_basic_block('ba_iread_%d' % pc)
            joined = b.append_basic_block('iread_buf_done_%d' % pc)
            b.cbranch(is_bytes, bytes_blk, chk_arr)
            b.position_at_end(bytes_blk)
            size = root.load(container, 16)
            at = index if nonneg else b.select(b.icmp_signed('<', index, root.const(0)), b.add(index, size), index)
            self.guard(b.icmp_unsigned('<', at, size), pc, before)
            v_bytes = b.zext(b.load(b.gep(container, [b.add(at, root.const(32))])), root.word)
            bytes_end = b.block
            b.branch(joined)
            b.position_at_end(chk_arr)
            b.cbranch(root.type_is(container, _ARRAY_TYPE), arr_blk, ba_blk)
            b.position_at_end(arr_blk)
            size = root.load(container, 16)
            at = index if nonneg else b.select(b.icmp_signed('<', index, root.const(0)), b.add(index, size), index)
            self.guard(b.icmp_unsigned('<', at, size), pc, before)
            tc = root.load(root.load(container, 40, root.p), 0, root.i32)
            raw = root.load(container, 24, root.p)
            is_q = b.icmp_unsigned('==', tc, ir.Constant(root.i32, ord('q')))
            if ctypes.sizeof(ctypes.c_long) == 8:
                is_q = b.or_(is_q, b.icmp_unsigned('==', tc, ir.Constant(root.i32, ord('l'))))
            b.cbranch(is_q, arr_q, chk_i).set_weights([1000, 1])
            b.position_at_end(arr_q)
            v_q = b.load(b.gep(b.bitcast(raw, root.word.as_pointer()), [at]))
            arr_q_end = b.block
            b.branch(joined)
            b.position_at_end(chk_i)
            is_i32 = b.icmp_unsigned('==', tc, ir.Constant(root.i32, ord('i')))
            if ctypes.sizeof(ctypes.c_long) == 4:
                is_i32 = b.or_(is_i32, b.icmp_unsigned('==', tc, ir.Constant(root.i32, ord('l'))))
            b.cbranch(is_i32, arr_i, chk_b)
            b.position_at_end(arr_i)
            v_i = b.sext(b.load(b.gep(b.bitcast(raw, root.i32.as_pointer()), [at])), root.word)
            arr_i_end = b.block
            b.branch(joined)
            b.position_at_end(chk_b)
            self.guard(b.icmp_unsigned('==', tc, ir.Constant(root.i32, ord('B'))), pc, before)
            b.branch(arr_b)
            b.position_at_end(arr_b)
            v_b = b.zext(b.load(b.gep(raw, [at])), root.word)
            arr_b_end = b.block
            b.branch(joined)
            b.position_at_end(ba_blk)
            self.guard(root.type_is(container, bytearray), pc, before)
            size = root.load(container, 16)
            at = index if nonneg else b.select(b.icmp_signed('<', index, root.const(0)), b.add(index, size), index)
            self.guard(b.icmp_unsigned('<', at, size), pc, before)
            v_ba = b.zext(b.load(b.gep(root.load(container, 40, root.p), [at])), root.word)
            ba_end = b.block
            b.branch(joined)
            b.position_at_end(joined)
            res = b.phi(root.word)
            for val, blk in ((v_bytes, bytes_end), (v_ba, ba_end), (v_q, arr_q_end),
                             (v_i, arr_i_end), (v_b, arr_b_end)):
                res.add_incoming(val, blk)
            return res
        if not self.use_int_shadows:
            item = self._plain_seq_item(container, index, index_id, pc, before)
            return self.unbox_int_guarded(item, pc, before)
        shadow = self._get_shadow(container_id, container, kind='int')
        hit = b.append_basic_block('ishadow_read_%d' % pc)
        plain = b.append_basic_block('iplain_read_%d' % pc)
        joined = b.append_basic_block('iread_done_%d' % pc)
        b.cbranch(b.icmp_unsigned('!=', shadow, ir.Constant(root.word.as_pointer(), None)), hit, plain).set_weights([1000, 1])
        b.position_at_end(hit)
        size = root.load(container, 16)
        at = index if self.is_nonneg(index_id) else b.select(b.icmp_signed('<', index, root.const(0)), b.add(index, size), index)
        self.guard(b.icmp_unsigned('<', at, size), pc, before)
        fast = b.load(b.gep(shadow, [at]))
        hit_end = b.block
        b.branch(joined)
        b.position_at_end(plain)
        item = self._plain_seq_item(container, index, index_id, pc, before)
        value = self.unbox_int_guarded(item, pc, before)
        plain_end = b.block
        b.branch(joined)
        b.position_at_end(joined)
        result = b.phi(root.word)
        result.add_incoming(fast, hit_end); result.add_incoming(value, plain_end)
        return result

    def unpack_floats(self, obj_id, obj, n, pc, before):
        """UNPACK_SEQUENCE straight into float locals: adopted list -> n loads."""
        root, b = self.root, self.root.b
        if not self.use_float_shadows:
            is_tuple = root.type_is(obj, tuple)
            is_list = root.type_is(obj, list)
            self.guard(b.or_(is_tuple, is_list), pc, before)
            self.guard(b.icmp_unsigned('==', root.load(obj, 16), root.const(n)), pc, before)
            items = b.bitcast(b.select(is_tuple, b.gep(obj, [root.const(32)]), root.load(obj, 24, root.p)), root.p.as_pointer())
            out = []
            for i in range(n):
                self.vals['__unpack_%d_%d' % (pc, i)] = (OBJ, b.load(b.gep(items, [root.const(n - 1 - i)])))
                out.append((F64, self.as_f64('__unpack_%d_%d' % (pc, i), pc, before, ints=False)))
            return out
        shadow = self._get_shadow(obj_id, obj, kind='float')
        hit = b.append_basic_block('shadow_unpack_%d' % pc)
        plain = b.append_basic_block('plain_unpack_%d' % pc)
        joined = b.append_basic_block('unpacked_%d' % pc)
        b.cbranch(b.icmp_unsigned('!=', shadow, ir.Constant(root.dbl.as_pointer(), None)), hit, plain).set_weights([1000, 1])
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
        if kind in (I64, F64, NUM, VCHAR):
            return self.root.box(kind, v), True
        raise UnsupportedBytecode('typed tier: cannot pass %s to C' % kind)

    # ---- deopt -----------------------------------------------------------------
    def materialize(self, value_id):
        """Interpreter stack word for a value (cold path)."""
        root, b = self.root, self.root.b
        kind, v = self.get(value_id)
        resolved = self.plan.alias.get(value_id, value_id)
        if kind == VRANGE_ITER:
            s = self.iter_state[resolved]
            lt, off = self.range_offsets()
            return root.materialize_vrange(s[0], s[1], s[2], lt, off)
        if kind == VSEQ_SLICE_ITER:
            s = self.iter_state[resolved]
            return root.materialize_vseq_slice(s[0], s[1], s[2], s[3])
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
            if resolved in self.fast_borrows:
                return b.or_(b.ptrtoint(v, root.word), root.const(root.layout['tag_refcnt']))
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
        return root.frame_word(kind, v)

    def publish_frame(self):
        """Share local writes while leaving the stack and PC at the call site."""
        root, b = self.root, self.b
        fields = self._shared_frame_fields()
        if not fields:
            self.materialize_locals()
            return

        def emit(builder, args):
            temp = _Body(root, self.plan, args={}, frame_backed=True)
            for value, field in zip(args[1:], temp._frame_fields(), strict=True):
                builder.store(value, field)
            temp.materialize_locals(args[0])
            builder.ret_void()

        root._frame_helper('typed_publish_frame', ir.VoidType(),
                           (root.locals_pointer, *(b.load(p) for p in fields)),
                           emit, inline_once=True)

    def materialize_locals(self, locals_pointer=None):
        root, b = self.root, self.root.b
        if locals_pointer is None:
            locals_pointer = root.locals_pointer
        if self.frame_backed:
            for slot, (kind, storage, flag) in self.slots.items():
                place = b.gep(locals_pointer, [root.const(slot)])
                if kind == OWN:
                    with b.if_then(self.is_bound(slot)):
                        b.store(root.stack_ref(b.load(storage)), place)   # slot was cleared at entry
                    continue
                with b.if_then(self.is_dirty(slot)):
                    if kind == VNTUP:
                        shape = self.plan.vntup_slot_shapes[slot]
                        value = tuple((ek, b.load(x)) for ek, x in zip(shape, storage))
                    elif kind == VOBJ:
                        cls, _flds, ekinds = self.plan.vobj_slot_shapes[slot]
                        value = (cls, tuple((ek, b.load(x)) for ek, x in zip(ekinds, storage)))
                    else:
                        value = tuple(b.load(x) for x in storage) if kind in (NUM, VSTR, VCOMPLEX) else b.load(storage)
                    root.replace_local(place, root.frame_word(kind, value))
            return
        for slot, (kind, storage, flag) in self.slots.items():
            with b.if_then(self.is_bound(slot)):
                if kind in (NUM, VSTR, VCOMPLEX):
                    obj = root.box(kind, tuple(b.load(s) for s in storage))
                elif kind == VNTUP:
                    shape = self.plan.vntup_slot_shapes[slot]
                    obj = root.box(VNTUP, tuple((ek, b.load(s)) for ek, s in zip(shape, storage)))
                elif kind == VOBJ:
                    cls, _flds, ekinds = self.plan.vobj_slot_shapes[slot]
                    obj = root.box(VOBJ, (cls, tuple((ek, b.load(s)) for ek, s in zip(ekinds, storage))))
                elif kind == OBJ:
                    obj = b.load(storage)
                    root.incref(obj)
                elif kind == OWN:
                    obj = b.load(storage)               # ownership moves to the frame
                else:
                    obj = root.box(kind, b.load(storage))
                b.store(root.stack_ref(obj), b.gep(locals_pointer, [root.const(slot)]))

    def hand_owned_locals_to_frame(self):
        """At RETURN_VALUE: CPython clears frame locals in order, so it releases them exactly."""
        root, b = self.root, self.root.b
        for slot, (kind, storage, flag) in self.slots.items():
            if kind == OWN:
                with b.if_then(self.is_bound(slot)):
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
    def __init__(self, plan, entry=None, event=1, *, cache=None, opt_level=3, routes=None,
                 dispatch_budget=False):
        self.plan = plan
        self.dispatch_budget = dispatch_budget
        self.routes = routes
        self.opt_level = opt_level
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

    def exact_type_in(self, obj, types):
        result = ir.Constant(ir.IntType(1), 0)
        for typ in types:
            result = self.b.or_(result, self.type_is(obj, typ))
        return result

    def all_exact(self, values, types):
        result = ir.Constant(ir.IntType(1), 1)
        for value in values:
            result = self.b.and_(result, self.exact_type_in(value, types))
        return result

    def is_defaultdict(self, obj):
        if self.relocations is None:
            return self.type_is(obj, _DEFAULTDICT_TYPE)
        # A missing runtime type may be replaced by a sentinel only in this guard.
        name = self.relocations.runtime_symbol('collections.defaultdict', _DEFAULTDICT_TYPE)
        return self.b.icmp_unsigned('==', self.load(obj, 8, self.p), self._extern_address(name))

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
        if kind in (I64, VCHAR): return self.word
        if kind == BOOL: return ir.IntType(1)
        if kind == VTUP: return ir.LiteralStructType([self.word, self.p])
        if kind == MAYBE: return self.p
        if kind in (VSLICE, VSUB, VCOPY): raise UnsupportedBytecode('typed tier: virtual slice across blocks')
        return self.p

    def cstring(self, data):
        cache = getattr(self, '_cstrings', None)
        if cache is None:
            cache = self._cstrings = {}
        g = cache.get(data)
        if g is None:
            raw = data + b'\0'
            module = self.b.module
            g = ir.GlobalVariable(module, ir.ArrayType(ir.IntType(8), len(raw)), 'str_%d' % len(module.globals))
            g.global_constant = True
            g.initializer = ir.Constant(g.type.pointee, bytearray(raw))
            cache[data] = g
        return self.b.bitcast(g, self.p)

    def unbox_int(self, obj):
        """Exact compact 0/1/2-digit int (|x| < 2**60) -> (i64 value, ok)."""
        b = self.b
        is_int = self.type_is(obj, int)
        origin = b.block
        then = b.append_basic_block('int_tag')
        two_blk = b.append_basic_block('int_2d')
        finish = b.append_basic_block('int_sign')
        done = b.append_basic_block('int_done')
        b.cbranch(is_int, then, done).set_weights([1000, 1])
        b.position_at_end(then)
        tag = self.load(obj, 16)
        compact = b.icmp_unsigned('<', tag, self.const(3 << 3))
        d0 = b.zext(self.load(obj, 24, self.i32), self.word)
        is_two = b.icmp_unsigned('==', b.lshr(tag, self.const(3)), self.const(2))
        then_end = b.block
        b.cbranch(is_two, two_blk, finish).set_weights([1, 1000])
        b.position_at_end(two_blk)
        d1 = b.zext(self.load(obj, 28, self.i32), self.word)
        mag2 = b.or_(d0, b.shl(d1, self.const(30)))
        two_end = b.block
        b.branch(finish)
        b.position_at_end(finish)
        mag = b.phi(self.word)
        mag.add_incoming(d0, then_end); mag.add_incoming(mag2, two_end)
        neg = b.icmp_unsigned('!=', b.and_(tag, self.const(2)), self.const(0))
        value_then = b.select(neg, b.sub(self.const(0), mag), mag)
        finish_end = b.block
        b.branch(done)
        b.position_at_end(done)
        value = b.phi(self.word); value.add_incoming(self.const(0), origin); value.add_incoming(value_then, finish_end)
        ok = b.phi(ir.IntType(1)); ok.add_incoming(ir.Constant(ir.IntType(1), 0), origin); ok.add_incoming(compact, finish_end)
        return value, ok

    def _reference_op(self, obj, name, operation):
        # Share the checked operation across trained frame sites. Keep
        # the ownership transfer and any finalizer at the original point.
        # Operations inside other helpers are already shared.
        if (self.cache is None or not self.cache.object_only
                or self.cache.training is None or self.opt_level != 3
                or self.b.function.name != 'body'):
            operation(obj)
            return

        def emit(builder, args):
            operation(args[0])
            builder.ret_void()

        self._frame_helper(name, ir.VoidType(), (obj,), emit, inline_once=True)

    def incref(self, obj):
        self._reference_op(obj, 'typed_incref', self._incref)

    def _incref(self, obj):
        b = self.b
        rc_ptr = self.field(obj, 0, self.i32)
        rc = b.load(rc_ptr)
        with b.if_then(b.icmp_signed('>=', rc, ir.Constant(self.i32, 0))):
            b.store(b.add(rc, ir.Constant(self.i32, 1)), rc_ptr)

    def decref(self, obj):
        self._reference_op(obj, 'typed_decref', self._decref)

    def _decref(self, obj):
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
            if self.shadow_ctx is None:
                self.emit_shadow_support(self.module)
            adopt_fn = self.adopt_fn if kind == 'float' else self.adopt_int_fn
            made = b.call(adopt_fn, [obj, self.shadow_ctx])
        else:
            made = ir.Constant(dptr, None)
        adopt_end = b.block
        b.branch(done)
        b.position_at_end(done)
        result = b.phi(dptr)
        result.add_incoming(items, hit_end)
        result.add_incoming(made, adopt_end)
        return result

    def emit_shadow_support(self, module):
        p, word, dbl = self.p, self.word, self.dbl
        dptr = dbl.as_pointer()
        context = ir.LiteralStructType([word, ir.ArrayType(p, SHADOW_MAX_LISTS), word,
                                        ir.ArrayType(word, SHADOW_ARENA)])
        with self.b.goto_entry_block():
            self.shadow_ctx = self.b.alloca(context, name='shadow_ctx')
        ctx_ptr = context.as_pointer()
        self.adopt_fn = ir.Function(module, ir.FunctionType(dptr, [p, ctx_ptr]), name='typed_adopt')
        self.restore_fn = ir.Function(module, ir.FunctionType(ir.VoidType(), [ctx_ptr]), name='typed_restore_all')
        iptr = word.as_pointer()
        self.adopt_int_fn = ir.Function(module, ir.FunctionType(iptr, [p, ctx_ptr]), name='typed_adopt_int')
        for fn in (self.adopt_fn, self.restore_fn, self.adopt_int_fn):
            fn.linkage = 'internal'
        for fn in (self.adopt_fn, self.adopt_int_fn):
            fn.calling_convention = 'preserve_allcc'
            fn.attributes.add('cold')
            fn.attributes.add('noinline')
        self.restore_fn.attributes.add('cold')
        self.restore_fn.attributes.add('noinline')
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
        if self.shadow_ctx is None:
            # A later block can adopt a list and loop back to this site.
            # Save the insertion point without emitting a speculative call.
            block = self.b.block
            self.pending_restores.append((block, block.instructions[-1] if block.instructions else None))
        else:
            self.b.call(self.restore_fn, [self.shadow_ctx])

    def finish_shadows(self):
        if self.shadow_ctx is None:
            return
        for block, previous in self.pending_restores:
            site = ir.IRBuilder(block)
            if previous is None:
                site.position_at_start(block)
            else:
                site.position_after(previous)
            site.call(self.restore_fn, [self.shadow_ctx])
        zero = ir.Constant(ir.IntType(32), 0)
        for index in (0, 2):
            self.b.store(self.const(0), self.b.gep(self.shadow_ctx, [zero, self.const(index, self.i32)]))

    def safe_release(self, obj, *, allow_small_int_dict=False):
        """i1: dropping one reference to obj cannot run Python code.

        The 99.9% fast path (refcount != 1: shared or immortal) stays inline; the
        sole-owner inspection is outlined to a cold preserve_allcc helper so PyDict_Next
        and list-item scan loops stay out of hot bodies and don't clobber registers.
        """
        b = self.b
        rc = self.load(obj, 0, self.i32)
        shared = b.icmp_signed('!=', rc, ir.Constant(self.i32, 1))        # >1, or immortal (negative)
        fast = b.block
        slow_block = b.append_basic_block('release_slow')
        done = b.append_basic_block('release_done')
        b.cbranch(shared, done, slow_block).set_weights([1000, 1])
        b.position_at_end(slow_block)
        slow_ok = b.call(self._safe_release_slow_fn(allow_small_int_dict), [obj])
        slow_end = b.block
        b.branch(done)
        b.position_at_end(done)
        result = b.phi(ir.IntType(1))
        result.add_incoming(ir.Constant(ir.IntType(1), 1), fast)
        result.add_incoming(slow_ok, slow_end)
        return result

    def _safe_release_slow_fn(self, allow_small_int_dict):
        module = self.b.module
        name = 'typed_safe_release_dict_slow' if allow_small_int_dict else 'typed_safe_release_slow'
        if name in module.globals:
            return module.globals[name]
        fn = ir.Function(module, ir.FunctionType(ir.IntType(1), [self.p]), name=name)
        fn.linkage = 'internal'
        fn.calling_convention = 'preserve_allcc'
        fn.attributes.add('cold')
        fn.attributes.add('noinline')
        obj = fn.args[0]
        saved = self.b
        b = self.b = ir.IRBuilder(fn.append_basic_block('entry'))
        number = b.or_(self.type_is(obj, int), self.type_is(obj, float))
        number = b.or_(number, b.or_(self.type_is(obj, str), self.type_is(obj, bytes)))   # no finalizer, no contents
        trivial = b.or_(b.icmp_unsigned('==', obj, self.addr(None)),
                        b.or_(self.type_is(obj, slice), self.type_is(obj, range)))
        origin = b.block
        check_count = b.append_basic_block('release_count')
        cnt_fields = b.append_basic_block('release_cnt_fields')
        check_method = b.append_basic_block('release_method')
        check_list = b.append_basic_block('release_list')
        done = b.append_basic_block('release_done')
        b.cbranch(b.or_(number, trivial), done, check_count)
        b.position_at_end(check_count)
        b.cbranch(self.type_is(obj, _COUNT_TYPE), cnt_fields, check_method)
        b.position_at_end(cnt_fields)
        cnt_fast = b.icmp_unsigned('==', self.load(obj, 24, self.p), ir.Constant(self.p, None))
        b.cbranch(cnt_fast, done, check_method)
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
        result.add_incoming(ir.Constant(ir.IntType(1), 1), cnt_fields)
        result.add_incoming(ir.Constant(ir.IntType(1), 1), method_end)
        if allow_small_int_dict:
            result.add_incoming(dict_ok, dict_end)
        result.add_incoming(ir.Constant(ir.IntType(1), 0), not_list)
        result.add_incoming(list_ok, list_end)
        b.ret(result)
        self.b = saved
        return fn

    def _simd_sum_fn(self, elem_kind):
        """Internal 256-element chunked SIMD integer sum helper with exact overflow proof.

        elem_kind in ('i64', 'i32', 'u8'). Returns count of elements safely summed (<= n)
        and writes the updated accumulator to *out_s.
        """
        module = self.b.module
        name = 'typed_simd_sum_' + elem_kind
        if name in module.globals:
            return module.globals[name]
        word, p, i32 = self.word, self.p, self.i32
        elem_ty = word if elem_kind == 'i64' else i32 if elem_kind == 'i32' else ir.IntType(8)
        fn = ir.Function(module, ir.FunctionType(word, [elem_ty.as_pointer(), word, word, p, word.as_pointer()]), name=name)
        fn.linkage = 'internal'
        ptr, n, s_in, thread, out_s = fn.args
        ptr.add_attribute('noalias')
        out_s.add_attribute('noalias')
        saved = self.b
        b = self.b = ir.IRBuilder(fn.append_basic_block('entry'))
        outer = fn.append_basic_block('outer')
        chk_ovf = fn.append_basic_block('chk_ovf')
        inner = fn.append_basic_block('inner')
        commit = fn.append_basic_block('commit')
        ret_blk = fn.append_basic_block('ret')
        b.branch(outer)

        b.position_at_end(outer)
        i = b.phi(word); i.add_incoming(self.const(0), fn.entry_basic_block)
        s = b.phi(word); s.add_incoming(s_in, fn.entry_basic_block)
        rem = b.sub(n, i)
        # Check remaining > 0, no pending eval_breaker event, and |s| < 2^61 before each 256-elem chunk.
        breaker = b.load_atomic(self.field(thread, self.layout['thread_eval_breaker_offset'], word), 'monotonic', 8)
        no_ev = b.icmp_unsigned('==', b.and_(breaker, self.const(self.layout['eval_events_mask'])), self.const(0))
        s_safe = b.icmp_unsigned('<', b.add(s, self.const(1 << 61)), self.const(1 << 62))
        more = b.and_(b.icmp_signed('>', rem, self.const(0)), b.and_(no_ev, s_safe))
        b.cbranch(more, chk_ovf, ret_blk).set_weights([100, 1])

        b.position_at_end(chk_ovf)
        chunk = b.select(b.icmp_signed('>', rem, self.const(256)), self.const(256), rem)
        end = b.add(i, chunk)
        b.branch(inner)

        b.position_at_end(inner)
        j = b.phi(word); j.add_incoming(i, chk_ovf)
        csum = b.phi(word); csum.add_incoming(self.const(0), chk_ovf)
        ovf = b.phi(word); ovf.add_incoming(self.const(0), chk_ovf)
        raw = b.load(b.gep(ptr, [j]))
        val = raw if elem_kind == 'i64' else b.sext(raw, word) if elem_kind == 'i32' else b.zext(raw, word)
        csum_n = b.add(csum, val)
        if elem_kind == 'i64':
            # Unsigned (val + 2^53) >> 54 == 0 iff -2^53 <= val < 2^53; 256 * 2^53 = 2^61 -> no overflow possible!
            ovf_n = b.or_(ovf, b.lshr(b.add(val, self.const(1 << 53)), self.const(54)))
        else:
            ovf_n = ovf
        j_n = b.add(j, self.const(1))
        j.add_incoming(j_n, inner); csum.add_incoming(csum_n, inner); ovf.add_incoming(ovf_n, inner)
        b.cbranch(b.icmp_signed('<', j_n, end), inner, commit)

        b.position_at_end(commit)
        if elem_kind == 'i64':
            ok = b.icmp_unsigned('==', ovf_n, self.const(0))
            upd = fn.append_basic_block('upd')
            b.cbranch(ok, upd, ret_blk).set_weights([1000, 1])
            b.position_at_end(upd)
            s_n = b.add(s, csum_n)
            i.add_incoming(end, upd); s.add_incoming(s_n, upd)
            b.branch(outer)
        else:
            s_n = b.add(s, csum_n)
            i.add_incoming(end, commit); s.add_incoming(s_n, commit)
            b.branch(outer)

        b.position_at_end(ret_blk)
        b.store(s, out_s)
        b.ret(i)
        self.b = saved
        return fn

    def _chunked_dot_f64_fn(self):
        """Internal 256-element chunked strict IEEE 754 float64 dot product helper."""
        module = self.b.module
        name = 'typed_chunked_dot_f64'
        if name in module.globals:
            return module.globals[name]
        word, dbl, p = self.word, self.dbl, self.p
        dptr = dbl.as_pointer()
        fn = ir.Function(module, ir.FunctionType(word, [dptr, dptr, word, dbl, p, dptr]), name=name)
        fn.linkage = 'internal'
        pa, pb, n, s_in, thread, out_s = fn.args
        out_s.add_attribute('noalias')
        saved = self.b
        b = self.b = ir.IRBuilder(fn.append_basic_block('entry'))
        outer = fn.append_basic_block('outer')
        prep = fn.append_basic_block('prep')
        inner = fn.append_basic_block('inner')
        ret_blk = fn.append_basic_block('ret')
        b.branch(outer)

        b.position_at_end(outer)
        i = b.phi(word); i.add_incoming(self.const(0), fn.entry_basic_block)
        s = b.phi(dbl); s.add_incoming(s_in, fn.entry_basic_block)
        rem = b.sub(n, i)
        breaker = b.load_atomic(self.field(thread, self.layout['thread_eval_breaker_offset'], word), 'monotonic', 8)
        no_ev = b.icmp_unsigned('==', b.and_(breaker, self.const(self.layout['eval_events_mask'])), self.const(0))
        b.cbranch(b.and_(b.icmp_signed('>', rem, self.const(0)), no_ev), prep, ret_blk).set_weights([100, 1])

        b.position_at_end(prep)
        chunk = b.select(b.icmp_signed('>', rem, self.const(256)), self.const(256), rem)
        end = b.add(i, chunk)
        b.branch(inner)

        b.position_at_end(inner)
        j = b.phi(word); j.add_incoming(i, prep)
        acc = b.phi(dbl); acc.add_incoming(s, prep)
        prod = b.fmul(b.load(b.gep(pa, [j])), b.load(b.gep(pb, [j])))
        acc_n = b.fadd(acc, prod)
        j_n = b.add(j, self.const(1))
        j.add_incoming(j_n, inner); acc.add_incoming(acc_n, inner)
        i.add_incoming(end, inner); s.add_incoming(acc_n, inner)
        b.cbranch(b.icmp_signed('<', j_n, end), inner, outer)

        b.position_at_end(ret_blk)
        b.store(s, out_s)
        b.ret(i)
        self.b = saved
        return fn

    def _build_simd_f64_map_fn(self, y_slot, all_bufs, scalar_slots, expr):
        """Internal 256-element chunked noalias float64 elementwise map helper (auto-vectorizes with AVX2/512)."""
        module = self.b.module
        word, dbl, p = self.word, self.dbl, self.p
        dptr = dbl.as_pointer()
        name = 'typed_simd_f64_map_%d' % len(module.globals)
        arg_types = [dptr] * len(all_bufs) + [dbl] * len(scalar_slots) + [word, p]
        fn = ir.Function(module, ir.FunctionType(word, arg_types), name=name)
        fn.linkage = 'internal'
        buf_args = {sl: fn.args[k] for k, sl in enumerate(all_bufs)}
        for sl, a in buf_args.items():
            a.add_attribute('noalias')
        sc_args = {sl: fn.args[len(all_bufs) + k] for k, sl in enumerate(scalar_slots)}
        n, thread = fn.args[-2], fn.args[-1]
        saved = self.b
        b = self.b = ir.IRBuilder(fn.append_basic_block('entry'))
        outer = fn.append_basic_block('outer')
        prep = fn.append_basic_block('prep')
        inner = fn.append_basic_block('inner')
        ret_blk = fn.append_basic_block('ret')
        b.branch(outer)

        b.position_at_end(outer)
        i = b.phi(word); i.add_incoming(self.const(0), fn.entry_basic_block)
        rem = b.sub(n, i)
        breaker = b.load_atomic(self.field(thread, self.layout['thread_eval_breaker_offset'], word), 'monotonic', 8)
        no_ev = b.icmp_unsigned('==', b.and_(breaker, self.const(self.layout['eval_events_mask'])), self.const(0))
        b.cbranch(b.and_(b.icmp_signed('>', rem, self.const(0)), no_ev), prep, ret_blk).set_weights([100, 1])

        b.position_at_end(prep)
        chunk = b.select(b.icmp_signed('>', rem, self.const(256)), self.const(256), rem)
        end = b.add(i, chunk)
        b.branch(inner)

        b.position_at_end(inner)
        j = b.phi(word); j.add_incoming(i, prep)
        def emit_e(e):
            if e[0] == 'read':
                return b.load(b.gep(buf_args[e[1]], [j]))
            if e[0] == 'local':
                return sc_args[e[1]]
            if e[0] == 'const_f':
                return ir.Constant(dbl, e[1])
            lv, rv = emit_e(e[2]), emit_e(e[3])
            if e[1] == '+': return b.fadd(lv, rv)
            if e[1] == '-': return b.fsub(lv, rv)
            return b.fmul(lv, rv)
        b.store(emit_e(expr), b.gep(buf_args[y_slot], [j]))
        j_n = b.add(j, self.const(1))
        j.add_incoming(j_n, inner)
        i.add_incoming(end, inner)
        b.cbranch(b.icmp_signed('<', j_n, end), inner, outer)

        b.position_at_end(ret_blk)
        b.ret(i)
        self.b = saved
        return fn

    def _frame_helper(self, name, result, args, emit, *, cold=False, inline_once=False):
        """Emit one module-private frame operation per fixed signature."""
        caller = self.b
        fn = caller.module.globals.get(name)
        if fn is None:
            signature = ir.FunctionType(result, [arg.type for arg in args])
            fn = ir.Function(caller.module, signature, name=name)
            fn.linkage = 'internal'
            if not inline_once:
                fn.attributes.add('noinline')
            if cold:
                fn.attributes.add('cold')
            self.b = ir.IRBuilder(fn.append_basic_block('entry'))
            try:
                emit(self.b, fn.args)
            finally:
                self.b = caller
        elif inline_once:
            # Once a second site shares the helper, keep one copy through
            # optimization. LLVM may inline helpers with only one caller.
            fn.attributes.add('noinline')
        return caller.call(fn, args)

    def reload_int(self, obj):
        """Keep both the exact integer and its validity bit across the call."""
        pair = ir.LiteralStructType([self.word, ir.IntType(1)])

        def emit(b, args):
            value, ok = self.unbox_int(args[0])
            result = b.insert_value(ir.Constant(pair, ir.Undefined), value, 0)
            b.ret(b.insert_value(result, ok, 1))

        result = self._frame_helper('typed_reload_i64', pair, (obj,), emit)
        return self.b.extract_value(result, 0), self.b.extract_value(result, 1)

    def take_local(self, place, word, *, shared):
        """Transfer a validated frame word, owning any borrowed reference."""
        def take(b, args):
            slot, ref = args
            null = self.const(self.layout['null_bits'])
            with b.if_then(b.icmp_unsigned('!=', ref, null)):
                with b.if_then(b.icmp_unsigned('!=', b.and_(ref, self.const(1)), self.const(0))):
                    self.incref(self.raw(ref))
                b.store(null, slot)

        def emit(b, args):
            take(b, args)
            b.ret_void()

        if shared:
            self._frame_helper('typed_take_local', ir.VoidType(), (place, word), emit)
        else:
            take(self.b, (place, word))

    def frame_word(self, kind, value):
        """Box an owned stack word for a local or operand stack slot."""
        # Tuple layouts and virtual classes carry site-specific information.
        if kind not in (I64, F64, VCHAR, NUM, VSTR, VCOMPLEX):
            return self.stack_ref(self.box(kind, value))
        packed = kind in (NUM, VSTR, VCOMPLEX)

        def emit(b, args):
            obj = self.box(kind, args if packed else args[0])
            b.ret(self.stack_ref(obj))

        return self._frame_helper('typed_frame_' + kind, self.word,
                                  value if packed else (value,), emit)

    def replace_local(self, place, word):
        """Publish the new reference before releasing the previous one."""
        def emit(b, args):
            slot, new = args
            old = b.load(slot)
            b.store(new, slot)
            with b.if_then(b.icmp_unsigned('!=', old, self.const(self.layout['null_bits']))):
                self.decref(self.raw(old))
            b.ret_void()

        self._frame_helper('typed_replace_local', ir.VoidType(), (place, word), emit)

    def materialize_vrange(self, start, length, step, lt, off):
        """Cold outlined helper to materialize a virtual range_iterator stack word."""
        def emit(b, args):
            obj = self.call('PyObject_GetIter', self.p, [self.addr(_EMPTY_RANGE)])
            self.check_alloc(obj)
            for field, arg in zip(('start', 'len', 'step'), args):
                value = b.trunc(arg, lt) if lt.width < self.word.width else arg
                b.store(value, self.field(obj, off[field], lt))
            b.ret(self.stack_ref(obj))

        return self._frame_helper('typed_materialize_vrange', self.word,
                                  (start, length, step), emit, cold=True)

    def materialize_vseq_slice(self, index, stop, seq, is_list):
        """Cold outlined helper to materialize a virtual sequence-slice iterator stack word."""
        def emit(b, args):
            idx_a, stop_a, seq_a, is_l = args
            lst_bb = b.append_basic_block('lst')
            tup_bb = b.append_basic_block('tup')
            dn_bb = b.append_basic_block('dn')
            b.cbranch(is_l, lst_bb, tup_bb)
            b.position_at_end(lst_bb)
            r_lst = self.call('PyList_GetSlice', self.p, [seq_a, idx_a, stop_a])
            lst_end = b.block
            b.branch(dn_bb)
            b.position_at_end(tup_bb)
            r_tup = self.call('PyTuple_GetSlice', self.p, [seq_a, idx_a, stop_a])
            tup_end = b.block
            b.branch(dn_bb)
            b.position_at_end(dn_bb)
            rem = b.phi(self.p)
            rem.add_incoming(r_lst, lst_end)
            rem.add_incoming(r_tup, tup_end)
            self.check_alloc(rem)
            it = self.call('PyObject_GetIter', self.p, [rem])
            self.check_alloc(it)
            self.decref(rem)
            self.decref(seq_a)
            b.ret(self.stack_ref(it))

        return self._frame_helper('typed_materialize_vseq_slice', self.word,
                                  (index, stop, seq, is_list), emit, cold=True)

    def dict_find_unicode_slot(self, d, k):
        """Return &ep->me_value (i8*) if found in combined unicode dict, (i8*)-1 on definite miss,
        or NULL to fall back to PyDict_GetItemWithError."""
        return self.b.call(self._dict_find_unicode_slot_fn(), [d, k])

    def _dict_find_unicode_slot_fn(self):
        module = self.b.module
        name = 'typed_dict_find_unicode_slot'
        if name in module.globals:
            return module.globals[name]
        fn = ir.Function(module, ir.FunctionType(self.p, [self.p, self.p]), name=name)
        fn.linkage = 'internal'
        d, k = fn.args
        saved = self.b
        b = self.b = ir.IRBuilder(fn.append_basic_block('entry'))
        p, word, i8, i16, i32 = self.p, self.word, ir.IntType(8), ir.IntType(16), self.i32
        null = ir.Constant(p, None)
        miss = self.const((1 << 64) - 1).inttoptr(p)
        fallback = fn.append_basic_block('fallback')
        probe_init = fn.append_basic_block('probe_init')
        # Require combined unicode table (ma_values == NULL, dk_kind == 1) and cached str hash != -1.
        ma_values = self.load(d, 40, p)
        keys = self.load(d, 32, p)
        dk_kind = self.load(keys, 10, i8)
        h = self.load(k, 24, word)
        ok = b.and_(b.icmp_unsigned('==', ma_values, null),
                    b.and_(b.icmp_unsigned('==', dk_kind, ir.Constant(i8, 1)),
                           b.icmp_signed('!=', h, self.const(-1))))
        b.cbranch(ok, probe_init, fallback).set_weights([1000, 1])

        b.position_at_end(probe_init)
        log2_size = b.zext(self.load(keys, 8, i8), word)
        log2_ibytes = b.zext(self.load(keys, 9, i8), word)
        mask = b.sub(b.shl(self.const(1), log2_size), self.const(1))
        indices = b.gep(keys, [self.const(32)])
        entries = b.gep(indices, [b.shl(self.const(1), log2_ibytes)])
        k_len = self.load(k, 16, word)
        k_state = self.load(k, 32, i32)
        k_ascii = b.icmp_unsigned('==', b.and_(k_state, ir.Constant(i32, 0x60)), ir.Constant(i32, 0x60))
        init_idx = b.and_(h, mask)
        init_end = b.block
        loop = fn.append_basic_block('probe_loop')
        b.branch(loop)

        b.position_at_end(loop)
        idx = b.phi(word); idx.add_incoming(init_idx, init_end)
        perturb = b.phi(word); perturb.add_incoming(h, init_end)
        # Load signed index according to dk_log2_size (<8: i8, <16: i16, <32: i32, else: i64).
        ix_i8 = fn.append_basic_block('ix_i8')
        ix_not8 = fn.append_basic_block('ix_not8')
        ix_i16 = fn.append_basic_block('ix_i16')
        ix_not16 = fn.append_basic_block('ix_not16')
        ix_i32 = fn.append_basic_block('ix_i32')
        ix_i64 = fn.append_basic_block('ix_i64')
        ix_done = fn.append_basic_block('ix_done')
        b.cbranch(b.icmp_unsigned('<', log2_size, self.const(8)), ix_i8, ix_not8)
        b.position_at_end(ix_i8)
        v8 = b.sext(b.load(b.gep(indices, [idx])), word)
        b.branch(ix_done)
        b.position_at_end(ix_not8)
        b.cbranch(b.icmp_unsigned('<', log2_size, self.const(16)), ix_i16, ix_not16)
        b.position_at_end(ix_i16)
        v16 = b.sext(b.load(b.gep(b.bitcast(indices, i16.as_pointer()), [idx])), word)
        b.branch(ix_done)
        b.position_at_end(ix_not16)
        b.cbranch(b.icmp_unsigned('<', log2_size, self.const(32)), ix_i32, ix_i64)
        b.position_at_end(ix_i32)
        v32 = b.sext(b.load(b.gep(b.bitcast(indices, i32.as_pointer()), [idx])), word)
        b.branch(ix_done)
        b.position_at_end(ix_i64)
        v64 = b.load(b.gep(b.bitcast(indices, word.as_pointer()), [idx]))
        b.branch(ix_done)
        b.position_at_end(ix_done)
        ix = b.phi(word)
        ix.add_incoming(v8, ix_i8); ix.add_incoming(v16, ix_i16)
        ix.add_incoming(v32, ix_i32); ix.add_incoming(v64, ix_i64)

        chk_entry = fn.append_basic_block('chk_entry')
        chk_empty = fn.append_basic_block('chk_empty')
        next_step = fn.append_basic_block('probe_next')
        b.cbranch(b.icmp_signed('>=', ix, self.const(0)), chk_entry, chk_empty).set_weights([100, 1])

        b.position_at_end(chk_empty)
        ret_miss = fn.append_basic_block('ret_miss')
        b.cbranch(b.icmp_signed('==', ix, self.const(-1)), ret_miss, next_step).set_weights([100, 1])
        b.position_at_end(ret_miss)
        b.ret(miss)

        b.position_at_end(chk_entry)
        ep = b.gep(entries, [b.shl(ix, self.const(4))])
        ek = self.load(ep, 0, p)
        hit_ret = fn.append_basic_block('hit_ret')
        chk_hash = fn.append_basic_block('chk_hash')
        b.cbranch(b.icmp_unsigned('==', ek, k), hit_ret, chk_hash).set_weights([100, 1])
        b.position_at_end(hit_ret)
        b.ret(b.gep(ep, [self.const(8)]))

        b.position_at_end(chk_hash)
        same_h = b.icmp_unsigned('==', self.load(ek, 24, word), h)
        cmp_str = fn.append_basic_block('cmp_str')
        b.cbranch(same_h, cmp_str, next_step)

        b.position_at_end(cmp_str)
        same_len = b.icmp_unsigned('==', self.load(ek, 16, word), k_len)
        ek_ascii = b.icmp_unsigned('==', b.and_(self.load(ek, 32, i32), ir.Constant(i32, 0x60)), ir.Constant(i32, 0x60))
        both_ascii = b.and_(k_ascii, ek_ascii)
        chk_ascii = fn.append_basic_block('chk_ascii')
        b.cbranch(same_len, chk_ascii, next_step)
        b.position_at_end(chk_ascii)
        cmp_loop_init = fn.append_basic_block('cmp_init')
        b.cbranch(both_ascii, cmp_loop_init, fallback)
        b.position_at_end(cmp_loop_init)
        s1 = b.gep(ek, [self.const(40)])
        s2 = b.gep(k, [self.const(40)])
        cmp_head = fn.append_basic_block('cmp_head')
        cmp_body = fn.append_basic_block('cmp_body')
        b.branch(cmp_head)
        b.position_at_end(cmp_head)
        ci = b.phi(word); ci.add_incoming(self.const(0), cmp_loop_init)
        b.cbranch(b.icmp_unsigned('<', ci, k_len), cmp_body, hit_ret)
        b.position_at_end(cmp_body)
        eq_b = b.icmp_unsigned('==', b.load(b.gep(s1, [ci])), b.load(b.gep(s2, [ci])))
        ci_next = b.add(ci, self.const(1))
        ci.add_incoming(ci_next, cmp_body)
        b.cbranch(eq_b, cmp_head, next_step)

        b.position_at_end(next_step)
        p_next = b.lshr(perturb, self.const(5))
        i_next = b.and_(b.add(b.add(b.mul(idx, self.const(5)), p_next), self.const(1)), mask)
        idx.add_incoming(i_next, next_step)
        perturb.add_incoming(p_next, next_step)
        b.branch(loop)

        b.position_at_end(fallback)
        b.ret(null)
        self.b = saved
        return fn

    def dict_find_int_slot(self, d, k):
        """Return &ep->me_value (i8*) if found in combined general dict, (i8*)-1 on definite miss,
        or NULL to fall back to CPython."""
        return self.b.call(self._dict_find_int_slot_fn(), [d, k])

    def _dict_find_int_slot_fn(self):
        module = self.b.module
        name = 'typed_dict_find_int_slot'
        if name in module.globals:
            return module.globals[name]
        fn = ir.Function(module, ir.FunctionType(self.p, [self.p, self.word]), name=name)
        fn.linkage = 'internal'
        d, k = fn.args
        saved = self.b
        b = self.b = ir.IRBuilder(fn.append_basic_block('entry'))
        p, word, i8, i16, i32 = self.p, self.word, ir.IntType(8), ir.IntType(16), self.i32
        null = ir.Constant(p, None)
        miss = self.const((1 << 64) - 1).inttoptr(p)
        fallback = fn.append_basic_block('fallback')
        probe_init = fn.append_basic_block('probe_init')
        # Require combined general table (ma_values == NULL, dk_kind == 0) and |k| < 2**60.
        ma_values = self.load(d, 40, p)
        keys = self.load(d, 32, p)
        dk_kind = self.load(keys, 10, i8)
        in_range = b.and_(b.icmp_signed('>', k, self.const(-(1 << 60))),
                          b.icmp_signed('<', k, self.const(1 << 60)))
        ok = b.and_(b.icmp_unsigned('==', ma_values, null),
                    b.and_(b.icmp_unsigned('==', dk_kind, ir.Constant(i8, 0)), in_range))
        b.cbranch(ok, probe_init, fallback).set_weights([1000, 1])

        b.position_at_end(probe_init)
        # CPython 64-bit PyLong hash for |k| < 2**60: -2 if k == -1 else k.
        h = b.select(b.icmp_signed('==', k, self.const(-1)), self.const(-2), k)
        log2_size = b.zext(self.load(keys, 8, i8), word)
        log2_ibytes = b.zext(self.load(keys, 9, i8), word)
        mask = b.sub(b.shl(self.const(1), log2_size), self.const(1))
        indices = b.gep(keys, [self.const(32)])
        entries = b.gep(indices, [b.shl(self.const(1), log2_ibytes)])
        init_idx = b.and_(h, mask)
        init_end = b.block
        loop = fn.append_basic_block('probe_loop')
        b.branch(loop)

        b.position_at_end(loop)
        idx = b.phi(word); idx.add_incoming(init_idx, init_end)
        perturb = b.phi(word); perturb.add_incoming(h, init_end)
        ix_i8 = fn.append_basic_block('ix_i8')
        ix_not8 = fn.append_basic_block('ix_not8')
        ix_i16 = fn.append_basic_block('ix_i16')
        ix_not16 = fn.append_basic_block('ix_not16')
        ix_i32 = fn.append_basic_block('ix_i32')
        ix_i64 = fn.append_basic_block('ix_i64')
        ix_done = fn.append_basic_block('ix_done')
        b.cbranch(b.icmp_unsigned('<', log2_size, self.const(8)), ix_i8, ix_not8)
        b.position_at_end(ix_i8)
        v8 = b.sext(b.load(b.gep(indices, [idx])), word)
        b.branch(ix_done)
        b.position_at_end(ix_not8)
        b.cbranch(b.icmp_unsigned('<', log2_size, self.const(16)), ix_i16, ix_not16)
        b.position_at_end(ix_i16)
        v16 = b.sext(b.load(b.gep(b.bitcast(indices, i16.as_pointer()), [idx])), word)
        b.branch(ix_done)
        b.position_at_end(ix_not16)
        b.cbranch(b.icmp_unsigned('<', log2_size, self.const(32)), ix_i32, ix_i64)
        b.position_at_end(ix_i32)
        v32 = b.sext(b.load(b.gep(b.bitcast(indices, i32.as_pointer()), [idx])), word)
        b.branch(ix_done)
        b.position_at_end(ix_i64)
        v64 = b.load(b.gep(b.bitcast(indices, word.as_pointer()), [idx]))
        b.branch(ix_done)
        b.position_at_end(ix_done)
        ix = b.phi(word)
        ix.add_incoming(v8, ix_i8); ix.add_incoming(v16, ix_i16)
        ix.add_incoming(v32, ix_i32); ix.add_incoming(v64, ix_i64)

        chk_entry = fn.append_basic_block('chk_entry')
        chk_empty = fn.append_basic_block('chk_empty')
        next_step = fn.append_basic_block('probe_next')
        b.cbranch(b.icmp_signed('>=', ix, self.const(0)), chk_entry, chk_empty).set_weights([100, 1])

        b.position_at_end(chk_empty)
        ret_miss = fn.append_basic_block('ret_miss')
        b.cbranch(b.icmp_signed('==', ix, self.const(-1)), ret_miss, next_step).set_weights([100, 1])
        b.position_at_end(ret_miss)
        b.ret(miss)

        b.position_at_end(chk_entry)
        # PyDictKeyEntry is 24 bytes: {me_hash (+0), me_key (+8), me_value (+16)}.
        ep = b.gep(entries, [b.mul(ix, self.const(24))])
        eh = self.load(ep, 0, word)
        chk_key = fn.append_basic_block('chk_key')
        b.cbranch(b.icmp_unsigned('==', eh, h), chk_key, next_step).set_weights([100, 1])

        b.position_at_end(chk_key)
        ek = self.load(ep, 8, p)
        not_null = fn.append_basic_block('key_notnull')
        b.cbranch(b.icmp_unsigned('!=', ek, null), not_null, next_step).set_weights([1000, 1])

        b.position_at_end(not_null)
        # Unbox exact PyLong; any non-PyLong (bool/float/custom) with matching hash falls back safely.
        ek_val, ek_ok = self.unbox_int(ek)
        chk_eq = fn.append_basic_block('chk_eq')
        b.cbranch(ek_ok, chk_eq, fallback).set_weights([1000, 1])

        b.position_at_end(chk_eq)
        hit_ret = fn.append_basic_block('hit_ret')
        b.cbranch(b.icmp_signed('==', ek_val, k), hit_ret, next_step).set_weights([100, 1])

        b.position_at_end(hit_ret)
        b.ret(b.gep(ep, [self.const(16)]))

        b.position_at_end(next_step)
        p_next = b.lshr(perturb, self.const(5))
        i_next = b.and_(b.add(b.add(b.mul(idx, self.const(5)), p_next), self.const(1)), mask)
        idx.add_incoming(i_next, next_step)
        perturb.add_incoming(p_next, next_step)
        b.branch(loop)

        b.position_at_end(fallback)
        b.ret(null)
        self.b = saved
        return fn

    def generic_lookup_safe(self, obj, key_ok, other):
        """For an exact dict, prove both hashing and resident comparisons safe.

        Other receivers use the calling operation's independent proof.
        """
        def emit(b, args):
            b.ret(self.dict_lookup_safe(args[0]))

        b = self.b
        origin = b.block
        check = b.append_basic_block('dict_keys')
        done = b.append_basic_block('lookup_checked')
        b.cbranch(self.type_is(obj, dict), check, done)
        b.position_at_end(check)
        keys_ok = self._frame_helper('typed_dict_keys', ir.IntType(1), (obj,), emit, inline_once=True)
        safe = b.and_(key_ok, keys_ok)
        b.branch(done)
        b.position_at_end(done)
        result = b.phi(ir.IntType(1))
        result.add_incoming(other, origin)
        result.add_incoming(safe, check)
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
        elif kind == VCHAR:
            obj = self.call('PyUnicode_FromOrdinal', self.p, [b.trunc(v, self.i32)])
        elif kind == VSTR:
            obj = _vstr.emit_box_vstr(self, v)
        elif kind == VCOMPLEX:
            obj = _vcomplex.emit_box_vcomplex(self, v)
        elif kind == VNTUP:
            n = len(v)
            obj = self.call('PyTuple_New', self.p, [self.const(n)])
            self.check_alloc(obj)
            items = b.bitcast(b.gep(obj, [self.const(32)]), self.p.as_pointer())
            for i_e, (ek, ev) in enumerate(v):
                if ek == OBJ:
                    self.incref(ev)
                    eobj = ev
                elif ek == BOOL:
                    eobj = b.select(ev, self.addr(True), self.addr(False))
                    self.incref(eobj)
                else:
                    eobj = self.box(ek, ev)
                b.store(eobj, b.gep(items, [self.const(i_e)]))
        elif kind == VOBJ:
            cls, elems = v
            n = len(elems)
            arr = b.alloca(self.p, n)
            boxed = []
            for i_e, (ek, ev) in enumerate(elems):
                if ek == OBJ:
                    self.incref(ev)
                    eobj = ev
                elif ek == BOOL:
                    eobj = b.select(ev, self.addr(True), self.addr(False))
                    self.incref(eobj)
                else:
                    eobj = self.box(ek, ev)
                boxed.append(eobj)
                b.store(eobj, b.gep(arr, [self.const(i_e)]))
            obj = self.call('PyObject_Vectorcall', self.p,
                            [self.addr(cls), arr, self.const(n), ir.Constant(self.p, None)])
            for eobj in boxed:
                self.decref(eobj)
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

    def frame_locals(self, frame):
        return self.field(frame, self.layout['locals_offset'], self.word)

    def quiet(self, frame, thread):
        b, layout = self.b, self.layout
        breaker = b.load_atomic(self.field(thread, layout['thread_eval_breaker_offset'], self.word), 'monotonic', 8)
        code = self.addr(self.plan.code)
        code_version = b.load_atomic(self.field(code, layout['code_instrumentation_version_offset'], self.word), 'monotonic', 8)
        monitoring = self.load(code, layout['code_monitoring_offset'])
        interp = self.load(thread, layout['thread_interp_offset'], self.p)
        hook = self.load(interp, layout['interp_eval_frame_offset'])
        zero = self.const(0)
        quiet = b.and_(b.icmp_unsigned('==', breaker, code_version),
                       b.and_(b.icmp_unsigned('==', monitoring, zero), b.icmp_unsigned('==', hook, zero)))
        fast = b.block
        with b.if_then(b.not_(quiet), likely=False):
            quiet_slow = b.call(self.quiet_slow(), [frame, thread])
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
        """Before stack adoption, None preserves the exact incoming frame stack."""
        if words is not None:
            self.publish_stack(words)
        b, layout = self.b, self.layout
        offset = self.const(layout['code_data_offset'] + self.resume_pc(pc)) if isinstance(pc, int) else pc
        destination = b.gep(self.addr(self.plan.code), [offset])
        b.store(destination, self.field(self.frame, layout['instrptr_offset'], self.p))
        self.clear_executor()
        b.ret(destination)

    def entry_iterator(self, main, kind, slot_word, fail_pc, stack_words):
        b = self.b
        obj = self.raw(slot_word)
        owned = b.icmp_unsigned('==', b.and_(slot_word, self.const(1)), self.const(0))
        with b.if_then(b.not_(b.and_(owned, main.iter_type_ok(kind, obj))), likely=False):
            self.leave(fail_pc, stack_words)
        return obj, main.load_state(kind, obj)

    def optional_iterator(self, main, kind, index, selected, fail_pc):
        # Only read a slot for a header that has it and uses this kind.
        # All other headers ignore these placeholder values.
        b = self.b
        absent = b.block
        with b.if_then(selected):
            word = b.load(b.gep(self.stack_base, [self.const(index)]))
            obj, state = self.entry_iterator(main, kind, word, fail_pc, None)
            present = b.block
        merged = []
        for value in (obj, *state):
            phi = b.phi(value.type)
            phi.add_incoming(ir.Constant(value.type, None), absent)
            phi.add_incoming(value, present)
            merged.append(phi)
        return merged[0], merged[1:]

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

    def _emit_pure_self_rec_entry(self, module, main, fail_pc, stack_words):
        """Emit an internal unboxed C-ABI recursive helper typed_self_rec and invoke it from body."""
        plan, code = self.plan, self.plan.code
        ret_kind = next(iter(plan.return_kinds))
        ret_ty = self.ltype(ret_kind)
        arg_kinds = [plan.locals[s] for s in range(code.co_argcount)]
        arg_tys = [self.ltype(k) for k in arg_kinds]
        rec_fnty = ir.FunctionType(ir.IntType(1), arg_tys + [self.word, self.p, ret_ty.as_pointer()])
        rec_fn = ir.Function(module, rec_fnty, name='typed_self_rec')
        rec_fn.linkage = 'internal'

        saved_b, saved_thread, saved_null = self.b, self.thread, self.null_at_entry
        self.null_at_entry = []
        rec_entry = rec_fn.append_basic_block('entry')
        rec_start = rec_fn.append_basic_block('start')
        bail_blk = rec_fn.append_basic_block('rec_bail')
        self.b = ir.IRBuilder(bail_blk)
        self.b.ret(ir.Constant(ir.IntType(1), 0))

        self.b = ir.IRBuilder(rec_start)
        depth_rem = rec_fn.args[code.co_argcount]
        self.thread = rec_fn.args[code.co_argcount + 1]
        out_val = rec_fn.args[code.co_argcount + 2]
        # Bound native recursion depth so CPython raises exact RecursionError, and poll eval_breaker periodically.
        depth_ok = self.b.icmp_signed('>', depth_rem, self.const(0))
        chk_ev = rec_fn.append_basic_block('rec_chk_ev')
        go_rec = rec_fn.append_basic_block('rec_go')
        self.b.cbranch(depth_ok, chk_ev, bail_blk).set_weights([10000, 1])
        self.b.position_at_end(chk_ev)
        poll = self.b.icmp_unsigned('==', self.b.and_(depth_rem, self.const(63)), self.const(0))
        poll_blk = rec_fn.append_basic_block('rec_poll')
        self.b.cbranch(poll, poll_blk, go_rec).set_weights([1, 64])
        self.b.position_at_end(poll_blk)
        self.b.cbranch(self.events_pending(), bail_blk, go_rec).set_weights([1, 10000])
        self.b.position_at_end(go_rec)

        rec_args = {s: (arg_kinds[s], rec_fn.args[s]) for s in range(code.co_argcount)}
        rec_body = _Body(self, plan, args=rec_args, frame_backed=False,
                         self_rec=(rec_fn, depth_rem, out_val, bail_blk))

        def rec_return(body_, value_id, pc, stack):
            k, v = body_.get(value_id)
            if k != ret_kind:
                raise UnsupportedBytecode('typed tier: self_rec return kind mismatch')
            self.b.store(v, out_val)
            self.b.ret(ir.Constant(ir.IntType(1), 1))

        rec_body.emit_blocks(rec_return, entry=self.entry)
        self.b.position_at_end(rec_entry)
        for cache in self.null_at_entry:
            self.b.store(ir.Constant(self.p, None), cache)
        self.b.branch(rec_start)

        # Back to body: verify self-call global bindings once, invoke typed_self_rec, box return.
        self.b, self.thread, self.null_at_entry = saved_b, saved_thread, saved_null
        b = self.b
        bail_body = b.append_basic_block('self_rec_bail')
        ok_body = b.append_basic_block('self_rec_ok')
        for gname in sorted(plan.self_rec_globals):
            g_dict = self.addr(plan.function.__globals__)
            k_obj = self.addr(gname)
            found = self.call('PyDict_GetItemWithError', self.p, [g_dict, k_obj])
            same = b.and_(b.icmp_unsigned('==', found, self.addr(plan.function)),
                          b.icmp_unsigned('==', self.load(self.addr(plan.function), FUNC_CODE, self.p), self.addr(code)))
            nxt_chk = b.append_basic_block('self_rec_gok')
            b.cbranch(same, nxt_chk, bail_body).set_weights([10000, 1])
            b.position_at_end(nxt_chk)
        call_args = [b.load(main.slots[s][1]) for s in range(code.co_argcount)]
        res_slot = self.entry_alloca(ret_ty)
        ok = b.call(rec_fn, call_args + [self.const(500), self.thread, res_slot])
        b.cbranch(ok, ok_body, bail_body).set_weights([10000, 1])

        b.position_at_end(bail_body)
        main.materialize_locals()
        self.leave(fail_pc, stack_words)

        b.position_at_end(ok_body)
        ret_pc = next(i.offset for i in dis.get_instructions(code) if i.opname == 'RETURN_VALUE')
        word_out = self.stack_ref(self.box(ret_kind, b.load(res_slot)))
        main.hand_owned_locals_to_frame()
        self.leave(ret_pc, [word_out])

    # ---- emission -----------------------------------------------------------
    def emit(self):
        binding.initialize_native_target(); binding.initialize_native_asmprinter()
        plan, code = self.plan, self.plan.code
        self.address_owners = {}
        if self.relocatable:
            from .typed_cache import Relocations

            objects = self.cache.runtime_objects if self.cache is not None else _runtime_objects()
            self.relocations = Relocations(plan, objects, local_module=self.cache.local_module
                                           if self.cache is not None else None)
        if plan.generator or self.relocations is not None:
            # Dispatch verifies the original code and scope. Those objects are
            # kept alive by the executing frame, so the handle can stay weak.
            self.frame_addresses = {id(obj) for obj in (
                code, *code.co_consts, plan.function.__globals__, plan.function.__builtins__)}
        self.symbols = CPythonSymbols()
        for name, address in provider.addresses().items():
            self.symbols.register_external('rc_ir_frame_' + name, address, provider)
        for name, address in _MATH_C_ADDRS.items():
            self.symbols.register_external(name, address, _ucrt)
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
        self.pending_restores = []
        self.shadow_ctx = None
        b = self.b = ir.IRBuilder(start)
        nlocals = provider.localsplus_count(code)
        self.locals_pointer = self.frame_locals(frame)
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
        depth = self.const(nparams)
        minimum = nparams
        dispatch = None
        if self.routes:
            # The fork checks this exact instruction pointer before calling
            # the lazy body. A guard miss resumes at the selected header,
            # including its EXTENDED_ARG prefix, before adopting any values.
            ptr = self.load(frame, layout['instrptr_offset'], p)
            dispatch = self.const(-1)
            resume_offset = self.const(0)
            stacks = {h: plan.graph.blocks[h].parameters for h in self.routes.values()}
            minimum = min(map(len, stacks.values()))
            for jump, header in self.routes.items():
                expected = b.gep(self.addr(code), [self.const(layout['code_data_offset'] + jump)])
                match = b.icmp_unsigned('==', ptr, expected)
                dispatch = b.select(match, self.const(header), dispatch)
                if len(stacks[header]) != nparams:
                    depth = b.select(match, self.const(len(stacks[header])), depth)
                offset = self.const(layout['code_data_offset'] + self.resume_pc(header))
                resume_offset = b.select(match, offset, resume_offset)
            valid = b.and_(valid, b.icmp_signed('>=', dispatch, self.const(0)))
        valid = b.and_(valid, b.icmp_unsigned('==', incoming_stack, b.gep(self.stack_base, [depth])))
        with b.if_then(b.not_(valid), likely=False):
            self.call('PyErr_SetString', ir.VoidType(), [self.addr(SystemError), self.cstring(b'invalid typed frame')])
            self.clear_executor(); b.ret(ir.Constant(p, None))
        # A failed entry check continues in the interpreter with nothing changed: after
        # RESUME for a function start, at the loop header for a back-jump entry.
        fail_pc = self.next_pc[resume.offset] if self.event == 1 else self.entry
        if self.routes:
            fail_pc = resume_offset
        if self.event == 2:
            fail_pc = self.next_pc[self.entry]
        params = max(stacks.values(), key=len) if self.routes else entry_block.parameters
        common = [b.load(b.gep(self.stack_base, [self.const(i)])) for i in range(minimum)]
        stack_words = common if len(params) == minimum else None
        with b.if_then(b.not_(self.quiet(self.frame, self.thread)), likely=False):
            self.leave(fail_pc, stack_words)
        # Thrash guard: entries whose runs keep exiting without completing a native loop
        # iteration spend a small budget; at zero the entry declines at once and the
        # interpreter keeps running (no restart, no repeated boxing round trips).
        self.progress = None
        if not self.dispatch_budget:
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
        headers = set(self.routes.values()) if self.routes else (self.entry,)
        main.entry_iterators = [param.id for h in headers for param in plan.graph.blocks[h].parameters]
        main.classify_iterators()
        entry_values, entry_states = {}, {}
        deferred_owned = []
        for index, param in enumerate(params):
            kind = main.iter_kind.get(param.id)
            pkind = plan.values.get(param.id)
            if self.routes:
                variants = {}
                for h, stack in stacks.items():
                    if index < len(stack):
                        slot = stack[index]
                        variants.setdefault(main.iter_kind.get(slot.id), []).append(h)
                if len(variants) > 1:
                    # The validated dispatch determines both depth and
                    # representation. Never read one iterator as another.
                    for variant, targets in variants.items():
                        if variant is None or any(plan.values.get(stacks[h][index].id) != OWN
                                                  for h in targets):
                            raise UnsupportedBytecode('typed tier: incompatible entry stacks')
                        matches = [b.icmp_unsigned('==', dispatch, self.const(h)) for h in targets]
                        selected = matches[0]
                        for match in matches[1:]:
                            selected = b.or_(selected, match)
                        obj, state = self.optional_iterator(main, variant, index, selected, fail_pc)
                        for h in targets:
                            slot = stacks[h][index].id
                            entry_values[slot], entry_states[slot] = obj, state
                    continue
            if index >= minimum:
                if pkind != OWN or kind is None:
                    raise UnsupportedBytecode('typed tier: optional stack word is not an iterator')
                entry_values[param.id], entry_states[param.id] = self.optional_iterator(
                    main, kind, index, b.icmp_unsigned('>', depth, self.const(index)), fail_pc)
                continue
            slot_word = common[index]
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
            entry_values[param.id], entry_states[param.id] = self.entry_iterator(
                main, kind, slot_word, fail_pc, stack_words)
        if self.routes:
            # Identical slots use the single load from the longest stack.
            for stack in stacks.values():
                for slot, source in zip(stack, params):
                    if slot.id not in entry_values:
                        entry_values[slot.id] = entry_values[source.id]
                        if source.id in entry_states:
                            entry_states[slot.id] = entry_states[source.id]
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
        if plan.is_pure_self_rec and self.event == 1:
            self._emit_pure_self_rec_entry(module, main, fail_pc, stack_words)
        else:
            main.emit_blocks(on_return, entry=self.entry, region=region,
                             entry_values=entry_values, entry_states=entry_states, dispatch=dispatch)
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
            if self.progress is not None:
                progressed = b.icmp_signed('>', b.load(self.progress), self.const(0))
                b.store(b.select(progressed, self.const(ENTRY_BUDGET),
                                 b.sub(b.load(self.budget), self.const(1))), self.budget)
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
        self.finish_shadows()
        b.branch(start)
        if self.event == 1 and not plan.generator:
            self.emit_trampoline(module, body, resume.offset)
        # Shared reloads mean multiple callback boundaries survived
        # lowering. Keep full target code generation, but limit repeated
        # global optimization of these offline frame transitions.
        reload = module.globals.get('typed_reload_frame')
        shared_frame = (self.cache is not None and self.cache.object_only
                        and self.cache.training is not None and self.opt_level == 3
                        and reload is not None and 'noinline' in reload.attributes)
        objects = []
        lowered = _finish(plan.graph, module, None, self.symbols, frame_entry=True,
                          _shared_frame=shared_frame,
                          entry_offset=resume.offset if self.event == 1 else self.entry,
                          abi='frame', execution_owners=tuple(self.address_owners.values()),
                          compile_options=(('typed_tier', 2),), opt_level=self.opt_level,
                          _object_callback=objects.append if self.cache is not None else None,
                          _object_only=self.cache is not None and self.cache.object_only,
                          _object_cache=(self.cache.training.llvm if self.cache is not None
                                         and self.cache.training is not None
                                         and not self.relocations.uncacheable else None),
                          _symbol_mappings=self.relocations.addresses if self.relocations is not None else None)
        if self.cache is not None:
            self.cache.capture(lowered, self.relocations, module, objects[0] if objects else b'')
        return lowered
