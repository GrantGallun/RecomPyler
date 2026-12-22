"""Growable private reference lists and recursive numeric record methods.

All references are integer offsets into an owned array. Method recursion
uses a second checked array for scalar locals. Neither buffer address
can enter an application slot. Calls never retain a pointer across growth.
"""
import ast
import math
import sys

from . import _native_numeric as numeric
from . import _native_records as records
from . import _stencil_ops as st
from ._native_numeric import Scalar, _I, _B, _F, _scalar
from ._native_records import _REF
from ._native_tree import Decline, plain_declaration, record_loop, require


_LIST = "reference_list"
_LIST_CTOR = object()
_REAL = "float_or_integer_zero"
_NUMBER = "bounded_integer_or_float"
_TEXT = "opaque_private_text"
_LIMIT = 1 << 20


def _values(result):
    return result if type(result) is tuple else (result,)


class Program(records.Program):
    nested_calls = False
    allow_globals = True
    class_state = True
    # No operation can invoke repr, index a record or ask for its length.
    # A length override also disables the default object truth shortcut.
    special_methods = ('__init__', '__repr__', '__getitem__', '__len__')
    # The integer sentinel has the bits of -0.0. A NaN payload keeps all
    # finite numbers representable. A collision still triggers replay.
    missing = 0x7ff8000000000001

    def __init__(self, removals=False, *, syntax=None):
        numeric.Program.__init__(self)
        self.syntax = syntax
        self.removals = removals
        self.tags = {}
        self.class_fields = set()
        self.unshadowed = set()
        self.class_epoch = 0
        self.owners = {}
        self.tagged = {}
        self.conflict = None
        self.kinds = {}
        self.fixed = {}
        self.calls = {}
        self.heap = self.buffer().base
        self.stack = self.buffer().base
        self.sp = self.alloc()
        self.depth = self.alloc()
        self.emit(st.ST_INIT_FILL, self.heap, self.slot(1), self.slot(self.missing))
        self.emit(st.ST_INIT_FILL, self.stack, self.slot(records._CAP), self.slot(0))
        self.emit(st.ST_MOV, self.slot(0), dst=self.sp)
        self.emit(st.ST_MOV, self.slot(0), dst=self.depth)

    def layout(self, tree):
        super().layout(tree)
        if self.tagged:
            # Specialize the retry to the receiver types available at
            # each call. A later type arriving on a back edge replays.
            self.constructed = set()
        for name in self.tagged:
            require(name in self.offsets and len(self.offsets) < 48)
            self.offsets['kind', name] = len(self.offsets) + 1

    def module_scope(self):
        return Scope(self, self.globals)

    def class_scope(self, cls):
        return Scope(self, cls.fields)

    def method(self, cls, node):
        if self.tagged:
            self.owners[node] = cls
        if not node.decorator_list:
            return super().method(cls, node)
        require('classmethod' not in self.globals
                and 'classmethod' not in cls.fields and node.name != '__init__')
        return numeric._function(node, allow_class_method=True)

    def definition(self, node):
        if (isinstance(node, ast.ClassDef) and len(node.bases) == 1
                and isinstance(node.bases[0], ast.Name) and node.bases[0].id == 'list'):
            # The numeric namespace excludes rebinding list. Never erase a
            # subclass with overrides, decorators or observable class state.
            require(plain_declaration(node) and all(isinstance(s, ast.Pass) for s in node.body))
            name = records._name(node.name)
            require(name not in self.globals)
            self.globals[name] = _LIST_CTOR
            return
        super().definition(node)

    def append(self, value):
        self.emit(st.ST_CALL_HELPER, self.heap, value, bits=st.ST_HELPER_LOCAL_APPEND)


