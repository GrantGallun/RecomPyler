"""Compile closed numeric modules to the shared standalone stencil ABI.

Declarations are checked in execution order. Only reachable function bodies
are expanded. Instances and buffers are private, aliased by descriptor, and
never cross the output boundary. No source function runs during planning.
"""
import ast
import math
import sys

from . import _stencil_frames as frames
from . import _stencil_ops as st
from ._native_tree import Decline, class_method, plain, plain_declaration, require, walk


_I, _F, _B = st.T_I64, st.T_F64, st.T_BOOL
_OP = {ast.Add: 0, ast.Sub: 10, ast.Mult: 5, ast.Div: 11, ast.FloorDiv: 2,
       ast.Mod: 6, ast.BitAnd: 1, ast.BitOr: 7, ast.BitXor: 12,
       ast.LShift: 3, ast.RShift: 9}
_REL = {ast.Eq: "==", ast.NotEq: "!=", ast.Lt: "<", ast.LtE: "<=",
        ast.Gt: ">", ast.GtE: ">="}
_BUILTINS = {"abs", "min", "max", "float", "range", "len", "object", "print",
             "tuple", "list", "array", "math"}
_TABLE = object()
_VOID = object()


class Scalar:
    def __init__(self, kind, slot):
        self.kind, self.slot = kind, slot


class Buffer:
    def __init__(self, base):
        self.base = base


def _scalar(value, *kinds):
    require(type(value) is Scalar and (not kinds or value.kind in kinds))
    return value


def _name(name):
    require(name not in _BUILTINS and not name.startswith("__"))
    return name


def _function(node, *, allow_class_method=False):
    require(plain_declaration(node) or allow_class_method and class_method(node))
    # Inert declarations can have literal defaults. Calls require a fixed
    # positional signature and are checked separately.
    for item in [*node.args.defaults, *node.args.kw_defaults]:
        require(item is None or isinstance(item, ast.Constant))
    return node


def _table(value, namespace):
    if isinstance(value, ast.Name):
        require(value.id in namespace)
    elif isinstance(value, ast.BinOp) and isinstance(value.op, ast.Mult):
        require(all(isinstance(item, ast.Constant) and type(item.value) is int
                    for item in (value.left, value.right)))
    elif isinstance(value, ast.Tuple):
        for child in value.elts:
            _table(child, namespace)
    else:
        require(isinstance(value, ast.Constant))


class FunctionFacts:
    """Syntax shared by every expansion of a declaration in one source tree."""

    def __init__(self, fn):
        self.global_names = set()
        self.locals = set()
        self.stores = set()
        self.pairs = set()
        self.recursive = False
        self.record_safe = True
        for node in walk(fn):
            # A skipped branch can still bind a function local.
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                self.locals.add(_name(node.id))
                self.stores.add(node.id)
            elif isinstance(node, ast.arg):
                self.locals.add(_name(node.arg))
            elif isinstance(node, ast.Global):
                require(node in fn.body)
                self.global_names.update(map(_name, node.names))
            elif isinstance(node, (ast.Nonlocal, ast.Yield, ast.YieldFrom,
                                   ast.Await, ast.NamedExpr, ast.Delete)):
                raise Decline
            elif isinstance(node, ast.Assign):
                self.pairs.update(x.id for target in node.targets if isinstance(target, ast.Tuple)
                                  for x in target.elts if isinstance(x, ast.Name))
            elif isinstance(node, ast.Call):
                target = node.func
                if (isinstance(target, ast.Attribute) and target.attr == fn.name or
                        isinstance(target, ast.Name) and target.id == fn.name):
                    self.recursive = True
            elif node is not fn and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                    ast.ClassDef, ast.ExceptHandler, ast.Import, ast.ImportFrom, ast.Match, ast.TypeAlias)):
                self.record_safe = False
        self.locals.difference_update(self.global_names)
        self.stores.difference_update(self.global_names)


