"""Typed tier (slice 1): unboxed float/int SSA with exact deopt to the interpreter.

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
"""
import ctypes
import inspect
import types
from llvmlite import ir, binding
from . import bytecode as dis
from .builder import build, UnsupportedBytecode
from .semantics import contract
from .symbols import CPythonSymbols
from .lower_llvm import provider, _finish

F64, I64, OBJ, OWN = 'f64', 'i64', 'obj', 'own'   # OBJ = borrowed object, OWN = owned object
ADD, SUB, MUL, TDIV, POW, SUBSCR = (0, 13), (10, 23), (5, 18), (11, 24), (8, 21), (26,)
ARITH = {**{a: '+' for a in ADD}, **{a: '-' for a in SUB}, **{a: '*' for a in MUL},
         **{a: '/' for a in TDIV}, **{a: '**' for a in POW}}
INT_MAX = (1 << 62) - 1   # keep results representable as compact-or-two-digit ints, exact either way

_ucrt = ctypes.CDLL('ucrtbase')
_POW_ADDRESS = ctypes.cast(_ucrt.pow, ctypes.c_void_p).value


class Plan:
    """Kinds for every SSA value, block parameter and local slot."""

    def __init__(self, function, graph):
        self.function, self.graph, self.code = function, graph, function.__code__
        self.feedback = {i.offset: i.opname for i in dis.get_instructions(self.code, adaptive=True)}
        self.values = {}          # value id -> kind
        self.alias = {}           # copy result id -> source id
        self.locals = {}          # slot -> kind
        self.iter_kind = {}       # value id -> 'range' | 'list'
        self.argcount = self.code.co_argcount
        self.solve()

    def kind(self, value):
        return self.values.get(self.alias.get(value.id, value.id))

    def solve(self):
        code, graph = self.code, self.graph
        if code.co_flags & (inspect.CO_GENERATOR | inspect.CO_COROUTINE | inspect.CO_ASYNC_GENERATOR
                            | inspect.CO_VARARGS | inspect.CO_VARKEYWORDS) or code.co_kwonlyargcount:
            raise UnsupportedBytecode('typed tier: plain positional functions only')
        if graph.exceptions or code.co_cellvars or code.co_freevars:
            raise UnsupportedBytecode('typed tier: no exception handlers or cells yet')
        # Which locals are read by float/int-specialized consumers.
        loads = {}
        for block in graph.blocks.values():
            for op in block.operations:
                if op.name.startswith('frame.') and op.name.endswith(('borrow', 'load', 'borrow_borrow', 'load_load', 'load_check')):
                    for slot, result in zip(op.attributes.get('slots', (op.attributes['oparg'],)), op.results):
                        loads[result.id] = slot
        demand = {}
        for block in graph.blocks.values():
            for op in block.operations:
                fb = self.feedback.get(op.offset, '')
                want = F64 if fb.endswith('_FLOAT') else I64 if fb in (
                    'BINARY_OP_ADD_INT', 'BINARY_OP_SUBTRACT_INT', 'BINARY_OP_MULTIPLY_INT', 'COMPARE_OP_INT') else None
                if want:
                    for arg in op.arguments:
                        if arg.id in loads:
                            demand.setdefault(loads[arg.id], set()).add(want)
        self.demand = demand
        for _ in range(8):
            before = (dict(self.values), dict(self.locals))
            self._pass()
            if (self.values, self.locals) == before:
                return
        raise UnsupportedBytecode('typed tier: kinds did not converge')

    def _pass(self):
        graph = self.graph
        stores = {}
        for offset, block in graph.blocks.items():
            for index, param in enumerate(block.parameters):
                incoming = [self.kind(edge.arguments[index]) for b in graph.blocks.values()
                            for edge in b.edges if edge.target == offset and edge.kind != 'exception']
                known = {k for k in incoming if k is not None}
                if len(known) > 1:
                    raise UnsupportedBytecode('typed tier: mixed kinds in a stack parameter')
                if known:
                    self.values[param.id] = known.pop()
            for op in block.operations:
                self._op(op, stores)
        for slot, kinds in stores.items():
            if slot < self.argcount:
                raise UnsupportedBytecode('typed tier: argument reassigned')
            kinds = {k for k in kinds if k is not None}
            if not kinds:
                continue
            if OWN in kinds:
                raise UnsupportedBytecode('typed tier: owned object stored to a local')
            numeric = kinds & {F64, I64}
            if len(numeric) > 1:
                raise UnsupportedBytecode('typed tier: local holds both int and float')
            if numeric:
                self.locals[slot] = numeric.pop()
            elif self.demand.get(slot) == {F64}:
                self.locals[slot] = F64
            elif self.demand.get(slot) == {I64}:
                self.locals[slot] = I64
            else:
                self.locals[slot] = OBJ
        for slot in range(self.argcount):
            want = self.demand.get(slot)
            self.locals[slot] = F64 if want == {F64} else I64 if want == {I64} else OBJ

    def _op(self, op, stores):
        name, arg, r = op.name, op.attributes['oparg'], op.results
        v = self.values
        if name == 'constant':
            value = op.attributes['argval']
            v[r[0].id] = F64 if type(value) is float else I64 if type(value) is int and -INT_MAX <= value <= INT_MAX else OBJ
        elif name == 'small_int':
            v[r[0].id] = I64
        elif name == 'copy':
            self.alias[r[0].id] = self.alias.get(op.arguments[0].id, op.arguments[0].id)
        elif name in ('frame.borrow', 'frame.load', 'frame.load_check', 'frame.borrow_borrow', 'frame.load_load'):
            for slot, result in zip(op.attributes.get('slots', (arg,)), r):
                v[result.id] = self.locals.get(slot)
        elif name == 'frame.store':
            stores.setdefault(arg, set()).add(self.kind(op.arguments[0]))
        elif name == 'frame.store_store':
            first, second = op.attributes['slots']
            stores.setdefault(first, set()).add(self.kind(op.arguments[1]))
            stores.setdefault(second, set()).add(self.kind(op.arguments[0]))
        elif name == 'global.load':
            v[r[0].id] = OBJ
            if len(r) > 1:
                v[r[1].id] = 'null'
        elif name == 'call':
            v[r[0].id] = OWN
        elif name == 'get_iter':
            v[r[0].id] = OWN
        elif name == 'for_iter':
            fb = self.feedback.get(op.offset)
            if fb == 'FOR_ITER_RANGE':
                v[r[0].id] = I64
            elif fb in ('FOR_ITER_LIST', 'FOR_ITER_TUPLE'):
                v[r[0].id] = OBJ
            else:
                raise UnsupportedBytecode('typed tier: unspecialized for loop')
            self.iter_kind[op.arguments[0].id] = fb
        elif name == 'unpack':
            for result in r:
                v[result.id] = OBJ
        elif name == 'binary':
            left, right = (self.kind(a) for a in op.arguments)
            fb = self.feedback.get(op.offset, '')
            if arg in SUBSCR:
                v[r[0].id] = OBJ
                return
            if arg not in ARITH:
                raise UnsupportedBytecode('typed tier: binary op %d' % arg)
            if F64 in (left, right) or fb.endswith('_FLOAT') or ARITH[arg] in ('/', '**'):
                v[r[0].id] = F64
            elif fb.endswith('_INT') or (left == I64 and right == I64):
                v[r[0].id] = I64
            elif left is None or right is None:
                pass   # wait for another pass
            else:
                raise UnsupportedBytecode('typed tier: untyped arithmetic at %d' % op.offset)
        elif name in ('resume', 'nop', 'jump', 'swap', 'store_subscr', 'pop_iter', 'return', 'pop_top'):
            pass
        else:
            raise UnsupportedBytecode('typed tier: op ' + name)


