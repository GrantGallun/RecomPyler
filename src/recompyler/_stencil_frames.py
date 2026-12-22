"""Standalone stencil lowering for closed CPython 3.14 frames.

The source planner establishes closed bindings and absence of escaping
objects. This compiler consumes the ORIGINAL code objects. Scalar values
live in native slots. Classes, handlers and suspension records exist only
during compilation. A failed proof discards the entire candidate.
"""
import math
import sys

from . import _stencil_ops as st
from ._native_tree import Decline, require


def exception_entries(code):
    """Decode 3.14 code-unit offsets without importing the full IR package.

    Each unsigned field consists of six-bit groups, highest group first.
    The high bit marks the beginning of an entry and bit six continues.
    """
    data = iter(code.co_exceptiontable)

    def field(part):
        value = part & 63
        while part & 64:
            part = next(data)
            value = (value << 6) | (part & 63)
        return value

    for first in data:
        try:
            start = field(first) * 2
            end = start + field(next(data)) * 2
            target = field(next(data)) * 2
            flags = field(next(data))
        except StopIteration:
            raise Decline from None
        require(start < end <= len(code.co_code) and target < len(code.co_code))
        yield start, end, target, flags >> 1, bool(flags & 1)


class Slot(int):
    """Index of a signed integer word in the stencil frame."""


class Predicate:
    """Operands of an immediately consumed conditional branch."""

    def __init__(self, relation, left, right):
        self.relation = relation
        self.left = left
        self.right = right


class Function:
    def __init__(self, code):
        self.code = code
        self.closure = {}


class Class:
    def __init__(self, base):
        self.base = base
        self.fields = {}


class Instance:
    def __init__(self, cls):
        self.cls = cls
        self.fields = {}


class Raised:
    def __init__(self, kind, payload=None):
        self.kind = kind
        self.payload = payload


class Interval:
    def __init__(self, start, stop):
        self.start = start
        self.stop = stop


class Cursor:
    def __init__(self, compiler, interval):
        require(type(interval) is Interval)
        self.owner = None
        self.index = compiler.copy(interval.start)
        self.stop = compiler.copy(interval.stop)


class Pending:
    def __init__(self, frame):
        self.frame = frame
        self.started = False


class Method:
    def __init__(self, receiver, name):
        self.receiver = receiver
        self.name = name


_FUTURE = object()
_ANNOTATIONS = object()
_NULL = object()
_BUILD = object()
_BACK = object()
_DONE = object()
_ERRORS = (ValueError, TypeError, KeyError, LookupError, IndexError, RuntimeError,
           ArithmeticError, ZeroDivisionError, OSError, BlockingIOError, AssertionError,
           StopIteration, Exception)
_ALLOWED = {x.__name__: x for x in (*_ERRORS, ExceptionGroup, BaseException, range, len,
                                    super, next, int, float, bool, list, print)}
_FRAME_OPS = frozenset("""
LOAD_LOCALS LOAD_FROM_DICT_OR_DEREF LOAD_FROM_DICT_OR_GLOBALS SETUP_ANNOTATIONS
LOAD_BUILD_CLASS LOAD_SUPER_ATTR LOAD_SPECIAL CHECK_EG_MATCH CHECK_EXC_MATCH
POP_EXCEPT PUSH_EXC_INFO RAISE_VARARGS RERAISE WITH_EXCEPT_START CLEANUP_THROW
GET_YIELD_FROM_ITER SEND END_SEND GET_AITER GET_ANEXT GET_AWAITABLE END_ASYNC_FOR
CALL_INTRINSIC_2
""".split())


