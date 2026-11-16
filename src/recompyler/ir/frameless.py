"""Certified callback-free entries whose source retains every argument.

The body borrows an unchanged input graph and returns an owned result on a hit.
A miss uses LLVM musttail to the saved CPython slot: machine code has no live
return address when callbacks can retire its executable owner. No body allocation,
callback, argument retirement, or speculative operation is allowed here.
"""
import ctypes
import inspect
from types import FunctionType
from dataclasses import replace
from weakref import ref
from llvmlite import ir, binding
from .builder import build, UnsupportedBytecode
from .lower_llvm import _finish, _emit_borrowed_loop
from .readonly import plan_readonly_loop
from .symbols import CPythonSymbols
from .structure_lowerings import StructureCalls

_READS = {'frame.borrow', 'frame.load', 'frame.load_check', 'frame.borrow_borrow', 'frame.load_load'}
_STRAIGHT = _READS | {'resume', 'nop', 'jump', 'constant', 'small_int', 'load_attr', 'return'}


def _straight_operations(graph):
    operations = []; seen = set(); offset = graph.entry
    while offset not in seen:
        seen.add(offset); block = graph.blocks[offset]
        if block.parameters: return None
        operations.extend(block.operations)
        if any(op.name not in _STRAIGHT or op.name == 'load_attr' and op.attributes.get('method')
               for op in block.operations): return None
        if any(op.name == 'return' for op in block.operations):
            return operations if not block.edges and len(seen) == len(graph.blocks) else None
        if len(block.edges) != 1: return None
        offset = block.edges[0].target
    return None


class FramelessCandidate:
    """Source-weak executable certificate. Counting is explicit and off by default."""
    def __init__(self, function, code, owner, counter):
        self._function = ref(function)
        self._code = ref(code)
        self.owner = owner
        self._counter = counter
        self._handle = None

    def source_matches(self, function):
        return type(function) is FunctionType and function is self._function() and function.__code__ is self._code()

    @property
    def counted(self): return self._counter is not None

    @property
    def body_address(self): return self.owner.body_address

    @property
    def native_calls(self): return self._counter.value if self._counter is not None else None

    @property
    def active(self): return self._handle is not None and self._handle.active

    def install(self):
        from . import _entry_native
        function = self._function()
        if function is None or function.__code__ is not self._code():
            raise ValueError('frameless source expired or changed')
        if self.active: return self._handle
        self.close()
        self._handle = _entry_native._install_callback_free_entry(function, self.body_address, self.owner, self._code())
        return self._handle

    def close(self):
        if self._handle is not None:
            self._handle.close(); self._handle = None


