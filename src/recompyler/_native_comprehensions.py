"""Private record collections sharing the graph heap, calls and slot allocator."""
import ast

from . import _native_graphs as graph
from . import _native_hashes as hashes
from . import _stencil_ops as st
from ._native_declarations import normalize
from ._native_graphs import _LIST, _REF
from ._native_nested import NestedProgram, NestedScope
from ._native_numeric import FunctionFacts, Scalar, _B, _I, _scalar
from ._native_tree import Decline, clone, require, walk


def _is(kind, tag):
    return type(kind) is tuple and kind[0] == tag


def _item(seq):
    if seq.kind == _LIST:
        return _REF
    require(_is(seq.kind, 'vector'))
    return seq.kind[1]


def _single(node, name):
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == name and not node.keywords and len(node.args) == 1)


class Program(NestedProgram):
    def __init__(self, tree, enums):
        self.enums = enums
        self.boundary = None
        super().__init__(graph.Program(), tree)
        for arg in walk(tree):
            if (isinstance(arg, ast.AnnAssign) and isinstance(arg.value, ast.List)
                    and not arg.value.elts):
                self.kinds.setdefault(arg.target.attr, _LIST)
            if isinstance(arg, ast.arg) and hasattr(arg, 'field_hint'):
                self.kinds.setdefault(arg.arg, _I if arg.field_hint == 'int' else _B)
        require(not self.mixed)

    def analyze(self, fn):
        if fn not in self.facts:
            # Comprehension targets belong to their own scope. An outer
            # local with the same spelling keeps its normal initialization.
            changes = {}
            for loop in walk(fn):
                if isinstance(loop, ast.comprehension):
                    require(isinstance(loop.target, ast.Name))
                    changes[loop.target] = ast.Name(id=loop.target.id, ctx=ast.Load())
            self.facts[fn] = FunctionFacts(clone(fn, replacements=changes) if changes else fn)
        return self.facts[fn]

    def module_scope(self):
        return Scope(self, self.globals)

    def emit(self, op, a=0, b=0, dst=0, bits=0, target=None):
        if self.boundary is not None and op == st.ST_ARR_STORE:
            require(a == self.heap)
            self.guard(st.ST_BR_IGE, b, self.boundary.slot)
        return super().emit(op, a, b, dst, bits, target)


