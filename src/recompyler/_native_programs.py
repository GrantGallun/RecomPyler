"""Bounded standalone drivers with multiple print sites and closed Python frames.

Only interpreter-owned descriptors and exact builtin values are visible here.
The source program is never called. Follow the original instruction stream,
emit checked arithmetic and keep each rendered field in source order. A miss
discards the entire recipe, including all pending output.
"""
import ast
import builtins

from . import _stencil_frames as frames
from . import _stencil_ops as st
from ._native_closed_frames import Closed, Compiler, Propagate
from ._native_tree import walk
from ._stencil_frames import (Class, Decline, Function, Instance, Method, Pending,
                              Raised, Slot, require)


_TYPES = {x.__name__: x for x in (FileNotFoundError, isinstance, str, tuple, set, dict, min, max)}
_EMPTY = object()


class Text:
    """A snapshot of a formatted string, including live scalar fields."""
    def __init__(self, parts):
        self.parts = tuple(parts)
        require(len(self.parts) <= 128)


class Program(Compiler):
    def __init__(self):
        super().__init__(False, False)
        self.lines = []
        self.remaining = 1024
        self.sets = {}
        self.arithmetic = {}
        self.keyword_entry = False

    def insert(self, target, value):
        number = self.number(value)
        target.add(number)
        # Only exact integer sets have stable hashes. Carry the first
        # producing slot through duplicate elimination and print order.
        if type(value) is Slot:
            self.sets.setdefault(id(target), (target, {}))[1].setdefault(number, value)

    def number(self, x):
        x = self.resolve(x)
        require(type(x) is int and -(1 << 63) <= x < 1 << 63)
        return x

    def copy(self, value):
        result = super().copy(value)
        if type(value) is int or value in self.known:
            self.known[result] = self.number(value)
        return result

    def compare(self, operation, x, y):
        # Bound structural equality on aliased tuple trees too.
        self.budget -= 1
        require(self.budget >= 0)
        if type(x) is type(y) is set and operation in ("==", "!="):
            return (x == y) == (operation == "==")
        return super().compare(operation, x, y)

    def binary(self, arg, x, y):
        if type(x) is list:
            if arg == 0 and type(y) is list:
                require(len(x) + len(y) <= 128)
                return x + y
            if arg == 5:
                count = self.number(y)
                require(-128 <= count <= 128 and len(x) * count <= 128)
                return x * count
            raise Decline
        if type(x) is str:
            if arg in (0, 13) and type(y) is str:
                require(len(x) + len(y) <= 512)
                return x + y
            if arg in (5, 18):
                count = self.number(y)
                require(-512 <= count <= 512 and len(x) * count <= 512)
                return x * count
            raise Decline
        if arg == 8:
            require(type(y) is int and 0 <= y <= 16)
            self.slot(x)
            result = 1
            for _ in range(y):
                result = super().binary(5, result, x)
            return result
        # This path emits a straight-line trace. Each arithmetic word is
        # assigned only once, even when a source name or list item changes.
        # Reuse repeated index calculations without merging literals and slots.
        self.slot(x)
        self.slot(y)
        key = arg, type(x), x, type(y), y
        if key in self.arithmetic:
            return self.arithmetic[key]
        result = self.arithmetic[key] = super().binary(arg, x, y)
        return result

    def render(self, value, nested=False, depth=0):
        # Limit recursive aliases as well as ordinary output length.
        self.remaining -= 1
        require(depth < 12 and self.remaining >= 0)
        kind = type(value)
        if kind is Text:
            require(not nested)
            return list(value.parts)
        if kind is Slot:
            return [(st.T_I64, value, 0)]
        if kind in (str, int, bool, float, type(None)):
            if kind is int:
                self.number(value)
                return [value]
            if kind is str:
                require(len(value) <= 512)
            return [repr(value) if nested else str(value)]
        if kind is Raised:
            require(not nested and type(value.payload) in (str, Text))
            return self.render(value.payload)
        if kind is type and value in Script.handler_types:
            return [str(value)]
        if kind is set:
            require(len(value) <= 32 and all(type(n) is int for n in value))
            if not value:
                return ["set()"]
            slots = self.sets.get(id(value), (None, {}))[1]
            parts = ["{"]
            for i, n in enumerate(value):
                if i:
                    parts.append(", ")
                parts.append(slots.get(n, n))
            return [*parts, "}"]
        require(kind in (tuple, list, dict) and len(value) <= 64)
        left, right = {tuple: ("(", ")"), list: ("[", "]"), dict: ("{", "}")}[kind]
        parts = [left]
        for i, item in enumerate(value):
            if i:
                parts.append(", ")
            parts.extend(self.render(item, True, depth + 1))
            if kind is dict:
                parts.append(": ")
                parts.extend(self.render(value[item], True, depth + 1))
            require(len(parts) <= 256)
        if kind is tuple and len(value) == 1:
            parts.append(",")
        return [*parts, right]

    def write(self, args):
        parts = []
        for i, arg in enumerate(args):
            if i:
                parts.append(" ")
            parts.extend(self.render(arg))
        require(len(self.lines) < 64 and len(parts) <= 256)
        self.lines.append(parts)

    def fit_fields(self, parts):
        # Reserve space for every unknown word. When a computed integer
        # fits as text its producing instructions still run before output.
        if len(parts) <= st.NATIVE_OUTPUT_FIELDS:
            return st.NATIVE_OUTPUT_FIELDS
        excess = sum(type(p) is tuple for p in parts) - st.NATIVE_OUTPUT_FIELDS
        if excess <= 0:
            return -excess
        for i in range(len(parts) - 1, -1, -1):
            if type(parts[i]) is not tuple:
                continue
            kind, word, precision = parts[i]
            if kind == st.T_I64 and not precision and type(word) is Slot and word in self.known:
                parts[i] = str(self.number(word))
                excess -= 1
                if not excess:
                    break
        require(not excess)
        # Newly literal digits and separators share one length prefix.
        # The wire encoder still checks the complete byte and field limits.
        compact = []
        start = 0
        for i, part in enumerate(parts):
            if type(part) is not str:
                if start < i:
                    compact.append("".join(parts[start:i]))
                compact.append(part)
                start = i + 1
        if start < len(parts):
            compact.append("".join(parts[start:]))
        parts[:] = compact
        return 0

    def finish(self):
        require(self.lines and self.sites)
        parts = []
        for i, line in enumerate(self.lines):
            if i:
                parts.append("\n")
            parts.extend(line)
        require(parts and len(parts) <= 512)
        available = self.fit_fields(parts)
        for i, part in enumerate(parts):
            if type(part) is Slot:
                if available > 0:
                    parts[i] = (st.T_I64, part, 0)
                    available -= 1
                else:
                    parts[i] = str(self.number(part))
            elif type(part) is int:
                if available > 0:
                    parts[i] = (st.T_I64, self.slot(part), 0)
                    available -= 1
                else:
                    parts[i] = str(part)
        # Keep numeric literals as typed fields when they fit. The output
        # protocol also permits a wholly constant ASCII result.
        if not self.words:
            self.alloc()
        self.emit(st.ST_RET_NONE, bits=tuple(parts))
        return self.finish_rows()


