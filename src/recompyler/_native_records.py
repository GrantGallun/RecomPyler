"""Closed integer records, nullable references and per-instance lists.

The only owner is a checked private stencil array. Record and list values
are indices into that array, never machine pointers. Record headers carry
class tags. A list header carries its length. Fields use common offsets
and a single proven kind across all stores, including through aliases.
"""
import ast

from . import _native_numeric as numeric
from . import _stencil_frames as frames
from . import _stencil_ops as st
from ._native_numeric import Scalar, _I, _B, _REL, _scalar
from ._native_tree import Decline, plain, record_field, record_output, require, walk


_REF = "record"
_MISSING = -(1 << 63)
_CAP = 1024
_SPECIAL = {"ord", "isinstance"}


def _name(name):
    require(name not in _SPECIAL)
    return numeric._name(name)


def _lookup(cls, name):
    while cls is not None:
        if name in cls.fields:
            return cls.fields[name]
        cls = cls.base


def _inherits(cls, base):
    while cls is not None:
        if cls is base:
            return True
        cls = cls.base
    return False


class RecordSyntax:
    """Read-only facts shared by attempts on one unchanged module."""
    def __init__(self, tree, *, bounded=True):
        self.fields = set()
        self.globals = set()
        self.calls = []
        self.assignments = []
        self.removals = False
        self.shadows_int = False
        for i, node in enumerate(walk(tree)):
            if bounded and i >= 8192:
                raise Decline
            if isinstance(node, ast.Attribute):
                if isinstance(node.ctx, ast.Store):
                    self.fields.add(node.attr)
                if node.attr in ('pop', 'remove'):
                    self.removals = True
            elif isinstance(node, ast.Global):
                self.globals.update(node.names)
            elif isinstance(node, ast.Call):
                self.calls.append(node.func)
            elif isinstance(node, ast.Assign):
                if len(node.targets) == 1 and isinstance(node.targets[0], ast.Attribute):
                    self.assignments.append((node.targets[0].attr, node.value))
            elif isinstance(node, ast.Name):
                if node.id == 'int' and isinstance(node.ctx, ast.Store):
                    self.shadows_int = True
            elif isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                self.shadows_int |= node.name == 'int'
            elif isinstance(node, ast.arg):
                self.shadows_int |= node.arg == 'int'


class Program(numeric.Program):
    syntax = None
    constructed = None
    special_methods = ('__init__',)
    custom_length = False
    missing = _MISSING
    class_state = False

    def __init__(self):
        super().__init__()
        self.tags = {}
        self.kinds = {}
        self.fixed = {}
        self.heap = self.buffer().base
        self.cursor = self.alloc()
        self.emit(st.ST_INIT_FILL, self.heap, self.slot(_CAP), self.slot(_MISSING))
        self.emit(st.ST_MOV, self.slot(1), dst=self.cursor)

    def guard(self, op, a, b):
        self.emit(op, a, b, target=len(self.rows) + 2)
        self.emit(st.ST_DEOPT)

    def definition(self, node):
        _name(node.name)
        if isinstance(node, ast.ClassDef):
            require(len(self.tags) < 48)
            for stmt in node.body:
                if isinstance(stmt, ast.FunctionDef):
                    require(stmt.name not in self.offsets and stmt.name not in _SPECIAL
                            and (not stmt.name.startswith('__') or stmt.name in self.special_methods))
                    if stmt.name == '__len__':
                        self.custom_length = True
                elif self.class_state and isinstance(stmt, ast.Assign):
                    require(record_field(stmt))
                    self.class_fields.add(_name(stmt.targets[0].id))
                else:
                    require(isinstance(stmt, ast.Pass))
        super().definition(node)
        if isinstance(node, ast.ClassDef):
            self.tags[self.globals[node.name]] = len(self.tags) + 1

    def layout(self, tree):
        syntax = self.syntax or RecordSyntax(tree, bounded=False)
        attrs = syntax.fields
        # A callee can replace a module binding. Never use a constant
        # slot or capture its initial value in a range.
        self.mutable_names = syntax.globals.copy() if self.allow_globals else set()
        require(len(attrs) <= 48 and (attrs or self.class_state))
        self.offsets = {_name(name): i for i, name in enumerate(sorted(attrs), 1)}

    def build(self, tree):
        self.layout(tree)
        body = tree.body[int(ast.get_docstring(tree, clean=False) is not None):]
        require(body and isinstance(body[-1], ast.Expr))
        out = body[-1].value
        require(record_output(out))
        main = self.module_scope()
        for stmt in body[:-1]:
            if isinstance(stmt, (ast.ClassDef, ast.FunctionDef)):
                self.definition(stmt)
            elif (self.class_state and isinstance(stmt, (ast.Assign, ast.AugAssign))
                  and isinstance(stmt.target if isinstance(stmt, ast.AugAssign) else stmt.targets[0],
                                 ast.Attribute)):
                main.class_assignment(stmt)
            elif isinstance(stmt, ast.Assign):
                require(len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name))
                name = _name(stmt.targets[0].id)
                require(name not in self.globals)
                expr = stmt.value
                if (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name)
                        and expr.func.id == 'range'):
                    # Captured range arguments must be immutable module literals.
                    require(not expr.keywords and 1 <= len(expr.args) <= 3)
                    args = [self.fixed.get(x.id) if isinstance(x, ast.Name) else x
                            for x in expr.args]
                    require(all(isinstance(x, ast.Constant) and type(x.value) is int
                                for x in args) and (len(args) != 3 or args[-1].value))
                    self.globals[name] = ast.Call(func=expr.func, args=args, keywords=[])
                elif isinstance(expr, ast.Constant) and name not in self.mutable_names:
                    self.fixed[name] = expr
                    self.globals[name] = main.expr(expr)
                else:
                    main.statements([stmt])
            else:
                main.module_statement(stmt)
        fields = []
        for arg in out.args:
            if fields:
                fields.append(' ')
            fields.append(main.output(arg))
        require(self.tags and (self.kinds or self.class_state and self.class_fields))
        self.emit(st.ST_RET_NONE, bits=tuple(fields))
        params, count, rows, _ = self.finish_rows()
        return params, count, rows, tuple(self.buffers)

    def module_scope(self):
        return Scope(self, self.globals)


