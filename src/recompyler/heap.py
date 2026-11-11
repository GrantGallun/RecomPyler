"""Lift a function and everything it calls into one compiled region with its own heap.

``lift_region(fn)`` compiles ``fn`` together with the functions, methods and
constructors it reaches. Inside the region every object lives in one preallocated
array of 8-byte slots, seen both as float64 (``F``) and as int64 (``I``):

* an object is the index of its first slot (its handle), and attribute k is a fixed
  offset from it;
* ``None`` is -1, and ``is`` compares handles;
* a list is an object too: length, capacity and the handle of its items.

Because a handle is a plain integer, Numba cannot tell objects apart, so this module
does its own type inference over the Python source: one type per variable, attribute
and list, widened until nothing changes. The types then drive code generation.

Results are exact or the call is handed back to Python. Where Python would raise
(an attribute of None, an index out of range, a division by zero, an int too large
for 64 bits), compiled code sets a flag and returns at once, and the original
function runs from the untouched arguments. Objects passed in are copied into the
heap before the call; afterwards the attributes and lists the region may have
changed are written back, and objects it made are turned into Python objects.

A number that may be an int at one time and a float at another (``total = 0`` then
``total += x``) is held as a float plus a flag that says whether Python would hold
an int, so its type on the way out is right.
"""

import array
import ast
import builtins
import functools
import hashlib
import importlib.util
import inspect
import itertools
import math
from pathlib import Path
import random
import re
import struct
import sys
import textwrap
import types as pytypes
from types import FunctionType, MethodType

from . import flow as _flow
from .lift import (INT_MAX, INT_MIN, MATH, MATH_CONSTANTS, TRANSCENDENTAL, Unsupported, _check_flow, _init_fields,
                   _cache_dir, _local_names, _math_agrees, _record_problem, _runtime_key, _start_numba, _unwrap,
                   _target_names, _write_once)

try:
    from . import _heap as _native
except ImportError:
    _native = None

# Ints up to this size are exact as floats.
EXACT = 2 ** 53
MAX_SIGNATURES = 8
MAX_SPECIALIZATIONS = 6
START_SLOTS = 1 << 16
# Copy objects with the C loader when it is built; tests turn it off to check both.
NATIVE = True
MAX_SLOTS = 1 << 27
# Compiled recursion stops here at the latest; deeper calls go back to Python.
MAX_DEPTH = 3000

INT, FLOAT, BOOL, NONE, MIXED, BOTTOM = "i", "f", "b", "n", "m", "?"
NUMBERS = (INT, FLOAT, BOOL, MIXED)
# numpy scalars: np.float64, np.int64 and np.bool_, as read from arrays. Each is held
# as the Python number it equals; a "q" kind may be either the Python or the numpy
# type, with a flag (a second value) that says numpy. Arithmetic is the same on both
# as long as it stays exact (anything else hands the call back), so the types only
# matter for what reaches Python.
NPF, NPI, NPB, NPFQ, NPIQ, NPBQ = "F", "I", "B", "Fq", "Iq", "Bq"
_NP_BASE = {NPF: FLOAT, NPI: INT, NPB: BOOL, NPFQ: FLOAT, NPIQ: INT, NPBQ: BOOL}
_NP_DEFINITE = {FLOAT: NPF, INT: NPI, BOOL: NPB}
_NP_MAYBE = {FLOAT: NPFQ, INT: NPIQ, BOOL: NPBQ}


class OptT:
    """A number of type ``base``, or None: its codes and a flag that it is there."""

    def __init__(self, base):
        self.base = base

    def __eq__(self, other):
        return isinstance(other, OptT) and other.base == self.base

    __hash__ = None


class _Cell:
    """The item type shared by every expression that may hold one list."""

    def __init__(self):
        self.parent, self.elem, self.mutated = None, BOTTOM, False


def _find(cell):
    while cell.parent is not None:
        cell = cell.parent
    return cell


class ListT:
    def __init__(self, cell=None):
        self.cell = cell or _Cell()

    def __eq__(self, other):
        return isinstance(other, ListT) and _find(self.cell) is _find(other.cell)

    __hash__ = None

    @property
    def elem(self):
        return _find(self.cell).elem


def _root(cls):
    """The top of ``cls``'s family: its highest base class other than ``object``.
    Classes of one family share a layout, so one variable can hold any of them."""
    return [klass for klass in cls.__mro__ if klass is not object][-1]


class ArrT(ListT):
    """An array.array('B'): a list of ints from 0 to 255."""

    def __init__(self, cell=None):
        super().__init__(cell)
        if cell is None:
            self.cell.elem = INT


class ObjT:
    """An object of one family (``cls``, the root), of one of ``classes``."""

    def __init__(self, cls, nullable=False, classes=None):
        self.cls = _root(cls)
        self.classes = frozenset(classes) if classes is not None else frozenset((cls,))
        self.nullable = nullable

    def __eq__(self, other):
        return isinstance(other, ObjT) and other.nullable == self.nullable and other.classes == self.classes

    __hash__ = None


class TupT:
    """A tuple: its items' values, and with ``nullable`` a flag that it is not None.
    In the heap a tuple is a block of its items, referred to by handle."""

    def __init__(self, items, nullable=False):
        self.items = tuple(items)
        self.nullable = nullable

    def __eq__(self, other):
        return isinstance(other, TupT) and len(other.items) == len(self.items) and all(
            a == b for a, b in zip(self.items, other.items)) and other.nullable == self.nullable

    __hash__ = None


class NdT:
    """A numpy array of one dtype ("float64", "int64" or "bool") and number of
    dimensions: the handle of a block [address, shape..., strides in elements...,
    handle of the loaded array] (recompyler._nd). ``writable`` mirrors its flag."""

    nullable = False

    def __init__(self, dtype, ndim, writable=True):
        self.dtype, self.ndim, self.writable = dtype, ndim, writable

    def __eq__(self, other):
        return isinstance(other, NdT) and (other.dtype, other.ndim, other.writable) == (
            self.dtype, self.ndim, self.writable)

    __hash__ = None


def _np_flag(kind, codes):
    """The code of the flag that a number of ``kind`` is a numpy scalar."""
    if kind in (NPF, NPI, NPB):
        return "True"
    if kind in (NPFQ, NPIQ, NPBQ):
        return codes[1]
    return "False"


def _is_np(kind):
    return isinstance(kind, str) and kind in _NP_BASE


def _is_ndarray(value):
    """True for a numpy array, without importing numpy."""
    kind = type(value)
    return kind.__name__ == "ndarray" and kind.__module__ == "numpy"


class RngT:
    """A random.Random generator: the handle of its block of state in the heap
    (recompyler._rng). Its methods run compiled; nothing else may be done with it."""

    nullable = False

    def __eq__(self, other):
        return isinstance(other, RngT)

    __hash__ = None


def _same(a, b):
    return a == b if type(a) is type(b) else False


def _object_problem(cls):
    """Why instances of ``cls`` cannot be objects in a region's heap, or None. Unlike
    a record, an object may define its own truth or length: truth tests and len()
    call those methods in compiled code."""
    problem = _record_problem(cls)
    if problem is None or not problem.endswith("defines its own truth or length"):
        return problem
    from .lift import _ATTRIBUTE_HOOKS

    for klass in cls.__mro__[:-1]:
        if klass.__module__ == "builtins":
            return f"'{cls.__name__}' subclasses a built-in type"
        if any(hook in vars(klass) for hook in _ATTRIBUTE_HOOKS):
            return f"'{cls.__name__}' customises attribute access"
    return None


def _describe(kind, seen=None):
    if isinstance(kind, str):
        return {INT: "int", FLOAT: "float", BOOL: "bool", NONE: "None", MIXED: "int-or-float", BOTTOM: "nothing",
                NPF: "np.float64", NPI: "np.int64", NPB: "np.bool_", NPFQ: "float-or-np.float64",
                NPIQ: "int-or-np.int64", NPBQ: "bool-or-np.bool_"}[kind]
    if isinstance(kind, NdT):
        return f"ndarray[{kind.dtype}, {kind.ndim}d{'' if kind.writable else ', read-only'}]"
    if isinstance(kind, OptT):
        return _describe(kind.base) + "-or-None"
    if isinstance(kind, ObjT):
        return "|".join(sorted(cls.__name__ for cls in kind.classes)) + ("-or-None" if kind.nullable else "")
    if isinstance(kind, TupT):
        return "(" + ", ".join(_describe(item, seen) for item in kind.items) + ")" + ("-or-None" if kind.nullable else "")
    if isinstance(kind, ArrT):
        return "array('B')"
    if isinstance(kind, RngT):
        return "random.Random"
    seen = seen or set()
    cell = _find(kind.cell)
    if id(cell) in seen:
        return "list[...]"
    return f"list[{_describe(cell.elem, seen | {id(cell)})}]"


def _width(kind):
    """Machine values that hold a value of ``kind`` in generated code."""
    if kind == MIXED or kind in (NPFQ, NPIQ, NPBQ):
        return 2
    if isinstance(kind, OptT):
        return _width(kind.base) + 1
    if isinstance(kind, TupT):
        return sum(map(_width, kind.items)) + kind.nullable
    return 1


def _slots(kind):
    """Heap slots that hold a value of ``kind``; a tuple is a handle to its block."""
    if isinstance(kind, OptT):
        return _slots(kind.base) + 1
    return 2 if kind == MIXED or kind in (NPFQ, NPIQ, NPBQ) else 1


def _dummy(kind):
    """Values of the right machine types for a result that will be thrown away."""
    if kind in (FLOAT, NPF):
        return ["0.0"]
    if kind in (BOOL, NPB):
        return ["False"]
    if kind in (MIXED, NPFQ):
        return ["0.0", "False"]
    if kind == NPIQ:
        return ["0", "False"]
    if kind == NPBQ:
        return ["False", "False"]
    if isinstance(kind, OptT):
        return _dummy(kind.base) + ["False"]
    if kind in (INT, BOTTOM, NPI):
        return ["0"]
    if isinstance(kind, TupT):
        return [code for item in kind.items for code in _dummy(item)] + (["False"] if kind.nullable else [])
    return ["-1"]


_LITERAL = re.compile(r"True|False|-?\d+(\.\d+)?")


def _literal_truth(code):
    """The truth of a test made only of True, False, numbers, not, and, or; else None."""
    try:
        tree = ast.parse(code, mode="eval")
    except SyntaxError:
        return None
    if not all(isinstance(item, (ast.Expression, ast.Constant, ast.UnaryOp, ast.Not, ast.BoolOp, ast.And, ast.Or))
               for item in ast.walk(tree)):
        return None
    return bool(eval(compile(tree, "<test>", "eval"), {"__builtins__": {}}))


def _is_literal_int(code):
    return code.lstrip("-").isdigit()


def _terminates(statements):
    """True if control cannot run off the end of ``statements``."""
    if not statements:
        return False
    last = statements[-1]
    if isinstance(last, (ast.Return, ast.Raise)):
        return True
    if isinstance(last, ast.If):
        return _terminates(last.body) and _terminates(last.orelse)
    if isinstance(last, ast.Try) and not last.handlers:
        return _terminates(last.body) or _terminates(last.finalbody)
    if isinstance(last, ast.While):
        endless = isinstance(last.test, ast.Constant) and bool(last.test.value)
        return endless and not any(isinstance(item, ast.Break) for item in ast.walk(last))
    return False


class _Function:
    """One Python function in the region, and the types of its variables."""

    def __init__(self, program, fn, owner=None):
        self.fn, self.owner = fn, owner
        code = fn.__code__
        # A coroutine function (async def) is allowed: awaited at once inside the
        # region, a call of one that never suspends is just a call.
        self.coroutine = bool(code.co_flags & 0x80)
        # The class a method that calls super() is defined in (its __class__ cell).
        self.defining = _defining_class(fn)
        if (fn.__closure__ and self.defining is None) or code.co_kwonlyargcount or code.co_flags & 0x22C:
            raise Unsupported(f"'{fn.__qualname__}' has a closure, keyword-only arguments, *args or is a generator")
        try:
            tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
        except (OSError, TypeError, SyntaxError) as exc:
            raise Unsupported(f"no source for '{fn.__qualname__}'") from exc
        node = tree.body[0]
        expected = ast.AsyncFunctionDef if self.coroutine else ast.FunctionDef
        if not isinstance(node, expected) or node.decorator_list or node.name != fn.__name__:
            raise Unsupported(f"'{fn.__qualname__}' is decorated or not a plain def")
        self.node = node
        self.params = [arg.arg for arg in node.args.posonlyargs + node.args.args]
        self.locals = _local_names(node) | set(self.params) | _rename_comprehensions(node, fn)
        for item in ast.walk(node):
            if isinstance(item, (ast.Global, ast.Nonlocal, ast.Lambda, ast.FunctionDef, ast.ClassDef,
                                 ast.AsyncFunctionDef)) and item is not node:
                raise Unsupported(f"'{fn.__qualname__}' declares globals or defines functions inside itself")
            if isinstance(item, (ast.AsyncFor, ast.AsyncWith, ast.Yield, ast.YieldFrom)):
                raise Unsupported(f"'{fn.__qualname__}' uses async for, async with or yield")
        # Locals that may be read unbound are held with a flag that they are bound
        # (u_name), checked at those reads only: Python raises there, so the call
        # goes back to Python. A function may return None on some paths.
        flow = _flow.analyse(node, self.params, self.locals)
        self.unbound, self.flagged = flow.unbound, flow.names
        self.falls_through = not _terminates(node.body) and flow.falls_through
        self.vars, self.ret = {}, BOTTOM
        # The codes every return gives, when they are all the same constant.
        self.constant = None
        self.name = f"f{len(program.functions)}_{fn.__name__}"
        self.recursive = False
        self.source = ""