class Compiler:
    def __init__(self):
        self.rows = []
        self.words = 0
        self.constants = {}
        self.globals = {"__name__": "__main__"}
        self.output = None
        self.sites = set()
        self.budget = 4096

    def alloc(self):
        require(self.words < st.STENCIL_MAX_SLOTS)
        self.words += 1
        return Slot(self.words - 1)

    def emit(self, op, a=0, b=0, dst=0, bits=0, target=None):
        require(len(self.rows) < st.STENCIL_MAX_INSTS)
        row = [op, a * 8, b * 8, dst * 8, bits, target]
        self.rows.append(row)
        return row

    def patch(self, branch):
        branch[5] = len(self.rows)

    def slot(self, value):
        if type(value) is Slot:
            return value
        require(type(value) is int and -(1 << 63) <= value < 1 << 63)
        if value not in self.constants:
            self.constants[value] = self.alloc()
        return self.constants[value]

    def copy(self, value):
        slot = self.alloc()
        self.emit(st.ST_MOV, self.slot(value), dst=slot)
        return slot

    def binary(self, arg, x, y):
        require(arg in st._I_BINOPS)
        result = self.alloc()
        opcode = st._I_BINOPS[arg]
        # Python's remainder with a positive power of two is the low
        # bits of the dividend, including for negative signed values.
        if opcode == st.ST_IMOD and type(y) is int and 0 < y < (1 << 63) and not y & (y - 1):
            opcode, y = st.ST_IAND, y - 1
        self.emit(opcode, self.slot(x), self.slot(y), result)
        return result

    def compare(self, operation, x, y):
        if type(x) is type(y) is int:
            return {"==": x == y, "!=": x != y, "<": x < y, ">": x > y,
                    "<=": x <= y, ">=": x >= y}[operation]
        return Predicate(operation, self.slot(x), self.slot(y))

    def map_key(self, key):
        require(type(key) in (str, int))
        return key

    def lookup(self, mapping, key, *, contains=False):
        if type(key) is str:
            require(not contains and type(mapping) is dict)
            return mapping[key]
        # Small closed integer maps become a guarded chain of scalar
        # comparisons. Missing subscription keys restart with Python.
        require(type(mapping) is dict and 0 < len(mapping) <= 8)
        # The initial zero is only the default for a membership miss.
        # A matching key writes another value, so this is a mutable join
        # slot, never an immutable copy of the literal zero.
        result = self.alloc()
        self.emit(st.ST_MOV, self.slot(0), dst=result)
        exits = []
        for k, v in mapping.items():
            require(type(k) is int)
            miss = self.emit(st.ST_BR_INE, self.slot(key), self.slot(k))
            self.emit(st.ST_MOV, self.slot(1 if contains else v), dst=result)
            exits.append(self.emit(st.ST_JMP))
            self.patch(miss)
        if not contains:
            self.emit(st.ST_DEOPT)
        for jump in exits:
            self.patch(jump)
        return result

    def finish(self):
        require(self.output is not None and self.sites)
        self.emit(st.ST_RET_I64, self.slot(self.output))
        return self.finish_rows()

    def finish_rows(self):
        # Branch destinations use instruction indices. Slot addresses are bytes.
        prefix = [(st.ST_CONST_I64, 0, 0, int(slot) * 8, st._i64_bits(number), 0)
                  for number, slot in self.constants.items()]
        require(len(prefix) + len(self.rows) <= st.STENCIL_MAX_INSTS)
        for row in self.rows:
            target = row[5]
            if target is not None:
                require(0 <= target < len(self.rows))
            row[5] = 0 if target is None else target + len(prefix)
        return (), self.words, tuple(prefix + list(map(tuple, self.rows))), ()


