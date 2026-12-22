"""Closed, non-escaping values in the standalone frame compiler.

An exact declaration or immutable value can be carried during lowering.
Arithmetic still emits checked machine operations. A known branch on a
computed integer is guarded in the emitted program. Neither application
code nor Python descriptors are invoked during planning.
"""
import ast
import builtins

from . import _stencil_frames as frames
from . import _stencil_ops as st
from ._instruction_stream import bind_arguments
from ._native_tree import walk
from ._stencil_frames import (Class, Decline, Frame, Function, Instance, Method,
                              Pending, Raised, Slot, require)


_MISSING = object()
_EXTRA = {f.__name__: f for f in (NameError, UnboundLocalError, locals, sum)}
_INTEGER_OPS = {
    st.ST_IADD: int.__add__, st.ST_ISUB: int.__sub__, st.ST_IMUL: int.__mul__,
    st.ST_IFLOORDIV: int.__floordiv__, st.ST_IMOD: int.__mod__,
    st.ST_IAND: int.__and__, st.ST_IOR: int.__or__, st.ST_IXOR: int.__xor__,
    st.ST_ILSHIFT: int.__lshift__, st.ST_IRSHIFT: int.__rshift__,
}


def _integer_result(op, a, b):
    """A fact valid after a checked operation on two known machine words."""
    if type(a) is not int or type(b) is not int:
        return None
    if op in (st.ST_IFLOORDIV, st.ST_IMOD) and b == 0:
        return None
    # Bound planning work even if the original shift will deoptimize.
    if op in (st.ST_ILSHIFT, st.ST_IRSHIFT) and not 0 <= b < 64:
        return None
    result = _INTEGER_OPS[op](a, b)
    return result if -(1 << 63) <= result < 1 << 63 else None


class Cell:
    def __init__(self, value=_MISSING):
        self.value = value


class Propagate(Exception):
    """A proven exception leaving an inlined call at a specific CALL site."""


class Interpolation:
    def __init__(self, value):
        self.value = value


class Template:
    def __init__(self, strings, fields):
        require(type(strings) is tuple and type(fields) is tuple
                and len(strings) == len(fields) + 1
                and all(type(x) is str for x in strings)
                and all(type(x) is Interpolation for x in fields))
        self.strings = strings
        self.interpolations = fields
        self.values = tuple(x.value for x in fields)


class Accumulator:
    """A private append-only sequence observed by sum or len."""
    def __init__(self, compiler):
        self.total = compiler.copy(0)
        self.count = compiler.copy(0)


class Compiler(frames.Compiler):
    def __init__(self, loops, collect):
        super().__init__()
        self.loops = loops
        self.collect = collect
        self.known = {}
        self.pending = []

    def finish(self):
        # An unawaited coroutine can warn at shutdown. An abandoned
        # generator may also have observable cleanup on finalization.
        for pending in self.pending:
            require(pending.started and (pending.frame.mode != "first"
                                         or pending.frame.suspension is None))
        return super().finish()

    def resolve(self, value):
        # Slot is an int subclass. Its word index is never a Python value.
        return self.known.get(value, _MISSING) if type(value) is Slot else value

    def binary(self, arg, x, y):
        out = super().binary(arg, x, y)
        if not self.loops:
            result = _integer_result(st._I_BINOPS[arg], self.resolve(x), self.resolve(y))
            if result is not None:
                self.known[out] = result
        return out

    def map_key(self, key):
        if self.loops:
            return super().map_key(key)
        key = self.resolve(key)
        require(type(key) in (str, int, bool))
        return key

    def _contains(self, collection, key):
        kind = type(collection)
        if kind in (dict, set, frozenset):
            return key in collection
        if kind is str:
            require(type(key) is str and len(key) <= 512 and len(collection) <= 512)
            return key in collection
        if kind is frames.Interval:
            start, stop = self.resolve(collection.start), self.resolve(collection.stop)
            require(all(type(v) in (int, bool) for v in (start, stop, key)))
            return start <= key < stop
        require(kind in (tuple, list))
        for item in collection:
            self.budget -= 1
            require(self.budget >= 0)
            item = self.resolve(item)
            require(type(item) in (int, str, bool))
            if item == key:
                return True
        return False

    def lookup(self, mapping, key, *, contains=False):
        # In a straight-line trace an exact key can be resolved against
        # the live container. Only the key is stable across mutations.
        if not self.loops and (type(key) is not Slot or key in self.known):
            value = self.map_key(key)
            if contains:
                return self._contains(mapping, value)
            if type(mapping) is dict:
                return mapping[value]
        return super().lookup(mapping, key, contains=contains)

    def compare(self, operation, x, y):
        if type(x) is type(y) is tuple and operation in ("==", "!="):
            require(len(x) == len(y))
            comparisons = [self.compare("==", a, b) for a, b in zip(x, y)]
            require(all(type(t) is bool for t in comparisons))
            return all(comparisons) == (operation == "==")
        if type(x) is type(y) is str and operation in ("==", "!="):
            return (x == y) == (operation == "==")
        if not self.loops and (type(x) is Slot or type(y) is Slot):
            a, b = self.resolve(x), self.resolve(y)
            require(type(a) is type(b) is int)
            result = super().compare(operation, a, b)
            branch = (st._I_CMP if result else st._I_CMP_NEG)[operation]
            guard = self.emit(branch, self.slot(x), self.slot(y))
            self.emit(st.ST_DEOPT)
            self.patch(guard)
            return result
        return super().compare(operation, x, y)