class Program(frames.Compiler):
    allow_globals = False
    special_methods = ('__init__', '__getitem__', '__setitem__')

    def __init__(self):
        super().__init__()
        self.globals = {}
        self.free = []
        self.buffers = []
        self.active = set()
        self.facts = {}
        self.control = 0
        self.fuel = self.alloc()
        self.emit(st.ST_CONST_I64, dst=self.fuel, bits=100_000_000)

    def analyze(self, fn):
        if fn not in self.facts:
            facts = FunctionFacts(fn)
            require(self.allow_globals or not facts.global_names)
            self.facts[fn] = facts
        return self.facts[fn]

    def cell(self, kind, owner):
        slot = self.free.pop() if self.free else self.alloc()
        if owner is not None:
            owner.append(slot)
        return Scalar(kind, slot)

    def tick(self):
        self.emit(st.ST_ISUB, self.fuel, self.slot(1), self.fuel)
        self.emit(st.ST_BR_IGT, self.fuel, self.slot(0), target=len(self.rows) + 2)
        self.emit(st.ST_DEOPT)

    def buffer(self):
        require(not self.control and len(self.buffers) < st.STENCIL_MAX_LOCAL_ARRS)
        base = self.alloc()
        self.alloc()
        self.buffers.append(int(base))
        return Buffer(base)

    def method(self, cls, node):
        return _function(node)

    def class_scope(self, cls):
        return Scope(self, cls.fields)

    def definition(self, node):
        name = _name(node.name)
        require(name not in self.globals)
        if isinstance(node, ast.FunctionDef):
            self.globals[name] = _function(node)
            return
        require(plain_declaration(node))
        base = None
        if node.bases:
            parent = node.bases[0]
            require(isinstance(parent, ast.Name))
            if parent.id != "object":
                base = self.globals.get(parent.id)
                require(type(base) is frames.Class)
        cls = frames.Class(base)
        body = self.class_scope(cls)
        for stmt in node.body:
            if isinstance(stmt, ast.FunctionDef):
                require(stmt.name not in _BUILTINS and stmt.name not in cls.fields
                        and (not stmt.name.startswith("__")
                        or stmt.name in self.special_methods))
                cls.fields[stmt.name] = self.method(cls, stmt)
            elif isinstance(stmt, ast.Assign):
                require(len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name)
                        and stmt.targets[0].id not in cls.fields)
                body.statements([stmt])
                _scalar(cls.fields[stmt.targets[0].id])
            else:
                require(isinstance(stmt, ast.Pass))
        self.globals[name] = cls

    def build(self, tree):
        body = tree.body[int(ast.get_docstring(tree, clean=False) is not None):]
        require(body and isinstance(body[-1], ast.Expr))
        out = body[-1].value
        require(isinstance(out, ast.Call) and isinstance(out.func, ast.Name)
                and out.func.id == 'print' and len(out.args) == 1 and not out.keywords)
        main = Scope(self, self.globals)
        for stmt in body[:-1]:
            if isinstance(stmt, (ast.ClassDef, ast.FunctionDef)):
                self.definition(stmt)
            elif isinstance(stmt, (ast.ImportFrom, ast.Import)):
                match stmt:
                    case ast.ImportFrom(module='array', level=0, names=[ast.alias(name='array', asname=None)]):
                        key, value = 'array', st.ARRAY_CTOR
                    case ast.Import(names=[ast.alias(name='math', asname=None)]):
                        key, value = 'math', math
                    case _:
                        raise Decline
                require(key in sys.builtin_module_names and key not in self.globals)
                self.globals[key] = value
            elif isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Dict):
                require(len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name))
                name = _name(stmt.targets[0].id)
                require(name not in self.globals)
                for k, v in zip(stmt.value.keys, stmt.value.values):
                    require(isinstance(k, ast.Constant) and type(k.value) is str)
                    _table(v, self.globals)
                self.globals[name] = _TABLE
            else:
                main.statements([stmt])
        field = main.output(out.args[0])
        require(self.buffers)
        self.emit(st.ST_RET_NONE, bits=(field,))
        params, count, rows, _ = self.finish_rows()
        return params, count, rows, tuple(self.buffers)