class _Program:
    """A region compiled for one set of argument types."""

    def __init__(self, entry):
        self.entry_fn = entry
        self.functions, self.order, self.changed = {}, [], False
        # Int-or-float as plain floats (floats_unseen), and whether any arithmetic is.
        self.fast_mixed = self.saw_mixed = False
        # Class -> {attribute: type}, in slot order; and the attributes code assigns
        # outside the constructor, which have to be written back.
        self.fields, self.written = {}, set()
        # Per concrete class, the attributes its __init__ sets; per family root, its
        # classes in tag order. Objects a region reads from module globals sit in
        # fixed heap slots 0, 1, ... as (namespace, name, type).
        self.class_fields, self.members = {}, {}
        # Family root -> the root it was merged into.
        self.alias = {}
        self.global_objects, self.global_index = [], {}
        self.guards, self.calls = {}, {}
        self.broken = False
        self.entry = self.function(entry)

    def guard(self, *parts):
        """Something the compiled code assumes, checked before every call."""
        self.guards[tuple(part if isinstance(part, str) else id(part) for part in parts)] = parts

    # Types

    def join(self, a, b):
        if a == BOTTOM:
            return b
        if b == BOTTOM:
            return a
        if isinstance(a, str) and isinstance(b, str):
            if a == b:
                return a
            if {a, b} <= {INT, FLOAT, MIXED}:
                return MIXED
            if NONE in (a, b) and {a, b} - {NONE} <= set(NUMBERS):
                return OptT(b if a == NONE else a)
            if (a in _NP_BASE or b in _NP_BASE) and _NP_BASE.get(a, a) == _NP_BASE.get(b, b):
                # A Python number and a numpy scalar of the same kind.
                return _NP_MAYBE[_NP_BASE.get(a, a)]
        elif isinstance(a, OptT) or isinstance(b, OptT):
            if NONE in (a, b):
                return a if b == NONE else b
            base = self.join(a.base if isinstance(a, OptT) else a, b.base if isinstance(b, OptT) else b)
            if base in NUMBERS:
                return OptT(base)
        elif isinstance(a, TupT) or isinstance(b, TupT):
            if a == NONE:
                return TupT(b.items, True)
            if b == NONE:
                return TupT(a.items, True)
            if isinstance(a, TupT) and isinstance(b, TupT) and len(a.items) == len(b.items):
                return TupT((self.join(x, y) for x, y in zip(a.items, b.items)), a.nullable or b.nullable)
        elif isinstance(a, ObjT) or isinstance(b, ObjT):
            if a == NONE:
                return ObjT(b.cls, True, b.classes)
            if b == NONE:
                return ObjT(a.cls, True, a.classes)
            if isinstance(a, ObjT) and isinstance(b, ObjT):
                # Unrelated classes that meet in one value share a family from now on.
                self.merge(a.cls, b.cls)
                return ObjT(a.cls, a.nullable or b.nullable, a.classes | b.classes)
        elif isinstance(a, ListT) and isinstance(b, ListT) and type(a) is type(b):
            self.unify(a.cell, b.cell)
            return a
        elif isinstance(a, RngT) and isinstance(b, RngT):
            return a
        elif isinstance(a, NdT) and a == b:
            return a
        raise Unsupported(f"one value can be {_describe(a)} or {_describe(b)}")

    def unify(self, first, second):
        first, second = _find(first), _find(second)
        if first is second:
            return
        # Every pass makes new cells for the lists it creates; joining one that adds
        # nothing is not a change.
        second.parent = first
        joined = self.join(first.elem, second.elem)
        if not _same(joined, first.elem) or (second.mutated and not first.mutated):
            self.changed = True
        first.elem, first.mutated = joined, first.mutated or second.mutated

    def widen_cell(self, cell, kind):
        cell = _find(cell)
        joined = self.join(cell.elem, kind)
        if not _same(joined, cell.elem):
            cell.elem, self.changed = joined, True
            if joined == MIXED or isinstance(joined, OptT):
                raise Unsupported("a list holds both ints and floats, or floats and None")

    def widen(self, store, key, kind):
        old = store.get(key, BOTTOM)
        joined = self.join(old, kind)
        if key not in store or not _same(joined, old):
            store[key], self.changed = joined, True
        return joined

    # Classes

    def register(self, cls):
        """Note a concrete class; returns its family's attribute types."""
        root = self.family(cls)
        if cls in self.class_fields:
            return self.fields[root]
        problem = _object_problem(cls)
        if problem:
            raise Unsupported(problem)
        init = getattr(cls, "__init__")
        if init is object.__init__:
            names = []
        else:
            if not isinstance(init, FunctionType):
                raise Unsupported(f"'{cls.__name__}.__init__' is not a plain function")
            names = sorted(_init_assigned(cls, init))
            self.guard("attr", cls, "__init__", init)
        self.class_fields[cls] = frozenset(names)
        family = self.fields.setdefault(root, {})
        for name in names:
            family.setdefault(name, BOTTOM)
        members = self.members.setdefault(root, [])
        members.append(cls)
        # A new class may add attributes or the type tag: generate the code again.
        self.changed = True
        return family

    def canon(self, root):
        """The family ``root`` now belongs to, after merges."""
        while root in self.alias:
            root = self.alias[root]
        return root

    def family(self, cls):
        return self.canon(_root(cls))

    def merge(self, first, second):
        first, second = self.family(first), self.family(second)
        if first is second:
            return first
        fields = self.fields.setdefault(first, {})
        for name, kind in self.fields.pop(second, {}).items():
            fields[name] = self.join(fields.get(name, BOTTOM), kind)
        self.members.setdefault(first, []).extend(self.members.pop(second, []))
        self.alias[second] = first
        self.changed = True
        return first

    def written_set(self):
        """(family, attribute) pairs written outside constructors, after merges."""
        return {(self.canon(root), name) for root, name in self.written}

    def polymorphic(self, root):
        return len(self.members.get(self.family(root), ())) > 1

    def tag(self, cls):
        return self.members[self.family(cls)].index(cls)

    def layout(self, cls):
        """({attribute: slot offset}, slots) for the current attribute types of the
        family of ``cls``. A family of several classes keeps the class's tag in slot 0."""
        root = self.family(cls)
        offsets, at = {}, 1 if self.polymorphic(root) else 0
        for name, kind in self.fields[root].items():
            offsets[name] = at
            at += _slots(kind)
        return offsets, max(at, 1)

    def global_value(self, namespace, name, value, key=None):
        """The type and code of a module global (or class attribute) that holds an
        object or list."""
        key = key or (id(namespace), name)
        slot = self.global_index.get(key)
        if slot is None:
            kind = _seed(self, value, {})
            slot = self.global_index[key] = len(self.global_objects)
            self.global_objects.append((namespace, name, kind))
            self.guard("item", namespace, name, value)
        return self.global_objects[slot][2], [f"I[{slot}]"]

    def load_plan(self, cls):
        """(attribute names, slots, [(name, offset, type, is float)]) for loading
        objects of ``cls``; worked out once, since types are fixed after compiling."""
        plans = self.__dict__.setdefault("_load_plans", {})
        plan = plans.get(cls)
        if plan is None:
            root = self.family(cls)
            fields, names = self.fields[root], self.class_fields[cls]
            offsets, size = self.layout(cls)
            tag = self.tag(cls) if self.polymorphic(root) else -1
            plan = plans[cls] = (names, size, [(name, offsets[name], kind, isinstance(kind, str) and kind == FLOAT)
                                               for name, kind in fields.items() if name in names], tag)
        return plan

    # Types for the C loader (_heap.c): small ints for numbers and None, lists for
    # objects and lists, which may refer to themselves.

    def c_kind(self, kind, item=False):
        if isinstance(kind, OptT):
            raise _NoNative
        if isinstance(kind, str):
            if _is_np(kind):
                raise _NoNative
            if item and kind == MIXED:
                return 9
            return _C_CODES.get(kind, 9)
        if isinstance(kind, (TupT, ArrT, RngT, NdT)):
            raise _NoNative
        cache = self.__dict__.setdefault("_c_kinds", {})
        if isinstance(kind, ObjT):
            key = self.family(kind.cls), kind.nullable, kind.classes
            made = cache.get(key)
            if made is None:
                made = cache[key] = [10, {}, kind.nullable]
                made[1].update((cls, self.c_plan(cls)) for cls in kind.classes)
            return made
        root = _find(kind.cell)
        made = cache.get(id(root))
        if made is None:
            made = cache[id(root)] = [11, 9, kind, root]
            made[1] = self.c_kind(root.elem, item=True)
        return made

    def c_ok(self, kind):
        """True if the C loader handles every type reachable from ``kind``."""
        cache = self.__dict__.setdefault("_c_ok_cache", {})
        hit = cache.get(id(kind))
        if hit is None or hit[0] is not kind:
            hit = cache[id(kind)] = kind, self._c_ok(kind, set())
        return hit[1]

    def _c_ok(self, kind, seen):
        if isinstance(kind, str):
            return kind not in _NP_BASE
        if isinstance(kind, (TupT, ArrT, OptT, RngT, NdT)):
            return False
        if isinstance(kind, ListT):
            root = _find(kind.cell)
            if id(root) in seen:
                return True
            seen.add(id(root))
            return self._c_ok(root.elem, seen)
        for cls in kind.classes:
            if cls in seen:
                continue
            seen.add(cls)
            fields = self.fields[self.family(cls)]
            if not all(self._c_ok(fields[name], seen) for name in self.class_fields[cls]):
                return False
        return True

    def c_plan(self, cls):
        plans = self.__dict__.setdefault("_c_plans", {})
        plan = plans.get(cls)
        if plan is None:
            root = self.family(cls)
            names = [name for name in self.fields[root] if name in self.class_fields[cls]]
            offsets, size = self.layout(cls)
            tag = self.tag(cls) if self.polymorphic(root) else -1
            plan = plans[cls] = [size, tuple(names), tuple(offsets[name] for name in names), [], tag]
            plan[3].extend(self.c_kind(self.fields[root][name]) for name in names)
        return plan

    def c_write_plans(self):
        """{class: ((name, offset, code, type), ...)} for the attributes code writes."""
        plans = self.__dict__.get("_c_write_plans")
        if plans is None:
            plans, done = {}, self.written_set()
            for root, fields in self.fields.items():
                offsets = self.layout(root)[0]
                for cls in self.members.get(root, ()):
                    for name, kind in fields.items():
                        if (root, name) in done and not (isinstance(kind, (str, ObjT)) or type(kind) is ListT):
                            raise _NoNative
                        if (root, name) in done and _is_np(kind):
                            raise _NoNative
                    written = tuple((name, offsets[name], _C_CODES.get(kind, 20) if isinstance(kind, str) else 20, kind)
                                    for name, kind in fields.items()
                                    if (root, name) in done and name in self.class_fields[cls])
                    if written:
                        plans[cls] = written
            self._c_write_plans = plans
        return plans

    def method(self, cls, name):
        for klass in cls.__mro__[:-1]:
            if name in vars(klass):
                found = vars(klass)[name]
                if not isinstance(found, FunctionType):
                    raise Unsupported(f"'{cls.__name__}.{name}' is not a plain method")
                self.guard("attr", cls, name, found)
                return self.function(_unwrap(found), cls)
        raise Unsupported(f"'{cls.__name__}' has no method '{name}'")

    def function(self, fn, owner=None, key=None):
        """The copy of ``fn`` compiled for argument types ``key`` (None: the shared
        copy). It is generated only once a call uses it."""
        info = self.functions.get((fn, key))
        if info is None:
            info = self.functions[fn, key] = _Function(self, fn, owner)
            self.guard("code", fn, fn.__code__)
        return info

    def specialize(self, info, args):
        """The copy of ``info``'s function for these argument types. Objects are told
        apart by their possible classes and numbers by type, so a method called on a
        Vector is compiled without the code its Point callers need. A function gets at
        most MAX_SPECIALIZATIONS copies a pass; further calls share one."""
        parts = []
        for kind, _ in args:
            if isinstance(kind, ObjT):
                parts.append(("o", tuple(sorted(cls.__qualname__ + "@" + cls.__module__ for cls in kind.classes)),
                              kind.nullable))
            elif kind in NUMBERS:
                parts.append(kind)
            else:
                parts.append("*")
        key = tuple(parts)
        seen = self.specialized.setdefault(info.fn, [])
        if key not in seen:
            if len(seen) >= MAX_SPECIALIZATIONS:
                key = None
            else:
                seen.append(key)
        return self.function(info.fn, info.owner, key)

    # Compiling

    def compile(self, ahead_of_time=None):
        """Generate the region's code and compile it. With ``ahead_of_time`` (a map
        from source digest to an exported function of a built module), code that
        hashes to a built entry is used from the module and Numba is not loaded."""
        self.fast_mixed = self.saw_mixed = False
        self.settle()
        if self.saw_mixed and self.floats_unseen():
            # Generate again with int-or-float arithmetic as plain floats; the types
            # stay as they are.
            self.fast_mixed = True
            self.settle()
        try:
            merged = _merge_cycles(self)
        except Unsupported:
            merged = None
        self.source = _RUNTIME + self.extra_runtime() + "\n\n".join([info.source for info in self.order] + (merged or [])) + "\n"
        self.digest = _source_digest(self.source)
        built = (ahead_of_time or {}).get(self.digest)
        if built is not None:
            # Built from this exact code, after the checks below passed at build time.
            self.module, self.run, self.cached, self.ahead_of_time = None, built, True, True
            return
        self.ahead_of_time = False
        used = {name for info in self.order for name in getattr(info, "math_used", ())}
        differs = sorted(used.intersection(TRANSCENDENTAL) - _math_agrees())
        if differs:
            raise Unsupported(f"math.{differs[0]} gives different results when compiled on this machine")
        _start_numba()
        # The module must be registered: Numba names functions from unregistered
        # modules afresh on each compile, and recursive calls then fail to link. The
        # name also marks the functions as RecomPyler's for reference-count removal.
        # Numba's disk cache cannot reload functions that call each other (the
        # reloaded code crashes). Merged groups only call themselves; a region whose
        # groups could not be merged compiles afresh in each process.
        module = None if merged is None else _cached_module(_plain(self.source))
        self.cached = module is not None
        if module is None:
            module = pytypes.ModuleType(f"recompyler_generated_heap{next(_MODULE_NUMBERS)}")
            sys.modules[module.__name__] = module
            exec(compile(_plain(self.source), f"<recompyler region:{self.entry_fn.__name__}>", "exec"), module.__dict__)
        self.module = module
        self.run = module.__dict__[self.entry.name]

    def extra_runtime(self):
        """Helpers the generated code needs beyond _RUNTIME: the Mersenne Twister
        when a random.Random is used."""
        extra = ""
        if getattr(self, "arrays_used", False):
            from ._nd import IMPORT
            extra += IMPORT
        if getattr(self, "rng_used", False):
            from ._rng import RUNTIME
            extra += RUNTIME
        return extra

    def settle(self):
        """Generate every function's code until the types stop changing."""
        for _ in range(60):
            self.changed, self.order, self.calls, self.specialized = False, [self.entry], {}, {}
            position = 0
            while position < len(self.order):
                info = self.order[position]
                info.source = _Gen(self, info).run()
                position += 1
            if self.mark_recursive():
                self.changed = True
            if not self.changed:
                return
        raise Unsupported("the types in this region did not settle")

    def floats_unseen(self):
        """True if nothing the region hands back to Python can be a float or an
        int-or-float: its result, the attributes and lists it writes back, and what
        they hold.

        Then an int-or-float value can be computed as a plain float, as long as every
        result stays below 2**53 in size, so int arithmetic stays exact: what would
        tell an int from an equal float, or 0 from -0.0, never reaches Python. Inside
        the region nothing does either: // % and bitwise operators need ints, every
        compiled math function takes one argument and keeps or ignores the sign of a
        zero, and dividing by either zero raises."""
        done, written = set(), self.written_set()

        def plain(kind, seen):
            if isinstance(kind, str):
                return kind not in (FLOAT, MIXED, NPF, NPFQ)
            if isinstance(kind, OptT):
                return False
            if isinstance(kind, (RngT, NdT)):
                return True
            if isinstance(kind, TupT):
                return all(plain(item, seen) for item in kind.items)
            if isinstance(kind, ListT):
                root = _find(kind.cell)
                if id(root) in seen:
                    return True
                seen.add(id(root))
                return plain(root.elem, seen)
            for cls in kind.classes:
                if cls in seen:
                    continue
                seen.add(cls)
                fields = self.fields[self.family(cls)]
                if not all(plain(fields[name], seen) for name in self.class_fields[cls]):
                    return False
            return True

        def written_back(kind):
            """What is written back into objects and lists that came in is plain."""
            if isinstance(kind, TupT):
                return all(written_back(item) for item in kind.items)
            if isinstance(kind, ListT):
                root = _find(kind.cell)
                if id(root) in done:
                    return True
                done.add(id(root))
                if root.mutated and not plain(root.elem, set()):
                    return False
                return written_back(root.elem)
            if not isinstance(kind, ObjT):
                return True
            for cls in kind.classes:
                if cls in done:
                    continue
                done.add(cls)
                root = self.family(cls)
                for name in self.class_fields[cls]:
                    field = self.fields[root][name]
                    if (root, name) in written and not plain(field, set()):
                        return False
                    if not written_back(field):
                        return False
            return True

        inputs = [self.entry.vars.get(name, BOTTOM) for name in self.entry.params]
        inputs += [kind for _, _, kind in self.global_objects]
        return plain(self.entry.ret, set()) and all(written_back(kind) for kind in inputs)

    def mark_recursive(self):
        """Flag the functions that can reach themselves. True if any flag changed."""
        changed = False
        for info in self.order:
            seen, stack = set(), list(self.calls.get(info, ()))
            while stack:
                other = stack.pop()
                if other in seen:
                    continue
                seen.add(other)
                stack.extend(self.calls.get(other, ()))
            recursive = info in seen
            if recursive != info.recursive:
                info.recursive, changed = recursive, True
        return changed

    def guards_hold(self):
        for guard in self.guards.values():
            kind = guard[0]
            if kind == "code":
                if guard[1].__code__ is not guard[2]:
                    return False
            elif kind == "attr":
                if getattr(guard[1], guard[2], None) is not guard[3]:
                    return False
            elif kind == "own":
                if vars(guard[1]).get(guard[2]) is not guard[3]:
                    return False
            elif kind == "item":
                if guard[1].get(guard[2]) is not guard[3]:
                    return False
            elif kind == "builtin":
                if guard[2] in guard[1] or guard[3].get(guard[2]) is not guard[4]:
                    return False
            elif kind == "const":
                current = guard[1].get(guard[2])
                if type(current) is not type(guard[3]) or current != guard[3] or repr(current) != repr(guard[3]):
                    return False
        return True


def _rename_comprehensions(node, fn):
    """Give each list comprehension's variables names of their own, as Python's
    separate scope does, and a name for the list it builds. Returns those names, which
    the generated code holds as locals."""
    names = set()
    comprehensions = [item for item in ast.walk(node) if isinstance(item, ast.ListComp)]
    for number, comprehension in enumerate(comprehensions):
        if any(isinstance(inner, ast.ListComp) and inner is not comprehension for inner in ast.walk(comprehension)):
            raise Unsupported(f"a list comprehension inside another in '{fn.__qualname__}'")
        if any(generator.is_async for generator in comprehension.generators):
            raise Unsupported(f"an async comprehension in '{fn.__qualname__}'")
        own = set()
        for generator in comprehension.generators:
            own.update(_target_names(generator.target))
        prefix = f"_c{number}_"
        # The first iterable is evaluated outside the comprehension's scope.
        inside = [comprehension.elt] + [part for index, generator in enumerate(comprehension.generators)
                                        for part in ([generator.target] + generator.ifs
                                                     + ([generator.iter] if index else []))]
        for part in inside:
            for item in ast.walk(part):
                if isinstance(item, ast.Name) and item.id in own:
                    item.id = prefix + item.id
        comprehension.recompyler_list = f"{prefix}list"
        names |= {prefix + name for name in own} | {comprehension.recompyler_list}
    return names


def _defining_class(fn):
    """The class whose body defines ``fn``, if its only free variable is the
    ``__class__`` cell that zero-argument super() reads; else None."""
    if fn.__code__.co_freevars != ("__class__",) or not fn.__closure__:
        return None
    try:
        found = fn.__closure__[0].cell_contents
    except ValueError:
        return None
    return found if isinstance(found, type) else None


def _super_call(node):
    """The method name if ``node`` is a call ``super().name(...)``, else None."""
    func = node.func if isinstance(node, ast.Call) else None
    if not (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Call)):
        return None
    inner = func.value
    if not (isinstance(inner.func, ast.Name) and inner.func.id == "super" and not inner.args and not inner.keywords):
        return None
    return func.attr


def _super_init(statement, init, cls):
    """For ``super().__init__(...)`` in ``init`` (an __init__ of a class in
    ``cls``'s MRO, with single inheritance from there on): the class whose __init__
    it runs, ``object`` when that is object's, or None for anything else."""
    if not isinstance(statement, ast.Expr) or _super_call(statement.value) != "__init__":
        return None
    defining = _defining_class(init)
    if defining is None or defining not in cls.__mro__ or init.__globals__.get("super", builtins.super) is not super:
        return None
    rest = cls.__mro__[cls.__mro__.index(defining) + 1:]
    if rest != defining.__mro__[1:]:
        return None
    for klass in rest:
        if "__init__" in vars(klass):
            found = vars(klass)["__init__"]
            if klass is object:
                return object
            return klass if isinstance(found, FunctionType) else None
    return None


def _base_init(statement, me, init, cls):
    """The base class if ``statement`` is ``Base.__init__(me, ...)`` for a base of
    ``cls`` with a plain __init__, else None."""
    if not (isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call)):
        return None
    call = statement.value
    func = call.func
    if not (isinstance(func, ast.Attribute) and func.attr == "__init__" and isinstance(func.value, ast.Name)
            and call.args and isinstance(call.args[0], ast.Name) and call.args[0].id == me):
        return None
    if any(isinstance(item, ast.Name) and item.id == me for keyword in call.keywords for item in ast.walk(keyword)):
        return None
    base = init.__globals__.get(func.value.id)
    if not isinstance(base, type) or base not in cls.__mro__[1:] or not isinstance(base.__init__, FunctionType):
        return None
    return base


def _plain_store(statement, unset):
    """True for an assignment made only of names, attributes, subscripts and
    constants that reads none of the attributes in ``unset``: it runs no code."""
    if not isinstance(statement, ast.Assign):
        return False
    for item in ast.walk(statement):
        if not isinstance(item, (ast.Assign, ast.Name, ast.Attribute, ast.Subscript, ast.Constant, ast.Load,
                                 ast.Store)):
            return False
        if isinstance(item, ast.Attribute) and isinstance(item.ctx, ast.Load) and item.attr in unset:
            return False
    return True


def _init_assigned(cls, init):
    """The attributes ``__init__`` sets, after checking it sets every one of them
    before the new object is used for anything else, so no attribute of an object
    in the heap is ever unset."""
    names = _init_fields(init)
    if names is None:
        raise Unsupported(f"no source for '{cls.__name__}.__init__'")
    names = set(names)
    node = ast.parse(textwrap.dedent(inspect.getsource(init))).body[0]
    me = node.args.args[0].arg
    assigned = set()
    # Once the new object is stored somewhere, only plain stores may follow until its
    # last attribute is set: no code runs that could read an unset one.
    escaped = False
    for statement in node.body:
        sup = _super_init(statement, init, cls)
        if assigned == names and not _base_init(statement, me, init, cls) and sup is None:
            break
        if escaped and not _plain_store(statement, names - assigned):
            raise Unsupported(f"'{cls.__name__}.__init__' uses the new object before setting all its attributes")
        mentions = [item for item in ast.walk(statement) if isinstance(item, ast.Name) and item.id == me]
        if sup is not None and not mentions:
            # ``super().__init__(...)``: what the next __init__ sets, it sets here.
            if sup is not object:
                inherited = _init_assigned(sup, vars(sup)["__init__"])
                names |= inherited
                assigned |= inherited
            continue
        if not mentions:
            continue
        base = _base_init(statement, me, init, cls)
        if base is not None:
            # ``Base.__init__(self, ...)``: what it sets, it sets here.
            if len(mentions) != 1:
                raise Unsupported(f"'{cls.__name__}.__init__' passes the new object to its base twice")
            inherited = _init_assigned(base, base.__init__)
            names |= inherited
            assigned |= inherited
            continue
        # Every use of the new object must read an attribute already set, or be the
        # target of a plain assignment that sets one.
        own = []
        if isinstance(statement, ast.Assign):
            own = [target for target in statement.targets if isinstance(target, ast.Attribute)
                   and isinstance(target.value, ast.Name) and target.value.id == me]
        allowed = 0
        for item in ast.walk(statement):
            if isinstance(item, ast.Attribute) and isinstance(item.value, ast.Name) and item.value.id == me:
                if item in own or item.attr in assigned:
                    allowed += 1
        if allowed != len(mentions):
            if not _plain_store(statement, names - assigned):
                raise Unsupported(f"'{cls.__name__}.__init__' uses the new object before setting all its attributes")
            escaped = True
        assigned.update(target.attr for target in own)
    if assigned != names:
        raise Unsupported(f"'{cls.__name__}.__init__' does not always set every attribute")
    return names


_MODULE_NUMBERS = itertools.count()
_DECORATOR = '@njit(error_model="numpy")'
# Functions that are not recursive are inlined where they are called in modules built
# ahead of time: a call passes the four heap arrays and is followed by an error-flag
# check, and in code made of many small methods that costs as much as the work
# (raytrace: 12.2 ms to 5.1 ms). Inlining makes Numba type each function again at
# every call site (raytrace: about 9 s to 44 s), so code compiled at run time and
# while profiling keeps plain calls; see _plain.
_INLINED = '@njit(error_model="numpy", inline="always")'
INLINE_LINES = 400


def _plain(source):
    """Generated source with every function compiled on its own."""
    return source.replace(_INLINED, _DECORATOR)
_SHARED = {"F", "I", "top", "st"}


def _cycles(program):
    """The groups of two or more functions that can each reach the others."""
    def reach(info):
        seen, stack = set(), list(program.calls.get(info, ()))
        while stack:
            other = stack.pop()
            if other not in seen:
                seen.add(other)
                stack.extend(program.calls.get(other, ()))
        return seen

    reached = {info: reach(info) for info in program.order}
    groups, placed = [], set()
    for info in program.order:
        if info in placed:
            continue
        group = [other for other in program.order if other in reached[info] and info in reached[other]]
        if len(group) > 1:
            groups.append(group)
            placed.update(group)
    return groups


def _merge_cycles(program):
    """Turn each group of functions that call each other into one self-recursive
    function, and each member into a thin wrapper that calls it.

    Numba's disk cache crashes when it reloads functions that call each other; a
    function that calls only itself reloads fine. The merged function takes a
    selector ``which``, then every member's parameters (prefixed, so no two members'
    names meet), and always returns one tuple with every member's result slots,
    unused slots holding throwaway values. Calls between members go straight to it;
    callers outside the group keep calling the wrappers. Returns the merged
    functions' source.
    """
    out, wrappers = [], {}
    for number, group in enumerate(_cycles(program)):
        name = f"s{number}_{group[0].name}"
        members = {info.name: index for index, info in enumerate(group)}
        params, dummies, slots, at = [], [], [], 0
        for index, info in enumerate(group):
            codes = [code for param in info.params for code in _dummy(info.vars.get(param, BOTTOM))]
            own = [f"m{index}_{param}" for param in _params(info)]
            if len(codes) != len(own):
                raise Unsupported(f"cannot merge '{info.fn.__qualname__}' with the functions it calls back")
            params.append(own)
            dummies.append(_typed_codes(_param_kinds(info), codes))
            ret = info.ret
            width = 0 if ret in (NONE, BOTTOM) else _width(ret)
            slots.append((at, width, _dummy(ret) if width else []))
            at += width
        filler = [] if at else ["0"]

        def packed(index, values):
            items = [code for other, (_, width, empty) in enumerate(slots)
                     for code in (values if other == index else empty)] + filler
            return "(" + ", ".join(items) + ",)"

        def direct(index, args):
            args = _typed_codes(_param_kinds(group[index]), args)
            passed = [code for other in range(len(group))
                      for code in (args if other == index else dummies[other])]
            return f"{name}(F, I, top, st, np.int64({index}){''.join(', ' + code for code in passed)})"

        def pick(index, call):
            start, width, _ = slots[index]
            if width == 0:
                return call
            return f"{call}[{start}]" if width == 1 else f"{call}[{start}:{start + width}]"

        branches = []
        for index, info in enumerate(group):
            tree = ast.parse(info.source).body[0]
            local = set(_params(info)) | {node.id for node in ast.walk(tree)
                                          if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)}
            local -= _SHARED
            body = _Rewrite(index, local, members, slots, packed, direct, pick).rewrite(tree.body)
            branches.append(body)
            # The wrapper keeps the member's name and parameters for outside callers.
            result = pick(index, direct(index, _params(info)))
            body_text = f"    {result}\n    return" if slots[index][1] == 0 else f"    return {result}"
            wrappers[info] = (f"{_INLINED}\ndef {info.name}(F, I, top, st"
                              f"{''.join(', ' + p for p in _params(info))}):\n{body_text}\n")
        lines = [f"{_DECORATOR}",
                 f"def {name}(F, I, top, st, which{''.join(', ' + p for own in params for p in own)}):"]
        for index, body in enumerate(branches):
            lines.append(f"    {'if' if index == 0 else 'elif'} which == {index}:")
            lines.extend("        " + line for line in body.splitlines())
        lines.append(f"    return {packed(-1, [])}")
        out.append("\n".join(lines) + "\n")
    for info, source in wrappers.items():
        info.source = source
    return out


