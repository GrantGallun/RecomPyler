"""Closed numeric sequence programs with private, stack-scoped recursion.

Lower control flow and calls to ordinary stencil rows. Mutable objects have
one element layout across every alias. No Python objects enter a native frame.
"""
import ast

from . import _stencil_ops as st
from . import _stencil_frames as frames
from ._native_nested import _access, color_rows
from ._native_numeric import FunctionFacts, Scalar, _I, _OP, _REL, _scalar
from ._native_tree import Decline, require, walk

_FRAME = 400
(NEW, LENGTH, PUSH, GET, SET, PREFIX, REMOVE, FILL, EQUAL, LOOKUP, CONTAINS,
 UNIQUE, MASK, COUNT, MINIMUM, SCATTER, CHUNK, JOIN, REVERSE, BISECT, INSERT,
 STRINGS_EQUAL, RANGE, TICK, EXACT) = range(420, 445)
_BUILTINS = {'len', 'range', 'list', 'dict', 'set', 'frozenset', 'map', 'min',
             'enumerate', 'print', 'str'}
_RIGHT = object()
_MASK = object()
_TEXT = object()


class Number:
    """Exact integral value. Track the Python type through loops and aliases."""
    def __init__(self, *sources, real=False):
        self.sources = list(sources)
        self.real = real


class Column:
    def __init__(self, mapping=False):
        self.mapping = mapping
        self.item = None
        self.alias = None

    def root(self):
        node = self
        while node.alias is not None:
            node = node.alias
        return node

    def accept(self, kind):
        base = self.root()
        base.item = merge(base.item, kind)

    def element(self):
        item = self.root().item
        require(item is not None)
        return item


def merge(old, new):
    if old is None:
        return Number(new) if type(new) is Number else new
    if old is new:
        return old
    if type(old) is Number:
        require(type(new) is Number)
        old.sources.append(new)
        return old
    require(type(old) is type(new) is Column and old.mapping == new.mapping)
    left, right = old.root(), new.root()
    if left is not right:
        right.alias = left
        if right.item is not None:
            left.accept(right.item)
            # Earlier reads through either alias see all future stores.
            if type(right.item) is Number:
                right.item.sources.append(left.item)
    return left


def column(value, mapping=False):
    kind = _scalar(value).kind
    require(type(kind) is Column and kind.mapping == mapping)
    return kind


def numeric(value):
    require(type(_scalar(value).kind) is Number)
    return value


def named(node, name):
    return isinstance(node, ast.Name) and node.id == name


def literal(node, value):
    return isinstance(node, ast.Constant) and type(node.value) is type(value) and node.value == value