class Scope(numeric.Scope):
    def __init__(self, program, env, fn=None):
        super().__init__(program, env, fn)
        self.checked = set()
        require(self.locals.isdisjoint(_SPECIAL))

    def module_statement(self, stmt):
        require(isinstance(stmt, (ast.Assert, ast.Expr)))
        self.statements([stmt])

    def output(self, arg):
        value = _scalar(self.expr(arg), _I, _B)
        return value.kind, value.slot, 0

    def reserve(self, size, header, kind):
        p = self.p
        result = self.temp(kind)
        p.emit(st.ST_MOV, p.cursor, dst=result.slot)
        p.emit(st.ST_IADD, p.cursor, p.slot(size), p.cursor)
        p.guard(st.ST_BR_ILE, p.cursor, p.slot(_CAP))
        p.emit(st.ST_ARR_STORE, p.heap, result.slot, header)
        return result

    def field(self, obj, name):
        p = self.p
        require(name in p.offsets)
        p.guard(st.ST_BR_INE, _scalar(obj, _REF).slot, p.slot(0))
        addr = self.temp(_I).slot
        p.emit(st.ST_IADD, obj.slot, p.slot(p.offsets[name]), addr)
        return addr

    def fetch(self, addr, kind):
        value = self.temp(kind)
        self.p.emit(st.ST_ARR_LOAD, self.p.heap, addr, value.slot)
        return value

    def address(self, node):
        p = self.p
        seq = self.expr(node.value)
        require(type(seq.kind) is tuple)
        index = self.copy(_scalar(self.expr(node.slice), _I))
        size = self.fetch(seq.slot, _I)
        positive = p.emit(st.ST_BR_IGE, index.slot, p.slot(0))
        p.emit(st.ST_IADD, index.slot, size.slot, index.slot)
        p.patch(positive)
        p.guard(st.ST_BR_IGE, index.slot, p.slot(0))
        p.guard(st.ST_BR_ILT, index.slot, size.slot)
        p.emit(st.ST_IADD, seq.slot, index.slot, index.slot)
        p.emit(st.ST_IADD, index.slot, p.slot(1), index.slot)
        return index.slot, seq.kind[0]

    def sequence(self, node):
        p = self.p
        if isinstance(node, ast.List):
            items = list(map(self.expr, node.elts))
        else:
            require(isinstance(node.op, ast.Mult) and len(node.left.elts) == 1)
            value = self.expr(node.left.elts[0])
            times = node.right
            if isinstance(times, ast.Name):
                require(times.id not in self.locals)
                times = p.fixed.get(times.id)
            require(isinstance(times, ast.Constant) and type(times.value) is int
                    and 1 <= times.value <= 64)
            items = [value] * times.value
        require(1 <= len(items) <= 64)
        kind = _scalar(items[0], _I, _B, _REF).kind
        result = self.reserve(len(items) + 1, p.slot(len(items)), (kind,))
        addr = self.copy(result).slot
        for item in items:
            p.emit(st.ST_IADD, addr, p.slot(1), addr)
            p.emit(st.ST_ARR_STORE, p.heap, addr, _scalar(item, kind).slot)
        return result

    def expr(self, node):
        p = self.p
        if isinstance(node, ast.Name):
            value = _scalar(self.read(node.id))
            require(value.kind is not None)
            if node.id in self.checked:
                p.guard(st.ST_BR_INE, value.slot, p.slot(p.missing))
            return value
        if isinstance(node, ast.Constant):
            if node.value is None:
                return Scalar(_REF, p.slot(0))
            require(type(node.value) in (int, bool))
        if isinstance(node, ast.Attribute):
            addr = self.field(self.expr(node.value), node.attr)
            require(node.attr in p.kinds)
            value = self.fetch(addr, p.kinds[node.attr])
            p.guard(st.ST_BR_INE, value.slot, p.slot(p.missing))
            return value
        if isinstance(node, ast.Subscript):
            return self.fetch(*self.address(node))
        if isinstance(node, ast.List) or (isinstance(node, ast.BinOp) and isinstance(node.left, ast.List)):
            return self.sequence(node)
        if isinstance(node, (ast.BoolOp, ast.Compare)) or (
                isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not)):
            return self.truth(node)
        return super().expr(node)

    def binary(self, op, left, right):
        require(not isinstance(op, ast.Div))
        return super().binary(op, _scalar(left, _I), _scalar(right, _I))

    def bind(self, name, value, obj=None):
        p = self.p
        _name(name)
        if name in self.env:
            dst = self.env[name]
            if dst.kind is None:
                dst.kind = value.kind
            require(dst.kind == value.kind)
        else:
            dst = self.env[name] = p.cell(value.kind, self.owned)
        p.emit(st.ST_MOV, value.slot, dst=dst.slot)

    def field_store(self, obj, name, value):
        p = self.p
        addr = self.field(obj, name)
        require(p.kinds.setdefault(name, value.kind) == value.kind)
        p.emit(st.ST_ARR_STORE, p.heap, addr, value.slot)

    def store(self, node, value):
        p = self.p
        if isinstance(node, ast.Attribute):
            self.field_store(self.expr(node.value), node.attr, value)
        elif isinstance(node, ast.Subscript):
            addr, kind = self.address(node)
            p.emit(st.ST_ARR_STORE, p.heap, addr, _scalar(value, kind).slot)
        else:
            require(isinstance(node, ast.Name))
            self.bind(node.id, value)

    def truth_operand(self, node):
        value = _scalar(self.expr(node), _I, _B, _REF)
        require(value.kind != _REF or not self.p.custom_length)
        return value

    def truth(self, node):
        p = self.p
        dst = self.temp(_B)
        if isinstance(node, ast.BoolOp):
            exits = []
            op = st.ST_BR_IEQ if isinstance(node.op, ast.And) else st.ST_BR_INE
            for i, item in enumerate(node.values):
                if i:
                    exits.append(p.emit(op, dst.slot, p.slot(0)))
                value = _scalar(self.expr(item), _B)
                p.emit(st.ST_MOV, value.slot, dst=dst.slot)
            for row in exits:
                p.patch(row)
        elif isinstance(node, ast.UnaryOp):
            arg = self.truth_operand(node.operand)
            p.emit(st.ST_MOV, p.slot(1), dst=dst.slot)
            done = p.emit(st.ST_BR_IEQ, arg.slot, p.slot(0))
            p.emit(st.ST_MOV, p.slot(0), dst=dst.slot)
            p.patch(done)
        else:
            no = self.test(node)
            p.emit(st.ST_MOV, p.slot(1), dst=dst.slot)
            end = p.emit(st.ST_JMP)
            p.patch(no)
            p.emit(st.ST_MOV, p.slot(0), dst=dst.slot)
            p.patch(end)
        return dst

    def test(self, node):
        p = self.p
        if isinstance(node, ast.Compare):
            require(len(node.ops) == 1)
            op = type(node.ops[0])
            a = self.expr(node.left)
            b = self.expr(node.comparators[0])
            if op in (ast.Is, ast.IsNot):
                require(a.kind == b.kind == _REF)
                return p.emit(st.ST_BR_INE if op == ast.Is else st.ST_BR_IEQ, a.slot, b.slot)
            require(op in _REL and a.kind in (_I, _B) and b.kind in (_I, _B))
            return p.emit(st._I_CMP_NEG[_REL[op]], a.slot, b.slot)
        return p.emit(st.ST_BR_IEQ, self.truth_operand(node).slot, p.slot(0))

    def invoke(self, fn, args):
        require(isinstance(fn, ast.FunctionDef) and plain(fn))
        return self.inline(fn, args)

    def inline(self, fn, args, activation=None):
        p = self.p
        require(fn not in p.active and len(p.active) < 16)
        params = [*fn.args.posonlyargs, *fn.args.args]
        require(len(params) == len(args))
        child = type(self)(p, {}, fn)
        if activation is not None:
            activation.child = child
        child.caller = self
        p.active.add(fn)
        require(child.facts.record_safe)
        stores = child.facts.stores
        for param, value in zip(params, args):
            if activation is not None or param.arg in stores:
                child.bind(param.arg, value)
                if param.arg not in stores and hasattr(value, 'exact_class'):
                    child.env[param.arg].exact_class = value.exact_class
            else:
                child.env[param.arg] = value
        # Each invocation starts with fresh locals, even when the call is in
        # a loop. Branches share storage but cannot read an unbound local.
        for name in sorted(stores - child.env.keys()):
            cell = child.env[name] = p.cell(None, child.owned)
            p.emit(st.ST_MOV, p.slot(p.missing), dst=cell.slot)
            child.checked.add(name)
        complete = child.statements(fn.body)
        if not complete:
            if child.result is not None:
                p.emit(st.ST_MOV, p.slot(0), dst=_scalar(child.result, _REF).slot)
        for row in child.exits:
            p.patch(row)
        p.active.remove(fn)
        p.free.extend(child.owned)
        return child.result or Scalar(_REF, p.slot(0))

    def returning(self, stmt):
        require(self.fn is not None)
        value = Scalar(_REF, self.p.slot(0)) if stmt.value is None else self.expr(stmt.value)
        if self.result is None:
            self.result = self.caller.temp(value.kind)
        self.p.emit(st.ST_MOV, value.slot, dst=_scalar(self.result, value.kind).slot)
        self.exits.append(self.p.emit(st.ST_JMP))

    def dispatch(self, obj, name, args):
        p = self.p
        require(not name.startswith('__'))
        tag = self.fetch(_scalar(obj, _REF).slot, _I)
        groups = {}
        for cls, ident in p.tags.items():
            if p.constructed is not None and cls not in p.constructed:
                continue
            if p.constructed is not None and getattr(obj, 'exact_class', cls) is not cls:
                continue
            fn = _lookup(cls, name)
            if fn is not None:
                require(isinstance(fn, ast.FunctionDef))
                if p.constructed is not None:
                    sig = fn.args
                    missing = len(sig.posonlyargs) + len(sig.args) - len(args) - 1
                    if not sig.vararg and not 0 <= missing <= len(sig.defaults):
                        # An incompatible receiver falls through to replay.
                        continue
                groups.setdefault((fn, cls if fn.decorator_list else None), []).append(ident)
        require(groups)
        if len(groups) == 1 and self.direct_dispatch:
            (fn, owner), ids = next(iter(groups.items()))
            matches = [p.emit(st.ST_BR_IEQ, tag.slot, p.slot(i)) for i in ids]
            p.emit(st.ST_DEOPT)
            for row in matches:
                p.patch(row)
            return self.invoke(fn, [owner or obj, *args])
        joins = []
        result = None
        for (fn, owner), ids in groups.items():
            matches = [p.emit(st.ST_BR_IEQ, tag.slot, p.slot(i)) for i in ids]
            skip = p.emit(st.ST_JMP)
            for row in matches:
                p.patch(row)
            value = _scalar(self.invoke(fn, [owner or obj, *args]))
            if result is None:
                result = self.temp(value.kind)
            p.emit(st.ST_MOV, value.slot, dst=_scalar(result, value.kind).slot)
            joins.append(p.emit(st.ST_JMP))
            p.patch(skip)
        # Index zero is permanently uninitialized. A null receiver or a
        # class without the method reaches this exit before any output.
        p.emit(st.ST_DEOPT)
        for row in joins:
            p.patch(row)
        return result

    direct_dispatch = False

    def call(self, node):
        p = self.p
        require(not node.keywords)
        fn = node.func
        if isinstance(fn, ast.Attribute):
            if isinstance(fn.value, ast.Name) and type(self.read(fn.value.id)) is frames.Class:
                cls = self.read(fn.value.id)
                method = _lookup(cls, fn.attr)
                require(isinstance(method, ast.FunctionDef)
                        and (fn.attr == '__init__' or method.decorator_list))
                args = list(map(self.expr, node.args))
                return self.invoke(method, [cls, *args] if method.decorator_list else args)
            obj = self.expr(fn.value)
            return self.dispatch(obj, fn.attr, list(map(self.expr, node.args)))
        require(isinstance(fn, ast.Name))
        if fn.id == 'ord':
            require(len(node.args) == 1 and isinstance(node.args[0], ast.Constant))
            value = node.args[0].value
            require(type(value) is str and len(value) == 1)
            return Scalar(_I, p.slot(ord(value)))
        if fn.id == 'isinstance':
            require(len(node.args) == 2 and isinstance(node.args[1], ast.Name))
            obj = _scalar(self.expr(node.args[0]), _REF)
            base = self.read(node.args[1].id)
            require(type(base) is frames.Class)
            tag = self.fetch(obj.slot, _I)
            result = self.temp(_B)
            p.emit(st.ST_MOV, p.slot(1), dst=result.slot)
            matches = [p.emit(st.ST_BR_IEQ, tag.slot, p.slot(i))
                       for cls, i in p.tags.items() if _inherits(cls, base)]
            p.emit(st.ST_MOV, p.slot(0), dst=result.slot)
            for row in matches:
                p.patch(row)
            return result
        if fn.id == 'len':
            require(len(node.args) == 1)
            seq = self.expr(node.args[0])
            require(type(seq.kind) is tuple)
            return self.fetch(seq.slot, _I)
        callee = self.read(fn.id)
        args = list(map(self.expr, node.args))
        if type(callee) is frames.Class:
            if p.constructed is not None:
                p.constructed.add(callee)
            obj = self.reserve(len(p.offsets) + 1, p.slot(p.tags[callee]), _REF)
            # This temporary names just this allocation. Mutable locals,
            # fields and shared body inputs deliberately drop the hint.
            if p.constructed is not None:
                obj.exact_class = callee
            init = _lookup(callee, '__init__')
            if init:
                value = self.invoke(init, [obj, *args])
                p.guard(st.ST_BR_IEQ, _scalar(value, _REF).slot, p.slot(0))
            else:
                require(not args)
            return obj
        return self.invoke(callee, args)

    def statement(self, stmt):
        p = self.p
        if isinstance(stmt, ast.Assert):
            fail = self.test(stmt.test)
            done = p.emit(st.ST_JMP)
            p.patch(fail)
            p.emit(st.ST_DEOPT)
            p.patch(done)
            return False
        if isinstance(stmt, ast.If) and isinstance(stmt.test, ast.Name):
            name = stmt.test.id
            fixed = p.fixed.get(name)
            if name not in self.locals and fixed and type(fixed.value) is bool:
                return self.statements(stmt.body if fixed.value else stmt.orelse)
        if isinstance(stmt, ast.For) and isinstance(stmt.iter, ast.Name):
            it = self.read(stmt.iter.id)
            require(isinstance(it, ast.Call))
            stmt = ast.For(target=stmt.target, iter=it, body=stmt.body, orelse=stmt.orelse)
        if isinstance(stmt, ast.AugAssign) and isinstance(stmt.target, ast.Subscript):
            addr, kind = self.address(stmt.target)
            value = self.binary(stmt.op, self.fetch(addr, kind), self.expr(stmt.value))
            p.emit(st.ST_ARR_STORE, p.heap, addr, value.slot)
            return False
        return super().statement(stmt)


def lower(tree, *, graph=None, allow_records=True):
    """Share the inventory, never the speculative layouts or emitted rows."""
    try:
        syntax = RecordSyntax(tree)
        if graph is not None and not syntax.shadows_int:
            if result := graph(tree, syntax):
                return result
        if allow_records:
            program = Program()
            program.syntax = syntax
            return program.build(tree)
    except (Decline, RecursionError):
        return None