def bind(function, args, keywords):
    """Lay out evaluated arguments exactly as the callee's locals."""
    code = function.code
    count, flags = code.co_argcount, code.co_flags
    if not keywords and not code.co_kwonlyargcount and not flags & 12 and len(args) == count:
        return args
    names = code.co_varnames[:count + code.co_kwonlyargcount]
    bound = bind_arguments(names, count, code.co_posonlyargcount, getattr(function, "defaults", {}),
                           args, keywords.items(), varargs=flags & 4, varkw=flags & 8)
    require(bound is not None)
    assigned, rest, extra = bound
    values = [assigned[name] for name in names]
    if flags & 4:
        values.append(tuple(rest))
    if flags & 8:
        values.append(extra)
    return values


class Closed(Frame):
    def __init__(self, compiler, function, args, depth, namespace=None):
        super().__init__(compiler, function, args, depth, namespace)
        self.entered_loop = False
        for name in self.code.co_cellvars:
            if name not in ("__class__", "__classdict__"):
                self.locals[name] = Cell(self.locals.get(name, _MISSING))

    def global_value(self, name):
        if name in _EXTRA:
            return _EXTRA[name]
        return super().global_value(name)

    def assign(self, name, value):
        if not self.c.loops:
            self.locals[name] = value
        else:
            super().assign(name, value)

    def iterate(self, *args, **kwargs):
        self.entered_loop = True
        return super().iterate(*args, **kwargs)

    def read_local(self, name):
        # An assigned slot is mutable across stores and loop iterations.
        # Closed aggregates and call arguments can outlive the operand stack.
        value = self.locals[name]
        return self.c.copy(value) if name in self.assigned else value

    def route(self, off, exc):
        if not any(a <= off < b for a, b, *_ in self.handlers):
            require(type(exc) is Raised and self.depth and not self.code.co_flags & 0x2a0)
            raise Propagate(exc)
        super().route(off, exc)

    def branch(self, test, target, positive):
        if type(test) in (tuple, list, dict, str):
            test = bool(test)
        super().branch(test, target, positive)

    def invoke(self, function, args, keywords=None):
        if type(function) is Function:
            args = bind(function, args, keywords or {})
            result = super().invoke(function, args)
            if type(result) is Pending:
                self.c.pending.append(result)
            return result
        require(not keywords)
        if function is frames._BUILD:
            require(len(args) in (2, 3))
            body, name = args[:2]
            require(type(body) is Function and body.code.co_name == name)
            base = args[2] if len(args) == 3 else None
            require(base is None or type(base) is Class and base.base is None)
            cls = Class(base)
            scope = Closed(self.c, body, (), self.depth + 1, cls.fields)
            scope.locals["__class__"] = cls
            scope.run()
            return cls
        if type(function) is Class:
            obj = Instance(function)
            initializer = function.fields.get("__init__")
            if initializer is None and function.base:
                initializer = function.base.fields.get("__init__")
            if initializer is None:
                require(not args)
            else:
                require(type(initializer) is Function and self.invoke(initializer, [obj, *args]) is None)
            return obj
        if type(function) is Method and type(function.receiver) is Accumulator:
            require(function.name == "append" and len(args) == 1 and self.loop)
            seq = function.receiver
            self.c.emit(st.ST_IADD, seq.total, self.c.slot(args[0]), seq.total)
            self.c.emit(st.ST_IADD, seq.count, self.c.slot(1), seq.count)
            return None
        if function is locals:
            require(not args and self.depth)
            if self.names is not None:
                return self.names
            # Loop exits merge with the empty path. Names bound only in
            # the loop can be present at runtime but absent from the merge.
            require(not self.free and not self.code.co_cellvars and not self.entered_loop)
            return {name: self.read_local(name) for name in self.locals}
        if function is int and len(args) == 1 and type(args[0]) is bool:
            return int(args[0])
        if function is len and len(args) == 1 and type(args[0]) in (str, tuple, list):
            return len(args[0])
        if function in (len, sum) and len(args) == 1 and type(args[0]) is Accumulator:
            require(self.loop is None)
            return self.c.copy(args[0].total if function is sum else args[0].count)
        return super().invoke(function, args)

    def attribute(self, obj, name, method):
        if type(obj) is Template and name in ("values", "strings", "interpolations"):
            return getattr(obj, name), frames._NULL
        if type(obj) is Interpolation and name == "value":
            return obj.value, frames._NULL
        if type(obj) is Accumulator and name == "append" and method:
            return Method(obj, name), frames._NULL
        if type(obj) is Instance and name not in obj.fields:
            member = obj.cls.fields.get(name)
            if name not in obj.cls.fields and obj.cls.base:
                member = obj.cls.base.fields.get(name)
            require(method and type(member) is Function)
            return member, obj
        return super().attribute(obj, name, method)


    bound_arguments = True
    handler_types = frames._ERRORS + (NameError, UnboundLocalError)

    def call(self, off, op, arg):
        stack = self.stack
        keywords = {}
        if op == "CALL_FUNCTION_EX":
            require(len(stack) >= 4)
            keywords = stack.pop()
            packed = stack.pop()
            require(type(keywords) is dict and type(packed) is tuple)
            args = list(packed)
        else:
            names = stack.pop() if op == "CALL_KW" else ()
            require(type(names) is tuple and len(names) <= arg and len(stack) >= arg + 2)
            args = stack[len(stack) - arg:]
            del stack[len(stack) - arg:]
            if names:
                require(all(type(k) is str for k in names) and len(set(names)) == len(names))
                keywords = dict(zip(names, args[-len(names):]))
                del args[-len(names):]
        receiver, function = stack.pop(), stack.pop()
        if receiver is not frames._NULL:
            args.insert(0, receiver)
        try:
            result = self.invoke(function, args, keywords)
        except Propagate as signal:
            self.route(off, signal.args[0])
            return
        if type(result) is Raised and result.kind is StopIteration and type(function) is Method:
            self.route(off, result)
        else:
            stack.append(result)

    def extension(self, off, op, arg, value):
        stack = self.stack
        if op in ("CALL", "CALL_KW", "CALL_FUNCTION_EX"):
            self.call(off, op, arg)
        elif op == "SET_FUNCTION_ATTRIBUTE" and arg in (1, 2, 16):
            fn, attr = stack.pop(), stack.pop()
            require(type(fn) is Function)
            if arg in (1, 2):
                # Defaults are evaluated once at definition, including
                # objects that must remain shared across calls.
                count = fn.code.co_argcount
                names = fn.code.co_varnames
                defaults = getattr(fn, "defaults", {})
                if arg == 1:
                    require(type(attr) is tuple and len(attr) <= count)
                    defaults.update(zip(names[count - len(attr):count], attr))
                else:
                    require(type(attr) is dict and all(type(k) is str for k in attr))
                    defaults.update(attr)
                fn.defaults = defaults
            else:
                # A function's lazy annotations are never read on this path.
                require(type(attr) is Function)
            stack.append(fn)
        elif op in ("STORE_GLOBAL", "DELETE_GLOBAL"):
            require(not self.c.loops and value not in frames._ALLOWED and value not in _EXTRA)
            if op == "STORE_GLOBAL":
                self.c.globals[value] = stack.pop()
            else:
                del self.c.globals[value]
        elif op == "DELETE_NAME":
            require(self.names is not None)
            if value not in self.names:
                self.route(off, Raised(NameError))
            else:
                del self.names[value]
        elif op == "DELETE_FAST":
            require(not self.loop)
            del self.locals[value]
            self.assigned.discard(value)
        elif op == "LOAD_FAST":
            stack.append(self.free[value] if value in self.free else self.read_local(value))
        elif op in ("STORE_DEREF", "DELETE_DEREF", "LOAD_DEREF", "LOAD_FROM_DICT_OR_DEREF"):
            if value in ("__class__", "__classdict__"):
                return False
            cell = self.free[value] if value in self.free else self.locals[value]
            require(type(cell) is Cell)
            if op == "LOAD_FROM_DICT_OR_DEREF":
                require(type(stack[-1]) is dict)
            if op == "STORE_DEREF":
                require(not self.loop and value not in self.free)
                cell.value = stack.pop()
            elif op == "DELETE_DEREF":
                require(not self.loop and value not in self.free and cell.value is not _MISSING)
                cell.value = _MISSING
            elif op == "LOAD_FROM_DICT_OR_DEREF" and value in stack[-1]:
                stack.append(stack.pop()[value])
            else:
                if op == "LOAD_FROM_DICT_OR_DEREF":
                    require(type(stack.pop()) is dict)
                if cell.value is _MISSING:
                    self.route(off, Raised(NameError if value in self.free else UnboundLocalError))
                else:
                    stack.append(cell.value)
        elif op == "JUMP_BACKWARD_NO_INTERRUPT":
            # Exception handlers may resume a preceding normal block.
            # The frame compiler's instruction budget bounds this traversal.
            require(self.loop is None and not self.code.co_flags & 0x2a0)
            self.pc = self.offsets[value]
        elif op == "LOAD_SUPER_ATTR":
            obj, cls, builtin = stack.pop(), stack.pop(), stack.pop()
            require(builtin is super and type(obj) is Instance and obj.cls is cls
                    and cls.base is not None and arg & 1)
            method = cls.base.fields[value]
            require(type(method) is Function)
            stack.extend((method, obj))
        elif op in ("STORE_ATTR", "DELETE_ATTR"):
            obj = stack.pop()
            require(type(obj) is Instance and not value.startswith("__") and not self.c.loops)
            if op == "STORE_ATTR":
                obj.fields[value] = stack.pop()
            else:
                del obj.fields[value]
        elif op == "BUILD_INTERPOLATION":
            if arg & 1:
                require(type(stack.pop()) is str)
            require(type(stack.pop()) is str)
            stack.append(Interpolation(stack.pop()))
        elif op == "BUILD_TEMPLATE":
            fields, strings = stack.pop(), stack.pop()
            stack.append(Template(strings, fields))
        elif op == "MATCH_MAPPING":
            require(type(stack[-1]) in (tuple, list, dict))
            stack.append(type(stack[-1]) is dict)
        elif op == "MATCH_SEQUENCE":
            require(type(stack[-1]) in (tuple, list, dict))
            stack.append(type(stack[-1]) in (tuple, list))
        elif op == "GET_LEN":
            require(type(stack[-1]) in (tuple, list, dict))
            stack.append(len(stack[-1]))
        elif op == "MATCH_KEYS":
            mapping, keys = stack[-2:]
            require(type(mapping) is dict and type(keys) is tuple and all(type(k) is str for k in keys))
            stack.append(tuple(mapping[k] for k in keys) if all(k in mapping for k in keys) else None)
        elif op in ("UNPACK_SEQUENCE", "UNPACK_EX"):
            items = stack.pop()
            require(type(items) in (tuple, list))
            if op == "UNPACK_EX":
                left, right = arg & 255, arg >> 8
                end = len(items) - right
                require(end >= left)
                items = [*items[:left], list(items[left:end]), *items[end:]]
            else:
                require(len(items) == arg)
            stack.extend(reversed(items))
        elif op in ("DICT_UPDATE", "DICT_MERGE"):
            source = stack.pop()
            dest = stack[-arg]
            require(arg == 1 and type(source) is type(dest) is dict and source is not dest)
            require(all(type(k) is str for k in source))
            if op == "DICT_MERGE":
                require(dest.keys().isdisjoint(source))
            dest.update(source)
        elif op == "DELETE_SUBSCR":
            key, mapping = stack.pop(), stack.pop()
            require(type(mapping) is dict and type(key) is str and not self.c.loops)
            del mapping[key]
        elif op == "STORE_SUBSCR" and self.names is not None:
            # A class's live locals must not install hooks or descriptors.
            require(type(stack[-1]) is str and not stack[-1].startswith("__"))
            return False
        elif op == "CALL_INTRINSIC_1" and arg == 5:
            self.c.slot(stack[-1])  # exact signed integer unary positive
        elif op == "BUILD_LIST" and self.c.collect and self.code.co_flags & 0x80:
            require(arg == 0 and not self.loop)
            stack.append(Accumulator(self.c))
        else:
            return False
        return True