_MACHINE = {"i": "np.int64", "f": "np.float64", "b": "np.bool_"}


def _machine_types(kind):
    """'i', 'f' or 'b' for each machine value that stands for a value of ``kind``."""
    if kind in (FLOAT, NPF):
        return ["f"]
    if kind in (BOOL, NPB):
        return ["b"]
    if kind in (MIXED, NPFQ):
        return ["f", "b"]
    if kind == NPIQ:
        return ["i", "b"]
    if kind == NPBQ:
        return ["b", "b"]
    if isinstance(kind, OptT):
        return _machine_types(kind.base) + ["b"]
    if isinstance(kind, TupT):
        return [letter for item in kind.items for letter in _machine_types(item)] + (["b"] if kind.nullable else [])
    return ["i"]


def _param_kinds(info):
    return [letter for param in info.params for letter in _machine_types(info.vars.get(param, BOTTOM))]


def _typed_codes(letters, codes):
    """``codes`` as values of fixed machine types, so none reaches Numba as a literal."""
    if len(letters) != len(codes):
        raise Unsupported("argument widths do not match")
    return [code if code.startswith(_MACHINE[letter] + "(") else f"{_MACHINE[letter]}({code})"
            for letter, code in zip(letters, codes)]


def _typed(kind, codes):
    return _typed_codes(_machine_types(kind), codes)


def _params(info):
    """The machine-level parameter names of a generated function (_Gen.var_codes)."""
    names = []
    for param in info.params:
        width = _width(info.vars.get(param, BOTTOM))
        names += [f"v_{param}"] if width == 1 else [f"v_{param}_{index}" for index in range(width)]
    return names


class _Rewrite(ast.NodeTransformer):
    """One member's body inside the merged function."""

    def __init__(self, index, local, members, slots, packed, direct, pick):
        self.index, self.local, self.members = index, local, members
        self.slots, self.packed, self.direct, self.pick = slots, packed, direct, pick

    def rewrite(self, statements):
        module = ast.Module(body=[self.visit(statement) for statement in statements], type_ignores=[])
        return ast.unparse(ast.fix_missing_locations(module))

    def visit_Name(self, node):
        if node.id in self.local:
            node.id = f"m{self.index}_{node.id}"
        return node

    def visit_Return(self, node):
        self.generic_visit(node)
        if node.value is None:
            values = list(self.slots[self.index][2])
        elif isinstance(node.value, ast.Tuple) and self.slots[self.index][1] > 1:
            values = [ast.unparse(item) for item in node.value.elts]
        else:
            values = [ast.unparse(node.value)]
        if self.slots[self.index][1] == 0:
            values = []
        return ast.parse(f"return {self.packed(self.index, values)}").body[0]

    def visit_Call(self, node):
        self.generic_visit(node)
        callee = node.func.id if isinstance(node.func, ast.Name) else None
        if callee not in self.members:
            return node
        index = self.members[callee]
        args = [ast.unparse(arg) for arg in node.args[4:]]
        return ast.parse(self.pick(index, self.direct(index, args)), mode="eval").body


@functools.cache
def _heap_key():
    """Changes whenever this module or the lifter's runtime changes."""
    return hashlib.sha256(Path(__file__).read_bytes() + _runtime_key().encode()).hexdigest()


def _cached_module(source):
    """The generated ``source`` as a module file in the cache directory, compiled with
    Numba's disk cache, so a later process loads the machine code instead of compiling.
    The file is named after a hash of the source, which holds every constant the code
    uses. None if caching is off or the file cannot be used."""
    folder = _cache_dir()
    if folder is None:
        return None
    cached = source.replace('@njit(error_model="numpy"', '@njit(cache=True, error_model="numpy"')
    # The "rc_" prefix marks the functions as RecomPyler's for reference-count removal.
    stem = "rc_heap_" + hashlib.sha256((_heap_key() + cached).encode()).hexdigest()[:24]
    path = folder / f"{stem}.py"
    try:
        _write_once(path, cached)
        spec = importlib.util.spec_from_file_location(stem, path)
        module = importlib.util.module_from_spec(spec)
        # Numba's cache and recursive calls both find the module by name.
        sys.modules[stem] = module
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(stem, None)
        return None
    return module
_ARITHMETIC = {ast.Add: ("+", "add_i"), ast.Sub: ("-", "sub_i"), ast.Mult: ("*", "mul_i")}
_OPERATOR_METHODS = {ast.Add: "__add__", ast.Sub: "__sub__", ast.Mult: "__mul__", ast.Div: "__truediv__"}
_BITWISE = {ast.BitAnd: "&", ast.BitOr: "|", ast.BitXor: "^"}
_COMPARISONS = {ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">=", ast.Eq: "==", ast.NotEq: "!="}

_RUNTIME = '''import math

import numpy as np
from numba import njit


@njit(error_model="numpy", inline="always")
def alloc(I, top, st, slots):
    start = top[0]
    if start + slots > len(I):
        st[0] = 2
        return 0
    top[0] = start + slots
    return start


@njit(error_model="numpy", inline="always")
def list_new(I, top, st, length, capacity):
    data = alloc(I, top, st, capacity)
    h = alloc(I, top, st, 3)
    if st[0]:
        return 0
    I[h] = length
    I[h + 1] = capacity
    I[h + 2] = data
    return h


@njit(error_model="numpy", inline="always")
def list_fill(I, top, st, count, value):
    size = count if count > 0 else 0
    h = list_new(I, top, st, size, size)
    if st[0]:
        return 0
    data = I[h + 2]
    for k in range(size):
        I[data + k] = value
    return h


@njit(error_model="numpy", inline="always")
def list_fill_f(F, I, top, st, count, value):
    size = count if count > 0 else 0
    h = list_new(I, top, st, size, size)
    if st[0]:
        return 0
    data = I[h + 2]
    for k in range(size):
        F[data + k] = value
    return h


@njit(error_model="numpy", inline="always")
def list_room(I, top, st, h):
    length = I[h]
    if length == I[h + 1]:
        bigger = 4 if length == 0 else length * 2
        data = alloc(I, top, st, bigger)
        if st[0]:
            return 0
        old = I[h + 2]
        for k in range(length):
            I[data + k] = I[old + k]
        I[h + 1] = bigger
        I[h + 2] = data
    I[h] = length + 1
    return I[h + 2] + length


@njit(error_model="numpy", inline="always")
def list_slice(I, top, st, h, low, high, has_low, has_high):
    size = I[h]
    if not has_low:
        low = 0
    elif low < 0:
        low = low + size if low + size > 0 else 0
    elif low > size:
        low = size
    if not has_high:
        high = size
    elif high < 0:
        high = high + size if high + size > 0 else 0
    elif high > size:
        high = size
    count = high - low if high > low else 0
    out = list_new(I, top, st, count, count)
    if st[0]:
        return 0
    source, target = I[h + 2] + low, I[out + 2]
    for k in range(count):
        I[target + k] = I[source + k]
    return out


@njit(error_model="numpy", inline="always")
def add_i(st, a, b):
    r = a + b
    if ((a ^ r) & (b ^ r)) < 0:
        st[0] = 1
    return r


@njit(error_model="numpy", inline="always")
def sub_i(st, a, b):
    r = a - b
    if ((a ^ b) & (a ^ r)) < 0:
        st[0] = 1
    return r


@njit(error_model="numpy", inline="always")
def mul_i(st, a, b):
    estimate = float(a) * float(b)
    if estimate >= 9.2e18 or estimate <= -9.2e18:
        st[0] = 1
        return 0
    return a * b


@njit(error_model="numpy", inline="always")
def floordiv_i(st, a, b):
    if b == 0 or (b == -1 and a == -a and a != 0):
        st[0] = 1
        return 0
    return a // b


@njit(error_model="numpy", inline="always")
def mod_i(st, a, b):
    if b == 0 or b == -1:
        if b == 0:
            st[0] = 1
        return 0
    return a % b


'''


_MATH_EXTRA = {name: getattr(math, name) for name in ("floor", "ceil", "trunc", "isnan", "isinf", "isfinite")}


def _operator_node(target, node):
    """``node``, a call of a function of the operator module, as the expression it
    stands for (``operator.add(a, b)`` is ``a + b``), or None."""
    import operator

    binary = {operator.add: ast.Add, operator.sub: ast.Sub, operator.mul: ast.Mult, operator.truediv: ast.Div,
              operator.floordiv: ast.FloorDiv, operator.mod: ast.Mod, operator.and_: ast.BitAnd,
              operator.or_: ast.BitOr, operator.xor: ast.BitXor}
    compare = {operator.lt: ast.Lt, operator.le: ast.LtE, operator.gt: ast.Gt, operator.ge: ast.GtE,
               operator.eq: ast.Eq, operator.ne: ast.NotEq}
    unary = {operator.neg: ast.USub, operator.pos: ast.UAdd, operator.not_: ast.Not}
    args = node.args
    if node.keywords or any(isinstance(arg, ast.Starred) for arg in args):
        return None
    try:
        if target in binary and len(args) == 2:
            made = ast.BinOp(left=args[0], op=binary[target](), right=args[1])
        elif target in compare and len(args) == 2:
            made = ast.Compare(left=args[0], ops=[compare[target]()], comparators=[args[1]])
        elif target in unary and len(args) == 1:
            made = ast.UnaryOp(op=unary[target](), operand=args[0])
        else:
            return None
    except TypeError:
        # An unhashable callable is no operator function.
        return None
    return ast.copy_location(made, node)