class Scope:
    def __init__(self, program, env, fn=None):
        self.p = program
        self.env = env
        self.fn = fn
        self.facts = program.analyze(fn) if fn else None
        self.locals = self.facts.locals if fn else set()
        self.owned = []
        self.scratch = []
        self.exits = []
        self.result = None

    def temp(self, kind):
        return self.p.cell(kind, self.scratch)

    def read(self, name):
        if name in self.env:
            return self.env[name]
        require(name not in self.locals and name in self.p.globals)
        return self.p.globals[name]

    def copy(self, value):
        if type(value) is not Scalar:
            return value
        dst = self.temp(value.kind)
        self.p.emit(st.ST_MOV, value.slot, dst=dst.slot)
        return dst

    def real(self, value):
        _scalar(value, _I, _F)
        if value.kind == _F:
            return value
        dst = self.temp(_F)
        self.p.emit(st.ST_I64_TO_F64, value.slot, dst=dst.slot)
        return dst

    def binary(self, op, left, right):
        p = self.p
        _scalar(left, _I, _F)
        _scalar(right, _I, _F)
        code = _OP.get(type(op))
        require(code is not None)
        def emit(op, sa=0, sb=0, sd=0, imm=0):
            p.emit(op, sa, sb, sd, imm)
        if left.kind == right.kind == _I and code != 11:
            dst = self.temp(_I)
            require(st._emit_integer_binary(code, left.slot, right.slot, dst.slot, emit))
        else:
            dst = self.temp(_F)
            require(st._emit_float_binary(code, left.kind, left.slot, right.kind, right.slot,
                                         dst.slot, emit, lambda _: self.temp(_F).slot,
                                         standalone=True))
        return dst

    def floating(self, number):
        dst = self.temp(_F)
        self.p.emit(st.ST_CONST_F64, dst=dst.slot, bits=st._f64_bits(number))
        return dst

    def address(self, node):
        array = self.expr(node.value)
        require(type(array) is Buffer)
        return array.base, _scalar(self.expr(node.slice), _I).slot

    def load(self, address):
        dst = self.temp(_F)
        self.p.emit(st.ST_ARR_LOAD, *address, dst.slot)
        return dst

    def expr(self, node):
        p = self.p
        if isinstance(node, ast.Constant):
            if type(node.value) is float:
                return self.floating(node.value)
            require(type(node.value) in (int, bool))
            return Scalar(_B if type(node.value) is bool else _I, p.slot(int(node.value)))
        if isinstance(node, ast.Name):
            value = self.read(node.id)
            require(type(value) in (Scalar, Buffer, frames.Instance))
            return value
        if isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name) and node.value.id == 'math':
                require(self.read('math') is math and node.attr in st.NATIVE_MATH_CONSTANTS)
                return self.floating(getattr(math, node.attr))
            obj = self.expr(node.value)
            require(type(obj) is frames.Instance and not node.attr.startswith('__'))
            value = obj.fields.get(node.attr, obj.cls.fields.get(node.attr))
            require(type(value) in (Scalar, Buffer))
            # A later argument can call another method on this same receiver.
            return self.copy(value)
        if isinstance(node, ast.Subscript):
            return self.load(self.address(node))
        if isinstance(node, ast.Call):
            return self.call(node)
        if isinstance(node, ast.BinOp):
            if (isinstance(node.op, ast.Mult) and isinstance(node.left, ast.Call)
                    and isinstance(node.left.func, ast.Name) and node.left.func.id == 'array'):
                return self.array(node.left, node.right)
            return self.binary(node.op, self.expr(node.left), self.expr(node.right))
        if isinstance(node, ast.UnaryOp):
            arg = _scalar(self.expr(node.operand), _I, _F)
            if isinstance(node.op, ast.UAdd):
                return arg
            require(isinstance(node.op, ast.USub))
            dst = self.temp(arg.kind)
            p.emit(st.ST_INEG if arg.kind == _I else st.ST_FNEG, arg.slot, dst=dst.slot)
            return dst
        raise Decline

    def array(self, node, repeat=None):
        require(self.read('array') is st.ARRAY_CTOR and len(node.args) == 2 and not node.keywords)
        code, items = node.args
        require(isinstance(code, ast.Constant) and code.value == 'd')
        p = self.p
        dst = p.buffer()
        if repeat is not None:
            require(isinstance(items, ast.List) and len(items.elts) == 1)
            item = self.real(self.expr(items.elts[0]))
            count = _scalar(self.expr(repeat), _I)
            p.emit(st.ST_INIT_FILL, dst.base, count.slot, item.slot)
            return dst
        p.emit(st.ST_INIT_FILL, dst.base, p.slot(0), p.slot(0))

        def append(item):
            number = self.real(self.expr(item))
            p.emit(st.ST_CALL_HELPER, dst.base, number.slot, bits=st.ST_HELPER_LOCAL_APPEND)

        if isinstance(items, ast.ListComp):
            require(len(items.generators) == 1)
            loop, = items.generators
            require(not loop.ifs and not loop.is_async)
            self.range_loop(loop, lambda: append(items.elt), private=True)
        else:
            require(isinstance(items, ast.List))
            for item in items.elts:
                append(item)
        return dst

    def invoke(self, fn, args):
        p = self.p
        require(isinstance(fn, ast.FunctionDef) and plain(fn)
                and fn not in p.active and len(p.active) < 12)
        params = [*fn.args.posonlyargs, *fn.args.args]
        require(len(params) == len(args))
        child = Scope(p, {}, fn)
        child.caller = self
        p.active.add(fn)
        for arg, value in zip(params, args):
            child.bind(arg.arg, value)
        complete = child.statements(fn.body)
        require(complete or child.result in (None, _VOID))
        for row in child.exits:
            p.patch(row)
        p.active.remove(fn)
        p.free.extend(child.owned)
        return _VOID if child.result is None else child.result

    def call(self, node):
        require(not node.keywords)
        p = self.p
        fn = node.func
        if isinstance(fn, ast.Attribute):
            if isinstance(fn.value, ast.Name) and fn.value.id == 'math':
                require(self.read('math') is math and fn.attr in ('sin', 'cos')
                        and len(node.args) == 1)
                arg = self.real(self.expr(node.args[0]))
                dst = self.temp(_F)
                p.emit(st.ST_CALL_F64_1, arg.slot, dst=dst.slot, bits=st._MATH_1_IDS[fn.attr][0])
                return dst
            obj = self.expr(fn.value)
            require(type(obj) is frames.Instance and not fn.attr.startswith('__')
                    and fn.attr not in obj.fields)
            return self.invoke(obj.cls.fields.get(fn.attr), [obj, *map(self.expr, node.args)])
        require(isinstance(fn, ast.Name))
        name = fn.id
        if name == 'array':
            return self.array(node)
        args = list(map(self.expr, node.args))
        if name in ('abs', 'float', 'len'):
            require(len(args) == 1)
            arg, = args
            if name == 'len':
                require(type(arg) is Buffer)
                return Scalar(_I, arg.base + 1)
            if name == 'float':
                return self.real(arg)
            dst = self.temp(_scalar(arg, _I, _F).kind)
            p.emit(st.ST_IABS if arg.kind == _I else st.ST_FABS, arg.slot, dst=dst.slot)
            return dst
        if name in ('min', 'max'):
            require(len(args) == 2)
            a, b = (_scalar(x, _I) for x in args)
            dst = self.copy(a)
            keep = p.emit(st.ST_BR_ILE if name == 'min' else st.ST_BR_IGE, a.slot, b.slot)
            p.emit(st.ST_MOV, b.slot, dst=dst.slot)
            p.patch(keep)
            return dst
        target = self.read(name)
        if type(target) is frames.Class:
            require(not p.control and target.base is None)
            obj = frames.Instance(target)
            require(self.invoke(target.fields.get('__init__'), [obj, *args]) is _VOID)
            return obj
        return self.invoke(target, args)

    def bind(self, name, value, obj=None):
        p = self.p
        _name(name)
        fields = self.env if obj is None else obj.fields
        if obj is not None:
            require(name not in obj.cls.fields and (name in fields or not p.control))
        if name not in fields:
            if type(value) is Scalar:
                fields[name] = p.cell(value.kind, self.owned if obj is None else None)
            else:
                require(type(value) is Buffer or obj is None and type(value) is frames.Instance)
                fields[name] = value
                return
        target = _scalar(fields[name])
        p.emit(st.ST_MOV, _scalar(value, target.kind).slot, dst=target.slot)

    def store(self, node, value):
        if isinstance(node, ast.Name):
            self.bind(node.id, value)
        elif isinstance(node, ast.Attribute):
            obj = self.expr(node.value)
            require(type(obj) is frames.Instance)
            self.bind(node.attr, value, obj)
        elif isinstance(node, ast.Subscript):
            self.p.emit(st.ST_ARR_STORE, *self.address(node), self.real(value).slot)
        else:
            raise Decline

    def test(self, node):
        p = self.p
        if not isinstance(node, ast.Compare):
            value = _scalar(self.expr(node), _I, _B)
            return p.emit(st.ST_BR_IEQ, value.slot, p.slot(0))
        require(len(node.ops) == 1 and type(node.ops[0]) in _REL)
        left = _scalar(self.expr(node.left), _I, _F)
        right = _scalar(self.expr(node.comparators[0]), _I, _F)
        op = _REL[type(node.ops[0])]
        if left.kind == right.kind == _I:
            return p.emit(st._I_CMP_NEG[op], left.slot, right.slot)
        # An integer rounded to binary64 could change the comparison.
        def exact(value):
            if value.kind == _F:
                return value.slot
            slot = self.temp(_F).slot
            p.emit(st.ST_I64_TO_F64_EXACT, value.slot, dst=slot)
            return slot
        a, b = exact(left), exact(right)
        p.emit(st._F_CMP[op], a, b, target=len(p.rows) + 2)
        return p.emit(st.ST_JMP)

    def nested(self, body):
        outer = self.env
        self.env = outer.copy()
        self.p.control += 1
        complete = self.statements(body)
        self.p.control -= 1
        self.env = outer
        return complete

    def range_loop(self, loop, body, *, private=False):
        p = self.p
        it = loop.iter
        require(isinstance(loop.target, ast.Name) and isinstance(it, ast.Call)
                and isinstance(it.func, ast.Name) and it.func.id == 'range'
                and not it.keywords and 1 <= len(it.args) <= 3)
        args = [_scalar(self.expr(arg), _I) for arg in it.args]
        if len(args) == 1:
            args.insert(0, Scalar(_I, p.slot(0)))
        # Stepped range rows require adjacent current and stop slots.
        cur, stop = p.alloc(), p.alloc()
        self.scratch.extend((cur, stop))
        p.emit(st.ST_MOV, args[0].slot, dst=cur)
        p.emit(st.ST_MOV, args[1].slot, dst=stop)
        step = self.copy(args[2]).slot if len(args) == 3 else None
        item = self.temp(_I)
        head = len(p.rows)
        done = (p.emit(st.ST_RANGE_NEXT, cur, stop, item.slot) if step is None
                else p.emit(st.ST_RANGE_STEP_NEXT, cur, step, item.slot))
        p.tick()
        outer = self.env
        self.env = outer.copy()
        name = loop.target.id
        if private:
            self.env.pop(name, None)
        self.bind(name, item)
        p.control += 1
        body()
        p.control -= 1
        self.env = outer
        p.emit(st.ST_JMP, target=head)
        p.patch(done)

    def returning(self, stmt):
        require(self.fn is not None)
        value = _VOID if stmt.value is None else self.expr(stmt.value)
        if type(value) is Scalar:
            if self.result is None:
                self.result = self.caller.temp(value.kind)
            self.p.emit(st.ST_MOV, value.slot, dst=_scalar(self.result, value.kind).slot)
        else:
            require(value is _VOID or type(value) is Buffer)
            require(self.result is None or self.result is value)
            self.result = value
        self.exits.append(self.p.emit(st.ST_JMP))

    def statement(self, stmt):
        p = self.p
        if isinstance(stmt, ast.Assign):
            require(len(stmt.targets) == 1)
            target, = stmt.targets
            if isinstance(target, ast.Tuple):
                require(isinstance(stmt.value, ast.Tuple)
                        and len(target.elts) == len(stmt.value.elts))
                values = [self.copy(self.expr(item)) for item in stmt.value.elts]
                for item, value in zip(target.elts, values):
                    self.store(item, value)
            else:
                self.store(target, self.expr(stmt.value))
        elif isinstance(stmt, ast.AugAssign):
            target = stmt.target
            if isinstance(target, ast.Subscript):
                address = self.address(target)
                value = self.binary(stmt.op, self.load(address), self.expr(stmt.value))
                p.emit(st.ST_ARR_STORE, *address, self.real(value).slot)
            else:
                require(isinstance(target, ast.Name) or isinstance(target, ast.Attribute)
                        and isinstance(target.value, ast.Name))
                self.store(target, self.binary(stmt.op, self.expr(target), self.expr(stmt.value)))
        elif isinstance(stmt, ast.For):
            require(not stmt.orelse)
            self.range_loop(stmt, lambda: self.statements(stmt.body))
        elif isinstance(stmt, ast.While):
            require(not stmt.orelse)
            head = len(p.rows)
            p.control += 1
            done = self.test(stmt.test)
            p.control -= 1
            p.tick()
            self.nested(stmt.body)
            p.emit(st.ST_JMP, target=head)
            p.patch(done)
        elif isinstance(stmt, ast.If):
            other = self.test(stmt.test)
            yes = self.nested(stmt.body)
            end = p.emit(st.ST_JMP)
            p.patch(other)
            no = self.nested(stmt.orelse)
            p.patch(end)
            return yes and no
        elif isinstance(stmt, ast.Return):
            self.returning(stmt)
            return True
        elif isinstance(stmt, ast.Raise):
            p.emit(st.ST_DEOPT)
            return True
        elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
            self.call(stmt.value)
        else:
            require(isinstance(stmt, ast.Pass) or isinstance(stmt, ast.Expr)
                    and isinstance(stmt.value, ast.Constant))
        return False

    def statements(self, body):
        for stmt in body:
            # Inlined calls and empty functions can expand without emitting
            # any rows. Charge the same visit budget as ordinary frames.
            self.p.budget -= 1
            require(self.p.budget >= 0)
            mark = len(self.scratch)
            # An earlier return can bypass the rest of an initializer. Only
            # writes to already established fields can safely join that path.
            conditional = bool(self.exits)
            self.p.control += conditional
            done = self.statement(stmt)
            self.p.control -= conditional
            self.p.free.extend(self.scratch[mark:])
            del self.scratch[mark:]
            if done:
                return True
        return False

    def output(self, node):
        if isinstance(node, ast.Call) and not node.keywords and len(node.args) == 1:
            fn, arg = node.func, node.args[0]
            if isinstance(fn, ast.Name) and fn.id in ('tuple', 'list'):
                require(isinstance(arg, ast.GeneratorExp) and len(arg.generators) == 1)
                loop, = arg.generators
                item = arg.elt
                require(not loop.ifs and not loop.is_async and isinstance(loop.target, ast.Name)
                        and isinstance(item, ast.Call) and not item.args and not item.keywords
                        and isinstance(item.func, ast.Attribute) and item.func.attr == 'hex'
                        and isinstance(item.func.value, ast.Name)
                        and item.func.value.id == loop.target.id)
                buffer = self.expr(loop.iter)
                require(type(buffer) is Buffer)
                return 'f64_hex_sequence', buffer.base, int(fn.id == 'list')
        if (isinstance(node, ast.Call) and not node.args and not node.keywords
                and isinstance(node.func, ast.Attribute) and node.func.attr == 'hex'):
            return _F, _scalar(self.expr(node.func.value), _F).slot, 19
        value = _scalar(self.expr(node))
        return value.kind, value.slot, 0


def lower(tree):
    try:
        require(sum(1 for _ in walk(tree)) <= 8192)
        return Program().build(tree)
    except (Decline, RecursionError):
        return None