class Activation:
    """One shared method body with a bounded stack of suspended callers."""

    def __init__(self, caller, args):
        self.p = p = caller.p
        self.site = caller.temp(_I).slot
        self.pending = caller.temp(_I).slot
        self.inputs = [caller.temp(x.kind) for x in args]
        self.base = set(range(p.words)) - set(p.free)
        self.saved = {self.site}
        self.sites = []
        self.arguments(args)
        p.emit(st.ST_MOV, p.slot(0), dst=self.site)
        self.entry = len(p.rows)
        p.tick()
        # A shallow set of live slots can otherwise admit more calls than
        # Python's recursion limit, especially with inlined intermediaries.
        p.emit(st.ST_IADD, p.depth, p.slot(1), p.depth)
        p.guard(st.ST_BR_ILE, p.depth, p.slot(32))

    def arguments(self, args):
        require(len(args) == len(self.inputs))
        for dst, src in zip(self.inputs, args):
            self.p.emit(st.ST_MOV, _scalar(src, dst.kind).slot, dst=dst.slot)

    def call(self, caller, args):
        p = self.p
        self.arguments(args)
        result = self.child.result
        require(result is not None)
        # Preserve only temporaries and locals live at a recursive edge.
        # Shared result, argument, constant and owner slots are excluded.
        live = set(range(p.words)) - self.base - set(p.free) - set(p.constants.values())
        self.saved.update(live - {v.slot for v in _values(result)})
        p.emit(st.ST_MOV, p.slot(len(self.sites) + 1), dst=self.pending)
        self.sites.append(p.emit(st.ST_JMP, target=len(p.rows) + 1))
        if type(result) is tuple:
            return tuple(caller.copy(x) for x in result)
        return caller.copy(result)

    def finish(self):
        p = self.p
        p.emit(st.ST_ISUB, p.depth, p.slot(1), p.depth)
        if not self.sites:
            return
        done = p.emit(st.ST_BR_IEQ, self.site, p.slot(0))
        p.emit(st.ST_MOV, self.site, dst=self.pending)
        slots = sorted(self.saved)
        for slot in reversed(slots):
            p.emit(st.ST_ISUB, p.sp, p.slot(1), p.sp)
            p.emit(st.ST_ARR_LOAD, p.stack, p.sp, slot)
        for i, row in enumerate(self.sites, 1):
            p.emit(st.ST_BR_IEQ, self.pending, p.slot(i), target=row[5])
        p.emit(st.ST_DEOPT)
        for row in self.sites:
            p.patch(row)
        for slot in slots:
            p.emit(st.ST_ARR_STORE, p.stack, p.sp, slot)
            p.emit(st.ST_IADD, p.sp, p.slot(1), p.sp)
        p.emit(st.ST_MOV, self.pending, dst=self.site)
        p.emit(st.ST_JMP, target=self.entry)
        p.patch(done)