class Yielded(Exception):
    """Pause a generator without exposing a runtime Python frame."""


def advance(pending):
    require(type(pending) is Pending and pending.frame.code.co_flags & 0x20)
    frame = pending.frame
    require(not getattr(frame, "running", False))
    if frame.exhausted:
        return False, None
    if pending.started:
        frame.stack.append(None)
    pending.started = frame.running = True
    try:
        result = frame.run()
    except Yielded as pause:
        return True, pause.args[0]
    finally:
        frame.running = False
    frame.exhausted = True
    return False, result


def member(cls, name):
    while cls is not None:
        require(type(cls) is Class)
        if name in cls.fields:
            result = cls.fields[name]
            require(type(result) is Function)
            return result
        cls = cls.base
    raise Decline


class Script(Closed):
    handler_types = Closed.handler_types + (FileNotFoundError, ExceptionGroup)

    def global_value(self, name):
        if name in _TYPES:
            return _TYPES[name]
        return super().global_value(name)

    def branch(self, test, target, positive):
        if type(test) is Instance:
            test = True  # No custom __len__ or __bool__ on closed classes.
        elif test is None:
            test = False
        elif type(test) in (int, Slot):
            test = self.c.compare("!=", test, 0)
        super().branch(test, target, positive)

    def attribute(self, obj, name, method):
        if type(obj) is Instance and name not in obj.fields:
            require(method)
            return member(obj.cls, name), obj
        if method and ((type(obj) is dict and name in ("items", "popitem"))
                       or (type(obj) is set and name == "add")):
            return Method(obj, name), frames._NULL
        return super().attribute(obj, name, method)

    def invoke(self, function, args, keywords=None):
        if function is print:
            require(not keywords)
            self.c.write(args)
            return None
        if function is frames._BUILD:
            require(not keywords and len(args) in (2, 3))
            body, name = args[:2]
            require(type(body) is Function and body.code.co_name == name)
            base = args[2] if len(args) == 3 else None
            require(len(args) == 2 or type(base) is Class)
            cls = Class(base)
            scope = Script(self.c, body, (), self.depth + 1, cls.fields)
            scope.locals["__class__"] = cls
            scope.run()
            return cls
        if type(function) is Class:
            obj = Instance(function)
            cls = function
            while cls is not None and "__init__" not in cls.fields:
                cls = cls.base
            if cls is None:
                require(not args and not keywords)
            else:
                initializer = member(cls, "__init__")
                require(self.invoke(initializer, [obj, *args], keywords) is None)
            return obj
        if type(function) is Instance:
            return self.invoke(member(function.cls, "__call__"), [function, *args], keywords)
        if type(function) is Function:
            result = super().invoke(function, args, keywords)
            if not self.depth and function.code.co_kwonlyargcount:
                self.c.keyword_entry = True
            return result
        require(not keywords)
        if function in (max, min) and len(args) == 2:
            a, b = args
            self.c.number(a)
            self.c.number(b)
            return b if self.c.compare(">" if function is max else "<", b, a) else a
        if function is next and len(args) == 1:
            more, value = advance(args[0])
            require(more)
            return value
        if function is bool and len(args) == 1:
            item = args[0]
            require(type(item) in (int, bool, complex, float, str, tuple, list, dict, set))
            return bool(item)
        if function is set and not args:
            return set()
        if function is isinstance and len(args) == 2:
            obj, types = args
            if type(types) is not tuple:
                types = (types,)
            require(all(t in (*self.handler_types, int, float, str, list, dict, tuple, set, bool)
                        for t in types))
            require(type(obj) in (int, float, str, list, dict, tuple, set, bool, Slot, Raised, type(None)))
            actual = obj.kind if type(obj) is Raised else int if type(obj) is Slot else type(obj)
            return issubclass(actual, types)
        if type(function) is Method:
            obj, name = function.receiver, function.name
            if name == "items" and not args and type(obj) is dict:
                return obj.items()
            if name == "popitem" and not args and type(obj) is dict:
                if not obj:
                    raise Propagate(Raised(KeyError))
                return obj.popitem()
            if name == "add" and len(args) == 1 and type(obj) is set:
                self.c.insert(obj, args[0])
                return None
        if function is ExceptionGroup:
            require(len(args) == 2 and type(args[1]) in (tuple, list)
                    and all(type(x) is Raised and issubclass(x.kind, Exception) for x in args[1]))
        if function in self.handler_types and function is not ExceptionGroup:
            require(len(args) <= 1 and function is not StopIteration)
            message = args[0] if args and type(args[0]) in (str, Text) and function in (
                ValueError, TypeError, RuntimeError, IndexError) else None
            return Raised(function, message)
        return super().invoke(function, args)

    def extension(self, off, op, arg, value):
        stack = self.stack
        if op == "STORE_NAME" and self.depth and value == "print":
            require(type(stack[-1]) is Function)
            self.names[value] = stack.pop()
        elif op == "FORMAT_SIMPLE":
            stack.append(Text(self.c.render(stack.pop())))
        elif op == "BUILD_STRING":
            items = stack[-arg:] if arg else []
            if arg:
                del stack[-arg:]
            require(all(type(item) in (str, Text) for item in items))
            stack.append(Text([part for item in items for part in self.c.render(item)]))
        elif op == "STORE_SUBSCR" and type(stack[-2]) is list:
            key, seq, item = self.c.number(stack.pop()), stack.pop(), stack.pop()
            seq[key] = item
        elif op == "LOAD_FAST_CHECK":
            stack.append(self.read_local(value))
        elif op == "LOAD_FAST_AND_CLEAR":
            stack.append(self.locals.pop(value, _EMPTY))
        elif op == "STORE_FAST" and stack[-1] is _EMPTY:
            stack.pop()
            self.locals.pop(value, None)
        elif op == "LIST_EXTEND":
            seq = stack.pop()
            target = stack[-arg]
            require(type(target) is list and type(seq) in (list, tuple)
                    and len(seq) + len(target) <= 128)
            target.extend(seq)
        elif op == "CALL_INTRINSIC_1" and arg == 6:  # LIST_TO_TUPLE
            require(type(stack[-1]) is list)
            stack.append(tuple(stack.pop()))
        elif op == "CALL_FUNCTION_EX":
            if stack[-1] is frames._NULL:
                stack[-1] = {}
            if type(stack[-2]) is list:
                stack[-2] = tuple(stack[-2])
            return super().extension(off, op, arg, value)
        elif op == "CHECK_EG_MATCH":
            types = stack[-1] if type(stack[-1]) is tuple else (stack[-1],)
            require(ExceptionGroup not in types)
            return False
        elif op == "BUILD_SET":
            items = stack[-arg:] if arg else []
            if arg:
                del stack[-arg:]
            target = set()
            for item in items:
                self.c.insert(target, item)
            stack.append(target)
        elif op in ("SET_UPDATE", "SET_ADD"):
            item = stack.pop()
            target = stack[-arg]
            require(type(target) is set)
            if op == "SET_ADD":
                self.c.insert(target, item)
            else:
                require(type(item) in (frozenset, tuple, list)
                        and all(type(i) in (int, str) for i in item))
                target.update(item)
        elif op == "DELETE_SUBSCR" and type(stack[-2]) is list:
            key = self.c.number(stack.pop())
            del stack.pop()[key]
        elif op == "BINARY_OP" and arg == 26 and type(stack[-2]) in (str, tuple, list):
            key, seq = self.c.number(stack.pop()), stack.pop()
            if -len(seq) <= key < len(seq):
                stack.append(seq[key])
            else:
                self.route(off, Raised(IndexError, type(seq).__name__ + " index out of range"
                                       if type(seq) is not str else "string index out of range"))
        elif op == "GET_ITER":
            seq = stack.pop()
            if type(seq) is frames.Interval:
                seq = range(self.c.number(seq.start), self.c.number(seq.stop))
            require(type(seq) in (list, tuple, range, dict, type({}.items())))
            stack.append(iter(seq))
        elif op == "FOR_ITER":
            item = next(stack[-1], _EMPTY)
            if item is _EMPTY:
                self.pc = self.offsets[value]
            else:
                stack.append(item)
        elif op in ("JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT"):
            self.pc = self.offsets[value]
        elif op == "GET_YIELD_FROM_ITER":
            require(type(stack[-1]) is Pending)
        elif op == "SEND":
            require(stack.pop() is None)
            more, item = advance(stack[-1])
            stack.append(item)
            if not more:
                self.pc = self.offsets[value]
        elif op == "YIELD_VALUE":
            require(self.code.co_flags & 0x20)
            raise Yielded(stack.pop())
        elif op == "LOAD_SUPER_ATTR":
            obj, cls, builtin = stack.pop(), stack.pop(), stack.pop()
            require(builtin is super and arg & 1 and type(obj) is Instance and type(cls) is Class)
            owner = obj.cls
            while owner and owner is not cls:
                owner = owner.base
            require(owner is cls)
            stack.extend((member(cls.base, value), obj))
        elif op == "WITH_EXCEPT_START":
            leave, obj, _, _, exc = stack[-5:]
            require(type(obj) is Instance and type(exc) is Raised)
            result = self.invoke(leave, [obj, exc.kind, exc, None])
            require(result is None or type(result) is bool)
            stack.append(bool(result))
        else:
            return super().extension(off, op, arg, value)
        return True