def lower(tree):
    """Require a closed driver before following exact frame values.

    Mutating objects are restricted to straight-line code. Loop bodies
    retain only scalar slots and single-pass, nonescaping consumers.
    """
    loops = collect = trigger = False
    objects = False
    for node in walk(tree):
        if isinstance(node, (ast.Import, ast.While, ast.Nonlocal, ast.NamedExpr)):
            return
        if isinstance(node, ast.ImportFrom):
            if (node is not tree.body[0] or node.module != "__future__" or node.level
                    or len(node.names) != 1 or node.names[0].name != "annotations" or node.names[0].asname):
                return
            trigger = True
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.decorator_list or node.type_params or node.name in vars(builtins):
                return
            if isinstance(node, ast.ClassDef):
                objects = True
                if node.keywords or len(node.bases) > 1 or any(not isinstance(b, ast.Name) for b in node.bases):
                    return
            elif node.name.startswith("__") and (
                    isinstance(node, ast.AsyncFunctionDef)
                    or node.name not in ("__init__", "__enter__", "__exit__")):
                # A class body may define hooks inside a branch or handler.
                return
            elif node.name == "__exit__":
                # The symbolic exception record has no traceback object.
                # Only an inert, nonsuppressing exit is representable.
                match node.body:
                    case [ast.Pass()] | [ast.Return(value=None)] | [ast.Return(value=ast.Constant(value=False | None))]:
                        pass
                    case _:
                        return
            elif node.args.vararg or node.args.kwarg or node.args.kwonlyargs:
                trigger = True
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            if node.id in vars(builtins) or node.id.startswith("__") and node.id != "__annotations__":
                return
        if isinstance(node, ast.arg) and node.arg in vars(builtins):
            return
        if isinstance(node, ast.ExceptHandler) and node.name in vars(builtins):
            return
        if isinstance(node, ast.Attribute) and node.attr.startswith("__") and node.attr != "__annotations__":
            return
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id == "print" and (node.keywords or len(node.args) != 1):
                return
            if node.func.id == "locals":
                trigger = True
        if isinstance(node, (ast.With, ast.Global, ast.Match, ast.TemplateStr)):
            objects = True
        if isinstance(node, (ast.Delete, ast.Global, ast.Match, ast.TemplateStr, ast.TryStar, ast.With)):
            trigger = True
        if isinstance(node, ast.Starred) and isinstance(node.ctx, ast.Store):
            trigger = True
        if isinstance(node, (ast.For, ast.AsyncFor)):
            loops = True
        if isinstance(node, ast.AsyncFor):
            collect = trigger = True
        if isinstance(node, (ast.For, ast.AsyncFor, ast.Try)) and node.orelse:
            return
        if isinstance(node, ast.YieldFrom):
            # The existing immediate-stream pass handles arithmetic ranges.
            # Here only a forwarded, exact range may be delegated.
            if not isinstance(node.value, ast.Name):
                return
            trigger = True
    if not trigger or loops and objects:
        return
    if any(isinstance(n, ast.YieldFrom) for n in walk(tree)):
        # The same pending generator must not have an observable alias.
        if any(isinstance(n, ast.Assign) and isinstance(n.value, ast.Name) for n in walk(tree)):
            return
    if collect:
        # Keep this path to synchronous completion of one private chain.
        if not any(isinstance(n, ast.List) and not n.elts for n in walk(tree)):
            return
        if sum(isinstance(n, ast.AsyncFor) for n in walk(tree)) != 1:
            return
    code = compile(tree, '<native-run>', 'exec', dont_inherit=True, optimize=0)
    try:
        return frames.compile_frames(code, frame_type=Closed, compiler=Compiler(loops, collect))
    except Propagate:
        return