class Scope(records.Scope):
    direct_dispatch = True

    def __init__(self, program, env, fn=None):
        super().__init__(program, env, fn)
        self.pair_names = self.facts.pairs if fn else set()

    def module_statement(self, stmt):
        p = self.p
        if isinstance(stmt, ast.Import):
            require(len(stmt.names) == 1 and stmt.names[0].name == 'math'
                    and stmt.names[0].asname is None and 'math' not in p.globals
                    and 'math' in sys.builtin_module_names)
            p.globals['math'] = math
        elif isinstance(stmt, ast.For):
            # Module loop variables remain visible to callees. Only an
            # otherwise unused induction name can stay private here.
            require(record_loop(stmt) and stmt.target.id not in p.globals)
            self.statements([stmt])
        else:
            super().module_statement(stmt)

    def class_assignment(self, stmt):
        target = stmt.target if isinstance(stmt, ast.AugAssign) else stmt.targets[0]
        require(isinstance(target.value, ast.Name)
                and type(self.read(target.value.id)) is records.frames.Class)
        self.statements([stmt])

    def class_value(self, obj, name):
        # A record tag identifies the actual class, including when the
        # requested value was declared on a parent.
        p = self.p
        tag = self.fetch(_scalar(obj, _REF).slot, _I)
        exits = []
        result = None
        for cls, ident in p.tags.items():
            field = records._lookup(cls, name)
            if type(field) is not Scalar:
                continue
            if result is None:
                result = self.temp(field.kind)
            skip = p.emit(st.ST_BR_INE, tag.slot, p.slot(ident))
            p.emit(st.ST_MOV, _scalar(field, result.kind).slot, dst=result.slot)
            exits.append(p.emit(st.ST_JMP))
            p.patch(skip)
        require(exits)
        p.emit(st.ST_DEOPT)
        for row in exits:
            p.patch(row)
        return result

    def reserve(self, size, header, kind):
        p = self.p
        result = self.temp(kind)
        p.emit(st.ST_MOV, p.heap + 1, dst=result.slot)
        p.guard(st.ST_BR_ILE, result.slot, p.slot(_LIMIT - size))
        p.append(header)
        if size == 1:
            return result
        count = self.temp(_I).slot
        p.emit(st.ST_MOV, p.slot(size - 1), dst=count)
        start = len(p.rows)
        p.append(p.slot(p.missing))
        p.emit(st.ST_ISUB, count, p.slot(1), count)
        p.emit(st.ST_BR_IGT, count, p.slot(0), target=start)
        return result

    def new_list(self):
        p = self.p
        seq = self.reserve(4 if p.removals else 2, p.slot(0), _LIST)
        if p.removals:
            # An unallocated block has mask -1. A drained block keeps its
            # old mask and head so refilling it does not consume the arena.
            p.emit(st.ST_ARR_STORE, p.heap, self.offset(seq, 2), p.slot(-1))
            p.emit(st.ST_ARR_STORE, p.heap, self.offset(seq, 3), p.slot(0))
        return seq

    def sequence(self, node):
        require(isinstance(node, ast.List) and (not node.elts or self.p.removals))
        seq = self.new_list()
        for item in node.elts:
            self.extend(seq, self.expr(item))
        return seq

    def offset(self, seq, delta):
        addr = self.temp(_I).slot
        self.p.emit(st.ST_IADD, seq.slot, self.p.slot(delta), addr)
        return addr

    def data(self, seq):
        header = self.offset(seq, 1)
        return header, self.fetch(header, _I).slot

    def ring(self, seq):
        if self.p.removals:
            return tuple(self.fetch(self.offset(seq, i), _I).slot for i in (2, 3))

    def position(self, base, index, ring, dst):
        p = self.p
        if ring:
            mask, head = ring
            p.emit(st.ST_IADD, index, head, dst)
            p.emit(st.ST_IAND, dst, mask, dst)
            index = dst
        p.emit(st.ST_IADD, base, index, dst)
        return dst

    def extend(self, seq, item):
        p = self.p
        _scalar(seq, _LIST)
        _scalar(item, _REF)
        count = self.fetch(seq.slot, _I).slot
        header, base = self.data(seq)
        index, word = self.temp(_I).slot, self.temp(_I).slot
        # Capacity is the next power of two. On a full block, append a
        # new one and update only the shared descriptor. Earlier aliases
        # continue to address that descriptor even when the owner moves.
        ring = self.ring(seq)
        if ring:
            mask, head = ring
            space = p.emit(st.ST_BR_ILE, count, mask)
        else:
            p.emit(st.ST_ISUB, count, p.slot(1), index)
            p.emit(st.ST_IAND, count, index, index)
            space = p.emit(st.ST_BR_INE, index, p.slot(0))
        p.emit(st.ST_IADD, count, count, index)
        p.emit(st.ST_IADD, p.heap + 1, index, index)
        p.guard(st.ST_BR_ILT, index, p.slot(_LIMIT))
        p.emit(st.ST_ARR_STORE, p.heap, header, p.heap + 1)
        p.emit(st.ST_MOV, count, dst=index)
        empty = p.emit(st.ST_BR_IEQ, count, p.slot(0))
        start = len(p.rows)
        if ring:
            # Copy in logical order even when the old block wraps.
            p.emit(st.ST_IAND, head, mask, word)
            p.emit(st.ST_IADD, base, word, word)
            p.emit(st.ST_ARR_LOAD, p.heap, word, word)
            p.emit(st.ST_IADD, head, p.slot(1), head)
        else:
            p.emit(st.ST_ARR_LOAD, p.heap, base, word)
        p.append(word)
        if not ring:
            p.emit(st.ST_IADD, base, p.slot(1), base)
        p.emit(st.ST_ISUB, index, p.slot(1), index)
        p.emit(st.ST_BR_IGT, index, p.slot(0), target=start)
        p.emit(st.ST_MOV, count, dst=index)
        p.patch(empty)
        start = len(p.rows)
        p.append(p.slot(0))
        p.emit(st.ST_ISUB, index, p.slot(1), index)
        p.emit(st.ST_BR_IGT, index, p.slot(0), target=start)
        p.emit(st.ST_ARR_LOAD, p.heap, header, base)
        if ring:
            p.emit(st.ST_ISUB, p.heap + 1, base, mask)
            p.emit(st.ST_ISUB, mask, p.slot(1), mask)
            p.emit(st.ST_MOV, p.slot(0), dst=head)
            p.emit(st.ST_ARR_STORE, p.heap, self.offset(seq, 2), mask)
            p.emit(st.ST_ARR_STORE, p.heap, self.offset(seq, 3), head)
        p.patch(space)
        self.position(base, count, ring, index)
        p.emit(st.ST_ARR_STORE, p.heap, index, item.slot)
        p.emit(st.ST_IADD, count, p.slot(1), count)
        p.emit(st.ST_ARR_STORE, p.heap, seq.slot, count)
        return Scalar(_REF, p.slot(0))

    def address(self, node):
        seq = _scalar(self.expr(node.value), _LIST)
        index = self.copy(_scalar(self.expr(node.slice), _I)).slot
        count = self.fetch(seq.slot, _I).slot
        self.normalize(index, count)
        return self.position(self.data(seq)[1], index, self.ring(seq), index), _REF

    def normalize(self, index, count):
        p = self.p
        positive = p.emit(st.ST_BR_IGE, index, p.slot(0))
        p.emit(st.ST_IADD, index, count, index)
        p.patch(positive)
        p.guard(st.ST_BR_IGE, index, p.slot(0))
        p.guard(st.ST_BR_ILT, index, count)

    def discard(self, seq, name, args):
        p = self.p
        count = self.fetch(seq.slot, _I).slot
        base = self.data(seq)[1]
        ring = self.ring(seq)
        mask, head = ring
        index, addr = self.temp(_I).slot, self.temp(_I).slot
        value = self.temp(_REF)
        if name == 'remove':
            # Only exact private records and None occur in these lists.
            # Record definitions exclude __eq__ and all finalizers.
            require(len(args) == 1)
            item = _scalar(args[0], _REF)
            p.emit(st.ST_MOV, p.slot(0), dst=index)
            search = len(p.rows)
            p.guard(st.ST_BR_ILT, index, count)
            p.tick()
            self.position(base, index, ring, addr)
            p.emit(st.ST_ARR_LOAD, p.heap, addr, value.slot)
            found = p.emit(st.ST_BR_IEQ, value.slot, item.slot)
            p.emit(st.ST_IADD, index, p.slot(1), index)
            p.emit(st.ST_JMP, target=search)
            p.patch(found)
        else:
            require(name == 'pop' and len(args) <= 1)
            p.emit(st.ST_MOV, _scalar(args[0], _I).slot if args else p.slot(-1), dst=index)
            self.normalize(index, count)
            self.position(base, index, ring, addr)
            p.emit(st.ST_ARR_LOAD, p.heap, addr, value.slot)
        p.emit(st.ST_ISUB, count, p.slot(1), count)
        # Popping the first item only advances the shared head. For a
        # middle removal shift the suffix into the hole, including wraps.
        middle = p.emit(st.ST_BR_INE, index, p.slot(0))
        p.emit(st.ST_IADD, head, p.slot(1), head)
        p.emit(st.ST_IAND, head, mask, head)
        p.emit(st.ST_ARR_STORE, p.heap, self.offset(seq, 3), head)
        done = p.emit(st.ST_JMP)
        p.patch(middle)
        shift = len(p.rows)
        end = p.emit(st.ST_BR_IGE, index, count)
        p.tick()
        p.emit(st.ST_IADD, index, p.slot(1), index)
        src = self.position(base, index, ring, self.temp(_I).slot)
        word = self.fetch(src, _REF)
        p.emit(st.ST_ARR_STORE, p.heap, addr, word.slot)
        p.emit(st.ST_MOV, src, dst=addr)
        p.emit(st.ST_JMP, target=shift)
        p.patch(end)
        p.patch(done)
        p.emit(st.ST_ARR_STORE, p.heap, seq.slot, count)
        return value if name == 'pop' else Scalar(_REF, p.slot(0))

    def dispatch(self, obj, name, args):
        if obj.kind != _LIST:
            return super().dispatch(obj, name, args)
        if name == 'append':
            require(len(args) == 1)
            return self.extend(obj, args[0])
        require(self.p.removals and name in ('pop', 'remove'))
        return self.discard(obj, name, args)

    def shared(self, target, args, lower):
        p = self.p
        # The record module namespace is append-only. New declarations
        # can change the set of possible method targets between calls.
        key = target, len(p.globals), p.class_epoch, tuple(_scalar(x).kind for x in args)
        if key not in p.bodies:
            p.bodies[key] = SharedBody(p, args)
        return p.bodies[key].call(self, args, lower)

    def invoke(self, fn, args):
        p = self.p
        require(isinstance(fn, ast.FunctionDef))
        sig = fn.args
        require(not (sig.vararg or sig.kwonlyargs or sig.kwarg or fn.returns)
                and all(not a.annotation for a in (*sig.posonlyargs, *sig.args)))
        missing = len(sig.args) + len(sig.posonlyargs) - len(args)
        require(0 <= missing <= len(sig.defaults))
        if missing:
            args = [*args, *map(self.expr, sig.defaults[-missing:])]
        if fn.decorator_list:
            # The class argument is a compile-time binding, never a scalar
            # address. It cannot be reassigned or put on the recursion stack.
            params = [*sig.posonlyargs, *sig.args]
            require(params and args and type(args[0]) is records.frames.Class
                    and params[0].arg not in p.analyze(fn).stores)
            return self.inline(fn, args)
        if fn in p.calls:
            return p.calls[fn].call(self, args)
        if p.nested_calls or not p.analyze(fn).recursive:
            return self.inline(fn, args)
        activation = p.calls[fn] = Activation(self, args)
        if args and hasattr(args[0], 'exact_class'):
            # Recursive inputs may change class. Dispatch still tests the
            # tag on every call and replays a mismatching specialization.
            activation.inputs[0].exact_class = args[0].exact_class
        result = self.inline(fn, activation.inputs, activation)
        activation.finish()
        del p.calls[fn]
        return result

    def inherited(self, node):
        fn = node.func
        proxy = fn.value
        require('super' not in self.locals and 'super' not in self.p.globals
                and not proxy.keywords and len(proxy.args) == 2
                and isinstance(proxy.args[0], ast.Name))
        base = self.read(proxy.args[0].id)
        require(type(base) is records.frames.Class)
        obj = _scalar(self.expr(proxy.args[1]), _REF)
        p = self.p
        tag = self.fetch(obj.slot, _I)
        matches = [p.emit(st.ST_BR_IEQ, tag.slot, p.slot(i))
                   for cls, i in p.tags.items() if records._inherits(cls, base)]
        p.emit(st.ST_DEOPT)
        for row in matches:
            p.patch(row)
        method = records._lookup(base.base, fn.attr)
        if method is None:
            require(fn.attr == '__init__' and not node.args)
            return Scalar(_REF, p.slot(0))
        require(isinstance(method, ast.FunctionDef) and not method.decorator_list)
        return self.invoke(method, [obj, *map(self.expr, node.args)])

    def call(self, node):
        require(not node.keywords)
        fn = node.func
        if (isinstance(fn, ast.Name) and
                (fn.id == 'list' or fn.id not in self.locals and self.p.globals.get(fn.id) is _LIST_CTOR)):
            require(not node.args)
            return self.new_list()
        if (isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Call)
                and isinstance(fn.value.func, ast.Name) and fn.value.func.id == 'super'):
            return self.inherited(node)
        if (isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name)
                and fn.value.id == 'math'):
            require(self.read('math') is math and len(node.args) == 1)
            if fn.attr == 'sqrt':
                arg = self.real(self.expr(node.args[0]))
                result = self.temp(_F)
                self.p.emit(st.ST_FSQRT, arg.slot, dst=result.slot)
                return result
            return numeric.Scope.call(self, node)
        if isinstance(fn, ast.Name) and fn.id == 'int':
            require(len(node.args) == 1)
            value = self.expr(node.args[0])
            require(hasattr(value, 'literal') and type(value.literal) in (int, float)
                    and -(1 << 63) <= value.literal < (1 << 63))
            return Scalar(_I, self.p.slot(int(value.literal)))
        if isinstance(fn, ast.Name) and fn.id == 'len':
            require(len(node.args) == 1)
            seq = _scalar(self.expr(node.args[0]), _LIST)
            return self.fetch(seq.slot, _I)
        return super().call(node)

    def expr(self, node, expected=None):
        mark = len(self.scratch)
        if (isinstance(node, ast.Name) and node.id in self.p.mutable_names
                and node.id not in self.locals):
            value = self.copy(super().expr(node))
        elif (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and node.value.id == 'math'):
            value = numeric.Scope.expr(self, node)
        elif (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
              and type(self.read(node.value.id)) is records.frames.Class):
            value = self.copy(_scalar(records._lookup(self.read(node.value.id), node.attr)))
        elif (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Attribute)
              and node.value.attr == '__class__'):
            value = self.class_value(self.expr(node.value.value), node.attr)
        elif (isinstance(node, ast.Attribute) and node.attr in self.p.class_fields
              and node.attr not in self.p.kinds):
            # A subsequent instance store could affect this read on the
            # next loop iteration, including through a different alias.
            self.p.unshadowed.add(node.attr)
            value = self.class_value(self.expr(node.value), node.attr)
        elif isinstance(node, ast.Attribute) and node.attr in self.p.tagged:
            value = self.tagged_load(node, expected)
        elif isinstance(node, ast.Constant) and type(node.value) is float:
            value = self.floating(node.value)
        elif isinstance(node, ast.Constant) and type(node.value) is str:
            # Only presence can be stored or forwarded. No numeric, truth,
            # comparison or output operation accepts this kind.
            value = Scalar(_TEXT, self.p.slot(0))
        elif (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod)
              and isinstance(node.left, ast.Constant) and type(node.left.value) is str):
            # One literal %s over an exact machine integer cannot call user
            # code or hit the integer digit limit. Preserve operand effects.
            fmt = node.left.value
            require(fmt.count('%') == 1 and '%s' in fmt)
            _scalar(self.expr(node.right), _I)
            value = Scalar(_TEXT, self.p.slot(0))
        else:
            value = _scalar(super().expr(node))
        if isinstance(node, ast.Constant):
            value.literal = node.value
        # Keep the result of a subexpression. Its input temporaries are
        # dead, including temporaries belonging to a completed inline call.
        scratch = self.scratch[mark:]
        del self.scratch[mark:]
        for slot in scratch:
            if slot == value.slot:
                self.scratch.append(slot)
            else:
                self.p.free.append(slot)
        return value

    def zero(self, value):
        return value.kind == _I and value.slot == self.p.slot(0)

    def merged(self, value):
        if value.kind in (_REAL, _F) or self.zero(value):
            return Scalar(_REAL, value.slot)
        return value

    def real(self, value):
        if value.kind == _REAL:
            return Scalar(_F, value.slot)
        return super().real(value)

    def binary(self, op, left, right):
        # The only integer admitted to a mixed field is zero, whose bits
        # already equal +0.0. Keep the possible Python type until an actual
        # float operand or true division forces a float result.
        a, b = left, right
        uncertain = False
        if _REAL in (a.kind, b.kind):
            require(isinstance(op, (ast.Add, ast.Sub, ast.Mult, ast.Div)))
            uncertain = _F not in (a.kind, b.kind) and not isinstance(op, ast.Div)
            for value in (a, b):
                if uncertain and value.kind == _I:
                    if isinstance(op, ast.Mult):
                        # int zero times a negative int has no negative sign.
                        self.p.guard(st.ST_BR_IGE, value.slot, self.p.slot(0))
                    else:
                        require(self.zero(value))
            a, b = self.real(a), self.real(b)
        result = numeric.Scope.binary(self, op, a, b)
        if uncertain:
            result.kind = _REAL
        if (isinstance(op, ast.Mult) and result.kind == _F
                and hasattr(left, 'literal') and hasattr(right, 'literal')):
            result.literal = left.literal * right.literal
        return result

    def tagged_load(self, node, expected=None):
        # The lexical owner is a specialization hint, not proof. Even
        # explicit unbound calls and aliases check the most recent store.
        p = self.p
        kinds = p.tagged[node.attr]
        cls = p.owners.get(self.fn)
        while cls and cls not in kinds:
            cls = cls.base
        kind = expected or kinds.get(cls)
        require(kind in (_I, _REF))
        obj = self.expr(node.value)
        value = self.fetch(self.field(obj, node.attr), kind)
        tag = self.fetch(self.offset(obj, p.offsets['kind', node.attr]), _I)
        p.guard(st.ST_BR_IEQ, tag.slot, p.slot(int(kind == _REF)))
        return value

    def field_store(self, obj, name, value):
        p = self.p
        if name in p.tagged:
            require(value.kind in (_I, _REF))
            p.kinds.setdefault(name, value.kind)
            p.tagged[name][p.owners.get(self.fn)] = value.kind
            addr = self.field(obj, name)
            tag = self.offset(obj, p.offsets['kind', name])
            p.emit(st.ST_ARR_STORE, p.heap, addr, value.slot)
            p.emit(st.ST_ARR_STORE, p.heap, tag, p.slot(int(value.kind == _REF)))
            return
        if {p.kinds.get(name), value.kind} == {_I, _REF}:
            p.conflict = name
            raise Decline
        super().field_store(obj, name, value)

    def test(self, node):
        if not isinstance(node, ast.Compare):
            return super().test(node)
        require(len(node.ops) == 1)
        op = type(node.ops[0])
        right = node.comparators[0]
        hint = None
        if (isinstance(node.left, ast.Attribute) and node.left.attr in self.p.tagged
                and isinstance(right, ast.Name)):
            hint = _scalar(self.read(right.id)).kind
        a = self.expr(node.left, hint)
        b = self.expr(right, a.kind)
        p = self.p
        if a.kind == b.kind == _REF:
            require(op in (ast.Is, ast.IsNot, ast.Eq, ast.NotEq))
            return p.emit(st.ST_BR_INE if op in (ast.Is, ast.Eq) else st.ST_BR_IEQ,
                          a.slot, b.slot)
        require(op in numeric._REL)
        rel = numeric._REL[op]
        if a.kind == b.kind == _I:
            return p.emit(st._I_CMP_NEG[rel], a.slot, b.slot)
        def exact(value):
            if value.kind in (_F, _REAL, _NUMBER):
                return value.slot
            slot = self.temp(_F).slot
            p.emit(st.ST_I64_TO_F64_EXACT, _scalar(value, _I).slot, dst=slot)
            return slot
        x, y = exact(a), exact(b)
        p.emit(st._F_CMP[rel], x, y, target=len(p.rows) + 2)
        return p.emit(st.ST_JMP)

    def store(self, node, value):
        if isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name) and type(self.read(node.value.id)) is records.frames.Class:
                cls = self.read(node.value.id)
                name = records._name(node.attr)
                cell = cls.fields.get(name)
                if cell is None:
                    # A new class binding can change inherited lookup. Only
                    # install it from unconditional module code. Previously
                    # compiled shared bodies keep the old binding.
                    require(self.fn is None and self.env is self.p.globals and not self.p.control)
                    previous = records._lookup(cls.base, name)
                    require(previous is None or type(previous) is Scalar)
                    cell = cls.fields[name] = self.p.cell(value.kind, None)
                    self.p.class_fields.add(name)
                    self.p.class_epoch += 1
                self.p.emit(st.ST_MOV, value.slot, dst=_scalar(cell, value.kind).slot)
                return
            require(node.attr not in self.p.unshadowed)
            # In the tagged retry, keep integer counters initialized to
            # literal zero distinct from zero-initialized float fields.
            if not (self.p.constructed is not None and value.kind == _I):
                value = self.merged(value)
        super().store(node, value)

    def bind(self, name, value, obj=None):
        if self.fn and name in self.facts.global_names:
            cell = _scalar(self.p.globals.get(name), value.kind)
            self.p.emit(st.ST_MOV, value.slot, dst=cell.slot)
            return
        if name in self.pair_names or name in self.env and self.env[name].kind == _REAL:
            value = self.merged(value)
        super().bind(name, value, obj)

    def returning(self, stmt):
        if not isinstance(stmt.value, ast.Tuple):
            require(type(self.result) is not tuple)
            return super().returning(stmt)
        require(len(stmt.value.elts) == 2)
        values = tuple(self.merged(self.expr(n)) for n in stmt.value.elts)
        if self.result is None:
            self.result = tuple(self.caller.temp(x.kind) for x in values)
        require(type(self.result) is tuple)
        for dst, src in zip(self.result, values):
            self.p.emit(st.ST_MOV, _scalar(src, dst.kind).slot, dst=dst.slot)
        self.exits.append(self.p.emit(st.ST_JMP))

    def statement(self, stmt):
        p = self.p
        if isinstance(stmt, ast.Global):
            require(self.fn is not None)
            return False
        if (self.fn and p.control and isinstance(stmt, ast.Expr)
                and isinstance(stmt.value, ast.Call) and isinstance(stmt.value.func, ast.Name)
                and stmt.value.func.id == 'print'):
            # No output has escaped. Let Python run the entire program if
            # a diagnostic path is taken, including argument evaluation.
            p.emit(st.ST_DEOPT)
            return True
        if isinstance(stmt, ast.For) and not isinstance(stmt.iter, ast.Call):
            if isinstance(stmt.iter, ast.Name) and isinstance(self.read(stmt.iter.id), ast.Call):
                return super().statement(stmt)
            require(isinstance(stmt.target, ast.Name) and not stmt.orelse)
            seq = _scalar(self.expr(stmt.iter), _LIST)
            index = self.temp(_I).slot
            p.emit(st.ST_MOV, p.slot(0), dst=index)
            head = len(p.rows)
            done = p.emit(st.ST_BR_IGE, index, self.fetch(seq.slot, _I).slot)
            p.tick()
            addr = self.data(seq)[1]
            ring = self.ring(seq)
            addr = self.position(addr, index, ring, self.temp(_I).slot if ring else addr)
            self.bind(stmt.target.id, self.fetch(addr, _REF))
            p.emit(st.ST_IADD, index, p.slot(1), index)
            self.nested(stmt.body)
            p.emit(st.ST_JMP, target=head)
            p.patch(done)
            return False
        if (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
                and isinstance(stmt.targets[0], ast.Tuple)):
            dst = stmt.targets[0].elts
            if isinstance(stmt.value, ast.Tuple):
                values = [self.copy(self.merged(self.expr(x))) for x in stmt.value.elts]
            else:
                require(isinstance(stmt.value, ast.Call))
                values = self.call(stmt.value)
                require(type(values) is tuple)
            require(len(values) == len(dst))
            for item, value in zip(dst, values):
                self.store(item, value)
            return False
        if (isinstance(stmt, ast.AugAssign) and isinstance(stmt.target, ast.Attribute)
                and (not isinstance(stmt.target.value, ast.Name)
                     or stmt.target.value.id in p.mutable_names
                     and stmt.target.value.id not in self.locals)):
            # The RHS can rebind a global. Retain the original receiver
            # for the write, exactly as for a computed receiver.
            obj = self.expr(stmt.target.value)
            name = stmt.target.attr
            require(name not in p.tagged)
            addr = self.field(obj, name)
            require(name in p.kinds)
            value = self.fetch(addr, p.kinds[name])
            p.guard(st.ST_BR_INE, value.slot, p.slot(p.missing))
            new = self.merged(self.binary(stmt.op, value, self.expr(stmt.value)))
            p.emit(st.ST_ARR_STORE, p.heap, addr, _scalar(new, value.kind).slot)
            return False
        return super().statement(stmt)

    def output(self, arg):
        kind, slot, precision = numeric.Scope.output(self, arg)
        require(kind in (_I, _F, _B))
        return kind, slot, precision