class Program(frames.Compiler):
    def __init__(self):
        super().__init__()
        self.globals = {}
        self.bodies, self.edges, self.buffers, self.tags = {}, {}, [], {}
        self.pinned, self.frame_entries = set(), []
        self.integers = []
        self.fuel = self.slot(0)
        self.active = []
        self.recursion = None

    def alloc(self):
        require(self.words < st.STENCIL_MAX_INSTS)
        self.words += 1
        return frames.Slot(self.words - 1)

    def integer(self, value):
        self.integers.append(numeric(value).kind)
        return value

    def check_types(self):
        seen = set()
        while self.integers:
            kind = self.integers.pop()
            if kind not in seen:
                require(not kind.real)
                seen.add(kind)
                self.integers.extend(kind.sources)

    def const(self, value):
        require(type(value) is int and abs(value) < 2**53)
        return Scalar(Number(), self.slot(value))

    def helper(self, op, kind=None, a=None, b=None, third=None):
        dst = _scalar(third).slot if third is not None else self.alloc() if kind is not None else 0
        self.emit(st.ST_CALL_HELPER, _scalar(a).slot if a is not None else 0,
                  _scalar(b).slot if b is not None else 0, dst, op)
        if kind is not None:
            return Scalar(kind, dst)

    @staticmethod
    def access(row, pc):
        op, a, b, d, code, _ = row
        if op == st.ST_RET_I64:
            return 1 << (a // 8), 0, ()
        if op != st.ST_CALL_HELPER:
            return _access(row, pc)
        inputs = (1 << (a // 8)) | (1 << (b // 8))
        dest = 1 << (d // 8)
        if code in (SET, SCATTER, INSERT):
            inputs |= dest
        if code in (SET, SCATTER, INSERT, PUSH, REMOVE, TICK):
            dest = 0
        # Contiguous argument and parameter blocks are pinned.
        return inputs, dest, (pc + 1,)

    def build(self, tree):
        for node in walk(tree):
            if isinstance(node, (ast.Name, ast.arg, ast.FunctionDef)):
                name = (node.id if isinstance(node, ast.Name) else
                        node.arg if isinstance(node, ast.arg) else node.name)
                if not isinstance(node, ast.Name) or not isinstance(node.ctx, ast.Load):
                    require(name not in _BUILTINS and not name.startswith('__'))
        top = Scope(self)
        body = tree.body[int(ast.get_docstring(tree, clean=False) is not None):]
        require(len(body) >= 2)
        if isinstance(body[0], ast.ImportFrom):
            imp = body[0]
            require(not imp.level and imp.module == 'bisect' and len(imp.names) == 1
                    and imp.names[0].name in ('bisect', 'bisect_right') and not imp.names[0].asname)
            self.globals[imp.names[0].name] = _RIGHT
            body = body[1:]
        for stmt in body[:-1]:
            if isinstance(stmt, ast.FunctionDef):
                args = stmt.args
                require(stmt.name not in self.globals and not (stmt.decorator_list or stmt.type_params
                        or stmt.returns or args.kwonlyargs or args.vararg or args.kwarg)
                        and all(not a.annotation for a in (*args.posonlyargs, *args.args)))
                self.globals[stmt.name] = Function(stmt, [top.expr(d) for d in args.defaults])
            else:
                require(isinstance(stmt, (ast.Assign, ast.Assert, ast.Expr)))
                top.statement(stmt)
        require(isinstance(body[-1], ast.Expr))
        call = body[-1].value
        require(isinstance(call, ast.Call) and named(call.func, 'print') and len(call.args) == 1 and not call.keywords)
        out = _scalar(top.expr(call.args[0]))
        if type(out.kind) is Number:
            self.integer(out)
            tag = _I
        else:
            item = column(out).root().item
            if item is _TEXT:
                tag = 'digit_strings'
            else:
                require(item is None or type(item) is Number)
                if item is not None:
                    self.integers.append(item)
                tag = 'vector_integers'
        self.emit(st.ST_RET_NONE, bits=((tag, out.slot, 0),))
        self.check_types()
        color_rows(self)
        return self.finish_rows()


class Function:
    def __init__(self, node, defaults):
        self.node, self.defaults = node, defaults
        self.names = [a.arg for a in (*node.args.posonlyargs, *node.args.args)]
        self.facts = None

    def invoke(self, p, values, void):
        if self.facts is None:
            self.facts = FunctionFacts(self.node)
            require(self.facts.record_safe and not self.facts.global_names)
        missing = len(self.names) - len(values)
        require(0 <= missing <= len(self.defaults))
        if missing:
            values += self.defaults[-missing:]
        require(all(type(v) in (Scalar, Function) or v is _RIGHT for v in values))
        if self.facts.recursive:
            require(void)
            return self.recursive(p, values)
        require(self not in p.active and len(p.active) < 16)
        p.active.append(self)
        scope = Scope(p, self)
        for name, value in zip(self.names, values):
            scope.bind(name, value)
        body = self.node.body[int(ast.get_docstring(self.node, clean=False) is not None):]
        for stmt in (body if void else body[:-1]):
            scope.statement(stmt)
        require(scope.pending is None)
        result = None
        if not void:
            require(body and isinstance(body[-1], ast.Return))
            result = scope.expr(body[-1].value)
        p.active.pop()
        return result

    def recursive(self, p, values):
        # Only scalar slots travel across a frame boundary. Captured callables
        # remain compile-time identities and must be the same at every site.
        args = [v for v in values if type(v) is Scalar]
        require(1 <= len(args) <= 12)
        first = p.recursion is None
        if first:
            incoming = [p.alloc() for _ in args]
            outgoing = [p.alloc() for _ in args]
            p.pinned.update(incoming + outgoing)
            entry = len(p.rows) + len(args) + 2
            params = iter(incoming)
            bindings = [Scalar(merge(None, v.kind), next(params)) if type(v) is Scalar else v
                        for v in values]
            p.recursion = self, incoming, outgoing, entry, bindings
        fn, incoming, outgoing, entry, bindings = p.recursion
        require(fn is self and len(outgoing) == len(args))
        for param, arg in zip(bindings, values):
            if type(param) is Scalar:
                merge(param.kind, _scalar(arg).kind)
            else:
                require(param is arg)
        for dst, arg in zip(outgoing, args):
            p.emit(st.ST_MOV, arg.slot, dst=dst)
        p.emit(st.ST_CALL_HELPER, outgoing[0], incoming[0], p.alloc(), _FRAME + len(args) - 1, entry)
        if first:
            skip = p.emit(st.ST_JMP)
            p.frame_entries.append(entry)
            p.helper(TICK)
            scope = Scope(p, self)
            scope.env.update(zip(self.names, bindings))
            scope.exits = []
            for stmt in self.node.body[int(ast.get_docstring(self.node, clean=False) is not None):]:
                scope.statement(stmt)
            require(scope.pending is None)
            for branch in scope.exits:
                p.patch(branch)
            p.emit(st.ST_RET_I64, p.slot(0))
            p.patch(skip)
            p.recursion = None


class Scope:
    def __init__(self, program, fn=None):
        self.p, self.fn = program, fn
        self.env = {} if fn else program.globals
        self.exits = None
        self.pending = None

    def load(self, name):
        if name in self.env:
            return self.env[name]
        require(self.fn and name not in self.fn.facts.locals and name in self.p.globals)
        return self.p.globals[name]

    def bind(self, name, value):
        old = self.env.get(name)
        require(old is None or self.fn)
        if type(value) is Scalar:
            if old is None:
                self.env[name] = Scalar(merge(None, value.kind), self.p.copy(value.slot))
            else:
                merge(_scalar(old).kind, value.kind)
                self.p.emit(st.ST_MOV, value.slot, dst=old.slot)
        else:
            require(old is None and (type(value) is Function or value is _RIGHT))
            self.env[name] = value

    def assign(self, target, value):
        if isinstance(target, ast.Tuple):
            require(type(value) is tuple and len(value) == len(target.elts))
            saved = [Scalar(_scalar(v).kind, self.p.copy(v.slot)) for v in value]
            for name, v in zip(target.elts, saved):
                require(isinstance(name, ast.Name))
                self.bind(name.id, v)
        elif isinstance(target, ast.Name):
            self.bind(target.id, value)
        elif isinstance(target, ast.Subscript):
            seq = self.expr(target.value)
            index = self.p.integer(self.expr(target.slice))
            self.store(seq, value, SET, index)
        else:
            raise Decline

    def store(self, seq, value, op=PUSH, index=None):
        kind = _scalar(value).kind
        # No child-created list can become reachable from an ancestor.
        require(self.p.recursion is None or type(kind) is not Column)
        column(seq).accept(kind)
        if op == PUSH:
            self.p.helper(PUSH, None, seq, value)
        else:
            self.p.helper(op, None, seq, index, value)

    def statement(self, stmt):
        p = self.p
        if self.pending:
            name, gen = self.pending
            require(isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.ListComp)
                    and named(stmt.value.generators[0].iter, name))
            self.pending = None
            self.assign(stmt.targets[0], self.comprehension(stmt.value, gen))
            require(len(stmt.targets) == 1)
            return
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
            target = stmt.targets[0]
            if isinstance(stmt.value, ast.GeneratorExp):
                require(self.fn and isinstance(target, ast.Name) and target.id not in self.env
                        and sum(isinstance(n, ast.Name) and n.id == target.id
                                for n in walk(self.fn.node)) == 2)
                self.pending = target.id, stmt.value
            else:
                self.assign(target, self.expr(stmt.value))
        elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
            self.call(stmt.value, True)
        elif isinstance(stmt, ast.For) and self.fn and not stmt.orelse:
            def body(item):
                original = self.env.copy()
                self.assign(stmt.target, item)
                self.block(stmt.body)
                self.env = original
            self.each(stmt.iter, body, stmt)
        elif isinstance(stmt, ast.If) and self.fn:
            skip = self.condition(stmt.test)
            self.block(stmt.body)
            if stmt.orelse:
                done = p.emit(st.ST_JMP)
                p.patch(skip)
                self.block(stmt.orelse)
                p.patch(done)
            else:
                p.patch(skip)
        elif isinstance(stmt, ast.Return) and self.exits is not None and stmt.value is None:
            self.exits.append(p.emit(st.ST_JMP))
        elif isinstance(stmt, ast.Assert) and stmt.msg is None:
            branch = self.condition(stmt.test)
            branch[0] = {v: st._I_CMP[k] for k, v in st._I_CMP_NEG.items()}[branch[0]]
            p.emit(st.ST_DEOPT)
            p.patch(branch)
        else:
            raise Decline

    def block(self, statements):
        original = self.env.copy()
        for stmt in statements:
            self.statement(stmt)
        require(self.pending is None)
        self.env = original

    def condition(self, node):
        require(isinstance(node, ast.Compare) and len(node.ops) == 1)
        p = self.p
        left, right = _scalar(self.expr(node.left)), _scalar(self.expr(node.comparators[0]))
        op = type(node.ops[0])
        if op is ast.In:
            column(right, True)
            left = p.helper(CONTAINS, Number(), right, numeric(left))
            right, op = p.const(1), ast.Eq
        elif left.kind is right.kind is _MASK:
            require(op in (ast.Eq, ast.NotEq, ast.LtE))
            if op is ast.LtE:
                right = Scalar(_MASK, p.binary(1, left.slot, right.slot))
                op = ast.Eq
        elif type(left.kind) is Column:
            require(op in (ast.Eq, ast.NotEq))
            kinds = (column(left).element(), column(right).element())
            strings = all(k is _TEXT for k in kinds)
            require(strings or all(type(k) is Number for k in kinds))
            left = p.helper(STRINGS_EQUAL if strings else EQUAL, Number(), left, right)
            right = p.const(1)
        else:
            numeric(left)
            numeric(right)
        require(op in _REL)
        return p.emit(st._I_CMP_NEG[_REL[op]], left.slot, right.slot)

    def each(self, node, body, stmt=None):
        p = self.p
        if isinstance(node, ast.GeneratorExp):
            # The generator's target is private even while it is suspended.
            inner = Scope(p, self.fn)
            inner.env = self.env.copy()
            return inner.expand(node, body)
        numbered = isinstance(node, ast.Call) and named(node.func, 'enumerate')
        if numbered:
            require(len(node.args) == 1 and not node.keywords)
            node = node.args[0]
        seq = _scalar(self.iterable(node))
        if seq.kind is _MASK:
            # One assignment to distinct cells, no order-visible effect.
            require(stmt and not numbered and isinstance(stmt.target, ast.Name)
                    and stmt.target.id not in self.env and len(stmt.body) == 1)
            write = stmt.body[0]
            require(isinstance(write, ast.Assign) and len(write.targets) == 1
                    and isinstance(write.value, ast.Name))
            sub = write.targets[0]
            require(isinstance(sub, ast.Subscript) and isinstance(sub.value, ast.Name)
                    and named(sub.slice, stmt.target.id))
            seq_out, val = self.expr(sub.value), numeric(self.expr(write.value))
            column(seq_out).accept(val.kind)
            p.helper(SCATTER, None, seq_out, seq, val)
            return
        kind = column(seq).element()
        # A list iterator retains the original object across rebinding, but
        # observes modifications to its length on the next iteration.
        seq = Scalar(seq.kind, p.copy(seq.slot))
        i = Scalar(Number(), p.copy(0))
        head = len(p.rows)
        p.helper(TICK)
        length = p.helper(LENGTH, Number(), seq)
        done = p.emit(st.ST_BR_IGE, i.slot, length.slot)
        item = p.helper(GET, kind, seq, i)
        body((i, item) if numbered else item)
        p.emit(st.ST_IADD, i.slot, p.slot(1), i.slot)
        p.emit(st.ST_JMP, target=head)
        p.patch(done)

    def expand(self, node, yield_item, first=None):
        def visit(k):
            if k == len(node.generators):
                yield_item(self.expr(node.elt))
                return
            gen = node.generators[k]
            require(not gen.is_async and isinstance(gen.target, ast.Name))
            def body(item):
                original = self.env
                self.env = original.copy()
                self.env[gen.target.id] = _scalar(item)
                skips = [self.condition(test) for test in gen.ifs]
                visit(k + 1)
                for skip in skips:
                    self.p.patch(skip)
                self.env = original
            self.each(first if k == 0 and first is not None else gen.iter, body)
        visit(0)

    def comprehension(self, node, first=None):
        out = self.p.helper(NEW, Column())
        self.expand(node, lambda value: self.store(out, value), first)
        return out

    def iterable(self, node):
        if isinstance(node, ast.Call) and named(node.func, 'range'):
            require(len(node.args) == 1 and not node.keywords)
            kind = Column()
            kind.accept(Number())
            return self.p.helper(RANGE, kind, self.p.integer(self.expr(node.args[0])))
        return self.expr(node)

    def mapping(self, node):
        p = self.p
        out = p.helper(NEW, Column(True))
        def put(pair):
            require(type(pair) is tuple and len(pair) == 2)
            key, value = map(numeric, pair)
            out.kind.accept(value.kind)
            p.helper(PUSH, None, out, key)
            p.helper(PUSH, None, out, value)
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                put((self.expr(key), self.expr(value)))
        else:
            require(isinstance(node, ast.GeneratorExp))
            self.expand(node, put)
        return out

    def expr(self, node):
        p = self.p
        if isinstance(node, ast.Name):
            return self.load(node.id)
        if isinstance(node, ast.Constant):
            if type(node.value) is str:
                s = node.value
                require(s and s.isascii() and s.isdigit())
                text = p.const(0)
                for i in range(0, len(s), 8):
                    packed = int.from_bytes(s[i:i+8].encode('ascii'), 'little')
                    chunk = Scalar(Number(), p.alloc())
                    p.emit(st.ST_CONST_I64, dst=chunk.slot, bits=packed)
                    text = p.helper(CHUNK, _TEXT, text, chunk)
                return text
            return p.const(node.value)
        if isinstance(node, ast.Tuple):
            return tuple(self.expr(v) for v in node.elts)
        if isinstance(node, ast.List):
            out = p.helper(NEW, Column())
            for v in node.elts:
                self.store(out, self.expr(v))
            return out
        if isinstance(node, ast.Dict):
            return self.mapping(node)
        if isinstance(node, ast.ListComp):
            return self.comprehension(node)
        if isinstance(node, ast.Call):
            return self.call(node, False)
        if isinstance(node, ast.Subscript):
            seq = _scalar(self.expr(node.value))
            index = node.slice
            if isinstance(index, ast.Slice):
                if seq.kind is _TEXT:
                    require(index.lower is index.upper is None and isinstance(index.step, ast.UnaryOp)
                            and isinstance(index.step.op, ast.USub) and literal(index.step.operand, 1))
                    return p.helper(REVERSE, _TEXT, seq)
                require(index.step is None and (index.lower is None or literal(index.lower, 0)))
                bound = p.integer(self.expr(index.upper)) if index.upper else p.const(1 << 30)
                return p.helper(PREFIX, column(seq), seq, bound)
            key = self.expr(index)
            if type(seq.kind) is Column and seq.kind.mapping:
                return p.helper(LOOKUP, seq.kind.element(), seq, numeric(key))
            return p.helper(GET, column(seq).element(), seq, p.integer(key))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            v = numeric(self.expr(node.operand))
            return Scalar(Number(v.kind), p.binary(10, 0, v.slot))
        if isinstance(node, ast.BinOp):
            op = type(node.op)
            if op is ast.Mult and isinstance(node.left, ast.List) and len(node.left.elts) == 1:
                value = numeric(self.expr(node.left.elts[0]))
                count = p.integer(self.expr(node.right))
                kind = Column()
                kind.accept(value.kind)
                return p.helper(FILL, kind, value, count)
            a, b = _scalar(self.expr(node.left)), _scalar(self.expr(node.right))
            if a.kind is b.kind is _MASK:
                require(op in (ast.Sub, ast.BitAnd))
                common = p.binary(1, a.slot, b.slot)
                return Scalar(_MASK, common if op is ast.BitAnd else p.binary(12, a.slot, common))
            require(op in (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod))
            kind = Number(numeric(a).kind, numeric(b).kind, real=op is ast.Div)
            if op in (ast.Div, ast.FloorDiv, ast.Mod):
                p.integer(a)
                p.integer(b)
            if op is ast.Div:
                remainder = p.binary(6, a.slot, b.slot)
                skip = p.emit(st.ST_BR_IEQ, remainder, p.slot(0))
                p.emit(st.ST_DEOPT)
                p.patch(skip)
                op = ast.FloorDiv
            return p.helper(EXACT, kind, Scalar(kind, p.binary(_OP[op], a.slot, b.slot)))
        raise Decline

    def call(self, node, void):
        require(not node.keywords)
        p, func, args = self.p, node.func, node.args
        if isinstance(func, ast.Attribute):
            if not void:
                require(func.attr == 'join' and literal(func.value, '') and len(args) == 1)
                mapped = args[0]
                require(isinstance(mapped, ast.Call) and named(mapped.func, 'map') and not mapped.keywords
                        and len(mapped.args) == 2 and named(mapped.args[0], 'str'))
                seq = self.expr(mapped.args[1])
                p.integer(Scalar(column(seq).element(), 0))
                return p.helper(JOIN, _TEXT, seq)
            seq = self.expr(func.value)
            if func.attr == 'insert' and len(args) == 2:
                index = p.integer(self.expr(args[0]))
                return self.store(seq, self.expr(args[1]), INSERT, index)
            require(len(args) == 1)
            value = self.expr(args[0])
            if func.attr == 'remove':
                require(type(column(seq).element()) is Number)
                return p.helper(REMOVE, None, seq, numeric(value))
            require(func.attr == 'append')
            return self.store(seq, value)
        require(isinstance(func, ast.Name))
        if func.id in _BUILTINS:
            require(not void and len(args) == 1)
            arg = args[0]
            if func.id == 'dict':
                return self.mapping(arg)
            if func.id == 'list' and isinstance(arg, ast.Call) and named(arg.func, 'set'):
                require(not arg.keywords and len(arg.args) == 1)
                seq = self.iterable(arg.args[0])
                require(type(column(seq).element()) is Number)
                return p.helper(UNIQUE, seq.kind, seq)
            seq = _scalar(self.iterable(arg))
            if func.id == 'list':
                return p.helper(PREFIX, column(seq), seq, p.const(1 << 30))
            if func.id == 'frozenset':
                p.integer(Scalar(column(seq).element(), 0))
                return p.helper(MASK, _MASK, seq)
            if func.id == 'len':
                if seq.kind is _MASK:
                    return p.helper(COUNT, Number(), seq)
                column(seq)
                return p.helper(LENGTH, Number(), seq)
            require(func.id == 'min' and seq.kind is _MASK)
            return p.helper(MINIMUM, Number(), seq)
        target = self.load(func.id)
        values = [self.expr(v) for v in args]
        if target is _RIGHT:
            require(not void and len(values) == 2 and _scalar(values[1]).kind is _TEXT)
            column(values[0]).accept(_TEXT)
            return p.helper(BISECT, Number(), *values)
        require(type(target) is Function)
        return target.invoke(p, values, void)


def lower(tree):
    try:
        return Program().build(tree)
    except (Decline, RecursionError):
        return None