def lower(tree, *, future=False):
    # Modules and methods cannot install implicit hooks or observe the
    # interpreter state. Generator finalization must have no visible cleanup.
    # A single print normally belongs to the scalar driver. Require an
    # actual module call using the closed keyword-only binder to retry it.
    single = False
    driver = [s for s in tree.body if not isinstance(s, (ast.FunctionDef, ast.ClassDef, ast.ImportFrom))
              and not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))]
    match driver:
        case []:
            return
        case [ast.Expr(value=ast.Call(func=ast.Name(id="print")))]:
            if not any(isinstance(s, ast.FunctionDef) and s.args.kwonlyargs for s in tree.body):
                return
            single = True
    nodes = list(walk(tree))
    if len(nodes) > 2500:
        return
    methods = {m for cls in nodes if isinstance(cls, ast.ClassDef)
               for m in cls.body if isinstance(m, ast.FunctionDef)}
    for node in nodes:
        if isinstance(node, (ast.Import, ast.AsyncFunctionDef, ast.AsyncFor, ast.AsyncWith,
                             ast.Await, ast.Lambda, ast.NamedExpr, ast.TypeAlias, ast.Nonlocal,
                             ast.DictComp)):
            return
        if isinstance(node, ast.ImportFrom):
            if not (future and node.module == "__future__" and not node.level and len(node.names) == 1
                    and node.names[0].name == "annotations" and not node.names[0].asname):
                return
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            if node.decorator_list or node.type_params or (node.name in vars(builtins) and node not in methods):
                return
            if node.name.startswith("__") and (node not in methods or node.name not in (
                    "__init__", "__enter__", "__exit__", "__call__")):
                return
            if isinstance(node, ast.ClassDef):
                if node.keywords or len(node.bases) > 1 or any(not isinstance(b, ast.Name) for b in node.bases):
                    return
                if any(not (isinstance(m, ast.FunctionDef) or isinstance(m, ast.Pass)
                            or isinstance(m, ast.Expr) and isinstance(m.value, ast.Constant))
                       for m in node.body):
                    return
            elif node.name == "__exit__":
                params = [*node.args.posonlyargs, *node.args.args]
                if len(params) < 4 and not node.args.vararg:
                    return
                # Never substitute a synthetic traceback in observable code.
                hidden = {a.arg for a in params[3:]}
                if node.args.vararg:
                    hidden.add(node.args.vararg.arg)
                if any(isinstance(x, ast.Name) and x.id in hidden for x in walk(node)):
                    return
        if isinstance(node, ast.arg) and (node.arg.startswith("__") or node.arg in vars(builtins)):
            return
        if isinstance(node, ast.Global) and any(n.startswith("__") or n in vars(builtins) for n in node.names):
            return
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load):
                if node.id.startswith("__") and node.id != "__name__" or node.id == "locals":
                    return
            elif node.id.startswith("__") or node.id in vars(builtins):
                return
        if isinstance(node, ast.ExceptHandler) and node.name and (
                node.name in vars(builtins) or node.name.startswith("__")):
            return
        if isinstance(node, ast.Attribute) and node.attr.startswith("__") and not (
                node.attr == "__init__" and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Name) and node.value.func.id == "super"):
            return
        if isinstance(node, ast.Raise) and node.cause is not None:
            return
    if any(isinstance(n, (ast.Yield, ast.YieldFrom, ast.GeneratorExp)) for n in nodes):
        if any(isinstance(n, (ast.Try, ast.TryStar, ast.With, ast.Raise)) for n in nodes):
            return
    code = compile(tree, "<native-run>", "exec", dont_inherit=True, optimize=0)
    try:
        compiler = Program()
        result = frames.compile_frames(code, frame_type=Script, compiler=compiler)
        if not single or compiler.keyword_entry:
            return result
    except (Propagate, Yielded, RuntimeError, OverflowError):
        return