class _Gen:
    """One pass over one function: widens types and writes its compiled form."""

    def __init__(self, program, info):
        self.program, self.info = program, info
        self.namespace, self.builtins = info.fn.__globals__, info.fn.__builtins__
        self.lines, self.depth, self.counter, self.line = [], 1, 0, 0
        self.returned, self.unknown_test = [], False
        # Enclosing finally blocks (statements, loop depth at the try), and loop depth.
        self.finals, self.loop_depth = [], 0
        self.math_used = set()
        # Per enclosing loop, the flag a break sets when the loop has an else block.
        self.loop_flags = []
        self.me = info.params[0] if info.owner is not None and info.fn.__name__ == "__init__" and info.params else None

    # Output

    def emit(self, line):
        self.lines.append("    " * self.depth + line)

    def temp(self, code):
        self.counter += 1
        name = f"t{self.counter}"
        self.emit(f"{name} = {code}")
        return name

    def result_codes(self):
        kind = self.info.ret
        return [] if kind in (NONE, BOTTOM) else _dummy(kind)

    def bail(self):
        return "return " + ", ".join(self.result_codes())

    def fail(self, condition):
        """Where Python would raise: flag the call and leave at once."""
        self.emit(f"if {condition}:")
        self.emit("    st[0] = 1")
        self.emit(f"    top[3] = {self.where()}")
        self.emit("    " + self.bail())

    def where(self):
        """A number that names this function and source line, for reporting a fallback."""
        return self.program.order.index(self.info) * 1000000 + self.line

    def check(self):
        self.emit("if st[0]:")
        self.emit("    " + self.bail())

    def peek(self, node):
        """The type of an expression, without keeping the code it would emit."""
        saved = len(self.lines), self.depth, self.counter
        kind, _ = self.expr(node)
        del self.lines[saved[0]:]
        self.depth, self.counter = saved[1], saved[2]
        return kind

    def unsupported(self, what, node):
        raise Unsupported(f"{what} at line {getattr(node, 'lineno', '?')} of '{self.info.fn.__qualname__}'")

    # Variables

    def var_codes(self, name, kind):
        width = _width(kind)
        return [f"v_{name}"] if width == 1 else [f"v_{name}_{index}" for index in range(width)]

    def coerce(self, kind, codes, target):
        """The codes for a value of ``kind`` stored where ``target`` is expected."""
        if kind == BOTTOM or target == BOTTOM:
            return _dummy(target)
        if target in (NPFQ, NPIQ, NPBQ) and kind != target:
            return [codes[0], _np_flag(kind, codes)]
        if target == MIXED and kind != MIXED:
            return list(self.as_mixed(kind, codes))
        if isinstance(target, OptT):
            if kind == NONE:
                return _dummy(target)
            if isinstance(kind, OptT):
                return self.coerce(kind.base, codes[:-1], target.base) + [codes[-1]]
            return self.coerce(kind, codes, target.base) + ["True"]
        if isinstance(target, TupT) and kind == NONE:
            return _dummy(target)
        if isinstance(target, ObjT):
            return ["-1"] if kind == NONE else codes
        if isinstance(target, TupT):
            out, at = [], 0
            for item, wanted in zip(kind.items, target.items):
                width = _width(item)
                out += self.coerce(item, codes[at:at + width], wanted)
                at += width
            if target.nullable:
                out.append(codes[-1] if kind.nullable else "True")
            return out
        return codes

    def assign(self, name, kind, codes):
        joined = self.program.widen(self.info.vars, name, kind)
        for target, code in zip(self.var_codes(name, joined), self.coerce(kind, codes, joined)):
            self.emit(f"{target} = {code}")
        if name in self.info.flagged:
            self.emit(f"u_{name} = True")

    def bound_check(self, node, name):
        """A read that may find ``name`` unbound: Python raises UnboundLocalError."""
        if id(node) in self.info.unbound:
            self.fail(f"not u_{name}")

    # Numbers

    def as_int(self, kind, codes):
        return f"(1 if {codes[0]} else 0)" if kind == BOOL else codes[0]

    def as_mixed(self, kind, codes):
        """(float value, flag that Python would hold an int)."""
        if kind == MIXED:
            return codes[0], codes[1]
        if kind == FLOAT:
            return codes[0], "False"
        code = self.as_int(kind, codes)
        if _is_literal_int(code):
            if abs(int(code)) > EXACT:
                raise Unsupported("an int constant too large to mix with floats")
            return f"{int(code)}.0", "True"
        code = self.temp(code)
        self.fail(f"{code} > {EXACT} or {code} < -{EXACT}")
        return f"float({code})", "True"

    def as_float(self, kind, codes, exact=False):
        """The value as a float. Python converts an int with correct rounding, as the
        machine does; ``exact`` is for where Python uses the int itself."""
        if kind in (FLOAT, MIXED):
            return codes[0]
        code = self.as_int(kind, codes)
        if _is_literal_int(code):
            if exact and abs(int(code)) > EXACT:
                raise Unsupported("an int constant too large to compare or divide exactly")
            return f"{int(code)}.0" if abs(int(code)) <= EXACT else f"float({code})"
        if exact:
            code = self.temp(code)
            self.fail(f"{code} > {EXACT} or {code} < -{EXACT}")
        return f"float({code})"

    def present(self, kind, codes):
        """A float that may be None, as a float: Python raises TypeError on None.
        A numpy scalar, as the Python number it equals (see np_binop)."""
        if _is_np(kind):
            return _NP_BASE[kind], codes[:1]
        if isinstance(kind, OptT):
            self.fail(f"not {codes[-1]}")
            return kind.base, codes[:-1]
        return kind, codes

    def none_test(self, kind, codes):
        """Code for ``value is None``."""
        if kind == NONE:
            return "True"
        if isinstance(kind, OptT):
            return f"(not {codes[-1]})"
        if isinstance(kind, TupT):
            return f"(not {codes[-1]})" if kind.nullable else "False"
        if isinstance(kind, ObjT) and kind.nullable:
            return f"({codes[0]} < 0)"
        return "False"

    def numeric(self, kind, node):
        if kind not in (INT, FLOAT, BOOL, MIXED, NPF, NPI, NPFQ, NPIQ):
            self.unsupported(f"arithmetic on {_describe(kind)}", node)

    def binop(self, op, left, right, node):
        (lk, lc), (rk, rc) = left, right
        if lk == BOTTOM or rk == BOTTOM:
            return BOTTOM, ["0"]
        if _is_np(lk) or _is_np(rk):
            return self.np_binop(op, left, right, node)
        (lk, lc), (rk, rc) = self.present(lk, lc), self.present(rk, rc)
        right = rk, rc
        if NONE in (lk, rk):
            # Arithmetic on None raises TypeError.
            self.fail("True")
            return BOTTOM, ["0"]
        if isinstance(lk, ObjT) and op in _OPERATOR_METHODS:
            # ``a - b`` on objects is ``type(a).__sub__(a, b)``. Methods that return
            # NotImplemented are refused when compiled, so no reflected call is needed.
            receiver = self.temp(self.handle(lk, lc, node))
            return self.method_call(lk, receiver, _OPERATOR_METHODS[op], [right], node)
        self.numeric(lk, node)
        self.numeric(rk, node)
        whole = lk in (INT, BOOL) and rk in (INT, BOOL)
        if op in _ARITHMETIC:
            sign, helper = _ARITHMETIC[op]
            if whole:
                value = self.temp(f"{helper}(st, {self.as_int(lk, lc)}, {self.as_int(rk, rc)})")
                self.check()
                return INT, [value]
            if MIXED not in (lk, rk):
                return FLOAT, [f"({self.as_float(lk, lc)} {sign} {self.as_float(rk, rc)})"]
            (av, at), (bv, bt) = self.as_mixed(lk, lc), self.as_mixed(rk, rc)
            if "False" in (at, bt):
                return FLOAT, [f"({av} {sign} {bv})"]
            self.program.saw_mixed = True
            if self.program.fast_mixed:
                # No flag at run time: the value may be an int, so every later result
                # is checked too ("True"), and only its size is: below 2**53, int
                # arithmetic on floats is exact. See _Program.floats_unseen.
                value = self.temp(f"{av} {sign} {bv}")
                self.fail(f"math.fabs({value}) >= {EXACT}.0")
                return MIXED, [value, "True"]
            value, flag = self.temp(f"{av} {sign} {bv}"), self.temp(f"{at} and {bt}")
            # Two ints: the float result is the int result while it stays exact, and
            # an int zero is never negative.
            self.emit(f"if {flag}:")
            self.emit(f"    if {value} >= {EXACT}.0 or {value} <= -{EXACT}.0:")
            self.emit("        st[0] = 1")
            self.emit(f"        top[3] = {self.where()}")
            self.emit("        " + self.bail())
            self.emit(f"    {value} += 0.0")
            return MIXED, [value, flag]
        if op is ast.Div:
            # int / int is the correctly rounded quotient of the ints themselves.
            both_exact = FLOAT not in (lk, rk)
            top = self.as_float(lk, lc, exact=both_exact)
            bottom = self.temp(self.as_float(rk, rc, exact=both_exact))
            self.fail(f"{bottom} == 0.0")
            return FLOAT, [f"({top} / {bottom})"]
        if op in _BITWISE and whole:
            sign = _BITWISE[op]
            if lk == BOOL and rk == BOOL:
                return BOOL, [f"({lc[0]} {sign} {rc[0]})"]
            return INT, [f"({self.as_int(lk, lc)} {sign} {self.as_int(rk, rc)})"]
        if op in (ast.FloorDiv, ast.Mod) and whole:
            helper = "floordiv_i" if op is ast.FloorDiv else "mod_i"
            value = self.temp(f"{helper}(st, {self.as_int(lk, lc)}, {self.as_int(rk, rc)})")
            self.check()
            return INT, [value]
        self.unsupported(f"operator {op.__name__} on {_describe(lk)} and {_describe(rk)}", node)

    def truth(self, kind, codes, node):
        if _is_np(kind):
            return self.truth(_NP_BASE[kind], codes[:1], node)
        if kind == BOOL:
            return codes[0]
        if kind == INT:
            return f"({codes[0]} != 0)"
        if kind in (FLOAT, MIXED):
            return f"({codes[0]} != 0.0)"
        if kind == BOTTOM:
            # Not known in this pass: an if on it waits for a later one (do_If).
            self.unknown_test = True
            return "False"
        if kind == NONE:
            return "False"
        if isinstance(kind, ObjT):
            hook = self.truth_hook(kind, node)
            if hook is not None:
                return self.object_truth(kind, codes, hook, node)
            return f"({codes[0]} >= 0)" if kind.nullable else "True"
        if isinstance(kind, ListT):
            return self.temp(f"I[{codes[0]}] != 0")
        if isinstance(kind, OptT):
            return f"({codes[-1]} and {self.truth(kind.base, codes[:-1], node)})"
        if isinstance(kind, TupT):
            if kind.nullable:
                return codes[-1]
            return "True" if kind.items else "False"
        self.unsupported(f"truth of {_describe(kind)}", node)

    def cond(self, node):
        """A boolean expression for ``node`` used as a test, short-circuiting as Python does."""
        if isinstance(node, ast.BoolOp):
            result = self.temp(self.cond(node.values[0]))
            for value in node.values[1:]:
                self.emit(f"if {result}:" if isinstance(node.op, ast.And) else f"if not {result}:")
                self.depth += 1
                self.emit(f"{result} = {self.cond(value)}")
                self.depth -= 1
            return result
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return f"(not {self.cond(node.operand)})"
        kind, codes = self.expr(node)
        return self.truth(kind, codes, node)

    # Objects and lists

    def handle(self, kind, codes, node):
        """The handle of an object that an attribute or method is taken from."""
        if kind == NONE:
            self.fail("True")
            return "0"
        if kind.nullable:
            self.fail(f"{codes[0]} < 0")
        return codes[0]

    def slot(self, kind, where):
        """Codes that read the value of ``kind`` stored at slot expression ``where``."""
        if _is_np(kind):
            base = self.slot(_NP_BASE[kind], where)
            return base if kind in (NPF, NPI, NPB) else base + [f"(I[{where} + 1] != 0)"]
        if kind == FLOAT:
            return [f"F[{where}]"]
        if kind == MIXED:
            if self.program.fast_mixed:
                return [f"F[{where}]", "True"]
            return [f"F[{where}]", f"(I[{where} + 1] != 0)"]
        if isinstance(kind, OptT):
            return self.slot(kind.base, where) + [f"(I[{where} + {_slots(kind.base)}] != 0)"]
        if kind == BOOL:
            return [f"(I[{where}] != 0)"]
        if isinstance(kind, TupT):
            handle, out, at = f"I[{where}]", [], 0
            for item in kind.items:
                if kind.nullable and isinstance(item, TupT):
                    raise Unsupported("a tuple that may be None holding a tuple")
                out += self.slot(item, f"{handle} + {at}")
                at += _slots(item)
            return out + ([f"({handle} >= 0)"] if kind.nullable else [])
        if kind in (NONE, BOTTOM):
            return ["-1"] if kind == NONE else ["0"]
        return [f"I[{where}]"]

    def store(self, kind, where, codes):
        if _is_np(kind):
            self.store(_NP_BASE[kind], where, codes[:1])
            if kind in (NPFQ, NPIQ, NPBQ):
                self.emit(f"I[{where} + 1] = {codes[1]}")
            return
        if isinstance(kind, TupT):
            # A new block for the tuple's items; the slot holds its handle.
            size = max(1, sum(map(_slots, kind.items)))
            if kind.nullable:
                self.emit(f"if {codes[-1]}:")
                self.depth += 1
            block = self.temp(f"alloc(I, top, st, {size})")
            self.check()
            at = position = 0
            for item in kind.items:
                width = _width(item)
                self.store(item, f"{block} + {at}", codes[position:position + width])
                at += _slots(item)
                position += width
            self.emit(f"I[{where}] = {block}")
            if kind.nullable:
                self.depth -= 1
                self.emit("else:")
                self.emit(f"    I[{where}] = -1")
        elif kind == FLOAT:
            self.emit(f"F[{where}] = {codes[0]}")
        elif isinstance(kind, OptT):
            self.store(kind.base, where, codes[:-1])
            self.emit(f"I[{where} + {_slots(kind.base)}] = {codes[-1]}")
        elif kind == MIXED:
            self.emit(f"F[{where}] = {codes[0]}")
            # With int-or-float as plain floats no flag is read again: nothing that
            # holds one is written back (floats_unseen).
            if not self.program.fast_mixed:
                self.emit(f"I[{where} + 1] = {codes[1]}")
        else:
            self.emit(f"I[{where}] = {codes[0]}")

    def field(self, kind, node, attr):
        if kind == BOTTOM:
            return None, None
        if not isinstance(kind, ObjT) and kind != NONE:
            self.unsupported(f"attribute '{attr}' of {_describe(kind)}", node)
        if kind == NONE:
            return None, None
        fields = self.program.fields[self.program.family(kind.cls)]
        if not any(attr in self.program.class_fields[cls] for cls in kind.classes):
            self.unsupported(f"'{_describe(kind)}.{attr}', which __init__ does not set", node)
        return fields, self.program.layout(kind.cls)[0][attr]

    def attr_check(self, kind, base, attr):
        """Where only some of the classes an object may be have ``attr``, check its
        tag: Python would raise AttributeError for the others."""
        having = [cls for cls in kind.classes if attr in self.program.class_fields[cls]]
        if len(having) < len(kind.classes):
            self.fail("not (" + " or ".join(f"I[{base}] == {self.program.tag(cls)}" for cls in having) + ")")

    def index(self, base, position, node):
        """A checked position in a list: a temp holding the item's slot."""
        (bk, bc), (pk, pc) = base, position
        if pk in (NPI, NPIQ):
            pk, pc = self.present(pk, pc)
        if pk == BOTTOM:
            # Known in a later pass (the result of a call not typed yet); the types
            # cannot settle until it is.
            self.program.changed = True
            return "0"
        if pk not in (INT, BOOL):
            self.unsupported(f"a list index that is {_describe(pk)}", node)
        size = self.temp(f"I[{bc[0]}]")
        at = self.temp(self.as_int(pk, pc))
        self.emit(f"if {at} < 0:")
        self.emit(f"    {at} += {size}")
        self.fail(f"{at} < 0 or {at} >= {size}")
        return self.temp(f"I[{bc[0]} + 2] + {at}")

    def check_item(self, kind, node):
        if kind in (NPFQ, NPIQ, NPBQ):
            self.unsupported(f"a list that holds {_describe(kind)}", node)
        if kind == MIXED or isinstance(kind, OptT):
            self.unsupported("a list that holds both ints and floats, or numbers and None", node)

    # Expressions

    def expr(self, node):
        method = getattr(self, "expr_" + type(node).__name__, None)
        if method is None:
            self.unsupported(type(node).__name__, node)
        try:
            return method(node)
        except _Pending:
            self.program.changed = True
            return BOTTOM, ["0"]

    def expr_Constant(self, node):
        value = node.value
        if value is None:
            return NONE, ["-1"]
        if type(value) is bool:
            return BOOL, [repr(value)]
        if type(value) is int and INT_MIN <= value <= INT_MAX:
            return INT, [repr(value)]
        if type(value) is float and math.isfinite(value):
            return FLOAT, [repr(value)]
        if type(value) is float and value == value and math.copysign(1.0, value) > 0:
            return FLOAT, ["math.inf"]
        if type(value) is float and value == value:
            return FLOAT, ["(-math.inf)"]
        if type(value) is float and struct.pack("<d", value) == struct.pack("<d", math.nan):
            return FLOAT, ["math.nan"]
        self.unsupported(f"constant {value!r}", node)

    def constant(self, value, node):
        return self.expr_Constant(ast.copy_location(ast.Constant(value=value), node))

    def constant_tuple(self, value, node):
        items = [self.constant_tuple(item, node) if type(item) is tuple else self.constant(item, node)
                 for item in value]
        return TupT(kind for kind, _ in items), [code for _, codes in items for code in codes]

    def expr_Name(self, node):
        if node.id in self.info.locals:
            self.bound_check(node, node.id)
            kind = self.info.vars.get(node.id, BOTTOM)
            return kind, (self.var_codes(node.id, kind) if kind != BOTTOM else ["0"])
        if node.id in self.namespace:
            value = self.namespace[node.id]
            if type(value) in (int, float, bool) or value is None:
                self.program.guard("const", self.namespace, node.id, value)
                return self.constant(value, node)
            if type(value) is tuple and _constant_tuple(value):
                # Immutable: its items are constants while the global holds it.
                self.program.guard("item", self.namespace, node.id, value)
                return self.constant_tuple(value, node)
            if type(value) is list or _is_ndarray(value) or (
                    not isinstance(value, (type, FunctionType, pytypes.ModuleType, pytypes.BuiltinFunctionType))
                    and type(value).__module__ != "builtins" and _object_problem(type(value)) is None):
                # An object or list held by a module global: loaded into its own slot
                # before each call and written back after, like an argument.
                return self.program.global_value(self.namespace, node.id, value)
        self.unsupported(f"name '{node.id}' used as a value", node)

    def is_math(self, node):
        return (isinstance(node, ast.Name) and node.id not in self.info.locals
                and self.namespace.get(node.id) is math)

    def expr_Attribute(self, node):
        if self.is_math(node.value):
            if node.attr not in MATH_CONSTANTS + ("nan",):
                self.unsupported(f"math.{node.attr}", node)
            self.program.guard("item", self.namespace, node.value.id, math)
            self.program.guard("const", math.__dict__, node.attr, getattr(math, node.attr))
            return self.constant(getattr(math, node.attr), node)
        member = self.module_member(node)
        if member is not None:
            return self.module_value(*member, node)
        owner = self.class_named(node.value)
        if owner is not None:
            return self.class_attribute(owner, node.attr, node)
        kind, codes = self.expr(node.value)
        if isinstance(kind, NdT):
            return self.nd_attribute(kind, codes, node.attr, node)
        fields, offset = self.field(kind, node, node.attr)
        if fields is None:
            if kind == NONE:
                self.fail("True")
            return BOTTOM, ["0"]
        base = self.handle(kind, codes, node)
        self.attr_check(kind, base, node.attr)
        found = fields[node.attr]
        return found, [self.temp(code) for code in self.slot(found, f"{base} + {offset}")]

    def expr_Subscript(self, node):
        kind, codes = self.expr(node.value)
        if isinstance(kind, NdT):
            self.program.arrays_used = True
            return self.nd_read(kind, codes, node.slice, node)
        if isinstance(kind, TupT):
            if kind.nullable:
                self.fail(f"not {codes[-1]}")
            if not (isinstance(node.slice, ast.Constant) and type(node.slice.value) is int
                    and -len(kind.items) <= node.slice.value < len(kind.items)):
                self.unsupported("a tuple index that is not a constant in range", node)
            position = node.slice.value % len(kind.items)
            start = sum(map(_width, kind.items[:position]))
            return kind.items[position], codes[start:start + _width(kind.items[position])]
        if kind in (BOTTOM, NONE):
            self.expr(node.slice) if not isinstance(node.slice, ast.Slice) else None
            if kind == NONE:
                # None[...] raises TypeError.
                self.fail("True")
            return BOTTOM, ["0"]
        if not isinstance(kind, ListT):
            self.unsupported(f"indexing {_describe(kind)}", node)
        if isinstance(node.slice, ast.Slice):
            if node.slice.step is not None or isinstance(kind, ArrT):
                self.unsupported("a slice with a step, or of an array", node)
            bounds = []
            for part in (node.slice.lower, node.slice.upper):
                if part is None:
                    bounds.append(None)
                    continue
                part_kind, part_codes = self.expr(part)
                if part_kind not in (INT, BOOL, BOTTOM):
                    self.unsupported(f"a slice bound that is {_describe(part_kind)}", node)
                bounds.append(self.as_int(part_kind, part_codes))
            low, high = bounds
            made = self.temp(f"list_slice(I, top, st, {codes[0]}, {low or 0}, {high or 0}, "
                             f"{low is not None}, {high is not None})")
            self.check()
            # A new list of the same items: it shares the item type of its source.
            return kind, [made]
        where = self.index((kind, codes), self.expr(node.slice), node)
        self.check_item(kind.elem, node)
        return kind.elem, [self.temp(code) for code in self.slot(kind.elem, where)]

    def expr_UnaryOp(self, node):
        if isinstance(node.op, ast.Not):
            return BOOL, [f"(not {self.cond(node.operand)})"]
        operand = self.expr(node.operand)
        if _is_np(operand[0]) and isinstance(node.op, (ast.USub, ast.UAdd)):
            if operand[0] in (NPB, NPBQ):
                self.unsupported(f"{type(node.op).__name__} of {_describe(operand[0])}", node)
            flag = _np_flag(*operand)
            kind, codes = self.expr_UnaryOp_plain(node, self.present(*operand))
            return self.np_result(kind, codes, flag)
        kind, codes = self.present(*operand)
        return self.expr_UnaryOp_plain(node, (kind, codes))

    def expr_UnaryOp_plain(self, node, operand):
        kind, codes = operand
        if kind == NONE:
            self.fail("True")
        if kind in (BOTTOM, NONE):
            return BOTTOM, ["0"]
        self.numeric(kind, node)
        if isinstance(node.op, ast.UAdd):
            return (INT, [self.as_int(kind, codes)]) if kind == BOOL else (kind, codes)
        if not isinstance(node.op, ast.USub):
            self.unsupported("this unary operator", node)
        if kind in (INT, BOOL):
            code = self.as_int(kind, codes)
            if _is_literal_int(code):
                return INT, [str(-int(code))]
            code = self.temp(code)
            self.fail(f"{code} == -{code} and {code} != 0")
            return INT, [f"(-{code})"]
        if kind == FLOAT:
            return FLOAT, [f"(-{codes[0]})"]
        if self.program.fast_mixed:
            return MIXED, [self.temp(f"(-{codes[0]})"), codes[1]]
        return MIXED, [self.temp(f"(0.0 - {codes[0]}) if {codes[1]} else (-{codes[0]})"), codes[1]]

    def expr_BinOp(self, node):
        op = type(node.op)
        if op is ast.Mult:
            for display, count in ((node.left, node.right), (node.right, node.left)):
                if isinstance(display, ast.List) and len(display.elts) == 1:
                    return self.repeated(display.elts[0], count, node, display is node.left)
        left = self.expr(node.left)
        if op is ast.Pow:
            if not (isinstance(node.right, ast.Constant) and type(node.right.value) is int and node.right.value == 2):
                self.unsupported("a power other than ** 2", node)
            held = left[0], [self.temp(code) for code in left[1]] if left[0] != BOTTOM else left[1]
            return self.binop(ast.Mult, held, held, node)
        right = self.expr(node.right)
        return self.binop(op, left, right, node)

    def repeated(self, item, count, node, item_first):
        """``[item] * count``: a new list with one value in every place."""
        first, second = (item, count) if item_first else (count, item)
        values = {}
        for part in (first, second):
            values[part] = self.expr(part)
        (ik, ic), (ck, cc) = values[item], values[count]
        if ck not in (INT, BOOL, BOTTOM):
            self.unsupported(f"a list repeated {_describe(ck)} times", node)
        if isinstance(ik, (ListT, TupT)) or ik == MIXED:
            self.unsupported(f"a repeated list of {_describe(ik)}", node)
        # A new list starts with its own item type; that is not a change to anything.
        made = ListT()
        made.cell.elem = ik
        amount = self.as_int(ck, cc) if ck != BOTTOM else "0"
        if ik == FLOAT:
            code = f"list_fill_f(F, I, top, st, {amount}, {ic[0]})"
        else:
            raw = self.as_int(ik, ic) if ik == BOOL else ic[0]
            code = f"list_fill(I, top, st, {amount}, {raw})"
        value = self.temp(code)
        self.check()
        return made, [value]

    def expr_List(self, node):
        made = ListT()
        items = [self.expr(item) for item in node.elts]
        for kind, _ in items:
            made.cell.elem = self.program.join(made.cell.elem, kind)
        value = self.temp(f"list_new(I, top, st, {len(items)}, {len(items)})")
        self.check()
        elem = made.elem
        self.check_item(elem, node)
        if items:
            data = self.temp(f"I[{value} + 2]")
            for position, (kind, codes) in enumerate(items):
                self.store(elem, f"{data} + {position}", self.coerce(kind, codes, elem))
        return made, [value]

    def expr_Tuple(self, node):
        items = [self.expr(item) for item in node.elts]
        # Held in temporaries, so ``a, b = b, a`` reads both before it writes either.
        codes = [self.temp(code) for _, item_codes in items for code in item_codes]
        return TupT(kind for kind, _ in items), codes

    def expr_IfExp(self, node):
        joined = self.program.join(self.peek(node.body), self.peek(node.orelse))
        if joined == BOTTOM:
            return BOTTOM, ["0"]
        self.counter += 1
        names = [f"t{self.counter}_{index}" for index in range(_width(joined))]
        test = self.cond(node.test)
        for branch, opener in ((node.body, f"if {test}:"), (node.orelse, "else:")):
            self.emit(opener)
            self.depth += 1
            kind, codes = self.expr(branch)
            for name, code in zip(names, self.coerce(kind, codes, joined)):
                self.emit(f"{name} = {code}")
            self.depth -= 1
        return joined, names

    def expr_BoolOp(self, node):
        kinds = [self.peek(value) for value in node.values]
        if any(kind not in (BOOL, BOTTOM) for kind in kinds):
            self.unsupported("and/or whose result is used as a value, on values that are not bool", node)
        return BOOL, [self.cond(node)]

    def expr_Compare(self, node):
        flags = []
        if len(node.ops) == 1 and type(node.ops[0]) in _COMPARISONS:
            left, right = self.expr(node.left), self.expr(node.comparators[0])
            flags = [_np_flag(*left), _np_flag(*right)]
            if flags != ["False", "False"]:
                code = self.compare(type(node.ops[0]), self.present(*left), self.present(*right), node)
                return self.np_result(BOOL, [code], self.temp(" or ".join(flags)) if "True" not in flags else "True")
            return BOOL, [self.compare(type(node.ops[0]), left, right, node)]
        left = self.expr(node.left)
        result = None
        for position, (op, comparator) in enumerate(zip(node.ops, node.comparators)):
            if position:
                self.emit(f"if {result}:")
                self.depth += 1
            right = self.expr(comparator)
            if len(node.ops) > 1 and (_is_np(left[0]) or _is_np(right[0])):
                self.unsupported("a chained comparison of numpy scalars", node)
            if len(node.ops) > 1:
                right = right[0], [self.temp(code) for code in right[1]]
            code = self.compare(type(op), left, right, node)
            if position:
                self.emit(f"{result} = {code}")
                self.depth -= 1
            elif len(node.ops) > 1:
                result = self.temp(code)
            else:
                return BOOL, [code]
            left = right
        return BOOL, [result]

    def compare(self, op, left, right, node):
        (lk, lc), (rk, rc) = left, right
        if BOTTOM in (lk, rk):
            return "False"
        if op in (ast.In, ast.NotIn) and isinstance(rk, ListT):
            found = self.contains(left, right, node)
            return found if op is ast.In else f"(not {found})"
        if op in (ast.Is, ast.IsNot) and NONE in (lk, rk):
            kind, codes = (rk, rc) if lk == NONE else (lk, lc)
            test = self.none_test(kind, codes)
            return test if op is ast.Is else f"(not {test})"
        if not (op in (ast.Is, ast.IsNot, ast.Eq, ast.NotEq) and isinstance(lk, ObjT) and isinstance(rk, ObjT)):
            (lk, lc), (rk, rc) = self.present(lk, lc), self.present(rk, rc)
        if NONE in (lk, rk) and op in _COMPARISONS and op not in (ast.Eq, ast.NotEq):
            # Ordering None raises TypeError.
            self.fail("True")
            return "False"

        def reference(kind):
            return kind == NONE or isinstance(kind, (ObjT, ListT))

        if op in (ast.Is, ast.IsNot, ast.Eq, ast.NotEq) and reference(lk) and reference(rk):
            if op in (ast.Eq, ast.NotEq):
                for kind in (lk, rk):
                    if isinstance(kind, ListT):
                        self.unsupported("comparing lists", node)
                    if isinstance(kind, ObjT) and any("__eq__" in vars(klass) or "__ne__" in vars(klass)
                                                      for cls in kind.classes for klass in cls.__mro__[:-1]):
                        self.unsupported(f"comparing '{_describe(kind)}' objects that define ==", node)
            return f"({lc[0]} {'==' if op in (ast.Is, ast.Eq) else '!='} {rc[0]})"
        if op not in _COMPARISONS:
            self.unsupported("this comparison", node)
        self.numeric(lk, node)
        self.numeric(rk, node)
        if lk in (INT, BOOL) and rk in (INT, BOOL):
            return f"({self.as_int(lk, lc)} {_COMPARISONS[op]} {self.as_int(rk, rc)})"
        # Python compares an int with a float exactly, not after rounding the int.
        return f"({self.as_float(lk, lc, exact=True)} {_COMPARISONS[op]} {self.as_float(rk, rc, exact=True)})"

    def contains(self, left, right, node):
        """``value in items`` for a list: each item, in order, is the value or equals
        it, as Python's list.__contains__ tests. Comparing numbers or objects without
        __eq__ runs no code, so the list cannot change while it is searched."""
        (lk, lc), (rk, rc) = left, right
        elem = rk.elem
        found = self.temp("False")
        if elem == BOTTOM:
            return found
        value = lk, [self.temp(code) for code in lc]
        if lk in (FLOAT, MIXED):
            # A NaN is in a list that holds that very object: identity, which the
            # heap does not keep for numbers.
            self.fail(f"{value[1][0]} != {value[1][0]}")
        held = self.temp(rc[0])
        data = self.temp(f"I[{held} + 2]")
        self.counter += 1
        step = f"t{self.counter}"
        self.emit(f"for {step} in range(I[{held}]):")
        self.depth += 1
        item = elem, [self.temp(code) for code in self.slot(elem, f"{data} + {step}")]
        if isinstance(elem, ObjT) or elem == NONE or isinstance(lk, ObjT) or lk == NONE:
            # Identity first; then == for objects, which compare() allows only
            # where no class defines it, so it is identity too.
            test = self.compare(ast.Is, item, value, node) if NONE in (elem, lk) else self.compare(ast.Eq, item, value, node)
        else:
            test = self.compare(ast.Eq, item, value, node)
        self.emit(f"if {test}:")
        self.emit(f"    {found} = True")
        self.emit("    break")
        self.depth -= 1
        return found

    # Calls

    def expr_Await(self, node):
        # Only ``await f(...)`` of a coroutine function in the region: its body never
        # suspends, so awaiting it at once is the same as calling a plain function.
        if not isinstance(node.value, ast.Call):
            self.unsupported("an await of something other than a call", node)
        self.awaited = node.value
        return self.expr(node.value)

    def expr_Call(self, node):
        try:
            return self.call_expr(node)
        except _Pending:
            self.program.changed = True
            return BOTTOM, ["0"]

    def call_expr(self, node):
        if node.keywords:
            self.unsupported("a keyword argument", node)
        func = node.func
        if isinstance(func, ast.Attribute):
            if self.is_math(func.value):
                self.program.guard("item", self.namespace, func.value.id, math)
                return self.math_call(func.attr, node)
            member = self.module_member(func)
            if member is not None:
                return self.call_value(member[1], f"{member[0].__name__}.{func.attr}", node)
            owner = self.class_named(func.value)
            if owner is not None:
                # ``Class.method(obj, ...)``: that class's function, called plainly.
                found = next((vars(klass)[func.attr] for klass in owner.__mro__[:-1] if func.attr in vars(klass)),
                             None)
                if not isinstance(found, FunctionType):
                    self.unsupported(f"'{owner.__name__}.{func.attr}' is not a plain function", node)
                self.program.guard("attr", owner, func.attr, found)
                callee = self.program.function(_unwrap(found), owner)
                return self.call(callee, self.call_args(node.args), node)
            if _super_call(node) is not None and self.info.defining is not None and (
                    "super" not in self.info.locals and "super" not in self.namespace
                    and self.builtins.get("super") is super):
                return self.super_call(func.attr, node)
            base = self.expr(func.value)
            if isinstance(base[0], RngT):
                return self.generator_call(base[1][0], func.attr, node)
            if isinstance(base[0], ListT):
                return self.list_method(base, func.attr, node)
            if base[0] == BOTTOM:
                [self.expr(arg) for arg in node.args]
                return BOTTOM, ["0"]
            if base[0] == NONE:
                self.fail("True")
                return BOTTOM, ["0"]
            if not isinstance(base[0], ObjT):
                self.unsupported(f"method '{func.attr}' of {_describe(base[0])}", node)
            receiver = self.temp(self.handle(base[0], base[1], node))
            return self.method_call(base[0], receiver, func.attr, self.call_args(node.args), node)
        if not isinstance(func, ast.Name) or func.id in self.info.locals:
            self.unsupported("a call of something that is not a named function, class or method", node)
        name = func.id
        if name in self.namespace:
            target = self.namespace[name]
            known = getattr(target, "__name__", None)
            if known in MATH and target is MATH[known]:
                self.program.guard("item", self.namespace, name, target)
                return self.math_call(known, node)
            if isinstance(target, type):
                self.program.guard("item", self.namespace, name, target)
                return self.construct(target, node)
            if isinstance(target, FunctionType):
                self.program.guard("item", self.namespace, name, target)
                callee = self.program.function(_unwrap(target))
                return self.call(callee, self.call_args(node.args), node)
            self.program.guard("item", self.namespace, name, target)
            return self.call_value(target, name, node)
        if getattr(builtins, name, None) is not None and self.builtins.get(name) is getattr(builtins, name):
            self.program.guard("builtin", self.namespace, name, self.builtins, getattr(builtins, name))
            return self.builtin(name, node)
        self.unsupported(f"a call of '{name}'", node)

    def class_named(self, node):
        """The class a bare name refers to, or None."""
        if isinstance(node, ast.Name) and node.id not in self.info.locals:
            value = self.namespace.get(node.id)
            if isinstance(value, type):
                self.program.guard("item", self.namespace, node.id, value)
                return value
        return None

    def class_attribute(self, owner, attr, node):
        """``Class.attr``: a constant, or an object or list held by the class."""
        definer = next((klass for klass in owner.__mro__ if attr in vars(klass)), None)
        if definer is None or definer is object:
            self.unsupported(f"'{owner.__name__}.{attr}'", node)
        for klass in owner.__mro__[:owner.__mro__.index(definer) + 1]:
            self.program.guard("own", klass, attr, vars(klass).get(attr))
        value = vars(definer)[attr]
        if type(value) in (int, float, bool) or value is None:
            return self.constant(value, node)
        if type(value) is list or _is_ndarray(value) or (not isinstance(value, (type, FunctionType, pytypes.ModuleType))
                                   and type(value).__module__ != "builtins"
                                   and _object_problem(type(value)) is None):
            return self.program.global_value(vars(definer), attr, value, key=(id(definer), attr))
        self.unsupported(f"'{owner.__name__}.{attr}', which holds {type(value).__name__}", node)

    def call_args(self, args):
        """Evaluated arguments; ``*t`` of a tuple adds its items."""
        out = []
        for arg in args:
            if isinstance(arg, ast.Starred):
                kind, codes = self.expr(arg.value)
                if kind == BOTTOM:
                    # Its type comes from a later pass; until then the call has none.
                    raise _Pending
                if not isinstance(kind, TupT) or kind.nullable:
                    self.unsupported(f"*{_describe(kind)} as arguments", arg)
                at = 0
                for item in kind.items:
                    out.append((item, codes[at:at + _width(item)]))
                    at += _width(item)
            else:
                out.append(self.expr(arg))
        return out

    def super_call(self, name, node):
        """``super().name(...)`` in a method: ``name`` looked up on the first
        argument's class after the class the method is defined in."""
        info, defining = self.info, self.info.defining
        me = info.params[0] if info.params else None
        if me is None or any(isinstance(item, ast.Name) and item.id == me and not isinstance(item.ctx, ast.Load)
                             for item in ast.walk(info.node)):
            self.unsupported("super() where the first argument is not a plain parameter", node)
        self.program.guard("builtin", self.namespace, "super", self.builtins, super)
        kind, codes = self.expr(ast.copy_location(ast.Name(id=me, ctx=ast.Load()), node))
        if kind == BOTTOM:
            raise _Pending
        if not isinstance(kind, ObjT) or kind.nullable or any(defining not in cls.__mro__ for cls in kind.classes):
            self.unsupported(f"super() on {_describe(kind)}", node)
        if name == "__init__" and not node.args and all(
                not any("__init__" in vars(klass) for klass in cls.__mro__[cls.__mro__.index(defining) + 1:-1])
                for cls in kind.classes):
            # object.__init__ with no arguments does nothing.
            return NONE, ["-1"]
        receiver = self.temp(codes[0])
        return self.method_call(kind, receiver, name, self.call_args(node.args), node, after=defining)

    def method_call(self, kind, receiver, name, args, node, after=None):
        """Call method ``name`` on an object of ``kind``. When its classes resolve the
        name to different functions, branch on the object's tag. With ``after``, the
        lookup starts past that class in each class's MRO, as super() does."""
        groups, missing = {}, []
        for cls in sorted(kind.classes, key=self.program.tag):
            mro = cls.__mro__[:-1]
            if after is not None:
                mro = mro[cls.__mro__.index(after) + 1:]
            found = next((vars(klass)[name] for klass in mro if name in vars(klass)), None)
            if found is None:
                missing.append(cls)
                continue
            if not isinstance(found, FunctionType):
                self.unsupported(f"'{cls.__name__}.{name}' is not a plain method", node)
            for klass in mro:
                # What each class defines itself decides which function runs.
                self.program.guard("own", klass, name, vars(klass).get(name))
            groups.setdefault(_unwrap(found), []).append(cls)
        if not groups:
            self.unsupported(f"'{_describe(kind)}' has no method '{name}'", node)
        callees = [(self.program.specialize(self.program.function(fn, classes[0]),
                                            [(ObjT(kind.cls, False, classes), [receiver])] + list(args)), classes)
                   for fn, classes in groups.items()]
        if len(callees) == 1 and not missing:
            callee, classes = callees[0]
            return self.call(callee, [(ObjT(kind.cls, False, classes), [receiver])] + args, node)
        joined = BOTTOM
        for callee, _ in callees:
            joined = self.program.join(joined, callee.ret)
        width = 0 if joined in (NONE, BOTTOM) else _width(joined)
        self.counter += 1
        results = [f"t{self.counter}_{index}" for index in range(width)]
        tag = self.temp(f"I[{receiver}]")
        for number, (callee, classes) in enumerate(callees):
            test = " or ".join(f"{tag} == {self.program.tag(cls)}" for cls in classes)
            self.emit(f"{'if' if number == 0 else 'elif'} {test}:")
            self.depth += 1
            kind_i, codes_i = self.call(callee, [(ObjT(kind.cls, False, classes), [receiver])] + list(args), node)
            if width:
                for result, code in zip(results, self.coerce(kind_i, codes_i, joined)):
                    self.emit(f"{result} = {code}")
            self.depth -= 1
        self.emit("else:")
        self.depth += 1
        # A class without the method: Python raises AttributeError.
        self.emit("st[0] = 1")
        self.emit(f"top[3] = {self.where()}")
        self.emit(self.bail())
        self.depth -= 1
        if joined in (NONE, BOTTOM):
            return joined, (["-1"] if joined == NONE else ["0"])
        return joined, results

    def call(self, callee, args, node):
        if any(kind == BOTTOM for kind, _ in args):
            # An argument not typed in this pass would get a copy of its own typed
            # from nothing: call once it is known.
            raise _Pending
        callee = self.program.specialize(callee, args)
        fn = callee.fn
        if callee.coroutine != (node is getattr(self, "awaited", None)):
            self.unsupported(f"'{fn.__qualname__}' called without await, or an await of a plain function", node)
        missing = len(callee.params) - len(args)
        defaults = fn.__defaults__ or ()
        if missing < 0 or missing > len(defaults):
            self.unsupported(f"a call of '{fn.__qualname__}' with the wrong number of arguments", node)
        if missing:
            self.program.guard("attr", fn, "__defaults__", defaults)
            args = args + [self.constant(value, node) for value in defaults[len(defaults) - missing:]]
        passed = []
        for name, (kind, codes) in zip(callee.params, args):
            wanted = self.program.widen(callee.vars, name, kind)
            coerced = self.coerce(kind, codes, wanted)
            # A literal argument would make Numba compile a second version of a
            # recursive function, which its disk cache cannot reload.
            passed += _typed(wanted, coerced) if callee.recursive else coerced
        if callee not in self.program.order:
            self.program.order.append(callee)
        self.program.calls.setdefault(self.info, set()).add(callee)
        invoke = f"{callee.name}(F, I, top, st{''.join(', ' + code for code in passed)})"
        if callee.recursive:
            self.emit("top[1] += 1")
            self.fail("top[1] > top[2]")
        kind = callee.ret
        if kind in (NONE, BOTTOM):
            self.emit(invoke)
            self.check()
            codes = ["-1"] if kind == NONE else ["0"]
        elif callee.constant is not None:
            # Every return gives the same constant: use it, so tests on it fold.
            self.emit(invoke)
            self.check()
            codes = list(callee.constant)
        else:
            self.counter += 1
            codes = [f"t{self.counter}_{index}" for index in range(_width(kind))]
            self.emit(f"{', '.join(codes)} = {invoke}")
            self.check()
        if callee.recursive:
            self.emit("top[1] -= 1")
        return kind, codes

    def construct(self, cls, node):
        fields = self.program.register(cls)
        args = self.call_args(node.args)
        made = self.temp(f"alloc(I, top, st, {self.program.layout(cls)[1]})")
        self.check()
        if self.program.polymorphic(_root(cls)):
            self.emit(f"I[{made}] = {self.program.tag(cls)}")
        init = getattr(cls, "__init__")
        if init is object.__init__:
            if args:
                self.unsupported(f"arguments to '{cls.__name__}', which has no __init__", node)
        else:
            callee = self.program.function(_unwrap(init), cls)
            self.call(callee, [(ObjT(cls), [made])] + args, node)
        del fields
        return ObjT(cls), [made]

    def math_call(self, name, node):
        if name in _MATH_EXTRA and getattr(math, name, None) is _MATH_EXTRA[name]:
            return self.math_extra(name, node)
        if name not in MATH or getattr(math, name, None) is not MATH[name] or len(node.args) != 1:
            self.unsupported(f"math.{name}", node)
        self.program.guard("item", math.__dict__, name, MATH[name])
        kind, codes = self.present(*self.expr(node.args[0]))
        if kind == BOTTOM:
            return BOTTOM, ["0"]
        self.numeric(kind, node)
        value = self.temp(self.as_float(kind, codes))
        self.math_used.add(name)
        if name == "sqrt":
            self.fail(f"{value} < 0.0")
            return FLOAT, [self.temp(f"math.sqrt({value})")]
        if name == "fabs":
            return FLOAT, [f"math.fabs({value})"]
        result = self.temp(f"math.{name}({value})")
        # Python raises where the C function gives NaN from a number, or an infinity
        # from a finite one.
        self.fail(f"(math.isnan({result}) and not math.isnan({value})) or "
                  f"(math.isinf({result}) and not math.isinf({value}))")
        return FLOAT, [result]

    def builtin(self, name, node):
        if name == "isinstance" and len(node.args) == 2:
            return self.isinstance_test(node)
        raw = [self.expr(arg) for arg in node.args]
        if name == "len" and len(raw) == 1 and isinstance(raw[0][0], NdT):
            return INT, [self.nd_length(*raw[0], node)]
        if name in ("abs", "min", "max") and any(_is_np(kind) for kind, _ in raw):
            if name == "abs" and len(raw) == 1 and raw[0][0] in (NPF, NPI, NPFQ, NPIQ):
                flag = _np_flag(*raw[0])
                return self.np_result(*self.builtin_plain(name, [self.present(*raw[0])], node), flag)
            self.unsupported(f"{name}() of numpy scalars", node)
        args = [self.present(*item) for item in raw]
        return self.builtin_plain(name, args, node)

    def builtin_plain(self, name, args, node):
        if any(kind == BOTTOM for kind, _ in args):
            return BOTTOM, ["0"]
        if name == "len" and len(args) == 1 and isinstance(args[0][0], ListT):
            return INT, [self.temp(f"I[{args[0][1][0]}]")]
        if name == "len" and len(args) == 1 and isinstance(args[0][0], ObjT):
            kind, codes = args[0]
            receiver = self.temp(self.handle(kind, codes, node))
            return INT, [self.length(ObjT(kind.cls, False, kind.classes), receiver, node)]
        if name == "float" and len(args) == 1 and args[0][0] in (INT, FLOAT, BOOL, MIXED):
            return FLOAT, [self.as_float(*args[0])]
        if name == "int" and len(args) == 1 and args[0][0] in (INT, BOOL):
            return INT, [self.as_int(*args[0])]
        if name == "int" and len(args) == 1 and args[0][0] == FLOAT:
            value = self.temp(args[0][1][0])
            self.fail(f"not ({-2.0 ** 63!r} < {value} < {2.0 ** 63!r})")
            return INT, [self.temp(f"np.int64({value})")]
        if name == "abs" and len(args) == 1 and args[0][0] in (INT, BOOL):
            value = self.temp(self.as_int(*args[0]))
            self.fail(f"{value} == -{value} and {value} != 0")
            return INT, [f"abs({value})"]
        if name == "abs" and len(args) == 1 and args[0][0] == FLOAT:
            return FLOAT, [f"math.fabs({args[0][1][0]})"]
        if name in ("min", "max") and len(args) >= 2 and len({kind for kind, _ in args}) == 1 and (
                args[0][0] in (INT, FLOAT)):
            # Python returns the first of equal arguments.
            best = self.temp(args[0][1][0])
            for _, codes in args[1:]:
                other = self.temp(codes[0])
                best = self.temp(f"{other} if {other} {'<' if name == 'min' else '>'} {best} else {best}")
            return args[0][0], [best]
        if name == "int" and len(args) == 1 and args[0][0] == MIXED:
            value = self.temp(args[0][1][0])
            self.fail(f"not ({-2.0 ** 63!r} < {value} < {2.0 ** 63!r})")
            return INT, [self.temp(f"np.int64({value})")]
        if name == "abs" and len(args) == 1 and args[0][0] == MIXED:
            return MIXED, [self.temp(f"math.fabs({args[0][1][0]})"), args[0][1][1]]
        if name in ("min", "max") and len(args) >= 2 and all(kind in (INT, FLOAT, MIXED) for kind, _ in args):
            # Ints and floats together: Python compares the values exactly and keeps
            # the first of equal ones, with its type.
            best, flag = (self.temp(code) for code in self.as_mixed(*args[0]))
            for kind, codes in args[1:]:
                value, other = (self.temp(code) for code in self.as_mixed(kind, codes))
                better = self.temp(f"{value} {'<' if name == 'min' else '>'} {best}")
                best = self.temp(f"{value} if {better} else {best}")
                flag = self.temp(f"{other} if {better} else {flag}")
            return MIXED, [best, flag]
        self.unsupported(f"{name}() on {', '.join(_describe(kind) for kind, _ in args) or 'nothing'}", node)

    def isinstance_test(self, node):
        wanted = self.class_named(node.args[1])
        if wanted is None:
            self.unsupported("isinstance() with something other than one class", node)
        kind, codes = self.expr(node.args[0])
        if kind in (NONE, BOTTOM) or kind in (INT, FLOAT, BOOL, MIXED) or isinstance(kind, ListT):
            # None, numbers and lists are never instances of a class written in Python.
            return BOOL, ["False"]
        if not isinstance(kind, ObjT):
            self.unsupported(f"isinstance() of {_describe(kind)}", node)
        matching = [cls for cls in kind.classes if issubclass(cls, wanted)]
        if not matching:
            return BOOL, ["False"]
        handle = self.temp(codes[0])
        tests = []
        if kind.nullable:
            tests.append(f"{handle} >= 0")
        if len(matching) < len(kind.classes):
            tests.append("(" + " or ".join(f"I[{handle}] == {self.program.tag(cls)}" for cls in matching) + ")")
        return BOOL, [self.temp(" and ".join(tests)) if tests else "True"]

    # Objects that define their own truth or length

    def truth_hook(self, kind, node):
        """"__bool__" or "__len__" if the classes of ``kind`` decide truth by that
        method, None if by being an object; the same for every class, or refused."""
        hooks = set()
        for cls in kind.classes:
            names = [klass for klass in cls.__mro__[:-1] for name in ("__bool__", "__len__") if name in vars(klass)]
            for klass in cls.__mro__[:-1]:
                for name in ("__bool__", "__len__"):
                    self.program.guard("own", klass, name, vars(klass).get(name))
            found = None
            for klass in cls.__mro__[:-1]:
                if "__bool__" in vars(klass):
                    found = "__bool__"
                    break
            if found is None and names:
                found = "__len__"
            hooks.add(found)
        if len(hooks) > 1:
            self.unsupported(f"the truth of '{_describe(kind)}', whose classes decide it differently", node)
        return hooks.pop()

    def length(self, kind, receiver, node):
        """``len(obj)``: its __len__, which must give an int of at least 0."""
        result, codes = self.method_call(kind, receiver, "__len__", [], node)
        if result == BOTTOM:
            return "0"
        if result not in (INT, BOOL):
            self.unsupported(f"__len__ of '{_describe(kind)}' giving {_describe(result)}", node)
        value = self.temp(self.as_int(result, codes))
        self.fail(f"{value} < 0")
        return value

    def object_truth(self, kind, codes, hook, node):
        """The truth of an object of a class with __bool__ or __len__."""
        value = self.temp("False")
        handle = self.temp(codes[0])
        plain = ObjT(kind.cls, False, kind.classes)
        if kind.nullable:
            self.emit(f"if {handle} >= 0:")
            self.depth += 1
        if hook == "__len__":
            self.emit(f"{value} = {self.length(plain, handle, node)} != 0")
        else:
            result, found = self.method_call(plain, handle, "__bool__", [], node)
            if result not in (BOOL, BOTTOM):
                self.unsupported(f"__bool__ of '{_describe(kind)}' giving {_describe(result)}", node)
            self.emit(f"{value} = {found[0] if result == BOOL else 'False'}")
        if kind.nullable:
            self.depth -= 1
        return value

    # numpy scalars and arrays

    def np_result(self, kind, codes, flag):
        """A Python number of ``kind`` made a numpy scalar where ``flag`` holds."""
        if kind == BOTTOM or flag == "False":
            return kind, codes
        if kind not in _NP_DEFINITE:
            self.unsupported(f"{_describe(kind)} that may be a numpy scalar", None)
        if flag == "True":
            return _NP_DEFINITE[kind], codes[:1]
        return _NP_MAYBE[kind], [codes[0], flag]

    def np_binop(self, op, left, right, node):
        """Arithmetic with a numpy scalar: the Python result, of numpy type. While
        results stay exact the values agree; where numpy would warn and go on
        (division by zero, int overflow) the Python form hands the call back."""
        for kind, _ in (left, right):
            if kind in (NPB, NPBQ):
                self.unsupported(f"arithmetic on {_describe(kind)}", node)
        flags = [_np_flag(*left), _np_flag(*right)]
        kind, codes = self.binop(op, self.present(*left), self.present(*right), node)
        flag = "True" if "True" in flags else self.temp(" or ".join(flags))
        return self.np_result(kind, codes, flag)

    def nd_field(self, h, kind, part, k=0):
        """The slot code of an array block's address, a shape, a stride or its root."""
        offset = {"address": 0, "shape": 1 + k, "stride": 1 + kind.ndim + k, "root": 1 + 2 * kind.ndim}[part]
        return f"I[{h} + {offset}]" if offset else f"I[{h}]"

    def nd_length(self, kind, codes, node):
        return self.temp(self.nd_field(codes[0], kind, "shape", 0))

    def nd_attribute(self, kind, codes, attr, node):
        h = codes[0]
        if attr == "shape":
            return TupT([INT] * kind.ndim), [self.temp(self.nd_field(h, kind, "shape", k)) for k in range(kind.ndim)]
        if attr == "ndim":
            return INT, [str(kind.ndim)]
        if attr == "size":
            return INT, [self.temp(" * ".join(self.nd_field(h, kind, "shape", k) for k in range(kind.ndim)))]
        self.unsupported(f"attribute '{attr}' of an array", node)

    def nd_indices(self, index, node):
        """The evaluated integer indices of ``array[index]``."""
        parts = index.elts if isinstance(index, ast.Tuple) else [index]
        for part in parts:
            if isinstance(part, (ast.Slice, ast.Starred)) or (isinstance(part, ast.Constant) and part.value in (None, ...)):
                self.unsupported("an array index that is not an int", node)
        return [self.expr(part) for part in parts]

    def nd_locate(self, kind, codes, index, node):
        """(block, address temp, axes used) for ``array[index]`` with integer
        indices; ``index`` is an expression or a list of evaluated indices."""
        parts = index if isinstance(index, list) else self.nd_indices(index, node)
        if len(parts) > kind.ndim:
            self.unsupported("more indices than the array has dimensions", node)
        h = self.temp(codes[0])
        offsets = []
        for axis, (part_kind, part_codes) in enumerate(parts):
            if part_kind in (NPI, NPIQ):
                part_kind, part_codes = self.present(part_kind, part_codes)
            if part_kind == BOTTOM:
                self.program.changed = True
                part_kind, part_codes = INT, ["0"]
            if part_kind != INT:
                # A bool indexes as a mask, a float raises.
                self.unsupported(f"an array index that is {_describe(part_kind)}", node)
            size = self.temp(self.nd_field(h, kind, "shape", axis))
            at = self.temp(part_codes[0])
            self.emit(f"if {at} < 0:")
            self.emit(f"    {at} += {size}")
            self.fail(f"{at} < 0 or {at} >= {size}")
            offsets.append(f"{at} * {self.nd_field(h, kind, 'stride', axis)}")
        width = 1 if kind.dtype == "bool" else 8
        address = self.temp(f"{self.nd_field(h, kind, 'address')} + {width} * ({' + '.join(offsets)})")
        return h, address, len(parts)

    def nd_read(self, kind, codes, index, node):
        h, address, used = self.nd_locate(kind, codes, index, node)
        if used == kind.ndim:
            if kind.dtype == "float64":
                return NPF, [self.temp(f"nd_ld_f8({address})")]
            if kind.dtype == "int64":
                return NPI, [self.temp(f"nd_ld_i8({address})")]
            return NPB, [self.temp(f"nd_ld_b1({address}) != 0")]
        # A view of the remaining axes, on the same memory.
        rest = NdT(kind.dtype, kind.ndim - used, kind.writable)
        view = self.temp(f"alloc(I, top, st, {2 + 2 * rest.ndim})")
        self.check()
        self.emit(f"I[{view}] = {address}")
        for k in range(rest.ndim):
            self.emit(f"{self.nd_field(view, rest, 'shape', k)} = {self.nd_field(h, kind, 'shape', used + k)}")
            self.emit(f"{self.nd_field(view, rest, 'stride', k)} = {self.nd_field(h, kind, 'stride', used + k)}")
        self.emit(f"{self.nd_field(view, rest, 'root')} = {self.nd_field(h, kind, 'root')}")
        return rest, [view]

    def nd_write(self, kind, address, value, node):
        """Store ``value`` at ``address`` as numpy converts it to the array's dtype."""
        self.program.arrays_written = True
        value_kind, value_codes = self.present(*value)
        if value_kind == BOTTOM:
            return
        if not kind.writable:
            # Python raises ValueError: the array is read-only.
            self.fail("True")
            return
        if value_kind not in (INT, FLOAT, BOOL, MIXED):
            self.unsupported(f"storing {_describe(value_kind)} in an array", node)
        if kind.dtype == "float64":
            self.emit(f"nd_st_f8({address}, {self.as_float(value_kind, value_codes)})")
        elif kind.dtype == "int64":
            if value_kind in (INT, BOOL):
                self.emit(f"nd_st_i8({address}, {self.as_int(value_kind, value_codes)})")
            else:
                number = self.temp(value_codes[0])
                # numpy raises for NaN and for floats outside 64 bits, else truncates.
                self.fail(f"not ({number} > -9.2e18 and {number} < 9.2e18)")
                self.emit(f"nd_st_i8({address}, np.int64({number}))")
        else:
            self.emit(f"nd_st_b1({address}, np.uint8(1 if {self.truth(value_kind, value_codes, node)} else 0))")

    def nd_store(self, base, index, value, node):
        kind, codes = base
        h, address, used = self.nd_locate(kind, codes, index, node)
        if used != kind.ndim:
            self.unsupported("assigning to part of an array", node)
        self.nd_write(kind, address, value, node)

    def nd_augment(self, base, index, op, operand, node):
        kind, codes = base
        h, address, used = self.nd_locate(kind, codes, index, node)
        if used != kind.ndim:
            self.unsupported("an in-place operator on part of an array", node)
        loads = {"float64": (NPF, "nd_ld_f8({})"), "int64": (NPI, "nd_ld_i8({})"), "bool": (NPB, "nd_ld_b1({}) != 0")}
        current_kind, load = loads[kind.dtype]
        current = current_kind, [self.temp(load.format(address))]
        self.nd_write(kind, address, self.binop(op, current, self.expr(operand), node), node)

    def nd_loop(self, node, kind, codes):
        """``for x in array``: its items (rows of a 2-d array), over its length at the start."""
        held = self.temp(codes[0])
        count, position = self.temp(self.nd_field(held, kind, "shape", 0)), self.temp("0")
        self.emit("while True:")
        self.depth += 1
        self.emit(f"if {position} >= {count}:")
        self.emit("    break")
        item = self.nd_read(kind, [held], [(INT, [position])], node)
        self.emit(f"{position} += 1")
        self.bind(node.target, item, node)
        self.body(node.body)
        self.depth -= 1

    def np_call(self, target, node):
        """A numpy function on scalars, or None if ``target`` is none of them."""
        import numpy as np

        table = {np.float64: "float64", np.int64: "int64", np.sqrt: "sqrt", np.abs: "abs", np.fabs: "fabs",
                 np.floor: "floor", np.ceil: "ceil", np.trunc: "trunc", np.isnan: "isnan", np.isinf: "isinf",
                 np.isfinite: "isfinite", np.minimum: "minimum", np.maximum: "maximum"}
        try:
            name = table.get(target)
        except TypeError:
            return None
        if name is None:
            return None
        if node.keywords:
            self.unsupported(f"numpy.{name} with keyword arguments", node)
        args = [self.present(*self.expr(arg)) for arg in node.args]
        if any(kind == BOTTOM for kind, _ in args):
            return BOTTOM, ["0"]
        wanted = 2 if name in ("minimum", "maximum") else 1
        if len(args) != wanted or any(kind not in (INT, FLOAT, BOOL) for kind, _ in args):
            self.unsupported(f"numpy.{name} of {', '.join(_describe(kind) for kind, _ in args)}", node)
        (kind, codes) = args[0]
        if name == "int64":
            if kind in (INT, BOOL):
                return NPI, [self.as_int(kind, codes)]
            number = self.temp(codes[0])
            self.fail(f"not ({number} > -9.2e18 and {number} < 9.2e18)")
            return NPI, [self.temp(f"np.int64({number})")]
        if name in ("minimum", "maximum"):
            (other_kind, other_codes) = args[1]
            sign = "<=" if name == "minimum" else ">="
            if {kind, other_kind} <= {INT, BOOL}:
                a, b = self.temp(self.as_int(kind, codes)), self.temp(self.as_int(other_kind, other_codes))
                return NPI, [self.temp(f"{a} if {a} {sign} {b} else {b}")]
            a = self.temp(self.as_float(kind, codes))
            b = self.temp(self.as_float(other_kind, other_codes))
            # numpy keeps a NaN from either side, and the first of equal values.
            return NPF, [self.temp(f"{a} if ({a} {sign} {b} or {a} != {a}) else {b}")]
        if name == "abs" and kind in (INT, BOOL):
            number = self.temp(self.as_int(kind, codes))
            # numpy wraps abs of the smallest int; Python does not.
            self.fail(f"{number} == -{number} and {number} != 0")
            return NPI, [f"abs({number})"]
        number = self.temp(self.as_float(kind, codes))
        if name == "float64":
            return NPF, [number]
        if name in ("isnan", "isinf", "isfinite"):
            return NPB, [self.temp(f"math.{name}({number})")]
        if name == "sqrt":
            # numpy warns and gives NaN below zero.
            self.fail(f"{number} < 0.0")
            return NPF, [self.temp(f"math.sqrt({number})")]
        if name in ("abs", "fabs"):
            return NPF, [self.temp(f"math.fabs({number})")]
        return NPF, [self.temp(f"np.{name}({number})")]

    # Module globals: modules, their functions and constants, and random.Random

    def module_member(self, node):
        """(module, value) for ``mod.attr`` where ``mod`` is a module held by a global
        (or a module attribute of one, as in ``os.path``), else None. The global and
        the module's attribute are guarded, so rebinding either sends calls back."""
        if not isinstance(node, ast.Attribute):
            return None
        base = node.value
        if isinstance(base, ast.Name):
            if base.id in self.info.locals:
                return None
            module = self.namespace.get(base.id)
            if not isinstance(module, pytypes.ModuleType):
                return None
            self.program.guard("item", self.namespace, base.id, module)
        else:
            outer = self.module_member(base)
            if outer is None or not isinstance(outer[1], pytypes.ModuleType):
                return None
            module = outer[1]
        space = vars(module)
        if node.attr not in space:
            self.unsupported(f"'{module.__name__}.{node.attr}'", node)
        value = space[node.attr]
        self.program.guard("item", space, node.attr, value)
        return module, value

    def module_value(self, module, value, node):
        """The value of a module's attribute read in compiled code."""
        space = vars(module)
        if type(value) in (int, float, bool) or value is None:
            self.program.guard("const", space, node.attr, value)
            return self.constant(value, node)
        if type(value) is list or type(value) is random.Random or _is_ndarray(value) or (
                not isinstance(value, (type, FunctionType, pytypes.ModuleType, pytypes.BuiltinFunctionType))
                and type(value).__module__ != "builtins" and _object_problem(type(value)) is None):
            return self.program.global_value(space, node.attr, value)
        self.unsupported(f"'{module.__name__}.{node.attr}', which holds {type(value).__name__}", node)

    def call_value(self, target, label, node):
        """A call of ``target``, a module global or module attribute the caller has
        guarded: a function, a class, a math or operator function, or a method of a
        random.Random generator held by a module (``random.random``)."""
        known = getattr(target, "__name__", None)
        if known in MATH and target is MATH[known]:
            return self.math_call(known, node)
        if known in _MATH_EXTRA and target is _MATH_EXTRA[known]:
            return self.math_extra(known, node)
        if type(target).__module__ == "numpy" or getattr(target, "__module__", None) == "numpy":
            found = self.np_call(target, node)
            if found is not None:
                return found
            self.unsupported(f"numpy function '{label}'", node)
        if isinstance(target, type):
            return self.construct(target, node)
        if isinstance(target, FunctionType):
            callee = self.program.function(_unwrap(target))
            return self.call(callee, self.call_args(node.args), node)
        if type(target) in (MethodType, pytypes.BuiltinMethodType) and type(
                getattr(target, "__self__", None)) is random.Random:
            # random.randrange is a method of a hidden generator; random.random and
            # random.getrandbits are its C methods.
            name = target.__name__
            if type(target) is MethodType and getattr(random.Random, name, None) is not target.__func__ or (
                    type(target) is not MethodType and name not in ("random", "getrandbits")):
                self.unsupported(f"'{label}', which is not a method of random.Random", node)
            generator = target.__self__
            holders = self.program.__dict__.setdefault("generator_holders", {})
            holder = holders.setdefault(id(generator), {"gen": generator})
            _, codes = self.program.global_value(holder, "gen", generator, key=("rng", id(generator)))
            return self.generator_call(codes[0], name, node)
        operator_node = _operator_node(target, node)
        if operator_node is not None:
            return self.expr(operator_node)
        self.unsupported(f"a call of '{label}'", node)

    def math_extra(self, name, node):
        """math.floor, ceil and trunc (an int, or a fallback outside 64 bits) and
        math.isnan, isinf and isfinite."""
        if len(node.args) != 1 or node.keywords:
            self.unsupported(f"math.{name} with other than one argument", node)
        self.program.guard("item", math.__dict__, name, _MATH_EXTRA[name])
        kind, codes = self.present(*self.expr(node.args[0]))
        if kind == BOTTOM:
            return BOTTOM, ["0"]
        self.numeric(kind, node)
        if name in ("isnan", "isinf", "isfinite"):
            if kind in (INT, BOOL):
                return BOOL, ["True" if name == "isfinite" else "False"]
            return BOOL, [self.temp(f"math.{name}({codes[0]})")]
        if kind in (INT, BOOL):
            return INT, [self.as_int(kind, codes)]
        value = self.temp(codes[0])
        # NaN fails both tests; Python raises for it and for infinities.
        self.fail(f"not ({value} > -9.2e18 and {value} < 9.2e18)")
        return INT, [self.temp(f"np.int64(math.{name}({value}))")]

    def generator_call(self, handle, name, node):
        """Method ``name`` of the random.Random whose block is at ``handle``, as
        Lib/random.py defines it, on the Mersenne Twister in recompyler._rng."""
        from . import _rng

        if name not in _rng.METHODS or node.keywords:
            self.unsupported(f"random method '{name}'" + (" with keyword arguments" if node.keywords else ""), node)
        for cls, attr, found in _rng.guards():
            self.program.guard("attr", cls, attr, found)
        self.program.rng_used = True
        args = [self.present(*self.expr(arg)) for arg in node.args]
        if any(kind == BOTTOM for kind, _ in args):
            return BOTTOM, ["0"]
        h = self.temp(handle)
        count = len(args)

        def whole(position):
            kind, codes = args[position]
            if kind not in (INT, BOOL):
                self.unsupported(f"random.{name}() of {_describe(kind)}", node)
            return self.temp(self.as_int(kind, codes))

        if name == "random" and count == 0:
            return FLOAT, [self.temp(f"mt_random(I, {h})")]
        if name == "getrandbits" and count == 1:
            bits = whole(0)
            # Python raises below 0; at 64 bits and up the result may not fit.
            self.fail(f"{bits} < 0 or {bits} > 63")
            return INT, [self.temp(f"mt_bits(I, {h}, {bits})")]
        if name == "randrange" and count == 1:
            stop = whole(0)
            self.fail(f"{stop} <= 0")
            return INT, [self.temp(f"mt_below(I, {h}, {stop})")]
        if name == "randrange" and count in (2, 3):
            start, stop = whole(0), whole(1)
            width = self.temp(f"sub_i(st, {stop}, {start})")
            self.check()
            unit = count == 2 or (isinstance(node.args[2], ast.Constant) and type(node.args[2].value) is int
                                  and node.args[2].value == 1)
            if unit:
                if count == 3:
                    whole(2)
                self.fail(f"{width} <= 0")
                return INT, [self.temp(f"{start} + mt_below(I, {h}, {width})")]
            step = whole(2)
            self.fail(f"{step} == 0")
            padded = self.temp(f"add_i(st, {width}, {step} - 1) if {step} > 0 else add_i(st, {width}, {step} + 1)")
            self.check()
            n = self.temp(f"floordiv_i(st, {padded}, {step})")
            self.check()
            self.fail(f"{n} <= 0")
            offset = self.temp(f"mul_i(st, {step}, mt_below(I, {h}, {n}))")
            self.check()
            value = self.temp(f"add_i(st, {start}, {offset})")
            self.check()
            return INT, [value]
        if name == "randint" and count == 2:
            low, high = whole(0), whole(1)
            self.fail(f"{high} < {low}")
            span = self.temp(f"sub_i(st, {high}, {low})")
            self.check()
            size = self.temp(f"add_i(st, {span}, 1)")
            self.check()
            return INT, [self.temp(f"{low} + mt_below(I, {h}, {size})")]
        if name == "uniform" and count == 2:
            low, high = ((kind, [self.temp(code) for code in codes]) for kind, codes in args)
            difference = self.binop(ast.Sub, high, low, node)
            drawn = FLOAT, [self.temp(f"mt_random(I, {h})")]
            return self.binop(ast.Add, low, self.binop(ast.Mult, difference, drawn, node), node)
        if name in ("choice", "shuffle", "sample") and count in (1, 2):
            kind, codes = args[0]
            if type(kind) is not ListT:
                self.unsupported(f"random.{name}() of {_describe(kind)}", node)
            sequence = self.temp(codes[0])
            if name == "choice" and count == 1:
                size = self.temp(f"I[{sequence}]")
                self.fail(f"{size} == 0")
                self.check_item(kind.elem, node)
                where = self.temp(f"I[{sequence} + 2] + mt_below(I, {h}, {size})")
                return kind.elem, [self.temp(code) for code in self.slot(kind.elem, where)]
            if name == "shuffle" and count == 1:
                _find(kind.cell).mutated = True
                self.emit(f"mt_shuffle(I, {h}, {sequence})")
                return NONE, ["-1"]
            if name == "sample" and count == 2:
                wanted = whole(1)
                self.math_used.add("log")
                made = self.temp(f"mt_sample(I, top, st, {h}, {sequence}, {wanted})")
                self.check()
                # A new list of the population's items: it shares their type.
                return kind, [made]
        if name == "seed" and count == 1:
            value = whole(0)
            self.fail(f"{value} == {INT_MIN}")
            self.emit(f"mt_seed(I, {h}, {value})")
            return NONE, ["-1"]
        self.unsupported(f"random.{name}() with {count} arguments", node)

    def list_method(self, base, name, node):
        (kind, codes), cell = base, _find(base[0].cell)
        if isinstance(kind, ArrT):
            self.unsupported(f"array method '{name}'", node)
        args = [self.expr(arg) for arg in node.args]
        if name == "append" and len(args) == 1:
            item_kind, item_codes = args[0]
            self.program.widen_cell(cell, item_kind)
            cell.mutated = True
            elem = kind.elem
            self.check_item(elem, node)
            where = self.temp(f"list_room(I, top, st, {codes[0]})")
            self.check()
            self.store(elem, where, self.coerce(item_kind, item_codes, elem))
            return NONE, ["-1"]
        if name == "pop" and not args:
            cell.mutated = True
            size = self.temp(f"I[{codes[0]}]")
            self.fail(f"{size} == 0")
            self.check_item(kind.elem, node)
            value = [self.temp(code) for code in self.slot(kind.elem, f"I[{codes[0]} + 2] + {size} - 1")]
            self.emit(f"I[{codes[0]}] = {size} - 1")
            return kind.elem, value
        self.unsupported(f"list method '{name}'", node)

    # Statements

    def body(self, statements):
        before = len(self.lines)
        for statement in statements:
            method = getattr(self, "do_" + type(statement).__name__, None)
            if method is None:
                self.unsupported(type(statement).__name__, statement)
            self.line = statement.lineno
            method(statement)
        if len(self.lines) == before:
            self.emit("pass")

    def block(self, opener, statements):
        self.emit(opener)
        self.depth += 1
        self.body(statements)
        self.depth -= 1

    def do_Pass(self, node):
        pass

    def do_Break(self, node):
        self.leave_check(node)
        if self.loop_flags and self.loop_flags[-1] is not None:
            self.emit(f"{self.loop_flags[-1]} = True")
        self.emit("break")

    def loop_else(self, node, emit_loop):
        """A loop, then its else block, which runs unless a break left the loop."""
        flag = None
        if node.orelse:
            flag = self.temp("False")
        self.loop_flags.append(flag)
        try:
            emit_loop()
        finally:
            self.loop_flags.pop()
        if node.orelse:
            self.block(f"if not {flag}:", node.orelse)

    def do_Continue(self, node):
        self.leave_check(node)
        self.emit("continue")

    def leave_check(self, node):
        if self.finals and self.finals[-1][1] == self.loop_depth:
            self.unsupported("break or continue out of a try ... finally", node)

    def do_Try(self, node):
        if node.handlers or node.orelse:
            self.try_except(node)
            return
        if any(isinstance(item, (ast.Return, ast.Break, ast.Continue))
               for statement in node.finalbody for item in ast.walk(statement)):
            self.unsupported("return, break or continue in a finally block", node)
        # An exception hands the whole call back to Python, so the finally block runs
        # only on the way out by return (in do_Return) or by falling through.
        self.finals = self.finals + [(node.finalbody, self.loop_depth)]
        self.body(node.body)
        self.finals = self.finals[:-1]
        if not _terminates(node.body):
            self.body(node.finalbody)

    def try_except(self, node):
        """``try`` with except or else blocks. Where Python would raise, compiled code
        hands the whole call back to Python, which then runs the handlers itself; so
        only the body, the else block and the finally block are compiled."""
        if any(isinstance(item, (ast.Return, ast.Break, ast.Continue))
               for statement in node.finalbody for item in ast.walk(statement)):
            self.unsupported("return, break or continue in a finally block", node)
        if node.finalbody:
            self.finals = self.finals + [(node.finalbody, self.loop_depth)]
        self.body(node.body)
        ends = _terminates(node.body)
        if node.orelse and not ends:
            self.body(node.orelse)
            ends = _terminates(node.orelse)
        if node.finalbody:
            self.finals = self.finals[:-1]
            if not ends:
                self.body(node.finalbody)

    def expr_ListComp(self, node):
        name = node.recompyler_list
        self.assign(name, *self.expr(ast.copy_location(ast.List(elts=[], ctx=ast.Load()), node)))
        inner = ast.Expr(value=ast.Call(func=ast.Attribute(value=ast.Name(id=name, ctx=ast.Load()), attr="append",
                                                           ctx=ast.Load()), args=[node.elt], keywords=[]))
        for generator in reversed(node.generators):
            for test in reversed(generator.ifs):
                inner = ast.If(test=test, body=[inner], orelse=[])
            inner = ast.For(target=generator.target, iter=generator.iter, body=[inner], orelse=[])
        for item in ast.walk(inner):
            if "lineno" in item._attributes and not hasattr(item, "lineno"):
                ast.copy_location(item, node)
        self.body([inner])
        return self.expr(ast.copy_location(ast.Name(id=name, ctx=ast.Load()), node))

    def do_Expr(self, node):
        if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            return
        if not isinstance(node.value, ast.Call):
            self.unsupported("an expression statement", node)
        self.expr(node.value)

    def do_Return(self, node):
        kind, codes = (NONE, ["-1"]) if node.value is None else self.expr(node.value)
        joined = self.program.widen(self.info.__dict__, "ret", kind)
        out = [] if joined in (NONE, BOTTOM) else self.coerce(kind, codes, joined)
        self.returned.append(tuple(out))
        if self.finals:
            # The value is worked out first; then the finally blocks run, innermost first.
            out = [self.temp(code) for code in out]
            saved = self.finals
            for depth in range(len(saved) - 1, -1, -1):
                self.finals = saved[:depth]
                self.body(saved[depth][0])
            self.finals = saved
        self.emit("return " + ", ".join(out) if out else "return")

    def do_Raise(self, node):
        self.emit("st[0] = 1")
        self.emit(f"top[3] = {self.where()}")
        self.emit(self.bail())

    def static_truth(self, node):
        """The truth of a test on a module constant (``if tracing:``), or None."""
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            inner = self.static_truth(node.operand)
            return None if inner is None else not inner
        if isinstance(node, ast.Name) and node.id not in self.info.locals and node.id in self.namespace:
            value = self.namespace[node.id]
            if type(value) in (int, float, bool) or value is None:
                self.program.guard("const", self.namespace, node.id, value)
                return bool(value)
        return None

    def do_If(self, node):
        truth = self.static_truth(node.test)
        test = None
        if truth is None:
            self.unknown_test = False
            test = self.cond(node.test)
            if self.unknown_test:
                # Typing either branch on a guess would widen types for good, and
                # folding on a placeholder could pick the wrong branch: compile
                # neither, and type them in a pass where the test is known. A test
                # that never becomes known leaves the types unsettled, and the
                # region is refused.
                self.program.changed = True
                self.emit("pass")
                return
            truth = _literal_truth(test)
        if truth is not None:
            # Only the branch the constant picks is compiled; the guard on the
            # constant sends calls back to Python if it ever changes.
            chosen = node.body if truth else node.orelse
            if chosen:
                self.body(chosen)
            return
        self.block(f"if {test}:", node.body)
        if node.orelse:
            self.block("else:", node.orelse)

    def do_Assert(self, node):
        self.fail(f"not {self.cond(node.test)}")

    def do_While(self, node):
        self.loop_else(node, lambda: self.while_loop(node))

    def while_loop(self, node):
        self.emit("while True:")
        self.depth += 1
        self.loop_depth += 1
        self.emit(f"if not {self.cond(node.test)}:")
        self.emit("    break")
        self.body(node.body)
        self.loop_depth -= 1
        self.depth -= 1

    def do_For(self, node):
        if not isinstance(node.target, (ast.Name, ast.Tuple)):
            self.unsupported("a loop target that is not names", node)
        def loop():
            self.loop_depth += 1
            try:
                self.for_loop(node)
            finally:
                self.loop_depth -= 1

        self.loop_else(node, loop)

    def for_loop(self, node):
        iterable = node.iter
        name = node.target.id if isinstance(node.target, ast.Name) else None
        if isinstance(iterable, ast.Name) and iterable.id not in self.info.locals and (
                type(self.namespace.get(iterable.id)) is range):
            # A range held by a module global: its bounds are constants.
            found = self.namespace[iterable.id]
            self.program.guard("item", self.namespace, iterable.id, found)
            iterable = ast.copy_location(ast.Call(func=ast.Name(id="range", ctx=ast.Load()), keywords=[], args=[
                ast.Constant(found.start), ast.Constant(found.stop), ast.Constant(found.step)]), iterable)
        if (isinstance(iterable, ast.Call) and isinstance(iterable.func, ast.Name) and iterable.func.id == "range"
                and "range" not in self.info.locals and "range" not in self.namespace
                and self.builtins.get("range") is range and not iterable.keywords and 1 <= len(iterable.args) <= 3):
            self.program.guard("builtin", self.namespace, "range", self.builtins, range)
            bounds = []
            for arg in iterable.args:
                kind, codes = self.expr(arg)
                if kind in (NPI, NPIQ):
                    kind, codes = self.present(kind, codes)
                if kind not in (INT, BOOL, BOTTOM):
                    self.unsupported(f"range() of {_describe(kind)}", node)
                bounds.append(self.temp(self.as_int(kind, codes) if kind != BOTTOM else "0"))
            if len(bounds) == 3:
                self.fail(f"{bounds[2]} == 0")
            self.counter += 1
            step = f"t{self.counter}"
            self.emit(f"for {step} in range({', '.join(bounds)}):")
            self.depth += 1
            if name is None:
                self.unsupported("unpacking a number from range()", node)
            self.assign(name, INT, [step])
            self.body(node.body)
            self.depth -= 1
            return
        kind, codes = self.expr(iterable)
        if isinstance(kind, NdT):
            self.program.arrays_used = True
            return self.nd_loop(node, kind, codes)
        if kind == BOTTOM:
            kind = ListT()
        if not isinstance(kind, ListT):
            self.unsupported(f"a loop over {_describe(kind)}", node)
        # By position, reading the length each time, as Python's list iterator does.
        held, position = self.temp(codes[0]), self.temp("0")
        self.emit("while True:")
        self.depth += 1
        self.emit(f"if {position} >= I[{held}]:")
        self.emit("    break")
        elem = kind.elem
        self.check_item(elem, node)
        item = [self.temp(code) for code in self.slot(elem, f"I[{held} + 2] + {position}")]
        self.emit(f"{position} += 1")
        self.bind(node.target, (elem, item), node)
        self.body(node.body)
        self.depth -= 1

    def do_Assign(self, node):
        value = self.expr(node.value)
        if len(node.targets) > 1:
            value = value[0], [self.temp(code) for code in value[1]]
        for target in node.targets:
            self.bind(target, value, node)

    def bind(self, target, value, node):
        kind, codes = value
        if isinstance(target, ast.Name):
            self.assign(target.id, kind, codes)
        elif isinstance(target, (ast.Tuple, ast.List)):
            if kind == BOTTOM:
                for item in target.elts:
                    self.bind(item, (BOTTOM, ["0"]), node)
                return
            if not isinstance(kind, TupT) or len(kind.items) != len(target.elts):
                self.unsupported(f"unpacking {_describe(kind)} into {len(target.elts)} names", node)
            if kind.nullable:
                self.fail(f"not {codes[-1]}")
            at = 0
            for item, part in zip(target.elts, kind.items):
                self.bind(item, (part, codes[at:at + _width(part)]), node)
                at += _width(part)
        elif isinstance(target, ast.Attribute):
            base_kind, base_codes = self.expr(target.value)
            self.set_attribute(target, base_kind, base_codes, value)
        elif isinstance(target, ast.Subscript):
            base = self.expr(target.value)
            if base[0] == BOTTOM:
                return
            if isinstance(base[0], NdT):
                self.program.arrays_used = True
                self.nd_store(base, target.slice, value, node)
                return
            if not isinstance(base[0], ListT) or isinstance(target.slice, ast.Slice):
                self.unsupported("this item assignment", node)
            where = self.index(base, self.expr(target.slice), node)
            self.set_item(base[0], where, value, node)
        else:
            self.unsupported("this assignment target", node)

    def set_attribute(self, target, base_kind, base_codes, value):
        fields, offset = self.field(base_kind, target, target.attr)
        if fields is None:
            if base_kind == NONE:
                self.fail("True")
            return
        base = self.handle(base_kind, base_codes, target)
        self.attr_check(base_kind, base, target.attr)
        kind, codes = value
        joined = self.program.widen(fields, target.attr, kind)
        if not (self.me is not None and isinstance(target.value, ast.Name) and target.value.id == self.me):
            self.program.written.add((self.program.family(base_kind.cls), target.attr))
        # The layout may have moved if this store widened an attribute.
        offset = self.program.layout(base_kind.cls)[0][target.attr]
        self.store(joined, f"{base} + {offset}", self.coerce(kind, codes, joined))

    def set_item(self, list_kind, where, value, node):
        kind, codes = value
        cell = _find(list_kind.cell)
        if isinstance(list_kind, ArrT):
            if kind not in (INT, BOOL):
                self.unsupported(f"storing {_describe(kind)} in an array('B')", node)
            item = self.temp(self.as_int(kind, codes))
            # array('B') raises OverflowError outside 0..255.
            self.fail(f"{item} < 0 or {item} > 255")
            cell.mutated = True
            self.store(INT, where, [item])
            return
        self.program.widen_cell(cell, kind)
        cell.mutated = True
        self.check_item(cell.elem, node)
        self.store(cell.elem, where, self.coerce(kind, codes, cell.elem))

    def do_AugAssign(self, node):
        target, op = node.target, type(node.op)
        if isinstance(target, ast.Name):
            self.bound_check(target, target.id)
            current = self.expr(ast.copy_location(ast.Name(id=target.id, ctx=ast.Load()), target))
            result = self.binop(op, current, self.expr(node.value), node)
            self.assign(target.id, *result)
        elif isinstance(target, ast.Attribute):
            base_kind, base_codes = self.expr(target.value)
            fields, offset = self.field(base_kind, target, target.attr)
            if fields is None:
                if base_kind == NONE:
                    self.fail("True")
                self.expr(node.value)
                return
            base = self.temp(self.handle(base_kind, base_codes, target))
            self.attr_check(base_kind, base, target.attr)
            found = fields[target.attr]
            current = found, [self.temp(code) for code in self.slot(found, f"{base} + {offset}")]
            result = self.binop(op, current, self.expr(node.value), node)
            self.set_attribute(target, ObjT(base_kind.cls, False, base_kind.classes), [base], result)
        elif isinstance(target, ast.Subscript) and not isinstance(target.slice, ast.Slice):
            base = self.expr(target.value)
            if base[0] == BOTTOM:
                self.expr(node.value)
                return
            if isinstance(base[0], NdT):
                self.program.arrays_used = True
                self.nd_augment(base, target.slice, op, node.value, node)
                return
            if not isinstance(base[0], ListT):
                self.unsupported("this in-place operator", node)
            where = self.index(base, self.expr(target.slice), node)
            self.check_item(base[0].elem, node)
            current = base[0].elem, [self.temp(code) for code in self.slot(base[0].elem, where)]
            self.set_item(base[0], where, self.binop(op, current, self.expr(node.value), node), node)
        else:
            self.unsupported("this in-place operator", node)

    # The function

    def run(self):
        info, program = self.info, self.program
        if info.falls_through:
            program.widen(info.__dict__, "ret", NONE)
        source = self.generate()
        constant = None
        if (self.returned and not info.falls_through and len(set(self.returned)) == 1 and self.returned[0]
                and all(_LITERAL.fullmatch(code) for code in self.returned[0])):
            constant = self.returned[0]
        if constant != info.constant:
            info.constant, program.changed = constant, True
        return source

    def unbound_prologue(self):
        """Each flagged local starts unbound, holding a value of its type."""
        lines = []
        for name in sorted(self.info.flagged):
            kind = self.info.vars.get(name, BOTTOM)
            if kind != BOTTOM:
                lines += [f"    {target} = {code}" for target, code in zip(self.var_codes(name, kind), _dummy(kind))]
            lines.append(f"    u_{name} = False")
        return lines

    def generate(self):
        info, program = self.info, self.program
        statements = info.node.body
        self.body(statements)
        closing = self.result_codes()
        self.emit("return " + ", ".join(closing) if closing else "return")
        self.lines[:0] = self.unbound_prologue()
        info.math_used = self.math_used
        params = [code for name in info.params for code in self.var_codes(name, info.vars.get(name, BOTTOM))]
        inline = not info.recursive and info is not program.entry and len(self.lines) <= INLINE_LINES
        header = f"{_INLINED if inline else _DECORATOR}\ndef {info.name}(F, I, top, st{''.join(', ' + p for p in params)}):"
        return header + "\n" + "\n".join(self.lines) + "\n"