def prepare_frameless(function, *, counted=False):
    """Return a lifetime-certified candidate, or None; never invoke the target.

    Source arguments cannot be stored, taken, deleted, or captured. Attribute
    reads are guarded callback-free borrows rooted transitively in those inputs.
    A separate traversal local may change; its original argument stays live.
    Every miss therefore restarts the exact original with unchanged inputs.
    """
    if type(counted) is not bool: raise TypeError('counted must be bool')
    if type(function) is not FunctionType: return None
    code = function.__code__
    if (code.co_flags & (inspect.CO_OPTIMIZED | inspect.CO_NEWLOCALS) != (inspect.CO_OPTIMIZED | inspect.CO_NEWLOCALS)
        or code.co_exceptiontable or code.co_cellvars or code.co_freevars or code.co_kwonlyargcount
        or code.co_flags & (inspect.CO_GENERATOR | inspect.CO_COROUTINE | inspect.CO_ASYNC_GENERATOR
                           | inspect.CO_VARARGS | inspect.CO_VARKEYWORDS)):
        return None
    try: graph = build(function)
    except UnsupportedBytecode: return None
    plan = plan_readonly_loop(graph, preserved_arguments=True)
    operations = None if plan is not None else _straight_operations(graph)
    if plan is None and (operations is None or code.co_nlocals != code.co_argcount): return None
    for block in graph.blocks.values():
        for op in block.operations:
            if op.name in {'frame.take', 'frame.delete', 'frame.store', 'frame.store_load', 'frame.store_store'}:
                slots = op.attributes.get('slots', (op.attributes['oparg'],))
                writes = slots[:1] if op.name == 'frame.store_load' else slots
                if any(slot < code.co_argcount for slot in writes): return None
    from .. import _structure_ops_native
    symbols = CPythonSymbols(); calls = StructureCalls(symbols, _structure_ops_native)
    from . import _entry_native
    entry_api = _entry_native._callback_free_addresses()
    symbols.register_external("rc_ir_callback_free_guard", entry_api["guard"], _entry_native)
    p = ir.IntType(8).as_pointer(); word = ir.IntType(64)
    module = ir.Module(name='certified_frameless')
    binding.initialize_native_target(); binding.initialize_native_asmprinter()
    module.triple = binding.get_process_triple()
    body = ir.Function(module, ir.FunctionType(p, [p, p.as_pointer(), word, p]), 'body')
    original, args, nargsf, names = body.args
    builder = ir.IRBuilder(body.append_basic_block('entry'))
    null = ir.Constant(p, None)
    def number(value): return ir.Constant(word, value)
    def obj(value): return number(id(value)).inttoptr(p)
    eligible = builder.and_(builder.icmp_unsigned('==', builder.and_(nargsf, number((1 << 63) - 1)), number(code.co_argcount)),
                            builder.icmp_unsigned('==', names, null))
    hot = body.append_basic_block('admitted'); miss = body.append_basic_block('saved_slot_miss')
    guard = symbols.declare(module, 'rc_ir_callback_free_guard', ir.IntType(32), [])
    eligible = builder.and_(eligible, builder.icmp_signed('!=', builder.call(guard, []), ir.Constant(ir.IntType(32), 0)))
    builder.cbranch(eligible, hot, miss); builder.position_at_end(hot)
    counter = ctypes.c_uint64() if counted else None
    def done(value):
        if counter is not None:
            address = number(ctypes.addressof(counter)).inttoptr(word.as_pointer())
            builder.store(builder.add(builder.load(address), number(1)), address)
        # Emit the installed release/GIL Py_INCREF exactly, including the
        # higher incref saturation threshold; this operation cannot call back.
        slot = builder.gep(value, [number(entry_api['refcount'])])
        old = builder.load(builder.bitcast(slot, ir.IntType(32).as_pointer()))
        with builder.if_then(builder.icmp_unsigned('<', old, ir.Constant(ir.IntType(32), entry_api['immortal']))):
            new = builder.zext(builder.add(old, ir.Constant(ir.IntType(32), 1)), word)
            builder.store(new, builder.bitcast(slot, word.as_pointer()))
        builder.ret(value)
    if plan is not None:
        current = builder.load(builder.gep(args, [number(plan.initial_state_slot)]))
        owner = current if plan.kind == 'attribute' else builder.load(builder.gep(args, [number(plan.owner_slot)]))
        _emit_borrowed_loop(builder, code, plan, calls, symbols, current, owner,
                            lambda value: builder.branch(miss), done)
    else:
        values = {}
        for op in operations:
            if op.name in ('resume', 'nop', 'jump'): continue
            operands = [values[value.id] for value in op.arguments]
            if op.name in _READS:
                results = [builder.load(builder.gep(args, [number(slot)]))
                           for slot in op.attributes.get('slots', (op.attributes['oparg'],))]
            elif op.name in ('constant', 'small_int'):
                results = [obj(op.attributes['argval'])]
            elif op.name == 'load_attr':
                value = calls.try_load_attr(builder, operands[0], obj(op.attributes['argval']))
                hit = body.append_basic_block('attribute_hit')
                builder.cbranch(builder.icmp_unsigned('==', value, null), miss, hit)
                builder.position_at_end(hit); results = [value]
            elif op.name == 'return': done(operands[0]); break
            for result, value in zip(op.results, results): values[result.id] = value
    builder.position_at_end(miss)
    saved = builder.inttoptr(number(entry_api['saved']), body.function_type.as_pointer())
    builder.ret(builder.call(saved, [original, args, nargsf, names], tail='musttail'))
    lowered = _finish(graph, module, calls, symbols)
    owner = replace(lowered.execution_owner, abi='callback-free-vectorcall')
    if counter is not None:
        owner = replace(owner, providers=owner.providers + (counter,))
    # Never retain graph/code/function in the source-independent execution owner.
    if function.__code__ is not code: return None
    return FramelessCandidate(function, code, owner, counter)