class SharedBody:
    """One non-reentrant lowering and a distinct continuation per call."""

    def __init__(self, p, args):
        self.inputs = [Scalar(v.kind, p.alloc()) for v in args]
        self.site = p.alloc()
        self.returns = []

    def call(self, caller, args, lower):
        p = caller.p
        for dst, src in zip(self.inputs, args):
            p.emit(st.ST_MOV, src.slot, dst=dst.slot)
        site = len(p.rows)
        p.emit(st.ST_CONST_I64, dst=self.site, bits=len(self.returns))
        if self.returns:
            p.emit(st.ST_JMP, target=self.entry)
        else:
            self.entry = len(p.rows)
            # The caller can have different live locals on every visit.
            # Keep the body's entire scratch pool private, including slots
            # freed by nested calls. Only the shared heap and globals escape.
            free, scratch = p.free, caller.scratch
            p.free, caller.scratch = [], []
            p.outlining = True
            self.result = lower(self.inputs)
            p.outlining = False
            p.free, caller.scratch = free, scratch
            self.exit = p.emit(st.ST_JMP)
        self.returns.append(len(p.rows))
        if p.nested_calls:
            p.edges[site] = self, self.returns[-1]
        if type(self.result) is tuple:
            return tuple(caller.copy(x) for x in self.result)
        return caller.copy(self.result)

    def finish(self, p, pivot):
        if len(self.returns) == 1:
            self.exit[5] = self.returns[0]
            return
        p.patch(self.exit)

        def route(lo, hi):
            if hi - lo == 1:
                p.emit(st.ST_JMP, target=self.returns[lo])
                return
            mid = (lo + hi) // 2
            p.emit(st.ST_CONST_I64, dst=pivot, bits=mid)
            right = p.emit(st.ST_BR_IGE, self.site, pivot)
            route(lo, mid)
            p.patch(right)
            route(mid, hi)

        route(0, len(self.returns))