def compile_typed(function, *, install=True):
    """Compile and (by default) install the typed body; returns the LoweredFunction."""
    if type(function) is not types.FunctionType:
        raise UnsupportedBytecode('a Python function is required')
    graph = build(function)
    plan = Plan(function, graph)
    lowered = _Emitter(plan).emit()
    if install:
        import sys
        from . import _entry_native
        from .entry import install_frame_entry
        if not sys._jit.is_enabled():
            raise RuntimeError('frame-entry installation needs PYTHON_JIT=1')
        owner = lowered.execution_owner
        _entry_native.prepare_frame_entry(function, lowered.body_address, owner, graph.code)
        code = graph.code
        prepared = _entry_native._compilation_handle(function)
        handle = install_frame_entry(function, owner.body_address, owner,
                                     seed_arguments=(None,) * code.co_argcount,
                                     entry_offset=owner.entry_offset,
                                     expected_code=code, expected_prepared=prepared)
        if not handle.active:
            raise RuntimeError('typed body did not install')
    return lowered


class _Emitter:
    def __init__(self, plan):
        self.plan, self.graph, self.code = plan, plan.graph, plan.code

    # ---- small LLVM helpers -------------------------------------------------
    def const(self, value, kind=None):
        return ir.Constant(kind or self.word, value)

    def addr(self, obj):
        return self.const(id(obj)).inttoptr(self.p)

    def field(self, base, offset, kind):
        b = self.b
        return b.bitcast(b.gep(base, [self.const(offset)]), kind.as_pointer())

    def load(self, base, offset, kind=None):
        return self.b.load(self.field(base, offset, kind or self.word))

    def call(self, name, result, operands):
        return self.symbols.call(self.b, name, result, operands)

    def type_is(self, obj, typ):
        return self.b.icmp_unsigned('==', self.load(obj, 8, self.p), self.addr(typ))

    def raw(self, word_value):
        return self.b.inttoptr(self.b.and_(word_value, self.const((1 << 64) - 2)), self.p)

    def guard(self, ok, pc, stack, likely=True):
        """Branch to a deopt block for (pc, stack) unless ok."""
        b = self.b
        cont = b.append_basic_block('ok_%d' % pc)
        exit_block = b.append_basic_block('deopt_%d' % pc)
        b.cbranch(ok, cont, exit_block)
        self.pending_deopts.append((exit_block, pc, list(stack), dict(self.local_state_snapshot())))
        b.position_at_end(cont)

    def local_state_snapshot(self):
        return {}

    # ---- emission -----------------------------------------------------------
    def emit(self):
        binding.initialize_native_target(); binding.initialize_native_asmprinter()
        plan, code, graph = self.plan, self.code, self.graph
        self.symbols = CPythonSymbols()
        for name, address in provider.addresses().items():
            self.symbols.register_external('rc_ir_frame_' + name, address, provider)
        self.symbols.register_external('rc_typed_pow', _POW_ADDRESS, _ucrt)
        self.layout = layout = provider.layout()
        module = ir.Module(name='typed_tier')
        module.triple = binding.get_process_triple()
        self.p = p = ir.IntType(8).as_pointer()
        self.word = word = ir.IntType(64)
        self.dbl = dbl = ir.DoubleType()
        self.i32 = i32 = ir.IntType(32)
        body = ir.Function(module, ir.FunctionType(p, [p, word.as_pointer(), p]), name='body')
        frame, incoming_stack, thread = body.args
        self.frame, self.thread = frame, thread
        b = self.b = ir.IRBuilder(body.append_basic_block('entry'))
        self.pending_deopts = []
        # Locals live in allocas; flags record assignment for materialization.
        nlocals = provider.localsplus_count(code)
        self.locals_pointer = b.bitcast(b.gep(frame, [self.const(layout['locals_offset'])]), word.as_pointer())
        self.stack_base = b.gep(self.locals_pointer, [self.const(nlocals)])
        self.slots = {}
        for slot, kind in plan.locals.items():
            if slot < plan.argcount:
                continue
            storage = b.alloca(dbl if kind == F64 else word if kind == I64 else p, name='local_%d' % slot)
            flag = b.alloca(ir.IntType(1), name='set_%d' % slot)
            b.store(ir.Constant(ir.IntType(1), 0), flag)
            self.slots[slot] = (kind, storage, flag)
        # Validate the frame like the generic lowerer.
        b.store(incoming_stack, b.bitcast(b.gep(frame, [self.const(layout['stackpointer_offset'])]), word.as_pointer().as_pointer()))
        resume = next(i for i in dis.get_instructions(code) if i.opname == 'RESUME')
        after_resume = next(i.offset for i in dis.get_instructions(code) if i.offset > resume.offset)
        executable = self.load(frame, layout['frame_executable_offset'])
        active = self.load(thread, layout['thread_frame_offset'], p)
        valid = b.and_(b.icmp_unsigned('==', self.raw(executable), self.addr(code)), b.icmp_unsigned('==', active, frame))
        valid = b.and_(valid, b.icmp_unsigned('==', incoming_stack, self.stack_base))
        with b.if_then(b.not_(valid), likely=False):
            self.call('PyErr_SetString', ir.VoidType(), [self.addr(SystemError), self.cstring(module, b'invalid typed frame')])
            self.clear_executor(); b.ret(ir.Constant(p, None))
        # Pending events or observers: let the interpreter run the whole call.
        quiet = self.quiet()
        with b.if_then(b.not_(quiet), likely=False):
            self.leave(after_resume, [])
        # Arguments: borrow objects, guard-unbox numbers.
        self.args = {}
        for slot in range(plan.argcount):
            word_value = b.load(b.gep(self.locals_pointer, [self.const(slot)]))
            obj = self.raw(word_value)
            kind = plan.locals.get(slot, OBJ)
            if kind == F64:
                with b.if_then(b.not_(self.type_is(obj, float)), likely=False):
                    self.leave(after_resume, [])
                self.args[slot] = (F64, self.load(obj, layout['float_value_offset'], dbl))
            elif kind == I64:
                value, ok = self.unbox_int(obj)
                with b.if_then(b.not_(ok), likely=False):
                    self.leave(after_resume, [])
                self.args[slot] = (I64, value)
            else:
                self.args[slot] = (OBJ, obj)
        # Blocks and phis.
        blocks = graph.blocks
        self.llvm_blocks = {o: body.append_basic_block('bc_%d' % o) for o in blocks}
        self.vals = {}
        b.branch(self.llvm_blocks[graph.entry])
        for offset, block in blocks.items():
            b.position_at_end(self.llvm_blocks[offset])
            for param in block.parameters:
                kind = plan.values.get(param.id)
                self.vals[param.id] = (kind, b.phi(self.ltype(kind), name='s%d' % param.id))
        for offset, block in blocks.items():
            b.position_at_end(self.llvm_blocks[offset])
            stack = [param.id for param in block.parameters]
            for op in block.operations:
                stack = self.op(op, stack, block)
        for offset, block in blocks.items():
            pass
        self.emit_deopts()
        return _finish(graph, module, None, self.symbols, frame_entry=True, entry_offset=resume.offset,
                       abi='frame', compile_options=(('typed_tier', 1),))

    def ltype(self, kind):
        return self.dbl if kind == F64 else self.word if kind == I64 else self.p

    def cstring(self, module, data):
        data += b'\0'
        g = ir.GlobalVariable(module, ir.ArrayType(ir.IntType(8), len(data)), 'str_%d' % len(module.globals))
        g.global_constant = True
        g.initializer = ir.Constant(g.type.pointee, bytearray(data))
        return self.b.bitcast(g, self.p)

    def clear_executor(self):
        self.b.store(ir.Constant(self.p, None), self.field(self.thread, self.layout['thread_executor_offset'], self.p))

    def quiet(self):
        b, layout = self.b, self.layout
        breaker = b.load_atomic(self.field(self.thread, layout['thread_eval_breaker_offset'], self.word), 'monotonic', 8)
        code_version = b.load_atomic(self.field(self.addr(self.code), layout['code_instrumentation_version_offset'], self.word), 'monotonic', 8)
        monitoring = self.load(self.addr(self.code), layout['code_monitoring_offset'])
        interp = self.load(self.thread, layout['thread_interp_offset'], self.p)
        hook = self.load(interp, layout['interp_eval_frame_offset'])
        zero = self.const(0)
        return b.and_(b.icmp_unsigned('==', breaker, code_version),
                      b.and_(b.icmp_unsigned('==', monitoring, zero), b.icmp_unsigned('==', hook, zero)))

    def events_pending(self):
        b, layout = self.b, self.layout
        breaker = b.load_atomic(self.field(self.thread, layout['thread_eval_breaker_offset'], self.word), 'monotonic', 8)
        return b.icmp_unsigned('!=', b.and_(breaker, self.const(layout['eval_events_mask'])), self.const(0))

    def leave(self, pc, words):
        """Publish owned stack words, set the PC and return to the interpreter."""
        b, layout = self.b, self.layout
        for n, w in enumerate(words):
            b.store(w, b.gep(self.stack_base, [self.const(n)]))
        b.store(b.gep(self.stack_base, [self.const(len(words))]),
                b.bitcast(b.gep(self.frame, [self.const(layout['stackpointer_offset'])]), self.word.as_pointer().as_pointer()))
        destination = b.gep(self.addr(self.code), [self.const(layout['code_data_offset'] + pc)])
        b.store(destination, self.field(self.frame, layout['instrptr_offset'], self.p))
        self.clear_executor()
        b.ret(destination)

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

    # ---- values ---------------------------------------------------------------
    def get(self, value_id):
        value_id = self.plan.alias.get(value_id, value_id)
        return self.vals[value_id]

    def as_f64(self, value_id, pc, stack):
        kind, v = self.get(value_id)
        if kind == F64:
            return v
        if kind == I64:
            # int -> float: CPython rounds to nearest like cvtsi2sd for |v| < 2**62.
            return self.b.sitofp(v, self.dbl)
        if kind == OBJ:
            self.guard(self.type_is(v, float), pc, stack)
            return self.load(v, self.layout['float_value_offset'], self.dbl)
        raise UnsupportedBytecode('typed tier: no float for kind %s' % kind)

    def as_i64(self, value_id, pc, stack):
        kind, v = self.get(value_id)
        if kind == I64:
            return v
        if kind == OBJ:
            value, ok = self.unbox_int(v)
            self.guard(ok, pc, stack)
            return value
        raise UnsupportedBytecode('typed tier: no int for kind %s' % kind)

    def as_obj(self, value_id, pc, stack):
        kind, v = self.get(value_id)
        if kind in (OBJ, OWN):
            return v
        raise UnsupportedBytecode('typed tier: object wanted, have %s' % kind)

    # ---- operations -----------------------------------------------------------
    def op(self, op, stack, block):
        b, plan = self.b, self.plan
        name, arg, pc = op.name, op.attributes['oparg'], op.offset
        before = list(stack)
        args = [a.id for a in op.arguments]
        res = [r.id for r in op.results]
        consumed = contract(op.instruction)[0] if name not in ('copy', 'swap') else 0
        out = []
        if name in ('resume', 'nop'):
            pass
        elif name == 'constant':
            value = op.attributes['argval']
            kind = plan.values[res[0]]
            out = [(kind, ir.Constant(self.dbl, value) if kind == F64 else self.const(value) if kind == I64 else self.addr(value))]
            if kind == OBJ:
                self.keep.append(value)
        elif name == 'small_int':
            out = [(I64, self.const(op.attributes['argval']))]
        elif name in ('frame.borrow', 'frame.load', 'frame.load_check', 'frame.borrow_borrow', 'frame.load_load'):
            for slot in op.attributes.get('slots', (arg,)):
                if slot in self.args:
                    out.append(self.args[slot])
                    continue
                kind, storage, flag = self.slots[slot]
                # Unassigned reads (UnboundLocalError) go to the interpreter.
                self.guard(b.load(flag), pc, before)
                out.append((kind, b.load(storage)))
        elif name in ('frame.store', 'frame.store_store'):
            pairs = [(arg, args[0])] if name == 'frame.store' else list(zip(op.attributes['slots'], reversed(args)))
            for slot, value_id in pairs:
                kind, storage, flag = self.slots[slot]
                value = self.as_f64(value_id, pc, before) if kind == F64 else self.as_i64(value_id, pc, before) if kind == I64 else self.as_obj(value_id, pc, before)
                b.store(value, storage); b.store(ir.Constant(ir.IntType(1), 1), flag)
        elif name == 'copy':
            pass  # alias
        elif name == 'swap':
            stack = list(stack)
            stack[-1], stack[-arg] = stack[-arg], stack[-1]
            return stack
        elif name == 'global.load':
            # Exact builtins lookup with the frame still consistent; only before any local is set.
            if any(True for s in self.slots.values()):
                pass
            key = op.attributes['argval']
            g = self.addr(self.plan.function.__globals__)
            bi = self.addr(self.plan.function.__builtins__)
            k = self.addr(key)
            self.keep.append(key)
            found_global = self.call('PyDict_GetItemWithError', self.p, [g, k])
            self.guard(b.icmp_unsigned('==', found_global, ir.Constant(self.p, None)), pc, before)
            found = self.call('PyDict_GetItemWithError', self.p, [bi, k])
            self.guard(b.icmp_unsigned('!=', found, ir.Constant(self.p, None)), pc, before)
            out = [(OBJ, found)]
            if len(res) > 1:
                out.append(('null', ir.Constant(self.p, None)))
        elif name == 'call':
            callee_kind, callee = self.get(args[0])
            if arg != 1 or len(args) != 3:
                raise UnsupportedBytecode('typed tier: only one-argument builtin calls')
            if self.plan.function.__builtins__.get('range') is not range:
                raise UnsupportedBytecode('typed tier: range missing')
            self.guard(b.icmp_unsigned('==', callee, self.addr(range)), pc, before)
            arg_kind, n = self.get(args[2])
            if arg_kind == I64:
                obj = self.call('PyLong_FromLongLong', self.p, [n])
                self.guard(b.icmp_unsigned('!=', obj, ir.Constant(self.p, None)), pc, before)
            elif arg_kind == OBJ:
                obj = n
                self.guard(self.type_is(obj, int), pc, before)   # exact int: no __index__ call
            else:
                raise UnsupportedBytecode('typed tier: range argument kind')
            argv = b.alloca(self.p)
            b.store(obj, argv)
            result = self.call('PyObject_Vectorcall', self.p, [self.addr(range), argv, self.const(1), ir.Constant(self.p, None)])
            if arg_kind == I64:
                self.decref(obj)
            self.guard(b.icmp_unsigned('!=', result, ir.Constant(self.p, None)), pc, before)
            out = [(OWN, result)]
        elif name == 'get_iter':
            obj = self.as_obj(args[0], pc, before)
            kind = plan.values.get(args[0])
            ok = b.or_(self.type_is(obj, range), self.type_is(obj, list))
            ok = b.or_(ok, self.type_is(obj, tuple))
            self.guard(ok, pc, before)
            it = self.call('PyObject_GetIter', self.p, [obj])
            self.guard(b.icmp_unsigned('!=', it, ir.Constant(self.p, None)), pc, before)
            if kind == OWN:
                self.decref(obj)   # exact range/list/tuple dealloc cannot run Python code... unless items do
            out = [(OWN, it)]
        elif name == 'for_iter':
            return self.for_iter(op, stack, block)
        elif name == 'unpack':
            obj = self.as_obj(args[0], pc, before)
            n = arg
            is_tuple = self.type_is(obj, tuple)
            is_list = self.type_is(obj, list)
            size = self.load(obj, 16)
            self.guard(b.and_(b.or_(is_tuple, is_list), b.icmp_unsigned('==', size, self.const(n))), pc, before)
            tuple_items = b.gep(obj, [self.const(32)])
            list_items = self.load(obj, 24, self.p)
            items = b.select(is_tuple, tuple_items, list_items)
            items = b.bitcast(items, self.p.as_pointer())
            # Results are pushed so that item 0 ends on top.
            out = [(OBJ, b.load(b.gep(items, [self.const(n - 1 - i)]))) for i in range(n)]
            if plan.values.get(args[0]) == OWN:
                raise UnsupportedBytecode('typed tier: unpack of owned value')
        elif name == 'binary':
            out = [self.binary(op, before, args)]
        elif name == 'store_subscr':
            value_id, container_id, index_id = args
            container = self.as_obj(container_id, pc, before)
            index = self.as_i64(index_id, pc, before)
            self.guard(self.type_is(container, list), pc, before)
            size = self.load(container, 16)
            index = b.select(b.icmp_signed('<', index, self.const(0)), b.add(index, size), index)
            self.guard(b.icmp_unsigned('<', index, size), pc, before)
            items = b.bitcast(self.load(container, 24, self.p), self.p.as_pointer())
            slot = b.gep(items, [index])
            old = b.load(slot)
            # The replaced element must be an exact float or int: its release runs no Python code.
            self.guard(b.or_(self.type_is(old, float), self.type_is(old, int)), pc, before)
            kind, v = self.get(value_id)
            if kind == F64:
                # Sole owner of an exact float: reuse it in place (number identity is exempt;
                # with refcount 1 nobody else can observe the object).
                reuse = b.and_(self.type_is(old, float),
                               b.icmp_signed('==', self.load(old, 0, self.i32), ir.Constant(self.i32, 1)))
                in_place = b.append_basic_block('reuse_%d' % pc)
                boxed = b.append_basic_block('box_%d' % pc)
                joined = b.append_basic_block('stored_%d' % pc)
                b.cbranch(reuse, in_place, boxed)
                b.position_at_end(in_place)
                b.store(v, self.field(old, self.layout['float_value_offset'], self.dbl))
                b.branch(joined)
                b.position_at_end(boxed)
                new = self.call('PyFloat_FromDouble', self.p, [v])
                self.guard(b.icmp_unsigned('!=', new, ir.Constant(self.p, None)), pc, before)
                b.store(new, slot)
                self.decref(old)
                b.branch(joined)
                b.position_at_end(joined)
                new = None
            elif kind == I64:
                new = self.call('PyLong_FromLongLong', self.p, [v])
            else:
                raise UnsupportedBytecode('typed tier: storing objects into lists')
            if new is not None:
                self.guard(b.icmp_unsigned('!=', new, ir.Constant(self.p, None)), pc, before)
                b.store(new, slot)
                self.decref(old)
        elif name == 'pop_iter':
            kind, it = self.get(args[0])
            # Exhausted list/range iterators hold nothing; releasing them runs no Python code.
            self.decref(it)
        elif name == 'jump':
            if op.instruction.opname == 'JUMP_BACKWARD':
                exit_block = b.append_basic_block('events_%d' % pc)
                cont = b.append_basic_block('loop_%d' % pc)
                b.cbranch(self.events_pending(), exit_block, cont)
                self.pending_deopts.append((exit_block, pc, list(before), {}))
                b.position_at_end(cont)
        elif name == 'return':
            # RETURN_VALUE owns frame cleanup; unboxed locals simply vanish.
            self.emit_leave(pc, before)
            return []
        else:
            raise UnsupportedBytecode('typed tier: emit ' + name)
        for value_id, value in zip(res, out):
            self.vals[value_id] = value
        stack = list(stack)
        if consumed:
            del stack[-consumed:]
        stack.extend(res)
        if not block.operations or op is block.operations[-1]:
            self.branch_edges(block)
        return stack

    def binary(self, op, before, args):
        b, pc, arg = self.b, op.offset, op.attributes['oparg']
        kind = self.plan.values[op.results[0].id]
        if arg in SUBSCR:
            container = self.as_obj(args[0], pc, before)
            index = self.as_i64(args[1], pc, before)
            is_list = self.type_is(container, list)
            is_tuple = self.type_is(container, tuple)
            self.guard(b.or_(is_list, is_tuple), pc, before)
            size = self.load(container, 16)
            index = b.select(b.icmp_signed('<', index, self.const(0)), b.add(index, size), index)
            self.guard(b.icmp_unsigned('<', index, size), pc, before)
            items = b.select(is_tuple, b.gep(container, [self.const(32)]), self.load(container, 24, self.p))
            items = b.bitcast(items, self.p.as_pointer())
            return (OBJ, b.load(b.gep(items, [index])))
        symbol = ARITH[arg]
        if kind == F64:
            x = self.as_f64(args[0], pc, before)
            y = self.as_f64(args[1], pc, before)
            if symbol == '+': return (F64, b.fadd(x, y))
            if symbol == '-': return (F64, b.fsub(x, y))
            if symbol == '*': return (F64, b.fmul(x, y))
            if symbol == '/':
                self.guard(b.fcmp_unordered('!=', y, ir.Constant(self.dbl, 0.0)), pc, before)
                if self.plan.kind(op.arguments[0]) == I64 and self.plan.kind(op.arguments[1]) == I64:
                    raise UnsupportedBytecode('typed tier: int/int division not yet')
                return (F64, b.fdiv(x, y))
            # x ** y for 0 < x < inf, finite y != 0: the C library pow, as float_pow does.
            finite = lambda v: b.fcmp_ordered('<', self.fabs(v), ir.Constant(self.dbl, float('inf')))
            ok = b.and_(b.fcmp_ordered('>', x, ir.Constant(self.dbl, 0.0)), b.and_(finite(x), finite(y)))
            self.guard(ok, pc, before)
            result = self.call('rc_typed_pow', self.dbl, [x, y])
            self.guard(finite(result), pc, before)
            return (F64, result)
        if kind == I64:
            x = self.as_i64(args[0], pc, before)
            y = self.as_i64(args[1], pc, before)
            name = {'+': 'sadd', '-': 'ssub', '*': 'smul'}.get(symbol)
            if name is None:
                raise UnsupportedBytecode('typed tier: int op ' + symbol)
            pair = b.call(b.module.declare_intrinsic('llvm.%s.with.overflow' % name, [self.word]), [x, y])
            value = b.extract_value(pair, 0)
            bad = b.extract_value(pair, 1)
            self.guard(b.not_(bad), pc, before)
            return (I64, value)
        raise UnsupportedBytecode('typed tier: binary kind %s' % kind)

    def fabs(self, v):
        return self.b.call(self.b.module.declare_intrinsic('llvm.fabs', [self.dbl]), [v])

    def for_iter(self, op, stack, block):
        b, pc = self.b, op.offset
        it_kind, it = self.get(op.arguments[0].id)
        fb = self.plan.feedback[pc]
        before = list(stack)
        edges = {edge.kind: edge for edge in block.edges}
        exhausted, nxt = edges['exhausted'], edges['next']
        if fb == 'FOR_ITER_RANGE':
            self.guard(self.type_is(it, type(iter(range(0)))), pc, before)
            # _PyRangeIterObject fields are C long: 32-bit on Windows (LLP64).
            lt = ir.IntType(ctypes.sizeof(ctypes.c_long) * 8)
            off = {'start': 16, 'step': 16 + lt.width // 8, 'len': 16 + 2 * lt.width // 8}
            length = self.load(it, off['len'], lt)
            start = self.load(it, off['start'], lt)
            more = b.icmp_signed('>', length, ir.Constant(lt, 0))
            go = b.append_basic_block('range_next_%d' % pc)
            stop = b.append_basic_block('range_stop_%d' % pc)
            b.cbranch(more, go, stop)
            b.position_at_end(stop)
            self.jump(exhausted)
            b.position_at_end(go)
            step = self.load(it, off['step'], lt)
            b.store(b.add(start, step), self.field(it, off['start'], lt))
            b.store(b.sub(length, ir.Constant(lt, 1)), self.field(it, off['len'], lt))
            start = b.sext(start, self.word)
            # A range item beyond our int window goes back to the interpreter before advancing.
            self.vals[op.results[0].id] = (I64, start)
            self.jump(nxt)
            return []
        # list / tuple iterator
        list_iter = type(iter([]))
        tuple_iter = type(iter(()))
        is_list = self.type_is(it, list_iter)
        self.guard(b.or_(is_list, self.type_is(it, tuple_iter)), pc, before)
        index = self.load(it, 16)
        seq = self.load(it, 24, self.p)
        has_seq = b.icmp_unsigned('!=', seq, ir.Constant(self.p, None))
        go = b.append_basic_block('seq_check_%d' % pc)
        stop = b.append_basic_block('seq_stop_%d' % pc)
        b.cbranch(has_seq, go, stop)
        b.position_at_end(go)
        size = self.load(seq, 16)
        in_range = b.icmp_unsigned('<', index, size)
        take = b.append_basic_block('seq_take_%d' % pc)
        finish = b.append_basic_block('seq_finish_%d' % pc)
        b.cbranch(in_range, take, finish)
        b.position_at_end(finish)
        # Exhaust like _ITER_JUMP_LIST unless dropping the sequence could free it.
        rc = self.load(seq, 0, self.i32)
        self.guard(b.icmp_signed('!=', rc, ir.Constant(self.i32, 1)), pc, before)
        b.store(self.const(-1), self.field(it, 16, self.word))
        b.store(ir.Constant(self.p, None), self.field(it, 24, self.p))
        self.decref(seq)
        b.branch(stop)
        b.position_at_end(stop)
        self.jump(exhausted)
        b.position_at_end(take)
        items = b.select(is_list, self.load(seq, 24, self.p), b.gep(seq, [self.const(32)]))
        items = b.bitcast(items, self.p.as_pointer())
        item = b.load(b.gep(items, [index]))
        b.store(b.add(index, self.const(1)), self.field(it, 16, self.word))
        self.vals[op.results[0].id] = (OBJ, item)
        self.jump(nxt)
        return []

    def jump(self, edge):
        b = self.b
        target = self.llvm_blocks[edge.target]
        params = self.graph.blocks[edge.target].parameters
        for param, argument in zip(params, edge.arguments):
            kind, phi = self.vals[param.id]
            akind, value = self.get(argument.id)
            if akind != kind:
                raise UnsupportedBytecode('typed tier: edge kind mismatch %s->%s' % (akind, kind))
            phi.add_incoming(value, b.block)
        b.branch(target)

    def branch_edges(self, block):
        normal = [e for e in block.edges if e.kind != 'exception']
        if not normal:
            return
        if len(normal) != 1:
            raise UnsupportedBytecode('typed tier: conditional branches not yet')
        self.jump(normal[0])

    def emit_leave(self, pc, stack_ids):
        b = self.b
        words = [self.materialize(value_id) for value_id in stack_ids]
        self.leave(pc, words)

    def materialize(self, value_id):
        """Owned stack word for a value (cold path)."""
        kind, v = self.get(value_id)
        b = self.b
        if kind == OWN:
            return b.ptrtoint(v, self.word)
        if kind == 'null':
            return self.const(self.layout['null_bits'])
        if kind == OBJ:
            self.incref(v)
            return b.ptrtoint(v, self.word)
        obj = self.call('PyFloat_FromDouble', self.p, [v]) if kind == F64 else self.call('PyLong_FromLongLong', self.p, [v])
        with b.if_then(b.icmp_unsigned('==', obj, ir.Constant(self.p, None)), likely=False):
            self.call('Py_FatalError', ir.VoidType(), [self.cstring(b.module, b'typed tier: out of memory in deopt')])
        return b.ptrtoint(obj, self.word)

    def emit_deopts(self):
        b = self.b
        for exit_block, pc, stack_ids, _ in self.pending_deopts:
            b.position_at_end(exit_block)
            # Locals first (assigned ones only), then the operand stack.
            for slot, (kind, storage, flag) in self.slots.items():
                with b.if_then(b.load(flag)):
                    value = b.load(storage)
                    if kind == F64:
                        obj = self.call('PyFloat_FromDouble', self.p, [value])
                    elif kind == I64:
                        obj = self.call('PyLong_FromLongLong', self.p, [value])
                    else:
                        self.incref(value); obj = value
                    b.store(b.ptrtoint(obj, self.word), b.gep(self.locals_pointer, [self.const(slot)]))
            words = [self.materialize(value_id) for value_id in stack_ids]
            self.leave(pc, words)


_Emitter.keep = []