_C_CODES = {FLOAT: 0, MIXED: 1, INT: 2, BOOL: 3, NONE: 4}


class _Pending(Exception):
    """A value whose type is not known yet in this pass."""


class _NoNative(Exception):
    """A type the C loader does not handle: that part loads in Python."""


class _Grow(Exception):
    """The heap is too small for the arguments."""


class _Mismatch(Exception):
    """A value does not fit the types the region was compiled for."""


class _Loader:
    """Copies the arguments of one call into the heap."""

    def __init__(self, program, F=None, I=None):
        self.program = program
        # With the heap arrays given and _heap built, objects and lists are copied
        # straight into the arrays by C code.
        self.native = _native is not None and F is not None
        self.F, self.I = F, I
        self.float_at, self.float_values, self.int_at, self.int_values = [], [], [], []
        # (first slot, int64 array) copied in whole: the items of byte arrays.
        self.blocks = []
        # Slots 0, 1, ... hold the handles of objects read from module globals.
        self.top = len(program.global_objects)
        # id(value) -> handle; and every object and list loaded, kept alive, in order.
        self.handles, self.objects, self.lists = {}, [], []

    def put(self, kind, where, value):
        if type(kind) is OptT:
            # The number (zeros for None), then the flag that it is there.
            self.int_at.append(where + _slots(kind.base))
            self.int_values.append(value is not None)
            if value is None:
                self.int_at.append(where)
                self.int_values.append(0)
                if _slots(kind.base) == 2:
                    self.int_at.append(where + 1)
                    self.int_values.append(0)
                return
            kind = kind.base
        if type(kind) is not str:
            # An object or list: it adds its own slots first, so find the value
            # before recording where it goes.
            raw = self.instance(kind, value) if type(kind) is ObjT and value is not None else self.scalar(kind, value)
            self.int_at.append(where)
            self.int_values.append(raw)
        elif kind == FLOAT:
            if type(value) is not float:
                raise _Mismatch
            self.float_at.append(where)
            self.float_values.append(value)
        elif _is_np(kind):
            number, flag = self.np_number(kind, value)
            if _NP_BASE[kind] == FLOAT:
                self.float_at.append(where)
            else:
                self.int_at.append(where)
            self.float_values.append(number) if _NP_BASE[kind] == FLOAT else self.int_values.append(number)
            if kind in (NPFQ, NPIQ, NPBQ):
                self.int_at.append(where + 1)
                self.int_values.append(int(flag))

        elif kind == MIXED:
            if type(value) is float:
                whole = 0
            elif type(value) is int and -EXACT <= value <= EXACT:
                whole = 1
            else:
                raise _Mismatch
            self.float_at.append(where)
            self.float_values.append(float(value))
            self.int_at.append(where + 1)
            self.int_values.append(whole)
        else:
            # Loading an object or list adds its own slots first, so find the value
            # before recording where it goes.
            raw = self.scalar(kind, value)
            self.int_at.append(where)
            self.int_values.append(raw)

    def scalar(self, kind, value):
        """The int64 that stands for ``value`` where ``kind`` is expected."""
        if kind == INT:
            if type(value) is not int or not INT_MIN <= value <= INT_MAX:
                raise _Mismatch
            return value
        if kind == BOOL:
            if type(value) is not bool:
                raise _Mismatch
            return int(value)
        if kind == NONE:
            if value is not None:
                raise _Mismatch
            return -1
        if isinstance(kind, TupT):
            return self.tuple(kind, value)
        if type(kind) is RngT:
            return self.generator(value)
        if type(kind) is NdT:
            return self.ndarray(kind, value)
        if _is_np(kind):
            return self.np_number(kind, value)[0]
        if self.native and type(kind) in (ObjT, ListT) and self.program.c_ok(kind):
            try:
                handle, self.top = _native.load(self.program.c_kind(kind), value, self.F, self.I, self.top,
                                                self.handles, self.objects, self.lists)
            except _native.Mismatch:
                raise _Mismatch from None
            except _native.Grow:
                raise _Grow from None
            return handle
        if isinstance(kind, ObjT):
            if value is None:
                if not kind.nullable:
                    raise _Mismatch
                return -1
            return self.instance(kind, value)
        if isinstance(kind, ListT):
            return self.list(kind, value)
        raise _Mismatch

    def instance(self, kind, value):
        known = self.handles.get(id(value))
        if known is not None:
            return known
        cls = type(value)
        if cls not in kind.classes:
            raise _Mismatch
        plan = self.program.load_plan(cls)
        names, size, steps, tag = plan
        attributes = getattr(value, "__dict__", None)
        if attributes is None:
            try:
                attributes = {name: getattr(value, name) for name in names}
            except AttributeError:
                raise _Mismatch from None
        elif attributes.keys() != names:
            raise _Mismatch
        handle = self.handles[id(value)] = self.top
        self.top += size
        self.objects.append((value, handle, cls))
        if tag >= 0:
            self.int_at.append(handle)
            self.int_values.append(tag)
        for name, offset, kind, is_float in steps:
            item = attributes[name]
            if is_float:
                if type(item) is not float:
                    raise _Mismatch
                self.float_at.append(handle + offset)
                self.float_values.append(item)
            else:
                self.put(kind, handle + offset, item)
        return handle

    def tuple(self, kind, value):
        if value is None:
            if not kind.nullable:
                raise _Mismatch
            return -1
        if type(value) is not tuple or len(value) != len(kind.items):
            raise _Mismatch
        block = self.top
        self.top += max(1, sum(map(_slots, kind.items)))
        at = 0
        for item, part in zip(kind.items, value):
            self.put(item, block + at, part)
            at += _slots(item)
        return block

    def np_number(self, kind, value):
        """(Python number, is numpy) for a value of numpy scalar kind ``kind``."""
        base = _NP_BASE[kind]
        python = {FLOAT: float, INT: int, BOOL: bool}[base]
        numpy_name = {FLOAT: "float64", INT: "int64", BOOL: "bool"}[base]
        is_np = type(value).__module__ == "numpy" and type(value).__name__ == numpy_name
        if not (is_np or (kind in (NPFQ, NPIQ, NPBQ) and type(value) is python)):
            raise _Mismatch
        if base == INT and not is_np and not INT_MIN <= value <= INT_MAX:
            raise _Mismatch
        return python(value), is_np

    def ndarray(self, kind, value):
        """An array: a block with its address, shape and strides (recompyler._nd)."""
        known = self.handles.get(id(value))
        if known is not None:
            return known
        if (not _is_ndarray(value) or value.dtype.name != kind.dtype or value.ndim != kind.ndim
                or bool(value.flags.writeable) != kind.writable or not value.dtype.isnative):
            raise _Mismatch
        size = value.itemsize
        if any(stride % size for stride in value.strides):
            raise _Mismatch
        handle = self.handles[id(value)] = self.top
        self.top += 2 + 2 * kind.ndim
        self.__dict__.setdefault("arrays", []).append((value, handle))
        import numpy as np

        self.blocks.append((handle, np.array([value.__array_interface__["data"][0], *value.shape,
                                              *(stride // size for stride in value.strides), handle], dtype=np.int64)))
        return handle

    def generator(self, value):
        """A random.Random: a block with a copy of its state (recompyler._rng)."""
        from . import _rng

        known = self.handles.get(id(value))
        if known is not None:
            return known
        if not _rng.supported(value):
            raise _Mismatch
        handle = self.handles[id(value)] = self.top
        self.top += _rng.RNG_SLOTS
        self.__dict__.setdefault("rngs", []).append((value, handle))
        self.blocks.append((handle, _rng.state_of(value)))
        return handle

    def array(self, kind, value):
        import numpy as np

        if type(value) is not array.array or value.typecode != "B":
            raise _Mismatch
        count = len(value)
        handle = self.handles[id(value)] = self.top
        data = handle + 3
        self.top = data + count
        self.lists.append((value, handle, kind))
        self.int_at += (handle, handle + 1, handle + 2)
        self.int_values += (count, count, data)
        if count:
            self.blocks.append((data, np.frombuffer(value, dtype=np.uint8).astype(np.int64)))
        return handle

    def list(self, kind, value):
        known = self.handles.get(id(value))
        if known is not None:
            return known
        if isinstance(kind, ArrT):
            return self.array(kind, value)
        if type(value) is not list:
            raise _Mismatch
        elem, count = kind.elem, len(value)
        if count and (elem in (BOTTOM, MIXED) or isinstance(elem, OptT)):
            raise _Mismatch
        handle = self.handles[id(value)] = self.top
        data = handle + 3
        self.top = data + count
        self.lists.append((value, handle, kind))
        self.int_at += (handle, handle + 1, handle + 2)
        self.int_values += (count, count, data)
        if elem == FLOAT:
            if set(map(type, value)) - {float}:
                raise _Mismatch
            self.float_at += range(data, data + count)
            self.float_values += value
        else:
            for position, item in enumerate(value):
                self.put(elem, data + position, item)
        return handle

    def argument(self, kind, value):
        """The machine values passed for one argument."""
        if isinstance(kind, OptT):
            if value is None:
                return [{"f": 0.0, "i": 0, "b": False}[letter] for letter in _machine_types(kind)[:-1]] + [False]
            return self.argument(kind.base, value) + [True]
        if kind == FLOAT:
            if type(value) is not float:
                raise _Mismatch
            return [value]
        if kind == MIXED:
            if type(value) is float:
                return [value, False]
            if type(value) is int and -EXACT <= value <= EXACT:
                return [float(value), True]
            raise _Mismatch
        if kind == BOOL:
            if type(value) is not bool:
                raise _Mismatch
            return [value]
        if kind == BOTTOM or isinstance(kind, TupT):
            raise _Mismatch
        if _is_np(kind):
            number, flag = self.np_number(kind, value)
            return [number, flag] if kind in (NPFQ, NPIQ, NPBQ) else [number]
        return [self.scalar(kind, value)]


class _Unloader:
    """Turns heap values back into Python values after a call."""

    def __init__(self, program, loader, F, I):
        self.program, self.F, self.I = program, F, I
        self.made = {handle: value for value, handle, _ in loader.objects}
        self.made.update({handle: value for value, handle, _ in loader.lists})
        self.made.update({handle: value for value, handle in getattr(loader, "rngs", ())})
        self.made.update({handle: value for value, handle in getattr(loader, "arrays", ())})

    def value(self, kind, where):
        if _is_np(kind):
            number = self.value(_NP_BASE[kind], where)
            return _np_scalar(kind, number, kind in (NPF, NPI, NPB) or self.I.item(where + 1))
        if kind == FLOAT:
            return self.F.item(where)
        if isinstance(kind, OptT):
            return self.value(kind.base, where) if self.I.item(where + _slots(kind.base)) else None
        if isinstance(kind, TupT):
            block = self.I.item(where)
            if block < 0:
                return None
            out, at = [], 0
            for item in kind.items:
                out.append(self.value(item, block + at))
                at += _slots(item)
            return tuple(out)
        if kind == MIXED:
            number = self.F.item(where)
            return int(number) if self.I.item(where + 1) else number
        raw = self.I.item(where)
        if kind == INT:
            return raw
        if kind == BOOL:
            return bool(raw)
        if kind == NONE or raw < 0:
            return None
        return self.reference(kind, raw)

    def reference(self, kind, handle):
        known = self.made.get(handle)
        if known is not None:
            return known
        if isinstance(kind, NdT):
            return self.view(kind, handle)
        if isinstance(kind, ObjT):
            program = self.program
            root = program.family(kind.cls)
            cls = program.members[root][self.I.item(handle)] if program.polymorphic(root) else next(iter(kind.classes))
            made = self.made[handle] = cls.__new__(cls)
            offsets = program.layout(cls)[0]
            for name, field in program.fields[root].items():
                if name in program.class_fields[cls]:
                    setattr(made, name, self.value(field, handle + offsets[name]))
            return made
        if isinstance(kind, ArrT):
            made = self.made[handle] = array.array("B", self.items(kind, handle))
            return made
        made = self.made[handle] = []
        made.extend(self.items(kind, handle))
        return made

    def view(self, kind, handle):
        """A view made in the region (``grid[i]``), as a view of the array it is of."""
        import numpy as np

        root = self.made[self.I.item(handle + 1 + 2 * kind.ndim)]
        size = root.itemsize
        shape = tuple(self.I.item(handle + 1 + k) for k in range(kind.ndim))
        strides = tuple(size * self.I.item(handle + 1 + kind.ndim + k) for k in range(kind.ndim))
        offset = self.I.item(handle) - root.__array_interface__["data"][0]
        made = np.ndarray(shape, root.dtype, buffer=root, offset=offset, strides=strides)
        made.flags.writeable = root.flags.writeable
        self.made[handle] = made
        return made

    def items(self, kind, handle):
        count, data = self.I.item(handle), self.I.item(handle + 2)
        elem = kind.elem
        if elem == FLOAT:
            return self.F[data:data + count].tolist()
        if elem == INT:
            return self.I[data:data + count].tolist()
        return [self.value(elem, data + position) for position in range(count)]

    def result(self, kind, codes):
        if kind in (NONE, BOTTOM):
            return None
        if _is_np(kind):
            number = self.result(_NP_BASE[kind], codes[:1])
            return _np_scalar(kind, number, kind in (NPF, NPI, NPB) or bool(codes[1]))
        if kind == FLOAT:
            return float(codes[0])
        if kind == MIXED:
            return int(codes[0]) if codes[1] else float(codes[0])
        if isinstance(kind, OptT):
            return self.result(kind.base, codes[:-1]) if codes[-1] else None
        if kind == INT:
            return int(codes[0])
        if kind == BOOL:
            return bool(codes[0])
        if isinstance(kind, TupT):
            if kind.nullable and not codes[-1]:
                return None
            out, at = [], 0
            for item in kind.items:
                out.append(self.result(item, codes[at:at + _width(item)]))
                at += _width(item)
            return tuple(out)
        handle = int(codes[0])
        return None if handle < 0 else self.reference(kind, handle)

    def write_back(self, loader):
        """Store what the region changed into the objects and lists that came in."""
        program = self.program
        by_class = {}
        native = loader.native
        if native:
            try:
                plans = program.c_write_plans()
            except _NoNative:
                native = False
            else:
                if plans:
                    _native.write_back(loader.objects, plans, self.F, self.I, loader.handles, self.value)
        for value, handle, cls in ([] if native else loader.objects):
            names = by_class.get(cls)
            if names is None:
                root, done = program.family(cls), program.written_set()
                offsets = program.layout(cls)[0]
                names = by_class[cls] = [(name, program.fields[root][name], offsets[name])
                                         for name in program.fields[root]
                                         if (root, name) in done and name in program.class_fields[cls]]
            for name, kind, offset in names:
                new, old = self.value(kind, handle + offset), getattr(value, name)
                if new is not old and not _unchanged(old, new):
                    setattr(value, name, new)
        for value, handle, kind in loader.lists:
            if not _find(kind.cell).mutated:
                continue
            new = self.items(kind, handle)
            if isinstance(kind, ArrT):
                if value.tolist() != new:
                    value[:] = array.array("B", new)
                continue
            if len(new) != len(value) or any(a is not b and not _unchanged(a, b) for a, b in zip(value, new)):
                value[:] = new


def _constant_tuple(value, depth=0):
    """True for a short tuple of numbers, None and such tuples."""
    return depth < 4 and len(value) <= 64 and all(
        type(item) in (int, float, bool) or item is None or (type(item) is tuple and _constant_tuple(item, depth + 1))
        for item in value)


def _np_scalar(kind, number, is_np):
    """``number`` as the numpy scalar it stands for, if ``is_np``."""
    if not is_np:
        return number
    import numpy as np

    return {FLOAT: np.float64, INT: np.int64, BOOL: np.bool_}[_NP_BASE[kind]](number)


def _unchanged(old, new):
    """True if replacing ``old`` by ``new`` could not be noticed: equal numbers of one
    type with the same bits."""
    kind = type(old)
    if kind is not type(new) or kind not in (int, float, bool):
        return False
    return old == new and (kind is not float or math.copysign(1.0, old) == math.copysign(1.0, new))


def _seed(program, value, seen):
    """The type of an argument value, widening class attributes and lists as it goes."""
    kind = type(value)
    if value is None:
        return NONE
    if kind is bool:
        return BOOL
    if kind is float:
        return FLOAT
    if kind is int:
        if not INT_MIN <= value <= INT_MAX:
            raise Unsupported("an int argument too large for 64 bits")
        return INT
    known = seen.get(id(value))
    if known is not None:
        return known
    if kind is list:
        made = seen[id(value)] = ListT()
        for item in value:
            program.widen_cell(made.cell, _seed(program, item, seen))
        return made
    if kind is tuple:
        return TupT(_seed(program, item, seen) for item in value)
    if _is_ndarray(value):
        dtype = value.dtype
        if dtype.name not in ("float64", "int64", "bool") or not dtype.isnative or value.ndim < 1:
            raise Unsupported(f"an array of dtype {dtype.name} and {value.ndim} dimensions")
        return NdT(dtype.name, value.ndim, bool(value.flags.writeable))
    if kind.__module__ == "numpy":
        found = {"float64": NPF, "int64": NPI, "bool": NPB}.get(kind.__name__)
        if found is None:
            raise Unsupported(f"an argument of type numpy.{kind.__name__}")
        return found
    if kind is random.Random:
        from . import _rng

        if not _rng.supported(value):
            raise Unsupported("a random.Random with attributes of its own")
        made = seen[id(value)] = RngT()
        return made
    if kind is array.array:
        if value.typecode != "B":
            raise Unsupported(f"an array of typecode '{value.typecode}'")
        made = seen[id(value)] = ArrT()
        return made
    if kind in (dict, set, str, bytes) or kind.__module__ in ("builtins", "array"):
        raise Unsupported(f"an argument of type {kind.__name__}")
    fields = program.register(kind)
    made = seen[id(value)] = ObjT(kind)
    names = program.class_fields[kind]
    if hasattr(value, "__dict__") and vars(value).keys() != names:
        raise Unsupported(f"a '{kind.__name__}' object with attributes its __init__ does not set")
    for name in sorted(names):
        try:
            item = getattr(value, name)
        except AttributeError:
            raise Unsupported(f"a '{kind.__name__}' object without attribute '{name}'") from None
        program.widen(fields, name, _seed(program, item, seen))
    return made


def _signature(program, kinds):
    """Text that is equal for calls whose arguments have the same types throughout."""
    classes = sorted((cls.__module__, cls.__qualname__, [(name, _describe(kind)) for name, kind in fields.items()])
                     for cls, fields in program.fields.items())
    return repr(([_describe(kind) for kind in kinds], classes))


class Region:
    """A compiled stand-in for ``original`` that falls back whenever it cannot be sure."""

    def __init__(self, fn, ahead_of_time=None):
        if not isinstance(fn, FunctionType):
            raise Unsupported("only plain Python functions can be lifted")
        self.original = fn
        # Source digest -> function exported by an ahead-of-time module.
        self.ahead_of_time = ahead_of_time or {}
        self.programs, self.latest = {}, None
        self.compiled_calls = self.fallback_calls = 0
        self.problem = None
        # (function, source line) of the check that last sent a call back to Python.
        self.gave_up = None
        self.slots = START_SLOTS
        self._arrays = None

    def arrays(self):
        import numpy as np

        if self._arrays is None or len(self._arrays[0]) != self.slots:
            F = np.zeros(self.slots, dtype=np.float64)
            self._arrays = F, F.view(np.int64), np.zeros(4, dtype=np.int64), np.zeros(1, dtype=np.uint8)
        return self._arrays

    def program_for(self, args):
        """The program compiled for these argument types, or None."""
        try:
            candidate = _Program(self.original)
            seen = {}
            kinds = [_seed(candidate, value, seen) for value in args]
        except Unsupported as exc:
            self.problem = str(exc)
            return None
        key = _signature(candidate, kinds)
        if key in self.programs:
            return self.programs[key]
        if len(self.programs) >= MAX_SIGNATURES:
            return None
        try:
            for name, kind in zip(candidate.entry.params, kinds):
                candidate.widen(candidate.entry.vars, name, kind)
            candidate.compile(self.ahead_of_time)
        except Unsupported as exc:
            self.problem = str(exc)
            candidate = None
        self.programs[key] = candidate
        return candidate

    def load(self, program, args):
        entry = program.entry
        while True:
            F, I = self.arrays()[:2] if NATIVE else (None, None)
            loader = _Loader(program, F, I)
            try:
                passed = [code for name, value in zip(entry.params, args)
                          for code in loader.argument(entry.vars.get(name, BOTTOM), value)]
                for slot, (namespace, name, kind) in enumerate(program.global_objects):
                    handle = loader.scalar(kind, namespace.get(name))
                    if loader.native:
                        loader.I[slot] = handle
                    else:
                        loader.int_at.append(slot)
                        loader.int_values.append(handle)
                if loader.native and loader.top + 64 > len(F):
                    # Parts loaded in Python are copied in after the load; make room
                    # for them in these arrays rather than in new ones.
                    raise _Grow
            except _Grow:
                self.slots *= 2
                if self.slots > MAX_SLOTS:
                    self.slots //= 2
                    raise _Mismatch from None
                continue
            return loader, passed

    def attempt(self, args):
        """(True, result) from compiled code, or (False, None)."""
        import numpy as np

        entry_params = self.original.__code__.co_argcount
        defaults = self.original.__defaults__ or ()
        if not 0 <= entry_params - len(args) <= len(defaults):
            return False, None
        if len(args) < entry_params:
            args = args + defaults[len(defaults) - (entry_params - len(args)):]
        program, loaded = self.latest, None
        if program is not None and program.broken:
            program = None
        if program is not None:
            try:
                loaded = self.load(program, args)
            except _Mismatch:
                program = None
        if program is None:
            program = self.program_for(args)
            if program is None or program.broken:
                return False, None
            try:
                loaded = self.load(program, args)
            except _Mismatch:
                return False, None
            self.latest = program
        if not program.guards_hold():
            return False, None
        loader, passed = loaded
        # Array stores bypass the private heap. Keep their original bytes until
        # the attempt succeeds, including when an overlapping view is an input.
        try:
            array_states = [(value, value.copy(order="K")) for value, _ in getattr(loader, "arrays", ())
                            if value.flags.writeable] if getattr(program, "arrays_written", False) else ()
        except MemoryError:
            return False, None
        while True:
            if loader.top + 64 > self.slots:
                self.slots = max(self.slots * 2, 1 << (loader.top + 64).bit_length())
                if self.slots > MAX_SLOTS:
                    return False, None
            F, I, top, st = self.arrays()
            if loader.float_at:
                F[np.array(loader.float_at, dtype=np.int64)] = loader.float_values
            if loader.int_at:
                I[np.array(loader.int_at, dtype=np.int64)] = loader.int_values
            for start, values in loader.blocks:
                I[start:start + len(values)] = values
            top[0], top[1], top[3] = loader.top, 0, -1
            frame, depth = sys._getframe(), 0
            while frame is not None:
                frame, depth = frame.f_back, depth + 1
            top[2] = max(0, min(MAX_DEPTH, sys.getrecursionlimit() - depth - 50))
            st[0] = 0
            try:
                result = program.run(F, I, top, st, *passed)
            except Exception as exc:
                # The generated code did not compile: never try this program again.
                for array_value, state in array_states:
                    array_value[...] = state
                program.broken, self.problem = True, f"{type(exc).__name__}: {str(exc)[:600]}"
                return False, None
            if st[0]:
                for array_value, state in array_states:
                    array_value[...] = state
            if st[0] == 2 and self.slots < MAX_SLOTS:
                # The heap filled up. Array stores were undone: retry with more.
                self.slots *= 2
                if loader.native:
                    # The arguments were copied into the old arrays: copy them again.
                    try:
                        loader, passed = self.load(program, args)
                    except _Mismatch:
                        return False, None
                continue
            if st[0]:
                # Where compiled code gave up, if a check in the region did it; an
                # int overflow or a full heap leaves no line.
                if top[3] >= 0:
                    info = program.order[int(top[3]) // 1000000]
                    self.gave_up = info.fn.__qualname__, info.fn.__code__.co_firstlineno + int(top[3]) % 1000000 - 1
                else:
                    self.gave_up = None
                return False, None
            break
        unloader = _Unloader(program, loader, F, I)
        kind = program.entry.ret
        codes = [] if kind in (NONE, BOTTOM) else (list(result) if _width(kind) > 1 else [result])
        value = unloader.result(kind, codes)
        unloader.write_back(loader)
        if getattr(loader, "rngs", None):
            from ._rng import store

            for generator, handle in loader.rngs:
                store(generator, I, handle)
        return True, value

    def __call__(self, *args, **kwargs):
        if self.original.__code__.co_flags & 0x80:
            # Calling a coroutine function makes a coroutine; the work runs when it is
            # first resumed, so the compiled call waits until then too.
            return self._resumed(args, kwargs)
        if not kwargs:
            try:
                ok, value = self.attempt(args)
            except RecursionError:
                ok = False
            if ok:
                self.compiled_calls += 1
                return value
        self.fallback_calls += 1
        return self.original(*args, **kwargs)

    async def _resumed(self, args, kwargs):
        if not kwargs:
            try:
                ok, value = self.attempt(args)
            except RecursionError:
                ok = False
            if ok:
                self.compiled_calls += 1
                return value
        self.fallback_calls += 1
        return await self.original(*args, **kwargs)


def lift_region(fn, ahead_of_time=None):
    """Compile ``fn`` and everything it reaches as one region. Compilation happens on
    the first call, when the argument types are known; a region that cannot be
    compiled runs as plain Python, and ``problem`` says why. ``ahead_of_time`` maps
    source digests to functions of a module built by ``build_regions``."""
    return Region(_unwrap(fn), ahead_of_time)


def _inlined_entry(program):
    """The program's entry function from its source with small functions inlined, for
    an ahead-of-time build. The module is registered so recursive calls link."""
    module = pytypes.ModuleType(f"rc_inlined_heap{next(_MODULE_NUMBERS)}")
    sys.modules[module.__name__] = module
    exec(compile(program.source, f"<recompyler region:{program.entry_fn.__name__}>", "exec"), module.__dict__)
    return module.__dict__[program.entry.name].py_func


def _source_digest(source):
    """A hash of a region's generated code (constants included) and of the code that
    generates and runs it, computed without loading Numba."""
    digest = hashlib.sha256(source.encode())
    for name in ("heap.py", "lift.py"):
        digest.update(hashlib.sha256((Path(__file__).parent / name).read_bytes()).digest())
    digest.update(sys.version.encode())
    return digest.hexdigest()


def build_regions(entries, folder):
    """Compile the regions the profiler verified into one extension module, so a
    later run uses them without importing Numba.

    ``entries`` holds ((name, line), function, region). Every program the region
    compiled with exactly one signature is exported, keyed by its source digest.
    Returns the plan section, or None if nothing was built.
    """
    from ._pycc import CC

    planned, exports = [], []
    for (name, line), fn, region in entries:
        digests = {}
        for program in region.programs.values():
            if program is None or program.broken or getattr(program, "ahead_of_time", False):
                continue
            overloads = list(getattr(program.run, "overloads", {}).values())
            if len(overloads) != 1:
                continue
            export = f"r{len(exports)}"
            exports.append((export, overloads[0].signature, _inlined_entry(program)))
            digests[program.digest] = export
        if digests:
            planned.append({"function": name, "line": line, "qualname": fn.__qualname__, "exports": digests})
    if not planned:
        return None
    identity = hashlib.sha256(repr([sorted(item["exports"].items()) for item in planned]).encode()
                              + repr([str(signature) for _, signature, _ in exports]).encode()).hexdigest()[:24]
    module = f"rcaotr_{identity}"
    if not any(Path(folder).glob(f"{module}.*")):
        cc = CC(module)
        cc.output_dir = str(folder)
        cc.verbose = False
        for export, signature, function in exports:
            cc.export(export, signature)(function)
        cc.compile()
    return {"module": module, "folder": str(folder), "functions": planned}