class CompactProgram(Program):
    """Retry only after inline expansion exhausts the instruction limit."""

    def __init__(self, syntax):
        super().__init__(syntax.removals, syntax=syntax)
        self.bodies = {}
        self.outlining = False
        self.repeated = set()
        seen = set()
        for func in syntax.calls:
            if isinstance(func, ast.Attribute):
                key = ast.Attribute, func.attr
            elif isinstance(func, ast.Name):
                key = ast.Name, func.id
            else:
                continue
            if key in seen:
                self.repeated.add(key)
            seen.add(key)
        require(self.repeated)

    def module_scope(self):
        return CompactScope(self, self.globals)

    def finish_rows(self):
        require(any(len(body.returns) > 1 for body in self.bodies.values()))
        pivot = self.alloc()
        for body in self.bodies.values():
            body.finish(self, pivot)
        return super().finish_rows()


class CompactScope(Scope):
    def dispatch(self, obj, name, args):
        p = self.p
        dispatch = super().dispatch
        if p.outlining or p.calls or (ast.Attribute, name) not in p.repeated:
            return dispatch(obj, name, args)
        return self.shared(name, [obj, *args], lambda vs: dispatch(vs[0], name, vs[1:]))

    def invoke(self, fn, args):
        p = self.p
        invoke = super().invoke
        if (p.outlining or p.calls or not isinstance(fn, ast.FunctionDef)
                or (ast.Name, fn.name) not in p.repeated or p.globals.get(fn.name) is not fn):
            return invoke(fn, args)
        return self.shared(fn, args, lambda vs: invoke(fn, vs))


def lower(tree, *, allow_records=False):
    return records.lower(tree, graph=_attempt, allow_records=allow_records)


def _attempt(tree, syntax):
    try:
        program = Program(syntax.removals, syntax=syntax)
        try:
            return program.build(tree)
        except Decline:
            if program.conflict:
                retry = Program(syntax.removals, syntax=syntax)
                retry.tagged[program.conflict] = {}
                retry.facts = program.facts
                program = retry
                try:
                    return program.build(tree)
                except Decline:
                    pass
        if program.words >= st.STENCIL_MAX_SLOTS:
            from ._native_nested import NestedProgram
            return NestedProgram(program, tree).build(tree)
        if (len(program.rows) < st.STENCIL_MAX_INSTS and
                (len(program.rows) + len(program.constants) <= st.STENCIL_MAX_INSTS
                 or program.rows[-1][0] != st.ST_RET_NONE)):
            return None
        compact = CompactProgram(syntax)
        compact.tagged = {name: {} for name in program.tagged}
        compact.facts = program.facts
        return compact.build(tree)
    except (Decline, RecursionError):
        return None