class Scope(NestedScope):
    def pack(self, fields, kind):
        p = self.p
        result = self.reserve(len(fields) + 1, p.slot(len(fields)), kind)
        for i, value in enumerate(fields, 1):
            p.emit(st.ST_ARR_STORE, p.heap, self.offset(result, i), value.slot)
        return result

    def append_word(self, seq, value):
        # The storage operation only copies words. Keep the element kind
        # on the vector descriptor and allow no untyped access to it.
        self.extend(Scalar(_LIST, seq.slot), Scalar(_REF, value.slot))

    def element(self, seq, index):
        addr = self.temp(_I).slot
        self.p.emit(st.ST_IADD, self.data(seq)[1], index, addr)
        return self.fetch(addr, _item(seq))

    def each(self, seq, visit, step=None):
        p = self.p
        index = self.temp(_I).slot
        p.emit(st.ST_MOV, p.slot(0), dst=index)
        head = len(p.rows)
        done = p.emit(st.ST_BR_IGE, index, self.fetch(seq.slot, _I).slot)
        p.tick()
        visit(self.element(seq, index))
        p.emit(st.ST_IADD, index, p.slot(1) if step is None else step, index)
        p.emit(st.ST_JMP, target=head)
        p.patch(done)

    def sequence(self, node):
        require(isinstance(node, ast.List))
        result = self.new_list()
        if node.elts:
            items = [self.expr(item) for item in node.elts]
            kind = items[0].kind
            for item in items:
                self.append_word(result, _scalar(item, kind))
            if kind != _REF:
                result.kind = 'vector', kind
        return result

    def iterable(self, node):
        if isinstance(node, ast.Name) and node.id in self.p.enums:
            result = self.new_list()
            for n in self.p.enums[node.id].values():
                self.append_word(result, Scalar(_I, self.p.slot(n)))
            return Scalar(('vector', ('enum', node.id)), result.slot)
        return self.expr(node)

    def consume(self, node, visit):
        require(len(node.generators) == 1)
        loop, = node.generators
        require(not loop.is_async and isinstance(loop.target, ast.Name))
        name = loop.target.id
        def body(value):
            p = self.p
            outer, checked = self.env, self.checked
            self.env = {**outer, name: value}
            self.checked = checked - {name}
            skips = [self.test(test) for test in loop.ifs]
            visit()
            for skip in skips:
                p.patch(skip)
            self.env, self.checked = outer, checked
        self.each(self.iterable(loop.iter), body)

    def collect(self, node):
        result = self.new_list()
        def push():
            item = self.expr(node.elt)
            if item.kind != _REF:
                result.kind = 'vector', item.kind
            self.append_word(result, item)
        self.consume(node, push)
        return result

    def mapping(self, node):
        keys, values = self.new_list(), self.new_list()
        def push():
            key = _scalar(self.expr(node.key), _I)
            value = self.expr(node.value)
            values.kind = 'vector', value.kind
            self.append_word(keys, key)
            self.append_word(values, value)
        self.consume(node, push)
        return self.pack([keys, values], ('mapping', _item(values)))

    def lookup(self, table, key, optional):
        # Iterate backwards to give duplicate keys their last value.
        # All values are evaluated even when a later key replaces them.
        p = self.p
        require(_is(table.kind, 'mapping'))
        kind = table.kind[1]
        require(not optional or kind == _REF)
        keys = self.fetch(self.offset(table, 1), ('vector', _I))
        values = self.fetch(self.offset(table, 2), ('vector', kind))
        index = self.fetch(keys.slot, _I).slot
        result = self.temp(kind)
        head = len(p.rows)
        empty = p.emit(st.ST_BR_IEQ, index, p.slot(0))
        p.tick()
        p.emit(st.ST_ISUB, index, p.slot(1), index)
        p.emit(st.ST_BR_INE, self.element(keys, index).slot, _scalar(key, _I).slot, target=head)
        p.emit(st.ST_MOV, self.element(values, index).slot, dst=result.slot)
        done = p.emit(st.ST_JMP)
        p.patch(empty)
        if optional:
            p.emit(st.ST_MOV, p.slot(0), dst=result.slot)
        else:
            p.emit(st.ST_DEOPT)
        p.patch(done)
        return result

    def subscript(self, node):
        p = self.p
        obj = self.expr(node.value)
        if _is(obj.kind, 'mapping'):
            return self.lookup(obj, self.expr(node.slice), False)
        if _is(obj.kind, 'row'):
            expr = node.slice
            negative = isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.USub)
            if negative:
                expr = expr.operand
            require(isinstance(expr, ast.Constant) and type(expr.value) is int)
            index = -expr.value if negative else expr.value
            fields = obj.kind[1]
            require(-len(fields) <= index < len(fields))
            return self.fetch(self.offset(obj, index % len(fields) + 1), fields[index])
        if isinstance(node.slice, ast.Slice):
            sl = node.slice
            require(sl.lower is None and sl.upper is None)
            step = p.slot(1) if sl.step is None else _scalar(self.expr(sl.step), _I).slot
            p.guard(st.ST_BR_IGT, step, p.slot(0))
            result = self.new_list()
            self.each(obj, lambda value: self.append_word(result, value), step)
            return Scalar(obj.kind, result.slot)
        index = self.copy(_scalar(self.expr(node.slice), _I)).slot
        self.normalize(index, self.fetch(obj.slot, _I).slot)
        return self.element(obj, index)

    def sort(self, seq):
        # Stable insertion sort over fixed-width private numeric tuples.
        # Only pointers move, and equality preserves the original order.
        p = self.p
        kind = _item(seq)
        require(_is(kind, 'row'))
        base = self.data(seq)[1]
        size = self.fetch(seq.slot, _I).slot
        i, j, addr = (self.temp(_I).slot for _ in range(3))
        p.emit(st.ST_MOV, p.slot(1), dst=i)
        head = len(p.rows)
        done = p.emit(st.ST_BR_IGE, i, size)
        p.tick()
        current = self.element(seq, i)
        p.emit(st.ST_MOV, i, dst=j)
        scan = len(p.rows)
        insert = [p.emit(st.ST_BR_IEQ, j, p.slot(0))]
        p.tick()
        p.emit(st.ST_IADD, base, j, addr)
        prev = self.temp(_I).slot
        p.emit(st.ST_ISUB, addr, p.slot(1), prev)
        prior = self.fetch(prev, kind)
        move = []
        for pos in range(1, len(kind[1]) + 1):
            a = self.fetch(self.offset(prior, pos), _I)
            b = self.fetch(self.offset(current, pos), _I)
            insert.append(p.emit(st.ST_BR_ILT, a.slot, b.slot))
            move.append(p.emit(st.ST_BR_IGT, a.slot, b.slot))
        insert.append(p.emit(st.ST_JMP))
        for branch in move:
            p.patch(branch)
        p.emit(st.ST_ARR_STORE, p.heap, addr, prior.slot)
        p.emit(st.ST_ISUB, j, p.slot(1), j)
        p.emit(st.ST_JMP, target=scan)
        for branch in insert:
            p.patch(branch)
        p.emit(st.ST_IADD, base, j, addr)
        p.emit(st.ST_ARR_STORE, p.heap, addr, current.slot)
        p.emit(st.ST_IADD, i, p.slot(1), i)
        p.emit(st.ST_JMP, target=head)
        p.patch(done)
        return Scalar(_REF, p.slot(0))

    def tuple_hash(self, node):
        from . import _stencil_compile as sc
        require(_single(node, 'tuple') and isinstance(node.args[0], ast.GeneratorExp))
        gen = node.args[0]
        p = self.p
        state, count = self.temp(_I), self.temp(_I)
        p.emit(st.ST_MOV, p.slot(hashes.SEED), dst=state.slot)
        p.emit(st.ST_MOV, p.slot(0), dst=count.slot)
        def push():
            if _single(gen.elt, 'tuple'):
                value = self.tuple_hash(gen.elt)
                op = sc.ST_NATIVE_TUPLE_NESTED
            else:
                value = _scalar(self.expr(gen.elt), _I, _B)
                op = sc.ST_NATIVE_TUPLE_INT
            p.emit(st.ST_CALL_HELPER, state.slot, value.slot, state.slot, bits=op)
            p.emit(st.ST_IADD, count.slot, p.slot(1), count.slot)
        self.consume(gen, push)
        p.emit(st.ST_CALL_HELPER, state.slot, count.slot, state.slot, bits=sc.ST_NATIVE_TUPLE_FINISH)
        return state

    def hash_output(self, node):
        from . import _stencil_compile as sc
        require(hashes.supported() and _single(node, 'tuple')
                and isinstance(node.args[0], ast.GeneratorExp))
        gen = node.args[0]
        require(len(gen.generators) == 1)
        loop, = gen.generators
        if not _single(loop.iter, 'range'):
            return self.tuple_hash(node)
        require(not loop.is_async and not loop.ifs and isinstance(loop.target, ast.Name)
                and not any(isinstance(n, ast.Name) and n.id == loop.target.id for n in walk(gen.elt)))
        p = self.p
        count = _scalar(self.expr(loop.iter.args[0]), _I)
        state = self.temp(_I)
        p.emit(st.ST_MOV, p.slot(hashes.SEED), dst=state.slot)
        p.guard(st.ST_BR_IGE, count.slot, p.slot(0))
        remaining = self.copy(count)
        empty = p.emit(st.ST_BR_IEQ, remaining.slot, p.slot(0))
        # The generator ignores its induction variable. Reuse the first
        # hash only if all writes target freshly allocated private storage.
        # Give guarded calls a separate body from any setup invocation.
        require('!boundary' not in p.globals)
        p.class_epoch += 1
        p.boundary = p.globals['!boundary'] = Scalar(_I, p.alloc())
        p.emit(st.ST_MOV, p.heap + 1, dst=p.boundary.slot)
        value = self.tuple_hash(gen.elt)
        p.boundary = None
        p.class_epoch += 1
        head = len(p.rows)
        p.tick()
        p.emit(st.ST_CALL_HELPER, state.slot, value.slot, state.slot, bits=sc.ST_NATIVE_TUPLE_NESTED)
        p.emit(st.ST_ISUB, remaining.slot, p.slot(1), remaining.slot)
        p.emit(st.ST_BR_IGT, remaining.slot, p.slot(0), target=head)
        p.patch(empty)
        p.emit(st.ST_CALL_HELPER, state.slot, count.slot, state.slot, bits=sc.ST_NATIVE_TUPLE_FINISH)
        return state

    def output(self, arg):
        if _single(arg, 'hash'):
            value = self.hash_output(arg.args[0])
            return _I, value.slot, 0
        return super().output(arg)

    def call(self, node):
        p = self.p
        if _single(node, 'len'):
            seq = self.expr(node.args[0])
            _item(seq)
            return self.fetch(seq.slot, _I)
        if _single(node, 'any'):
            gen = node.args[0]
            require(isinstance(gen, ast.GeneratorExp))
            result = self.temp(_B)
            p.emit(st.ST_MOV, p.slot(0), dst=result.slot)
            exits = []
            def visit():
                value = _scalar(self.expr(gen.elt), _B)
                p.emit(st.ST_MOV, value.slot, dst=result.slot)
                exits.append(p.emit(st.ST_BR_INE, result.slot, p.slot(0)))
            self.consume(gen, visit)
            for branch in exits:
                p.patch(branch)
            return result
        return super().call(node)

    def dispatch(self, obj, name, args):
        if name == 'get' and _is(obj.kind, 'mapping'):
            require(len(args) == 1)
            return self.lookup(obj, args[0], True)
        if name == 'sort' and _is(obj.kind, 'vector'):
            require(not args)
            return self.sort(obj)
        return super().dispatch(obj, name, args)

    def expr(self, node, expected=None):
        if isinstance(node, ast.ListComp):
            return self.collect(node)
        if isinstance(node, ast.DictComp):
            return self.mapping(node)
        if isinstance(node, ast.Tuple):
            require(1 <= len(node.elts) <= 16)
            fields = [_scalar(self.expr(x), _I, _B) for x in node.elts]
            return self.pack(fields, ('row', tuple(v.kind for v in fields)))
        if isinstance(node, ast.Subscript):
            return self.subscript(node)
        if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and node.value.id in self.p.enums):
            name = node.value.id
            members = self.p.enums[name]
            require(node.attr in members)
            return Scalar(('enum', name), self.p.slot(members[node.attr]))
        return super().expr(node, expected)

    def test(self, node):
        if isinstance(node, ast.Compare):
            require(len(node.ops) == 1)
            left = self.expr(node.left)
            right = self.expr(node.comparators[0])
            op = type(node.ops[0])
            if _is(left.kind, 'enum'):
                require(left.kind == right.kind and op in (ast.Eq, ast.NotEq, ast.Is, ast.IsNot))
                return self.p.emit(st.ST_BR_INE if op in (ast.Is, ast.Eq) else st.ST_BR_IEQ,
                                   left.slot, right.slot)
            require(left.kind in (_I, _B) and right.kind in (_I, _B) and op in graph.numeric._REL)
            return self.p.emit(st._I_CMP_NEG[graph.numeric._REL[op]], left.slot, right.slot)
        return super().test(node)

    def store(self, node, value):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            require(node.value.id not in self.p.enums
                    and type(self.read(node.value.id)) is not graph.records.frames.Class)
        return super().store(node, value)

    def statement(self, stmt):
        if isinstance(stmt, ast.AnnAssign):
            self.store(stmt.target, self.expr(stmt.value))
            return False
        if isinstance(stmt, ast.For) and not isinstance(stmt.iter, ast.Call):
            require(not stmt.orelse and isinstance(stmt.target, ast.Name))
            def visit(item):
                self.bind(stmt.target.id, item)
                self.nested(stmt.body)
            self.each(self.iterable(stmt.iter), visit)
            return False
        return super().statement(stmt)


def lower(tree):
    try:
        normalized, enums = normalize(tree)
        return Program(normalized, enums).build(normalized)
    except (Decline, RecursionError):
        return None