class Frame:
    extension = None
    bound_arguments = False
    handler_types = _ERRORS

    def __init__(self, compiler, function, args, depth, namespace=None):
        code = function.code
        extra = code.co_kwonlyargcount + bool(code.co_flags & 4) + bool(code.co_flags & 8)
        require(depth <= 8 and len(code.co_code) <= st.STENCIL_MAX_CODE
                and (not extra or self.bound_arguments)
                and len(args) == code.co_argcount + extra)
        self.c = compiler
        self.code = code
        self.depth = depth
        self.ops, self.offsets, _ = st._expand_bytecode(code)
        self.handlers = ()
        if code.co_exceptiontable:
            self.handlers = tuple(exception_entries(code))
        self.names = namespace
        self.free = function.closure
        self.locals = dict(zip(code.co_varnames, args))
        self.assigned = set()
        self.active = None
        self.stack = []
        self.pc = 0
        self.loop = None
        self.mode = None
        self.suspension = None
        self.exhausted = None

    def import_op(self, op, name):
        # Only already-verified providers are available. No import, attribute
        # hook, or other user code is executed by the compiler.
        require(self.depth == 0)
        if op == "IMPORT_NAME":
            members, level = self.stack.pop(), self.stack.pop()
            require(level == 0)
            if name == "math" and name in sys.builtin_module_names:
                require(members is None or type(members) is tuple)
                self.stack.append(math)
            else:
                require(name == "__future__" and members == ("annotations",))
                self.stack.append(_FUTURE)
        elif op == "IMPORT_FROM":
            module = self.stack[-1]
            if module is math:
                require(name in st.NATIVE_MATH)
                self.stack.append(vars(math)[name])
            else:
                require(module is _FUTURE and name == "annotations")
                self.stack.append(_ANNOTATIONS)
        self.c.sites.add(op)

    def global_value(self, name):
        if name in self.c.globals:
            return self.c.globals[name]
        return _ALLOWED[name]

    def assign(self, name, value):
        require(name not in _ALLOWED)
        if type(value) in (int, Slot):
            if name not in self.assigned:
                self.locals[name] = self.c.copy(value)
                self.assigned.add(name)
            else:
                require(type(self.locals[name]) is Slot)
                # A paired store (for example a swap) can still have
                # the old value live on the operand stack.
                target = self.locals[name]
                for i, operand in enumerate(self.stack):
                    if operand is target:
                        self.stack[i] = self.c.copy(operand)
                self.c.emit(st.ST_MOV, self.c.slot(value), dst=target)
        else:
            require(name not in self.assigned)
            self.locals[name] = value

    def invoke(self, function, args):
        if type(function) is Function:
            frame = type(self)(self.c, function, args, self.depth + 1)
            if function.code.co_flags & (0x20 | 0x80 | 0x200):
                return Pending(frame)
            return frame.run()
        if function is _BUILD:
            require(len(args) == 2 or len(args) == 3 and args[2] is list)
            body, name = args[:2]
            require(type(body) is Function and body.code.co_name == name)
            cls = Class(args[2] if len(args) == 3 else None)
            frame = type(self)(self.c, body, (), self.depth + 1, cls.fields)
            frame.locals["__class__"] = cls
            frame.run()
            return cls
        if type(function) is Class:
            obj = Instance(function)
            if function.base is list:
                require(not args and "__init__" not in function.fields)
                obj.length = self.c.copy(0)
            else:
                require(self.invoke(function.fields["__init__"], [obj, *args]) is None)
            return obj
        if type(function) is Method:
            obj, name = function.receiver, function.name
            if type(obj) is Pending:
                return self.drive(obj, name, args)
            require(type(obj) is Instance and obj.cls.base is list)
            if name == "append" and len(args) == 1:
                self.c.slot(args[0])
                self.c.emit(st.ST_IADD, obj.length, self.c.slot(1), obj.length)
                return None
            require(name == "__len__" and not args)
            return self.c.copy(obj.length)
        if function is print:
            require(not self.depth and len(args) == 1 and self.c.output is None)
            self.c.output = self.c.slot(args[0])
            return None
        if function is range:
            require(1 <= len(args) <= 2)
            # Construction checks __index__ even if nobody iterates.
            require(all(type(arg) in (int, bool, Slot) for arg in args))
            return Interval(0 if len(args) == 1 else args[0], args[-1])
        if function is len:
            require(len(args) == 1 and type(args[0]) is dict)
            return len(args[0])
        if function is next:
            require(len(args) == 1 and type(args[0]) is Pending)
            return self.first(args[0])
        if function is ExceptionGroup:
            require(len(args) == 2 and type(args[0]) is str and type(args[1]) in (list, tuple)
                    and args[1] and all(type(x) is Raised for x in args[1]))
            return Raised(ExceptionGroup, tuple(args[1]))
        if function in _ERRORS:
            require(len(args) <= 1)
            return Raised(function)
        raise Decline

    def attribute(self, obj, name, method):
        if type(obj) is Class:
            if name == "__annotations__" and name not in obj.fields:
                obj.fields[name] = self.invoke(obj.fields["__annotate_func__"], [1])
            return obj.fields[name], _NULL
        if type(obj) is Instance:
            if name in obj.fields:
                return obj.fields[name], _NULL
            if name in obj.cls.fields:
                require(method)
                return obj.cls.fields[name], obj
            require(method and obj.cls.base is list)
            return Method(obj, name), _NULL
        if type(obj) is Pending and method:
            return Method(obj, name), _NULL
        if type(obj) is Raised and obj.kind is StopIteration and name == "value":
            return obj.payload, _NULL
        raise Decline


    def route(self, off, exc):
        """Apply the innermost zero-cost exception table entry."""
        require(type(exc) is Raised)
        for start, end, target, depth, lasti in self.handlers:
            if start <= off < end:
                require(depth <= len(self.stack))
                del self.stack[depth:]
                if lasti:
                    self.stack.append(off)
                self.stack.append(exc)
                self.pc = self.offsets[target]
                return
        raise Decline

    def handle(self, off, op, arg):
        stack = self.stack
        if op == "RAISE_VARARGS":
            require(arg == 1)
            exc = stack.pop()
            if exc in _ERRORS:
                exc = Raised(exc)
            self.route(off, exc)
        elif op == "PUSH_EXC_INFO":
            exc = stack.pop()
            require(type(exc) is Raised)
            stack.extend((self.active, exc))
            self.active = exc
        elif op == "POP_EXCEPT":
            self.active = stack.pop()
            require(self.active is None or type(self.active) is Raised)
        elif op == "RERAISE":
            exc = stack.pop()
            require(not arg or type(stack[-arg]) is int)
            self.route(off, exc)
        elif op in ("CHECK_EXC_MATCH", "CHECK_EG_MATCH"):
            kind = stack.pop()
            types = kind if type(kind) is tuple else (kind,)
            require(types and all(t in self.handler_types or t is BaseException for t in types))
            exc = stack[-1]
            if op == "CHECK_EXC_MATCH":
                stack.append(issubclass(exc.kind, kind))
                return
            stack.pop()
            leaves = () if exc is None else exc.payload if exc.kind is ExceptionGroup else (exc,)
            require(all(item.kind is not ExceptionGroup for item in leaves))
            for matched in (False, True):
                subset = tuple(e for e in leaves if issubclass(e.kind, kind) == matched)
                stack.append(Raised(ExceptionGroup, subset) if subset else None)
        elif op == "CALL_INTRINSIC_2":
            require(arg == 1)  # PREP_RERAISE_STAR
            unhandled = stack.pop()
            original = stack.pop()
            require(type(original) is Raised and type(unhandled) is list
                    and all(item is None for item in unhandled))
            stack.append(None)
        elif op == "WITH_EXCEPT_START":
            leave, obj, _, _, exc = stack[-5:]
            require(type(obj) is Instance and type(exc) is Raised)
            suppressed = self.invoke(leave, [obj, exc.kind, exc, None])
            require(suppressed is False or suppressed is None)
            stack.append(False)
        else:
            raise Decline

    def branch(self, test, target, positive):
        if type(test) is bool:
            if test == positive:
                self.pc = self.offsets[target]
            return
        # Specialize each branch to its own handler and stack state. Both
        # paths must rejoin at the same loop header with the same live slots.
        require(self.loop is not None)
        if type(test) is not Predicate:
            test = Predicate("!=", self.c.slot(test), self.c.slot(0))
        opcode = (st._I_CMP if positive else st._I_CMP_NEG)[test.relation]
        edge = self.c.emit(opcode, test.left, test.right)
        saved = self.stack[:], self.locals.copy(), self.assigned.copy(), self.active
        require(self.run() is _BACK)
        self.c.patch(edge)
        self.stack[:], self.locals, self.assigned, self.active = saved
        self.pc = self.offsets[target]

    def backedge(self, target):
        require(self.loop is not None)
        offset, start, bindings, height = self.loop
        require(target == offset and len(self.stack) == height and self.active is None)
        # The empty path and every backedge agree on all pre-loop bindings.
        require(all(self.locals.get(k) is v for k, v in bindings.items()))
        self.c.emit(st.ST_POLL_BREAKER)
        self.c.emit(st.ST_JMP, target=start)
        return _BACK

    def delegate(self, pending, mode="delegate"):
        require(not pending.started)
        pending.started = True
        frame = pending.frame
        require(frame.code.co_flags & (0x200 if mode == "async" else 0x20))
        frame.mode = mode
        cursor = frame.run()
        require(type(cursor) is Cursor)
        cursor.owner = frame
        return cursor

    def first(self, pending):
        cursor = self.delegate(pending, "first")
        item = self.c.alloc()
        empty = self.c.emit(st.ST_RANGE_NEXT, cursor.index, cursor.stop, item)
        ready = self.c.emit(st.ST_JMP)
        self.c.patch(empty)
        self.c.emit(st.ST_DEOPT)
        self.c.patch(ready)
        return item

    def drive(self, pending, name, args):
        frame = pending.frame
        if name == "send":
            require(not pending.started and args == [None] and frame.code.co_flags & 0x80)
            pending.started = True
            return Raised(StopIteration, frame.run())
        require(name == "close" and not args and pending.started and frame.mode == "first")
        require(frame.suspension is not None)
        # The resumable stack retains the last sent value under the exception.
        frame.stack.append(None)
        frame.route(frame.suspension, Raised(GeneratorExit))
        require(frame.run() is _DONE)
        frame.suspension = None
        return None

    def send(self, off, target):
        # Keep the receiver on the stack until END_SEND. The success edge
        # of a delegated range goes straight to its consuming loop.
        require(self.stack.pop() is None)
        receiver = self.stack[-1]
        if type(receiver) is Cursor:
            require(self.mode in ("delegate", "first"))
            tail = [(at, name, val) for at, name, _, val in self.ops[self.pc:]
                    if name != "NOP"]
            require(tail[0][1] == "YIELD_VALUE" and
                    tail[1][1:] == ("JUMP_BACKWARD_NO_INTERRUPT", off))
            self.suspension = tail[0][0]
            self.pc = self.offsets[target]
            return receiver
        if type(receiver) is Pending:
            require(not receiver.started and receiver.frame.code.co_flags & 0x80)
            receiver.started = True
            result = receiver.frame.run()
        else:
            require(type(receiver) is tuple and receiver[0] is _DONE)
            result = receiver[1]
        self.pc = self.offsets[target]
        self.stack.append(result)

    def transform(self, item):
        # One asynchronous yield per source item. Verify its continuation
        # leads straight to the same FOR_ITER before fusing the loops.
        self.stack.append(item)
        result = self.run()
        require(type(result) in (int, Slot))
        tail = [(name, val) for _, name, _, val in self.ops[self.pc:] if name != "NOP"]
        require(tail[0][0] == "POP_TOP" and tail[1] == ("JUMP_BACKWARD", self.suspension))
        self.pc = self.offsets[self.exhausted]
        return result

    def iterate(self, off, target, cursor, *, asynchronous=False):
        require(self.loop is None and self.depth and type(cursor) is Cursor)
        start = len(self.c.rows)
        item = self.c.alloc()
        exit_edge = self.c.emit(st.ST_RANGE_NEXT, cursor.index, cursor.stop, item)
        before = self.stack[:], self.locals.copy(), self.assigned.copy()
        self.loop = off, start, before[1], len(self.stack)
        if asynchronous:
            self.stack.append((_DONE, cursor.owner.transform(item)))
        else:
            self.stack.append(item)
        require(self.run() is _BACK)
        self.stack[:], self.locals, self.assigned = before
        self.loop = None
        self.c.patch(exit_edge)
        if cursor.owner is not None:
            if not asynchronous:
                cursor.owner.stack.append(None)
            require(cursor.owner.run() is None)
        if asynchronous:
            self.stack.append(Raised(StopAsyncIteration))
        self.pc = self.offsets[target]

    def run(self):
        stack, c = self.stack, self.c
        while self.pc < len(self.ops):
            c.budget -= 1
            require(c.budget >= 0)
            off, op, arg, value = self.ops[self.pc]
            self.pc += 1
            if op == "NOP":
                continue
            if stack and type(stack[-1]) is Predicate and op not in ("POP_JUMP_IF_TRUE", "POP_JUMP_IF_FALSE"):
                raise Decline
            if op in _FRAME_OPS:
                c.sites.add(op)
            if self.extension and self.extension(off, op, arg, value):
                c.sites.add(op)
                continue
            if op == "LOAD_CONST":
                stack.append(value)
            elif op == "LOAD_FAST":
                stack.append(self.locals[value])
            elif op == "STORE_FAST":
                self.assign(value, stack.pop())
            elif op == "LOAD_GLOBAL":
                stack.append(self.global_value(value))
                if arg & 1:
                    stack.append(_NULL)
            elif op in ("IMPORT_NAME", "IMPORT_FROM"):
                self.import_op(op, value)
            elif op == "LOAD_NAME":
                stack.append(self.names[value] if value in self.names else self.global_value(value))
            elif op == "STORE_NAME":
                require(value not in _ALLOWED)
                self.names[value] = stack.pop()
            elif op == "DELETE_NAME":
                del self.names[value]
            elif op == "LOAD_LOCALS":
                require(self.names is not None)
                stack.append(self.names)
            elif op == "SETUP_ANNOTATIONS":
                self.names.setdefault("__annotations__", {})
            elif op == "STORE_DEREF":
                require(self.names is not None and value == "__classdict__")
                self.locals[value] = stack.pop()
            elif op == "LOAD_DEREF":
                stack.append(self.free[value] if value in self.free else self.locals[value])
            elif op in ("LOAD_FROM_DICT_OR_GLOBALS", "LOAD_FROM_DICT_OR_DEREF"):
                namespace = stack.pop()
                require(type(namespace) is dict)
                if value in namespace:
                    stack.append(namespace[value])
                elif op == "LOAD_FROM_DICT_OR_DEREF":
                    stack.append(self.free[value])
                else:
                    stack.append(self.global_value(value))
            elif op == "PUSH_NULL":
                stack.append(_NULL)
            elif op in ("POP_TOP", "POP_ITER"):
                stack.pop()
            elif op == "SWAP":
                stack[-arg], stack[-1] = stack[-1], stack[-arg]
            elif op == "COPY":
                stack.append(stack[-arg])
            elif op == "MAKE_FUNCTION":
                stack.append(Function(stack.pop()))
            elif op == "SET_FUNCTION_ATTRIBUTE":
                require(arg == 8)
                fn = stack.pop()
                cells = stack.pop()
                require(len(fn.code.co_freevars) == len(cells))
                fn.closure = dict(zip(fn.code.co_freevars, cells))
                stack.append(fn)
            elif op == "LOAD_BUILD_CLASS":
                stack.append(_BUILD)
            elif op == "LOAD_SUPER_ATTR":
                obj, cls, builtin = stack.pop(), stack.pop(), stack.pop()
                require(builtin is super and type(obj) is Instance and obj.cls is cls
                        and cls.base is list and arg & 1)
                stack.extend((Method(obj, value), _NULL))
            elif op == "LOAD_SPECIAL":
                obj = stack.pop()
                require(type(obj) is Instance and arg in (0, 1))
                name = ("__enter__", "__exit__")[arg]
                stack.extend((obj.cls.fields[name], obj))
            elif op == "LOAD_ATTR":
                attr, receiver = self.attribute(stack.pop(), value, arg & 1)
                stack.append(attr)
                if arg & 1:
                    stack.append(receiver)
            elif op == "STORE_ATTR":
                obj = stack.pop()
                require(type(obj) is Instance and self.code.co_name == "__init__")
                obj.fields[value] = stack.pop()
            elif op in ("BUILD_TUPLE", "BUILD_LIST", "BUILD_MAP"):
                size = arg * (2 if op == "BUILD_MAP" else 1)
                items = stack[len(stack) - size:]
                del stack[len(stack) - size:]
                if op == "BUILD_MAP":
                    stack.append({c.map_key(key): c.copy(item) if type(item) is Slot else item
                                  for key, item in zip(items[::2], items[1::2])})
                else:
                    stack.append(tuple(items) if op == "BUILD_TUPLE" else items)
            elif op == "LIST_APPEND":
                item = stack.pop()
                require(type(stack[-arg]) is list)
                stack[-arg].append(item)
            elif op == "STORE_SUBSCR":
                key, mapping, val = stack.pop(), stack.pop(), stack.pop()
                require(type(key) is str and type(mapping) is dict and self.loop is None and
                        (self.names is not None or self.code.co_name == "__annotate__"))
                mapping[key] = val
            elif op == "BINARY_OP":
                y, x = stack.pop(), stack.pop()
                stack.append(c.lookup(x, y) if arg == 26 else c.binary(arg, x, y))
            elif op == "IS_OP":
                y, x = stack.pop(), stack.pop()
                require(type(x) is type(y) is type)
                stack.append((x is y) != bool(arg))
            elif op == "COMPARE_OP":
                y, x = stack.pop(), stack.pop()
                stack.append(c.compare(value, x, y))
            elif op == "CONTAINS_OP":
                mapping, key = stack.pop(), stack.pop()
                hit = c.lookup(mapping, key, contains=True)
                if type(hit) is bool:
                    stack.append(hit != bool(arg))
                else:
                    stack.append(Predicate("==" if arg else "!=", hit, c.slot(0)))
            elif op == "CALL":
                args = stack[len(stack) - arg:]
                del stack[len(stack) - arg:]
                receiver, function = stack.pop(), stack.pop()
                if receiver is not _NULL:
                    args.insert(0, receiver)
                result = self.invoke(function, args)
                if type(result) is Raised and result.kind is StopIteration and type(function) is Method:
                    self.route(off, result)
                else:
                    stack.append(result)
            elif op == "RETURN_VALUE":
                require(len(stack) == 1 and self.loop is None)
                return stack.pop()
            elif op == "GET_ITER":
                seq = stack.pop()
                if type(seq) is Pending:
                    stack.append(self.delegate(seq))
                else:
                    stack.append(Cursor(c, seq))
            elif op == "RETURN_GENERATOR":
                require(not stack)
                stack.append(None)
            elif op == "GET_YIELD_FROM_ITER":
                stack.append(Cursor(c, stack.pop()))
            elif op == "SEND":
                cursor = self.send(off, value)
                if cursor is not None:
                    return cursor
            elif op == "END_SEND":
                result = stack.pop()
                receiver = stack.pop()
                require(type(receiver) in (Cursor, Pending) or
                        type(receiver) is tuple and receiver[0] is _DONE)
                stack.append(result)
            elif op == "CLEANUP_THROW":
                # A range has no close hook. Only the generator exit path
                # with CPython's implicit PEP 479 epilogue is removable.
                require(self.mode == "first" and len(stack) == 3
                        and type(stack[0]) is Cursor and stack[-1].kind is GeneratorExit)
                require(all(name in ("NOP", "JUMP_BACKWARD_NO_INTERRUPT", "CALL_INTRINSIC_1", "RERAISE")
                            for _, name, _, _ in self.ops[self.pc:]))
                return _DONE
            elif op == "GET_AWAITABLE":
                require(arg == 0 and type(stack[-1]) is Pending and stack[-1].frame.code.co_flags & 0x80)
            elif op == "GET_AITER":
                stack.append(self.delegate(stack.pop(), "async"))
            elif op == "GET_ANEXT":
                require(type(stack[-1]) is Cursor and stack[-1].owner is not None)
                target = next((t for a, b, t, _, _ in self.handlers if a <= off < b), None)
                require(target is not None and self.ops[self.offsets[target]][1] == "END_ASYNC_FOR")
                self.iterate(off, target, stack[-1], asynchronous=True)
            elif op == "END_ASYNC_FOR":
                require(stack.pop().kind is StopAsyncIteration and type(stack.pop()) is Cursor)
            elif op == "CALL_INTRINSIC_1":
                require(arg == 4 and self.mode == "async")  # ASYNC_GEN_WRAP
            elif op == "YIELD_VALUE":
                require(self.mode == "async" and self.ops[self.pc-2][1:3] == ("CALL_INTRINSIC_1", 4))
                return stack.pop()
            elif op == "FOR_ITER":
                if self.mode == "async":
                    require(self.suspension is None)
                    self.suspension, self.exhausted = off, value
                    return stack[-1]
                self.iterate(off, value, stack[-1])
            elif op == "JUMP_BACKWARD":
                return self.backedge(value)
            elif op == "JUMP_FORWARD":
                self.pc = self.offsets[value]
            elif op in ("POP_JUMP_IF_FALSE", "POP_JUMP_IF_TRUE"):
                self.branch(stack.pop(), value, op == "POP_JUMP_IF_TRUE")
            elif op in ("POP_JUMP_IF_NONE", "POP_JUMP_IF_NOT_NONE"):
                self.branch(stack.pop() is None, value, op == "POP_JUMP_IF_NONE")
            elif op in ("RAISE_VARARGS", "RERAISE", "PUSH_EXC_INFO", "POP_EXCEPT",
                        "CHECK_EXC_MATCH", "CHECK_EG_MATCH", "CALL_INTRINSIC_2", "WITH_EXCEPT_START"):
                self.handle(off, op, arg)
            else:
                raise Decline
        raise Decline


def bind_imports(code):
    """Compile the leading math import instructions into the inline namespace."""
    compiler = Compiler()
    namespace = {}
    frame = Frame(compiler, Function(code), (), 0, namespace)
    try:
        for _, op, _, name in frame.ops:
            if op == "NOP":
                continue
            if op == "LOAD_CONST" and (name is None or type(name) is tuple or name == 0):
                frame.stack.append(name)
            elif op in ("IMPORT_NAME", "IMPORT_FROM"):
                frame.import_op(op, name)
            elif op == "STORE_NAME":
                require(name not in namespace)
                namespace[name] = frame.stack.pop()
            elif op == "POP_TOP":
                require(frame.stack.pop() is math)
            else:
                break
    except (Decline, IndexError, KeyError):
        return
    if namespace and not frame.stack:
        return namespace, compiler.sites


def compile_frames(code, *, frame_type=Frame, compiler=None):
    """Return a native spec and the source instruction families consumed."""
    compiler = compiler or Compiler()
    try:
        module = frame_type(compiler, Function(code), (), 0, compiler.globals)
        require(module.run() is None)
        return compiler.finish(), compiler.sites
    except (Decline, KeyError, IndexError, TypeError, AttributeError, RecursionError):
        # Unsupported stack shapes must not escape planning or leave a
        # partially compiled body in a later attempt.
        return
